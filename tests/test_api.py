"""Endpoint shapes against the contract, with the app's state wired up by hand
(no network, no lifespan): a fake schedule index, a Poller fed one synthetic
batch, a temp sqlite file."""
import asyncio
import datetime as dt
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.transit import gtfs_realtime_pb2

from backend.api.lines import douglas_peucker
from backend.api.rest import router
from backend.ingestion.poller import Poller, ScheduleHolder
from backend.ingestion.source import FeedBatch, FeedFetch, FeedSource
from backend.storage.db import Database
from backend.truth.tracker import ArrivalTracker
from tests.test_snapshot import NOW, _trip_update, _vehicle, make_index


class OneShotSource(FeedSource):
    """A FeedSource that yields a canned batch once, then reports exhausted --
    the shape a replay source will take."""

    def __init__(self, batches):
        self._batches = list(batches)
        self.closed = False

    async def next_batch(self):
        return self._batches.pop(0) if self._batches else None

    async def close(self):
        self.closed = True


def make_batch(index):
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "1.0"
    feed.header.timestamp = NOW - 4
    _trip_update(feed, "079850_1..S15R", "1", "20261019", [
        ("137S", NOW + 60, NOW + 80), ("139S", NOW + 240, None),
    ])
    _vehicle(feed, "079850_1..S15R", "1", "20261019", "IN_TRANSIT_TO", "137S", NOW - 3)
    ok = FeedFetch("123456S", True, message=feed, raw=feed.SerializeToString(), http_status=200, duration_ms=120)
    bad = FeedFetch("L", False, http_status=503, error="HTTP 503", duration_ms=50)
    return FeedBatch(poll_time=NOW, feeds=[ok, bad])


@pytest.fixture
def client(tmp_path):
    index = make_index()
    index.shapes["1..S15R"] = [(40.88, -73.9), (40.80, -73.95), (40.74, -74.0), (40.70, -74.01)]
    index.route_shapes["1"].add("1..S15R")
    from backend.delay.models import RouteInfo, StopInfo
    index.routes["1"] = RouteInfo("1", "Broadway - 7 Avenue Local", "#EE352E", "#FFFFFF")
    index.stops["137"] = StopInfo("137", "14 St", 40.737, -74.0, None, is_station=True)
    index.station_routes["137"] = ["1"]
    index.source, index.loaded_at, index.trip_count = "supplemented", NOW - 1000, 1

    db = Database(tmp_path / "api.db")
    holder = ScheduleHolder(index)
    broadcasts = []

    async def on_state(state):
        broadcasts.append(state)

    poller = Poller(OneShotSource([make_batch(index)]), holder, db, ArrivalTracker(), on_state)

    async def run_poller():
        await poller.run(asyncio.Event())  # consumes the one batch, then the source is exhausted

    asyncio.run(run_poller())

    app = FastAPI()
    app.include_router(router)
    app.state.db = db
    app.state.schedule = holder
    app.state.poller = poller
    app.state.lines_cache = {}
    app.state.started_at = NOW - 100
    with TestClient(app) as c:
        c.broadcasts = broadcasts
        c.poller = poller
        yield c
    db.close()


def test_poller_reuses_last_good_feed_for_display_only(tmp_path):
    index = make_index()
    good = make_batch(index)
    failed = FeedBatch(poll_time=NOW + 30, feeds=[
        FeedFetch("123456S", False, error="ConnectError", duration_ms=600),
        FeedFetch("L", False, error="ConnectError", duration_ms=600),
    ])
    too_old = FeedBatch(poll_time=NOW + 400, feeds=[FeedFetch("123456S", False, error="x")])
    tracker = ArrivalTracker()
    poller = Poller(OneShotSource([good, failed, too_old]), ScheduleHolder(index), None, tracker)

    async def run():
        await poller.run(asyncio.Event())

    states = []
    poller.on_state = lambda s: _collect(states, s)
    asyncio.run(run())
    assert len(states) == 3
    # 2nd cycle: everything failed, but the previous 123456S data (34s old) is still shown
    assert states[1]["feed_ages"] == {"123456S": 34, "L": None}
    assert len(states[1]["trains"]) == 1
    assert poller.polls_failed == 3 and poller.polls_ok == 0  # cycle 1 had the L 503 too
    # 3rd cycle: the cached data is > 5 min old -> not reused
    assert states[2]["feed_ages"] == {"123456S": None} and states[2]["trains"] == []
    # ground truth never saw the replayed message: one trip tracked from cycle 1 only
    assert tracker.tracked_trips <= 1


