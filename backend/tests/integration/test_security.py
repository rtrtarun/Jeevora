import time
from types import SimpleNamespace
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import text

from jeevora.infrastructure.migrate import upgrade_schema
from jeevora.main import create_app
from jeevora.runtime import build_runtime
from tests.conftest import PASSWORD, make_settings
from tests.support import pg

ISSUER = "https://idp.example"
AUDIENCE = "jeevora-api"


def test_security_headers_and_correlation_id_on_every_response(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-correlation-id"]


def test_oversized_request_bodies_are_rejected(tmp_path: Any) -> None:
    settings = make_settings(tmp_path, max_request_bytes=200)
    rt = build_runtime(settings)
    upgrade_schema(rt.engine)
    with TestClient(create_app(runtime=rt)) as c:
        r = c.post("/api/v1/cases", json={"note": "x" * 1000}, auth=("integration1", PASSWORD))
    assert r.status_code == 413
    assert r.json()["code"] == "PAYLOAD_TOO_LARGE"


def test_untrusted_hosts_are_refused_but_probes_are_allowed(tmp_path: Any) -> None:
    settings = make_settings(tmp_path, trusted_hosts=["api.example.org"])
    rt = build_runtime(settings)
    upgrade_schema(rt.engine)
    with TestClient(create_app(runtime=rt), base_url="http://evil.example") as c:
        assert c.get("/api/v1/me", auth=("coordinator1", PASSWORD)).status_code == 400
        assert c.get("/health").status_code == 200
    with TestClient(create_app(runtime=rt), base_url="http://api.example.org") as c:
        assert c.get("/api/v1/me", auth=("coordinator1", PASSWORD)).status_code == 200


def test_readiness_reports_schema_state(client: TestClient, tmp_path: Any) -> None:
    assert client.get("/ready").json() == {"status": "UP"}
    assert client.get("/version").json()["service"] == "jeevora-api"
    # A database that has not been migrated must not receive traffic.
    unmigrated = build_runtime(
        make_settings(
            tmp_path, database_url=f"sqlite:///{tmp_path / 'blank.db'}", auto_migrate=False,
            auth_mode="oidc", oidc_issuer=ISSUER, oidc_audience=AUDIENCE, oidc_jwks_url=f"{ISSUER}/jwks",
        )
    )  # fmt: skip
    with TestClient(create_app(runtime=unmigrated)) as blank:
        assert blank.get("/ready").status_code == 503
        assert blank.get("/health").status_code == 200


def test_readiness_survives_a_rollback_but_not_a_missing_migration(client: TestClient, rt: Any) -> None:
    """After a rollback the database is ahead of the build: that is ready. A database that is behind is not."""

    # The application role may not touch the migration table (PostgreSQL), so change it as the schema owner.
    owner = pg.admin_engine(str(rt.engine.url.database)) if pg.enabled() else rt.engine

    def stamp(revision: str) -> None:
        with owner.begin() as conn:
            conn.execute(text("UPDATE alembic_version SET version_num = :v"), {"v": revision})

    with owner.connect() as conn:
        head = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    try:
        stamp("9999")  # a revision from a newer release, unknown to this build
        newer = client.get("/ready")
        assert newer.status_code == 200 and newer.json()["schema"] == "newer than this build"
        rt.settings.allow_newer_schema = False
        assert client.get("/ready").status_code == 503
        rt.settings.allow_newer_schema = True
        stamp("0001")  # a known but older revision: the migration has not been applied
        assert client.get("/ready").status_code == 503
    finally:
        rt.settings.allow_newer_schema = True
        stamp(head)


@pytest.fixture(scope="module")
def keys() -> Any:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return SimpleNamespace(private=private, other=other)


@pytest.fixture
def oidc_client(tmp_path: Any, keys: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(
        jwt.PyJWKClient,
        "get_signing_key_from_jwt",
        lambda self, token: SimpleNamespace(key=keys.private.public_key()),
    )
    settings = make_settings(
        tmp_path, auth_mode="oidc", oidc_issuer=ISSUER, oidc_audience=AUDIENCE, oidc_jwks_url=f"{ISSUER}/jwks"
    )
    rt = build_runtime(settings)
    upgrade_schema(rt.engine)
    with TestClient(create_app(runtime=rt)) as c:
        yield c


def _token(key: Any, **overrides: Any) -> str:
    claims: dict[str, Any] = {
        "iss": ISSUER, "aud": AUDIENCE, "sub": "u-1", "exp": int(time.time()) + 300,
        "preferred_username": "dr.lee@example.org", "name": "Dr Lee", "roles": ["clinician"],
    }  # fmt: skip
    claims.update(overrides)
    return jwt.encode(claims, key, algorithm="RS256")


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_oidc_accepts_a_valid_token_and_provisions_the_user(oidc_client: TestClient, keys: Any) -> None:
    h = _bearer(_token(keys.private))
    me = oidc_client.get("/api/v1/me", headers=h)
    assert me.status_code == 200
    assert me.json() == {"username": "dr.lee@example.org", "roles": ["CLINICIAN"]}
    users = oidc_client.get("/api/v1/users", headers=h).json()
    assert [u["username"] for u in users["items"]] == ["dr.lee@example.org"]


@pytest.mark.parametrize(
    "overrides",
    [{"exp": 1}, {"aud": "someone-else"}, {"iss": "https://evil.example"}],
)
def test_oidc_rejects_invalid_claims(oidc_client: TestClient, keys: Any, overrides: dict[str, Any]) -> None:
    r = oidc_client.get("/api/v1/me", headers=_bearer(_token(keys.private, **overrides)))
    assert r.status_code == 401 and r.json()["code"] == "UNAUTHENTICATED"


def test_oidc_rejects_wrong_signature_missing_token_and_demo_credentials(oidc_client: TestClient, keys: Any) -> None:
    assert oidc_client.get("/api/v1/me", headers=_bearer(_token(keys.other))).status_code == 401
    assert oidc_client.get("/api/v1/me").status_code == 401
    assert oidc_client.get("/api/v1/me", auth=("coordinator1", PASSWORD)).status_code == 401


def test_oidc_user_without_known_roles_is_authenticated_but_not_authorised(oidc_client: TestClient, keys: Any) -> None:
    h = _bearer(_token(keys.private, roles=["unknown-role"]))
    assert oidc_client.get("/api/v1/me", headers=h).json()["roles"] == []
    assert oidc_client.get("/api/v1/cases", headers=h).status_code == 403


AUTH0_NS = "https://jeevora.example/"


@pytest.mark.parametrize("configured_issuer", ["https://tenant.eu.auth0.com/", "https://tenant.eu.auth0.com"])
def test_auth0_style_access_tokens_are_accepted(
    tmp_path: Any, keys: Any, monkeypatch: pytest.MonkeyPatch, configured_issuer: str
) -> None:
    """Auth0: issuer ends in a slash, aud is a list, roles/username are namespaced custom claims, sub is 'auth0|...'."""
    monkeypatch.setattr(
        jwt.PyJWKClient,
        "get_signing_key_from_jwt",
        lambda self, token: SimpleNamespace(key=keys.private.public_key()),
    )
    settings = make_settings(
        tmp_path,
        auth_mode="oidc",
        oidc_issuer=configured_issuer,
        oidc_audience="https://api.jeevora.example",
        oidc_jwks_url="https://tenant.eu.auth0.com/.well-known/jwks.json",
        oidc_roles_claim=f"{AUTH0_NS}roles",
        oidc_username_claim=f"{AUTH0_NS}username",
    )
    rt = build_runtime(settings)
    upgrade_schema(rt.engine)
    token = jwt.encode(
        {
            "iss": "https://tenant.eu.auth0.com/",
            "aud": ["https://api.jeevora.example", "https://tenant.eu.auth0.com/userinfo"],
            "sub": "auth0|64f0c0ffee",
            "exp": int(time.time()) + 300,
            "azp": "spa-client-id",
            "scope": "openid profile",
            f"{AUTH0_NS}roles": ["Clinician"],
            f"{AUTH0_NS}username": "dr.lee@example.org",
        },
        keys.private,
        algorithm="RS256",
    )
    with TestClient(create_app(runtime=rt)) as c:
        h = _bearer(token)
        assert c.get("/api/v1/me", headers=h).json() == {"username": "dr.lee@example.org", "roles": ["CLINICIAN"]}
        assert c.get("/api/v1/auth/config").json()["audience"] == "https://api.jeevora.example"


def test_auth0_subject_is_a_valid_owner_id_when_no_username_claim_is_set() -> None:
    from jeevora.application.commands import AssignCommand

    AssignCommand(owner_id="auth0|64f0c0ffee", expected_version=1)
