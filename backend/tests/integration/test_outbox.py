"""Outbox, retries, dead letter and worker health (plan items P2.1 to P2.3)."""

import random
import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from jeevora.application.outbox import backoff_seconds
from jeevora.application.outbox_dispatcher import OutboxDispatcher
from jeevora.config import Settings
from jeevora.domain.actor import Actor
from jeevora.domain.enums import CaseStatus, DeliveryStatus, OutboxKind, OutboxStatus, Role
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.models import AuditEvent, CaseRecord, Communication, OutboxEvent
from jeevora.infrastructure.tenancy import scope_session
from jeevora.integrations.communication import SimulatedCommunicationAdapter
from jeevora.runtime import Runtime
from jeevora.workflows.gap_detection import GapDetectionService
from jeevora.workflows.worker_cycle import WorkerCycle
from tests.conftest import PASSWORD, make_settings, uow
from tests.support.api import Api
from tests.support.orgs import ORG_B


class FlakyAdapter(SimulatedCommunicationAdapter):
    """Fails the first `fail_times` calls. With `after_send` the provider has already delivered when it fails."""

    def __init__(self, fail_times: int, after_send: bool = False) -> None:
        super().__init__()
        self.fail_times = fail_times
        self.after_send = after_send
        self.calls = 0

    def send(self, communication: Communication, simulated_delivery: str | None, idempotency_key: str | None = None):  # type: ignore[no-untyped-def]
        self.calls += 1
        if self.calls <= self.fail_times:
            if self.after_send:
                super().send(communication, simulated_delivery, idempotency_key)
            raise ConnectionError("provider unreachable")
        return super().send(communication, simulated_delivery, idempotency_key)

    @property
    def delivered_once_per_key(self) -> int:
        return len(self._outcomes)


@pytest.fixture
def api(rt: Runtime, client: TestClient) -> Api:
    rt.settings.outbox_inline_dispatch = False
    return Api(client)


def _approve(api: Api, patient: str, simulated: str | None = None) -> tuple[str, str]:
    cid = api.new_case(patient, f"EVT-{patient}")
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator1", None, 201)
    body = {"simulatedDelivery": simulated} if simulated else None
    api.post(f"/api/v1/drafts/{draft['id']}/approve", "coordinator1", body)
    return cid, str(draft["id"])


def _events(rt: Runtime, org: uuid.UUID = DEFAULT_ORG_ID) -> list[OutboxEvent]:
    with scope_session(rt.session_factory(), org) as s:
        return list(s.scalars(select(OutboxEvent).order_by(OutboxEvent.created_at)))


def _comm(rt: Runtime, draft_id: str) -> Communication:
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        m = s.get(Communication, uuid.UUID(draft_id))
        assert m is not None
        return m


def _audit_actions(rt: Runtime, case_id: str) -> list[str]:
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        return [a.action for a in s.scalars(select(AuditEvent).where(AuditEvent.case_id == uuid.UUID(case_id)))]


def _force_due(rt: Runtime, event_id: uuid.UUID) -> None:
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        e = s.get(OutboxEvent, event_id)
        assert e is not None
        e.available_at = rt.clock.now() - timedelta(seconds=1)
        s.commit()


def test_approval_queues_the_send_in_the_same_transaction(api: Api, rt: Runtime) -> None:
    cid, draft = _approve(api, "SYN-OB-100")
    (event,) = _events(rt)
    assert event.status == OutboxStatus.PENDING and event.case_id == uuid.UUID(cid)
    assert event.dedupe_key == f"notification:{draft}"
    assert _comm(rt, draft).queued_at is not None
    assert api.status(cid) == "NOTIFICATION_PENDING"  # nothing was sent and the state has not moved


def test_a_queued_draft_is_shown_as_queued_but_stored_with_a_value_the_previous_release_reads(
    api: Api, rt: Runtime
) -> None:
    cid = api.new_case("SYN-OB-105", "EVT-OB-105")
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator1", None, 201)
    reply = api.post(f"/api/v1/drafts/{draft['id']}/approve", "coordinator1")
    assert reply["deliveryStatus"] == "QUEUED"
    assert _comm(rt, str(draft["id"])).delivery_status == DeliveryStatus.NOT_SENT  # stored value is an old one


