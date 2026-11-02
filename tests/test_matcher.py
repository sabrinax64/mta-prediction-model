import datetime as dt

from backend.config import NY_TZ
from backend.delay.calculator import service_midnight_epoch
from backend.delay.matcher import find_static_trip, match_key, resolve_trip, route_token
from backend.delay.models import ScheduleIndex, Service, StaticTrip, TripStops

MONDAY = dt.date(2026, 10, 19)  # a real Monday
SUNDAY = dt.date(2026, 10, 18)


def _service(service_id, weekdays):
    return Service(
        service_id=service_id,
        weekdays=frozenset(weekdays),
        start_date=dt.date(2026, 1, 1),
        end_date=dt.date(2026, 12, 31),
    )


def make_index() -> ScheduleIndex:
    index = ScheduleIndex()
    index.services = {
        "Weekday": _service("Weekday", {0, 1, 2, 3, 4}),
        "Sunday": _service("Sunday", {6}),
    }
    # Static trip_ids carry the full path code ("S15R"); the key is the
    # normalized "{time}_{route}..{direction}" the realtime feed also uses.
    index.trips_by_match_key[match_key("079850_1..S15R")] = [
        StaticTrip("XL0S1-1-1094-S02_079850_1..S15R", "1", "Weekday", "1"),
        StaticTrip("ASP26GEN-1-1094-S02_079850_1..S15R", "1", "Sunday", "1"),
    ]
    index.trips_by_match_key[match_key("000650_L..N01R")] = [
        StaticTrip("BSP26GEN-L027-Weekday-00_000650_L..N01R", "L", "Weekday", "0"),
    ]
    index.trips_by_match_key[match_key("000600_SI..S03R")] = [
        StaticTrip("SIR-SP2026-SI017-Weekday-00_000600_SI..S03R", "SI", "Weekday", "1"),
    ]
    # 7X: static spells the trip "..._7..S36R" under route_id 7X; realtime
    # says "051750_7X..S" with route_id 7X.
    index.trips_by_match_key[match_key("051750_7..S36R")] = [
        StaticTrip("L0S1-7-1064-S01_051750_7..S36R", "7X", "Weekday", "1"),
    ]
    # 6X in the realtime feed, filed as plain 6 in the schedule.
    index.trips_by_match_key[match_key("071750_6..S02R")] = [
        StaticTrip("L0S1-6-3031-S01_071750_6..S01R", "6", "Weekday", "1"),
    ]
    index.route_families = {"7X": "7", "6X": "6", "6": "6", "7": "7", "W": "N", "N": "N"}
    # 13:17:50 origin, stop 137S at 13:30:00 for both the weekday and Sunday variants
    for tid in ("XL0S1-1-1094-S02_079850_1..S15R", "ASP26GEN-1-1094-S02_079850_1..S15R"):
        index.trip_stops[tid] = TripStops(("101S", "137S", "139S"), (13 * 3600 + 17 * 60 + 50, 13 * 3600 + 30 * 60, 13 * 3600 + 33 * 60))
    return index


def _local(date: dt.date, h: int, m: int = 0, s: int = 0) -> int:
    return int(dt.datetime(date.year, date.month, date.day, h, m, s, tzinfo=NY_TZ).timestamp())


# -- match_key / find_static_trip ------------------------------------------------

def test_matches_trip_active_on_that_date():
    trip = find_static_trip(make_index(), "079850_1..S15R", "1", MONDAY)
    assert trip is not None and trip.service_id == "Weekday"


def test_picks_the_service_actually_running_that_day():
    trip = find_static_trip(make_index(), "079850_1..S15R", "1", SUNDAY)
    assert trip is not None and trip.service_id == "Sunday"


def test_no_match_for_unknown_key():
    assert find_static_trip(make_index(), "999999_1..S15R", "1", MONDAY) is None


def test_no_match_for_wrong_route():
    assert find_static_trip(make_index(), "079850_1..S15R", "7", MONDAY) is None


def test_matches_when_realtime_trip_id_omits_the_path_code():
    # Confirmed against the live feed: L realtime trip_ids arrive as e.g.
    # "121450_L..S" with no trailing path code.
    trip = find_static_trip(make_index(), "000650_L..N", "L", MONDAY)
    assert trip is not None and trip.route_id == "L"


def test_matches_sir_despite_its_missing_dot():
    trip = find_static_trip(make_index(), "000600_SI.S03R", "SI", MONDAY)
    assert trip is not None and trip.route_id == "SI"


def test_match_key_normalizes_path_code_and_single_dot():
    assert match_key("079850_1..S15R") == match_key("079850_1..S")
    assert match_key("000600_SI..S03R") == match_key("000600_SI.S03R")


def test_match_key_none_for_malformed_input():
    assert match_key("no-underscore-here") is None
    assert match_key("time_routeonly") is None


