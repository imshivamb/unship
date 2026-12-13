"""Traffic generator, end to end against the real app with recording on."""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect
from app.main import create_app
from app.seed import seed
from tests.test_seeded_cruft import CASES
from traffic.generate import (
    LIVE_ROUTES,
    RARE_ROUTES,
    TrafficGenerator,
    in_process_sender,
    main,
)

# Asserts the seeded demo state in demo/seeded_cruft.md (see pyproject markers).
pytestmark = pytest.mark.ground_truth

ENDPOINT_ROWS = [c for c in CASES if c["kind"] == "endpoint"]
EXCLUDED = {tuple(c["symbol"].split(" ", 1)) for c in ENDPOINT_ROWS}
RARE_TRUTH = {
    tuple(c["symbol"].split(" ", 1))
    for c in ENDPOINT_ROWS
    if c["expected"] == "candidate-live-in-reality"
}


def all_operations() -> set[tuple[str, str]]:
    paths = create_app().openapi()["paths"]
    return {(method.upper(), path) for path, ops in paths.items() for method in ops}


def test_allowlist_matches_ground_truth() -> None:
    assert not LIVE_ROUTES & EXCLUDED
    assert all_operations() - EXCLUDED == LIVE_ROUTES
    assert RARE_ROUTES == RARE_TRUTH


@pytest.fixture
def seeded(db_path) -> Path:
    with connect(db_path) as conn:
        seed(conn)
    return db_path


@pytest.fixture
def recorded_run(seeded, tmp_path, monkeypatch):
    """Run the generator in-process with recording on; return (generator, recording lines)."""

    def run(mode: str, requests: int, seed_value: int = 42):
        directory = tmp_path / f"rec-{mode}"
        monkeypatch.setenv("UNSHIP_RECORDING", "file")
        monkeypatch.setenv("UNSHIP_RECORDING_DIR", str(directory))
        monkeypatch.setenv("UNSHIP_REDACTION_KEY", "k")
        client = TestClient(create_app())
        generator = TrafficGenerator(in_process_sender(client), mode=mode, seed=seed_value)
        with client:  # counting starts here, after the generator derived its tokens
            generator.run(requests)
        (path,) = directory.glob("*.jsonl")
        return generator, [json.loads(line) for line in path.read_text().splitlines()]

    return run


def candidate_functions() -> list[str]:
    rows = [c for c in CASES if c["kind"] == "function" and c["expected"] == "candidate"]
    return [c["symbol"].removesuffix("*") for c in rows]


def test_normal_mode_covers_every_live_route_and_nothing_else(recorded_run) -> None:
    generator, lines = recorded_run("normal", 600)
    requests = [line for line in lines if line["type"] == "unship.request"]
    assert len(requests) == len(generator.sent) == 600

    hit = {(r["method"], r["route"]) for r in requests}
    assert hit == LIVE_ROUTES

    statuses = Counter((r["method"], r["route"], r["response"]["status"]) for r in requests)
    unexpected = {
        key: n
        for key, n in statuses.items()
        if key[2] >= 400 and key != ("GET", "/items/{item_id}", 404)
    }
    assert unexpected == {}
    assert statuses[("GET", "/items/{item_id}", 404)] > 0

    called: set[str] = set()
    for line in lines:
        if line["type"] == "unship.calls":
            called |= {entry["function"] for entry in line["counts"]}
    for candidate in candidate_functions():
        assert not any(name.startswith(candidate) for name in called), candidate
    assert not any(name.startswith("app.seed:") for name in called)


def test_rare_mode_adds_only_the_rare_route(recorded_run) -> None:
    _, lines = recorded_run("rare", 300)
    requests = [line for line in lines if line["type"] == "unship.request"]
    rare = [r for r in requests if (r["method"], r["route"]) in RARE_ROUTES]
    assert rare and all(r["response"]["status"] == 200 for r in rare)
    hit = {(r["method"], r["route"]) for r in requests}
    assert hit - LIVE_ROUTES == RARE_ROUTES


def test_rare_mode_guarantees_a_rare_hit_even_in_short_runs(seeded) -> None:
    with TestClient(create_app()) as client:
        sent = TrafficGenerator(in_process_sender(client), mode="rare", seed=1).run(5)
    assert (sent[-1].method, sent[-1].route) == ("GET", "/stats/year-in-review")


def sequence(db_path: Path, seed_value: int, requests: int = 300) -> list[tuple]:
    db_path.unlink(missing_ok=True)
    with connect(db_path) as conn:
        seed(conn)
    with TestClient(create_app()) as client:
        sent = TrafficGenerator(in_process_sender(client), seed=seed_value).run(requests)
    return [(s.method, s.path, s.status) for s in sent]


def test_same_seed_same_traffic(db_path) -> None:
    first = sequence(db_path, 7)
    assert sequence(db_path, 7) == first
    assert sequence(db_path, 8) != first


def test_refuses_routes_outside_the_allowlist(seeded) -> None:
    with TestClient(create_app()) as client:
        generator = TrafficGenerator(in_process_sender(client))
        with pytest.raises(ValueError, match="allowlist"):
            generator.call("GET", "/stats/year-in-review")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_cli_against_a_real_server(seeded, capsys) -> None:
    port = free_port()
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
        cwd=Path(__file__).resolve().parents[2],  # the Shelf root, so ``app`` imports
        env={**os.environ, "SHELF_DB": str(seeded)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f"{base}/healthz", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        assert main(["--base-url", base, "--requests", "80", "--mode", "rare"]) == 0
    finally:
        server.terminate()
        server.wait(timeout=10)
    summary = json.loads(capsys.readouterr().out)
    assert summary["requests"] == 80
    assert summary["by_route"]["GET /stats/year-in-review"] >= 1
    assert set(summary["by_status"]) <= {"200", "201", "204", "404"}
