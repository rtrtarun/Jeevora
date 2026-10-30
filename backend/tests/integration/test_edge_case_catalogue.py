import re
from pathlib import Path

import pytest
from sqlalchemy import select

from jeevora.application.services import Services
from jeevora.domain.actor import Actor
from jeevora.domain.enums import AppointmentStatus, CaseStatus, Role, TaskStatus, TaskType
from jeevora.domain.tenancy import DEFAULT_ORG_ID, PATHWAY_A_V1_ID
from jeevora.infrastructure.migrate import upgrade_schema
from jeevora.infrastructure.models import (
    Appointment,
    AuditEvent,
    CaseRecord,
    Referral,
    ReferralEvent,
    TaskItem,
)
from jeevora.infrastructure.tenancy import scope_session
from jeevora.runtime import Runtime, build_runtime
from jeevora.seed import SyntheticDataSeeder
from tests.conftest import make_settings

CATALOGUE = Path(__file__).parents[3] / "docs" / "EDGE_CASES.md"


@pytest.fixture(scope="module")
def seeded(tmp_path_factory: pytest.TempPathFactory) -> Runtime:
    rt = build_runtime(make_settings(tmp_path_factory.mktemp("edge")))
    upgrade_schema(rt.engine)
    SyntheticDataSeeder(rt).run()
    return rt


def _case(rt: Runtime, patient: str) -> CaseRecord:
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        return s.scalars(select(CaseRecord).where(CaseRecord.synthetic_patient_id == patient)).one()


def test_the_catalogue_document_lists_exactly_the_seeded_cases(seeded: Runtime) -> None:
    with scope_session(seeded.session_factory(), DEFAULT_ORG_ID) as s:
        seeded_ids = {c.synthetic_patient_id for c in s.scalars(select(CaseRecord))}
    documented = set(re.findall(r"SYN-\d{4}", CATALOGUE.read_text()))
    assert documented == seeded_ids


def test_failed_communication_missing_acknowledgement_and_unassigned_ownership(seeded: Runtime) -> None:
    assert _case(seeded, "SYN-1003").status == CaseStatus.NOTIFICATION_FAILED
    ack = _case(seeded, "SYN-1004")
    assert ack.status == CaseStatus.OPEN_ACTION_REQUIRED and "Acknowledgement overdue" in (ack.exception_reason or "")
    nobody = _case(seeded, "SYN-1001")
    assert nobody.owner_id is None and nobody.owner_team_id is None


def test_rejected_and_stalled_referrals_return_to_a_queue_with_an_owner(seeded: Runtime) -> None:
    rejected, stalled = _case(seeded, "SYN-1009"), _case(seeded, "SYN-1008")
    assert rejected.status == CaseStatus.ALTERNATIVE_PROVIDER_REQUIRED and rejected.owner_id is not None
    assert stalled.status == CaseStatus.OPEN_ACTION_REQUIRED and "Referral stalled" in (stalled.exception_reason or "")
    assert stalled.owner_id is not None


def test_missed_appointment_has_a_follow_up_task_and_a_recorded_attempt(seeded: Runtime) -> None:
    case = _case(seeded, "SYN-1015")
    assert case.status == CaseStatus.APPOINTMENT_MISSED
    with scope_session(seeded.session_factory(), DEFAULT_ORG_ID) as s:
        tasks = list(
            s.scalars(select(TaskItem).where(TaskItem.case_id == case.id, TaskItem.task_type == TaskType.FOLLOW_UP))
        )
        appointments = list(s.scalars(select(Appointment).where(Appointment.case_id == case.id)))
    assert [t.status for t in tasks] == [TaskStatus.OPEN]
    assert [a.status for a in appointments] == [AppointmentStatus.MISSED]


def test_unknown_appointment_outcome_and_missing_closure_evidence(seeded: Runtime) -> None:
    booked = _case(seeded, "SYN-1010")
    assert booked.status == CaseStatus.APPOINTMENT_PENDING  # booked, no attendance or outcome known
    blocked = _case(seeded, "SYN-1011")
    with scope_session(seeded.session_factory(), DEFAULT_ORG_ID) as s:
        check = Services(s, seeded).closure.check(blocked.id, Actor.of("clinician1", Role.CLINICIAN))
    assert check.eligible is False and [e.value for e in check.missing_evidence] == ["OUTCOME_RECEIVED"]


def test_duplicate_result_creates_one_case(seeded: Runtime) -> None:
    with scope_session(seeded.session_factory(), DEFAULT_ORG_ID) as s:
        assert len(list(s.scalars(select(CaseRecord).where(CaseRecord.synthetic_patient_id == "SYN-1017")))) == 1


def test_late_event_is_recorded_without_changing_the_case_state(seeded: Runtime) -> None:
    case = _case(seeded, "SYN-1018")
    assert case.status == CaseStatus.OPEN_ACTION_REQUIRED
    with scope_session(seeded.session_factory(), DEFAULT_ORG_ID) as s:
        referral = s.scalars(select(Referral).where(Referral.case_id == case.id)).one()
        event = s.scalars(select(ReferralEvent).where(ReferralEvent.referral_id == referral.id)).one()
    assert event.applied is True and "Late event recorded" in (event.note or "")


def test_workflow_rule_change_keeps_existing_cases_on_their_version(seeded: Runtime) -> None:
    old, new = _case(seeded, "SYN-1005"), _case(seeded, "SYN-1016")
    assert old.workflow_version == "pathway-a-v2" and new.workflow_version == "pathway-a-v1"
    assert new.workflow_definition_id == PATHWAY_A_V1_ID
    with scope_session(seeded.session_factory(), DEFAULT_ORG_ID) as s:
        views = Services(s, seeded).queries.views([old, new])
    actions = {v.synthetic_patient_id: v.available_actions for v in views}
    assert "ORDER_CONFIRMATORY_TEST" in actions["SYN-1005"] and "ORDER_CONFIRMATORY_TEST" not in actions["SYN-1016"]


def test_unauthorised_closure_attempt_is_denied_and_audited(seeded: Runtime) -> None:
    case = _case(seeded, "SYN-1012")
    assert case.status == CaseStatus.CLOSURE_REVIEW_PENDING
    with scope_session(seeded.session_factory(), DEFAULT_ORG_ID) as s:
        denied = list(
            s.scalars(select(AuditEvent).where(AuditEvent.case_id == case.id, AuditEvent.action == "ACCESS_DENIED"))
        )
    assert [d.actor_id for d in denied] == ["coordinator1"]


def test_override_closure_and_new_journey_states_are_seeded(seeded: Runtime) -> None:
    assert _case(seeded, "SYN-1022").closure_outcome == "CLOSED_WITH_OVERRIDE"
    assert _case(seeded, "SYN-1019").status == CaseStatus.CONSULTATION_PENDING
    assert _case(seeded, "SYN-1020").status == CaseStatus.CONFIRMATORY_TEST_PENDING
    assert _case(seeded, "SYN-1021").status == CaseStatus.REFERRAL_INFO_REQUESTED
