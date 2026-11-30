"""FastAPI app: opens sqlite, loads the static schedule into memory, starts
the poller + static-feed refresher as background tasks, and serves the REST
+ WebSocket API and the static frontend.
"""
from __future__ import annotations

import asyncio
import os
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.api.rest import router as rest_router
from backend.api.ws import manager
from backend.config import ARCHIVE_RAW, DB_PATH, GTFS_STATIC_DIR, RAW_ARCHIVE_DIR, REPO_ROOT
from backend.gtfs_static.download import fetch_static
from backend.gtfs_static.load import build_schedule_index
from backend.gtfs_static.refresher import run_refresh_loop
from backend.ingestion.poller import Poller, ScheduleHolder
from backend.ingestion.source import LiveSource
from backend.storage.db import Database
from backend.truth.tracker import ArrivalTracker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

FRONTEND_DIR = REPO_ROOT / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.started_at = time.time()
    db = Database(DB_PATH)
    app.state.db = db
    logger.info("sqlite at %s", DB_PATH)

    t0 = time.monotonic()
    fetched = await asyncio.to_thread(fetch_static, GTFS_STATIC_DIR)
    index = await asyncio.to_thread(build_schedule_index, fetched.gtfs_dir, fetched.source)
    logger.info(
        "schedule index ready: %d trips, %d stops, source=%s, %.1fs",
        index.trip_count, len(index.stops), index.source, time.monotonic() - t0,
    )
    holder = ScheduleHolder(index)
    app.state.schedule = holder
    app.state.lines_cache = {}

    poller = Poller(
        source=LiveSource(),
        schedule=holder,
        db=db,
        tracker=ArrivalTracker(),
        on_state=manager.broadcast,
        archive_dir=RAW_ARCHIVE_DIR if ARCHIVE_RAW else None,
    )
    app.state.poller = poller
    if ARCHIVE_RAW:
        logger.info("ARCHIVE_RAW=1: saving raw feeds under %s", RAW_ARCHIVE_DIR)

    stop_event = asyncio.Event()
    tasks = [
        asyncio.create_task(poller.run(stop_event), name="poller"),
        asyncio.create_task(run_refresh_loop(holder, stop_event), name="gtfs-refresh"),
    ]

    try:
        yield
    finally:
        logger.info("shutting down...")
        stop_event.set()
        done, pending = await asyncio.wait(tasks, timeout=10)
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await asyncio.to_thread(db.close)
        logger.info("bye")


app = FastAPI(title="MTA Delay Tracker", lifespan=lifespan)
app.include_router(rest_router)

# The UI may be hosted on a different origin (e.g. Vercel) than this API.
# The API is read-only and public, so GET from anywhere is fine by default;
# set CORS_ORIGINS="https://your-app.vercel.app,https://other" to restrict.
_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=_origins, allow_methods=["GET"], allow_headers=["*"])


@app.websocket("/ws/live")
async def live(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            # We don't expect messages from the client; just keep the socket
            # open until it disconnects.
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception:
        manager.disconnect(websocket)


if Path(FRONTEND_DIR).exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
