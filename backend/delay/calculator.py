"""Compute delay = predicted (realtime) time - scheduled (static) time.

MTA's GTFS-RT feed leaves the `arrival.delay`/`departure.delay` fields at 0
for most routes (the L does fill them in -- we surface that raw value as
`feed_delay`). The delay this project reports is always derived ourselves
from the gap between the realtime prediction and the static timetable.
"""
from __future__ import annotations

import datetime as dt
from typing import Optional

from backend.config import NY_TZ
from backend.delay.models import ScheduleIndex


def service_midnight_epoch(service_date: dt.date) -> int:
    """Unix time of the GTFS "midnight" of `service_date` in New York.

    GTFS defines stop times relative to *noon minus 12 hours*, not to local
    midnight, precisely so that on DST-change days a scheduled "12:15:30" is
    still 12:15:30 on the wall clock. Using plain local midnight would make
    every time after 02:00 on the fall-back Sunday one hour early.
    """
    noon = dt.datetime(service_date.year, service_date.month, service_date.day, 12, tzinfo=NY_TZ)
    return int(noon.timestamp()) - 12 * 3600


def scheduled_epoch_seconds(
    index: ScheduleIndex, static_trip_id: str, stop_id: str, service_date: dt.date
) -> Optional[int]:
    """The scheduled arrival time at `stop_id`, as a Unix timestamp.

    GTFS allows arrival_time past 24:00:00 for trips that run past midnight,
    so we add seconds-since-midnight to local midnight rather than parsing a
    wall-clock time directly.
    """
    stops = index.trip_stops.get(static_trip_id)
    if stops is None:
        return None
    seconds = stops.arrival(stop_id)
    if seconds is None:
        return None
    return service_midnight_epoch(service_date) + int(seconds)


def delay_seconds(predicted_epoch: int, scheduled_epoch: int) -> int:
    """Positive = late, negative = early/ahead of schedule."""
    return predicted_epoch - scheduled_epoch
