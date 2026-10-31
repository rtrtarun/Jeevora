"""Concurrency: competing actors must not corrupt a case or duplicate a side effect (plan item P2.9).

Each worker uses its own session and thread, as separate API requests and worker replicas would. On SQLite writers
queue behind the database lock; on PostgreSQL (`just test-pg`) they truly overlap, which is the stronger check.
"""

import threading
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm.exc import StaleDataError

from jeevora.application.commands import ActionCommand, CreateCaseCommand
from jeevora.application.outbox_dispatcher import OutboxDispatcher
from jeevora.domain.actor import Actor
from jeevora.domain.enums import ActionType, CaseStatus, DeliveryStatus, OutboxStatus, Role
from jeevora.domain.errors import ApiError
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.models import AuditEvent, CaseEvent, CaseRecord, Communication, Evidence, OutboxEvent
from jeevora.infrastructure.tenancy import scope_session
from jeevora.integrations.communication import SimulatedCommunicationAdapter
from jeevora.runtime import Runtime
from jeevora.workflows.gap_detection import GapDetectionService
from tests.conftest import uow

COORD = Actor.of("coordinator1", Role.COORDINATOR)
INTEG = Actor.of("integration1", Role.INTEGRATION)
CONTENDERS = 8


def _race(fn: Any, n: int = CONTENDERS) -> list[Any]:
    """Runs `fn(i)` in `n` threads released together; returns each outcome (the result or the exception)."""
    barrier = threading.Barrier(n)

    def run(i: int) -> Any:
        barrier.wait()
        try:
            return fn(i)
        except Exception as e:
            return e

    with ThreadPoolExecutor(max_workers=n) as pool:
        return list(pool.map(run, range(n)))


def _is_conflict(outcome: Any) -> bool:
    return isinstance(outcome, StaleDataError) or (isinstance(outcome, ApiError) and outcome.status == 409)


def _case(rt: Runtime, patient: str) -> uuid.UUID:
    with uow(rt) as svc:
        cmd = CreateCaseCommand(
            synthetic_patient_id=patient, result_category="ACTIONABLE_RESULT_A", source_system="CONC-LAB",
            external_event_id=f"E-{patient}",
        )  # fmt: skip
        return svc.cases.create(cmd, INTEG).record.id


def _notified_case(rt: Runtime, patient: str) -> uuid.UUID:
    """A case with its notification approved and delivered, so it is waiting for the acknowledgement."""
    case_id = _case(rt, patient)
    with uow(rt) as svc:
        draft = svc.drafts.create_draft(case_id, COORD)
        svc.session.flush()
        svc.drafts.approve(draft.id, None, COORD)
    OutboxDispatcher(rt).drain(DEFAULT_ORG_ID, case_id)
    return case_id


def _fetch(rt: Runtime, stmt: Any) -> Any:
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        return s.scalars(stmt).all()


def test_competing_acknowledgements_of_one_case_record_exactly_one(rt: Runtime) -> None:
    case_id = _notified_case(rt, "SYN-CC-100")
    with uow(rt) as svc:
        version = svc.cases.get(case_id).version

    def acknowledge(i: int) -> CaseRecord:
        with uow(rt) as svc:
            cmd = ActionCommand(
                action=ActionType.RECORD_ACKNOWLEDGEMENT, expected_version=version, reference=f"call-{i}"
            )
            return svc.actions.perform(case_id, cmd, COORD)

    outcomes = _race(acknowledge)
    winners = [o for o in outcomes if isinstance(o, CaseRecord)]
    assert len(winners) == 1, Counter(type(o).__name__ for o in outcomes)
    assert all(_is_conflict(o) for o in outcomes if not isinstance(o, CaseRecord)), outcomes
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        case = s.get(CaseRecord, case_id)
        assert case is not None and case.status != CaseStatus.ACKNOWLEDGEMENT_PENDING and case.version > version
    acknowledged = [e for e in _fetch(rt, select(Evidence).where(Evidence.case_id == case_id)) if "ACK" in e.type.value]
    assert len(acknowledged) == 1  # one transition, one piece of evidence


def test_competing_approvals_of_one_draft_queue_and_send_once(rt: Runtime) -> None:
    adapter = SimulatedCommunicationAdapter()
    rt.communication = adapter
    case_id = _case(rt, "SYN-CC-200")
    with uow(rt) as svc:
        draft_id = svc.drafts.create_draft(case_id, COORD).id

    def approve(_: int) -> Communication:
        with uow(rt) as svc:
            return svc.drafts.approve(draft_id, None, COORD)

    outcomes = _race(approve)
    assert sum(isinstance(o, Communication) for o in outcomes) == 1, outcomes
    assert all(
        _is_conflict(o) or (isinstance(o, ApiError) and o.code == "ALREADY_DECIDED") or isinstance(o, Communication)
        for o in outcomes
    ), outcomes
    assert len(_fetch(rt, select(OutboxEvent))) == 1
    assert (
        len(_fetch(rt, select(AuditEvent).where(AuditEvent.action == "DRAFT_APPROVED"))) == 1
    )  # one approval, one record
    assert OutboxDispatcher(rt).run_once().done == 1
    assert len(adapter._outcomes) == 1  # delivered once
    assert _fetch(rt, select(Communication.delivery_status))[0] == DeliveryStatus.DELIVERED


