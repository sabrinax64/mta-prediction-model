"""In-memory representation of the static GTFS schedule.

Rebuilt whenever the static feed is (re)loaded (see backend/gtfs_static/) and
swapped into the running app atomically, so every 30s poll can match and diff
against it without touching the database.

Memory matters here: the supplemented feed has ~2.4M stop_times rows. Each
trip's stops are kept as one interned tuple of stop_ids (identical stop
sequences share a tuple) plus a compact array of arrival seconds.
"""
from __future__ import annotations

import datetime as dt
from array import array
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class StaticTrip:
    trip_id: str
    route_id: str
    service_id: str
    direction_id: str
    shape_id: str = ""


@dataclass(frozen=True)
class Service:
    service_id: str
    weekdays: frozenset  # set of int, 0=Monday .. 6=Sunday
    start_date: dt.date
    end_date: dt.date
    added_dates: frozenset = field(default_factory=frozenset)
    removed_dates: frozenset = field(default_factory=frozenset)

    def active_on(self, date: dt.date) -> bool:
        if date in self.removed_dates:
            return False
        if date in self.added_dates:
            return True
        return (
            self.start_date <= date <= self.end_date
            and date.weekday() in self.weekdays
        )


@dataclass(frozen=True)
class StopInfo:
    stop_id: str
    name: str
    lat: float
    lon: float
    parent_station: Optional[str] = None
    is_station: bool = False  # location_type == 1


@dataclass(frozen=True)
class RouteInfo:
    route_id: str
    name: str
    color: str       # "#RRGGBB"
    text_color: str  # "#RRGGBB"


class TripStops:
    """Ordered stops of one static trip: stop_ids in stop_sequence order and
    the scheduled arrival at each, in seconds since the service day's
    midnight (GTFS allows >= 24:00:00 for trips running past midnight)."""

    __slots__ = ("stop_ids", "arrivals")

    def __init__(self, stop_ids: Sequence[str], arrivals: Sequence[int]):
        if len(stop_ids) != len(arrivals):
            raise ValueError("stop_ids and arrivals must have the same length")
        self.stop_ids: Tuple[str, ...] = tuple(stop_ids)
        self.arrivals = array("i", arrivals)

    def __len__(self) -> int:
        return len(self.stop_ids)

    def position(self, stop_id: str) -> Optional[int]:
        try:
            return self.stop_ids.index(stop_id)
        except ValueError:
            return None

    def arrival(self, stop_id: str) -> Optional[int]:
        pos = self.position(stop_id)
        return None if pos is None else self.arrivals[pos]

    def previous(self, stop_id: str) -> Optional[Tuple[str, int]]:
        """(prev_stop_id, scheduled running seconds prev->stop) or None if the
        stop is first/unknown."""
        pos = self.position(stop_id)
        if pos is None or pos == 0:
            return None
        return self.stop_ids[pos - 1], int(self.arrivals[pos] - self.arrivals[pos - 1])


@dataclass
class ScheduleIndex:
    """Everything the live matcher/snapshot/API need, keyed for O(1) lookups."""

    # canonical match key (see backend/delay/matcher.py:match_key) -> candidates.
    trips_by_match_key: Dict[str, List[StaticTrip]] = field(default_factory=lambda: defaultdict(list))
    # static trip_id -> ordered stops
    trip_stops: Dict[str, TripStops] = field(default_factory=dict)
    # service_id -> Service
    services: Dict[str, Service] = field(default_factory=dict)
    # stop_id -> StopInfo (platforms and parent stations)
    stops: Dict[str, StopInfo] = field(default_factory=dict)
    # parent station stop_id -> sorted route_ids serving it
    station_routes: Dict[str, List[str]] = field(default_factory=dict)
    # route_id -> RouteInfo
    routes: Dict[str, RouteInfo] = field(default_factory=dict)
    # route_id -> the route token its trip_ids carry (W -> "N", 6X -> "6", ...),
    # learned from trips.txt; see matcher.route_token
    route_families: Dict[str, str] = field(default_factory=dict)
    # shape_id -> [(lat, lon), ...] in shape_pt_sequence order
    shapes: Dict[str, List[Tuple[float, float]]] = field(default_factory=dict)
    # route_id -> set of shape_ids used by its trips
    route_shapes: Dict[str, set] = field(default_factory=lambda: defaultdict(set))

    # provenance, surfaced by /api/health
    source: str = "unknown"      # "supplemented" | "base" | "local"
    loaded_at: int = 0
    trip_count: int = 0
    feed_version: str = ""

    def active_service_ids(self, date: dt.date) -> set:
        return {sid for sid, svc in self.services.items() if svc.active_on(date)}

    def route_family(self, route_id: str) -> str:
        fam = self.route_families.get(route_id)
        if fam is not None:
            return fam
        if len(route_id) > 1 and route_id.endswith("X"):
            return route_id[:-1]
        return route_id

    def stop_name(self, stop_id: str) -> Optional[str]:
        info = self.stops.get(stop_id)
        return info.name if info else None

    def stations(self) -> List[dict]:
        out = []
        for stop in self.stops.values():
            if stop.is_station:
                out.append({
                    "stop_id": stop.stop_id,
                    "name": stop.name,
                    "lat": stop.lat,
                    "lon": stop.lon,
                    "routes": self.station_routes.get(stop.stop_id, []),
                })
        out.sort(key=lambda s: s["stop_id"])
        return out
