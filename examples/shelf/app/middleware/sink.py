"""Where recording lines go: one JSONL file per instance, or JSON lines on stdout.

Both sinks write the same line format, so local files and Cloud Logging entries can be
read by the same code.
"""

import json
import os
import sys
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, TextIO

LINE_VERSION = 1


class Sink(Protocol):
    def write(self, line: str) -> None: ...
    def close(self) -> None: ...


class FileSink:
    """Appends lines to ``<directory>/<instance>.jsonl``."""

    def __init__(self, directory: Path, instance: str) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / f"{instance}.jsonl"
        self._file = self.path.open("a", encoding="utf-8")

    def write(self, line: str) -> None:
        self._file.write(line + "\n")
        self._file.flush()

    def close(self) -> None:
        self._file.close()


class StdoutSink:
    """Prints lines to stdout, where Cloud Run forwards them to Cloud Logging."""

    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream = stream

    def write(self, line: str) -> None:
        stream = self._stream or sys.stdout
        stream.write(line + "\n")
        stream.flush()

    def close(self) -> None:
        pass


@dataclass(frozen=True)
class RecordingConfig:
    """Recording settings, read from the environment."""

    sink: str
    directory: Path
    redaction_key: bytes
    flush_seconds: float
    snapshot: dict[str, str] | None = None  # the database state this run started from

    @classmethod
    def from_env(cls) -> "RecordingConfig | None":
        """``None`` when ``SHELF_RECORDING`` is unset; otherwise a validated config."""
        sink = os.environ.get("SHELF_RECORDING", "").strip().lower()
        if not sink:
            return None
        if sink not in ("file", "stdout"):
            raise RuntimeError(f"SHELF_RECORDING must be 'file' or 'stdout', not {sink!r}")
        key = os.environ.get("SHELF_REDACTION_KEY", "")
        if not key:
            raise RuntimeError("SHELF_REDACTION_KEY is required when recording is on")
        snapshot = None
        if ref := os.environ.get("SHELF_SNAPSHOT_REF", "").strip():
            scope = os.environ.get("SHELF_SNAPSHOT_SCOPE", "instance").strip()
            if scope not in ("instance", "shared"):
                raise RuntimeError(
                    f"SHELF_SNAPSHOT_SCOPE must be instance or shared, not {scope!r}"
                )
            snapshot = {"ref": ref, "scope": scope}
        return cls(
            sink=sink,
            directory=Path(os.environ.get("SHELF_RECORDING_DIR", "recordings")),
            redaction_key=key.encode(),
            flush_seconds=float(os.environ.get("SHELF_RECORDING_FLUSH_SECONDS", "30")),
            snapshot=snapshot,
        )


class EventLog:
    """Stamps each event with type, instance id and time, and writes it to the sink."""

    def __init__(self, sink: Sink, instance: str) -> None:
        self.sink = sink
        self.instance = instance
        self._lock = threading.Lock()

    @classmethod
    def open(cls, config: RecordingConfig) -> "EventLog":
        """Start a log for a new instance with a fresh instance id."""
        instance = uuid.uuid4().hex[:12]
        if config.sink == "file":
            return cls(FileSink(config.directory, instance), instance)
        return cls(StdoutSink(), instance)

    def emit(self, event_type: str, **fields: Any) -> None:
        """Write one ``unship.<event_type>`` line."""
        line = {
            "v": LINE_VERSION,
            "type": f"unship.{event_type}",
            "instance": self.instance,
            "ts": now_iso(),
            **fields,
        }
        text = json.dumps(line, separators=(",", ":"), sort_keys=False, default=str)
        with self._lock:
            self.sink.write(text)

    def close(self) -> None:
        self.sink.close()


def now_iso() -> str:
    """Current UTC time with milliseconds."""
    return datetime.now(UTC).isoformat(timespec="milliseconds")
