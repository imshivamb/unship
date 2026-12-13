"""Replay-only entry point for the replay harness. Never deployed.

Recordings hold a ``principal`` (the SHA-256 hash of the caller's token) instead of the
token. This app swaps bearer-token auth for an ``X-Replay-Principal`` header carrying that
hash, matched against ``users.token_hash`` in the replay's own database copy.

It also pins the clock: an ``X-Replay-Now`` header (the request's recorded arrival time)
becomes the time every Shelf function sees while serving that request.

Run with ``uvicorn --factory app.replay_app:create_replay_app``. Production runs
``app.main:app``, which ignores both headers.
"""

import os
import sqlite3
from datetime import datetime
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, status
from starlette.types import ASGIApp, Receive, Scope, Send

from app import clock
from app.auth import Db, current_user
from app.main import create_app

REPLAY_HEADER = "X-Replay-Principal"
NOW_HEADER = "X-Replay-Now"


def replay_current_user(
    db: Db, x_replay_principal: Annotated[str | None, Header()] = None
) -> sqlite3.Row:
    """Resolve a recorded principal hash to a user in the replay database."""
    if not x_replay_principal:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing replay principal")
    user = db.execute("SELECT * FROM users WHERE token_hash = ?", (x_replay_principal,)).fetchone()
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Unknown replay principal")
    return user


class PinnedClock:
    """ASGI middleware: serve each request at the time in its ``X-Replay-Now`` header."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        header = NOW_HEADER.lower().encode()
        value = dict(scope.get("headers", [])).get(header) if scope["type"] == "http" else None
        if value is None:
            await self.app(scope, receive, send)
            return
        token = clock.pinned.set(datetime.fromisoformat(value.decode()))
        try:
            await self.app(scope, receive, send)
        finally:
            clock.pinned.reset(token)


def create_replay_app() -> FastAPI:
    """Shelf with replay auth; refuses to start on Cloud Run."""
    if os.environ.get("K_SERVICE"):
        raise RuntimeError("the replay app must never run on Cloud Run")
    app = create_app()
    app.dependency_overrides[current_user] = replay_current_user
    app.add_middleware(PinnedClock)
    return app
