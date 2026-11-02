"""REST endpoints (docs/mvp-contract.md). Live train state is also pushed
over the WebSocket (see ws.py); /api/state returns the latest copy."""
from __future__ import annotations

import time

from fastapi import APIRouter, Request, Response

from backend.api.lines import lines_geojson_bytes
from backend.storage import repository

router = APIRouter()


@router.get("/api/state")
async def state(request: Request):
    return request.app.state.poller.state


@router.get("/api/routes")
async def routes(request: Request):
    index = request.app.state.schedule.index
    return [
        {"route_id": r.route_id, "name": r.name, "color": r.color, "text_color": r.text_color}
        for r in sorted(index.routes.values(), key=lambda r: r.route_id)
    ]


@router.get("/api/lines")
async def lines(request: Request):
    index = request.app.state.schedule.index
    cache = request.app.state.lines_cache
    if cache.get("index_id") != id(index):
        payload = lines_geojson_bytes(index)
        request.app.state.lines_cache = cache = {"index_id": id(index), "payload": payload}
    return Response(
        content=cache["payload"],
        media_type="application/geo+json",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/api/stations")
async def stations(request: Request):
    return request.app.state.schedule.index.stations()


@router.get("/api/stats/delays")
async def stats_delays(request: Request, minutes: int = 180):
    minutes = max(1, min(minutes, 7 * 24 * 60))
    since = int(time.time()) - minutes * 60
    db = request.app.state.db
    series = await db.run_async(lambda conn: repository.delay_series(conn, since))
    return {"routes": series, "since": since}


@router.get("/api/stats/accuracy")
async def stats_accuracy(request: Request, days: int = 7):
    days = max(1, min(days, 3650))
    since = int(time.time()) - days * 86400
    db = request.app.state.db
    return await db.run_async(lambda conn: repository.accuracy_report(conn, since))


@router.get("/api/health")
async def health(request: Request):
    app_state = request.app.state
    poller = app_state.poller
    index = app_state.schedule.index
    db = app_state.db
    n_events = await db.run_async(repository.count_arrival_events)
    return {
        "status": "ok",
        "uptime_s": int(time.time() - app_state.started_at),
        "last_poll_at": poller.last_poll_at,
        "polls_ok": poller.polls_ok,
        "polls_failed": poller.polls_failed,
        "feed_ages": poller.feed_ages,
        "arrival_events": n_events,
        "db_bytes": db.size_bytes(),
        "static_gtfs": {
            "source": index.source,
            "loaded_at": index.loaded_at,
            "trips": index.trip_count,
        },
    }
