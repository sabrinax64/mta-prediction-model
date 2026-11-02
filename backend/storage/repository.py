"""Queries against the sqlite tables. Every function here takes a connection
and is synchronous; the app runs them through Database.run_async."""
from __future__ import annotations

import sqlite3
import statistics
import time
from typing import Dict, Iterable, List, Optional

from backend.truth.tracker import HORIZONS, ArrivalEvent

PRED_COLUMNS = [f"pred_{h}" for h in HORIZONS]


# -- writes ---------------------------------------------------------------------

def insert_arrival_events(conn: sqlite3.Connection, events: Iterable[ArrivalEvent], now: Optional[int] = None) -> int:
    now = now or int(time.time())
    rows = []
    for e in events:
        rows.append((
            e.trip_key, e.trip_id, e.route_id, e.direction, e.stop_id,
            e.scheduled_arrival, e.actual_arrival, e.actual_source,
            *[e.predictions.get(h) for h in HORIZONS],
            e.last_predicted_arrival, e.last_prediction_at, e.n_observations, now,
        ))
    if not rows:
        return 0
    cur = conn.executemany(
        f"""INSERT OR IGNORE INTO arrival_events
            (trip_key, trip_id, route_id, direction, stop_id, scheduled_arrival,
             actual_arrival, actual_source, {", ".join(PRED_COLUMNS)},
             last_predicted_arrival, last_prediction_at, n_observations, created_at)
            VALUES ({", ".join("?" * (12 + len(HORIZONS)))})""",
        rows,
    )
    return cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else len(rows)


def insert_route_stats(conn: sqlite3.Connection, rows: Iterable[dict]) -> None:
    conn.executemany(
        """INSERT OR REPLACE INTO route_stats (t, route_id, n_trains, n_matched, median_delay, p90_delay)
           VALUES (:t, :route_id, :n_trains, :n_matched, :median_delay, :p90_delay)""",
        list(rows),
    )


def insert_poll_log(conn: sqlite3.Connection, rows: Iterable[dict]) -> None:
    conn.executemany(
        """INSERT INTO poll_log (t, feed, ok, http_status, feed_timestamp, age_s, entities, duration_ms, error)
           VALUES (:t, :feed, :ok, :http_status, :feed_timestamp, :age_s, :entities, :duration_ms, :error)""",
        list(rows),
    )


def purge_old(conn: sqlite3.Connection, older_than: int) -> int:
    n = conn.execute("DELETE FROM route_stats WHERE t < ?", (older_than,)).rowcount
    n += conn.execute("DELETE FROM poll_log WHERE t < ?", (older_than,)).rowcount
    return n


# -- reads ----------------------------------------------------------------------

def count_arrival_events(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM arrival_events").fetchone()[0])


def delay_series(conn: sqlite3.Connection, since: int) -> Dict[str, List[dict]]:
    """/api/stats/delays: {route_id: [{t, n_trains, n_matched, median_delay, p90_delay}]}
    oldest first."""
    out: Dict[str, List[dict]] = {}
    for r in conn.execute(
        "SELECT t, route_id, n_trains, n_matched, median_delay, p90_delay FROM route_stats "
        "WHERE t >= ? ORDER BY t ASC", (since,)
    ):
        out.setdefault(r["route_id"], []).append({
            "t": r["t"], "n_trains": r["n_trains"], "n_matched": r["n_matched"],
            "median_delay": r["median_delay"], "p90_delay": r["p90_delay"],
        })
    return out


def _percentile(sorted_vals: List[float], q: float) -> float:
    k = (len(sorted_vals) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def accuracy_report(conn: sqlite3.Connection, since: int) -> dict:
    """/api/stats/accuracy over events with actual_arrival >= since."""
    first = conn.execute("SELECT MIN(actual_arrival) FROM arrival_events").fetchone()[0]
    rows = conn.execute(
        f"""SELECT route_id, actual_arrival, actual_source, scheduled_arrival, {", ".join(PRED_COLUMNS)}
            FROM arrival_events WHERE actual_arrival >= ?""",
        (since,),
    ).fetchall()

    sources = {"stopped_at": 0, "inferred": 0}
    # horizon -> list of (err, sched_err or None); (route, horizon) -> same
    by_h: Dict[int, List[tuple]] = {h: [] for h in HORIZONS}
    by_rh: Dict[tuple, List[tuple]] = {}
    for r in rows:
        sources[r["actual_source"]] = sources.get(r["actual_source"], 0) + 1
        actual = r["actual_arrival"]
        sched_err = (actual - r["scheduled_arrival"]) if r["scheduled_arrival"] is not None else None
        for h, col in zip(HORIZONS, PRED_COLUMNS):
            pred = r[col]
            if pred is None:
                continue
            item = (actual - pred, sched_err)
            by_h[h].append(item)
            by_rh.setdefault((r["route_id"], h), []).append(item)

    def summarize(items: List[tuple], full: bool) -> dict:
        errs = [e for e, _ in items]
        abs_errs = sorted(abs(e) for e in errs)
        sched = [abs(s) for _, s in items if s is not None]
        out = {
            "n": len(items),
            "mta_mae_s": round(statistics.fmean(abs_errs)),
            "schedule_mae_s": round(statistics.fmean(sched)) if sched else None,
        }
        if full:
            out.update({
                "mta_median_abs_err_s": round(statistics.median(abs_errs)),
                "mta_p90_abs_err_s": round(_percentile(abs_errs, 0.9)),
                "mta_bias_s": round(statistics.fmean(errs)),
            })
        return out

    by_horizon = []
    for h in HORIZONS:
        if by_h[h]:
            by_horizon.append({"horizon_s": h, **summarize(by_h[h], full=True)})
    by_route = []
    for (route_id, h) in sorted(by_rh, key=lambda k: (k[0], k[1])):
        by_route.append({"route_id": route_id, "horizon_s": h, **summarize(by_rh[(route_id, h)], full=False)})

    return {
        "arrivals_total": len(rows),
        "collecting_since": first,
        "actual_sources": sources,
        "by_horizon": by_horizon,
        "by_route": by_route,
    }
