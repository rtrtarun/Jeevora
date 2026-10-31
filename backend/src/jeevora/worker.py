import logging
import signal
import threading

from jeevora.config import load_settings
from jeevora.infrastructure.roles import check_database_role
from jeevora.observability.logging import configure_logging
from jeevora.observability.telemetry import configure_telemetry
from jeevora.runtime import build_runtime
from jeevora.workflows.worker_cycle import WorkerCycle

log = logging.getLogger(__name__)


def main() -> None:
    """Deadline, escalation, outbox and audit-verification worker (`jeevora-worker`); run it as its own deployment.

    Connects with `JEEVORA_WORKER_DATABASE_URL` (the least-privilege worker role) when set. Replicas are safe: each
    gap-detection run takes a PostgreSQL advisory lock, so only one escalates at a time, and outbox events are claimed
    with `FOR UPDATE SKIP LOCKED`, so replicas share the sending.
    """
    settings = load_settings()
    if settings.worker_database_url:
        settings = settings.model_copy(update={"database_url": settings.worker_database_url})
    settings.validate_for_environment()
    configure_logging(settings.log_level, settings.effective_log_format, settings.environment)
    rt = build_runtime(settings)
    check_database_role(rt.engine, settings)
    telemetry = configure_telemetry(settings, "jeevora-worker", engine=rt.engine)
    cycle = WorkerCycle(rt)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log.info(
        "Worker %s started (outbox every %ss, gap detection every %ss, audit verification every %ss)",
        cycle.worker_id, settings.outbox_interval_seconds, settings.gap_interval_seconds,
        settings.audit_verify_interval_seconds,
    )  # fmt: skip
    while not stop.is_set():
        cycle.tick()
        stop.wait(settings.outbox_interval_seconds)
    if telemetry is not None:
        telemetry.shutdown()
    rt.engine.dispose()
    log.info("Worker stopped")


if __name__ == "__main__":
    main()
