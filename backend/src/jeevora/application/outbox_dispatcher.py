"""Outbox dispatcher (plan items P2.1 to P2.3).

Delivery is at-least-once with an idempotency key, which is how "a crash does not lose or duplicate the action" is met:

* the event is written in the transaction that approves the draft, so it exists if and only if the approval committed;
* a dispatcher claims it (`PROCESSING`, with an expiry), sends it with the event's `dedupe_key` as idempotency key, then
  records the result and marks the event done in one transaction;
* a crash before the send leaves a claim that expires and is picked up again; a crash after the send repeats the send
  with the same key, which the provider (here the simulated adapter) answers without delivering twice.

Each organisation is processed under its own scope, so row-level security applies to the dispatcher like to the API.
"""

import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select, update

from jeevora.application.outbox import backoff_seconds
from jeevora.application.services import Services
from jeevora.domain.actor import Actor
from jeevora.domain.enums import (
    CaseStatus,
    ConsentPurpose,
    DeliveryStatus,
    EvidenceType,
    FeatureFlag,
    OutboxKind,
    OutboxStatus,
    ShadowKind,
)
from jeevora.infrastructure.models import CaseRecord, Communication, Organization, OutboxEvent
from jeevora.infrastructure.tenancy import scope_session
from jeevora.observability.correlation import use_correlation_id
from jeevora.observability.metrics import instruments
from jeevora.observability.telemetry import continue_trace
from jeevora.runtime import Runtime

log = logging.getLogger(__name__)

_MAX_ROUNDS = 20  # bounds one drain so a steady stream of events cannot starve the worker loop


@dataclass
class DispatchSummary:
    claimed: int = 0
    done: int = 0
    discarded: int = 0
    retried: int = 0
    dead_lettered: int = 0
    reaped: int = 0
    lost: int = 0
    deferred: int = 0

    def add(self, other: "DispatchSummary") -> None:
        for name in self.__dataclass_fields__:
            setattr(self, name, getattr(self, name) + getattr(other, name))


Handler = Callable[[Services, OutboxEvent], OutboxStatus]


def _send_notification(svc: Services, ev: OutboxEvent) -> OutboxStatus:
    """Sends an approved notification and records the delivery result on the draft and the case.

    Revalidates what was true at approval time: the case may have moved on or the patient may have withdrawn consent
    while the event waited in the queue.
    """
    rt = svc.rt
    actor = Actor.system(ev.org_id)
    m = svc.session.get(Communication, ev.aggregate_id) if ev.aggregate_id else None
    c = svc.session.get(CaseRecord, ev.case_id) if ev.case_id else None
    if m is None or c is None:
        ev.last_error = "The draft or the case no longer exists"
        return OutboxStatus.DISCARDED
    if m.queued_at is None:
        return OutboxStatus.DONE  # an earlier attempt already recorded the result
    if svc.flags.shadow:
        svc.shadow.record(
            c.id, ShadowKind.SEND_NOTIFICATION, "Would have sent the approved notification", f"send:{m.id}", actor,
            {"draftId": m.id, "channel": m.channel},
        )  # fmt: skip
        m.queued_at = None  # the draft stays approved and not sent
        ev.last_error = "Shadow mode: recorded, not sent"
        return OutboxStatus.DISCARDED
    if not svc.flags.enabled(FeatureFlag.OUTBOUND_SENDS):
        return OutboxStatus.PENDING  # held, not failed: sending resumes when the switch is turned back on
    if c.status != CaseStatus.NOTIFICATION_PENDING:
        m.queued_at = None
        svc.audit.record(
            c.id, actor, "NOTIFICATION_SUPERSEDED", None, {"draftId": m.id, "caseStatus": c.status},
            "The case moved on before the approved notification was sent",
        )  # fmt: skip
        return OutboxStatus.DISCARDED
    decision = svc.consent.check(c.synthetic_patient_id, ConsentPurpose.NOTIFICATION, m.channel)
    if not decision.allowed:
        svc.consent.block_contact(c, decision, actor)
        m.queued_at = None
        return OutboxStatus.DISCARDED

    payload = ev.payload or {}
    outcome = rt.communication.send(m, payload.get("simulatedDelivery"), ev.dedupe_key)
    m.delivery_status = outcome
    m.queued_at = None
    m.sent_at = rt.clock.now()
    details = {"draftId": m.id, "deliveryStatus": outcome, "approvedBy": m.approved_by, "attempts": ev.attempts}
    svc.audit.record(c.id, actor, "NOTIFICATION_DELIVERY_RECORDED", None, details, None)
    svc.workflow.record_event(c.id, "NOTIFICATION_DELIVERY_RECORDED", actor, "outbox", details)
    if outcome == DeliveryStatus.DELIVERED:
        svc.evidence.record(c.id, EvidenceType.NOTIFICATION_DELIVERED, f"communication:{m.id}", actor)
        svc.workflow.transition(c, CaseStatus.NOTIFICATION_SENT, actor, "Approved notification delivered (simulated)")
    else:
        m.human_outreach_required = True  # a person must reach the patient another way
        svc.workflow.transition(
            c, CaseStatus.NOTIFICATION_FAILED, actor, "Approved notification failed to deliver (simulated)"
        )
    return OutboxStatus.DONE


