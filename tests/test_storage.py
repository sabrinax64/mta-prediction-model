"""sqlite storage + the aggregations behind /api/stats/* (temp db file)."""
import pytest

from backend.storage import repository
from backend.storage.db import Database
from backend.truth.tracker import HORIZONS, ArrivalEvent

T0 = 1_793_587_200


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "test.db")
    yield d
    d.close()


def event(stop, actual, preds, route="L", source="stopped_at", sched=None, trip="x"):
    predictions = {h: None for h in HORIZONS}
    predictions.update(preds)
    return ArrivalEvent(
        trip_key=f"2026-11-02:{trip}", trip_id=trip, route_id=route, direction="S", stop_id=stop,
        scheduled_arrival=sched, actual_arrival=actual, actual_source=source,
        predictions=predictions, last_predicted_arrival=actual - 3, last_prediction_at=actual - 20,
        n_observations=5,
    )


def test_schema_created_and_wal(db):
    tables = {r[0] for r in db.run(lambda c: c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall())}
    assert {"arrival_events", "route_stats", "poll_log"} <= tables
    mode = db.run(lambda c: c.execute("PRAGMA journal_mode").fetchone()[0])
    assert mode == "wal"


def test_insert_events_is_idempotent_per_trip_stop(db):
    e = event("L01S", T0, {300: T0 - 20})
    assert db.run(lambda c: repository.insert_arrival_events(c, [e], now=T0)) == 1
    assert db.run(lambda c: repository.insert_arrival_events(c, [e], now=T0)) == 0
    assert db.run(repository.count_arrival_events) == 1


def test_accuracy_report_empty(db):
    r = db.run(lambda c: repository.accuracy_report(c, since=0))
    assert r == {
        "arrivals_total": 0, "collecting_since": None,
        "actual_sources": {"stopped_at": 0, "inferred": 0},
        "by_horizon": [], "by_route": [],
    }


def test_accuracy_report_aggregates(db):
    events = [
        # actual - pred: +20, +40 (L, h=300); L h=60: -5
        event("L01S", T0 + 100, {300: T0 + 80, 60: T0 + 105}, sched=T0, trip="a"),
        event("L02S", T0 + 200, {300: T0 + 160}, sched=T0 + 100, trip="b", source="inferred"),
        # route 1: h=300 err -30
        event("137S", T0 + 300, {300: T0 + 330}, route="1", sched=None, trip="c"),
    ]
    db.run(lambda c: repository.insert_arrival_events(c, events, now=T0))
    r = db.run(lambda c: repository.accuracy_report(c, since=0))

    assert r["arrivals_total"] == 3
    assert r["collecting_since"] == T0 + 100
    assert r["actual_sources"] == {"stopped_at": 2, "inferred": 1}

    by_h = {h["horizon_s"]: h for h in r["by_horizon"]}
    assert set(by_h) == {60, 300}
    h300 = by_h[300]
    assert h300["n"] == 3
    assert h300["mta_mae_s"] == 30            # mean(|20|,|40|,|30|)
    assert h300["mta_median_abs_err_s"] == 30
    assert h300["mta_p90_abs_err_s"] == 38    # interpolated p90 of [20,30,40]
    assert h300["mta_bias_s"] == 10           # mean(+20,+40,-30)
    assert h300["schedule_mae_s"] == 100      # |100|,|100| (route 1 has no schedule)
    assert set(h300) == {"horizon_s", "n", "mta_mae_s", "mta_median_abs_err_s", "mta_p90_abs_err_s", "mta_bias_s", "schedule_mae_s"}

    by_route = {(x["route_id"], x["horizon_s"]): x for x in r["by_route"]}
    assert by_route[("L", 300)]["n"] == 2 and by_route[("L", 300)]["mta_mae_s"] == 30
    assert by_route[("1", 300)]["schedule_mae_s"] is None
    assert set(by_route[("L", 300)]) == {"route_id", "horizon_s", "n", "mta_mae_s", "schedule_mae_s"}


def test_accuracy_report_respects_window(db):
    db.run(lambda c: repository.insert_arrival_events(c, [event("L01S", T0, {300: T0 - 10}, trip="old"),
                                                           event("L01S", T0 + 1000, {300: T0 + 990}, trip="new")], now=T0))
    r = db.run(lambda c: repository.accuracy_report(c, since=T0 + 500))
    assert r["arrivals_total"] == 1
    assert r["collecting_since"] == T0  # global, not windowed


def test_delay_series_and_retention(db):
    rows = [
        {"t": T0, "route_id": "L", "n_trains": 10, "n_matched": 9, "median_delay": 12, "p90_delay": 95},
        {"t": T0 + 30, "route_id": "L", "n_trains": 11, "n_matched": 9, "median_delay": 15, "p90_delay": 90},
        {"t": T0 + 30, "route_id": "A", "n_trains": 20, "n_matched": 1, "median_delay": None, "p90_delay": None},
    ]
    db.run(lambda c: repository.insert_route_stats(c, rows))
    series = db.run(lambda c: repository.delay_series(c, since=T0))
    assert list(series["L"][0]) == ["t", "n_trains", "n_matched", "median_delay", "p90_delay"]
    assert [p["t"] for p in series["L"]] == [T0, T0 + 30]
    assert series["A"][0]["median_delay"] is None

    db.run(lambda c: repository.insert_poll_log(c, [{
        "t": T0, "feed": "L", "ok": 1, "http_status": 200, "feed_timestamp": T0 - 3,
        "age_s": 3, "entities": 60, "duration_ms": 120, "error": None,
    }]))
    purged = db.run(lambda c: repository.purge_old(c, older_than=T0 + 1))
    assert purged == 2  # one route_stats row at T0 + one poll_log row
    assert db.run(lambda c: repository.delay_series(c, since=0))["L"][0]["t"] == T0 + 30
    # arrival_events are never purged
    db.run(lambda c: repository.insert_arrival_events(c, [event("L01S", 5, {})], now=T0))
    db.run(lambda c: repository.purge_old(c, older_than=10 ** 10))
    assert db.run(repository.count_arrival_events) == 1


def test_size_bytes_counts_db_files(db):
    assert db.size_bytes() > 0
