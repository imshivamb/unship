"""Tombstones end to end: applied as a code change, served by a real server."""

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect
from app.main import create_app
from app.seed import USERS, seed, token_for
from repo_helpers import SHELF_PROJECT, Server, copy_working_tree
from traffic.generate import TrafficGenerator, in_process_sender
from traffic.generate import main as generate_main
from unship.analyze.candidates import evaluate_tombstones, map_usage
from unship.analyze.evidence import load_events
from unship.analyze.static_graph import analyze
from unship.evidence import build_document
from unship.policy import load_policy
from unship.retire.tombstone import PHASE_RULE, TombstoneError, apply_tombstone
from unship.watch.resurrect import explanation, hit_evidence, resurrect

# Asserts the seeded demo state in demo/seeded_cruft.md (see pyproject markers).
pytestmark = pytest.mark.ground_truth

ITEM = "GET /stats/year-in-review"
NOW = datetime(2026, 10, 6, 12, 0, tzinfo=UTC)
AUTH = {"Authorization": f"Bearer {token_for(USERS[1][0])}"}
CANDIDATES = {
    "window": {"start": "2026-10-06T11:00:00+00:00", "end": "2026-10-06T12:00:00+00:00"},
    "items": [
        {
            "verdict": "candidate",
            "kind": "endpoint",
            "symbol": ITEM,
            "phase": "tombstone",
            "evidence": {"handler": "app.routes.stats:year_in_review"},
        },
        {
            "verdict": "candidate",
            "kind": "function",
            "symbol": "app.services.urls:canonical_url",
            "phase": "tombstone",
            "evidence": {},
        },
        {
            "verdict": "candidate",
            "kind": "dependency",
            "symbol": "openpyxl",
            "phase": "remove",
            "evidence": {},
        },
        {
            "verdict": "candidate",
            "kind": "flag",
            "symbol": "search_ranking_v2",
            "phase": "remove",
            "evidence": {},
        },
        {
            "verdict": "candidate",
            "kind": "image",
            "symbol": "Dockerfile",
            "phase": "remove",
            "evidence": {},
        },
    ],
}


def tombstoned_repo(tmp_path: Path, mode: str, item: str = ITEM) -> tuple[Path, dict]:
    repo = copy_working_tree(tmp_path / "repo")
    summary = apply_tombstone(
        repo, CANDIDATES, item, mode, NOW, grace_days=7, project=SHELF_PROJECT
    )
    return repo, summary


def recording_env(tmp_path: Path) -> dict[str, str]:
    return {
        "SHELF_DB": str(tmp_path / "shelf.db"),
        "UNSHIP_RECORDING": "file",
        "UNSHIP_RECORDING_DIR": str(tmp_path / "rec"),
        "UNSHIP_REDACTION_KEY": "k",
        "UNSHIP_SNAPSHOT_REF": "seed:7",
    }


def lines(directory: Path) -> list[dict]:
    (path,) = directory.glob("*.jsonl")
    return [json.loads(line) for line in path.read_text().splitlines()]


def baseline_year_in_review(tmp_path: Path, monkeypatch) -> tuple[int, dict]:
    """The untombstoned app's answer on the same seeded data."""
    db = tmp_path / "baseline.db"
    with connect(db) as conn:
        seed(conn)
    monkeypatch.setenv("SHELF_DB", str(db))
    with TestClient(create_app()) as client:
        response = client.get("/stats/year-in-review?year=2026", headers=AUTH)
    return response.status_code, response.json()


