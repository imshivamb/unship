"""Shelf: a team reading-list and bookmarks API."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path

from fastapi import FastAPI
from unship.collect.recorder import Recording, RequestRecorder

from app.auth import hash_token
from app.db import init_db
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
APP_DIR = Path(__file__).resolve().parent


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Make sure the schema exists, and run the recording session if one is configured."""
    init_db()
    recording: Recording | None = app.state.recording
    async with recording.running(app_version=VERSION) if recording else nullcontext():
        yield


def create_app() -> FastAPI:
    """Build the Shelf application with all routers registered."""
    app = FastAPI(title="Shelf", version=VERSION, lifespan=lifespan)
    app.state.recording = Recording.from_env(packages=[APP_DIR])
    if app.state.recording:
        app.add_middleware(RequestRecorder, recording=app.state.recording, token_hash=hash_token)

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
