"""Turn decoded GTFS-RT feeds into the per-train state object the contract
(docs/mvp-contract.md, `/api/state`) describes, plus the data the ground-truth
tracker needs. Pure: no I/O, no clock -- `now` is passed in.
"""
from __future__ import annotations

import datetime as dt
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from backend.config import (
    MAX_PLAUSIBLE_DELAY_SECONDS,
    NY_TZ,
    STALE_STOP_SECONDS,
    UPCOMING_STOPS,
)
from backend.delay.calculator import scheduled_epoch_seconds
from backend.delay.matcher import resolve_trip
from backend.delay.models import ScheduleIndex

VEHICLE_STATUS = {0: "INCOMING_AT", 1: "STOPPED_AT", 2: "IN_TRANSIT_TO"}
VEHICLE_FRESH_SECONDS = 600  # vehicle entity must be this recent to anchor a train by itself


@dataclass
class StopUpdate:
    """One stop_time_update, flattened."""
    stop_id: str
    arrival: Optional[int]
    departure: Optional[int]
    feed_delay: Optional[int]  # raw delay field if MTA set it to non-zero

    @property
    def predicted_arrival(self) -> Optional[int]:
        return self.arrival if self.arrival is not None else self.departure

    @property
    def latest_time(self) -> Optional[int]:
        """The later of arrival/departure: a stop is only 'passed' once both
        are in the past (trains dwell at terminals for minutes)."""
        times = [t for t in (self.arrival, self.departure) if t is not None]
        return max(times) if times else None


@dataclass
class StopPrediction:
    stop_id: str
    predicted_arrival: int
    scheduled_arrival: Optional[int]
    delay_seconds: Optional[int]


@dataclass
class TrainState:
    trip_id: str
    trip_key: str              # "{start_date}:{trip_id}" -- unique across days
    route_id: str
    direction: str
    status: str
    start_date: dt.date
    service_date: Optional[dt.date]
    static_trip_id: Optional[str]
    next_stop: StopPrediction
    prev_stop_id: Optional[str]
    segment_seconds: Optional[int]
    feed_delay: Optional[int]
    upcoming: List[StopPrediction]
    vehicle_stop_id: Optional[str]
    vehicle_timestamp: Optional[int]
    outlier: bool = False
    date_shifted: bool = False
    # every non-stale prediction incl. next_stop, for the ground-truth tracker
    predictions: List[StopPrediction] = field(default_factory=list)

    @property
    def matched(self) -> bool:
        return self.static_trip_id is not None

    @property
    def delay_seconds(self) -> Optional[int]:
        return self.next_stop.delay_seconds

    def to_contract(self, index: ScheduleIndex) -> dict:
        ns = index.stops.get(self.next_stop.stop_id)
        prev = None
        if self.prev_stop_id is not None:
            ps = index.stops.get(self.prev_stop_id)
            prev = {
                "stop_id": self.prev_stop_id,
                "name": ps.name if ps else None,
                "lat": ps.lat if ps else None,
                "lon": ps.lon if ps else None,
            }
        return {
            "trip_id": self.trip_id,
            "route_id": self.route_id,
            "direction": self.direction,
            "status": self.status,
            "next_stop": {
                "stop_id": self.next_stop.stop_id,
                "name": ns.name if ns else None,
                "lat": ns.lat if ns else None,
                "lon": ns.lon if ns else None,
                "predicted_arrival": self.next_stop.predicted_arrival,
                "scheduled_arrival": self.next_stop.scheduled_arrival,
                "delay_seconds": self.next_stop.delay_seconds,
            },
            "prev_stop": prev,
            "segment_seconds": self.segment_seconds,
            "delay_seconds": self.next_stop.delay_seconds,
            "feed_delay": self.feed_delay,
            "upcoming": [
                {
                    "stop_id": u.stop_id,
                    "name": index.stop_name(u.stop_id),
                    "predicted_arrival": u.predicted_arrival,
                    "scheduled_arrival": u.scheduled_arrival,
                    "delay_seconds": u.delay_seconds,
                }
                for u in self.upcoming
            ],
        }


@dataclass
class Quality:
    trains: int = 0
    matched: int = 0
    stale_dropped: int = 0
    outliers_rejected: int = 0
    unmatched_by_route: Dict[str, int] = field(default_factory=dict)
    date_shifted: int = 0  # informational, not in the contract payload

    @property
    def match_rate(self) -> float:
        return round(self.matched / self.trains, 3) if self.trains else 0.0

    def to_contract(self) -> dict:
        return {
            "trains": self.trains,
            "matched": self.matched,
            "match_rate": self.match_rate,
            "stale_dropped": self.stale_dropped,
            "outliers_rejected": self.outliers_rejected,
            "unmatched_by_route": dict(sorted(self.unmatched_by_route.items())),
        }