def test_tombstone_is_a_normal_code_change(tmp_path) -> None:
    repo, summary = tombstoned_repo(tmp_path, "observe")
    assert summary["id"] == "ts-get-stats-year-in-review"
    source = (repo / "app/routes/stats.py").read_text()
    assert (
        '@router.get("/stats/year-in-review")\n@tombstoned("ts-get-stats-year-in-review")\n'
        "def year_in_review(" in source
    )
    assert "from unship.runtime import tombstoned\n" in source
    registry = json.loads((repo / ".unship/tombstones.json").read_text())
    assert registry["ts-get-stats-year-in-review"]["mode"] == "observe"
    assert registry["ts-get-stats-year-in-review"]["symbols"] == ["app.routes.stats:year_in_review"]
    lint = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "app"], cwd=repo, capture_output=True, text=True
    )
    assert lint.returncode == 0, lint.stdout
    fmt = subprocess.run(
        [sys.executable, "-m", "ruff", "format", "--check", "app"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    assert fmt.returncode == 0, fmt.stdout


def test_observe_mode_serves_unchanged_and_logs_the_hit(tmp_path, monkeypatch) -> None:
    expected = baseline_year_in_review(tmp_path, monkeypatch)
    repo, _ = tombstoned_repo(tmp_path, "observe")
    server = Server(repo, recording_env(tmp_path))
    server.seed()
    with server:
        status, body = server.get("/stats/year-in-review?year=2026", AUTH)
    assert (status, json.loads(body)) == expected

    events = lines(tmp_path / "rec")
    (hit,) = [e for e in events if e["type"] == "unship.tombstone_hit"]
    (request,) = [
        e
        for e in events
        if e.get("route") == "/stats/year-in-review" and e["type"] == "unship.request"
    ]
    assert (hit["id"], hit["mode"], hit["symbol"]) == (
        "ts-get-stats-year-in-review",
        "observe",
        "app.routes.stats:year_in_review",
    )
    assert (hit["seq"], hit["method"], hit["route"]) == (
        request["seq"],
        "GET",
        "/stats/year-in-review",
    )


def test_block_mode_answers_410_and_logs_the_hit(tmp_path) -> None:
    repo, _ = tombstoned_repo(tmp_path, "block")
    server = Server(repo, recording_env(tmp_path))
    server.seed()
    with server:
        status, body = server.get("/stats/year-in-review?year=2026", AUTH)
        other, _ = server.get("/stats/me", AUTH)
    assert status == 410 and "ts-get-stats-year-in-review" in json.loads(body)["detail"]
    assert other == 200
    hits = [e for e in lines(tmp_path / "rec") if e["type"] == "unship.tombstone_hit"]
    assert [(h["id"], h["mode"]) for h in hits] == [("ts-get-stats-year-in-review", "block")]


def test_only_endpoints_and_functions_are_tombstoned(tmp_path) -> None:
    repo = copy_working_tree(tmp_path / "repo")
    for item in ("openpyxl", "search_ranking_v2", "Dockerfile"):
        with pytest.raises(TombstoneError, match="removed directly"):
            apply_tombstone(repo, CANDIDATES, item, "observe", NOW, 7, SHELF_PROJECT)
    with pytest.raises(TombstoneError, match="not a current candidate"):
        apply_tombstone(repo, CANDIDATES, "GET /users/me", "observe", NOW, 7, SHELF_PROJECT)
    apply_tombstone(
        repo, CANDIDATES, "app.services.urls:canonical_url", "observe", NOW, 7, SHELF_PROJECT
    )
    with pytest.raises(TombstoneError, match="already tombstoned"):
        apply_tombstone(
            repo, CANDIDATES, "app.services.urls:canonical_url", "observe", NOW, 7, SHELF_PROJECT
        )
    assert "removed directly" in PHASE_RULE


def hit_events(ident: str, n: int) -> list[dict]:
    """Real-format request and hit lines for ``n`` calls by one caller."""
    events = []
    for seq in range(1, n + 1):
        ts = f"2026-10-07T09:0{seq}:00.000+00:00"
        events.append(
            {
                "type": "unship.request",
                "instance": "i1",
                "seq": seq,
                "ts": ts,
                "method": "GET",
                "route": "/stats/year-in-review",
                "principal": "ab12cd34" + "0" * 56,
            }
        )
        events.append(
            {
                "type": "unship.tombstone_hit",
                "instance": "i1",
                "seq": seq,
                "ts": ts,
                "id": ident,
                "method": "GET",
                "route": "/stats/year-in-review",
                "mode": "observe",
            }
        )
    return events


def test_resurrect_restores_the_code_and_marks_it_keep(tmp_path) -> None:
    repo, summary = tombstoned_repo(tmp_path, "observe")
    evidence = hit_evidence(hit_events(summary["id"], 3), summary["id"])
    assert (evidence["hits"], evidence["callers"]) == (3, ["ab12cd34"])
    result = resurrect(
        repo, summary["id"], evidence, datetime(2026, 10, 7, 10, tzinfo=UTC), SHELF_PROJECT
    )

    source = (repo / "app/routes/stats.py").read_text()
    assert "tombstoned" not in source
    assert (
        "# unship: keep (resurrected 2026-10-07: 3 hits after tombstoning on "
        '2026-10-06)\n@router.get("/stats/year-in-review")\ndef year_in_review('
    ) in source
    assert json.loads((repo / ".unship/tombstones.json").read_text()) == {}
    assert analyze(repo, SHELF_PROJECT).functions["app.routes.stats:year_in_review"].keep_marker
    lint = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "app"], cwd=repo, capture_output=True, text=True
    )
    assert lint.returncode == 0, lint.stdout

    text = explanation(result)
    assert "called it 3 times" in text and "first call was at 2026-10-07T09:01" in text
    assert "never proposed again" in text