HANDLERS: dict[OutboxKind, Handler] = {OutboxKind.NOTIFICATION_SEND: _send_notification}


@dataclass
class OutboxDispatcher:
    rt: Runtime
    worker_id: str = field(default_factory=lambda: f"dispatcher-{uuid.uuid4().hex[:8]}")
    _traceparents: dict[uuid.UUID, str | None] = field(default_factory=dict, init=False, repr=False)

    def run_once(self) -> DispatchSummary:
        """One pass over every active organisation: recover expired claims, then send what is due."""
        total = DispatchSummary()
        for org_id in self._organisation_ids():
            total.add(self.drain(org_id))
        return total

    def drain(self, org_id: uuid.UUID, case_id: uuid.UUID | None = None) -> DispatchSummary:
        """Sends the due events of one organisation (optionally of one case) until none is left or the round cap."""
        total = DispatchSummary()
        for _ in range(_MAX_ROUNDS):
            claimed, reaped = self._claim(org_id, case_id)
            total.reaped += reaped
            if not claimed:
                break
            total.claimed += len(claimed)
            for event_id in claimed:
                total.add(self._process(org_id, event_id))
        return total

    def _organisation_ids(self) -> list[uuid.UUID]:
        with self.rt.session_factory() as s:
            return list(
                s.scalars(select(Organization.id).where(Organization.active.is_(True)).order_by(Organization.code))
            )

    def _claim(self, org_id: uuid.UUID, case_id: uuid.UUID | None) -> tuple[list[uuid.UUID], int]:
        settings = self.rt.settings
        now = self.rt.clock.now()
        with scope_session(self.rt.session_factory(), org_id) as s:
            reaped = self._reap(s, org_id, now)
            stmt = select(OutboxEvent).where(
                OutboxEvent.status == OutboxStatus.PENDING, OutboxEvent.available_at <= now
            )
            if case_id is not None:
                stmt = stmt.where(OutboxEvent.case_id == case_id)
            stmt = stmt.order_by(OutboxEvent.available_at, OutboxEvent.id).limit(settings.outbox_batch_size)
            # SKIP LOCKED lets replicas take different rows instead of waiting for each other (no-op on SQLite).
            candidates = list(s.scalars(stmt.with_for_update(skip_locked=True)))
            self._traceparents.update({e.id: e.traceparent for e in candidates})
            claimed: list[uuid.UUID] = []
            for e in candidates:
                # The claim itself is conditional, so it is exclusive on every database: whoever changes the row from
                # PENDING first owns it, and a second dispatcher that read the same row gets nothing.
                won = s.execute(
                    update(OutboxEvent)
                    .where(OutboxEvent.id == e.id, OutboxEvent.status == OutboxStatus.PENDING)
                    .values(
                        status=OutboxStatus.PROCESSING,
                        attempts=OutboxEvent.attempts + 1,
                        locked_by=self.worker_id,
                        locked_until=now + timedelta(seconds=settings.outbox_lock_seconds),
                    )
                    .execution_options(synchronize_session=False)
                )
                if won.rowcount == 1:  # type: ignore[attr-defined]
                    claimed.append(e.id)
            s.commit()
            return claimed, reaped

    def _reap(self, s, org_id: uuid.UUID, now) -> int:  # type: ignore[no-untyped-def]
        """Releases claims whose owner stopped (crash, kill, stall) so the event is retried or dead-lettered."""
        stale = list(
            s.scalars(
                select(OutboxEvent)
                .where(OutboxEvent.status == OutboxStatus.PROCESSING, OutboxEvent.locked_until < now)
                .with_for_update(skip_locked=True)
            )
        )
        svc = Services(s, self.rt)
        for e in stale:
            e.last_error = "The worker holding this event stopped before finishing"
            e.locked_by = None
            e.locked_until = None
            if e.attempts >= e.max_attempts:
                e.status = OutboxStatus.DEAD_LETTER
                svc.audit.record(
                    e.case_id, Actor.system(org_id), "OUTBOX_DEAD_LETTERED", None,
                    {"eventId": e.id, "kind": e.kind, "attempts": e.attempts}, e.last_error,
                )  # fmt: skip
            else:
                e.status = OutboxStatus.PENDING
                e.available_at = now
        if stale:
            log.warning("Released %s outbox event(s) whose worker stopped", len(stale))
        return len(stale)

    def _process(self, org_id: uuid.UUID, event_id: uuid.UUID) -> DispatchSummary:
        """Handles one claimed event inside a span that continues the trace of the request that queued it."""
        started = time.perf_counter()
        traceparent = self._traceparents.pop(event_id, None)
        with continue_trace(traceparent, "outbox.dispatch", {"outbox.event_id": str(event_id)}) as span:
            out = self._handle(org_id, event_id)
            outcome = next(
                (n for n in ("done", "discarded", "retried", "dead_lettered", "deferred", "lost") if getattr(out, n)),
                "lost",
            )
            span.set_attribute("outbox.outcome", outcome)
        instruments().outbox_processed.add(1, {"outcome": outcome})
        instruments().outbox_send_seconds.record(time.perf_counter() - started, {"outcome": outcome})
        return out

    def _handle(self, org_id: uuid.UUID, event_id: uuid.UUID) -> DispatchSummary:
        out = DispatchSummary()
        with scope_session(self.rt.session_factory(), org_id) as s:
            ev = s.get(OutboxEvent, event_id)
            if ev is None or ev.status != OutboxStatus.PROCESSING or ev.locked_by != self.worker_id:
                out.lost += 1
                return out
            try:
                with use_correlation_id(ev.correlation_id):  # the worker's events and logs carry the request's ID
                    result = HANDLERS[ev.kind](Services(s, self.rt), ev)
                ev.locked_by = None
                ev.locked_until = None
                if result == OutboxStatus.PENDING:
                    # Held by a switch: put it back without using up an attempt and look again later.
                    ev.status = OutboxStatus.PENDING
                    ev.attempts = max(ev.attempts - 1, 0)
                    ev.available_at = self.rt.clock.now() + timedelta(seconds=self.rt.settings.outbox_hold_seconds)
                    s.commit()
                    out.deferred += 1
                    return out
                ev.status = result
                ev.processed_at = self.rt.clock.now()
                if result == OutboxStatus.DONE:
                    ev.last_error = None
                s.commit()
                if result == OutboxStatus.DONE:
                    out.done += 1
                else:
                    out.discarded += 1
                return out
            except Exception as exc:
                s.rollback()
                log.warning(
                    "Outbox event %s (%s) failed on attempt %s: %s", event_id, ev.kind, ev.attempts, type(exc).__name__
                )
                error = f"{type(exc).__name__}: {str(exc)[:300]}"
        if self._record_failure(org_id, event_id, error):
            out.dead_lettered += 1
        else:
            out.retried += 1
        return out

    def _record_failure(self, org_id: uuid.UUID, event_id: uuid.UUID, error: str) -> bool:
        """Schedules the retry, or dead-letters the event when attempts are used up. True means dead-lettered."""
        with scope_session(self.rt.session_factory(), org_id) as s:
            ev = s.get(OutboxEvent, event_id)
            if ev is None:
                return False
            ev.last_error = error
            ev.locked_by = None
            ev.locked_until = None
            dead = ev.attempts >= ev.max_attempts
            if dead:
                ev.status = OutboxStatus.DEAD_LETTER
                Services(s, self.rt).audit.record(
                    ev.case_id, Actor.system(org_id), "OUTBOX_DEAD_LETTERED", None,
                    {"eventId": ev.id, "kind": ev.kind, "attempts": ev.attempts}, error,
                )  # fmt: skip
                log.error("Outbox event %s dead-lettered after %s attempts", event_id, ev.attempts)
            else:
                ev.status = OutboxStatus.PENDING
                ev.available_at = self.rt.clock.now() + timedelta(
                    seconds=backoff_seconds(ev.attempts, self.rt.settings)
                )
            s.commit()
            return dead


def dispatch_inline(svc: Services) -> None:
    """Commits the request's transaction and sends what it queued, so the caller can show the outcome at once.

    Skipped when `outbox_inline_dispatch` is off: the worker then sends it. A failure here is never an error for the
    caller, because the event is already durable and will be retried.
    """
    svc.session.commit()
    if not svc.rt.settings.outbox_inline_dispatch:
        return
    org_id = svc.session.info.get("org_id")
    if org_id is None:
        return
    try:
        OutboxDispatcher(svc.rt).drain(org_id)
    except Exception:
        log.exception("Inline outbox dispatch failed; the worker will retry")
