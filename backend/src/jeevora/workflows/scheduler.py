import asyncio
import logging

from jeevora.runtime import Runtime
from jeevora.workflows.gap_detection import GapDetectionService

log = logging.getLogger(__name__)


async def gap_detection_worker(rt: Runtime) -> None:
    """Background loop for deadline and escalation checks. Runs the blocking work off the event loop."""
    gap = GapDetectionService(rt)
    interval = rt.settings.gap_interval_seconds
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.to_thread(gap.run_scheduled)
        except Exception:
            log.exception("Gap detection run failed; will retry on the next interval")
