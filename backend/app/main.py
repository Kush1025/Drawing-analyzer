"""FastAPI application entry point.

On startup (the "lifespan") we create the data folders and database tables. For now there is only a health
check. The full API and the background worker thread are added in Phase 8.

Run:  cd backend && uvicorn app.main:app --reload --port 8000
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.db import init_db


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Engineering Drawing Analyzer", lifespan=lifespan)


@app.get("/api/health")
def health():
    return {"ok": True}