async def _collect(states, s):
    states.append(s)


def test_poller_records_feed_outcomes_and_broadcasts(client):
    p = client.poller
    assert p.polls_failed == 1 and p.polls_ok == 0  # one feed failed in the cycle
    assert p.feed_ages == {"123456S": 4, "L": None}
    assert len(client.broadcasts) == 1
    assert client.broadcasts[0] == p.state
    assert p.source.closed


def test_state_endpoint_matches_contract(client):
    s = client.get("/api/state").json()
    assert set(s) == {"generated_at", "feed_ages", "quality", "trains"}
    assert s["generated_at"] == NOW
    assert s["feed_ages"] == {"123456S": 4, "L": None}
    assert s["quality"]["trains"] == 1 and s["quality"]["match_rate"] == 1.0
    t = s["trains"][0]
    assert t["status"] == "IN_TRANSIT_TO" and t["next_stop"]["stop_id"] == "137S"
    assert t["delay_seconds"] == t["next_stop"]["delay_seconds"]


def test_routes_endpoint(client):
    r = client.get("/api/routes").json()
    assert r == [{"route_id": "1", "name": "Broadway - 7 Avenue Local", "color": "#EE352E", "text_color": "#FFFFFF"}]


def test_lines_endpoint_geojson_and_cache_header(client):
    resp = client.get("/api/lines")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "public, max-age=3600"
    g = resp.json()
    assert g["type"] == "FeatureCollection"
    f = g["features"][0]
    assert f["properties"]["route_id"] == "1" and f["properties"]["color"] == "#EE352E"
    assert f["geometry"]["type"] == "LineString"
    assert f["geometry"]["coordinates"][0] == [-73.9, 40.88]  # [lon, lat]
    assert len(resp.content) < 600_000


def test_stations_endpoint(client):
    s = client.get("/api/stations").json()
    assert s == [{"stop_id": "137", "name": "14 St", "lat": 40.737, "lon": -74.0, "routes": ["1"]}]


def test_stats_delays_endpoint(client):
    # the poll's row is at the fixture's NOW (weeks ago); add one inside the window
    import time
    from backend.storage import repository
    t = int(time.time()) - 60
    client.poller.db.run(lambda c: repository.insert_route_stats(
        c, [{"t": t, "route_id": "1", "n_trains": 2, "n_matched": 1, "median_delay": 30, "p90_delay": 30}]))
    d = client.get("/api/stats/delays?minutes=180").json()
    assert set(d) == {"routes", "since"}
    assert d["since"] <= t and d["since"] > NOW
    assert d["routes"] == {"1": [{"t": t, "n_trains": 2, "n_matched": 1, "median_delay": 30, "p90_delay": 30}]}
    assert client.get("/api/stats/delays?minutes=5").json()["routes"] == {"1": d["routes"]["1"]}


def test_stats_accuracy_endpoint_empty_state(client):
    a = client.get("/api/stats/accuracy?days=7").json()
    assert a["arrivals_total"] == 0 and a["by_horizon"] == [] and a["by_route"] == []
    assert a["actual_sources"] == {"stopped_at": 0, "inferred": 0}


def test_health_endpoint(client):
    h = client.get("/api/health").json()
    assert set(h) == {"status", "uptime_s", "last_poll_at", "polls_ok", "polls_failed", "feed_ages",
                      "arrival_events", "db_bytes", "static_gtfs"}
    assert h["status"] == "ok" and h["last_poll_at"] == NOW
    assert h["static_gtfs"] == {"source": "supplemented", "loaded_at": NOW - 1000, "trips": 1}
    assert h["db_bytes"] > 0


def test_poll_log_written(client):
    rows = client.poller.db.run(lambda c: c.execute("SELECT feed, ok, http_status, error FROM poll_log ORDER BY feed").fetchall())
    assert [tuple(r) for r in rows] == [("123456S", 1, 200, None), ("L", 0, 503, "HTTP 503")]


def test_douglas_peucker_keeps_endpoints_and_corners():
    line = [(0, 0), (0.5, 0.0001), (1, 0), (1, 1)]
    assert douglas_peucker(line, 0.001) == [(0, 0), (1, 0), (1, 1)]
    assert douglas_peucker(line[:2], 0.001) == line[:2]
