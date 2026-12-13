"""Window coverage and the clean-stop gap rule, on recordings in the real line format."""

from datetime import UTC, datetime, timedelta

import pytest

from unship.analyze.evidence import build_evidence

T0 = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)


def at(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat(timespec="milliseconds")


def run(instance: str, start: float, end: float, *, stop: bool, requests=(), calls=()) -> list:
    """Lines for one instance: start, minute-long calls intervals, requests, maybe stop."""
    lines = [
        {
            "type": "unship.start",
            "instance": instance,
            "ts": at(start),
            "started_at": at(start),
            "flush_seconds": 60,
        }
    ]
    minute = start
    while minute < end:
        nxt = min(minute + 1, end)
        counts = [{"function": f, "calls": 1} for f, m in calls if minute <= m < nxt]
        lines.append(
            {
                "type": "unship.calls",
                "instance": instance,
                "ts": at(nxt),
                "interval_start": at(minute),
                "interval_end": at(nxt),
                "counts": counts,
            }
        )
        minute = nxt
    for m, route in requests:
        lines.append(
            {
                "type": "unship.request",
                "instance": instance,
                "ts": at(m),
                "method": "GET",
                "route": route,
            }
        )
    if stop:
        lines.append({"type": "unship.stop", "instance": instance, "ts": at(end)})
    return lines


@pytest.mark.parametrize(
    ("events", "window", "gaps"),
    [
        # clean stop at 10, idle, restart at 20: the idle stretch is "no traffic", not a gap
        (run("a", 0, 10, stop=True) + run("b", 20, 30, stop=True), (0, 30), []),
        # crash at 10 (no stop marker): gap until the next start
        (run("a", 0, 10, stop=False) + run("b", 20, 30, stop=True), (0, 30), [(10, 20)]),
        # window opens before any recorder ran
        (run("a", 5, 30, stop=True), (0, 30), [(0, 5)]),
        # a run that started before the window and stopped cleanly covers the idle tail
        (run("a", -10, 12, stop=True), (0, 30), []),
        # crashed run with nothing after it: gap to the window end
        (run("a", 0, 12, stop=False), (0, 30), [(12, 30)]),
        # still running: last flush is within two flush periods of the window end
        (run("a", 0, 29.5, stop=False), (0, 30), []),
        # overlapping instances: the crashed one ends inside the clean one, no gap
        (run("a", 0, 10, stop=False) + run("b", 5, 30, stop=True), (0, 30), []),
    ],
)
def test_gap_rule(events, window, gaps) -> None:
    evidence = build_evidence(
        events, T0 + timedelta(minutes=window[0]), T0 + timedelta(minutes=window[1])
    )
    assert [(g.start, g.end) for g in evidence.gaps] == [
        (T0 + timedelta(minutes=a), T0 + timedelta(minutes=b)) for a, b in gaps
    ]


def test_counts_only_inside_the_window() -> None:
    events = run(
        "a",
        0,
        30,
        stop=True,
        requests=[(1, "/x"), (15, "/x"), (25, "/y")],
        calls=[("m:f", 1.5), ("m:g", 15.5), ("m:f", 25.5)],
    )
    evidence = build_evidence(events, T0 + timedelta(minutes=10), T0 + timedelta(minutes=20))
    assert evidence.requests == {("GET", "/x"): 1}
    assert evidence.calls == {"m:g": 1}
    assert evidence.total_requests == 1
