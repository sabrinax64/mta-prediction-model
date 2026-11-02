"""Background task: every GTFS_REFRESH_SECONDS do a conditional GET of the
static feed; if MTA published a new one, rebuild the ScheduleIndex on a
worker thread and swap it into the ScheduleHolder atomically."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from backend.config import GTFS_REFRESH_SECONDS, GTFS_STATIC_DIR
from backend.gtfs_static.download import fetch_static
from backend.gtfs_static.load import build_schedule_index
from backend.ingestion.poller import ScheduleHolder

logger = logging.getLogger(__name__)


async def refresh_once(holder: ScheduleHolder, base: Path = GTFS_STATIC_DIR) -> bool:
    """Returns True if a new index was swapped in."""
    result = await asyncio.to_thread(fetch_static, base)
    if not result.changed:
        return False
    logger.info("new static GTFS (%s), rebuilding schedule index...", result.source)
    index = await asyncio.to_thread(build_schedule_index, result.gtfs_dir, result.source)
    holder.index = index
    logger.info("schedule index swapped: %d trips, source=%s", index.trip_count, index.source)
    return True


async def run_refresh_loop(
    holder: ScheduleHolder,
    stop_event: asyncio.Event,
    interval: int = GTFS_REFRESH_SECONDS,
    base: Path = GTFS_STATIC_DIR,
) -> None:
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
            return
        except asyncio.TimeoutError:
            pass
        try:
            await refresh_once(holder, base)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("static GTFS refresh failed; keeping current index")
