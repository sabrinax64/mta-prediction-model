import datetime as dt

from google.transit import gtfs_realtime_pb2

from backend.config import NY_TZ
from backend.delay.matcher import match_key
from backend.delay.models import ScheduleIndex, Service, StaticTrip, StopInfo, TripStops
from backend.delay.snapshot import (
    StopUpdate,
    _direction_from_stop_id,
    build_snapshot,
    route_stats,
    select_next_stop,
)

MONDAY = dt.date(2026, 10, 19)
NOW = int(dt.datetime(2026, 10, 19, 13, 29, 0, tzinfo=NY_TZ).timestamp())


def _local(h, m, s=0, date=MONDAY):
    return int(dt.datetime(date.year, date.month, date.day, h, m, s, tzinfo=NY_TZ).timestamp())


# -- fixtures -------------------------------------------------------------------

def make_index() -> ScheduleIndex:
    index = ScheduleIndex()
    index.services = {
        "Weekday": Service("Weekday", frozenset({0, 1, 2, 3, 4}), dt.date(2026, 1, 1), dt.date(2026, 12, 31)),
    }
    tid = "XL0S1-1-1094-S02_079850_1..S15R"
    index.trips_by_match_key[match_key("079850_1..S15R")] = [StaticTrip(tid, "1", "Weekday", "1")]
    # 136S 13:28:30, 137S 13:30:00, 139S 13:33:00, 140S 13:35:00
    index.trip_stops[tid] = TripStops(
        ("101S", "136S", "137S", "139S", "140S"),
        (13 * 3600 + 17 * 60 + 50, 13 * 3600 + 28 * 60 + 30, 13 * 3600 + 30 * 60, 13 * 3600 + 33 * 60, 13 * 3600 + 35 * 60),
    )
    for sid, name, lat in (("101S", "Van Cortlandt", 40.88), ("136S", "18 St", 40.74), ("137S", "14 St", 40.737),
                           ("139S", "Canal St", 40.72), ("140S", "Chambers", 40.71)):
        index.stops[sid] = StopInfo(sid, name, lat, -74.0, parent_station=sid[:-1])
    return index


def _trip_update(feed, trip_id, route_id, start_date, stops, delay=None):
    """stops: list of (stop_id, arrival_epoch|None, departure_epoch|None)"""
    ent = feed.entity.add()
    ent.id = f"tu-{trip_id}"
    tu = ent.trip_update
    tu.trip.trip_id = trip_id
    tu.trip.route_id = route_id
    tu.trip.start_date = start_date
    for stop_id, arr, dep in stops:
        stu = tu.stop_time_update.add()
        stu.stop_id = stop_id
        if arr is not None:
            stu.arrival.time = arr
            if delay is not None:
                stu.arrival.delay = delay
        if dep is not None:
            stu.departure.time = dep
    return tu


def _vehicle(feed, trip_id, route_id, start_date, status, stop_id, timestamp):
    ent = feed.entity.add()
    ent.id = f"v-{trip_id}"
    v = ent.vehicle
    v.trip.trip_id = trip_id
    v.trip.route_id = route_id
    v.trip.start_date = start_date
    v.current_status = {"INCOMING_AT": 0, "STOPPED_AT": 1, "IN_TRANSIT_TO": 2}[status]
    v.stop_id = stop_id
    v.timestamp = timestamp
    return v


# -- direction ------------------------------------------------------------------

def test_direction_from_stop_id():
    assert _direction_from_stop_id("137S") == "S"
    assert _direction_from_stop_id("101N") == "N"
    assert _direction_from_stop_id("902S") == "S"  # GS shuttle
    assert _direction_from_stop_id("101") == "?"
    assert _direction_from_stop_id("") == "?"


# -- select_next_stop: stale ghost handling ---------------------------------------

def _u(stop_id, arr=None, dep=None):
    return StopUpdate(stop_id, arr, dep, None)


def test_first_non_stale_update_is_chosen():
    updates = [_u("136S", NOW - 9 * 3600), _u("137S", NOW + 60), _u("139S", NOW + 240)]
    assert select_next_stop(updates, NOW, None, "UNKNOWN") == 1


