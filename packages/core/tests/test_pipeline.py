"""One item's whole life through the pipeline: a real git remote, real replay, and a real
HTTP receiver in place of the Forge web trigger. Only the code host is a stand-in."""

import json
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import jsonschema
import pytest

from app.seed import USERS, token_for
from repo_helpers import GIT, Server, copy_working_tree, git
from unship import audit
from unship.analyze.candidates import map_usage
from unship.analyze.evidence import load_events
from unship.collect.recordings import obtain
from unship.evidence import SCHEMA_FILE, build_document, items_with
from unship.pipeline import main
from unship.policy import load_policy
from unship.report.forge import sign
from unship.retire.remove import remove_item
from unship.retire.tombstone import apply_tombstone, tombstone_id
from unship.watch.resurrect import reported_hit, resurrect

pytestmark = pytest.mark.ground_truth
SECRET = "test-secret"
POCKET = "POST /imports/pocket"
IDENT = "ts-post-imports-pocket"


class Host:
    """A code host that keeps pull requests in memory and merges in the bare remote."""

    name = "stand-in"

    def __init__(self, remote: Path) -> None:
        self.remote, self.pulls, self.statuses = remote, {}, []
        self.held: set[str] = set()

    def open_references(self):
        return []

    def open_pull_request(self, branch, base, title, body):
        number = len(self.pulls) + 1
        self.pulls[number] = {"branch": branch, "body": body, "state": "open", "comments": []}
        return {"number": number, "url": f"https://example.invalid/pull/{number}"}

    def merge(self, number, sha, title):
        assert git(self.remote, "rev-parse", self.pulls[number]["branch"]) == sha
        git(self.remote, "update-ref", "refs/heads/main", sha)
        self.pulls[number]["state"] = "merged"
        return sha

    def close(self, number):
        self.pulls[number]["state"] = "closed"

    def labels(self, number):
        return self.held

    def comment(self, number, body):
        self.pulls[number]["comments"].append(body)

    def set_status(self, sha, context, state, description):
        self.statuses.append(state)


@pytest.fixture
def forge(monkeypatch):
    """Receives signed documents; a bad signature fails the test."""
    received: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            stamp = self.headers["X-Unship-Timestamp"]
            good = self.headers["X-Unship-Signature"] == sign(SECRET, stamp, body)
            if good:
                received.append(json.loads(body))
            self.send_response(202 if good else 401)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("UNSHIP_FORGE_URL", f"http://127.0.0.1:{server.server_port}/")
    monkeypatch.setenv("UNSHIP_FORGE_SECRET", SECRET)
    yield received
    server.shutdown()


@pytest.fixture(scope="module")
def origin(tmp_path_factory) -> tuple[Path, Path]:
    """Shelf's commit and one recording of normal traffic, shared by the tests."""
    tmp = tmp_path_factory.mktemp("origin")
    repo = copy_working_tree(tmp / "shelf")
    obtain("generate", repo, tmp / "rec", env_mode="shared")
    return repo, tmp / "rec"


@pytest.fixture
def shelf(origin, tmp_path) -> tuple[Path, Path, Host]:
    """A clone with its own bare remote, so each test can merge."""
    source, recordings = origin
    remote, repo = tmp_path / "remote.git", tmp_path / "shelf"
    subprocess.run([*GIT, "clone", "-q", "--bare", source, remote], check=True)
    subprocess.run([*GIT, "clone", "-q", remote, repo], check=True)
    git(repo, "config", "user.name", "Unship Test")
    git(repo, "config", "user.email", "test@example.invalid")
    return repo, recordings, Host(remote)


def retire(repo, recordings, host, item, tmp_path, *more):
    git(repo, "switch", "-q", "main")
    git(repo, "pull", "-q")
    argv = ["retire", "--repo", str(repo), "--repo-name", "acme/shelf", "--item", item]
    argv += ["--recordings", str(recordings), "--out", str(tmp_path / "out"), "--env", "shared"]
    return main([*argv, "--window", "recorded", "--recency", "0s", *more], host)


def test_tombstone_merge_live_hit_and_restore(shelf, forge, tmp_path) -> None:
    repo, recordings, host = shelf
    assert retire(repo, recordings, host, POCKET, tmp_path) == 0
    schema = json.loads((SCHEMA_FILE.parent / "event.v1.json").read_text())
    for document in forge:
        jsonschema.validate(document, schema)
    assert [d["event"] for d in forge] == ["started", "pull_request", "proof", "merged"]
    proof = forge[2]["data"]
    assert proof["passed"] and proof["differences"] == 0 and proof["checks"][0]["passed"]
    assert host.pulls[1]["state"] == "merged" and host.statuses == ["pending", "success"]
    assert "0 behavior differences" in host.pulls[1]["comments"][0]

    git(repo, "switch", "-q", "main")
    git(repo, "pull", "-q")
    production = Server(repo, {"SHELF_DB": str(tmp_path / "p.db"), "UNSHIP_REPOSITORY": "acme/s"})
    production.seed()
    auth = {"Authorization": f"Bearer {token_for(USERS[0][0])}"}
    with production:  # no recording is on: the running app itself reports the call
        html = '<a href="https://example.org/a">A</a>'
        body = {"collection_id": 1, "html": html}
        status, answer = production.post("/imports/pocket", body, auth)
        for _ in range(100):
            if forge[-1]["event"] == "tombstone_hit":
                break
            time.sleep(0.05)
    assert status in (200, 404) and answer  # observe mode: the code still serves
    hit = forge[-1]
    assert hit["event"] == "tombstone_hit" and hit["item"] == POCKET
    assert hit["repo"]["name"] == "acme/s" and hit["data"]["id"] == IDENT

    restore = ["restore", "--repo", str(repo), "--id", IDENT, "--out", str(tmp_path / "out")]
    assert main([*restore, "--hit", json.dumps(hit["data"])], host) == 0
    assert forge[-1]["event"] == "resurrected" and host.pulls[2]["state"] == "merged"
    git(repo, "switch", "-q", "main")
    git(repo, "pull", "-q")
    source = (repo / "app/routes/imports.py").read_text()
    assert "# unship: keep (resurrected" in source and "@tombstoned" not in source
    assert retire(repo, recordings, host, POCKET, tmp_path) == 1  # never proposed again
    assert "protected" in forge[-1]["data"]["reason"]


