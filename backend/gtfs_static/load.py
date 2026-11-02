"""Parse the unzipped static GTFS files into a ScheduleIndex.

Everything the server needs from the static schedule lives in memory (see
backend/delay/models.py); nothing from here is written to the database.
"""
from __future__ import annotations

import csv
import datetime as dt
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from backend.config import OFFICIAL_ROUTE_COLORS
from backend.delay.matcher import match_key
from backend.delay.models import (
    RouteInfo,
    ScheduleIndex,
    Service,
    StaticTrip,
    StopInfo,
    TripStops,
)

WEEKDAY_COLUMNS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _parse_hms_to_seconds(value: str) -> int:
    h, m, s = value.split(":")
    return int(h) * 3600 + int(m) * 60 + int(s)


def normalize_color(value: Optional[str], fallback: str = "808183") -> str:
    v = (value or "").strip().lstrip("#")
    if len(v) == 3:
        v = "".join(ch * 2 for ch in v)
    if len(v) != 6:
        v = fallback
    try:
        int(v, 16)
    except ValueError:
        v = fallback
    return "#" + v.upper()


def _load_services(gtfs_dir: Path) -> Dict[str, Service]:
    services: Dict[str, Service] = {}
    calendar_path = gtfs_dir / "calendar.txt"
    if calendar_path.exists():
        with open(calendar_path, newline="") as f:
            for row in csv.DictReader(f):
                weekdays = frozenset(
                    i for i, col in enumerate(WEEKDAY_COLUMNS) if row.get(col) == "1"
                )
                services[row["service_id"]] = Service(
                    service_id=row["service_id"],
                    weekdays=weekdays,
                    start_date=dt.datetime.strptime(row["start_date"], "%Y%m%d").date(),
                    end_date=dt.datetime.strptime(row["end_date"], "%Y%m%d").date(),
                )

    calendar_dates_path = gtfs_dir / "calendar_dates.txt"
    if calendar_dates_path.exists():
        added: Dict[str, set] = {}
        removed: Dict[str, set] = {}
        with open(calendar_dates_path, newline="") as f:
            for row in csv.DictReader(f):
                date = dt.datetime.strptime(row["date"], "%Y%m%d").date()
                bucket = added if row["exception_type"] == "1" else removed
                bucket.setdefault(row["service_id"], set()).add(date)
        # GTFS allows a service_id to exist ONLY in calendar_dates.txt (never
        # in calendar.txt) -- the supplemented feed does this for its per-day
        # services (L0S1, L0S2, ...). Those need a Service entry too, or they
        # are invisible to active_service_ids and every trip using them
        # silently fails to match.
        all_service_ids = set(services) | set(added) | set(removed)
        for service_id in all_service_ids:
            svc = services.get(service_id)
            services[service_id] = Service(
                service_id=service_id,
                weekdays=svc.weekdays if svc else frozenset(),
                start_date=svc.start_date if svc else dt.date.min,
                end_date=svc.end_date if svc else dt.date.max,
                added_dates=frozenset(added.get(service_id, set())),
                removed_dates=frozenset(removed.get(service_id, set())),
            )
    return services


def _load_stops(gtfs_dir: Path) -> Dict[str, StopInfo]:
    stops: Dict[str, StopInfo] = {}
    with open(gtfs_dir / "stops.txt", newline="") as f:
        for row in csv.DictReader(f):
            parent = (row.get("parent_station") or "").strip() or None
            stops[row["stop_id"]] = StopInfo(
                stop_id=row["stop_id"],
                name=row["stop_name"],
                lat=float(row["stop_lat"]),
                lon=float(row["stop_lon"]),
                parent_station=parent,
                is_station=(row.get("location_type") or "").strip() == "1",
            )
    return stops


def _load_routes(gtfs_dir: Path) -> Dict[str, RouteInfo]:
    routes: Dict[str, RouteInfo] = {}
    path = gtfs_dir / "routes.txt"
    if not path.exists():
        return routes
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            rid = row["route_id"]
            official = OFFICIAL_ROUTE_COLORS.get(rid, "808183")
            color = normalize_color(row.get("route_color"), fallback=official)
            text = normalize_color(row.get("route_text_color"), fallback="FFFFFF")
            routes[rid] = RouteInfo(
                route_id=rid,
                name=row.get("route_long_name") or row.get("route_short_name") or rid,
                color=color,
                text_color=text,
            )
    return routes


