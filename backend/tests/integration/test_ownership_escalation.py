import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from jeevora.application.commands import CreateCaseCommand
from jeevora.domain.actor import Actor
from jeevora.domain.enums import Role, TaskStatus
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.models import CaseRecord, TaskItem, Team, TeamMember
from jeevora.infrastructure.tenancy import scope_session
from jeevora.runtime import Runtime
from jeevora.workflows.gap_detection import R_UNASSIGNED, GapDetectionService
from tests.conftest import PASSWORD, uow
from tests.support.api import Api

INTEG = Actor.of("integration1", Role.INTEGRATION)


@pytest.fixture
def api(client: TestClient) -> Api:
    return Api(client)


@pytest.fixture
def teams(rt: Runtime) -> Runtime:
    """A coordination team (lead coordinator2) and a clinical team, as the seeder creates them."""
    now = rt.clock.now()
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        coordination = Team(
            id=uuid.uuid4(), code="COORDINATION", name="Coordination", handles_role="COORDINATOR", created_at=now
        )
        clinical = Team(
            id=uuid.uuid4(), code="CLINICAL", name="Clinical review", handles_role="CLINICIAN", created_at=now
        )
        s.add_all([coordination, clinical])
        s.flush()
        for team, user, role in (
            (coordination, "coordinator1", "MEMBER"), (coordination, "coordinator2", "LEAD"),
            (clinical, "clinician1", "LEAD"), (clinical, "clinician2", "MEMBER"),
        ):  # fmt: skip
            s.add(TeamMember(team_id=team.id, username=user, team_role=role, added_at=now))
        s.commit()
    return rt


def _create(rt: Runtime, patient: str, owner: str | None = None) -> uuid.UUID:
    cmd = CreateCaseCommand(
        synthetic_patient_id=patient, result_category="ACTIONABLE_RESULT_A", source_system="OWN-LAB",
        external_event_id=f"O-{patient}", owner_id=owner,
    )  # fmt: skip
    with uow(rt) as svc:
        return svc.cases.create(cmd, INTEG).record.id


def test_new_cases_get_a_person_from_the_responsible_team_and_a_history_row(teams: Runtime, api: Api) -> None:
    cid = _create(teams, "SYN-O-1")
    case = api.case(str(cid))
    assert case["ownerTeam"] == "COORDINATION"
    assert case["ownerId"] in ("coordinator1", "coordinator2")
    history = api.get(f"/api/v1/cases/{cid}/ownership-history", "coordinator1")["items"]
    assert history[0]["basis"] == "ROLE_RULE" and history[0]["toTeam"] == "COORDINATION"
    assert history[0]["toOwnerId"] == case["ownerId"]


def test_manual_assignment_to_a_team_queue_is_owned_not_unassigned(teams: Runtime, api: Api) -> None:
    cid = _create(teams, "SYN-O-2")
    version = api.version(str(cid))
    body = {"teamCode": "CLINICAL", "reason": "Needs clinical triage first", "expectedVersion": version}
    api.post(f"/api/v1/cases/{cid}/assign", "coordinator1", body)
    case = api.case(str(cid))
    assert case["ownerTeam"] == "CLINICAL" and "ownerId" not in case
    assert any("team queue" in f for f in case["flagReasons"])
    assert str(cid) not in {
        c["id"] for c in api.get("/api/v1/cases?queue=UNASSIGNED&size=100", "coordinator1")["items"]
    }

    GapDetectionService(teams).run_once()
    with scope_session(teams.session_factory(), DEFAULT_ORG_ID) as s:
        rules = {t.rule_id for t in s.scalars(select(TaskItem).where(TaskItem.case_id == cid))}
    assert R_UNASSIGNED not in rules

    history = api.get(f"/api/v1/cases/{cid}/ownership-history", "coordinator1")["items"]
    assert history[-1]["basis"] == "MANUAL" and history[-1]["reason"] == "Needs clinical triage first"
    api.post(f"/api/v1/cases/{cid}/assign", "coordinator1", {"expectedVersion": api.version(str(cid))}, 400)


def test_a_case_with_neither_person_nor_team_is_still_unassigned(rt: Runtime, api: Api) -> None:
    cid = _create(rt, "SYN-O-3")
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        c = s.get(CaseRecord, cid)
        assert c is not None
        c.owner_id, c.owner_team_id = None, None
        s.commit()
    assert str(cid) in {c["id"] for c in api.get("/api/v1/cases?queue=UNASSIGNED&size=100", "coordinator1")["items"]}


