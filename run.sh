#!/usr/bin/env bash
# One command to run the project. Idempotent: safe to re-run.
#
#   ./run.sh            create .venv if missing, install deps, start server on :8000
#   ./run.sh test       run the test suite (offline, fast)
#   ./run.sh check      one-shot live data-quality report (scripts/check_live.py)
#   ./run.sh static     force re-download of the static GTFS schedule
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"
VENV=".venv"

if [ ! -x "$VENV/bin/python" ]; then
  echo "creating virtualenv in $VENV with $("$PYTHON" --version 2>&1)..."
  "$PYTHON" -m venv "$VENV"
  "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check --upgrade pip
fi

# Only reinstall when requirements.txt changed (hash stored inside the venv).
REQ_HASH="$(shasum -a 256 requirements.txt | cut -d' ' -f1)"
STAMP="$VENV/.requirements.sha256"
if [ ! -f "$STAMP" ] || [ "$(cat "$STAMP")" != "$REQ_HASH" ]; then
  echo "installing requirements..."
  "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check -r requirements.txt
  echo "$REQ_HASH" > "$STAMP"
fi

if [ ! -f .env ]; then
  cp .env.example .env
  echo "created .env from .env.example"
fi

mkdir -p data

case "${1:-serve}" in
  test)
    shift
    exec "$VENV/bin/python" -m pytest -q tests "$@"
    ;;
  check)
    shift
    exec "$VENV/bin/python" -m scripts.check_live "$@"
    ;;
  static)
    shift
    exec "$VENV/bin/python" -m scripts.load_static_gtfs "$@"
    ;;
  serve)
    echo "starting server: http://localhost:${PORT:-8000}  (Ctrl-C to stop)"
    exec "$VENV/bin/python" -m backend.main
    ;;
  *)
    echo "usage: ./run.sh [serve|test|check|static]" >&2
    exit 2
    ;;
esac
