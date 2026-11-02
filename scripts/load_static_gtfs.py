"""Force-refresh the static GTFS schedule on disk and sanity-check it.

The server does this itself (conditional GET at startup and every few hours);
run this manually to force a re-download, or to inspect what's in the feed.

Usage: python -m scripts.load_static_gtfs [--url URL]
"""
from __future__ import annotations

import argparse
import datetime as dt
import time

from backend.config import GTFS_STATIC_DIR, GTFS_STATIC_URL, NY_TZ
from backend.gtfs_static.download import fetch_static
from backend.gtfs_static.load import build_schedule_index


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=GTFS_STATIC_URL)
    args = parser.parse_args()

    print(f"downloading {args.url} ...")
    result = fetch_static(base=GTFS_STATIC_DIR, url=args.url, conditional=False)
    print(f"extracted to {result.gtfs_dir} (source={result.source}, etag={result.etag})")

    t0 = time.monotonic()
    index = build_schedule_index(result.gtfs_dir, result.source)
    today = dt.datetime.now(tz=NY_TZ).date()
    active = index.active_service_ids(today)
    print(f"index built in {time.monotonic() - t0:.1f}s: {index.trip_count} trips, "
          f"{len(index.trip_stops)} with stop_times, {len(index.stops)} stops, "
          f"{len(index.routes)} routes, {len(index.shapes)} shapes")
    print(f"feed_version: {index.feed_version}")
    print(f"services active today ({today}): {sorted(active)}")


if __name__ == "__main__":
    main()
