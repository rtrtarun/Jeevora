import logging
import signal
import threading
import time

from jeevora.application.audit import verify_all_organisations
from jeevora.config import load_settings
from jeevora.infrastructure.roles import check_database_role
from jeevora.observability.logging import configure_logging
from jeevora.runtime import build_runtime
from jeevora.workflows.gap_detection import GapDetectionService

log = logging.getLogger(__name__)


def main() -> None:
    """Deadline, escalation and audit-verification worker (`jeevora-worker`) for production: run as its own deployment.

    Connects with `JEEVORA_WORKER_DATABASE_URL` (the least-privilege worker role) when set. Replicas are safe: each
    gap-detection run takes a PostgreSQL advisory lock, so only one escalates at a time.
    """
    settings = load_settings()
    if settings.worker_database_url:
        settings = settings.model_copy(update={"database_url": settings.worker_database_url})
    settings.validate_for_environment()
    configure_logging(settings.log_level, settings.effective_log_format, settings.environment)
    rt = build_runtime(settings)
    check_database_role(rt.engine, settings)
    gap = GapDetectionService(rt)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log.info("Worker started (gap interval %ss, audit verification every %ss)",
             settings.gap_interval_seconds, settings.audit_verify_interval_seconds)  # fmt: skip
    next_verification = time.monotonic()
    while not stop.is_set():
        try:
            gap.run_scheduled()
        except Exception:
            log.exception("Gap detection run failed; will retry on the next interval")
        if time.monotonic() >= next_verification:
            try:
                verify_all_organisations(rt)
            except Exception:
                log.exception("Audit chain verification failed to run; will retry on the next interval")
            next_verification = time.monotonic() + settings.audit_verify_interval_seconds
        stop.wait(settings.gap_interval_seconds)
    rt.engine.dispose()
    log.info("Worker stopped")


if __name__ == "__main__":
    main()
