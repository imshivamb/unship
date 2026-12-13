"""Usage evidence from recordings: window coverage, request counts and call counts.

Gap rule: a stretch of the window with no running instance counts as "no traffic" only
when the run before it ended with a clean ``unship.stop`` marker. A run without a stop
marker ends at its last ``interval_end``; from there until the next run starts is a
telemetry gap. A run that has not stopped and flushed within two flush periods of the
window's end is still running and covers the window to its end.
"""

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Run:
    instance: str
    started_at: datetime
    ended_at: datetime
    clean: bool
    still_running: bool


@dataclass(frozen=True)
class Gap:
    start: datetime
    end: datetime
    reason: str


@dataclass
class Evidence:
    window_start: datetime
    window_end: datetime
    runs: list[Run]
    gaps: list[Gap]
    requests: Counter = field(default_factory=Counter)  # (method, route) -> count
    calls: Counter = field(default_factory=Counter)  # "module:qualname" -> count
    unrouted_requests: int = 0

    @property
    def total_requests(self) -> int:
        return sum(self.requests.values()) + self.unrouted_requests


def load_events(directory: Path) -> list[dict[str, Any]]:
    """All ``unship.*`` lines from the ``*.jsonl`` files directly in ``directory``."""
    events = []
    for path in sorted(directory.glob("*.jsonl")):
        for line in path.read_text().splitlines():
            if line.strip():
                event = json.loads(line)
                if str(event.get("type", "")).startswith("unship."):
                    events.append(event)
    return events


def build_evidence(
    events: list[dict[str, Any]], window_start: datetime, window_end: datetime
) -> Evidence:
    """Coverage, gaps and counts for the window ``[window_start, window_end]``."""
    runs = _runs(events, window_end)
    evidence = Evidence(window_start, window_end, runs, _gaps(runs, window_start, window_end))
    for event in events:
        if event["type"] == "unship.request":
            if window_start <= _ts(event["ts"]) <= window_end:
                if event.get("route"):
                    evidence.requests[(event["method"], event["route"])] += 1
                else:
                    evidence.unrouted_requests += 1
        elif event["type"] == "unship.calls":
            start, end = _ts(event["interval_start"]), _ts(event["interval_end"])
            if start <= window_end and end >= window_start:
                for entry in event["counts"]:
                    evidence.calls[entry["function"]] += entry["calls"]
    return evidence


def _runs(events: list[dict[str, Any]], now: datetime) -> list[Run]:
    by_instance: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        by_instance.setdefault(event["instance"], []).append(event)
    runs = []
    for instance, lines in by_instance.items():
        starts = [e for e in lines if e["type"] == "unship.start"]
        if not starts:
            continue  # lines without a start marker cannot prove coverage
        start = starts[0]
        started = _ts(start["started_at"])
        stops = [e for e in lines if e["type"] == "unship.stop"]
        if stops:
            runs.append(Run(instance, started, _ts(stops[-1]["ts"]), True, False))
            continue
        ends = [_ts(e["interval_end"]) for e in lines if e["type"] == "unship.calls"]
        last = max(ends, default=started)
        alive = (now - last).total_seconds() <= 2 * float(start["flush_seconds"])
        runs.append(Run(instance, started, now if alive else last, False, alive))
    return sorted(runs, key=lambda r: (r.started_at, r.instance))


def _gaps(runs: list[Run], window_start: datetime, window_end: datetime) -> list[Gap]:
    # Merge overlapping runs into blocks; a block ends cleanly if the run that ends it does.
    blocks: list[list[Any]] = []  # [start, end, clean]
    for run in runs:
        clean = run.clean or run.still_running
        if blocks and run.started_at <= blocks[-1][1]:
            if run.ended_at >= blocks[-1][1]:
                blocks[-1][1], blocks[-1][2] = run.ended_at, clean
        else:
            blocks.append([run.started_at, run.ended_at, clean])

    gaps: list[Gap] = []
    cursor = window_start
    previous: list[Any] | None = None
    for block in blocks:
        start, end, _ = block
        if end <= window_start:
            previous = block
            continue
        if start >= window_end:
            break
        if start > cursor:
            _check_idle(gaps, previous, cursor, start)
        cursor = max(cursor, end)
        previous = block
        if cursor >= window_end:
            break
    if cursor < window_end:
        _check_idle(gaps, previous, cursor, window_end)
    return gaps


def _check_idle(gaps: list[Gap], previous: list[Any] | None, start: datetime, end: datetime):
    if previous is None:
        gaps.append(Gap(start, end, "no recorder ran before this stretch"))
    elif not previous[2]:
        gaps.append(Gap(start, end, "the previous run ended without a stop marker"))


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value)