def test_match_key_normalizes_express_route_token():
    # Live: realtime "051750_7X..S" vs static "051750_7..S36R" (route_id 7X).
    assert route_token("7X") == "7"
    assert route_token("X") == "X"
    assert route_token("SI") == "SI"
    assert match_key("051750_7X..S") == match_key("051750_7..S36R")


def test_matches_7x_realtime_against_static_7_token():
    trip = find_static_trip(make_index(), "051750_7X..S", "7X", MONDAY)
    assert trip is not None and trip.route_id == "7X"


def test_matches_6x_realtime_label_against_static_route_6():
    trip = find_static_trip(make_index(), "071750_6..S02R", "6X", MONDAY)
    assert trip is not None and trip.route_id == "6"


def test_does_not_match_across_unrelated_routes_via_family():
    index = make_index()
    assert find_static_trip(index, "071750_6..S02R", "4", MONDAY) is None


# -- resolve_trip: service-date correction + plausibility ------------------------

def test_resolve_uses_start_date_when_plausible():
    index = make_index()
    predicted = _local(MONDAY, 13, 31)  # 60s late
    r = resolve_trip(index, "079850_1..S15R", "1", MONDAY, "137S", predicted)
    assert r is not None
    assert r.service_date == MONDAY and not r.date_shifted
    assert r.delay_seconds == 60 and not r.outlier
    assert r.scheduled_arrival == _local(MONDAY, 13, 30)


def test_resolve_shifts_date_when_start_date_is_tomorrow():
    # Live bug: 6/6X trips with start_date=TOMORROW whose predictions are
    # today produced delays of ~-86,400s. Trying +-1 day fixes it.
    index = make_index()
    tomorrow = dt.date(2026, 10, 19)   # Monday, Weekday service
    today = dt.date(2026, 10, 18)      # Sunday, Sunday service
    predicted = _local(today, 13, 30, 30)
    r = resolve_trip(index, "079850_1..S15R", "1", tomorrow, "137S", predicted)
    assert r is not None
    assert r.service_date == today and r.date_shifted
    assert r.static_trip.service_id == "Sunday"
    assert r.delay_seconds == 30


def test_resolve_shifts_date_forward_for_yesterday_label():
    index = make_index()
    yesterday = dt.date(2026, 10, 18)
    today = dt.date(2026, 10, 19)
    predicted = _local(today, 13, 29)
    r = resolve_trip(index, "079850_1..S15R", "1", yesterday, "137S", predicted)
    assert r is not None and r.service_date == today and r.delay_seconds == -60


def test_resolve_rejects_implausible_delay_as_outlier():
    index = make_index()
    predicted = _local(MONDAY, 17, 30)  # 4h late: beyond the 3h cap
    r = resolve_trip(index, "079850_1..S15R", "1", MONDAY, "137S", predicted)
    assert r is not None
    assert r.outlier is True
    assert r.delay_seconds is None
    assert r.static_trip.trip_id.startswith("XL0S1")  # still matched


def test_resolve_does_not_borrow_adjacent_day_schedule_for_a_trip_missing_today():
    # Sunday has a 13:17:50 trip; Monday's schedule doesn't (only Sunday
    # service in this index for that key) -> a Monday prediction at 13:30 must
    # NOT be scored against Sunday's timetable just because the clock matches.
    index = make_index()
    index.trips_by_match_key[match_key("079850_1..S15R")] = [
        StaticTrip("ASP26GEN-1-1094-S02_079850_1..S15R", "1", "Sunday", "1"),
    ]
    predicted = _local(MONDAY, 13, 30)
    assert resolve_trip(index, "079850_1..S15R", "1", MONDAY, "137S", predicted) is None


def test_resolve_allows_shift_for_prediction_inside_previous_service_day():
    # 00:30 Monday with start_date=Monday but the trip only exists in Sunday
    # service as a past-midnight trip: predicted falls inside Sunday's 30h
    # service day, so the shift is legitimate.
    index = make_index()
    index.trips_by_match_key[match_key("002000_1..S15R")] = [
        StaticTrip("SUN_002000_1..S15R", "1", "Sunday", "1"),
    ]
    index.trip_stops["SUN_002000_1..S15R"] = TripStops(("137S",), (24 * 3600 + 30 * 60,))
    predicted = service_midnight_epoch(SUNDAY) + 24 * 3600 + 30 * 60 + 45
    r = resolve_trip(index, "002000_1..S15R", "1", MONDAY, "137S", predicted)
    assert r is not None and r.service_date == SUNDAY and r.delay_seconds == 45


def test_resolve_returns_match_without_delay_when_stop_not_in_schedule():
    index = make_index()
    r = resolve_trip(index, "079850_1..S15R", "1", MONDAY, "999S", _local(MONDAY, 13, 30))
    assert r is not None
    assert r.delay_seconds is None and r.scheduled_arrival is None and not r.outlier


def test_resolve_none_when_nothing_matches():
    assert resolve_trip(make_index(), "999999_1..S15R", "1", MONDAY, "137S", 0) is None