@dataclass
class Snapshot:
    generated_at: int
    trains: List[TrainState]
    quality: Quality
    unmatched_trip_ids: List[str] = field(default_factory=list)

    def to_contract(self, index: ScheduleIndex, feed_ages: Dict[str, Optional[int]]) -> dict:
        return {
            "generated_at": self.generated_at,
            "feed_ages": feed_ages,
            "quality": self.quality.to_contract(),
            "trains": [t.to_contract(index) for t in self.trains],
        }


def _direction_from_stop_id(stop_id: str) -> str:
    # NYCT platform stop_ids are always suffixed N or S (e.g. "137S", "902N"),
    # including shuttles (GS/FS/H) and SIR -- this is far more reliable than
    # trying to parse direction out of the trip_id, whose path-code suffix is
    # inconsistently present/absent across routes (see matcher.py).
    if stop_id and stop_id[-1] in ("N", "S"):
        return stop_id[-1]
    return "?"


def _parse_start_date(value: str, now: int) -> dt.date:
    try:
        return dt.datetime.strptime(value, "%Y%m%d").date()
    except (ValueError, TypeError):
        return dt.datetime.fromtimestamp(now, tz=NY_TZ).date()


def _flatten_updates(trip_update) -> List[StopUpdate]:
    out = []
    for stu in trip_update.stop_time_update:
        arrival = departure = None
        feed_delay = None
        if stu.HasField("arrival") and stu.arrival.time:
            arrival = int(stu.arrival.time)
            if stu.arrival.delay:
                feed_delay = int(stu.arrival.delay)
        if stu.HasField("departure") and stu.departure.time:
            departure = int(stu.departure.time)
            if feed_delay is None and stu.departure.delay:
                feed_delay = int(stu.departure.delay)
        if arrival is None and departure is None:
            continue
        out.append(StopUpdate(stu.stop_id, arrival, departure, feed_delay))
    return out


def select_next_stop(
    updates: List[StopUpdate],
    now: int,
    vehicle_stop_id: Optional[str],
    vehicle_status: str,
    vehicle_timestamp: Optional[int] = None,
    stale_seconds: int = STALE_STOP_SECONDS,
    vehicle_fresh_seconds: int = VEHICLE_FRESH_SECONDS,
) -> Optional[int]:
    """Index into `updates` of the stop to call `next_stop`, or None if nothing
    is usable. Rule (contract): the first update whose time is not stale
    (>= now - 60s), else the vehicle's current stop if it appears in the list.
    A STOPPED_AT vehicle that names a non-stale stop in the list wins outright:
    the train is physically there, so that's never a ghost.

    The vehicle fallback only counts if the vehicle entity itself is recent:
    the feed keeps yesterday's finished trips around for a day with a vehicle
    STOPPED_AT their terminal, timestamped ~20 h ago. Those are ghosts too.
    """
    cutoff = now - stale_seconds
    if vehicle_status == "STOPPED_AT" and vehicle_stop_id:
        for i, u in enumerate(updates):
            if u.stop_id == vehicle_stop_id and (u.latest_time or 0) >= cutoff:
                return i
    for i, u in enumerate(updates):
        if (u.latest_time or 0) >= cutoff:
            return i
    if vehicle_stop_id and vehicle_timestamp and now - vehicle_timestamp <= vehicle_fresh_seconds:
        for i, u in enumerate(updates):
            if u.stop_id == vehicle_stop_id:
                return i
    return None


def _collect(feed_messages: Iterable) -> Tuple[list, dict]:
    trip_updates = []
    vehicles: Dict[str, object] = {}
    for feed in feed_messages:
        if feed is None:
            continue
        for entity in feed.entity:
            if entity.HasField("vehicle"):
                v = entity.vehicle
                if v.trip.trip_id:
                    vehicles[v.trip.trip_id] = v
            if entity.HasField("trip_update"):
                trip_updates.append(entity.trip_update)
    return trip_updates, vehicles


def _delay_or_none(predicted: int, scheduled: Optional[int]) -> Optional[int]:
    if scheduled is None:
        return None
    d = predicted - scheduled
    return d if abs(d) <= MAX_PLAUSIBLE_DELAY_SECONDS else None