def test_dispatcher_sends_records_the_result_and_moves_the_case(api: Api, rt: Runtime) -> None:
    cid, draft = _approve(api, "SYN-OB-110")
    summary = OutboxDispatcher(rt).run_once()
    assert (summary.claimed, summary.done) == (1, 1)
    assert _comm(rt, draft).delivery_status == DeliveryStatus.DELIVERED
    assert api.status(cid) == "ACKNOWLEDGEMENT_PENDING"
    assert _events(rt)[0].status == OutboxStatus.DONE
    assert "NOTIFICATION_DELIVERY_RECORDED" in _audit_actions(rt, cid)
    assert OutboxDispatcher(rt).run_once().claimed == 0  # nothing is sent twice


def test_a_reported_delivery_failure_is_a_result_not_a_retry(api: Api, rt: Runtime) -> None:
    cid, draft = _approve(api, "SYN-OB-120", "FAILED")
    OutboxDispatcher(rt).run_once()
    assert _comm(rt, draft).delivery_status == DeliveryStatus.FAILED
    assert api.status(cid) == "NOTIFICATION_FAILED"
    assert _events(rt)[0].status == OutboxStatus.DONE and _events(rt)[0].attempts == 1


def test_inline_dispatch_shows_the_outcome_in_the_approval_reply(rt: Runtime, client: TestClient) -> None:
    api = Api(client)
    cid = api.new_case("SYN-OB-130", "EVT-OB-130")
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator1", None, 201)
    reply = api.post(f"/api/v1/drafts/{draft['id']}/approve", "coordinator1")
    assert reply["deliveryStatus"] == "DELIVERED"
    assert api.status(cid) == "ACKNOWLEDGEMENT_PENDING"


def test_a_crash_between_commit_and_send_loses_nothing(api: Api, rt: Runtime) -> None:
    """The event is durable after the approval commits. A dispatcher that claims it and dies leaves a claim that
    expires; the next dispatcher recovers and sends it exactly once."""
    cid, draft = _approve(api, "SYN-OB-200")
    adapter = FlakyAdapter(fail_times=0)
    rt.communication = adapter
    dead = OutboxDispatcher(rt, "worker-that-dies")
    claimed, _ = dead._claim(DEFAULT_ORG_ID, None)  # claimed, then the process is killed before sending
    assert len(claimed) == 1 and adapter.calls == 0
    assert OutboxDispatcher(rt, "healthy").run_once().claimed == 0  # the claim has not expired yet

    rt.clock.set_offset(timedelta(seconds=rt.settings.outbox_lock_seconds + 5))
    summary = OutboxDispatcher(rt, "healthy").run_once()
    assert (summary.reaped, summary.done) == (1, 1)
    assert adapter.calls == 1 and adapter.delivered_once_per_key == 1
    assert _comm(rt, draft).delivery_status == DeliveryStatus.DELIVERED
    assert api.status(cid) == "ACKNOWLEDGEMENT_PENDING"


def test_a_crash_after_the_send_does_not_deliver_twice(api: Api, rt: Runtime) -> None:
    """The provider delivered, then the worker failed before recording it. The retry reuses the idempotency key."""
    _, draft = _approve(api, "SYN-OB-210")
    adapter = FlakyAdapter(fail_times=1, after_send=True)
    rt.communication = adapter
    first = OutboxDispatcher(rt).run_once()
    assert first.retried == 1 and _comm(rt, draft).queued_at is not None
    _force_due(rt, _events(rt)[0].id)
    second = OutboxDispatcher(rt).run_once()
    assert second.done == 1
    assert adapter.calls == 2 and adapter.delivered_once_per_key == 1  # two attempts, one delivery
    assert _comm(rt, draft).delivery_status == DeliveryStatus.DELIVERED


def test_retries_back_off_and_the_event_dead_letters_after_the_last_attempt(api: Api, rt: Runtime) -> None:
    cid, _ = _approve(api, "SYN-OB-300")
    rt.communication = FlakyAdapter(fail_times=100)
    max_attempts = rt.settings.outbox_max_attempts
    for attempt in range(1, max_attempts + 1):
        OutboxDispatcher(rt).run_once()
        (event,) = _events(rt)
        assert event.attempts == attempt
        assert event.last_error is not None and "ConnectionError" in event.last_error
        if attempt < max_attempts:
            assert event.status == OutboxStatus.PENDING
            assert event.available_at > rt.clock.now()  # backed off
            _force_due(rt, event.id)
    assert _events(rt)[0].status == OutboxStatus.DEAD_LETTER
    assert OutboxDispatcher(rt).run_once().claimed == 0  # a dead letter is not retried by itself
    assert "OUTBOX_DEAD_LETTERED" in _audit_actions(rt, cid)


