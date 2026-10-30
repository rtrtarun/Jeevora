import uuid

import pytest
from fastapi.testclient import TestClient

from jeevora.application.commands import CreateCaseCommand
from jeevora.domain.actor import Actor
from jeevora.domain.enums import Role
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.models import Team, TeamMember
from jeevora.infrastructure.tenancy import scope_session
from jeevora.runtime import Runtime
from tests.conftest import PASSWORD, uow
from tests.support.api import Api

INTEG = Actor.of("integration1", Role.INTEGRATION)


@pytest.fixture
def api(client: TestClient) -> Api:
    return Api(client)


@pytest.fixture
def two_teams(rt: Runtime) -> Runtime:
    """coordinator1 is in COORDINATION; coordinator2 is in an unrelated OUTREACH team."""
    now = rt.clock.now()
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        coordination = Team(
            id=uuid.uuid4(), code="COORDINATION", name="Coordination", handles_role="COORDINATOR", created_at=now
        )
        outreach = Team(id=uuid.uuid4(), code="OUTREACH", name="Outreach", created_at=now)
        s.add_all([coordination, outreach])
        s.flush()
        s.add(TeamMember(team_id=coordination.id, username="coordinator1", team_role="LEAD", added_at=now))
        s.add(TeamMember(team_id=outreach.id, username="coordinator2", team_role="MEMBER", added_at=now))
        s.commit()
    return rt


def _case(rt: Runtime, patient: str, owner: str = "coordinator1") -> str:
    cmd = CreateCaseCommand(
        synthetic_patient_id=patient, result_category="ACTIONABLE_RESULT_A", source_system="TEAM-LAB",
        external_event_id=f"T-{patient}", owner_id=owner,
    )  # fmt: skip
    with uow(rt) as svc:
        return str(svc.cases.create(cmd, INTEG).record.id)


def test_staff_outside_the_responsible_team_cannot_change_the_case(two_teams: Runtime, api: Api) -> None:
    cid = _case(two_teams, "SYN-S-1")  # owned by coordinator1, team COORDINATION
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator1", None, 201)
    refused = api.post(f"/api/v1/drafts/{draft['id']}/approve", "coordinator2", {}, 403)
    assert refused["code"] == "FORBIDDEN"
    api.act(cid, "coordinator2", {"action": "RETRY_NOTIFICATION"}, 403)
    api.post(f"/api/v1/cases/{cid}/tasks", "coordinator2", {"description": "chase"}, 403)
    api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator2", None, 403)
    # The denial is audited by the API layer.
    audit = str(api.get(f"/api/v1/cases/{cid}/audit?size=200", "admin1"))
    assert "ACCESS_DENIED" in audit
    # A member can; so can an organisation-wide role.
    api.post(f"/api/v1/drafts/{draft['id']}/approve", "coordinator1", {})
    body = {"ownerId": "coordinator2", "expectedVersion": api.version(cid)}
    api.post(f"/api/v1/cases/{cid}/assign", "admin1", body)


def test_reads_stay_shared_by_default(two_teams: Runtime, api: Api) -> None:
    cid = _case(two_teams, "SYN-S-2")
    assert api.get(f"/api/v1/cases/{cid}", "coordinator2")["caseView"]["id"] == cid
    assert cid in {c["id"] for c in api.get("/api/v1/cases?size=100", "coordinator2")["items"]}


def test_a_task_assignment_grants_access_to_that_one_case(two_teams: Runtime, api: Api) -> None:
    cid = _case(two_teams, "SYN-S-3")
    api.post(
        f"/api/v1/cases/{cid}/tasks", "coordinator1", {"description": "call", "assignedOwnerId": "coordinator2"}, 201
    )
    api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator2", None, 201)


def test_unteamed_cases_stay_open_to_all_staff(rt: Runtime, api: Api) -> None:
    cid = _case(rt, "SYN-S-4")  # no teams exist in this deployment
    api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator2", None, 201)


def test_scoping_can_be_turned_off(tmp_path: object) -> None:
    from pathlib import Path

    from jeevora.infrastructure.migrate import upgrade_schema
    from jeevora.main import create_app
    from jeevora.runtime import build_runtime
    from tests.conftest import make_settings

    path = Path(str(tmp_path))
    rt = build_runtime(make_settings(path, team_scoping="off"))
    upgrade_schema(rt.engine)
    now = rt.clock.now()
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        from jeevora.security.users import UserDirectory

        UserDirectory(s).ensure_demo_users(now)
        team = Team(id=uuid.uuid4(), code="ONLY", name="Only", handles_role="COORDINATOR", created_at=now)
        s.add(team)
        s.flush()
        s.add(TeamMember(team_id=team.id, username="coordinator1", team_role="MEMBER", added_at=now))
        s.commit()
    cid = _case(rt, "SYN-S-5")
    with TestClient(create_app(runtime=rt)) as client:
        assert Api(client).post(f"/api/v1/cases/{cid}/draft-communication", "coordinator2", None, 201)


def test_read_write_scoping_hides_other_teams_cases(tmp_path: object) -> None:
    from pathlib import Path

    from jeevora.infrastructure.migrate import upgrade_schema
    from jeevora.main import create_app
    from jeevora.runtime import build_runtime
    from jeevora.security.users import UserDirectory
    from tests.conftest import make_settings

    rt = build_runtime(make_settings(Path(str(tmp_path)), team_scoping="read_write"))
    upgrade_schema(rt.engine)
    now = rt.clock.now()
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        UserDirectory(s).ensure_demo_users(now)
        mine = Team(id=uuid.uuid4(), code="MINE", name="Mine", handles_role="COORDINATOR", created_at=now)
        other = Team(id=uuid.uuid4(), code="OTHER", name="Other", created_at=now)
        s.add_all([mine, other])
        s.flush()
        s.add(TeamMember(team_id=mine.id, username="coordinator1", team_role="MEMBER", added_at=now))
        s.add(TeamMember(team_id=other.id, username="coordinator2", team_role="MEMBER", added_at=now))
        s.commit()
    cid = _case(rt, "SYN-S-6")
    with TestClient(create_app(runtime=rt)) as client:
        assert client.get(f"/api/v1/cases/{cid}", auth=("coordinator1", PASSWORD)).status_code == 200
        assert client.get(f"/api/v1/cases/{cid}", auth=("coordinator2", PASSWORD)).status_code == 404
        assert client.get(f"/api/v1/cases/{cid}/timeline", auth=("coordinator2", PASSWORD)).status_code == 404
        listed = client.get("/api/v1/cases?size=100", auth=("coordinator2", PASSWORD)).json()["items"]
        assert cid not in {c["id"] for c in listed}
        assert client.get(f"/api/v1/cases/{cid}", auth=("admin1", PASSWORD)).status_code == 200
