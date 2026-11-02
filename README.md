# MTA Subway Delay Tracker

Live map of every NYC subway train with the delay computed *by us*
(`predicted_arrival - scheduled_arrival`), plus a ground-truth recorder that
scores how accurate MTA's own arrival predictions were. No Docker, no
Postgres: one Python venv, FastAPI, stdlib `sqlite3`, static frontend.

The binding backend/frontend contract (field names, endpoints, units) is
[`docs/mvp-contract.md`](docs/mvp-contract.md).

## Quickstart

```
./run.sh            # creates .venv, installs deps, copies .env.example -> .env, starts :8000
./run.sh test       # offline unit tests (~1s)
./run.sh check      # one-shot live data-quality report (scripts/check_live.py)
./run.sh static     # force re-download of the static schedule
```

Open http://localhost:8000. First start downloads MTA's static schedule
(~20 MB zip) and builds the in-memory index (~7 s); later starts do a
conditional GET and reuse what's on disk. Ctrl-C shuts down cleanly.
Requires Python 3.9+ (`python3` on this machine is 3.9.6).

## Architecture

```
                 every 30 s (POLL_INTERVAL_SECONDS)
  ┌─────────────────────────────────────────────────────────────────────────┐
  │ backend/ingestion/source.py   FeedSource -> FeedBatch                    │
  │   LiveSource: fetch the 8 MTA GTFS-RT feeds concurrently (one failing   │
  │   never blocks the others; per-feed age/status recorded)                 │
  └───────────────┬─────────────────────────────────────────────────────────┘
                  ▼
  ┌─────────────────────────────────────────────────────────────────────────┐
  │ backend/delay/snapshot.py     build_snapshot(index, feeds, now)  (pure)  │
  │   trip_update + vehicle entities -> per-train state:                     │
  │   status, next_stop (no ghosts), prev_stop/segment_seconds, upcoming,    │
  │   delay via matcher.resolve_trip (service-date fix, +-1 day, |d|<=3h)    │
  │   quality: trains/matched/stale_dropped/outliers/unmatched_by_route      │
  └──────┬───────────────────────────────┬──────────────────────────────────┘
         ▼                               ▼
  backend/truth/tracker.py        backend/ingestion/poller.py
  ArrivalTracker (pure)             route_stats + poll_log rows
    remembers MTA predictions         state dict -> /api/state + /ws/live
    per (trip, stop, horizon)         optional raw archive (ARCHIVE_RAW=1)
    emits ArrivalEvent on arrival
         │                               │
         ▼                               ▼
  ┌─────────────────────────────────────────────────────────────────────────┐
  │ backend/storage/db.py  sqlite3 WAL at data/mta.db (one conn + lock,     │
  │   calls run on a worker thread)                                          │
  │   arrival_events (forever)  route_stats (7d)  poll_log (7d)              │
  └─────────────────────────────────────────────────────────────────────────┘
         ▲
  backend/api/rest.py + ws.py   /api/*  /ws/live   frontend/ mounted at /
  backend/gtfs_static/          download (conditional GET, fallback), load
                                (ScheduleIndex), refresher (every 4 h, atomic swap)
```

The static schedule (stops, trips, ordered stop_times, routes, shapes,
calendars) lives entirely in memory as a `ScheduleIndex`
(`backend/delay/models.py`): ~110 MB RSS for the supplemented feed, so the
30 s loop never touches the database to match trips. The index is rebuilt on
a worker thread when MTA publishes a new schedule and swapped in atomically.

## Endpoints

| Endpoint | What |
|---|---|
| `GET /api/state` | latest state object (also pushed on the WebSocket) |
| `WS /ws/live` | same JSON, pushed every poll; latest state sent on connect |
| `GET /api/routes` | `[{route_id, name, color, text_color}]` |
| `GET /api/lines` | decimated GeoJSON of route shapes (~70 KB), `Cache-Control: max-age=3600` |
| `GET /api/stations` | parent stations with the routes serving them |
| `GET /api/stats/delays?minutes=180` | per-route median/p90 delay per poll cycle |
| `GET /api/stats/accuracy?days=7` | MTA prediction error by horizon and route (see below) |
| `GET /api/health` | uptime, poll counters, feed ages, db size, static-feed provenance |

All times are Unix epoch seconds (UTC); all durations are seconds.

## Observing it

```
curl -s localhost:8000/api/health | python3 -m json.tool
curl -s localhost:8000/api/state | python3 -c 'import json,sys; s=json.load(sys.stdin); print(s["quality"])'
curl -s "localhost:8000/api/stats/accuracy?days=1" | python3 -m json.tool

sqlite3 data/mta.db 'select actual_source, count(*) from arrival_events group by 1'
sqlite3 data/mta.db 'select route_id, count(*), round(avg(abs(actual_arrival-pred_300))) mae_300
                     from arrival_events where pred_300 is not null group by 1 order by 2 desc'
sqlite3 data/mta.db 'select feed, ok, count(*), avg(age_s) from poll_log group by 1,2'

./run.sh check --compare-base     # match rate on the same poll with both static feeds
```

`scripts/check_live.py` prints feed health, train counts, match rate overall
and per route, rejected outliers, dropped ghost stops, date-shifted trips,
vehicle-status coverage, non-zero `delay` fields, and a sample of unmatched
trips with *why* they didn't match.

## How delay is computed, and the data problems it works around

