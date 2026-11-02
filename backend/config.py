"""Central configuration, loaded from environment variables (see .env.example)."""
from __future__ import annotations

import os
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

NY_TZ = ZoneInfo("America/New_York")

REPO_ROOT = Path(__file__).resolve().parent.parent

# Everything the server writes lives under DATA_DIR (gitignored): the sqlite
# database, the extracted static GTFS, and (optionally) archived raw feeds.
DATA_DIR = Path(os.getenv("DATA_DIR", str(REPO_ROOT / "data"))).resolve()
DB_PATH = Path(os.getenv("DB_PATH", str(DATA_DIR / "mta.db"))).resolve()
GTFS_STATIC_DIR = DATA_DIR / "gtfs_static"
RAW_ARCHIVE_DIR = DATA_DIR / "raw"

HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8000"))

POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "30"))

# ARCHIVE_RAW=1 gzips every raw protobuf response to data/raw/YYYY-MM-DD/.
# Roughly 8 feeds * 2880 polls/day * ~25-60 KB gzipped = ~0.6-1.4 GB/day.
ARCHIVE_RAW = os.getenv("ARCHIVE_RAW", "0").strip().lower() in ("1", "true", "yes")

# MTA dropped the API-key requirement for these endpoints in 2024 -- they are
# plain public HTTP GETs. MTA_API_KEY is kept here (and sent as the `x-api-key`
# header when set) in case that ever changes back; leave it unset otherwise.
MTA_API_KEY = os.getenv("MTA_API_KEY", "")

# Static schedule. The *supplemented* feed includes planned-work reroutes and
# per-day service variants, so far more realtime trips match it than match the
# plain gtfs_subway.zip. Both are MTA's own S3 bucket (HTTPS; the documented
# web.mta.info URL redirects over plain HTTP, which many networks block).
GTFS_STATIC_URL = os.getenv(
    "GTFS_STATIC_URL",
    "https://rrgtfsfeeds.s3.amazonaws.com/gtfs_supplemented.zip",
)
GTFS_STATIC_FALLBACK_URL = os.getenv(
    "GTFS_STATIC_FALLBACK_URL",
    "https://rrgtfsfeeds.s3.amazonaws.com/gtfs_subway.zip",
)
# How often to re-check the static feed (conditional GET by ETag/Last-Modified).
GTFS_REFRESH_SECONDS = int(os.getenv("GTFS_REFRESH_SECONDS", str(4 * 3600)))

# Data-quality thresholds (see docs/mvp-contract.md).
STALE_STOP_SECONDS = 60          # a stop update older than now-60s is a ghost
MAX_PLAUSIBLE_DELAY_SECONDS = 3 * 3600  # |delay| beyond this is rejected
UPCOMING_STOPS = 8

# Retention for the rolling tables (arrival_events is kept forever).
RETENTION_SECONDS = 7 * 86400

# One GTFS-RT feed per group of subway lines that MTA bundles together.
SUBWAY_FEEDS = {
    "123456S": "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/nyct%2Fgtfs",
    "ACE": "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/nyct%2Fgtfs-ace",
    "BDFM": "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/nyct%2Fgtfs-bdfm",
    "G": "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/nyct%2Fgtfs-g",
    "JZ": "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/nyct%2Fgtfs-jz",
    "NQRW": "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/nyct%2Fgtfs-nqrw",
    "L": "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/nyct%2Fgtfs-l",
    "SIR": "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/nyct%2Fgtfs-si",
}

# MTA's official line colors, used when routes.txt leaves route_color blank.
OFFICIAL_ROUTE_COLORS = {
    "1": "EE352E", "2": "EE352E", "3": "EE352E",
    "4": "00933C", "5": "00933C", "6": "00933C", "6X": "00933C",
    "7": "B933AD", "7X": "B933AD",
    "A": "0039A6", "C": "0039A6", "E": "0039A6",
    "B": "FF6319", "D": "FF6319", "F": "FF6319", "FX": "FF6319", "M": "FF6319",
    "G": "6CBE45",
    "J": "996633", "Z": "996633",
    "L": "A7A9AC",
    "N": "FCCC0A", "Q": "FCCC0A", "R": "FCCC0A", "W": "FCCC0A",
    "GS": "808183", "FS": "808183", "H": "808183", "S": "808183",
    "SI": "0039A6", "SIR": "0039A6",
}
