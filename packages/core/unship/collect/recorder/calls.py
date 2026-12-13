"""Function-level call counting with ``sys.monitoring`` (PEP 669), not line tracing.

Only ``PY_START`` (function entry) is watched. Code outside the app's packages is switched
off with ``DISABLE`` on its first call, so library code (Unship included) costs one
callback per function for the life of the process.
"""

import sys
import threading
from pathlib import Path
from types import CodeType
from typing import Any

TOOL_ID = 3  # free slot: 0 debugger, 1 coverage, 2 profiler, 5 optimizer are reserved
TOOL_NAME = "unship-calls"


class CallCounter:
    """Counts entries into each function defined under the given package directories."""

    def __init__(self, packages: list[Path], exclude: tuple[Path, ...] = ()) -> None:
        if not packages:
            raise ValueError("call counting needs at least one package directory")
        # (file prefix, import root): module names are relative to the package's parent.
        self._packages = [(f"{p.resolve()}/", p.resolve().parent) for p in packages]
        self._prefixes = tuple(prefix for prefix, _ in self._packages)
        self._exclude = tuple(f"{p.resolve()}/" for p in exclude)
        self._counts: dict[CodeType, int] = {}
        self._lock = threading.Lock()

    def start(self) -> None:
        """Claim the monitoring tool id and start counting."""
        monitoring = sys.monitoring
        try:
            monitoring.use_tool_id(TOOL_ID, TOOL_NAME)
        except ValueError as exc:
            owner = monitoring.get_tool(TOOL_ID)
            raise RuntimeError(f"sys.monitoring tool id {TOOL_ID} is taken by {owner}") from exc
        monitoring.register_callback(TOOL_ID, monitoring.events.PY_START, self._on_start)
        monitoring.set_events(TOOL_ID, monitoring.events.PY_START)
        monitoring.restart_events()

    def stop(self) -> None:
        """Stop counting and release the tool id."""
        monitoring = sys.monitoring
        monitoring.set_events(TOOL_ID, monitoring.events.NO_EVENTS)
        monitoring.register_callback(TOOL_ID, monitoring.events.PY_START, None)
        monitoring.free_tool_id(TOOL_ID)

    def _on_start(self, code: CodeType, _offset: int) -> Any:
        filename = code.co_filename
        if (
            not filename.startswith(self._prefixes)
            or filename.startswith(self._exclude)
            or code.co_name.startswith("<")
        ):
            return sys.monitoring.DISABLE
        with self._lock:
            self._counts[code] = self._counts.get(code, 0) + 1
        return None

    def drain(self) -> list[dict[str, Any]]:
        """Counts since the last drain, one entry per function, sorted by name."""
        with self._lock:
            counts, self._counts = self._counts, {}
        merged: dict[str, dict[str, Any]] = {}
        for code, calls in counts.items():
            root = next(r for prefix, r in self._packages if code.co_filename.startswith(prefix))
            relative = Path(code.co_filename).relative_to(root)
            module = ".".join(relative.with_suffix("").parts).removesuffix(".__init__")
            name = f"{module}:{code.co_qualname}"
            entry = merged.setdefault(
                name,
                {"function": name, "file": str(relative), "line": code.co_firstlineno, "calls": 0},
            )
            entry["calls"] += calls
        return [merged[name] for name in sorted(merged)]