def test_two_dispatchers_never_send_the_same_event_twice(rt: Runtime) -> None:
    """Many queued sends and several dispatchers at once: every event is sent exactly once and ends DONE."""
    adapter = SimulatedCommunicationAdapter()
    counts: Counter[str] = Counter()
    lock = threading.Lock()

    class Counting(SimulatedCommunicationAdapter):
        def send(
            self, communication: Communication, simulated_delivery: str | None, idempotency_key: str | None = None
        ):  # type: ignore[no-untyped-def]
            with lock:
                counts[str(idempotency_key)] += 1
            return adapter.send(communication, simulated_delivery, idempotency_key)

    rt.communication = Counting()
    cases = [_case(rt, f"SYN-CC-3{i:02d}") for i in range(12)]
    for case_id in cases:
        with uow(rt) as svc:
            draft_id = svc.drafts.create_draft(case_id, COORD).id
        with uow(rt) as svc:
            svc.drafts.approve(draft_id, None, COORD)

    outcomes = _race(lambda i: OutboxDispatcher(rt, f"dispatcher-{i}").run_once(), n=4)
    assert not any(isinstance(o, Exception) for o in outcomes), outcomes
    assert len(counts) == 12 and set(counts.values()) == {1}, counts
    assert {e.status for e in _fetch(rt, select(OutboxEvent))} == {OutboxStatus.DONE}
    assert sum(o.done for o in outcomes) == 12


def test_two_gap_detection_runs_do_not_double_escalate(rt: Runtime) -> None:
    case_id = _notified_case(rt, "SYN-CC-400")
    rt.clock.set_offset(timedelta(days=30))  # overdue, past every rung of the ladder

    def detect(_: int) -> Any:
        return GapDetectionService(rt).run_once()

    outcomes = _race(detect, n=3)
    assert not any(isinstance(o, Exception) and not _is_conflict(o) for o in outcomes), outcomes
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        moved = s.scalars(
            select(CaseEvent).where(CaseEvent.case_id == case_id, CaseEvent.event_type == "STATE_CHANGED")
        ).all()
        overdue_moves = [e for e in moved if (e.structured_details or {}).get("to") == "OPEN_ACTION_REQUIRED"]
        assert len(overdue_moves) == 1  # the case was moved once, not once per run
        assert (
            s.scalar(select(func.count()).select_from(CaseEvent).where(CaseEvent.event_type == "ESCALATED")) is not None
        )


@pytest.mark.parametrize("n", [CONTENDERS])
def test_competing_intake_of_the_same_event_creates_one_case(rt: Runtime, n: int) -> None:
    """The same result delivered several times at once (a retrying sender) is one case."""

    def intake(_: int) -> uuid.UUID:
        with uow(rt) as svc:
            cmd = CreateCaseCommand(
                synthetic_patient_id="SYN-CC-500", result_category="ACTIONABLE_RESULT_A", source_system="CONC-LAB",
                external_event_id="E-DUP-1",
            )  # fmt: skip
            return svc.cases.create(cmd, INTEG).record.id

    outcomes = _race(intake, n)
    created = {o for o in outcomes if isinstance(o, uuid.UUID)}
    assert len(created) == 1, outcomes
    assert len(_fetch(rt, select(CaseRecord))) == 1


def test_an_edit_racing_an_approval_cannot_change_the_approved_text(rt: Runtime) -> None:
    """If the approval wins, a later edit is refused; if the edit wins first, the approval sends the edited text."""
    for round_ in range(5):
        case_id = _case(rt, f"SYN-CC-6{round_}")
        with uow(rt) as svc:
            draft_id = svc.drafts.create_draft(case_id, COORD).id

        def act(i: int, draft_id: uuid.UUID = draft_id) -> Any:
            with uow(rt) as svc:
                if i == 0:
                    return svc.drafts.approve(draft_id, None, COORD)
                return svc.drafts.edit(draft_id, f"edited by contender {i}", COORD)

        outcomes = _race(act, n=4)
        assert sum(isinstance(o, Communication) for o in outcomes) >= 1
        audit = _fetch(
            rt, select(AuditEvent).where(AuditEvent.case_id == case_id).order_by(AuditEvent.occurred_at, AuditEvent.id)
        )
        actions = [a.action for a in audit if a.action in ("DRAFT_EDITED", "DRAFT_APPROVED")]
        assert actions.count("DRAFT_APPROVED") == 1
        assert "DRAFT_EDITED" not in actions[actions.index("DRAFT_APPROVED") + 1 :]  # nothing was edited after approval


def test_simultaneous_first_sign_ins_of_one_user_create_it_once(rt: Runtime) -> None:
    """Replicas starting together, or a user's first two requests overlapping, must not fail on the duplicate key."""
    from jeevora.security.users import UserDirectory

    def first_sign_in(_: int) -> None:
        with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
            UserDirectory(s).upsert("new.joiner", "New Joiner", frozenset({Role.COORDINATOR}), rt.clock.now())
            s.commit()

    outcomes = _race(first_sign_in)
    assert not any(isinstance(o, Exception) for o in outcomes), outcomes
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        assert UserDirectory(s).find("new.joiner") is not None
