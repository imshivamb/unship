"""Tombstones: retired code that reports every call before it is deleted.

``@tombstoned("<id>")`` goes directly above ``def`` (below any route decorator). The mode of
each tombstone comes from its entry in the tombstone registry:

- ``observe``: the code keeps serving; every call is reported as a hit.
- ``block``: every call is reported, then answered with 410 Gone.

The registry is found from the decorated function's file: the nearest parent directory
with a ``.unship/`` folder is the repository root, and its policy's
``project.tombstones.registry`` (default ``.unship/tombstones.json``) is the registry.
``UNSHIP_TOMBSTONES`` overrides the path.

Hits go to the recording session (``unship.tombstone_hit`` lines) when recording is on,
and to the ``unship.tombstones`` logger otherwise, so a hit is never silent. When
``UNSHIP_FORGE_URL`` and ``UNSHIP_FORGE_SECRET`` are set, the first hit of each tombstone in
a process is also sent to the Unship Forge app, which starts the resurrection at once. The
request never waits for it.
"""

import functools
import inspect
import json
import logging
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from starlette.exceptions import HTTPException

from unship.policy import Project, load_policy
from unship.report import ReportError
from unship.report.forge import event as forge_event
from unship.report.forge import send

MODES = ("observe", "block")
DEFAULT_REGISTRY = Project(source=()).tombstone_registry

_log = logging.getLogger("unship.tombstones")
_listener: Callable[[dict[str, Any]], None] | None = None
_alerted: set[str] = set()  # tombstones this process has already reported to Forge


class TombstoneBlocked(HTTPException):
    """A call to a tombstone in block mode; web frameworks answer it with 410 Gone."""

    def __init__(self, tombstone_id: str) -> None:
        super().__init__(410, f"Gone: retired by Unship ({tombstone_id})")
        self.tombstone_id = tombstone_id


def set_listener(listener: Callable[[dict[str, Any]], None] | None) -> None:
    """Send hits to ``listener`` (the recording session), or back to the logger with None."""
    global _listener
    _listener = listener


def _alert(hit: dict[str, Any], item: str) -> None:
    """Tell the Forge app about the first hit of a tombstone, in the background."""
    if hit["id"] in _alerted:
        return
    if not (os.environ.get("UNSHIP_FORGE_URL") and os.environ.get("UNSHIP_FORGE_SECRET")):
        return
    _alerted.add(hit["id"])
    now = datetime.now(UTC).isoformat(timespec="seconds")
    data = {**hit, "hits": 1, "first": now, "last": now}
    document = forge_event(os.environ.get("UNSHIP_REPOSITORY"), item, "tombstone_hit", data)

    def deliver() -> None:
        try:
            send(document)
        except ReportError as error:
            _alerted.discard(hit["id"])  # the next hit tries again
            _log.error("cannot report the tombstone hit: %s", error)

    threading.Thread(target=deliver, name="unship-alert", daemon=True).start()


def registry_path(source_file: Path) -> Path:
    """The registry that governs code in ``source_file``."""
    if override := os.environ.get("UNSHIP_TOMBSTONES"):
        return Path(override)
    for directory in source_file.resolve().parents:
        if (directory / ".unship").is_dir():
            policy = directory / ".unship" / "policy.yml"
            if policy.exists():
                return directory / load_policy(policy).project.tombstone_registry
            return directory / DEFAULT_REGISTRY
    raise RuntimeError(f"no .unship/ folder above {source_file}; cannot find the tombstones")


def load_registry(path: Path) -> dict[str, dict[str, Any]]:
    """Tombstone id -> entry (symbols, kind, item, mode, since, reason)."""
    return json.loads(path.read_text()) if path.exists() else {}


def tombstoned(tombstone_id: str) -> Callable[[Callable], Callable]:
    """Mark a function as tombstoned; its registry entry decides the mode."""

    def decorate(fn: Callable) -> Callable:
        path = registry_path(Path(inspect.getfile(fn)))
        entry = load_registry(path).get(tombstone_id)
        if entry is None:
            raise ValueError(f"tombstone {tombstone_id!r} has no entry in {path.name}")
        mode = entry.get("mode", "observe")
        if mode not in MODES:
            raise ValueError(f"tombstone {tombstone_id!r} has unknown mode {mode!r}")
        symbol = f"{fn.__module__}:{fn.__qualname__}"

        def hit() -> None:
            event = {"id": tombstone_id, "symbol": symbol, "mode": mode}
            if _listener is not None:
                _listener(event)
            else:
                _log.warning("tombstone hit: %s", event)
            _alert(event, entry["item"])
            if mode == "block":
                raise TombstoneBlocked(tombstone_id)

        if inspect.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def wrapper(*args: Any, **kwargs: Any) -> Any:
                hit()
                return await fn(*args, **kwargs)

        else:

            @functools.wraps(fn)
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                hit()
                return fn(*args, **kwargs)

        wrapper.__unship_tombstone__ = tombstone_id  # type: ignore[attr-defined]
        return wrapper

    return decorate