def _load_shapes(gtfs_dir: Path) -> Dict[str, List[Tuple[float, float]]]:
    path = gtfs_dir / "shapes.txt"
    shapes: Dict[str, List[Tuple[int, float, float]]] = defaultdict(list)
    if not path.exists():
        return {}
    with open(path, newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        col = {name: i for i, name in enumerate(header)}
        i_id, i_seq = col["shape_id"], col["shape_pt_sequence"]
        i_lat, i_lon = col["shape_pt_lat"], col["shape_pt_lon"]
        for row in reader:
            shapes[row[i_id]].append((int(row[i_seq]), float(row[i_lat]), float(row[i_lon])))
    out: Dict[str, List[Tuple[float, float]]] = {}
    for sid, pts in shapes.items():
        pts.sort()
        out[sid] = [(lat, lon) for _, lat, lon in pts]
    return out


def build_schedule_index(gtfs_dir: Path, source: str = "local") -> ScheduleIndex:
    gtfs_dir = Path(gtfs_dir)
    index = ScheduleIndex()
    index.services = _load_services(gtfs_dir)
    index.stops = _load_stops(gtfs_dir)
    index.routes = _load_routes(gtfs_dir)
    index.shapes = _load_shapes(gtfs_dir)

    trip_route: Dict[str, str] = {}
    token_votes: Dict[str, Counter] = defaultdict(Counter)
    with open(gtfs_dir / "trips.txt", newline="") as f:
        for row in csv.DictReader(f):
            trip_id = row["trip_id"]
            # Static trip_id is "{service_prefix}_{time}_{route}..{direction}
            # {pathcode}" -- strip the service_prefix before computing the
            # match key, which itself expects to see "{time}_{route}...".
            if "_" not in trip_id:
                continue
            suffix = trip_id.split("_", 1)[1]
            key = match_key(suffix)
            if key is None:
                continue
            token_votes[row["route_id"]][key.split("_", 1)[1].split("..", 1)[0]] += 1
            shape_id = (row.get("shape_id") or "").strip()
            index.trips_by_match_key[key].append(
                StaticTrip(
                    trip_id=trip_id,
                    route_id=row["route_id"],
                    service_id=row["service_id"],
                    direction_id=row.get("direction_id", "") or "",
                    shape_id=shape_id,
                )
            )
            trip_route[trip_id] = row["route_id"]
            if shape_id and shape_id in index.shapes:
                index.route_shapes[row["route_id"]].add(shape_id)
    index.trip_count = len(trip_route)
    index.route_families = {rid: votes.most_common(1)[0][0] for rid, votes in token_votes.items()}

    # stop_times.txt is by far the largest file (2.4M rows in the supplemented
    # feed): use csv.reader with column indices, group rows per trip, and
    # intern identical stop sequences so they share one tuple.
    interned: Dict[Tuple[str, ...], Tuple[str, ...]] = {}
    station_routes: Dict[str, set] = defaultdict(set)
    seen_patterns: set = set()

    def flush(trip_id: str, rows: List[Tuple[int, str, int]]) -> None:
        rows.sort()
        stop_ids = tuple(r[1] for r in rows)
        stop_ids = interned.setdefault(stop_ids, stop_ids)
        index.trip_stops[trip_id] = TripStops(stop_ids, [r[2] for r in rows])
        route_id = trip_route.get(trip_id)
        if route_id is not None:
            pattern = (route_id, stop_ids)
            if pattern not in seen_patterns:
                seen_patterns.add(pattern)
                for sid in stop_ids:
                    info = index.stops.get(sid)
                    parent = (info.parent_station if info else None) or sid
                    station_routes[parent].add(route_id)

    with open(gtfs_dir / "stop_times.txt", newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        col = {name: i for i, name in enumerate(header)}
        i_trip, i_stop, i_seq = col["trip_id"], col["stop_id"], col["stop_sequence"]
        i_arr = col["arrival_time"]
        i_dep = col.get("departure_time")
        current_trip: Optional[str] = None
        rows: List[Tuple[int, str, int]] = []
        for row in reader:
            trip_id = row[i_trip]
            if trip_id != current_trip:
                if current_trip is not None and rows:
                    flush(current_trip, rows)
                current_trip, rows = trip_id, []
            t = row[i_arr] or (row[i_dep] if i_dep is not None else "")
            if not t:
                continue
            rows.append((int(row[i_seq]), row[i_stop], _parse_hms_to_seconds(t)))
        if current_trip is not None and rows:
            flush(current_trip, rows)

    index.station_routes = {k: sorted(v) for k, v in station_routes.items()}

    feed_info = gtfs_dir / "feed_info.txt"
    if feed_info.exists():
        with open(feed_info, newline="") as f:
            for row in csv.DictReader(f):
                index.feed_version = row.get("feed_version", "") or ""
                break

    index.source = source
    index.loaded_at = int(time.time())
    return index
