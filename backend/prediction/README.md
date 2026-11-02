# Prediction (not started)

This is where the "predict delays before MTA announces them" model will
live, once there is enough history in `data/mta.db` to train against:

- `arrival_events` (kept forever) has, per (trip, stop) arrival, MTA's
  prediction at six horizons plus the scheduled and actual times -- both the
  training target and the baseline to beat.
- `route_stats` (7-day rolling) has per-poll median/p90 delay per route.
- With `ARCHIVE_RAW=1`, `data/raw/YYYY-MM-DD/` has the raw protobufs, which
  can be replayed through `ArrivalTracker` to regenerate events offline.

Rough shape for later, not decided yet:
- A feature set per (route, stop, time-of-day, day-of-week) window.
- Start with something simple (e.g. rolling median delay per route/hour) as a
  baseline before reaching for anything heavier.
- Needs at least a few weeks of continuous ingestion to have enough signal --
  no point starting this until the ingestion side has run unattended a while.