def test_referral_handoff_is_recorded_with_the_receiving_party(teams: Runtime, api: Api) -> None:
    cid = str(_create(teams, "SYN-O-4"))
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator1", None, 201)
    api.post(f"/api/v1/drafts/{draft['id']}/approve", "coordinator1", {})
    api.act(cid, "coordinator1", {"action": "RECORD_ACKNOWLEDGEMENT", "reference": "ack:x"})
    api.act(cid, "clinician1", {"action": "RECORD_CLINICAL_DECISION", "decision": "REFERRAL", "note": "refer"})
    body = {"expectedVersion": api.version(cid), "receivingProviderId": "PROVIDER-NORTH"}
    api.post(f"/api/v1/cases/{cid}/referrals", "coordinator1", body, 201)
    items = api.get(f"/api/v1/cases/{cid}/ownership-history?size=100", "coordinator1")["items"]
    handoff = [h for h in items if h["basis"] == "REFERRAL_HANDOFF"]
    assert handoff and handoff[0]["externalParty"] == "PROVIDER-NORTH"
    assert [h["basis"] for h in items][0] == "ROLE_RULE"
    clinical = [h for h in items if h["toTeam"] == "CLINICAL"]
    assert clinical, "the clinical review stage hands the case to the clinical team"


def test_overdue_cases_climb_the_ladder_without_changing_the_owner(teams: Runtime, api: Api) -> None:
    teams.clock.set_offset(timedelta(hours=-49))  # due after 24h, so 25h overdue: level 1
    cid = _create(teams, "SYN-O-5")
    teams.clock.reset()
    owner = api.case(str(cid))["ownerId"]
    GapDetectionService(teams).run_once()
    case = api.case(str(cid))
    assert case["escalationLevel"] == 1 and case["ownerId"] == owner

    with scope_session(teams.session_factory(), DEFAULT_ORG_ID) as s:
        open_tasks = {t.rule_id: t for t in s.scalars(select(TaskItem).where(TaskItem.case_id == cid))}
    level1 = open_tasks["R-ESCALATION-1"]
    assert level1.assigned_owner_id == "coordinator2"  # lead of the COORDINATION team
    assert "R-ESCALATION-2" not in open_tasks
    events = [e["eventType"] for e in api.get(f"/api/v1/cases/{cid}/timeline?size=200", "coordinator1")["items"]]
    assert "ESCALATED" in events

    teams.clock.set_offset(timedelta(hours=-100))  # now 76h overdue: level 2 goes to an administrator
    cid2 = _create(teams, "SYN-O-6")
    teams.clock.reset()
    GapDetectionService(teams).run_once()
    assert api.case(str(cid2))["escalationLevel"] == 2
    with scope_session(teams.session_factory(), DEFAULT_ORG_ID) as s:
        level2 = s.scalars(select(TaskItem).where(TaskItem.case_id == cid2, TaskItem.rule_id == "R-ESCALATION-2")).one()
    assert level2.assigned_owner_id == "admin1"


def test_escalation_clears_when_the_case_moves_on(teams: Runtime, api: Api) -> None:
    teams.clock.set_offset(timedelta(hours=-60))
    cid = _create(teams, "SYN-O-7")
    teams.clock.reset()
    GapDetectionService(teams).run_once()
    assert api.case(str(cid))["escalationLevel"] >= 1
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator1", None, 201)
    api.post(f"/api/v1/drafts/{draft['id']}/approve", "coordinator1", {})
    assert api.case(str(cid))["escalationLevel"] == 0
    GapDetectionService(teams).run_once()
    with scope_session(teams.session_factory(), DEFAULT_ORG_ID) as s:
        escalations = [
            t
            for t in s.scalars(select(TaskItem).where(TaskItem.case_id == cid))
            if (t.rule_id or "").startswith("R-ESC")
        ]
    assert escalations and all(t.status == TaskStatus.DONE for t in escalations)


def test_only_administrators_manage_teams_and_teams_are_organisation_scoped(rt: Runtime, client: TestClient) -> None:
    auth_admin, auth_coord = ("admin1", PASSWORD), ("coordinator1", PASSWORD)
    body = {"code": "OUTREACH", "name": "Patient outreach", "handlesRole": "COORDINATOR"}
    assert client.post("/api/v1/teams", json=body, auth=auth_coord).status_code == 403
    created = client.post("/api/v1/teams", json=body, auth=auth_admin)
    assert created.status_code == 201, created.text
    assert client.post("/api/v1/teams", json=body, auth=auth_admin).status_code == 409
    member = client.post(
        "/api/v1/teams/OUTREACH/members", json={"username": "coordinator1", "lead": True}, auth=auth_admin
    )
    assert member.status_code == 200 and member.json()["leads"] == ["coordinator1"]
    bad = client.post("/api/v1/teams/OUTREACH/members", json={"username": "nobody-here"}, auth=auth_admin)
    assert bad.status_code == 400
    listed = client.get("/api/v1/teams", auth=auth_coord).json()
    assert [t["code"] for t in listed["items"]] == ["OUTREACH"]