def test_update_within_60s_grace_is_not_stale():
    updates = [_u("136S", NOW - 59), _u("137S", NOW + 60)]
    assert select_next_stop(updates, NOW, None, "UNKNOWN") == 0
    updates = [_u("136S", NOW - 61), _u("137S", NOW + 60)]
    assert select_next_stop(updates, NOW, None, "UNKNOWN") == 1


def test_terminal_dwell_uses_departure_so_stop_is_not_stale():
    # Train sitting at a terminal: arrival 5 min ago, departure in 3 min.
    updates = [_u("101S", NOW - 300, NOW + 180), _u("103S", NOW + 300)]
    assert select_next_stop(updates, NOW, "101S", "STOPPED_AT") == 0


def test_stopped_at_vehicle_stop_wins_when_fresh():
    updates = [_u("136S", NOW - 10), _u("137S", NOW + 90)]
    assert select_next_stop(updates, NOW, "137S", "STOPPED_AT") == 1


def test_vehicle_stop_used_when_all_updates_stale_but_vehicle_is_fresh():
    updates = [_u("137S", NOW - 400)]
    assert select_next_stop(updates, NOW, "137S", "STOPPED_AT", vehicle_timestamp=NOW - 120) == 0


def test_ghost_train_with_stale_vehicle_is_dropped():
    # Live: yesterday's finished 6X trips linger with a vehicle STOPPED_AT the
    # terminal, timestamped ~20h ago, and a single 20h-old stop update.
    updates = [_u("640S", NOW - 20 * 3600)]
    assert select_next_stop(updates, NOW, "640S", "STOPPED_AT", vehicle_timestamp=NOW - 20 * 3600) is None


def test_nothing_usable_returns_none():
    assert select_next_stop([], NOW, None, "UNKNOWN") is None
    assert select_next_stop([_u("137S", NOW - 5000)], NOW, None, "UNKNOWN") is None


# -- build_snapshot --------------------------------------------------------------

def test_build_snapshot_contract_fields():
    index = make_index()
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, "079850_1..S15R", "1", "20261019", [
        ("136S", _local(13, 20), _local(13, 20, 10)),            # passed 9 min ago -> ghost
        ("137S", _local(13, 31), _local(13, 31, 20)),            # 60s late
        ("139S", _local(13, 34), None),
        ("140S", _local(13, 36), None),
    ])
    _vehicle(feed, "079850_1..S15R", "1", "20261019", "IN_TRANSIT_TO", "137S", NOW - 5)

    snap = build_snapshot(index, [feed], NOW)
    assert snap.quality.trains == 1 and snap.quality.matched == 1 and snap.quality.stale_dropped == 0
    state = snap.to_contract(index, {"123456S": 3})
    assert state["generated_at"] == NOW
    assert state["feed_ages"] == {"123456S": 3}
    assert state["quality"] == {
        "trains": 1, "matched": 1, "match_rate": 1.0,
        "stale_dropped": 0, "outliers_rejected": 0, "unmatched_by_route": {},
    }
    t = state["trains"][0]
    assert set(t) == {"trip_id", "route_id", "direction", "status", "next_stop", "prev_stop",
                      "segment_seconds", "delay_seconds", "feed_delay", "upcoming"}
    assert t["status"] == "IN_TRANSIT_TO"
    assert t["direction"] == "S"
    assert t["next_stop"] == {
        "stop_id": "137S", "name": "14 St", "lat": 40.737, "lon": -74.0,
        "predicted_arrival": _local(13, 31), "scheduled_arrival": _local(13, 30), "delay_seconds": 60,
    }
    assert t["delay_seconds"] == 60
    assert t["prev_stop"] == {"stop_id": "136S", "name": "18 St", "lat": 40.74, "lon": -74.0}
    assert t["segment_seconds"] == 90
    assert t["feed_delay"] is None
    assert [u["stop_id"] for u in t["upcoming"]] == ["139S", "140S"]
    assert t["upcoming"][0] == {"stop_id": "139S", "name": "Canal St", "predicted_arrival": _local(13, 34),
                                "scheduled_arrival": _local(13, 33), "delay_seconds": 60}


