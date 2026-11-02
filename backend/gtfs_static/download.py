"""Fetch, cache and unzip MTA's static subway GTFS feed.

Layout under GTFS_STATIC_DIR:
    current/      extracted .txt files the server loads at startup
    meta.json     {url, source, etag, last_modified, downloaded_at}

`fetch_static(...)` does a conditional GET (If-None-Match / If-Modified-Since
from meta.json) so the periodic refresh is a cheap 304 unless MTA published a
new schedule. If the supplemented feed fails, falls back to gtfs_subway.zip.
"""
from __future__ import annotations

import io
import json
import logging
import shutil
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import httpx

from backend.config import GTFS_STATIC_DIR, GTFS_STATIC_FALLBACK_URL, GTFS_STATIC_URL

logger = logging.getLogger(__name__)

DATA_DIR = GTFS_STATIC_DIR
REQUIRED_FILES = ("stops.txt", "trips.txt", "stop_times.txt")


def source_name(url: str) -> str:
    if "supplemented" in url:
        return "supplemented"
    if "gtfs_subway" in url:
        return "base"
    return "custom"


@dataclass
class StaticFetchResult:
    changed: bool            # True if new files were extracted
    gtfs_dir: Path
    source: str
    url: str
    etag: Optional[str] = None
    last_modified: Optional[str] = None


def current_dir(base: Path = DATA_DIR) -> Path:
    return base / "current"


def has_static_data(base: Path = DATA_DIR) -> bool:
    cur = current_dir(base)
    return all((cur / f).exists() for f in REQUIRED_FILES)


def read_meta(base: Path = DATA_DIR) -> dict:
    p = base / "meta.json"
    if p.exists():
        try:
            return json.loads(p.read_text())
        except json.JSONDecodeError:
            return {}
    return {}


def write_meta(meta: dict, base: Path = DATA_DIR) -> None:
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / "meta.json.tmp"
    tmp.write_text(json.dumps(meta, indent=2))
    tmp.replace(base / "meta.json")


def _extract_to(content: bytes, dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        for member in zf.namelist():
            # flat extraction, no path traversal
            name = Path(member).name
            if not name or member.endswith("/"):
                continue
            with zf.open(member) as src, open(dest / name, "wb") as out:
                shutil.copyfileobj(src, out)
    missing = [f for f in REQUIRED_FILES if not (dest / f).exists()]
    if missing:
        raise RuntimeError(f"static GTFS zip missing {missing}")


def _try_fetch(url: str, base: Path, conditional: bool, timeout: float) -> Optional[StaticFetchResult]:
    meta = read_meta(base)
    headers = {}
    if conditional and meta.get("url") == url and has_static_data(base):
        if meta.get("etag"):
            headers["If-None-Match"] = meta["etag"]
        if meta.get("last_modified"):
            headers["If-Modified-Since"] = meta["last_modified"]
    with httpx.Client(follow_redirects=True, timeout=timeout) as client:
        response = client.get(url, headers=headers)
    src = source_name(url)
    if response.status_code == 304:
        logger.info("static GTFS unchanged (304) at %s", url)
        return StaticFetchResult(False, current_dir(base), meta.get("source", src), url,
                                 meta.get("etag"), meta.get("last_modified"))
    response.raise_for_status()
    incoming = base / "incoming"
    _extract_to(response.content, incoming)
    cur = current_dir(base)
    old = base / "old"
    if old.exists():
        shutil.rmtree(old)
    if cur.exists():
        cur.rename(old)
    incoming.rename(cur)
    if old.exists():
        shutil.rmtree(old, ignore_errors=True)
    etag = response.headers.get("etag")
    last_modified = response.headers.get("last-modified")
    write_meta({
        "url": url, "source": src, "etag": etag, "last_modified": last_modified,
        "downloaded_at": int(time.time()), "bytes": len(response.content),
    }, base)
    logger.info("static GTFS downloaded from %s (%d bytes, %s)", url, len(response.content), src)
    return StaticFetchResult(True, cur, src, url, etag, last_modified)


def fetch_static(
    base: Path = DATA_DIR,
    url: str = GTFS_STATIC_URL,
    fallback_url: Optional[str] = GTFS_STATIC_FALLBACK_URL,
    conditional: bool = True,
    timeout: float = 120.0,
) -> StaticFetchResult:
    """Download (or confirm up-to-date) the static feed. Raises only if every
    URL fails AND there is no usable data on disk."""
    base = Path(base)
    base.mkdir(parents=True, exist_ok=True)
    errors = []
    for candidate in [u for u in (url, fallback_url) if u]:
        try:
            result = _try_fetch(candidate, base, conditional, timeout)
            if result is not None:
                return result
        except Exception as exc:
            errors.append(f"{candidate}: {type(exc).__name__}: {exc}")
            logger.warning("static GTFS fetch failed for %s: %s", candidate, exc)
    if has_static_data(base):
        meta = read_meta(base)
        logger.warning("using static GTFS already on disk after fetch errors: %s", errors)
        return StaticFetchResult(False, current_dir(base), meta.get("source", "local"),
                                 meta.get("url", ""), meta.get("etag"), meta.get("last_modified"))
    raise RuntimeError("could not download static GTFS: " + "; ".join(errors))


def download_and_extract(dest_dir: Path = DATA_DIR) -> Path:
    """Back-compat helper: force a fresh download, return the extracted dir."""
    return fetch_static(base=dest_dir, conditional=False).gtfs_dir
