# MVP redesign: contract between backend and frontend

Goal of this MVP: no Docker, no Postgres. `./run.sh` -> venv + deps + server, open
http://localhost:8000. Data source for now = MTA's live public GTFS-RT feeds (no key).
Later the Hugging Face archive plugs in behind the same ingestion interface.

The MVP's job is to get the DATA RIGHT and make it observable:
1. correct, trustworthy per-train state (the bugs found in review are fixed),
2. ground truth capture (actual arrival times) so MTA's accuracy can be scored,
3. a good UI that shows live state, data quality, and the MTA-accuracy scoreboard.

## Stack
- Python venv (`.venv`), FastAPI + uvicorn, stdlib `sqlite3` (WAL) at `data/mta.db`. No asyncpg, no Docker.
- Frontend: static files in `frontend/`, vanilla JS + Leaflet from a pinned CDN, no build step.

## Time & units
All times are Unix epoch seconds (int, UTC). All durations are seconds. Server never sends
local-time strings; the browser formats in America/New_York.

## Endpoints

### `GET /api/state`  and  WebSocket `/ws/live`
WS pushes this exact object (as JSON text) every poll cycle (~30s). `/api/state` returns the
latest one (so the UI can render before the first WS message). `null` fields mean "unknown".

```json
{
  "generated_at": 1793587250,
  "feed_ages": {"ACE": 12, "L": 9},
  "quality": {
    "trains": 479, "matched": 380, "match_rate": 0.79,
    "stale_dropped": 3, "outliers_rejected": 1,
    "unmatched_by_route": {"6": 4, "A": 9}
  },
  "trains": [{
    "trip_id": "079850_1..S15R",
    "route_id": "1",
    "direction": "S",
    "status": "IN_TRANSIT_TO",
    "next_stop": {"stop_id":"137S","name":"14 St","lat":40.7,"lon":-74.0,
                  "predicted_arrival":1793587300,"scheduled_arrival":1793587240,"delay_seconds":60},
    "prev_stop": {"stop_id":"136S","name":"18 St","lat":40.71,"lon":-74.0},
    "segment_seconds": 90,
    "delay_seconds": 60,
    "feed_delay": null,
    "upcoming": [{"stop_id":"139S","name":"Canal St","predicted_arrival":1793587400,
                  "scheduled_arrival":1793587380,"delay_seconds":20}]
  }]
}
```
- `status` in `STOPPED_AT | INCOMING_AT | IN_TRANSIT_TO | UNKNOWN` (from the vehicle entity;
  UNKNOWN if the trip has no vehicle entity).
- `next_stop` is the first stop whose predicted time is NOT stale (>= now-60s), or the
  vehicle's current stop. Never a stale/past ghost stop. Trains with no usable stop are omitted.
- `delay_seconds` (top level) == `next_stop.delay_seconds`. `null` if no schedule match
  or the delay failed the plausibility check (|delay| > 3h is rejected, counted in `quality.outliers_rejected`).
- `prev_stop`/`segment_seconds`: previous stop in the static schedule's stop order and the
  scheduled running time prev->next; both `null` when unmatched. Used by the UI to interpolate
  position. If status == STOPPED_AT the train is AT `next_stop`.
- `upcoming`: up to 8 stops after `next_stop`, in order.
- `feed_delay`: the raw `delay` field MTA put in the feed if non-zero (L trains do), else null.

### `GET /api/routes`
`[{"route_id":"1","name":"Broadway - 7 Avenue Local","color":"#EE352E","text_color":"#FFFFFF"}]`
(colors normalized to `#RRGGBB`; fall back to MTA's official color if routes.txt is blank, e.g. SIR).

### `GET /api/lines`
GeoJSON FeatureCollection. One Feature per (route_id, shape) with
`properties: {route_id, color}` and LineString geometry `[lon,lat]`. Decimated so the payload
is < ~600 KB. Cached in memory after first build. Served with `Cache-Control: max-age=3600`.

### `GET /api/stations`
`[{"stop_id":"137","name":"14 St","lat":..,"lon":..,"routes":["1","2","3"]}]` parent stations only.

### `GET /api/stats/delays?minutes=180`
```json
{"routes": {"L": [{"t":1793587200,"n_trains":19,"n_matched":15,"median_delay":12,"p90_delay":95}]},
 "since": 1793576400}
```
One point per poll cycle per route, oldest first. Empty arrays/objects while collecting.

### `GET /api/stats/accuracy?days=7`
Scores MTA's predictions against actual arrivals (ground truth, see below).
```json
{
  "arrivals_total": 18234,
  "collecting_since": 1793500000,
  "actual_sources": {"stopped_at": 11000, "inferred": 7234},
  "by_horizon": [
    {"horizon_s": 300, "n": 4100, "mta_mae_s": 41, "mta_median_abs_err_s": 28,
     "mta_p90_abs_err_s": 95, "mta_bias_s": -6, "schedule_mae_s": 120}
  ],
  "by_route": [{"route_id":"L","horizon_s":300,"n":210,"mta_mae_s":35,"schedule_mae_s":90}]
}
```
`mta_bias_s` = mean(actual - predicted) (positive = MTA too optimistic / train arrived later
than predicted). `horizon_s` in {60,180,300,600,900,1200}. When there is no data yet:
`arrivals_total: 0`, empty arrays (UI shows a "collecting..." state).

### `GET /api/health`
```json
{"status":"ok","uptime_s":1234,"last_poll_at":1793587250,"polls_ok":40,"polls_failed":1,
 "feed_ages":{"ACE":12},"arrival_events":18234,"db_bytes":52428800,
 "static_gtfs":{"source":"supplemented","loaded_at":1793580000,"trips":24000}}
```

## Ground truth + evaluation record (backend internals, drives /api/stats/accuracy)
For every (trip, stop) the tracker remembers, per horizon bucket h in {60,180,300,600,900,1200},
MTA's most recent prediction whose horizon (`predicted_arrival - poll_time`) fell within
+-15s of h. When the train arrives at the stop, one row is written to `arrival_events` with
the six predictions, the scheduled arrival, and the actual arrival.
- actual arrival = vehicle entity reports STOPPED_AT that stop -> `actual_source='stopped_at'`,
  time = vehicle.timestamp (first observation).
- if the train is observed past the stop without ever having been seen STOPPED_AT there (30s
  polling can miss short dwells) -> `actual_source='inferred'`, time = best estimate from the
  last prediction. Inferred rows are lower quality; the API reports the split.
- Rows with implausible actuals (actual more than 30 min away from the last prediction, etc.) are
  dropped and counted, not stored.

## SQLite tables (backend-owned; UI never reads the DB directly)
`arrival_events`, `route_stats`, `poll_log`. Retention: `route_stats` + `poll_log` 7 days; `arrival_events` forever.
