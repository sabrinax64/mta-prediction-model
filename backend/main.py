"""Entrypoint: `python -m backend.main` (what ./run.sh does). Ctrl-C triggers
uvicorn's graceful shutdown, which runs the app's lifespan teardown (stops the
poller, closes sqlite)."""
import uvicorn

from backend.config import HOST, PORT

if __name__ == "__main__":
    uvicorn.run("backend.api.app:app", host=HOST, port=PORT, log_level="info")
