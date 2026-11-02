"""Match a GTFS-Realtime trip to the static-schedule trip it corresponds to.

MTA's realtime trip_id (e.g. "079850_1..S15R") is NOT the same string as the
static GTFS trip_id (e.g. "XL0S1-1-1094-S02_079850_1..S15R") -- it's missing
the service/shape prefix. But the tail of the static trip_id always starts
with the realtime trip_id's "{origin_time}_{route}..{direction}" portion.
That much is exact, not fuzzy; confirmed against the live feed. What ISN'T
reliable, also confirmed against the live feed: the trailing path code after
the direction letter. Realtime trip_ids routinely omit it (e.g. L trains
report "121450_L..S", never "121450_L..S01R"), the SIR feed drops a "." it
should have ("121100_SI.S03R" instead of "121100_SI..S03R"), and reroutes use
codes like "A..S58X004" that the schedule spells differently. So matching is
done on the normalized "{time}_{route}..{direction}" key, not the full suffix.

Service date: the realtime `start_date` is usually the operating date, but
some trips (seen on 6/6X) carry TOMORROW's date while their predicted times
are today, which naively produces delays of about -86,400s. `resolve_trip`
tries start_date and +-1 day, keeps only dates with an active service, and
picks the candidate whose delay at the reference stop is smallest in
magnitude. Delays beyond MAX_PLAUSIBLE_DELAY_SECONDS are rejected.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import List, Optional

from backend.config import MAX_PLAUSIBLE_DELAY_SECONDS
from backend.delay.calculator import scheduled_epoch_seconds, service_midnight_epoch
from backend.delay.models import ScheduleIndex, StaticTrip

SERVICE_DAY_SECONDS = 30 * 3600  # a GTFS service day can run past 24:00


def match_key(trip_id: str) -> Optional[str]:
    """Normalizes a trip_id (static or realtime) down to
    "{time}_{route}..{direction}", dropping any trailing path code and fixing
    SIR's missing second "." Returns None if trip_id doesn't fit the expected
    shape at all.
    """
    if "_" not in trip_id:
        return None
    time_part, rest = trip_id.split("_", 1)
    if ".." in rest:
        route_part, tail = rest.split("..", 1)
    elif "." in rest:
        route_part, tail = rest.split(".", 1)
    else:
        return None
    if not tail:
        return None
    direction = tail[0]
    return f"{time_part}_{route_token(route_part)}..{direction}"


def route_token(route_part: str) -> str:
    """The route token inside a trip_id names the line *family*: the static
    schedule writes 7X trips as "..._7..S36R" (route_id 7X) while the realtime
    feed writes "051750_7X..S". Strip the express suffix so both agree.
    W trips carry "N" and Z trips "J" in both feeds, so nothing to do there."""
    if len(route_part) > 1 and route_part.endswith("X"):
        return route_part[:-1]
    return route_part


def candidate_static_trips(
    index: ScheduleIndex,
    realtime_trip_id: str,
    route_id: str,
    date: dt.date,
) -> List[StaticTrip]:
    """All static trips with the same match key whose service runs on `date`
    and whose route is the same line family (6 vs 6X, 7 vs 7X, N vs W ...):
    MTA's realtime feed labels some trips 6X that the schedule files as 6."""
    key = match_key(realtime_trip_id)
    if key is None:
        return []
    candidates = index.trips_by_match_key.get(key)
    if not candidates:
        return []
    active = index.active_service_ids(date)
    family = index.route_family(route_id)
    return [
        t for t in candidates
        if (t.route_id == route_id or index.route_family(t.route_id) == family)
        and t.service_id in active
    ]


def find_static_trip(
    index: ScheduleIndex,
    realtime_trip_id: str,
    route_id: str,
    start_date: dt.date,
) -> Optional[StaticTrip]:
    """Single-date match (no date correction). Kept for callers that already
    know the operating date; `resolve_trip` is what the live pipeline uses."""
    matches = candidate_static_trips(index, realtime_trip_id, route_id, start_date)
    return matches[0] if matches else None


@dataclass
class ResolvedTrip:
    static_trip: StaticTrip
    service_date: dt.date          # the operating date we settled on
    date_shifted: bool             # True if != the feed's start_date
    scheduled_arrival: Optional[int]  # at the reference stop, epoch seconds
    delay_seconds: Optional[int]      # None if no schedule for that stop
    outlier: bool                     # |delay| exceeded the plausibility cap


def resolve_trip(
    index: ScheduleIndex,
    realtime_trip_id: str,
    route_id: str,
    start_date: dt.date,
    reference_stop_id: Optional[str],
    predicted_arrival: Optional[int],
    max_abs_delay: int = MAX_PLAUSIBLE_DELAY_SECONDS,
) -> Optional[ResolvedTrip]:
    """Pick the (static trip, operating date) pair that best explains the
    realtime prediction at `reference_stop_id`.

    Returns None when no static trip matches on any candidate date. If trips
    match but none schedule the reference stop (reroute, unknown stop), the
    start_date match is returned with delay_seconds=None.

    A shifted date (+-1) is only considered when the prediction actually
    falls inside that date's service day (local midnight .. midnight+30h), so
    a Monday train is never scored against Sunday's timetable just because
    Sunday happened to have a trip at the same clock time.
    """
    best: Optional[ResolvedTrip] = None
    fallback: Optional[ResolvedTrip] = None
    for offset in (0, -1, 1):
        date = start_date + dt.timedelta(days=offset)
        if offset != 0:
            if predicted_arrival is None:
                continue
            day_start = service_midnight_epoch(date)
            if not (day_start <= predicted_arrival < day_start + SERVICE_DAY_SECONDS):
                continue
        for trip in candidate_static_trips(index, realtime_trip_id, route_id, date):
            sched = None
            if reference_stop_id is not None:
                sched = scheduled_epoch_seconds(index, trip.trip_id, reference_stop_id, date)
            if sched is None or predicted_arrival is None:
                if fallback is None:
                    fallback = ResolvedTrip(trip, date, offset != 0, None, None, False)
                continue
            delay = predicted_arrival - sched
            if best is None or abs(delay) < abs(best.delay_seconds):
                best = ResolvedTrip(trip, date, offset != 0, sched, delay, False)
    if best is None:
        return fallback
    if abs(best.delay_seconds) > max_abs_delay:
        best.outlier = True
        best.delay_seconds = None
    return best
