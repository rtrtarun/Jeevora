import base64
import hashlib
import secrets
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from jeevora.infrastructure.migrate import upgrade_schema
from jeevora.main import create_app
from jeevora.runtime import build_runtime
from tests.conftest import make_settings
from tests.support.fake_idp import SERVICE_CLIENT, SERVICE_SECRET, WEB_CLIENT, create_idp

REDIRECT = "http://localhost:5173/"


@dataclass
class Idp:
    issuer: str
    app: Any


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def idp() -> Iterator[Idp]:
    port = _free_port()
    issuer = f"http://127.0.0.1:{port}"
    app = create_idp(issuer, redirect_uris=(REDIRECT,))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield Idp(issuer, app)
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def api(idp: Idp, tmp_path: Path) -> Iterator[TestClient]:
    settings = make_settings(
        tmp_path,
        auth_mode="oidc",
        oidc_issuer=idp.issuer,
        oidc_audience="jeevora-api",
        oidc_jwks_url=f"{idp.issuer}/jwks.json",
        oidc_client_id=WEB_CLIENT,
    )
    rt = build_runtime(settings)
    upgrade_schema(rt.engine)
    with TestClient(create_app(runtime=rt)) as c:
        yield c


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _authorize(idp: Idp, challenge: str, user: str, state: str = "s1") -> str:
    r = httpx.get(
        f"{idp.issuer}/authorize",
        params={
            "client_id": WEB_CLIENT, "redirect_uri": REDIRECT, "response_type": "code", "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256", "login_hint": user, "scope": "openid profile",
        },
        follow_redirects=False,
    )  # fmt: skip
    assert r.status_code == 302
    query = parse_qs(urlparse(r.headers["location"]).query)
    assert query["state"] == [state]
    return query["code"][0]


def _exchange(idp: Idp, code: str, verifier: str) -> httpx.Response:
    return httpx.post(
        f"{idp.issuer}/token",
        data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "client_id": WEB_CLIENT,
            "code_verifier": verifier,
        },
    )  # fmt: skip


def test_public_auth_config_exposes_only_what_the_web_app_needs(api: TestClient, idp: Idp) -> None:
    body = api.get("/api/v1/auth/config").json()
    assert body == {
        "mode": "oidc", "issuer": idp.issuer, "audience": "jeevora-api", "clientId": WEB_CLIENT,
        "scopes": "openid profile",
    }  # fmt: skip


def test_demo_mode_advertises_demo_auth(client: TestClient) -> None:
    assert client.get("/api/v1/auth/config").json() == {"mode": "demo"}


def test_authorization_code_with_pkce_yields_a_token_the_api_accepts(api: TestClient, idp: Idp) -> None:
    verifier, challenge = _pkce()
    code = _authorize(idp, challenge, "clinician1")
    token = _exchange(idp, code, verifier).json()["access_token"]

    me = api.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json() == {"username": "clinician1", "roles": ["CLINICIAN"]}
    users = api.get("/api/v1/users", headers={"Authorization": f"Bearer {token}"}).json()
    assert [u["username"] for u in users["items"]] == ["clinician1"]  # provisioned on first sign-in


def test_pkce_binds_the_code_to_the_client_that_started_the_flow(api: TestClient, idp: Idp) -> None:
    verifier, challenge = _pkce()
    code = _authorize(idp, challenge, "coordinator1")
    stolen = _exchange(idp, code, _pkce()[0])
    assert stolen.status_code == 400 and stolen.json()["error"] == "invalid_grant"
    # The code is single-use: even the right verifier fails after a failed attempt.
    assert _exchange(idp, code, verifier).status_code == 400


def test_codes_cannot_be_replayed(idp: Idp) -> None:
    verifier, challenge = _pkce()
    code = _authorize(idp, challenge, "coordinator1")
    assert _exchange(idp, code, verifier).status_code == 200
    assert _exchange(idp, code, verifier).status_code == 400


def test_client_credentials_gives_service_integrations_a_token(api: TestClient, idp: Idp) -> None:
    r = httpx.post(
        f"{idp.issuer}/token", data={"grant_type": "client_credentials"}, auth=(SERVICE_CLIENT, SERVICE_SECRET)
    )
    token = r.json()["access_token"]
    h = {"Authorization": f"Bearer {token}"}
    assert api.get("/api/v1/me", headers=h).json()["roles"] == ["INTEGRATION"]
    created = api.post(
        "/api/v1/cases", headers=h,
        json={"syntheticPatientId": "SYN-OAUTH-1", "resultCategory": "ACTIONABLE_RESULT_A", "sourceSystem": "LAB-1"},
    )  # fmt: skip
    assert created.status_code == 201
    assert api.get("/api/v1/cases", headers=h).status_code == 403  # integration identities cannot read the queue


def test_bad_client_secret_gets_no_token(idp: Idp) -> None:
    r = httpx.post(f"{idp.issuer}/token", data={"grant_type": "client_credentials"}, auth=(SERVICE_CLIENT, "wrong"))
    assert r.status_code == 401


def test_expired_tokens_are_rejected_by_the_api(api: TestClient, idp: Idp) -> None:
    token = idp.app.state.mint("coordinator1", "coordinator1", ["COORDINATOR"], ttl=-120)
    r = api.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401 and r.json()["code"] == "UNAUTHENTICATED"


def test_the_api_refuses_tokens_signed_with_an_unknown_key(api: TestClient, idp: Idp) -> None:
    impostor = create_idp(idp.issuer)  # same issuer and audience, different signing key
    token = impostor.state.mint("clinician1", "clinician1", ["CLINICIAN"])
    assert api.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_demo_basic_credentials_do_not_work_in_oidc_mode(api: TestClient) -> None:
    assert api.get("/api/v1/me", auth=("coordinator1", "jeevora-test-password")).status_code == 401