def test_build_snapshot_stopped_at_train_is_at_next_stop():
    index = make_index()
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, "079850_1..S15R", "1", "20261019", [
        ("137S", NOW - 20, NOW + 10), ("139S", NOW + 200, None),
    ])
    _vehicle(feed, "079850_1..S15R", "1", "20261019", "STOPPED_AT", "137S", NOW - 20)
    t = build_snapshot(index, [feed], NOW).trains[0]
    assert t.status == "STOPPED_AT" and t.next_stop.stop_id == "137S"
    assert t.vehicle_timestamp == NOW - 20


def test_build_snapshot_unknown_status_without_vehicle_entity():
    index = make_index()
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, "079850_1..S15R", "1", "20261019", [("137S", NOW + 60, None)])
    t = build_snapshot(index, [feed], NOW).trains[0]
    assert t.status == "UNKNOWN" and t.vehicle_stop_id is None


def test_build_snapshot_drops_and_counts_ghosts():
    index = make_index()
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, "079850_1..S15R", "1", "20261019", [("137S", NOW - 9 * 3600, None)])
    _trip_update(feed, "000000_1..N15R", "1", "20261019", [])  # no updates at all
    snap = build_snapshot(index, [feed], NOW)
    assert snap.trains == [] and snap.quality.stale_dropped == 2


def test_build_snapshot_unmatched_train_has_null_schedule_fields():
    index = make_index()
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, "123456_A..S58X004", "A", "20261019", [("A02S", NOW + 60, None), ("A03S", NOW + 200, None)])
    snap = build_snapshot(index, [feed], NOW)
    t = snap.trains[0].to_contract(index)
    assert snap.quality.matched == 0 and snap.quality.unmatched_by_route == {"A": 1}
    assert t["delay_seconds"] is None and t["prev_stop"] is None and t["segment_seconds"] is None
    assert t["next_stop"]["scheduled_arrival"] is None and t["next_stop"]["name"] is None
    assert t["upcoming"][0]["scheduled_arrival"] is None and t["upcoming"][0]["delay_seconds"] is None


def test_build_snapshot_rejects_outlier_delay():
    index = make_index()
    feed = gtfs_realtime_pb2.FeedMessage()
    # predicted 4h after schedule (and no other date explains it)
    _trip_update(feed, "079850_1..S15R", "1", "20261019", [("137S", _local(17, 30), None)])
    snap = build_snapshot(index, [feed], _local(17, 29))
    t = snap.trains[0]
    assert snap.quality.outliers_rejected == 1
    assert t.matched and t.delay_seconds is None and snap.quality.matched == 1


def test_build_snapshot_fixes_tomorrow_start_date():
    index = make_index()
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, "079850_1..S15R", "1", "20261020", [("137S", _local(13, 30, 30), None)])
    snap = build_snapshot(index, [feed], NOW)
    t = snap.trains[0]
    assert t.delay_seconds == 30 and t.date_shifted and t.service_date == MONDAY
    assert snap.quality.outliers_rejected == 0


def test_build_snapshot_captures_nonzero_feed_delay():
    index = make_index()
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, "079850_1..S15R", "1", "20261019", [("137S", NOW + 60, None)], delay=-86)
    assert build_snapshot(index, [feed], NOW).trains[0].feed_delay == -86
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, "079850_1..S15R", "1", "20261019", [("137S", NOW + 60, None)], delay=0)
    assert build_snapshot(index, [feed], NOW).trains[0].feed_delay is None


def test_upcoming_is_capped_at_eight():
    index = make_index()
    feed = gtfs_realtime_pb2.FeedMessage()
    stops = [("137S", NOW + 60, None)] + [(f"X{i:02d}S", NOW + 120 + 60 * i, None) for i in range(12)]
    _trip_update(feed, "079850_1..S15R", "1", "20261019", stops)
    t = build_snapshot(index, [feed], NOW).trains[0]
    assert len(t.upcoming) == 8
    assert len(t.predictions) == 13  # tracker still sees everything


def test_route_stats_percentiles():
    index = make_index()
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, "079850_1..S15R", "1", "20261019", [("137S", _local(13, 31), None)])
    snap = build_snapshot(index, [feed], NOW)
    rows = route_stats(snap)
    assert rows == [{"t": NOW, "route_id": "1", "n_trains": 1, "n_matched": 1, "median_delay": 60, "p90_delay": 60}]
