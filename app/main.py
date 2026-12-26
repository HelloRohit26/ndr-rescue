"""Web app entry point."""
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import eval_api
from app.safety import protect_logs


@asynccontextmanager
async def lifespan(app):
    # Open the database before the first request. Otherwise two early requests
    # could both try to create the tables, and one would fail.
    eval_api.get_db()
    yield


protect_logs()
app = FastAPI(title="Dellivery NDR Rescue", lifespan=lifespan)
app.include_router(eval_api.router)


@app.get("/health")
def health():
    return {"status": "ok"}
