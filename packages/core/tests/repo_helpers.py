"""Helpers for end-to-end tests that need a throwaway git repo and real servers."""

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from unship.policy import load_policy

SHELF = Path(__file__).resolve().parents[3] / "examples" / "shelf"  # the demo app under test
SHELF_PROJECT = load_policy(SHELF / ".unship/policy.yml").project
GIT = ["git", "-c", "user.name=Unship Test", "-c", "user.email=test@example.invalid"]


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [*GIT, *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def copy_working_tree(target: Path) -> Path:
    """Shelf's working tree (tracked and new, not ignored) as the first commit of a new repo."""
    files = (
        subprocess.run(
            ["git", "ls-files", "-co", "--exclude-standard", "-z"],
            cwd=SHELF,
            check=True,
            capture_output=True,
        )
        .stdout.decode()
        .split("\0")
    )
    for name in filter(None, files):
        if (SHELF / name).is_file():
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(SHELF / name, target / name)
    core = SHELF.parents[1] / "packages" / "core"
    for name in ("pyproject.toml", "uv.lock"):  # the copy lives outside the repo
        path = target / name
        path.write_text(path.read_text().replace("../../packages/core", str(core)))
    git(target, "init", "-q", "-b", "main")
    git(target, "add", "-A")
    git(target, "commit", "-q", "-m", "base")
    return target


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Server:
    """``uvicorn app.main:app`` running from a repo copy."""

    def __init__(self, repo: Path, env: dict[str, str]) -> None:
        self.repo = repo
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        clean = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("SHELF_") and k not in ("K_SERVICE", "VIRTUAL_ENV")
        }
        self.env = {**clean, **env}

    def seed(self) -> None:
        subprocess.run(
            [sys.executable, "-m", "app.seed", "--reset"],
            cwd=self.repo,
            env=self.env,
            check=True,
            capture_output=True,
        )

    def __enter__(self) -> "Server":
        self.process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(self.port)],
            cwd=self.repo,
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        for _ in range(200):
            if self.process.poll() is not None:
                raise RuntimeError(self.process.stderr.read().decode())
            try:
                urllib.request.urlopen(f"{self.url}/healthz", timeout=1)
                return self
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("server did not start")

    def __exit__(self, *exc) -> None:
        self.process.terminate()  # SIGTERM: uvicorn shuts down cleanly (stop marker)
        self.process.wait(timeout=10)

    def get(self, path: str, headers: dict[str, str] | None = None):
        return self._send(urllib.request.Request(self.url + path, headers=headers or {}))

    def post(self, path: str, body: dict, headers: dict[str, str]):
        headers = {"Content-Type": "application/json", **headers}
        data = json.dumps(body).encode()
        return self._send(urllib.request.Request(self.url + path, data=data, headers=headers))

    def _send(self, request: urllib.request.Request):
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()