def test_dead_letters_are_listed_and_can_be_replayed(api: Api, rt: Runtime) -> None:
    cid, draft = _approve(api, "SYN-OB-310")
    rt.communication = FlakyAdapter(fail_times=rt.settings.outbox_max_attempts)
    for _ in range(rt.settings.outbox_max_attempts):
        OutboxDispatcher(rt).run_once()
        _force_due(rt, _events(rt)[0].id)
    queue = api.get("/api/v1/operations/integration-failures", "admin1")
    assert queue["total"] == 1 and queue["items"][0]["status"] == "DEAD_LETTER"
    assert queue["items"][0]["caseId"] == cid

    event_id = queue["items"][0]["id"]
    api.post(f"/api/v1/operations/integration-failures/{event_id}/replay", "admin1", {"reason": "x"}, 400)
    replayed = api.post(
        f"/api/v1/operations/integration-failures/{event_id}/replay", "admin1", {"reason": "Provider fixed"}
    )
    assert replayed["status"] == "PENDING"
    OutboxDispatcher(rt).run_once()
    assert _comm(rt, draft).delivery_status == DeliveryStatus.DELIVERED
    assert api.get("/api/v1/operations/integration-failures", "admin1")["total"] == 0
    assert "OUTBOX_REPLAYED" in _audit_actions(rt, cid)
    api.post(f"/api/v1/operations/integration-failures/{event_id}/replay", "admin1", {"reason": "again"}, 409)


def test_a_dead_letter_can_be_discarded_with_a_reason(api: Api, rt: Runtime) -> None:
    cid, draft = _approve(api, "SYN-OB-320")
    rt.communication = FlakyAdapter(fail_times=100)
    for _ in range(rt.settings.outbox_max_attempts):
        OutboxDispatcher(rt).run_once()
        _force_due(rt, _events(rt)[0].id)
    event_id = _events(rt)[0].id
    out = api.post(
        f"/api/v1/operations/integration-failures/{event_id}/discard", "admin1", {"reason": "Patient reached by phone"}
    )
    assert out["status"] == "DISCARDED"
    assert _comm(rt, draft).queued_at is not None  # the draft keeps showing it never went out
    assert "OUTBOX_DISCARDED" in _audit_actions(rt, cid)


def test_a_notification_is_not_sent_if_the_case_moved_on_while_queued(api: Api, rt: Runtime) -> None:
    cid, draft = _approve(api, "SYN-OB-400")
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        case = s.get(CaseRecord, uuid.UUID(cid))
        assert case is not None
        case.status = CaseStatus.OPEN_ACTION_REQUIRED
        s.commit()
    adapter = FlakyAdapter(fail_times=0)
    rt.communication = adapter
    summary = OutboxDispatcher(rt).run_once()
    assert summary.discarded == 1 and adapter.calls == 0
    assert _comm(rt, draft).delivery_status == DeliveryStatus.NOT_SENT and _comm(rt, draft).queued_at is None
    assert "NOTIFICATION_SUPERSEDED" in _audit_actions(rt, cid)


def test_enqueueing_the_same_key_twice_queues_one_event(api: Api, rt: Runtime) -> None:
    _approve(api, "SYN-OB-500")
    (event,) = _events(rt)
    with uow(rt) as svc:
        again = svc.outbox.enqueue(
            OutboxKind.NOTIFICATION_SEND,
            event.case_id,
            event.aggregate_id,
            event.dedupe_key,
            {},
            Actor.of("x", Role.ADMIN),
        )
        assert again.id == event.id
    assert len(_events(rt)) == 1


def test_each_organisation_sees_only_its_own_integration_failures(two_orgs: Runtime, client: TestClient) -> None:
    rt = two_orgs
    rt.settings.outbox_inline_dispatch = False
    rt.communication = FlakyAdapter(fail_times=1000)
    api = Api(client)
    _approve(api, "SYN-OB-600")
    for _ in range(rt.settings.outbox_max_attempts):
        OutboxDispatcher(rt).run_once()
        for e in _events(rt):
            _force_due(rt, e.id)
    assert api.get("/api/v1/operations/integration-failures", "admin1")["total"] == 1
    assert _events(rt, ORG_B) == []