def test_removal_after_the_grace_period_and_supervised_merge(shelf, forge, tmp_path) -> None:
    repo, recordings, host = shelf
    policy = repo / ".unship/policy.yml"
    policy.write_text(policy.read_text().replace("mode: hands-off", "mode: supervised"))
    git(repo, "commit", "-qam", "supervised")
    git(repo, "push", "-q")
    assert retire(repo, recordings, host, POCKET, tmp_path) == 0
    assert host.pulls[1]["state"] == "open"  # proven, waiting for a human
    approved = json.dumps(forge[-1]["data"])
    git(repo, "switch", "-q", "main")
    merge = ["merge", "--repo", str(repo), "--item", POCKET, "--approved", approved]
    assert main([*merge, "--out", str(tmp_path / "out")], host) == 0
    assert forge[-1]["event"] == "merged" and forge[-1]["data"]["tombstone"] == IDENT

    git(repo, "pull", "-q")
    later = tmp_path / "later"
    obtain("generate", repo, later, env_mode="shared")  # the tombstoned code in production
    assert retire(repo, later, host, POCKET, tmp_path, "--grace", "0s", "--merge") == 0
    scanned = json.loads((tmp_path / "out" / "evidence.json").read_text())
    (last,) = [i for i in scanned["items"] if i["symbol"] == POCKET]
    assert last["phase"] == "hard-delete" and last["origin"]["title"] == "base"
    receipt = forge[-1]["data"]["receipt"]
    assert receipt["routes"] == [POCKET] and receipt["lines_removed"] > 90
    git(repo, "switch", "-q", "main")
    git(repo, "pull", "-q")
    assert not (repo / "app/services/pocket.py").exists()
    assert json.loads((repo / ".unship/tombstones.json").read_text()) == {}
    trail = audit.read(repo / audit.AUDIT_FILE)
    audit.verify(trail)
    assert [entry["event"] for entry in trail] == ["tombstone", "remove"]
    lint = [sys.executable, "-m", "ruff"]
    for command in (["check", "."], ["format", "--check", "."]):
        done = subprocess.run([*lint, *command], cwd=repo, capture_output=True, text=True)
        assert done.returncode == 0, done.stdout


@pytest.mark.parametrize(
    ("item", "reason"),
    [
        ("POST /webhooks/payments", "protected"),
        ("GET /search", "alive"),
        ("openpyxl", "retire that first"),
    ],
)
def test_refusals_change_nothing(shelf, forge, tmp_path, item, reason) -> None:
    repo, recordings, host = shelf
    assert retire(repo, recordings, host, item, tmp_path) == 1
    assert forge[-1]["event"] == "failed" and reason in forge[-1]["data"]["reason"]
    assert host.pulls == {} and git(repo, "status", "--porcelain") == ""


def test_a_failed_check_closes_the_pull_request(shelf, forge, tmp_path) -> None:
    """Two tests set the flag themselves, so removing it needs a human."""
    repo, recordings, host = shelf
    assert retire(repo, recordings, host, "search_ranking_v2", tmp_path) == 1
    assert host.pulls[1]["state"] == "closed" and host.statuses[-1] == "failure"
    assert forge[-1]["event"] == "failed" and "checks failed" in forge[-1]["data"]["reason"]


def test_every_change_leaves_code_that_passes_lint_and_format(origin, tmp_path) -> None:
    """A repository's own checks must never block a removal, and above all not a restoration."""
    source, recordings = origin
    repo = tmp_path / "shelf"
    subprocess.run([*GIT, "clone", "-q", source, repo], check=True)
    events = load_events(recordings)
    start = min(datetime.fromisoformat(e["started_at"]) for e in events if "started_at" in e)
    now, none = datetime.now(UTC), timedelta(0)
    policy = load_policy(repo / ".unship/policy.yml")
    policy = policy.with_windows(observation=now - start, recency=none, grace=none)

    def scan() -> dict:
        return build_document(map_usage(repo, events, policy, now, []))

    def lint(change: str) -> None:
        for command in (["check"], ["format", "--diff"]):
            args = [sys.executable, "-m", "ruff", *command, "."]
            done = subprocess.run(args, cwd=repo, capture_output=True, text=True)
            assert done.returncode == 0, (change, done.stdout)

    items = [i["symbol"] for i in items_with(scan(), "candidate") if i["phase"] == "tombstone"]
    assert len(items) == 6
    for item in items:
        for change in ("restore", "remove"):
            git(repo, "reset", "-q", "--hard")
            apply_tombstone(repo, scan(), item, "observe", start, 0, policy.project)
            lint(f"tombstone {item}")
            if change == "restore":
                resurrect(repo, tombstone_id(item), reported_hit({}), now, policy.project)
            else:
                remove_item(repo, scan(), item, policy)
            lint(f"{change} {item}")
