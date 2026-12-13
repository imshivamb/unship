"""Recording, end to end: drive the real app and read back what was recorded."""

import hashlib
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from unship.collect.recorder import Redactor

from app.auth import hash_token
from app.main import create_app
from app.routes import search as search_routes

KEY = "test-redaction-key"


@pytest.fixture
def recording_env(db_path, tmp_path, monkeypatch) -> Callable[[str], Path]:
    """Turn recording on with the given sink; returns the recordings directory."""

    def enable(sink: str = "file") -> Path:
        directory = tmp_path / "recordings"
        monkeypatch.setenv("UNSHIP_RECORDING", sink)
        monkeypatch.setenv("UNSHIP_RECORDING_DIR", str(directory))
        monkeypatch.setenv("UNSHIP_REDACTION_KEY", KEY)
        monkeypatch.setenv("UNSHIP_SNAPSHOT_REF", "seed:7")
        return directory

    return enable


def read_lines(directory: Path) -> list[dict]:
    (path,) = directory.glob("*.jsonl")
    return [json.loads(line) for line in path.read_text().splitlines()]


def run_session(client: TestClient) -> dict:
    """A realistic session; returns the secrets and bodies the recording must handle."""
    signup = client.post("/users", json={"email": "Rec@Example.com", "name": "Rec"})
    token = signup.json()["token"]
    auth = {"Authorization": f"Bearer {token}"}
    cid = client.post("/collections", json={"name": "C"}, headers=auth).json()["id"]
    item = client.post(
        f"/collections/{cid}/items", json={"url": "https://a.com/x", "title": "Kafka"}, headers=auth
    ).json()
    search = client.get("/search?q=kafka&limit=5", headers=auth)
    share = client.post(f"/collections/{cid}/share", headers=auth).json()["token"]
    shared = client.get(f"/shared/{share}")
    client.delete(f"/items/{item['id']}", headers=auth)
    client.get("/no-such-route")
    return {"token": token, "share": share, "search": search, "shared": shared}


def test_file_recording_of_a_session(recording_env, db) -> None:
    directory = recording_env("file")
    with TestClient(create_app()) as client:
        session = run_session(client)
    lines = read_lines(directory)
    raw = "\n".join((directory / f"{lines[0]['instance']}.jsonl").read_text().splitlines())

    # Markers bracket the session; every line belongs to one instance.
    assert lines[0]["type"] == "unship.start" and lines[-1]["type"] == "unship.stop"
    assert lines[0]["snapshot"] == {"ref": "seed:7", "scope": "instance"}
    assert {line["instance"] for line in lines} == {lines[0]["instance"]}
    requests = [line for line in lines if line["type"] == "unship.request"]
    assert lines[-1]["requests"] == len(requests) == 8
    assert [r["seq"] for r in requests] == list(range(1, 9))
    assert [(r["method"], r["route"], r["response"]["status"]) for r in requests] == [
        ("POST", "/users", 201),
        ("POST", "/collections", 201),
        ("POST", "/collections/{collection_id}/items", 201),
        ("GET", "/search", 200),
        ("POST", "/collections/{collection_id}/share", 201),
        ("GET", "/shared/{token}", 200),
        ("DELETE", "/items/{item_id}", 204),
        ("GET", None, 404),
    ]

    # Responses: status plus a hash of the exact body sent.
    search, shared = requests[3], requests[5]
    assert search["response"]["sha256"] == hashlib.sha256(session["search"].content).hexdigest()
    assert search["query"] == "q=kafka&limit=5"

    # Secrets: no raw token, share token or email anywhere; hashes and pseudonyms instead.
    for secret in (session["token"], session["share"], "Rec@Example.com", "rec@example.com"):
        assert secret not in raw
    assert requests[0]["body"]["email"] == Redactor(KEY.encode()).pseudonym("rec@example.com")
    assert requests[0]["principal"] is None
    stored = db.execute("SELECT token_hash FROM users").fetchone()["token_hash"]
    assert {r["principal"] for r in requests[1:5]} == {stored}
    share_hash = f"sha256:{hash_token(session['share'])}"
    assert shared["path"] == f"/shared/{share_hash}"
    assert shared["path_params"] == {"token": share_hash}
    assert shared["principal"] is None
    assert all(set(r["headers"]) <= {"content-type", "accept"} for r in requests)

    # Arrival times order the requests; issued tokens are recorded as hashes only.
    assert all(r["arrived_at"] <= r["ts"] for r in requests)
    assert [r["arrived_at"] for r in requests] == sorted(r["arrived_at"] for r in requests)
    assert requests[0]["response"]["issued"] == {"token": f"sha256:{hash_token(session['token'])}"}
    assert requests[4]["response"]["issued"] == {"token": share_hash}
    assert "issued" not in requests[1]["response"]