GRACE = timedelta(days=7)
SINCE = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
REGISTRY = {
    "ts-x": {
        "item": ITEM,
        "kind": "endpoint",
        "symbols": ["app.routes.stats:year_in_review"],
        "mode": "observe",
        "since": SINCE.isoformat(),
    }
}


def run_events(start: datetime, end: datetime, *, stop: bool, instance: str = "r") -> list[dict]:
    """A recorder run in the real line format, with hourly calls intervals."""
    out = [
        {
            "type": "unship.start",
            "instance": instance,
            "ts": start.isoformat(),
            "started_at": start.isoformat(),
            "flush_seconds": 30,
        }
    ]
    moment = start
    while moment < end:
        nxt = min(moment + timedelta(hours=1), end)
        out.append(
            {
                "type": "unship.calls",
                "instance": instance,
                "ts": nxt.isoformat(),
                "interval_start": moment.isoformat(),
                "interval_end": nxt.isoformat(),
                "counts": [],
            }
        )
        moment = nxt
    if stop:
        out.append({"type": "unship.stop", "instance": instance, "ts": end.isoformat()})
    return out


def hit_at(moment: datetime) -> dict:
    return {
        "type": "unship.tombstone_hit",
        "instance": "r",
        "ts": moment.isoformat(),
        "id": "ts-x",
        "seq": 1,
        "method": "GET",
        "route": "/stats/year-in-review",
    }


@pytest.mark.parametrize(
    ("events", "days_after", "decision", "detail"),
    [
        # a hit at any time after tombstoning means resurrect, even inside grace
        (
            run_events(SINCE, SINCE + timedelta(days=2), stop=True)
            + [hit_at(SINCE + timedelta(days=1))],
            2,
            "resurrect",
            "1 hits since",
        ),
        # no hits yet, grace not over
        (
            run_events(SINCE, SINCE + timedelta(days=3), stop=True),
            3,
            "waiting",
            "grace period ends 2026-10-08",
        ),
        # no hits through a gap-free grace period: hard delete
        (
            run_events(SINCE, SINCE + timedelta(days=8), stop=True),
            8,
            "hard-delete",
            "full recorder coverage",
        ),
        # a crashed run leaves a gap: keep waiting
        (
            run_events(SINCE, SINCE + timedelta(days=2), stop=False)
            + run_events(
                SINCE + timedelta(days=4), SINCE + timedelta(days=9), stop=True, instance="s"
            ),
            9,
            "waiting",
            "telemetry gap during grace: 2026-10-03",
        ),
        # the gap is still unresolved more than 2x grace after grace ended: escalate
        (
            run_events(SINCE, SINCE + timedelta(days=2), stop=False)
            + run_events(
                SINCE + timedelta(days=4), SINCE + timedelta(days=22), stop=True, instance="s"
            ),
            22,
            "escalate",
            "for more than twice the grace period (14d)",
        ),
    ],
)
def test_grace_window_decisions(events, days_after, decision, detail) -> None:
    (result,) = evaluate_tombstones(REGISTRY, events, GRACE, SINCE + timedelta(days=days_after))
    assert result["decision"] == decision
    assert detail in result["detail"]
    assert result["grace_ends"] == "2026-10-08T12:00:00+00:00"


