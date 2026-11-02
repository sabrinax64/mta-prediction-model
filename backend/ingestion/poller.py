"""The poll loop: pull a batch from the FeedSource, build the snapshot, feed
the ground-truth tracker, persist stats/events, publish the state.

Decoupled from FastAPI: the app passes in an `on_state` coroutine (the
WebSocket broadcaster) and reads `poller.state` for /api/state and /api/health.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import gzip
import logging
import time
from pathlib import Path
from typing import Awaitable, Callable, Dict, Optional

from backend.config import NY_TZ, RETENTION_SECONDS
from backend.delay.models import ScheduleIndex
from backend.delay.snapshot import Snapshot, build_snapshot, route_stats
from backend.ingestion.source import FeedBatch, FeedSource
from backend.storage import repository
from backend.storage.db import Database
from backend.truth.tracker import ArrivalTracker, TrackedStop, TrackedTrain

logger = logging.getLogger(__name__)

StateCallback = Callable[[dict], Awaitable[None]]

REUSE_MAX_AGE = 300  # seconds a failed feed's last good data is still shown


class ScheduleHolder:
    """Mutable cell so the static-feed refresher can swap in a new index
    atomically (a single attribute assignment) while the poller is running."""

    def __init__(self, index: ScheduleIndex) -> None:
        self.index = index


def empty_state() -> dict:
    return {
        "generated_at": None,
        "feed_ages": {},
        "quality": {
            "trains": 0, "matched": 0, "match_rate": 0.0,
            "stale_dropped": 0, "outliers_rejected": 0, "unmatched_by_route": {},
        },
        "trains": [],
    }


def tracked_trains(snapshot: Snapshot) -> list:
    out = []
    for t in snapshot.trains:
        out.append(
            TrackedTrain(
                trip_key=t.trip_key,
                trip_id=t.trip_id,
                route_id=t.route_id,
                direction=t.direction,
                status=t.status,
                vehicle_stop_id=t.vehicle_stop_id,
                vehicle_timestamp=t.vehicle_timestamp,
                stops=[TrackedStop(p.stop_id, p.predicted_arrival, p.scheduled_arrival) for p in t.predictions],
            )
        )
    return out


class Poller:
    def __init__(
        self,
        source: FeedSource,
        schedule: ScheduleHolder,
        db: Optional[Database],
        tracker: Optional[ArrivalTracker] = None,
        on_state: Optional[StateCallback] = None,
        archive_dir: Optional[Path] = None,
    ) -> None:
        self.source = source
        self.schedule = schedule
        self.db = db
        self.tracker = tracker or ArrivalTracker()
        self.on_state = on_state
        self.archive_dir = archive_dir

        self.state: dict = empty_state()
        self.snapshot: Optional[Snapshot] = None
        self.feed_ages: Dict[str, Optional[int]] = {}
        # feed name -> last successfully decoded message, reused (for display
        # only, never for ground truth) while a feed is failing
        self._last_good: Dict[str, object] = {}
        self.last_poll_at: Optional[int] = None
        self.polls_ok = 0
        self.polls_failed = 0
        self.arrival_events_written = 0
        self._last_purge = 0.0

    # -- one cycle -------------------------------------------------------------
    def _effective_messages(self, batch: FeedBatch):
        """(fresh messages, display messages, feed_ages). A failed feed falls
        back to its last good message if that is < REUSE_MAX_AGE old; the
        reported age is then the real age of that data."""
        fresh, display = [], []
        ages: Dict[str, Optional[int]] = {}
        for f in batch.feeds:
            if f.ok and f.message is not None:
                self._last_good[f.name] = f.message
                fresh.append(f.message)
                display.append(f.message)
                ts = f.feed_timestamp
                ages[f.name] = (batch.poll_time - ts) if ts else 0
                continue
            prev = self._last_good.get(f.name)
            prev_ts = int(prev.header.timestamp) if prev is not None else 0
            if prev is not None and prev_ts and batch.poll_time - prev_ts <= REUSE_MAX_AGE:
                display.append(prev)
                ages[f.name] = batch.poll_time - prev_ts
            else:
                ages[f.name] = None
        return fresh, display, ages

    async def process_batch(self, batch: FeedBatch) -> dict:
        index = self.schedule.index
        fresh, display, ages = self._effective_messages(batch)
        snapshot = build_snapshot(index, fresh, batch.poll_time)
        display_snapshot = snapshot if len(display) == len(fresh) else build_snapshot(index, display, batch.poll_time)
        self.snapshot = display_snapshot
        self.feed_ages = ages
        self.last_poll_at = batch.poll_time
        if batch.all_ok:
            self.polls_ok += 1
        else:
            self.polls_failed += 1
            for f in batch.feeds:
                if not f.ok:
                    logger.warning("feed %s failed: %s", f.name, f.error)

        result = self.tracker.observe(batch.poll_time, tracked_trains(snapshot))

        if self.db is not None:
            stats = route_stats(snapshot)
            log_rows = [
                {
                    "t": batch.poll_time, "feed": f.name, "ok": int(f.ok),
                    "http_status": f.http_status, "feed_timestamp": f.feed_timestamp,
                    "age_s": self.feed_ages.get(f.name), "entities": f.entity_count,
                    "duration_ms": f.duration_ms, "error": f.error,
                }
                for f in batch.feeds
            ]
            events = result.events

            def write(conn):
                repository.insert_route_stats(conn, stats)
                repository.insert_poll_log(conn, log_rows)
                return repository.insert_arrival_events(conn, events, now=batch.poll_time)

            try:
                self.arrival_events_written += await self.db.run_async(write)
            except Exception:
                logger.exception("db write failed")

            if time.monotonic() - self._last_purge > 3600:
                self._last_purge = time.monotonic()
                try:
                    await self.db.run_async(
                        lambda conn: repository.purge_old(conn, batch.poll_time - RETENTION_SECONDS)
                    )
                except Exception:
                    logger.exception("retention purge failed")

        if self.archive_dir is not None:
            try:
                await asyncio.to_thread(self._archive, batch)
            except Exception:
                logger.exception("raw archive failed")

        self.state = display_snapshot.to_contract(index, self.feed_ages)
        q = display_snapshot.quality
        logger.info(
            "poll %d: %d trains, %d matched (%.0f%%), %d stale dropped, %d outliers, "
            "%d date-shifted, %d arrivals (%d implausible dropped)",
            batch.poll_time, q.trains, q.matched, q.match_rate * 100, q.stale_dropped,
            q.outliers_rejected, q.date_shifted, len(result.events), result.dropped_implausible,
        )
        if self.on_state is not None:
            try:
                await self.on_state(self.state)
            except Exception:
                logger.exception("state callback failed")
        return self.state

    def _archive(self, batch: FeedBatch) -> None:
        day = dt.datetime.fromtimestamp(batch.poll_time, tz=NY_TZ).strftime("%Y-%m-%d")
        folder = self.archive_dir / day
        folder.mkdir(parents=True, exist_ok=True)
        for f in batch.feeds:
            if f.ok and f.raw:
                path = folder / f"{batch.poll_time}_{f.name}.pb.gz"
                with gzip.open(path, "wb", compresslevel=6) as out:
                    out.write(f.raw)

    # -- the loop --------------------------------------------------------------
    async def run(self, stop_event: asyncio.Event) -> None:
        try:
            while not stop_event.is_set():
                started = time.monotonic()
                try:
                    batch = await self.source.next_batch()
                    if batch is None:
                        logger.info("feed source exhausted")
                        break
                    await self.process_batch(batch)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self.polls_failed += 1
                    logger.exception("poll cycle failed")

                elapsed = time.monotonic() - started
                wait = max(0.0, float(self.source.interval) - elapsed)
                if wait == 0:
                    await asyncio.sleep(0)
                    continue
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=wait)
                except asyncio.TimeoutError:
                    pass
        finally:
            await self.source.close()
