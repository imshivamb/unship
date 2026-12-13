"""The usage mapper end to end: real recorded traffic against the real app and policy,
checked against the ground truth in demo/seeded_cruft.md."""

import dataclasses
import hmac
import json
import subprocess
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import jsonschema
import pytest
from fastapi.testclient import TestClient

from app.db import connect
from app.main import create_app
from app.seed import seed
from repo_helpers import SHELF, SHELF_PROJECT
from tests.test_seeded_cruft import CASES
from traffic.generate import TrafficGenerator, in_process_sender
from unship.analyze.candidates import main, map_usage, render_report
from unship.analyze.evidence import load_events
from unship.analyze.static_graph import analyze
from unship.evidence import SCHEMA_FILE, find, items_with
from unship.policy import load_policy
from unship.report.forge import sign

# Asserts the seeded demo state in demo/seeded_cruft.md (see pyproject markers).
pytestmark = pytest.mark.ground_truth

CANDIDATE_VALUES = {"candidate", "candidate-live-in-reality"}


@pytest.fixture(scope="module")
def recording(tmp_path_factory):
    """1,500 normal-mode requests through the real app with recording on."""
    tmp = tmp_path_factory.mktemp("usage")
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv("SHELF_SEED_KEY", raising=False)
        mp.setenv("SHELF_DB", str(tmp / "shelf.db"))
        mp.setenv("UNSHIP_RECORDING", "file")
        mp.setenv("UNSHIP_RECORDING_DIR", str(tmp / "rec"))
        mp.setenv("UNSHIP_REDACTION_KEY", "k")
        with connect(tmp / "shelf.db") as conn:
            seed(conn)
        client = TestClient(create_app())
        generator = TrafficGenerator(in_process_sender(client), seed=42)
        with client:
            generator.run(1500)
    events = load_events(tmp / "rec")
    start = datetime.fromisoformat(events[0]["started_at"])
    stop = datetime.fromisoformat(events[-1]["ts"])
    return tmp / "rec", events, start, stop


def policy_for(recording, **windows):
    _, _, start, stop = recording
    observation = timedelta(seconds=int((stop - start).total_seconds()))
    base = load_policy(SHELF / ".unship/policy.yml")
    return base.with_windows(**{"observation": observation, "recency": timedelta(0), **windows})


def run(recording, open_refs=(), **windows):
    _, events, _, stop = recording
    return map_usage(SHELF, events, policy_for(recording, **windows), stop, list(open_refs))


@pytest.fixture(scope="module")
def result(recording):
    return run(recording)


def flatten(result) -> set[tuple[str, str]]:
    out = set()
    for c in result["candidates"]:
        out.add((c["kind"], c["symbol"]))
        out |= {("function", inc) for inc in c["includes"]}
    return out


def test_candidates_are_exactly_the_seeded_cruft(result) -> None:
    assert result["status"] == "ok", result["problems"]
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=SHELF, capture_output=True, text=True)
    assert result["commit"] == head.stdout.strip()
    truth = {(c["kind"], c["symbol"]) for c in CASES if c["expected"] in CANDIDATE_VALUES}
    assert flatten(result) == truth


def test_escalations_are_exactly_the_seeded_error_paths(result) -> None:
    truth = {c["symbol"] for c in CASES if c["expected"] == "escalate"}
    assert {e["symbol"] for e in result["escalated"]} == truth
    (escalated,) = result["escalated"]
    assert escalated["reason"] == "never-ran-live-referenced"
    assert "app.routes.export:csv_cell" in escalated["detail"]


def test_every_protected_case_is_skipped_for_the_right_reason(result) -> None:
    skipped = {(s["kind"], s["symbol"]): s for s in result["skipped"]}
    functions = analyze(SHELF, SHELF_PROJECT).functions
    for case in CASES:
        if not case["expected"].startswith("protected-"):
            continue
        symbol = case["symbol"]
        if symbol.endswith(":*") and ("function", symbol) not in skipped:
            module = symbol[:-2]  # skipped function by function, with different details
            keys = [("function", s) for s, f in functions.items() if f.module == module]
        else:
            keys = [(case["kind"], symbol)]
        for kind, name in keys:
            module_key = ("function", f"{name.split(':')[0]}:*")
            entry = skipped.get((kind, name)) or (kind == "function" and skipped.get(module_key))
            assert entry, (kind, name)
            assert entry["reason"] == case["expected"], (kind, name)
            assert entry["detail"], (kind, name)
    harness = skipped[("function", "app.replay_app:*")]  # one entry for a whole module
    assert harness["reason"] == "protected-policy"
    assert not any(s.startswith("app.replay_app:") and not s.endswith(":*") for _, s in skipped)
    billing = skipped[("endpoint", "POST /webhooks/payments")]
    assert billing["detail"] == "app/routes/billing.py: payments and the payment provider webhook"


