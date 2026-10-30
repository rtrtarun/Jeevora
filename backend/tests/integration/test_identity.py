"""Identity: claim-to-organisation mapping and the joiner/leaver switch (plan item P1.10)."""

import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import select

from jeevora.application.commands import CreateCaseCommand
from jeevora.domain.actor import Actor
from jeevora.domain.enums import Role
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.models import AuditEvent, TaskItem
from jeevora.infrastructure.tenancy import scope_session
from jeevora.main import create_app
from jeevora.runtime import Runtime, build_runtime
from jeevora.workflows.gap_detection import R_UNASSIGNED, GapDetectionService
from tests.conftest import PASSWORD, make_settings, uow
from tests.support.orgs import ORG_B, add_organization

ISSUER = "https://tenant.example.auth0.com/"
AUDIENCE = "https://api.jeevora.example"
NS = "https://jeevora.example/"


@pytest.fixture(scope="module")
def key() -> Any:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _token(key: Any, username: str, roles: list[str], org: str | None = "default", **extra: Any) -> str:
    claims: dict[str, Any] = {
        "iss": ISSUER, "aud": AUDIENCE, "sub": f"auth0|{username}", "exp": int(time.time()) + 300,
        f"{NS}username": username, f"{NS}roles": roles, "name": username,
    }  # fmt: skip
    if org is not None:
        claims[f"{NS}org"] = org
    claims.update(extra)
    return jwt.encode(claims, key, algorithm="RS256")


def _h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def mapped(tmp_path: Any, key: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Runtime]]:
    monkeypatch.setattr(
        jwt.PyJWKClient, "get_signing_key_from_jwt", lambda self, token: SimpleNamespace(key=key.public_key())
    )
    settings = make_settings(
        tmp_path, auth_mode="oidc", oidc_issuer=ISSUER, oidc_audience=AUDIENCE, oidc_jwks_url=f"{ISSUER}jwks",
        oidc_roles_claim=f"{NS}roles", oidc_username_claim=f"{NS}username", oidc_org_claim=f"{NS}org",
    )  # fmt: skip
    rt = build_runtime(settings)
    from jeevora.infrastructure.migrate import upgrade_schema

    upgrade_schema(rt.engine)
    add_organization(rt, ORG_B, "org-b", "Organisation B (synthetic)")
    with TestClient(create_app(runtime=rt)) as c:
        yield c, rt


def test_the_organisation_claim_decides_which_organisation_a_new_user_joins(
    mapped: tuple[TestClient, Runtime], key: Any
) -> None:
    client, rt = mapped
    assert client.get("/api/v1/me", headers=_h(_token(key, "ann", ["coordinator"], "org-b"))).status_code == 200
    assert client.get("/api/v1/me", headers=_h(_token(key, "bob", ["coordinator"], "default"))).status_code == 200
    with rt.session_factory() as s:
        from jeevora.infrastructure.models import AppUser

        orgs = {u.username: u.org_id for u in s.scalars(select(AppUser))}
    assert orgs["ann"] == ORG_B and orgs["bob"] == DEFAULT_ORG_ID


def test_users_of_different_organisations_do_not_see_each_others_cases(
    mapped: tuple[TestClient, Runtime], key: Any
) -> None:
    client, rt = mapped
    with scope_session(rt.session_factory(), ORG_B) as s:
        from jeevora.application.services import Services

        Services(s, rt).cases.create(
            CreateCaseCommand(
                synthetic_patient_id="SYN-ID-1", result_category="ACTIONABLE_RESULT_A", source_system="ID-LAB",
                external_event_id="E-1",
            ),
            Actor.of("feed", Role.INTEGRATION, org_id=ORG_B),
        )  # fmt: skip
        s.commit()
    ann = client.get("/api/v1/cases", headers=_h(_token(key, "ann", ["coordinator"], "org-b"))).json()
    bob = client.get("/api/v1/cases", headers=_h(_token(key, "bob", ["coordinator"], "default"))).json()
    assert ann["total"] == 1 and bob["total"] == 0


@pytest.mark.parametrize("org", ["no-such-org", "", None, "ORG-B "])
def test_a_token_without_a_known_organisation_is_refused_when_mapping_is_on(
    mapped: tuple[TestClient, Runtime], key: Any, org: str | None
) -> None:
    client, _ = mapped
    r = client.get("/api/v1/me", headers=_h(_token(key, "carl", ["coordinator"], org)))
    if org == "ORG-B ":
        assert r.status_code == 200  # codes are case-insensitive and trimmed
    else:
        assert r.status_code == 403 and r.json()["code"] == "UNKNOWN_ORGANISATION"


