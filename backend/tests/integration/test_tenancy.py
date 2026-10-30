import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from jeevora.application.commands import CreateCaseCommand
from jeevora.domain.actor import Actor
from jeevora.domain.enums import Role
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.models import AuditEvent, CaseRecord, TaskItem
from jeevora.infrastructure.tenancy import TenantScopeError, scope_session
from jeevora.runtime import Runtime
from jeevora.workflows.gap_detection import GapDetectionService
from tests.conftest import PASSWORD, uow
from tests.support import pg
from tests.support.orgs import ORG_B

INTEG_A = Actor.of("integration1", Role.INTEGRATION)
INTEG_B = Actor.of("orgb-integration", Role.INTEGRATION, org_id=ORG_B)


def _create(rt: Runtime, actor: Actor, patient: str, event_id: str = "EVT-1") -> uuid.UUID:
    cmd = CreateCaseCommand(
        synthetic_patient_id=patient, result_category="ACTIONABLE_RESULT_A", source_system="TENANT-LAB",
        external_event_id=event_id,
    )  # fmt: skip
    with scope_session(rt.session_factory(), actor.org_id) as s:
        from jeevora.application.services import Services

        svc = Services(s, rt)
        case_id = svc.cases.create(cmd, actor).record.id
        s.commit()
    return case_id


def test_session_without_a_scope_cannot_read_tenant_data(rt: Runtime) -> None:
    with rt.session_factory() as s, pytest.raises(TenantScopeError):
        s.scalars(select(CaseRecord)).all()


def test_session_without_a_scope_cannot_write_tenant_data(two_orgs: Runtime) -> None:
    with two_orgs.session_factory() as s:
        s.add(AuditEvent(id=uuid.uuid4(), action="X", occurred_at=two_orgs.clock.now()))
        with pytest.raises(TenantScopeError):
            s.flush()


def test_unscoped_opt_out_is_an_application_level_switch_only(two_orgs: Runtime) -> None:
    """On SQLite the opt-out sees every organisation. On PostgreSQL the database layer does not honour it."""
    a = _create(two_orgs, INTEG_A, "SYN-T-1")
    b = _create(two_orgs, INTEG_B, "SYN-T-2")
    with two_orgs.session_factory() as s:
        s.info["unscoped"] = True
        seen = {c.id for c in s.scalars(select(CaseRecord))}
    assert seen == (set() if pg.enabled() else {a, b})


def test_a_scoped_session_only_sees_its_own_organisation(two_orgs: Runtime) -> None:
    a = _create(two_orgs, INTEG_A, "SYN-T-1")
    b = _create(two_orgs, INTEG_B, "SYN-T-2")
    with scope_session(two_orgs.session_factory(), DEFAULT_ORG_ID) as s:
        assert {c.id for c in s.scalars(select(CaseRecord))} == {a}
        assert s.get(CaseRecord, b) is None
    with scope_session(two_orgs.session_factory(), ORG_B) as s:
        assert {c.id for c in s.scalars(select(CaseRecord))} == {b}
        assert s.get(CaseRecord, a) is None


def test_new_rows_are_stamped_and_cross_organisation_writes_are_rejected(two_orgs: Runtime) -> None:
    b = _create(two_orgs, INTEG_B, "SYN-T-2")
    with scope_session(two_orgs.session_factory(), ORG_B) as s:
        assert s.get(CaseRecord, b).org_id == ORG_B  # type: ignore[union-attr]
        assert {e.org_id for e in s.scalars(select(AuditEvent).where(AuditEvent.case_id == b))} == {ORG_B}
    with scope_session(two_orgs.session_factory(), DEFAULT_ORG_ID) as s:
        s.add(AuditEvent(id=uuid.uuid4(), org_id=ORG_B, action="X", occurred_at=two_orgs.clock.now()))
        with pytest.raises(TenantScopeError):
            s.flush()


def test_external_event_ids_are_unique_per_organisation_not_globally(two_orgs: Runtime) -> None:
    a1 = _create(two_orgs, INTEG_A, "SYN-T-1", "SAME-EVENT")
    b1 = _create(two_orgs, INTEG_B, "SYN-T-2", "SAME-EVENT")
    a2 = _create(two_orgs, INTEG_A, "SYN-T-1", "SAME-EVENT")
    assert a1 != b1
    assert a1 == a2  # still idempotent inside one organisation


