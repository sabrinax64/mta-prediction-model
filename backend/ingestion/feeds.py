"""Fetch + decode a single GTFS-Realtime subway feed (thin helper around
LiveSource for one-off scripts)."""
from __future__ import annotations

import httpx
from google.transit import gtfs_realtime_pb2

from backend.ingestion.source import LiveSource


async def fetch_feed(client: httpx.AsyncClient, url: str) -> gtfs_realtime_pb2.FeedMessage:
    result = await LiveSource(client=client).fetch_one("adhoc", url)
    if not result.ok or result.message is None:
        raise RuntimeError(result.error or "fetch failed")
    return result.message