The realtime trip_id (`079850_1..S15R`) is a suffix of the static one
(`L0S1-1-1094-S02_079850_1..S15R`), minus an unreliable path code, so trips
are matched on the normalized key `{origin_time}_{route}..{direction}` and
disambiguated by route and by which service runs on the operating date
(`backend/delay/matcher.py`). Everything below was observed in the live feed
on 2026-11-01/02 and is covered by tests:

- **Supplemented schedule.** MTA publishes `gtfs_supplemented.zip` (planned-work
  reroutes, per-day service ids `L0S1..L0S9`). It is the default; the plain
  `gtfs_subway.zip` is the fallback. On the same live poll: base **87.3 %**
  matched vs supplemented **92.4 %** (800 trains). Refreshed by conditional GET
  (ETag/Last-Modified) every `GTFS_REFRESH_SECONDS`.
- **Route tokens.** The realtime feed writes `051750_7X..S` where the schedule
  writes `051750_7..S36R` (route 7X); 6X trips are filed under route `6`, W
  trips carry `N`, Z trips `J`. The key strips the express `X`, and the route
  filter compares line *families* learned from `trips.txt`. 7X went from 0 %
  to 5/7 matched, 6X from 12/36 to 11/12.
- **Wrong `start_date`.** Some 6/6X trips carry tomorrow's (or yesterday's)
  date while their predictions are today, which naively yields delays near
  -86,400 s. `resolve_trip` tries start_date and +-1 day (only when the
  prediction actually falls in that service day), picks the smallest |delay|,
  and rejects |delay| > 3 h as implausible (`quality.outliers_rejected`,
  `delay_seconds: null`).
- **DST.** GTFS times are relative to noon-12h, not local midnight; on the
  fall-back Sunday the naive formula made every 6 train "+3600 s late".
- **Ghost stops.** The first `stop_time_update` is sometimes hours stale, and
  yesterday's finished trips linger for a day with a vehicle `STOPPED_AT`
  their terminal (timestamp ~20 h old). `next_stop` is the first update
  whose time is >= now-60 s (departure counts, so terminal dwells aren't
  stale), else the vehicle's stop if the vehicle entity is < 10 min old;
  otherwise the train is dropped and counted (`quality.stale_dropped`,
  typically 10-15 % of entities).
- **Vehicle entities** are ingested: `status` and `vehicle.timestamp` come
  from them and they are the ground truth for arrivals.
- **`feed_delay`.** MTA does fill the GTFS-RT `delay` field for L trains
  (values like -159..+60 s seen live); it is surfaced raw as `feed_delay` and
  never used in our own delay.

## Ground truth and MTA accuracy

`backend/truth/tracker.py` (`ArrivalTracker`, pure, no I/O, replayable) keeps,
for every (trip, stop) and horizon h in {60, 180, 300, 600, 900, 1200} s, MTA's
most recent prediction whose horizon was within +-15 s of h. When the train
arrives one `arrival_events` row is written with those six predictions, the
scheduled time and the actual time:

- `actual_source = 'stopped_at'`: the vehicle entity reported STOPPED_AT the
  stop; time = `vehicle.timestamp` at first sighting.
- `actual_source = 'inferred'`: the stop dropped off the train's list without
  a STOPPED_AT sighting (30 s polling misses short dwells); time = the last
  prediction, only if the train was due by then.
- Actuals more than 30 min from the last prediction are dropped and counted,
  never stored. Stops that vanish while still far in the future (skips,
  reroutes) are "unresolved", not events.

`/api/stats/accuracy` reports MAE / median / p90 absolute error and bias
(`mean(actual - predicted)`, positive = MTA optimistic) per horizon and per
route, with `schedule_mae_s` as the "just trust the timetable" baseline.

## Configuration

See `.env.example`. Notable: `DB_PATH`, `DATA_DIR`, `GTFS_STATIC_URL`,
`GTFS_REFRESH_SECONDS`, `POLL_INTERVAL_SECONDS`, `ARCHIVE_RAW`.

`ARCHIVE_RAW=1` gzips every raw protobuf response to
`data/raw/YYYY-MM-DD/{poll_time}_{feed}.pb.gz`. The 8 feeds total ~0.75 MB
raw per poll (measured); at 30 s that is ~2.2 GB/day raw, roughly
0.6-1.4 GB/day gzipped. Off by default.

## Tests

`./run.sh test` -- 80 offline tests in ~1 s: matcher (keys, families, date
resolution, outlier rejection), calculator (DST), snapshot (stale-stop
selection, status, prev/next/upcoming, feed_delay), tracker (stopped_at vs
inferred, horizon bucketing, implausible drops, trip expiry), storage
(temp sqlite: inserts, retention, accuracy aggregation), static loader, and
the REST endpoints via a hand-wired app with a canned `FeedSource`.

## Known limitations

- Subway GTFS-RT has no GPS; position is `next_stop` plus
  `prev_stop`/`segment_seconds` for the UI to interpolate.
- ~8 % of live trips have no static counterpart even in the supplemented feed
  (keys absent from `trips.txt`); they are shown without a delay.
- `inferred` arrivals are only as good as MTA's last prediction; the API
  reports the stopped_at/inferred split so you can filter.
- One process, one sqlite writer; fine for a single local instance.
- The replay/Hugging Face source is not written yet; it only has to implement
  `FeedSource.next_batch()` (see `tests/test_api.py::OneShotSource`).
