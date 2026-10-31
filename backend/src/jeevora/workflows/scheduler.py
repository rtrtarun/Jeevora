import asyncio
import logging

from jeevora.runtime import Runtime
from jeevora.workflows.worker_cycle import WorkerCycle

log = logging.getLogger(__name__)


async def gap_detection_worker(rt: Runtime) -> None:
    """In-process background loop (development and demos): outbox dispatch, deadline checks and audit verification.

    Production runs `jeevora-worker` as its own deployment instead. Blocking work runs off the event loop.
    """
    cycle = WorkerCycle(rt, run_gap_immediately=False)
    while True:
        await asyncio.sleep(rt.settings.outbox_interval_seconds)
        try:
            await asyncio.to_thread(cycle.tick)
        except Exception:
            log.exception("Worker tick failed; will retry")
