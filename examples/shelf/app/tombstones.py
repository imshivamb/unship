"""Tombstones: retired code that reports every call before it is deleted.

``@tombstoned("<id>")`` goes directly above ``def`` (below any route decorator). The mode of
each tombstone comes from its entry in ``app/tombstones.json``:

- ``observe``: the code keeps serving; every call is reported as a hit.
- ``block``: every call is reported, then answered with 410 Gone.

Hits go to the recording session (``unship.tombstone_hit`` lines) when recording is on,
and to the ``unship.tombstones`` logger otherwise, so a hit is never silent.
"""

import functools
import inspect
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import HTTPException, status

REGISTRY_FILE = Path(__file__).with_name("tombstones.json")
MODES = ("observe", "block")

_log = logging.getLogger("unship.tombstones")
_listener: Callable[[dict[str, Any]], None] | None = None


def set_listener(listener: Callable[[dict[str, Any]], None] | None) -> None:
    """Send hits to ``listener`` (the recording session), or back to the logger with None."""
    global _listener
    _listener = listener


def load_registry(path: Path = REGISTRY_FILE) -> dict[str, dict[str, Any]]:
    """Tombstone id -> entry (symbol, kind, item, mode, since, reason)."""
    return json.loads(path.read_text()) if path.exists() else {}


def tombstoned(tombstone_id: str) -> Callable[[Callable], Callable]:
    """Mark a function as tombstoned; its registry entry decides the mode."""
    entry = load_registry().get(tombstone_id)
    if entry is None:
        raise ValueError(f"tombstone {tombstone_id!r} has no entry in {REGISTRY_FILE.name}")
    mode = entry.get("mode", "observe")
    if mode not in MODES:
        raise ValueError(f"tombstone {tombstone_id!r} has unknown mode {mode!r}")

    def decorate(fn: Callable) -> Callable:
        symbol = f"{fn.__module__}:{fn.__qualname__}"

        def hit() -> None:
            event = {"id": tombstone_id, "symbol": symbol, "mode": mode}
            if _listener is not None:
                _listener(event)
            else:
                _log.warning("tombstone hit: %s", event)
            if mode == "block":
                raise HTTPException(
                    status.HTTP_410_GONE, f"Gone: retired by Unship ({tombstone_id})"
                )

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
