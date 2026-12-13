"""Shelf: a team reading-list and bookmarks API."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.db import init_db
from app.middleware.recorder import RequestRecorder
from app.middleware.recording import Recording
from app.routes import (
    admin,
    billing,
    collections,
    export,
    imports,
    items,
    search,
    sharing,
    stats,
    tags,
    users,
)

VERSION = "1.4.0"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Make sure the schema exists, and run the recording session if one is configured."""
    init_db()
    recording: Recording | None = app.state.recording
    if recording is None:
        yield
        return
    recording.start(app_version=VERSION)
    heartbeat = asyncio.create_task(recording.heartbeat())
    try:
        yield
    finally:
        heartbeat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeat
        recording.stop()


def create_app() -> FastAPI:
    """Build the Shelf application with all routers registered."""
    app = FastAPI(title="Shelf", version=VERSION, lifespan=lifespan)
    app.state.recording = Recording.from_env()
    if app.state.recording:
        app.add_middleware(RequestRecorder, recording=app.state.recording)

    for module in (
        users,
        collections,
        items,
        tags,
        search,
        sharing,
        export,
        imports,
        stats,
        admin,
        billing,
    ):
        app.include_router(module.router)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
