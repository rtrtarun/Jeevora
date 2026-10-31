import logging
import os
import socket
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from jeevora.application.audit import verify_all_organisations
from jeevora.application.outbox_dispatcher import OutboxDispatcher
from jeevora.infrastructure.models import WorkerHeartbeat
from jeevora.observability.metrics import instruments
from jeevora.observability.ops_metrics import collect_ops_metrics
from jeevora.observability.telemetry import tracer
from jeevora.runtime import Runtime
from jeevora.workflows.gap_detection import GapDetectionService

log = logging.getLogger(__name__)


def default_worker_id() -> str:
    return f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"


def record_heartbeat(rt: Runtime, worker_id: str, started_at: datetime, loops: int, summary: dict[str, Any]) -> None:
    """Upserts this worker's heartbeat row. Operators and alerts read it to tell a stalled worker from a quiet one."""
    now = rt.clock.now()
    with rt.session_factory() as s:
        row = s.get(WorkerHeartbeat, worker_id)
        if row is None:
            s.add(
                WorkerHeartbeat(
                    worker_id=worker_id, started_at=started_at, last_beat_at=now, loops=loops, last_summary=summary
                )
            )
        else:
            row.last_beat_at = now
            row.loops = loops
            row.last_summary = summary
        s.commit()


@dataclass
class WorkerCycle:
    """One worker process's duties on their own schedules: send the outbox, detect gaps, verify the audit chain.

    `tick()` is cheap to call often: each duty runs only when its interval has elapsed, a failure in one duty never
    stops the others, and the heartbeat is written at the end of every tick (so it also shows the loop is not stuck).
    """

    rt: Runtime
    worker_id: str = field(default_factory=default_worker_id)
    run_gap_immediately: bool = True
    loops: int = 0

    def __post_init__(self) -> None:
        s = self.rt.settings
        now = time.monotonic()
        self._started_at = self.rt.clock.now()
        self._dispatcher = OutboxDispatcher(self.rt, f"outbox-{self.worker_id}")
        self._gap = GapDetectionService(self.rt)
        self._next_gap = now if self.run_gap_immediately else now + s.gap_interval_seconds
        self._next_verify = now
        self._next_collect = now
        self.last_summary: dict[str, Any] = {}

    def tick(self) -> dict[str, Any]:
        with tracer().start_as_current_span("worker.tick", attributes={"worker.id": self.worker_id}):
            return self._tick()

    def _tick(self) -> dict[str, Any]:
        s = self.rt.settings
        summary: dict[str, Any] = {}
        try:
            summary["outbox"] = asdict(self._dispatcher.run_once())
        except Exception:
            log.exception("Outbox dispatch failed; will retry on the next tick")
            summary["outbox"] = {"error": True}
        now = time.monotonic()
        if now >= self._next_gap:
            self._next_gap = now + s.gap_interval_seconds
            try:
                with tracer().start_as_current_span("gap_detection.run"):
                    run = self._gap.run_scheduled()
                summary["gap"] = None if run is None else asdict(run)
            except Exception:
                log.exception("Gap detection run failed; will retry on the next interval")
                summary["gap"] = {"error": True}
        if now >= self._next_verify:
            self._next_verify = now + s.audit_verify_interval_seconds
            try:
                with tracer().start_as_current_span("audit.verify"):
                    results = verify_all_organisations(self.rt)
                summary["auditChainsVerified"] = len(results)
            except Exception:
                log.exception("Audit chain verification failed to run; will retry on the next interval")
                summary["auditChainsVerified"] = -1
        if now >= self._next_collect:
            self._next_collect = now + s.metrics_collect_seconds
            try:
                collect_ops_metrics(self.rt)
            except Exception:
                log.exception("Could not refresh the queue and overdue gauges")
        self.loops += 1
        instruments().worker_ticks.add(1)
        self.last_summary = summary
        try:
            record_heartbeat(self.rt, self.worker_id, self._started_at, self.loops, summary)
        except Exception:
            log.exception("Could not record the worker heartbeat")
        return summary
