import datetime as dt

from backend.gtfs_static.load import _load_services, build_schedule_index, normalize_color


def _write(path, header, rows):
    with open(path, "w") as f:
        f.write(header + "\n")
        for row in rows:
            f.write(row + "\n")


def _write_gtfs_calendar(tmp_path, calendar_rows, calendar_dates_rows):
    _write(tmp_path / "calendar.txt",
           "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date", calendar_rows)
    _write(tmp_path / "calendar_dates.txt", "service_id,date,exception_type", calendar_dates_rows)


def write_mini_gtfs(tmp_path):
    _write_gtfs_calendar(tmp_path, ["Weekday,1,1,1,1,1,0,0,20260101,20261231"], ["L0S1,20261102,1"])
    _write(tmp_path / "stops.txt", "stop_id,stop_name,stop_lat,stop_lon,location_type,parent_station", [
        "137,14 St,40.737,-74.0,1,",
        "137N,14 St,40.737,-74.0,,137",
        "137S,14 St,40.737,-74.0,,137",
        "139,Canal St,40.72,-74.0,1,",
        "139S,Canal St,40.72,-74.0,,139",
        "R20,Times Sq,40.75,-73.98,1,",
        "R20S,Times Sq,40.75,-73.98,,R20",
    ])
    _write(tmp_path / "routes.txt",
           "agency_id,route_id,route_short_name,route_long_name,route_type,route_desc,route_url,route_color,route_text_color", [
        'MTA NYCT,1,1,Broadway - 7 Avenue Local,1,"desc, with comma",https://x,D82233,FFFFFF',
        "MTA NYCT,W,W,Broadway Local,1,,,F6BC26,000000",
        "MTA NYCT,SI,SIR,Staten Island Railway,1,,,,",
    ])
    _write(tmp_path / "trips.txt", "route_id,trip_id,service_id,trip_headsign,direction_id,shape_id", [
        "1,L0S1-1-1094-S02_079850_1..S15R,L0S1,South Ferry,1,1..S15R",
        "1,WKD_079850_1..S15R,Weekday,South Ferry,1,1..S15R",
        "W,WKD_050000_N..S20R,Weekday,Whitehall,1,N..S20R",
    ])
    _write(tmp_path / "stop_times.txt", "trip_id,stop_id,arrival_time,departure_time,stop_sequence", [
        # deliberately out of order to check we sort by stop_sequence
        "L0S1-1-1094-S02_079850_1..S15R,139S,13:33:00,13:33:00,3",
        "L0S1-1-1094-S02_079850_1..S15R,137S,13:30:00,13:30:00,2",
        "L0S1-1-1094-S02_079850_1..S15R,137N,13:17:50,13:17:50,1",
        "WKD_079850_1..S15R,137N,13:17:50,13:17:50,1",
        "WKD_079850_1..S15R,137S,13:30:00,13:30:00,2",
        "WKD_079850_1..S15R,139S,13:33:00,13:33:00,3",
        "WKD_050000_N..S20R,R20S,25:10:00,25:10:00,1",
    ])
    _write(tmp_path / "shapes.txt", "shape_id,shape_pt_sequence,shape_pt_lat,shape_pt_lon", [
        "1..S15R,1,40.737,-74.0", "1..S15R,0,40.74,-74.0", "1..S15R,2,40.72,-74.0",
        "N..S20R,0,40.75,-73.98", "N..S20R,1,40.70,-74.01",
    ])
    _write(tmp_path / "feed_info.txt", "feed_publisher_name,feed_publisher_url,feed_lang,feed_start_date,feed_end_date,feed_version",
           ["MTA,https://mta.info,EN,20261101,20270515,test-version"])


def test_service_defined_only_in_calendar_dates_is_still_active_on_its_added_date(tmp_path):
    _write_gtfs_calendar(tmp_path, ["Weekday,1,1,1,1,1,0,0,20260101,20261231"], ["GO123_Extra,20261022,1"])
    services = _load_services(tmp_path)
    assert "GO123_Extra" in services
    assert services["GO123_Extra"].active_on(dt.date(2026, 10, 22))
    assert not services["GO123_Extra"].active_on(dt.date(2026, 10, 23))


