from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    egi_checkin_env: str = "dev"
    client_id: str = "client-oidc-dispatcher"
    client_secret: str = "secret-oidc-dispatcher"
    redirect_uri: str = ""
    cert_chain_file: str = ""
    private_key_file: str = ""
    host: str = ""
    git_repos: str = ""
    git_url_prefix: str = "/git"
    # Anonymous (unauthenticated) request endpoints /anon_requests/
    anonymous_requests_enabled: bool = True
    im_endpoint: str = ""
    im_cloud_provider: dict = {}
    # Read by app.celery.worker at import time; the ansible template always
    # rendered it but the repo-side Settings never declared it (importing
    # app.main with the repo config crashed with AttributeError).
    redis_port: int = 6379

    # Vault (EGI Secret Store) configuration
    vault_url: str = ""
    vault_jwt_mount: str = "jwt"
    vault_kv_mount: str = "secrets"
    vault_kv_version: int = 1
    vault_jwt_role: str = ""

    # VRE provider healthcheck (fail-fast when a provider is down)
    vre_healthcheck_enabled: bool = True
    vre_healthcheck_timeout: float = 3.0

    # Ed25519 private key (PEM) that signs the OCM shares sent to ScienceMesh
    ocm_signing_key_file: str = ""
    # Path of the JWK Set (the jwksUri in ocm.json) that publishes its public key
    ocm_jwks_path: str = "/.well-known/jwks.json"

    # Static VIP API key override for dev instances without vault access.
    # Empty means per-user vault lookup (production behavior).
    vip_api_key: str = ""

    # Per-user VRE credential store (v4 async-execution plan, D2): SQLite
    # file holding the refresh tokens captured at login for out-of-band
    # lifecycle cleanup (janitor reaps, orphan destroys).
    db_path: str = "dispatcher.db"

    # Logging configuration
    log_level: str = "INFO"
    log_format: str = "text"  # 'text' or 'json' for future expansion


settings = Settings()
