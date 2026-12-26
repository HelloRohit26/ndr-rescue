"""Web app entry point."""
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import chat_api, eval_api, ops_api
from app.db import get_db
from app.jobs import start_jobs
from app.safety import protect_logs


@asynccontextmanager
async def lifespan(app):
    # Open the database before the first request. Otherwise two early requests
    # could both try to create the tables, and one would fail.
    get_db()
    agent = chat_api.get_agent()
    stop = start_jobs(agent) if agent else None
    yield
    if stop:
        stop.set()


protect_logs()
app = FastAPI(title="Dellivery NDR Rescue", lifespan=lifespan)
app.include_router(chat_api.router)
app.include_router(ops_api.router)
app.include_router(eval_api.router)


@app.api_route("/health", methods=["GET", "HEAD"])  # uptime monitors often use HEAD
def health():
    return {"status": "ok"}