def test_ordinary_weekday_service_unaffected(tmp_path):
    _write_gtfs_calendar(tmp_path, ["Weekday,1,1,1,1,1,0,0,20260101,20261231"], [])
    services = _load_services(tmp_path)
    assert services["Weekday"].active_on(dt.date(2026, 10, 22))  # a Thursday
    assert not services["Weekday"].active_on(dt.date(2026, 10, 25))  # a Sunday


def test_removed_date_overrides_weekday_pattern(tmp_path):
    _write_gtfs_calendar(tmp_path, ["Weekday_C7,1,1,1,1,1,0,0,20261101,20270515"], ["Weekday_C7,20261102,2"])
    services = _load_services(tmp_path)
    assert not services["Weekday_C7"].active_on(dt.date(2026, 11, 2))
    assert services["Weekday_C7"].active_on(dt.date(2026, 11, 10))


def test_build_index_stop_order_and_metadata(tmp_path):
    write_mini_gtfs(tmp_path)
    index = build_schedule_index(tmp_path, source="supplemented")

    assert index.source == "supplemented" and index.trip_count == 3 and index.feed_version == "test-version"
    stops = index.trip_stops["L0S1-1-1094-S02_079850_1..S15R"]
    assert stops.stop_ids == ("137N", "137S", "139S")            # sorted by stop_sequence
    assert list(stops.arrivals) == [13 * 3600 + 17 * 60 + 50, 13 * 3600 + 30 * 60, 13 * 3600 + 33 * 60]
    assert stops.previous("139S") == ("137S", 180)
    assert stops.previous("137N") is None
    assert stops.arrival("nope") is None
    # identical stop sequences share one tuple
    assert index.trip_stops["WKD_079850_1..S15R"].stop_ids is stops.stop_ids
    # past-midnight time parses
    assert index.trip_stops["WKD_050000_N..S20R"].arrivals[0] == 25 * 3600 + 10 * 60


def test_build_index_match_keys_and_route_families(tmp_path):
    write_mini_gtfs(tmp_path)
    index = build_schedule_index(tmp_path)
    assert {t.trip_id for t in index.trips_by_match_key["079850_1..S"]} == {
        "L0S1-1-1094-S02_079850_1..S15R", "WKD_079850_1..S15R"}
    assert index.route_families == {"1": "1", "W": "N"}
    assert index.route_family("W") == "N"
    assert index.route_family("7X") == "7"  # fallback rule for routes not in trips.txt
    assert index.active_service_ids(dt.date(2026, 11, 2)) == {"Weekday", "L0S1"}


def test_build_index_routes_stations_and_shapes(tmp_path):
    write_mini_gtfs(tmp_path)
    index = build_schedule_index(tmp_path)
    assert index.routes["1"].name == "Broadway - 7 Avenue Local"
    assert index.routes["1"].color == "#D82233" and index.routes["1"].text_color == "#FFFFFF"
    assert index.routes["SI"].color == "#0039A6"       # blank -> official color
    assert index.routes["SI"].text_color == "#FFFFFF"
    assert index.routes["W"].text_color == "#000000"

    stations = index.stations()
    assert [s["stop_id"] for s in stations] == ["137", "139", "R20"]
    assert stations[0] == {"stop_id": "137", "name": "14 St", "lat": 40.737, "lon": -74.0, "routes": ["1"]}
    assert stations[2]["routes"] == ["W"]

    assert index.shapes["1..S15R"] == [(40.74, -74.0), (40.737, -74.0), (40.72, -74.0)]  # sorted by sequence
    assert index.route_shapes["1"] == {"1..S15R"} and index.route_shapes["W"] == {"N..S20R"}


def test_normalize_color():
    assert normalize_color("ee352e") == "#EE352E"
    assert normalize_color("#EE352E") == "#EE352E"
    assert normalize_color("", fallback="0039A6") == "#0039A6"
    assert normalize_color("zzzzzz", fallback="808183") == "#808183"
    assert normalize_color("abc") == "#AABBCC"