def build_snapshot(index: ScheduleIndex, feed_messages: Iterable, now: int) -> Snapshot:
    trip_updates, vehicles = _collect(feed_messages)
    quality = Quality()
    unmatched_by_route: Counter = Counter()
    unmatched_ids: List[str] = []
    trains: List[TrainState] = []
    seen_keys = set()

    for tu in trip_updates:
        trip = tu.trip
        trip_id = trip.trip_id
        route_id = trip.route_id
        start_date = _parse_start_date(trip.start_date, now)
        trip_key = f"{start_date.isoformat()}:{trip_id}"
        if trip_key in seen_keys:
            continue  # same trip in two feeds; keep the first
        seen_keys.add(trip_key)

        vehicle = vehicles.get(trip_id)
        vehicle_stop_id: Optional[str] = None
        vehicle_ts: Optional[int] = None
        status = "UNKNOWN"
        if vehicle is not None:
            vehicle_stop_id = vehicle.stop_id or None
            vehicle_ts = int(vehicle.timestamp) or None
            status = VEHICLE_STATUS.get(vehicle.current_status, "UNKNOWN")

        updates = _flatten_updates(tu)
        next_i = select_next_stop(updates, now, vehicle_stop_id, status, vehicle_ts)
        if next_i is None:
            quality.stale_dropped += 1
            continue
        next_update = updates[next_i]
        next_pred = next_update.predicted_arrival

        resolved = resolve_trip(index, trip_id, route_id, start_date, next_update.stop_id, next_pred)

        static_trip_id = None
        service_date = None
        prev_stop_id = None
        segment = None
        if resolved is None:
            unmatched_by_route[route_id] += 1
            unmatched_ids.append(trip_id)
            next_stop = StopPrediction(next_update.stop_id, next_pred, None, None)
        else:
            static_trip_id = resolved.static_trip.trip_id
            service_date = resolved.service_date
            if resolved.outlier:
                quality.outliers_rejected += 1
            if resolved.date_shifted:
                quality.date_shifted += 1
            next_stop = StopPrediction(
                next_update.stop_id, next_pred, resolved.scheduled_arrival, resolved.delay_seconds
            )
            stops = index.trip_stops.get(static_trip_id)
            if stops is not None:
                prev = stops.previous(next_update.stop_id)
                if prev is not None:
                    prev_stop_id, segment = prev

        predictions = [next_stop]
        upcoming: List[StopPrediction] = []
        for u in updates[next_i + 1:]:
            pred = u.predicted_arrival
            sched = None
            if static_trip_id is not None and service_date is not None:
                sched = scheduled_epoch_seconds(index, static_trip_id, u.stop_id, service_date)
            sp = StopPrediction(u.stop_id, pred, sched, _delay_or_none(pred, sched))
            predictions.append(sp)
            if len(upcoming) < UPCOMING_STOPS:
                upcoming.append(sp)

        trains.append(
            TrainState(
                trip_id=trip_id,
                trip_key=trip_key,
                route_id=route_id,
                direction=_direction_from_stop_id(next_update.stop_id),
                status=status,
                start_date=start_date,
                service_date=service_date,
                static_trip_id=static_trip_id,
                next_stop=next_stop,
                prev_stop_id=prev_stop_id,
                segment_seconds=segment,
                feed_delay=next_update.feed_delay,
                upcoming=upcoming,
                vehicle_stop_id=vehicle_stop_id,
                vehicle_timestamp=vehicle_ts,
                outlier=bool(resolved and resolved.outlier),
                date_shifted=bool(resolved and resolved.date_shifted),
                predictions=predictions,
            )
        )

    quality.trains = len(trains)
    quality.matched = sum(1 for t in trains if t.matched)
    quality.unmatched_by_route = dict(unmatched_by_route)
    return Snapshot(generated_at=now, trains=trains, quality=quality, unmatched_trip_ids=unmatched_ids)


def route_stats(snapshot: Snapshot) -> List[dict]:
    """Per-route aggregates for one poll cycle (feeds the route_stats table)."""
    by_route: Dict[str, List[TrainState]] = {}
    for t in snapshot.trains:
        by_route.setdefault(t.route_id, []).append(t)
    rows = []
    for route_id, ts in sorted(by_route.items()):
        delays = sorted(t.delay_seconds for t in ts if t.delay_seconds is not None)
        rows.append({
            "t": snapshot.generated_at,
            "route_id": route_id,
            "n_trains": len(ts),
            "n_matched": sum(1 for t in ts if t.matched),
            "median_delay": _percentile(delays, 0.5),
            "p90_delay": _percentile(delays, 0.9),
        })
    return rows


def _percentile(sorted_values: List[int], q: float) -> Optional[int]:
    if not sorted_values:
        return None
    k = (len(sorted_values) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(sorted_values) - 1)
    return int(round(sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (k - lo)))
