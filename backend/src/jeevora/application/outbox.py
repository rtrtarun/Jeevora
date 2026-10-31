import random
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jeevora.application.audit import AuditService
from jeevora.application.pagination import paginate_query
from jeevora.application.views import OperationsStatus, OutboxEventView, PageResponse, WorkerView
from jeevora.config import Settings
from jeevora.domain.actor import Actor
from jeevora.domain.enums import OutboxKind, OutboxStatus
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import Permission
from jeevora.infrastructure.models import OutboxEvent, WorkerHeartbeat
from jeevora.observability.correlation import current_correlation_id
from jeevora.observability.telemetry import current_traceparent
from jeevora.runtime import Runtime


def backoff_seconds(attempt: int, settings: Settings, rng: random.Random | None = None) -> float:
    """Delay before attempt number `attempt + 1`: exponential, capped, with jitter so retries do not arrive together."""
    ceiling = min(settings.outbox_backoff_max_seconds, settings.outbox_backoff_base_seconds * 2 ** max(attempt - 1, 0))
    return (rng or random).uniform(ceiling / 2, ceiling)  # nosec B311 - jitter, not a security value


def outbox_view(e: OutboxEvent) -> OutboxEventView:
    return OutboxEventView(
        id=e.id,
        case_id=e.case_id,
        kind=e.kind,
        aggregate_id=e.aggregate_id,
        status=e.status,
        attempts=e.attempts,
        max_attempts=e.max_attempts,
        available_at=e.available_at,
        last_error=e.last_error,
        correlation_id=e.correlation_id,
        created_at=e.created_at,
        processed_at=e.processed_at,
    )


class OutboxService:
    """Queues side effects in the caller's transaction and lets an administrator manage the ones that failed."""

    def __init__(self, session: Session, rt: Runtime, audit: AuditService) -> None:
        self.session = session
        self.rt = rt
        self.audit = audit

    def enqueue(
        self,
        kind: OutboxKind,
        case_id: uuid.UUID | None,
        aggregate_id: uuid.UUID | None,
        dedupe_key: str,
        payload: dict[str, Any],
        actor: Actor,
    ) -> OutboxEvent:
        """Adds the event to the current transaction: it exists if and only if the state change commits.

        Enqueueing the same `dedupe_key` again returns the existing event, so a repeated request queues one effect.
        """
        existing = self.session.scalar(select(OutboxEvent).where(OutboxEvent.dedupe_key == dedupe_key))
        if existing is not None:
            return existing
        now = self.rt.clock.now()
        event = OutboxEvent(
            id=uuid.uuid4(),
            org_id=actor.org_id,
            case_id=case_id,
            kind=kind,
            aggregate_id=aggregate_id,
            dedupe_key=dedupe_key,
            payload=payload,
            status=OutboxStatus.PENDING,
            attempts=0,
            max_attempts=self.rt.settings.outbox_max_attempts,
            available_at=now,
            correlation_id=current_correlation_id(),
            traceparent=current_traceparent(),
            created_by=actor.id,
            created_at=now,
        )
        self.session.add(event)
        return event

    def failures(self, page: int, size: int, actor: Actor) -> PageResponse[OutboxEventView]:
        """The "integration failure" queue: events whose retries ran out."""
        actor.authorize(Permission.MANAGE_INTEGRATIONS)
        stmt = (
            select(OutboxEvent)
            .where(OutboxEvent.status == OutboxStatus.DEAD_LETTER)
            .order_by(OutboxEvent.created_at, OutboxEvent.id)
        )
        return paginate_query(self.session, stmt, page, size, outbox_view)

    def replay(self, event_id: uuid.UUID, reason: str, actor: Actor) -> OutboxEvent:
        """Puts a dead-lettered event back in the queue with a fresh set of attempts. The same idempotency key is
        used, so a delivery that did reach the provider is not repeated."""
        e = self._dead_letter(event_id, actor)
        before = {"status": e.status, "attempts": e.attempts}
        e.status = OutboxStatus.PENDING
        e.attempts = 0
        e.available_at = self.rt.clock.now()
        e.locked_by = None
        e.locked_until = None
        self.audit.record(e.case_id, actor, "OUTBOX_REPLAYED", before, {"eventId": e.id, "status": e.status}, reason)
        return e

    def discard(self, event_id: uuid.UUID, reason: str, actor: Actor) -> OutboxEvent:
        e = self._dead_letter(event_id, actor)
        before = {"status": e.status, "attempts": e.attempts}
        e.status = OutboxStatus.DISCARDED
        e.processed_at = self.rt.clock.now()
        self.audit.record(e.case_id, actor, "OUTBOX_DISCARDED", before, {"eventId": e.id, "status": e.status}, reason)
        return e

    def _dead_letter(self, event_id: uuid.UUID, actor: Actor) -> OutboxEvent:
        actor.authorize(Permission.MANAGE_INTEGRATIONS)
        e = self.session.get(OutboxEvent, event_id)
        if e is None:
            raise ApiError.not_found("Outbox event")
        if e.status != OutboxStatus.DEAD_LETTER:
            raise ApiError.conflict(
                "NOT_DEAD_LETTER", f"Only dead-lettered events can be changed (this one is {e.status})"
            )
        return e

    def counts(self) -> dict[str, int]:
        rows = self.session.execute(select(OutboxEvent.status, func.count()).group_by(OutboxEvent.status))
        return {str(status): int(n) for status, n in rows}

    def oldest_pending_age(self) -> float | None:
        oldest: datetime | None = self.session.scalar(
            select(func.min(OutboxEvent.available_at)).where(OutboxEvent.status == OutboxStatus.PENDING)
        )
        return None if oldest is None else max((self.rt.clock.now() - oldest).total_seconds(), 0.0)


class OperationsService:
    """Worker and outbox health for operators (plan P2.3, feeds the alerts of P2.5)."""

    def __init__(self, session: Session, rt: Runtime, outbox: OutboxService) -> None:
        self.session = session
        self.rt = rt
        self.outbox = outbox

    def status(self, actor: Actor) -> OperationsStatus:
        actor.authorize(Permission.MANAGE_INTEGRATIONS)
        now = self.rt.clock.now()
        stale_after = self.rt.settings.worker_stale_seconds
        workers = [
            WorkerView(
                worker_id=w.worker_id,
                started_at=w.started_at,
                last_beat_at=w.last_beat_at,
                seconds_since_beat=(age := max((now - w.last_beat_at).total_seconds(), 0.0)),
                stale=age > stale_after,
                loops=w.loops,
                last_summary=w.last_summary,
            )
            for w in self.session.scalars(select(WorkerHeartbeat).order_by(WorkerHeartbeat.worker_id))
        ]
        counts = self.outbox.counts()
        lag = self.outbox.oldest_pending_age()
        problems: list[str] = []
        live = [w for w in workers if not w.stale]
        if not live:
            problems.append(f"No worker has reported in the last {int(stale_after)} seconds")
        dead = counts.get(OutboxStatus.DEAD_LETTER.value, 0)
        if dead:
            problems.append(f"{dead} integration failure(s) need replay or discard")
        if lag is not None and lag > stale_after:
            problems.append(f"The oldest pending outbox event has waited {int(lag)} seconds")
        return OperationsStatus(
            healthy=not problems,
            workers=workers,
            outbox_counts=counts,
            oldest_pending_age_seconds=lag,
            dead_letters=dead,
            problems=problems,
        )
