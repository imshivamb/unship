"""Lifecycle of a recording session.

A session writes an ``unship.start`` marker, then request lines and periodic
``unship.calls`` lines whose intervals tile the session without gaps, then an
``unship.stop`` marker. Calls lines are written even when there is no traffic, so the
usage mapper can tell "nothing was called" from "the recorder was not running".

Use it from an ASGI app's lifespan::

    recording = Recording.from_env(packages=[Path(__file__).parent])
    async with recording.running(app_version="1.0"):
        yield
"""

import asyncio
import contextlib
import os
import threading
from collections.abc import AsyncIterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from unship.collect.recorder.calls import CallCounter
from unship.collect.recorder.redact import Redactor
from unship.collect.recorder.sink import EventLog, RecordingConfig, now_iso
from unship.runtime import tombstones

# (seq, ASGI scope) of the request being served, set by the request recorder.
CURRENT_REQUEST: ContextVar[tuple[int, dict[str, Any]] | None] = ContextVar(
    "unship_current_request", default=None
)


class Recording:
    """Owns the event log and redactor for one app instance while it serves traffic.

    ``packages`` are the app's package directories; calls to functions defined there are
    counted. ``redactor`` overrides the default redaction rules.
    """

    def __init__(
        self,
        config: RecordingConfig,
        packages: list[Path],
        exclude: tuple[Path, ...] = (),
        redactor: Redactor | None = None,
    ) -> None:
        self.config = config
        self.redactor = redactor or Redactor(config.redaction_key)
        self.log: EventLog | None = None
        self.counter = CallCounter(packages, exclude=exclude)
        self.requests = 0
        self._interval_start = ""
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, packages: list[Path], **options: Any) -> "Recording | None":
        """A recording configured from the environment, or ``None`` when recording is off."""
        config = RecordingConfig.from_env()
        return cls(config, packages, **options) if config else None

    @contextlib.asynccontextmanager
    async def running(self, app_version: str) -> AsyncIterator["Recording"]:
        """Record for the lifetime of the block: start, flush on a heartbeat, stop."""
        self.start(app_version)
        heartbeat = asyncio.create_task(self.heartbeat())
        try:
            yield self
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
            self.stop()

    @property
    def active(self) -> bool:
        return self.log is not None

    def start(self, app_version: str) -> None:
        """Open the log, write the ``unship.start`` marker and start counting calls."""
        self.log = EventLog.open(self.config)
        self._interval_start = now_iso()
        self.counter.start()
        tombstones.set_listener(self.tombstone_hit)
        self.log.emit(
            "start",
            started_at=self._interval_start,
            pid=os.getpid(),
            app_version=app_version,
            sink=self.config.sink,
            flush_seconds=self.config.flush_seconds,
            snapshot=self.config.snapshot,
        )

    def request_done(self, line: dict[str, Any]) -> None:
        """Write one ``unship.request`` line."""
        if self.log is None:
            return
        with self._lock:
            self.requests += 1
        self.log.emit("request", **line)

    def tombstone_hit(self, event: dict[str, Any]) -> None:
        """Write one ``unship.tombstone_hit`` line, with the request being served."""
        if self.log is None:
            return
        current = CURRENT_REQUEST.get()
        seq, scope = current if current else (None, {})
        self.log.emit(
            "tombstone_hit",
            **event,
            seq=seq,
            method=scope.get("method"),
            route=getattr(scope.get("route"), "path_format", None),
        )

    def flush(self) -> None:
        """Write call counts for the interval since the previous flush."""
        if self.log is None:
            return
        end = now_iso()
        counts = self.counter.drain()
        self.log.emit("calls", interval_start=self._interval_start, interval_end=end, counts=counts)
        self._interval_start = end

    async def heartbeat(self) -> None:
        """Flush every ``flush_seconds`` until cancelled."""
        while True:
            await asyncio.sleep(self.config.flush_seconds)
            self.flush()

    def stop(self) -> None:
        """Flush the last interval, stop counting and write the ``unship.stop`` marker."""
        if self.log is None:
            return
        self.flush()
        self.counter.stop()
        tombstones.set_listener(None)
        self.log.emit("stop", requests=self.requests)
        self.log.close()
        self.log = None
