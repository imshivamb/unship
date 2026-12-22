"""The ``github`` CodeHost: pull requests, comments and status checks on GitHub.

Configuration comes from the options or the environment GitHub Actions provides:
``GITHUB_REPOSITORY`` (owner/name), ``GITHUB_TOKEN`` and ``GITHUB_API_URL``.
"""

import json
import os
import urllib.error
import urllib.request
from typing import Any


class GitHubError(Exception):
    """GitHub refused a request."""


class GitHub:
    """One repository on GitHub, through the REST API."""

    name = "github"

    def __init__(self, repository: str | None = None, token: str | None = None) -> None:
        self.repository = repository or os.environ.get("GITHUB_REPOSITORY", "")
        self._token = token or os.environ.get("GITHUB_TOKEN", "")
        self._api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
        if "/" not in self.repository or not self._token:
            raise GitHubError("set GITHUB_REPOSITORY (owner/name) and GITHUB_TOKEN")

    def open_references(self) -> list[dict[str, str]]:
        """Open issues and pull requests, newest first (at most 1,000)."""
        found: list[dict[str, str]] = []
        for page in range(1, 11):
            issues = self._call("GET", f"issues?state=open&per_page=100&page={page}")
            found += [
                {"ref": f"#{i['number']}", "title": i["title"], "body": i["body"] or ""}
                for i in issues
            ]
            if len(issues) < 100:
                break
        return found

    def open_pull_request(self, branch: str, base: str, title: str, body: str) -> dict[str, Any]:
        """Open a pull request; return its number and URL."""
        data = {"head": branch, "base": base, "title": title, "body": body}
        pull = self._call("POST", "pulls", data)
        return {"number": pull["number"], "url": pull["html_url"]}

    def merge(self, number: int, sha: str, title: str) -> str:
        """Squash-merge the pull request if its head is still ``sha``."""
        data = {"sha": sha, "merge_method": "squash", "commit_title": f"{title} (#{number})"}
        return self._call("PUT", f"pulls/{number}/merge", data)["sha"]

    def close(self, number: int) -> None:
        """Close the pull request without merging."""
        self._call("PATCH", f"pulls/{number}", {"state": "closed"})

    def labels(self, number: int) -> set[str]:
        """Names of the labels on the pull request."""
        return {label["name"] for label in self._call("GET", f"issues/{number}/labels")}

    def comment(self, number: int, body: str) -> None:
        """Comment on the pull request."""
        self._call("POST", f"issues/{number}/comments", {"body": body})

    def set_status(self, sha: str, context: str, state: str, description: str) -> None:
        """Set a commit status check. GitHub shows its description as plain text."""
        plain = description.replace("**", "")[:140]
        data = {"context": context, "state": state, "description": plain}
        self._call("POST", f"statuses/{sha}", data)

    def _call(self, method: str, path: str, data: dict[str, Any] | None = None) -> Any:
        request = urllib.request.Request(
            f"{self._api}/repos/{self.repository}/{path}",
            method=method,
            data=json.dumps(data).encode() if data is not None else None,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "User-Agent": "unship",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                text = response.read()
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:300]
            raise GitHubError(f"{method} {path}: HTTP {error.code} {detail}") from error
        except OSError as error:
            raise GitHubError(f"{method} {path}: {error}") from error
        return json.loads(text) if text else None