def test_stdout_sink_writes_the_same_line_format(recording_env, capsys) -> None:
    recording_env("stdout")
    with TestClient(create_app()) as client:
        client.get("/healthz")
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [line["type"] for line in lines] == [
        "unship.start",
        "unship.request",
        "unship.calls",
        "unship.stop",
    ]
    request = lines[1]
    assert {"v", "type", "instance", "ts", "seq", "route", "response"} <= set(request)
    assert request["route"] == "/healthz" and request["instance"] == lines[0]["instance"]


def calls_lines(lines: list[dict]) -> list[dict]:
    return [line for line in lines if line["type"] == "unship.calls"]


def total_calls(lines: list[dict]) -> dict[str, int]:
    totals: dict[str, int] = {}
    for line in calls_lines(lines):
        for entry in line["counts"]:
            totals[entry["function"]] = totals.get(entry["function"], 0) + entry["calls"]
    return totals


def assert_intervals_tile_the_session(lines: list[dict]) -> None:
    calls = calls_lines(lines)
    assert calls, "no calls lines"
    assert calls[0]["interval_start"] == lines[0]["started_at"]
    for previous, current in zip(calls, calls[1:], strict=False):
        assert current["interval_start"] == previous["interval_end"]


@pytest.mark.ground_truth  # asserts which seeded functions never run
def test_call_counts_cover_live_code_only(recording_env) -> None:
    directory = recording_env("file")
    app = create_app()
    with TestClient(app) as client:
        run_session(client)
        app.state.recording.flush()
        token = client.post("/users", json={"email": "b@c.d", "name": "B"}).json()["token"]
        client.get("/search?q=x", headers={"Authorization": f"Bearer {token}"})
    lines = read_lines(directory)
    assert_intervals_tile_the_session(lines)
    assert len(calls_lines(lines)) == 2
    totals = total_calls(lines)

    # Live code ran, including sync endpoints executed in the thread pool; counts sum
    # across flushes.
    assert totals["app.routes.search:search"] == 2
    assert totals["app.services.ranking:rank_by_relevance"] == 2
    assert totals["app.routes.users:create_user"] == 2
    assert totals["app.auth:current_user"] >= 6
    entry = next(
        e for e in calls_lines(lines)[0]["counts"] if e["function"] == "app.routes.search:search"
    )
    line = search_routes.search.__code__.co_firstlineno
    assert (entry["file"], entry["line"]) == ("app/routes/search.py", line)

    # Code that never ran has no entry at all, and the recorder does not count itself.
    for never in (
        "app.services.ranking:rank_by_recency",
        "app.services.spreadsheets:build_workbook",
        "app.services.pocket:parse_pocket_export",
        "app.services.urls:canonical_url",
        "app.services.reading:estimate_read_minutes_by_chars",
        "app.services.digest:render_digest_html",
    ):
        assert never not in totals
    assert all(name.startswith("app.") for name in totals)  # only the app is counted


def test_heartbeat_marks_recorder_alive_without_traffic(recording_env, monkeypatch) -> None:
    import time

    directory = recording_env("file")
    monkeypatch.setenv("UNSHIP_RECORDING_FLUSH_SECONDS", "0.05")
    with TestClient(create_app()):
        time.sleep(0.3)
    lines = read_lines(directory)
    assert lines[0]["type"] == "unship.start" and lines[-1]["type"] == "unship.stop"
    assert len(calls_lines(lines)) >= 3
    assert_intervals_tile_the_session(lines)
    assert lines[-1]["requests"] == 0
    assert not any(name.startswith("app.routes") for name in total_calls(lines))


def test_recording_off_writes_nothing_and_needs_a_key_when_on(
    db_path, tmp_path, monkeypatch, capsys
) -> None:
    monkeypatch.delenv("UNSHIP_RECORDING", raising=False)
    monkeypatch.setenv("UNSHIP_RECORDING_DIR", str(tmp_path / "rec"))
    with TestClient(create_app()) as client:
        client.get("/healthz")
    assert not (tmp_path / "rec").exists()
    assert "unship." not in capsys.readouterr().out

    monkeypatch.setenv("UNSHIP_RECORDING", "file")
    monkeypatch.delenv("UNSHIP_REDACTION_KEY", raising=False)
    with pytest.raises(RuntimeError, match="UNSHIP_REDACTION_KEY"):
        create_app()