def test_year_in_review_tombstoned_hit_in_rare_mode_then_resurrected(tmp_path) -> None:
    repo = copy_working_tree(tmp_path / "repo")
    policy = load_policy(repo / ".unship/policy.yml").with_windows(recency=timedelta(0))

    # 1. Normal traffic: year-in-review is a candidate.
    first = tmp_path / "rec1"
    with pytest.MonkeyPatch.context() as mp:
        for key, value in {**recording_env(tmp_path), "UNSHIP_RECORDING_DIR": str(first)}.items():
            mp.setenv(key, value)
        mp.delenv("SHELF_SEED_KEY", raising=False)
        with connect(tmp_path / "shelf.db") as conn:
            seed(conn)
        client = TestClient(create_app())
        generator = TrafficGenerator(in_process_sender(client), seed=42)
        with client:
            generator.run(1500)
    events = load_events(first)
    start = datetime.fromisoformat(events[0]["started_at"])
    stop = datetime.fromisoformat(events[-1]["ts"])
    window = policy.with_windows(observation=timedelta(seconds=int((stop - start).total_seconds())))
    before = map_usage(repo, events, window, stop)
    assert ITEM in {c["symbol"] for c in before["candidates"]}

    # 2. Tombstone it as a code change, then serve the tombstoned tree.
    document = build_document(before)
    summary = apply_tombstone(repo, document, ITEM, "observe", datetime.now(UTC), 7, SHELF_PROJECT)
    second = tmp_path / "rec2"
    server = Server(
        repo,
        {
            **recording_env(tmp_path),
            "UNSHIP_RECORDING_DIR": str(second),
            "SHELF_DB": str(tmp_path / "served.db"),
        },
    )
    server.seed()
    with server:
        assert generate_main(["--base-url", server.url, "--mode", "rare", "--requests", "150"]) == 0

    # 3. The mapper sees the hits: resurrect, and never re-proposes the endpoint.
    all_events = load_events(first) + load_events(second)
    now = datetime.fromisoformat(all_events[-1]["ts"])
    after = map_usage(repo, all_events, window, now)
    (tombstone,) = after["tombstones"]
    assert (tombstone["id"], tombstone["decision"]) == (summary["id"], "resurrect")
    assert tombstone["hits"] >= 1
    assert ITEM not in {c["symbol"] for c in after["candidates"]}

    # 4. Resurrect: keep marker, explanation with the evidence.
    evidence = hit_evidence(all_events, summary["id"])
    assert evidence["routes"] == ["GET /stats/year-in-review"]
    result = resurrect(repo, summary["id"], evidence, now, SHELF_PROJECT)
    assert f"called it {evidence['hits']} times" in explanation(result)

    # 5. Next mapping run: protected by the keep marker, no tombstone left.
    final = map_usage(repo, events, window, stop)
    skipped = {(s["kind"], s["symbol"]): s["reason"] for s in final["skipped"]}
    assert skipped[("endpoint", ITEM)] == "protected-keep-marker"
    assert final["tombstones"] == []
