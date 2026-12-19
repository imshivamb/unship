"""Record the app's demo data: one real scan of Shelf and the real lifecycle events of its
retirements. Run it from a clone of the Shelf repository::

    uv run python <unship>/apps/forge/demo/record.py <unship>/apps/forge/src/demo-data.json

Every change, check and replay runs for real in throwaway clones. Only GitHub is replaced: pull
requests merge into a local bare repository, so the events carry no pull request links.
"""

import json
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from unship import pipeline
from unship.analyze.candidates import main as scan
from unship.collect.recordings import obtain
from unship.retire.tombstone import tombstone_id

REPOSITORY = "imshivamb/shelf"
SECRET = "recording"


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return done.stdout.strip()


class LocalHost:
    """Merges into a bare repository instead of GitHub."""

    name = "local"

    def __init__(self, remote: Path) -> None:
        self.remote = remote

    def open_references(self):
        return []

    def open_pull_request(self, branch, base, title, body):
        return {"number": 0, "url": ""}

    def merge(self, number, sha, title):
        git(self.remote, "update-ref", "refs/heads/main", sha)
        return sha

    def labels(self, number):
        return set()

    def close(self, number): ...
    def comment(self, number, body): ...
    def set_status(self, sha, context, state, description): ...


class Receiver(BaseHTTPRequestHandler):
    events: list[dict] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.events.append({key: body[key] for key in ("event", "at", "data")})
        self.send_response(202)
        self.end_headers()

    def log_message(self, *args): ...


def take() -> list[dict]:
    events, Receiver.events[:] = list(Receiver.events), []
    for event in events:
        event["data"].pop("run", None)
        for check in event["data"].get("checks", []):
            check["output"] = ""
    return events


def clone(source: Path, work: Path, name: str) -> tuple[Path, LocalHost]:
    remote, repo = work / f"{name}.git", work / name
    git(work, "clone", "-q", "--bare", str(source), str(remote))
    git(work, "clone", "-q", str(remote), str(repo))
    for key in ("user.name", "user.email"):
        git(repo, "config", key, git(source, "config", key))
    return repo, LocalHost(remote)


def run(repo: Path, host: LocalHost, *args: str) -> list[dict]:
    git(repo, "switch", "-q", "main")
    git(repo, "pull", "-q")
    pipeline.main([*args, "--repo", str(repo), "--repo-name", REPOSITORY], host)
    return take()


def main() -> None:
    source, target = Path.cwd(), Path(sys.argv[1]).resolve()
    server = HTTPServer(("127.0.0.1", 0), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    pipeline.os.environ["UNSHIP_FORGE_URL"] = f"http://127.0.0.1:{server.server_port}/"
    pipeline.os.environ["UNSHIP_FORGE_SECRET"] = SECRET
    runs: dict[str, dict] = {"tombstone": {}, "remove": {}, "restore": {}}
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory).resolve()
        traffic = work / "traffic"
        obtain("generate", source, traffic, requests=1200, env_mode="shared")
        options = ["--recordings", str(traffic), "--window", "recorded"]
        out = work / "scan"
        scan([*options, "--repo-name", REPOSITORY, "--out", str(out), "--report", "terminal"])
        evidence = json.loads((out / "evidence.json").read_text())
        candidates = [i for i in evidence["items"] if i["verdict"] == "candidate"]
        for number, item in enumerate(candidates):
            symbol = item["symbol"]
            if item["kind"] == "dependency":
                continue  # these go together with the code that uses them
            repo, host = clone(source, work, f"run{number}")
            retire = ["retire", "--item", symbol, "--env", "shared", "--window", "recorded"]
            runs["tombstone"][symbol] = run(repo, host, *retire, "--recordings", str(traffic))
            if item["phase"] != "tombstone":
                continue
            git(repo, "switch", "-q", "main")
            git(repo, "pull", "-q")
            restored, other = clone(repo, work, f"restore{number}")
            hit = ["restore", "--id", tombstone_id(symbol), "--hit", '{"hits": 1}']
            runs["restore"][symbol] = run(restored, other, *hit)
            later = work / f"later{number}"
            obtain("generate", repo, later, requests=1200, env_mode="shared")
            runs["remove"][symbol] = run(repo, host, *retire, "--recordings", str(later))
    target.write_text(json.dumps({"evidence": evidence, "runs": runs}, sort_keys=True) + "\n")
    for phase, symbols in runs.items():
        for symbol, events in symbols.items():
            print(f"{phase:10} {symbol:60} {[e['event'] for e in events]}")


if __name__ == "__main__":
    main()
