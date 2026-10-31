import uuid
from datetime import timedelta

from sqlalchemy import select

from jeevora.application.commands import AssignCommand, CreateCaseCommand
from jeevora.application.outbox_dispatcher import OutboxDispatcher
from jeevora.domain.actor import Actor
from jeevora.domain.enums import CaseStatus, Role, TaskStatus, TaskType
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.models import CaseRecord, TaskItem
from jeevora.infrastructure.tenancy import scope_session
from jeevora.runtime import Runtime
from jeevora.workflows.gap_detection import R_OVERDUE, R_UNASSIGNED, GapDetectionService
from tests.conftest import uow

COORD = Actor.of("coordinator1", Role.COORDINATOR)
INTEG = Actor.of("integration1", Role.INTEGRATION)


def _create(rt: Runtime, patient: str) -> uuid.UUID:
    with uow(rt) as svc:
        cmd = CreateCaseCommand(
            synthetic_patient_id=patient, result_category="ACTIONABLE_RESULT_A", source_system="GAP-LAB",
            external_event_id=f"G-{patient}",
        )  # fmt: skip
        return svc.cases.create(cmd, INTEG).record.id


def _open_exceptions(rt: Runtime, case_id: uuid.UUID) -> list[TaskItem]:
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        return [
            t
            for t in s.scalars(select(TaskItem).where(TaskItem.case_id == case_id, TaskItem.status == TaskStatus.OPEN))
            if t.task_type == TaskType.EXCEPTION
        ]


def test_overdue_acknowledgement_is_escalated_to_the_exception_queue(rt: Runtime) -> None:
    rt.clock.set_offset(timedelta(days=-5))
    case_id = _create(rt, "SYN-G-100")
    with uow(rt) as svc:
        draft = svc.drafts.create_draft(case_id, COORD)
        svc.session.flush()
        svc.drafts.approve(draft.id, None, COORD)
    OutboxDispatcher(rt).drain(DEFAULT_ORG_ID, case_id)
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        assert s.get(CaseRecord, case_id).status == CaseStatus.ACKNOWLEDGEMENT_PENDING  # type: ignore[union-attr]
    rt.clock.reset()

    GapDetectionService(rt).run_once()
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        c = s.get(CaseRecord, case_id)
        assert c is not None
        assert c.status == CaseStatus.OPEN_ACTION_REQUIRED
        assert c.exception_reason is not None and "Acknowledgement overdue" in c.exception_reason
        assert c.next_action_due_at is not None and c.next_action_due_at > rt.clock.now()


def test_overdue_work_is_raised_once_across_repeated_runs(rt: Runtime) -> None:
    rt.clock.set_offset(timedelta(hours=-12))
    fresh = _create(rt, "SYN-G-200")
    rt.clock.set_offset(timedelta(days=-4))
    late = _create(rt, "SYN-G-201")
    rt.clock.reset()

    gap = GapDetectionService(rt)
    gap.run_once()
    again = gap.run_once()
    open_late = _open_exceptions(rt, late)
    rules = sorted(t.rule_id or "" for t in open_late)
    # Three days overdue: the base overdue task plus both rungs of the escalation ladder, each exactly once.
    assert rules == sorted([R_OVERDUE, "R-ESCALATION-1", "R-ESCALATION-2"])
    assert _open_exceptions(rt, fresh) == []
    assert again.raised == 0  # a retry creates no duplicate tasks


def test_unassigned_cases_are_flagged_once_and_resolved_when_owned(rt: Runtime) -> None:
    case_id = _create(rt, "SYN-G-300")
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        c = s.get(CaseRecord, case_id)
        assert c is not None
        c.owner_id = None
        s.commit()

    gap = GapDetectionService(rt)
    gap.run_once()
    gap.run_once()
    open_tasks = _open_exceptions(rt, case_id)
    assert len(open_tasks) == 1 and open_tasks[0].rule_id == R_UNASSIGNED

    with uow(rt) as svc:
        version = svc.cases.get(case_id).version
        svc.cases.assign(case_id, AssignCommand(owner_id="coordinator2", expected_version=version), COORD)
    gap.run_once()
    assert _open_exceptions(rt, case_id) == []
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        statuses = [t.status for t in s.scalars(select(TaskItem).where(TaskItem.case_id == case_id))]
    assert statuses == [TaskStatus.DONE]
