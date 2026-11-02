"""The ingestion interface. The poller only ever sees a `FeedSource` yielding
`FeedBatch`es, so the live MTA endpoints can later be swapped for a replay
source (archived protobufs, the Hugging Face dump, ...) without touching the
snapshot/tracker/storage code.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import httpx
from google.transit import gtfs_realtime_pb2

from backend.config import MTA_API_KEY, POLL_INTERVAL_SECONDS, SUBWAY_FEEDS


@dataclass
class FeedFetch:
    name: str
    ok: bool
    message: Optional[gtfs_realtime_pb2.FeedMessage] = None
    raw: Optional[bytes] = None
    http_status: Optional[int] = None
    error: Optional[str] = None
    duration_ms: int = 0

    @property
    def feed_timestamp(self) -> Optional[int]:
        if self.message is None:
            return None
        ts = int(self.message.header.timestamp)
        return ts or None

    @property
    def entity_count(self) -> int:
        return len(self.message.entity) if self.message is not None else 0


@dataclass
class FeedBatch:
    poll_time: int
    feeds: List[FeedFetch] = field(default_factory=list)

    def messages(self) -> list:
        return [f.message for f in self.feeds if f.ok and f.message is not None]

    def feed_ages(self) -> Dict[str, Optional[int]]:
        ages: Dict[str, Optional[int]] = {}
        for f in self.feeds:
            ts = f.feed_timestamp
            ages[f.name] = (self.poll_time - ts) if ts else None
        return ages

    @property
    def all_ok(self) -> bool:
        return all(f.ok for f in self.feeds)


class FeedSource:
    """Interface. `next_batch()` returns None when exhausted (replay)."""

    #: seconds the poller should wait between batches (0 = as fast as possible)
    interval: float = 0

    async def next_batch(self) -> Optional[FeedBatch]:
        raise NotImplementedError

    async def close(self) -> None:
        pass


def decode_feed(raw: bytes) -> gtfs_realtime_pb2.FeedMessage:
    msg = gtfs_realtime_pb2.FeedMessage()
    msg.ParseFromString(raw)
    return msg


class LiveSource(FeedSource):
    """Fetches all MTA subway GTFS-RT feeds concurrently. One feed failing
    never prevents the others from being returned."""

    def __init__(
        self,
        feeds: Optional[Dict[str, str]] = None,
        interval: float = POLL_INTERVAL_SECONDS,
        timeout: float = 15.0,
        client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.feeds = dict(feeds or SUBWAY_FEEDS)
        self.interval = interval
        self.timeout = timeout
        self._client = client
        self._owns_client = client is None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout, follow_redirects=True)
        return self._client

    async def fetch_one(self, name: str, url: str) -> FeedFetch:
        client = await self._get_client()
        headers = {"x-api-key": MTA_API_KEY} if MTA_API_KEY else {}
        started = time.monotonic()
        try:
            # Hard cap on top of httpx's own timeouts: a hung DNS lookup
            # (seen live: macOS resolver outage) must not stall the poll loop.
            response = await asyncio.wait_for(client.get(url, headers=headers), timeout=self.timeout + 5)
            duration = int((time.monotonic() - started) * 1000)
            if response.status_code != 200:
                return FeedFetch(name, False, http_status=response.status_code,
                                 error=f"HTTP {response.status_code}", duration_ms=duration)
            message = decode_feed(response.content)
            return FeedFetch(name, True, message=message, raw=response.content,
                             http_status=200, duration_ms=duration)
        except Exception as exc:  # network, timeout, protobuf decode
            duration = int((time.monotonic() - started) * 1000)
            return FeedFetch(name, False, error=f"{type(exc).__name__}: {exc}"[:300], duration_ms=duration)

    async def next_batch(self) -> Optional[FeedBatch]:
        poll_time = int(time.time())
        results = await asyncio.gather(*(self.fetch_one(n, u) for n, u in self.feeds.items()))
        return FeedBatch(poll_time=poll_time, feeds=list(results))

    async def close(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None
