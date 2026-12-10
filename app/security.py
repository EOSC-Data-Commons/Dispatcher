"""JWT verification and request credentials — the single source of trust.

The dispatcher acts as an OAuth2 resource server (Auth Design 1): it
validates IdP-issued JWTs locally via JWKS and mints no credentials of
its own. One token type, one validator, for both browser sessions
(cookie) and Bearer callers (header).

This module owns *trust* and nothing else: verification, AAI
authorization, the request credential, and the session constants. The
EGI Check-in realm facts — issuer map, endpoints, userinfo access, login
flow — live in :mod:`app.checkin`; this module anchors its issuer pin
and JWKS URL to ``checkin.issuer()``. The HTTP routes live in
:mod:`app.routers.auth`.

Validated against a live Check-in token on 2026-10-27 (aai-dev):
RS256, `kid`-addressed JWKS, 3600 s lifetime, no `aud` claim (none is
emitted — do not require one), `sub` / `voperson_id` /
`preferred_username` present, `scope` a space-delimited string.
See ``plans/Auth Design 1 — Dispatcher validation.md``.
"""

import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Protocol, runtime_checkable

import httpx
import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient

from app import checkin
from app.checkin import issuer
from app.credentials import CredentialStore

logger = logging.getLogger(__name__)

#: Algorithms accepted for verification — pinned, never both HMAC and RSA.
ALGORITHMS = ("RS256",)

LEEWAY_SECONDS = 30

#: Session cookie carrying the Bearer credential (browser logins).
SESSION_COOKIE = "Authorization"

#: Cookie lifetime ≈ the IdP token lifetime (Check-in issues 3600 s):
#: sessions end when the token expires and the user re-logs in — accepted
#: decision (Auth Design 1 validation, §4.2).
SESSION_MAX_AGE = 3600


@runtime_checkable
class SigningKey(Protocol):
    """What verify() needs from a resolved signing key."""

    key: Any  # the key material PyJWT accepts


@runtime_checkable
class JWKSSource(Protocol):
    """The key-source seam.

    ``_jwks()`` returns one; the production implementation is PyJWT's
    PyJWKClient, the tests substitute fixtures.jwt_helper.FakeJWKS.
    Declared here so the implicit interface the fakes already implement
    is explicit — this is documentation, not a second implementation.
    """

    def get_signing_key_from_jwt(self, token: str) -> SigningKey: ...


@lru_cache(maxsize=1)
def _jwks() -> JWKSSource:
    url = f"{issuer()}/protocol/openid-connect/certs"
    logger.info("Using Check-in JWKS at %s", url)
    return PyJWKClient(url, cache_keys=True)


@dataclass(frozen=True)
class TokenUser:
    """The verified identity behind an access token.

    ``sub`` is the OIDC subject — EGI Check-in's persistent,
    email-shaped user id (``<hash>@egi.eu``); ``name`` is the
    ``preferred_username`` claim, which on Check-in carries the same
    id. The raw claims dict stays inside :func:`verify`.
    """

    sub: str
    name: str | None


def verify(token: str) -> TokenUser:
    """The only place a token becomes trusted identity.

    Checks the signature (RS256 via the realm's JWKS), the issuer (pinned
    per environment) and expiry. No audience validation: Check-in emits
    no ``aud`` claim (verified live); the issuer pin plus signature is
    the compensating control. Returns the verified subject; the claims
    dict never leaves this module.
    """
    claims = jwt.decode(
        token,
        _jwks().get_signing_key_from_jwt(token).key,
        algorithms=list(ALGORITHMS),
        issuer=issuer(),
        leeway=LEEWAY_SECONDS,
        options={"require": ["exp", "iat", "iss", "sub"]},
    )
    return TokenUser(
        sub=str(claims["sub"]),
        name=claims.get("preferred_username"),
    )


async def require_group_role(
    access_token: str,
    *,
    sub: str,
    group: str,
    role: str,
) -> None:
    """Require a fresh EGI Check-in group role for an IM deployment.

    The JWT was already verified locally by the route. Userinfo supplies
    current ``eduperson_entitlement`` values, and its subject must match
    that verified identity. Fail closed: a malformed or unavailable
    userinfo response must never authorize creation of infrastructure.
    """
    try:
        claims = await checkin.fetch_userinfo(access_token)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == status.HTTP_401_UNAUTHORIZED:
            logger.info("Check-in userinfo rejected the access token")
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Check-in rejected the access token",
                headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
            ) from exc
        logger.warning(
            "Check-in userinfo failed with HTTP %d", exc.response.status_code
        )
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Unable to verify EGI Check-in membership",
        ) from exc
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Check-in userinfo is unavailable or malformed: %s", exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Unable to verify EGI Check-in membership",
        ) from exc

    if claims.get("sub") != sub:
        logger.warning("Check-in userinfo subject does not match the verified token")
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Check-in userinfo does not match the access token",
            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
        )

    entitlements = claims.get("eduperson_entitlement")
    required = checkin.group_entitlement(group, role)
    if not isinstance(entitlements, list) or required not in entitlements:
        logger.info("User %s lacks the required entitlement %s", sub, required)
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"EGI Check-in membership of group {group!r} with role {role!r} "
            "is required",
        )


def access_token_from_request(request: Request) -> str | None:
    """The request's own credential: Authorization header (Bearer) first,
    then the Authorization cookie (browser sessions — the cookie value
    carries the ``Bearer`` prefix too).
    """
    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        return header[len("Bearer ") :]
    cookie = request.cookies.get(SESSION_COOKIE)
    if cookie:
        return cookie[len("Bearer ") :] if cookie.startswith("Bearer ") else cookie
    return None


async def on_login_tokens(
    store: "CredentialStore | None",
    sub: str | None,
    access_token: str,
    refresh_token: str | None,
) -> None:
    """Login-event seam: persist the caller's tokens into the per-user
    credential store (v4 plan, D2), so out-of-band IM lifecycle
    operations can exchange the refresh token for a fresh access token.

    The login callback (``app/routers/auth.py``) calls this with
    everything Check-in issued; ``store`` is ``app.state.credentials``
    (None in bare test apps ⇒ debug log only). ``offline_access`` is
    requested in the client scope so refresh tokens ARE issued.
    """
    if store is None or sub is None:
        logger.debug(
            "Login for %s (refresh token %s, store %s)",
            sub,
            "issued" if refresh_token else "not issued",
            "wired" if store is not None else "not wired",
        )
        return
    await store.upsert(sub, access_token, refresh_token)


# --- request credential (FastAPI dependency) --------------------------------
#
# OpenAPI integration: shows the Authorize dialog for pasting Bearer
# tokens. Browser users never need it — they authenticate via cookie.

_bearer = HTTPBearer(auto_error=False, bearerFormat="JWT")


async def oauth2_scheme(
    request: Request,
    # OpenAPI registration only (the Authorize dialog): the credential
    # itself is read from the request below, header first then cookie.
    _credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> str:
    """The request's own verified access token, or a 401.

    Every protected route depends on this, so verification (RS256 via
    JWKS, issuer pin, expiry) happens per request with no middleware:
    Authorization header first (CLI/service callers), then the session
    cookie (browser logins).
    """
    token = access_token_from_request(request)
    if not token:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Not authenticated",
            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
        )
    try:
        verify(token)
    except jwt.PyJWTError as exc:
        expired = "expired" in str(exc).lower()
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            str(exc),
            headers={
                "WWW-Authenticate": 'Bearer error="'
                + ("expired_token" if expired else "invalid_token")
                + '"'
            },
        ) from exc
    return token
