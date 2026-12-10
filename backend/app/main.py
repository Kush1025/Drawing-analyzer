"""FastAPI application entry point.

On startup (the "lifespan") we create the data folders and database tables, put back any job that was still
"running" when the process last stopped, and start the background worker thread (unless START_WORKER=0, which
tests use to run jobs synchronously). On shutdown the worker is stopped.

The full API is added in Phase 8b.

Run:  cd backend && uvicorn app.main:app --reload --port 8000
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import config, jobs
from app.db import init_db


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    jobs.recover_stale()
    if config.START_WORKER:
        jobs.start_worker()
    yield
    jobs.stop_worker()


app = FastAPI(title="Engineering Drawing Analyzer", lifespan=lifespan)


@app.get("/api/health")
def health():
    return {"ok": True}