def test_evidence_details(result) -> None:
    by_symbol = {c["symbol"]: c for c in result["candidates"]}
    flag = by_symbol["search_ranking_v2"]
    assert any("flips app.routes.search:search" in w for w in flag["warnings"])
    assert flag["includes"] == ["app.services.ranking:rank_by_recency"]
    xlsx = by_symbol["GET /collections/{collection_id}/export.xlsx"]
    assert xlsx["includes"] == ["app.services.spreadsheets:build_workbook"]
    assert xlsx["test_refs"] == ["tests/app/test_export.py"]  # not the automation's tests
    assert by_symbol["app.services.urls:canonical_url"]["test_refs"] == ["tests/app/test_items.py"]
    assert by_symbol["openpyxl"]["evidence"]["used_only_by"] == [
        "app.services.spreadsheets:build_workbook"
    ]
    assert all(c["confidence"] in ("high", "medium") for c in result["candidates"])
    phases = {c["kind"]: c["phase"] for c in result["candidates"]}
    assert phases == {
        "endpoint": "tombstone",
        "function": "tombstone",
        "flag": "remove",
        "dependency": "remove",
        "image": "remove",
    }
    assert result["tombstones"] == []
    report = render_report(result)
    assert "Phases: Endpoints and helper functions are tombstoned first; dependencies" in report
    for c in result["candidates"]:
        assert f"`{c['symbol']}`" in report


def test_too_little_traffic_or_a_gap_means_no_candidates(recording) -> None:
    _, events, _, stop = recording
    policy = dataclasses.replace(policy_for(recording), min_requests=10_000)
    thin = map_usage(SHELF, events, policy, stop)
    assert thin["status"] == "insufficient_evidence" and thin["candidates"] == []
    assert "too little traffic" in thin["problems"][0]

    gap = run(recording, observation=timedelta(days=1))  # window opens before any recorder
    assert gap["status"] == "insufficient_evidence" and gap["candidates"] == []
    assert gap["evidence"]["gaps"][0]["reason"] == "no recorder ran before this stretch"


def test_open_issues_and_recent_changes_protect_code(recording) -> None:
    refs = [
        {"ref": "#31", "title": "Bring back canonical_url for dedupe", "body": ""},
        {"ref": "!7", "title": "Digest emails", "body": "Uses /stats/digest-preview"},
    ]
    result = run(recording, open_refs=refs)
    skipped = {s["symbol"]: s for s in result["skipped"] if s["reason"] == "protected-future-use"}
    assert set(skipped) == {"app.services.urls:canonical_url", "GET /stats/digest-preview"}
    assert skipped["GET /stats/digest-preview"]["detail"].startswith("mentioned in open !7")

    recent = run(recording, recency=timedelta(days=3650))  # everything here is younger
    assert {c["kind"] for c in recent["candidates"]} == {"image"}
    assert any(s["reason"] == "protected-recent" for s in recent["skipped"])


def test_cli_outputs_are_deterministic(recording, tmp_path, capsys) -> None:
    rec_dir, _, start, stop = recording
    seconds = int((stop - start).total_seconds())
    args = [
        "--recordings",
        str(rec_dir),
        "--repo",
        str(SHELF),
        "--now",
        stop.isoformat(),
        "--observation",
        f"{seconds}s",
        "--recency",
        "0m",
    ]
    main([*args, "--out", str(tmp_path / "a")])
    main([*args, "--out", str(tmp_path / "b")])
    for name in ("evidence.json", "usage-report.md"):
        assert (tmp_path / "a" / name).read_text() == (tmp_path / "b" / name).read_text()
    data = json.loads((tmp_path / "a" / "evidence.json").read_text())
    jsonschema.validate(data, json.loads(SCHEMA_FILE.read_text()))
    assert data["status"] == "ok" and data["windows"]["recency"] == "0s"
    truth = {(c["kind"], c["symbol"]) for c in CASES if c["expected"] in CANDIDATE_VALUES}
    proposed = {(i["kind"], i["symbol"]) for i in items_with(data, "candidate")}
    included = {("function", s) for i in items_with(data, "candidate") for s in i["includes"]}
    assert proposed | included == truth
    # Live code is in the document with the usage that keeps it, so a lookup can say why.
    assert find(data, "GET /collections")["verdict"] == "alive"
    assert find(data, "app.services.pocket:parse_pocket_export")["verdict"] == "candidate"
    assert find(data, "POST /webhooks/payments")["reason"] == "protected-policy"
    assert "candidates" in capsys.readouterr().out


def test_scan_reports_signed_evidence_to_forge(recording, tmp_path, monkeypatch, capsys) -> None:
    """The forge Reporter sends exactly evidence.json, signed with the shared secret; a
    refusal makes the scan fail without losing the local outputs."""
    received = []

    class WebTrigger(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            stamp = self.headers["X-Unship-Timestamp"]
            good = hmac.compare_digest(
                self.headers["X-Unship-Signature"], sign("s3cret", stamp, body)
            )
            received.append(json.loads(body))
            self.send_response(204 if good else 401)
            self.end_headers()

        def log_message(self, *args) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), WebTrigger)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    rec_dir, _, start, stop = recording
    args = [
        "--recordings", str(rec_dir),
        "--repo", str(SHELF),
        "--now", stop.isoformat(),
        "--observation", f"{int((stop - start).total_seconds())}s",
        "--recency", "0m",
        "--report", "forge",
    ]  # fmt: skip
    monkeypatch.setenv("UNSHIP_FORGE_URL", f"http://127.0.0.1:{server.server_port}/")
    try:
        monkeypatch.setenv("UNSHIP_FORGE_SECRET", "s3cret")
        assert main([*args, "--out", str(tmp_path / "ok")]) == 0
        assert received[0] == json.loads((tmp_path / "ok" / "evidence.json").read_text())
        monkeypatch.setenv("UNSHIP_FORGE_SECRET", "wrong")
        assert main([*args, "--out", str(tmp_path / "bad")]) == 1
        assert "Forge refused the document: HTTP 401" in capsys.readouterr().err
        assert (tmp_path / "bad" / "evidence.json").exists()
    finally:
        server.shutdown()