def test_new_cases_are_pinned_to_the_stored_workflow_definition(rt: Runtime) -> None:
    with uow(rt) as svc:
        cmd = CreateCaseCommand(
            synthetic_patient_id="SYN-T-9", result_category="ACTIONABLE_RESULT_A", source_system="TENANT-LAB",
            external_event_id="PIN-1",
        )  # fmt: skip
        record = svc.cases.create(cmd, INTEG_A).record
        assert record.workflow_definition_id == svc.rt.policy.definition_id is not None


def test_api_never_returns_another_organisations_cases(two_orgs: Runtime, client: TestClient) -> None:
    a = _create(two_orgs, INTEG_A, "SYN-T-1")
    b = _create(two_orgs, INTEG_B, "SYN-T-2")
    org_a = ("coordinator1", PASSWORD)
    org_b = ("orgb-coord", PASSWORD)

    listed_a = {c["id"] for c in client.get("/api/v1/cases?size=100", auth=org_a).json()["items"]}
    listed_b = {c["id"] for c in client.get("/api/v1/cases?size=100", auth=org_b).json()["items"]}
    assert str(a) in listed_a and str(b) not in listed_a
    assert listed_b == {str(b)}

    for path in ("", "/timeline"):
        assert client.get(f"/api/v1/cases/{b}{path}", auth=org_a).status_code == 404
        assert client.get(f"/api/v1/cases/{a}{path}", auth=org_b).status_code == 404

    assert client.post(f"/api/v1/cases/{b}/ai-summary", auth=org_a).status_code == 404
    assert client.post(f"/api/v1/cases/{b}/closure-check", auth=org_a).status_code == 404


def test_users_lists_and_owner_assignment_stay_inside_the_organisation(two_orgs: Runtime, client: TestClient) -> None:
    names_a = {u["username"] for u in client.get("/api/v1/users", auth=("coordinator1", PASSWORD)).json()["items"]}
    names_b = {u["username"] for u in client.get("/api/v1/users", auth=("orgb-coord", PASSWORD)).json()["items"]}
    assert "orgb-coord" not in names_a and "coordinator1" not in names_b
    assert names_b == {"orgb-coord", "orgb-clin"}

    b = _create(two_orgs, INTEG_B, "SYN-T-2")
    case_b = client.get(f"/api/v1/cases/{b}", auth=("orgb-coord", PASSWORD)).json()["caseView"]
    assert case_b["ownerId"] == "orgb-coord"  # auto-assignment only considers the case's own organisation
    cross = client.post(
        f"/api/v1/cases/{b}/assign",
        json={"ownerId": "coordinator1", "expectedVersion": case_b["version"]},
        auth=("orgb-coord", PASSWORD),
    )
    assert cross.status_code in (400, 404, 409, 422)


def test_gap_detection_evaluates_every_organisation_with_that_organisations_scope(two_orgs: Runtime) -> None:
    b = _create(two_orgs, INTEG_B, "SYN-T-2")
    with scope_session(two_orgs.session_factory(), ORG_B) as s:
        s.get(CaseRecord, b).owner_id = None  # type: ignore[union-attr]
        s.commit()
    summary = GapDetectionService(two_orgs).run_once()
    assert summary.evaluated >= 1
    with scope_session(two_orgs.session_factory(), ORG_B) as s:
        tasks = list(s.scalars(select(TaskItem).where(TaskItem.case_id == b)))
        assert tasks and {t.org_id for t in tasks} == {ORG_B}
        assert {e.org_id for e in s.scalars(select(AuditEvent).where(AuditEvent.case_id == b))} == {ORG_B}


def test_page_totals_count_only_the_callers_organisation(two_orgs: Runtime) -> None:
    """The `total` of a paginated list is a count too: it must not reveal how much data other organisations hold."""
    from jeevora.application.commands import RecordConsentCommand
    from jeevora.application.services import Services
    from jeevora.domain.enums import ConsentPurpose

    for actor, patients in ((INTEG_A, ("SYN-P-1",)), (INTEG_B, ("SYN-P-2", "SYN-P-3", "SYN-P-4"))):
        with scope_session(two_orgs.session_factory(), actor.org_id) as s:
            svc = Services(s, two_orgs)
            for p in patients:
                svc.consent.record(
                    RecordConsentCommand(synthetic_patient_id=p, purpose=ConsentPurpose.NOTIFICATION), actor
                )
            s.commit()
    with scope_session(two_orgs.session_factory(), DEFAULT_ORG_ID) as s:
        listed = Services(s, two_orgs).consent.listing(None, 0, 50)
        assert listed.total == 1 and len(listed.items) == 1
    with scope_session(two_orgs.session_factory(), ORG_B) as s:
        listed = Services(s, two_orgs).consent.listing(None, 0, 50)
        assert listed.total == 3 and len(listed.items) == 3