def test_a_token_cannot_move_an_existing_user_to_another_organisation(
    mapped: tuple[TestClient, Runtime], key: Any
) -> None:
    client, _ = mapped
    assert client.get("/api/v1/me", headers=_h(_token(key, "dana", ["coordinator"], "default"))).status_code == 200
    moved = client.get("/api/v1/me", headers=_h(_token(key, "dana", ["coordinator"], "org-b")))
    assert moved.status_code == 403 and moved.json()["code"] == "ORGANISATION_MISMATCH"


def test_a_deactivated_user_is_locked_out_even_with_a_valid_token_and_stays_out(
    mapped: tuple[TestClient, Runtime], key: Any
) -> None:
    client, _ = mapped
    admin = _h(_token(key, "root", ["admin"]))
    leaver = _h(_token(key, "erin", ["coordinator"]))
    assert client.get("/api/v1/me", headers=leaver).status_code == 200
    off = client.post("/api/v1/users/erin/deactivate", headers=admin)
    assert off.status_code == 200 and off.json()["active"] is False
    for _ in range(2):  # signing in again must not bring the account back
        r = client.get("/api/v1/me", headers=leaver)
        assert r.status_code == 403 and r.json()["code"] == "ACCOUNT_DISABLED"
    on = client.post("/api/v1/users/erin/activate", headers=admin)
    assert on.status_code == 200 and on.json()["active"] is True
    assert client.get("/api/v1/me", headers=leaver).status_code == 200


def test_user_management_is_for_administrators_of_the_same_organisation(client: TestClient, two_orgs: Runtime) -> None:
    admin = ("admin1", PASSWORD)
    assert client.post("/api/v1/users/coordinator2/deactivate", auth=("coordinator1", PASSWORD)).status_code == 403
    assert client.post("/api/v1/users/orgb-coord/deactivate", auth=admin).status_code == 404  # other organisation
    assert client.post("/api/v1/users/no-such-user/deactivate", auth=admin).status_code == 404
    me = client.post("/api/v1/users/admin1/deactivate", auth=admin)
    assert me.status_code == 409 and me.json()["code"] == "CANNOT_DEACTIVATE_SELF"
    assert client.post("/api/v1/users/bad%20name/deactivate", auth=admin).status_code in (404, 422, 400)


def test_demo_sign_in_stops_working_for_a_deactivated_user_and_the_change_is_audited(
    client: TestClient, rt: Runtime
) -> None:
    admin = ("admin1", PASSWORD)
    assert client.get("/api/v1/me", auth=("coordinator2", PASSWORD)).status_code == 200
    assert client.post("/api/v1/users/coordinator2/deactivate", auth=admin).status_code == 200
    assert client.get("/api/v1/me", auth=("coordinator2", PASSWORD)).status_code == 401
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        actions = [a for (a,) in s.execute(select(AuditEvent.action).order_by(AuditEvent.seq))]
    assert actions == ["USER_DEACTIVATED"]


def test_cases_owned_by_a_leaver_are_counted_and_raised_as_unassigned(client: TestClient, rt: Runtime) -> None:
    with uow(rt) as svc:
        case = svc.cases.create(
            CreateCaseCommand(
                synthetic_patient_id="SYN-LEAVER-1", result_category="ACTIONABLE_RESULT_A", source_system="ID-LAB",
                external_event_id="E-LEAVER", owner_id="coordinator2",
            ),
            Actor.of("feed", Role.INTEGRATION),
        )  # fmt: skip
        case_id = case.record.id
    GapDetectionService(rt).run_once()
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        rules = {t.rule_id for t in s.scalars(select(TaskItem).where(TaskItem.case_id == case_id))}
    assert R_UNASSIGNED not in rules, "an active owner means the case is not unassigned"

    off = client.post("/api/v1/users/coordinator2/deactivate", auth=("admin1", PASSWORD)).json()
    assert off["openCasesOwned"] == 1
    GapDetectionService(rt).run_once()
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        tasks = list(s.scalars(select(TaskItem).where(TaskItem.case_id == case_id, TaskItem.rule_id == R_UNASSIGNED)))
    assert len(tasks) == 1 and "no longer active" in (tasks[0].description or "")
