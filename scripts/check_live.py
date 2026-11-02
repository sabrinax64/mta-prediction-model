"""One-shot data-quality report against the live MTA feeds.

Fetches every subway GTFS-RT feed once, runs it through the same snapshot
builder the server uses, and prints: feed health/ages, train counts, match
rate (overall and per route), outliers rejected, stale ghost stops dropped,
date-shifted trips, vehicle-status coverage, non-zero feed delays, and a
sample of unmatched trips.

Usage:
    python -m scripts.check_live                 # against the configured static feed
    python -m scripts.check_live --compare-base  # also score the plain gtfs_subway.zip
    python -m scripts.check_live --json          # machine-readable
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import datetime as dt
import json
import tempfile
import time
from pathlib import Path

from backend.config import GTFS_STATIC_DIR, GTFS_STATIC_FALLBACK_URL, NY_TZ, STALE_STOP_SECONDS
from backend.delay.matcher import match_key
from backend.delay.snapshot import Snapshot, _flatten_updates, build_snapshot
from backend.gtfs_static.download import fetch_static
from backend.gtfs_static.load import build_schedule_index
from backend.ingestion.source import FeedBatch, LiveSource


def fmt_time(epoch) -> str:
    if not epoch:
        return "-"
    return dt.datetime.fromtimestamp(epoch, tz=NY_TZ).strftime("%H:%M:%S")


def per_route_match(snapshot: Snapshot) -> dict:
    tot = collections.Counter()
    matched = collections.Counter()
    for t in snapshot.trains:
        tot[t.route_id] += 1
        if t.matched:
            matched[t.route_id] += 1
    return {r: (matched[r], tot[r]) for r in sorted(tot)}


def staleness_histogram(batch: FeedBatch) -> dict:
    """How stale is the FIRST stop_time_update of each trip?"""
    buckets = collections.Counter()
    worst = []
    for msg in batch.messages():
        for ent in msg.entity:
            if not ent.HasField("trip_update"):
                continue
            ups = _flatten_updates(ent.trip_update)
            if not ups:
                buckets["no_updates"] += 1
                continue
            age = batch.poll_time - (ups[0].latest_time or 0)
            if age <= STALE_STOP_SECONDS:
                buckets["fresh"] += 1
            elif age <= 600:
                buckets["1-10 min stale"] += 1
            elif age <= 3600:
                buckets["10-60 min stale"] += 1
            else:
                buckets[">1 h stale"] += 1
                worst.append((age, ent.trip_update.trip.trip_id, ups[0].stop_id))
    worst.sort(reverse=True)
    return {"buckets": dict(buckets), "worst": worst[:5]}


def report(batch: FeedBatch, snapshot: Snapshot, index) -> dict:
    q = snapshot.quality
    status_counts = collections.Counter(t.status for t in snapshot.trains)
    with_vehicle = sum(1 for t in snapshot.trains if t.vehicle_stop_id or t.vehicle_timestamp)
    feed_delays = [(t.route_id, t.trip_id, t.feed_delay) for t in snapshot.trains if t.feed_delay]
    outliers = [t for t in snapshot.trains if t.outlier]
    shifted = [t for t in snapshot.trains if t.date_shifted]
    unmatched = [t for t in snapshot.trains if not t.matched]
    delays = sorted(t.delay_seconds for t in snapshot.trains if t.delay_seconds is not None)
    return {
        "poll_time": batch.poll_time,
        "feeds": [
            {"name": f.name, "ok": f.ok, "http": f.http_status, "age_s": batch.feed_ages().get(f.name),
             "entities": f.entity_count, "bytes": len(f.raw or b""), "ms": f.duration_ms, "error": f.error}
            for f in batch.feeds
        ],
        "static": {"source": index.source, "trips": index.trip_count, "feed_version": index.feed_version},
        "quality": q.to_contract(),
        "date_shifted": len(shifted),
        "per_route": per_route_match(snapshot),
        "status": dict(status_counts),
        "with_vehicle": with_vehicle,
        "delay_percentiles": {
            "n": len(delays),
            "p10": delays[len(delays) // 10] if delays else None,
            "median": delays[len(delays) // 2] if delays else None,
            "p90": delays[(len(delays) * 9) // 10] if delays else None,
        },
        "feed_delay_nonzero": {
            "count": len(feed_delays),
            "by_route": dict(collections.Counter(r for r, _, _ in feed_delays)),
            "sample": feed_delays[:5],
        },
        "outliers": [(t.route_id, t.trip_id, t.start_date.isoformat(), t.next_stop.stop_id,
                      t.next_stop.predicted_arrival, t.next_stop.scheduled_arrival) for t in outliers[:10]],
        "shifted_sample": [(t.route_id, t.trip_id, t.start_date.isoformat(), t.service_date.isoformat(),
                            t.delay_seconds) for t in shifted[:5]],
        "staleness": staleness_histogram(batch),
        "unmatched_sample": [
            {"route": t.route_id, "trip_id": t.trip_id, "key": match_key(t.trip_id),
             "key_known": bool(index.trips_by_match_key.get(match_key(t.trip_id) or "")),
             "next_stop": t.next_stop.stop_id, "start_date": t.start_date.isoformat()}
            for t in unmatched[:15]
        ],
    }


def print_report(r: dict) -> None:
    print(f"\n=== MTA live data-quality check @ {fmt_time(r['poll_time'])} NY ===")
    print(f"static schedule: {r['static']['source']} ({r['static']['trips']} trips) {r['static']['feed_version']}")
    print("\nfeeds:")
    for f in r["feeds"]:
        state = "ok " if f["ok"] else "ERR"
        age = f"age {f['age_s']:>3}s" if f["age_s"] is not None else "age   -"
        print(f"  {state} {f['name']:<8} {age}  {f['entities']:>4} entities  {f['bytes']:>7} B  {f['ms']:>5} ms  {f['error'] or ''}")
    q = r["quality"]
    print(f"\ntrains: {q['trains']}  matched: {q['matched']}  match_rate: {q['match_rate']:.1%}  "
          f"stale_dropped: {q['stale_dropped']}  outliers_rejected: {q['outliers_rejected']}  "
          f"date_shifted: {r['date_shifted']}")
    print(f"vehicle entity present for {r['with_vehicle']}/{q['trains']} trains; status: {r['status']}")
    dp = r["delay_percentiles"]
    print(f"delay_seconds (n={dp['n']}): p10={dp['p10']} median={dp['median']} p90={dp['p90']}")
    print("\nmatch rate per route:")
    line = []
    for route, (m, n) in r["per_route"].items():
        line.append(f"{route}:{m}/{n}")
    for i in range(0, len(line), 8):
        print("  " + "  ".join(f"{x:<10}" for x in line[i:i + 8]))
    print(f"\nstaleness of FIRST stop_time_update: {r['staleness']['buckets']}")
    for age, trip, stop in r["staleness"]["worst"]:
        print(f"  {age / 3600:5.1f} h stale  {trip:<22} first stop {stop}")
    fd = r["feed_delay_nonzero"]
    print(f"\nnon-zero feed `delay` field: {fd['count']} trains, by route {fd['by_route']}")
    for route, trip, d in fd["sample"]:
        print(f"  {route:<3} {trip:<22} feed_delay={d}")
    if r["outliers"]:
        print("\noutliers rejected (|delay| > 3h even after date correction):")
        for route, trip, sd, stop, pred, sched in r["outliers"]:
            print(f"  {route:<3} {trip:<22} start_date={sd} stop={stop} predicted={fmt_time(pred)} scheduled={fmt_time(sched)}")
    if r["shifted_sample"]:
        print("\ndate-shifted trips (feed start_date != operating date), sample:")
        for route, trip, sd, od, d in r["shifted_sample"]:
            print(f"  {route:<3} {trip:<22} start_date={sd} resolved={od} delay={d}")
    print(f"\nunmatched trips (sample of {len(r['unmatched_sample'])}):")
    for u in r["unmatched_sample"]:
        known = "key exists, no active service/route" if u["key_known"] else "key not in static feed"
        print(f"  {u['route']:<3} {u['trip_id']:<22} start={u['start_date']} next={u['next_stop']:<5} {known}")
    if "compare" in r:
        c = r["compare"]
        print(f"\n=== static feed comparison on the same poll ===")
        for name, v in c.items():
            print(f"  {name:<13} trips={v['trips']:>6}  matched {v['matched']}/{v['trains']} = {v['match_rate']:.1%}  "
                  f"outliers={v['outliers_rejected']}")
    print()


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--compare-base", action="store_true", help="also score the plain gtfs_subway.zip")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    t0 = time.monotonic()
    fetched = fetch_static(GTFS_STATIC_DIR)
    index = build_schedule_index(fetched.gtfs_dir, fetched.source)
    if not args.json:
        print(f"loaded {index.source} schedule in {time.monotonic() - t0:.1f}s")

    source = LiveSource()
    batch = await source.next_batch()
    await source.close()

    snapshot = build_snapshot(index, batch.messages(), batch.poll_time)
    r = report(batch, snapshot, index)

    if args.compare_base:
        with tempfile.TemporaryDirectory() as tmp:
            base_fetch = fetch_static(Path(tmp), url=GTFS_STATIC_FALLBACK_URL, fallback_url=None, conditional=False)
            base_index = build_schedule_index(base_fetch.gtfs_dir, base_fetch.source)
            base_snap = build_snapshot(base_index, batch.messages(), batch.poll_time)
        r["compare"] = {
            "base": {"trips": base_index.trip_count, **base_snap.quality.to_contract()},
            index.source: {"trips": index.trip_count, **snapshot.quality.to_contract()},
        }

    if args.json:
        print(json.dumps(r, indent=2, default=str))
    else:
        print_report(r)


if __name__ == "__main__":
    asyncio.run(main())
