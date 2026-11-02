"""SQLite storage (stdlib sqlite3, WAL mode). One connection, guarded by a
lock; the async wrappers run every call on a worker thread so the event loop
is never blocked. The UI never reads this database directly -- it goes
through the API (see backend/storage/repository.py for the queries).

Tables (docs/mvp-contract.md):
  arrival_events  one row per observed (trip, stop) arrival + MTA's predictions
  route_stats     one row per (poll, route): counts + median/p90 delay
  poll_log        one row per (poll, feed): ok/error/age/entity count
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable, TypeVar

T = TypeVar("T")

SCHEMA = """
CREATE TABLE IF NOT EXISTS arrival_events (
    id                      INTEGER PRIMARY KEY,
    trip_key                TEXT    NOT NULL,
    trip_id                 TEXT    NOT NULL,
    route_id                TEXT    NOT NULL,
    direction               TEXT,
    stop_id                 TEXT    NOT NULL,
    scheduled_arrival       INTEGER,
    actual_arrival          INTEGER NOT NULL,
    actual_source           TEXT    NOT NULL,   -- 'stopped_at' | 'inferred'
    pred_60                 INTEGER,
    pred_180                INTEGER,
    pred_300                INTEGER,
    pred_600                INTEGER,
    pred_900                INTEGER,
    pred_1200               INTEGER,
    last_predicted_arrival  INTEGER,
    last_prediction_at      INTEGER,
    n_observations          INTEGER,
    created_at              INTEGER NOT NULL,
    UNIQUE (trip_key, stop_id)
);
CREATE INDEX IF NOT EXISTS idx_arrival_events_actual ON arrival_events (actual_arrival);
CREATE INDEX IF NOT EXISTS idx_arrival_events_route  ON arrival_events (route_id, actual_arrival);

CREATE TABLE IF NOT EXISTS route_stats (
    t             INTEGER NOT NULL,
    route_id      TEXT    NOT NULL,
    n_trains      INTEGER NOT NULL,
    n_matched     INTEGER NOT NULL,
    median_delay  INTEGER,
    p90_delay     INTEGER,
    PRIMARY KEY (t, route_id)
);

CREATE TABLE IF NOT EXISTS poll_log (
    id             INTEGER PRIMARY KEY,
    t              INTEGER NOT NULL,
    feed           TEXT    NOT NULL,
    ok             INTEGER NOT NULL,
    http_status    INTEGER,
    feed_timestamp INTEGER,
    age_s          INTEGER,
    entities       INTEGER,
    duration_ms    INTEGER,
    error          TEXT
);
CREATE INDEX IF NOT EXISTS idx_poll_log_t ON poll_log (t);
"""


class Database:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self.path), check_same_thread=False, isolation_level=None, timeout=30.0
        )
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)

    # -- plumbing --------------------------------------------------------------
    def run(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """Run `fn(conn)` under the lock, in the calling thread. Writes are
        wrapped in a transaction."""
        with self._lock:
            try:
                self._conn.execute("BEGIN")
                out = fn(self._conn)
                self._conn.execute("COMMIT")
                return out
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    async def run_async(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        return await asyncio.to_thread(self.run, fn)

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            self._conn.close()

    def size_bytes(self) -> int:
        if str(self.path) == ":memory:":
            return 0
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.path) + suffix)
            if p.exists():
                total += os.path.getsize(p)
        return total


def rows_to_dicts(rows: Any) -> list:
    return [dict(r) for r in rows]