def test_only_administrators_see_the_operations_views(api: Api) -> None:
    for user in ("coordinator1", "clinician1", "auditor1", "integration1"):
        api.get("/api/v1/operations/status", user, 403)
        api.get("/api/v1/operations/integration-failures", user, 403)
    api.get("/api/v1/operations/status", "admin1")


def test_backoff_grows_is_capped_and_is_jittered(settings: Settings) -> None:
    rng = random.Random(7)
    delays = [backoff_seconds(n, settings, rng) for n in range(1, 12)]
    base, cap = settings.outbox_backoff_base_seconds, settings.outbox_backoff_max_seconds
    for n, d in enumerate(delays, start=1):
        ceiling = min(cap, base * 2 ** (n - 1))
        assert ceiling / 2 <= d <= ceiling
    assert max(delays) <= cap
    assert backoff_seconds(1, settings, random.Random(1)) != backoff_seconds(1, settings, random.Random(2))


def test_worker_health_shows_a_missing_and_a_stalled_worker(api: Api, rt: Runtime) -> None:
    status = api.get("/api/v1/operations/status", "admin1")
    assert status["healthy"] is False and status["workers"] == []
    assert "No worker has reported" in status["problems"][0]

    cycle = WorkerCycle(rt, "worker-1")
    cycle.tick()
    status = api.get("/api/v1/operations/status", "admin1")
    assert status["healthy"] is True and status["workers"][0]["stale"] is False

    rt.clock.set_offset(timedelta(seconds=rt.settings.worker_stale_seconds + 30))
    status = api.get("/api/v1/operations/status", "admin1")
    assert status["healthy"] is False and status["workers"][0]["stale"] is True


def test_the_worker_cycle_sends_the_outbox_and_beats(api: Api, rt: Runtime) -> None:
    cid, _ = _approve(api, "SYN-OB-700")
    summary = WorkerCycle(rt, "worker-2").tick()
    assert summary["outbox"]["done"] == 1 and "gap" in summary
    assert api.status(cid) == "ACKNOWLEDGEMENT_PENDING"
    assert api.get("/api/v1/operations/status", "admin1")["outboxCounts"] == {"DONE": 1}


def test_a_gap_detection_run_stops_at_its_time_budget(api: Api, rt: Runtime) -> None:
    api.new_case("SYN-OB-800", "EVT-OB-800")
    rt.settings.worker_run_timeout_seconds = 1e-9
    assert GapDetectionService(rt).run_once().timed_out is True
    rt.settings.worker_run_timeout_seconds = 300
    assert GapDetectionService(rt).run_once().timed_out is False


def test_the_requests_correlation_id_follows_the_event_into_the_worker(api: Api, rt: Runtime) -> None:
    cid = api.new_case("SYN-OB-950", "EVT-OB-950")
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", "coordinator1", None, 201)
    r = api.c.post(
        f"/api/v1/drafts/{draft['id']}/approve",
        auth=("coordinator1", PASSWORD),
        headers={"X-Correlation-Id": "req-abc-123"},
    )
    assert r.status_code == 200
    assert _events(rt)[0].correlation_id == "req-abc-123"
    OutboxDispatcher(rt).run_once()
    timeline = api.get(f"/api/v1/cases/{cid}/timeline?size=100", "coordinator1")["items"]
    recorded = [e for e in timeline if e["eventType"] == "NOTIFICATION_DELIVERY_RECORDED"]
    assert recorded and recorded[0]["correlationId"] == "req-abc-123"


def test_pending_lag_is_reported(api: Api, rt: Runtime) -> None:
    _approve(api, "SYN-OB-900")
    rt.clock.set_offset(timedelta(seconds=rt.settings.worker_stale_seconds + 60))
    status: dict[str, Any] = api.get("/api/v1/operations/status", "admin1")
    assert status["oldestPendingAgeSeconds"] >= rt.settings.worker_stale_seconds
    assert any("oldest pending outbox event" in p for p in status["problems"])


def test_make_settings_keeps_inline_dispatch_on_by_default(tmp_path: Any) -> None:
    assert make_settings(tmp_path).outbox_inline_dispatch is True
