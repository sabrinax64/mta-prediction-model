import datetime as dt

from backend.config import NY_TZ
from backend.delay.calculator import delay_seconds, scheduled_epoch_seconds, service_midnight_epoch
from backend.delay.models import ScheduleIndex, TripStops


def make_index(trip_id="trip-1", stops=("137S",), arrivals=(7 * 3600 + 58 * 60 + 50,)):
    index = ScheduleIndex()
    index.trip_stops[trip_id] = TripStops(stops, arrivals)
    return index


def test_scheduled_epoch_seconds_converts_time_of_day_to_unix_time():
    index = make_index()  # 07:58:50
    epoch = scheduled_epoch_seconds(index, "trip-1", "137S", dt.date(2026, 10, 19))
    expected = dt.datetime(2026, 10, 19, 7, 58, 50, tzinfo=NY_TZ)
    assert epoch == int(expected.timestamp())


def test_scheduled_epoch_seconds_handles_past_midnight_times():
    # GTFS allows e.g. "25:10:00" for a trip that departs at 1:10 AM the next day.
    index = make_index(arrivals=(25 * 3600 + 10 * 60,))
    epoch = scheduled_epoch_seconds(index, "trip-1", "137S", dt.date(2026, 10, 19))
    expected = dt.datetime(2026, 10, 20, 1, 10, 0, tzinfo=NY_TZ)
    assert epoch == int(expected.timestamp())


def test_scheduled_epoch_seconds_returns_none_when_unknown():
    index = ScheduleIndex()
    assert scheduled_epoch_seconds(index, "trip-1", "137S", dt.date(2026, 10, 19)) is None
    index = make_index()
    assert scheduled_epoch_seconds(index, "trip-1", "999N", dt.date(2026, 10, 19)) is None


def test_dst_fall_back_day_keeps_wall_clock_times():
    # 2026-11-01 is the fall-back Sunday (25 hours long). GTFS times are
    # relative to noon-12h, so "12:15:30" must still be 12:15:30 local -- the
    # naive midnight+seconds formula gives 11:15:30 (seen live as +3600s
    # "delays" on every 6 train that day).
    index = make_index(arrivals=(12 * 3600 + 15 * 60 + 30,))
    epoch = scheduled_epoch_seconds(index, "trip-1", "137S", dt.date(2026, 11, 1))
    local = dt.datetime.fromtimestamp(epoch, tz=NY_TZ)
    assert (local.hour, local.minute, local.second) == (12, 15, 30)


def test_dst_spring_forward_day():
    # 2026-03-08: 23-hour day. 05:00:00 must still be 05:00 local.
    index = make_index(arrivals=(5 * 3600,))
    epoch = scheduled_epoch_seconds(index, "trip-1", "137S", dt.date(2026, 3, 8))
    local = dt.datetime.fromtimestamp(epoch, tz=NY_TZ)
    assert (local.hour, local.minute) == (5, 0)


def test_service_midnight_is_local_midnight_on_ordinary_days():
    assert service_midnight_epoch(dt.date(2026, 10, 19)) == int(
        dt.datetime(2026, 10, 19, tzinfo=NY_TZ).timestamp()
    )


def test_delay_seconds_positive_means_late():
    assert delay_seconds(predicted_epoch=1000, scheduled_epoch=700) == 300


def test_delay_seconds_negative_means_early():
    assert delay_seconds(predicted_epoch=700, scheduled_epoch=1000) == -300
