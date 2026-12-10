"""Unit tests for app.security — JWT verification and AAI authorization."""

import json
from pathlib import Path

import httpx
import jwt as pyjwt
import pytest
from fastapi import HTTPException

from app import checkin, security
from app.security import JWKSSource, SigningKey
from fixtures.jwt_helper import (
    FakeJWKS,
    generate_rsa_key,
    make_token,
)

SUB = "oidc-sub-1234"
GROUP = "vo.access.egi.eu"
ROLE = "vm_operator"
USERINFO_URL = "https://aai-dev.egi.eu/auth/realms/egi/protocol/openid-connect/userinfo"
USERINFO = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "checkin_userinfo.json").read_text()
)
REQUIRED_ENTITLEMENT = (
    "urn:mace:egi.eu:group:vo.access.egi.eu:role=vm_operator#aai.egi.eu"
)

# ---------------------------------------------------------------------------
# verify()
# ---------------------------------------------------------------------------


def test_verify_accepts_valid_token(key):
    user = security.verify(make_token(key))
    assert user.sub.endswith("@egi.eu")
    assert user.name == user.sub  # preferred_username is the same id


def test_verify_rejects_wrong_issuer(key):
    token = make_token(key, issuer="https://evil.example/realms/main")
    with pytest.raises(pyjwt.InvalidIssuerError):
        security.verify(token)


def test_verify_rejects_expired_token(key):
    token = make_token(key, lifetime=-1000)
    with pytest.raises(pyjwt.ExpiredSignatureError):
        security.verify(token)


def test_verify_rejects_foreign_signature(key):
    # Signed by a different key than the (patched) JWKS publishes.
    token = make_token(generate_rsa_key())
    with pytest.raises(pyjwt.InvalidSignatureError):
        security.verify(token)


def test_verify_requires_core_claims(key):
    with pytest.raises(pyjwt.PyJWTError):
        security.verify(make_token(key, drop=("sub",)))


# ---------------------------------------------------------------------------
# require_group_role()
# ---------------------------------------------------------------------------


async def test_group_role_accepts_exact_userinfo_entitlement(httpx_mock):
    httpx_mock.add_response(method="GET", url=USERINFO_URL, json=USERINFO)

    await security.require_group_role("access-token", sub=SUB, group=GROUP, role=ROLE)

    requests = httpx_mock.get_requests()
    assert len(requests) == 1
    assert requests[0].headers["Authorization"] == "Bearer access-token"
    assert checkin.group_entitlement(GROUP, ROLE) == REQUIRED_ENTITLEMENT


@pytest.mark.parametrize(
    "entitlement",
    [
        "urn:mace:egi.eu:group:vo.access.egi.eu:role=member#aai.egi.eu",
        "urn:mace:egi.eu:group:vo.eosc-data-commons.eu:role=vm_operator#aai.egi.eu",
        # Membership of a subgroup is not membership of its parent group.
        "urn:mace:egi.eu:group:vo.access.egi.eu:vm_operator:role=member#aai.egi.eu",
    ],
)
async def test_group_role_rejects_missing_or_different_entitlement(
    httpx_mock, entitlement
):
    httpx_mock.add_response(
        method="GET",
        url=USERINFO_URL,
        json={"sub": SUB, "eduperson_entitlement": [entitlement]},
    )

    with pytest.raises(HTTPException) as exc:
        await security.require_group_role(
            "access-token", sub=SUB, group=GROUP, role=ROLE
        )

    assert exc.value.status_code == 403
    assert GROUP in exc.value.detail
    assert ROLE in exc.value.detail


async def test_group_role_rejects_missing_entitlements(httpx_mock):
    httpx_mock.add_response(method="GET", url=USERINFO_URL, json={"sub": SUB})

    with pytest.raises(HTTPException) as exc:
        await security.require_group_role(
            "access-token", sub=SUB, group=GROUP, role=ROLE
        )

    assert exc.value.status_code == 403


async def test_group_role_rejects_userinfo_subject_mismatch(httpx_mock):
    httpx_mock.add_response(
        method="GET", url=USERINFO_URL, json={**USERINFO, "sub": "someone-else"}
    )

    with pytest.raises(HTTPException) as exc:
        await security.require_group_role(
            "access-token", sub=SUB, group=GROUP, role=ROLE
        )

    assert exc.value.status_code == 401


async def test_group_role_maps_rejected_token_to_401(httpx_mock):
    httpx_mock.add_response(method="GET", url=USERINFO_URL, status_code=401)

    with pytest.raises(HTTPException) as exc:
        await security.require_group_role(
            "access-token", sub=SUB, group=GROUP, role=ROLE
        )

    assert exc.value.status_code == 401


async def test_group_role_fails_closed_when_userinfo_is_unavailable(httpx_mock):
    httpx_mock.add_response(method="GET", url=USERINFO_URL, status_code=503)

    with pytest.raises(HTTPException) as exc:
        await security.require_group_role(
            "access-token", sub=SUB, group=GROUP, role=ROLE
        )

    assert exc.value.status_code == 503
    # Authorization is a single-shot probe, not a long retry loop before 202.
    assert len(httpx_mock.get_requests()) == 1


async def test_group_role_fails_closed_on_transport_error(httpx_mock):
    httpx_mock.add_exception(httpx.ConnectError("down"), url=USERINFO_URL)

    with pytest.raises(HTTPException) as exc:
        await security.require_group_role(
            "access-token", sub=SUB, group=GROUP, role=ROLE
        )

    assert exc.value.status_code == 503


async def test_group_role_fails_closed_on_malformed_userinfo(httpx_mock):
    httpx_mock.add_response(method="GET", url=USERINFO_URL, json=[])

    with pytest.raises(HTTPException) as exc:
        await security.require_group_role(
            "access-token", sub=SUB, group=GROUP, role=ROLE
        )

    assert exc.value.status_code == 503


# ---------------------------------------------------------------------------
# access_token_from_request()
# ---------------------------------------------------------------------------


def test_token_from_header(stub_request):
    req = stub_request(headers={"Authorization": "Bearer abc"})
    assert security.access_token_from_request(req) == "abc"


def test_token_from_cookie(stub_request):
    # The library sets the cookie value with the Bearer prefix.
    req = stub_request(cookies={security.SESSION_COOKIE: "Bearer abc"})
    assert security.access_token_from_request(req) == "abc"


def test_header_takes_precedence_over_cookie(stub_request):
    req = stub_request(
        headers={"Authorization": "Bearer header-token"},
        cookies={security.SESSION_COOKIE: "Bearer cookie-token"},
    )
    assert security.access_token_from_request(req) == "header-token"


def test_no_token_returns_none(stub_request):
    assert security.access_token_from_request(stub_request()) is None


# ---------------------------------------------------------------------------
# seam conformance — the fakes must keep implementing the contracts they
# substitute for, or test results stop saying anything about production.
# (isinstance on runtime-checkable protocols checks member presence,
# including properties; signature checking would need mypy in CI.)
# ---------------------------------------------------------------------------


def test_fake_jwks_conforms_to_the_key_source_seam(key):
    source = FakeJWKS(key)
    signing = source.get_signing_key_from_jwt("any-token")
    assert isinstance(source, JWKSSource)
    assert isinstance(signing, SigningKey)
