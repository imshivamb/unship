"""Realistic, weighted, reproducible traffic for Shelf.

The generator plays the team: seeded users browse collections, search, save and tag
links, mark items read, export lists and occasionally sign up or administer. It learns ids
from responses, so it works on any freshly seeded database. With the same seed against
the same starting data it sends the same requests in the same order.

It only ever sends the routes in ``LIVE_ROUTES`` (plus ``RARE_ROUTES`` in rare mode).

Run against a server with::

    python -m traffic.generate --base-url http://localhost:8000 --requests 500
    python -m traffic.generate --base-url $URL --mode rare --duration 600 --rate 5
"""

import argparse
import json
import random
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.seed import ARTICLES, USERS, token_for

LIVE_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/healthz"),
        ("POST", "/users"),
        ("GET", "/users/me"),
        ("GET", "/collections"),
        ("POST", "/collections"),
        ("GET", "/collections/{collection_id}"),
        ("PATCH", "/collections/{collection_id}"),
        ("DELETE", "/collections/{collection_id}"),
        ("GET", "/collections/{collection_id}/items"),
        ("POST", "/collections/{collection_id}/items"),
        ("GET", "/items/{item_id}"),
        ("PATCH", "/items/{item_id}"),
        ("DELETE", "/items/{item_id}"),
        ("POST", "/items/{item_id}/read"),
        ("GET", "/tags"),
        ("POST", "/items/{item_id}/tags"),
        ("GET", "/search"),
        ("POST", "/collections/{collection_id}/share"),
        ("GET", "/collections/{collection_id}/export.json"),
        ("GET", "/collections/{collection_id}/export.csv"),
        ("GET", "/stats/me"),
        ("GET", "/admin/users"),
    }
)
RARE_ROUTES: frozenset[tuple[str, str]] = frozenset({("GET", "/stats/year-in-review")})

SEARCH_TERMS = [
    "postgres",
    "kafka",
    "python",
    "docker",
    "security",
    "api",
    "sqlite",
    "caching",
    "logging",
    "cloud",
    "testing",
    "migrations",
    "flags",
    "review",
]
TAG_NAMES = [
    "databases",
    "infra",
    "security",
    "python",
    "process",
    "ai",
    "observability",
    "api",
    "to-share",
    "deep-dive",
]


@dataclass
class Response:
    status: int
    body: Any


Send = Callable[[str, str, dict[str, str], Any], Response]


@dataclass
class Member:
    """A user the generator acts as, with the ids it has seen."""

    email: str
    token: str
    is_admin: bool = False
    items: dict[int, list[int]] = field(default_factory=dict)  # collection id -> item ids
    created: list[int] = field(default_factory=list)  # collections this run created
    deleted_items: list[int] = field(default_factory=list)

    @property
    def collections(self) -> list[int]:
        return sorted(self.items)

    def all_items(self) -> list[int]:
        return [i for ids in self.items.values() for i in ids]


@dataclass
class Sent:
    method: str
    path: str
    route: str
    status: int


class TrafficGenerator:
    """Sends weighted, stateful requests through ``send``."""

    def __init__(self, send: Send, mode: str = "normal", seed: int = 42) -> None:
        if mode not in ("normal", "rare"):
            raise ValueError(f"unknown mode {mode!r}")
        self.send = send
        self.mode = mode
        self.rng = random.Random(seed)
        self.allowed = LIVE_ROUTES | (RARE_ROUTES if mode == "rare" else frozenset())
        self.members = [Member(email, token_for(email), is_admin) for email, _, is_admin in USERS]
        self.sent: list[Sent] = []
        self._signups = 0
        self._new_items = 0
        self._actions: list[tuple[float, Callable[[], None]]] = [
            (12, self.search),
            (12, self.list_items),
            (10, self.list_collections),
            (8, self.get_item),
            (6, self.add_item),
            (6, self.mark_read),
            (4, self.tag_item),
            (4, self.list_tags),
            (4, self.my_stats),
            (3, self.me),
            (3, self.get_collection),
            (2, self.edit_item),
            (2, self.delete_item),
            (2, self.healthz),
            (1, self.revisit_deleted_item),
            (1, self.create_collection),
            (1, self.rename_collection),
            (0.5, self.delete_collection),
            (1, self.share_collection),
            (1, self.export_json),
            (1, self.export_csv),
            (0.5, self.sign_up),
            (0.5, self.admin_users),
        ]
        if mode == "rare":
            self._actions.append((1, self.year_in_review))

    # -- plumbing -----------------------------------------------------------------------

    def call(
        self, method: str, route: str, member: Member | None = None, json: Any = None, **params
    ) -> Response:
        """Send one request to an allow-listed route and record what was sent."""
        if (method, route) not in self.allowed:
            raise ValueError(f"{method} {route} is not in the generator's allowlist")
        query = params.pop("query", None)
        path = route.format(**params)
        if query:
            path = f"{path}?{query}"
        headers = {"Authorization": f"Bearer {member.token}"} if member else {}
        response = self.send(method, path, headers, json)
        self.sent.append(Sent(method, path, route, response.status))
        return response

    def run(
        self, requests: int, rate: float | None = None, duration: float | None = None
    ) -> list[Sent]:
        """Send ``requests`` requests, paced to ``rate`` per second, stopping after ``duration``.

        In rare mode the last request is the rare route if none was sent before it.
        """
        pause = 1 / rate if rate else 0.0
        deadline = time.monotonic() + duration if duration else None
        self.discover(limit=requests - 1 if self.mode == "rare" else requests)
        weights = [w for w, _ in self._actions]
        while len(self.sent) < requests:
            remaining = requests - len(self.sent)
            out_of_time = deadline is not None and time.monotonic() >= deadline
            if self.mode == "rare" and (remaining == 1 or out_of_time) and not self._rare_sent():
                self.year_in_review()
                break
            if out_of_time:
                break
                self.year_in_review()
            else:
                self.rng.choices(self._actions, weights)[0][1]()
            if pause:
                time.sleep(pause)
        return self.sent

    def discover(self, limit: int) -> None:
        """Learn each seeded user's collections and items, as clients do at startup."""
        for member in self.members:
            if len(self.sent) >= limit:
                return
            for collection in self.call("GET", "/collections", member).body or []:
                member.items[collection["id"]] = []
            for cid in member.collections:
                if len(self.sent) >= limit:
                    return
                self._load_items(member, cid)

    def _load_items(self, member: Member, cid: int, unread: bool = False) -> None:
        kwargs = {"query": "unread=true"} if unread else {}
        response = self.call(
            "GET", "/collections/{collection_id}/items", member, collection_id=cid, **kwargs
        )
        if response.status == 200 and not unread:
            member.items[cid] = [item["id"] for item in response.body]

    def _rare_sent(self) -> bool:
        return any((s.method, s.route) in RARE_ROUTES for s in self.sent)

    def _member(self, need_items: bool = False) -> Member:
        pool = [m for m in self.members if m.all_items()] if need_items else self.members
        return self.rng.choice(pool or self.members)

    def _item(self) -> tuple[Member, int] | None:
        member = self._member(need_items=True)
        items = member.all_items()
        return (member, self.rng.choice(items)) if items else None

    def _collection(self, member: Member) -> int | None:
        return self.rng.choice(member.collections) if member.collections else None

    # -- actions --------------------------------------------------------------------------

    def search(self) -> None:
        term = self.rng.choice(SEARCH_TERMS)
        limit = self.rng.choice(["", "&limit=5", "&limit=10"])
        self.call("GET", "/search", self._member(), query=f"q={term}{limit}")

    def list_items(self) -> None:
        member = self._member()
        cid = self._collection(member)
        if cid is None:
            return self.list_collections()
        self._load_items(member, cid, unread=self.rng.random() < 0.3)

    def list_collections(self) -> None:
        self.call("GET", "/collections", self._member())

    def get_collection(self) -> None:
        member = self._member()
        cid = self._collection(member)
        if cid is None:
            return self.list_collections()
        self.call("GET", "/collections/{collection_id}", member, collection_id=cid)

    def get_item(self) -> None:
        if (picked := self._item()) is None:
            return self.list_collections()
        member, item_id = picked
        self.call("GET", "/items/{item_id}", member, item_id=item_id)

    def add_item(self) -> None:
        member = self._member()
        cid = self._collection(member)
        if cid is None:
            return self.create_collection(member)
        self._new_items += 1
        if self.rng.random() < 0.5:
            title, url = self.rng.choice(ARTICLES)
        else:
            title = f"Team note {self._new_items}"
            url = f"https://example.dev/notes/{self._new_items}?utm_source=slack"
        body = {"url": url, "title": title, "word_count": self.rng.randint(200, 5000)}
        response = self.call(
            "POST", "/collections/{collection_id}/items", member, json=body, collection_id=cid
        )
        if response.status == 201:
            member.items[cid].append(response.body["id"])

    def mark_read(self) -> None:
        if (picked := self._item()) is None:
            return self.list_collections()
        member, item_id = picked
        self.call("POST", "/items/{item_id}/read", member, item_id=item_id)

    def tag_item(self) -> None:
        if (picked := self._item()) is None:
            return self.list_collections()
        member, item_id = picked
        body = {"name": self.rng.choice(TAG_NAMES)}
        self.call("POST", "/items/{item_id}/tags", member, json=body, item_id=item_id)

    def edit_item(self) -> None:
        if (picked := self._item()) is None:
            return self.list_collections()
        member, item_id = picked
        body = {"notes": self.rng.choice(["worth a read", "skim the intro", "share with team"])}
        self.call("PATCH", "/items/{item_id}", member, json=body, item_id=item_id)

    def delete_item(self) -> None:
        if (picked := self._item()) is None:
            return self.list_collections()
        member, item_id = picked
        response = self.call("DELETE", "/items/{item_id}", member, item_id=item_id)
        if response.status == 204:
            for ids in member.items.values():
                if item_id in ids:
                    ids.remove(item_id)
            member.deleted_items.append(item_id)

    def revisit_deleted_item(self) -> None:
        """A stale link to an item that was trashed: a realistic 404."""
        members = [m for m in self.members if m.deleted_items]
        if not members:
            return self.get_item()
        member = self.rng.choice(members)
        item_id = self.rng.choice(member.deleted_items)
        self.call("GET", "/items/{item_id}", member, item_id=item_id)

    def list_tags(self) -> None:
        self.call("GET", "/tags", self._member())

    def my_stats(self) -> None:
        self.call("GET", "/stats/me", self._member())

    def me(self) -> None:
        self.call("GET", "/users/me", self._member())

    def healthz(self) -> None:
        self.call("GET", "/healthz")

    def create_collection(self, member: Member | None = None) -> None:
        member = member or self._member()
        name = self.rng.choice(["Reading group", "Q4 planning", "Incident follow-ups", "Ideas"])
        response = self.call("POST", "/collections", member, json={"name": name})
        if response.status == 201:
            member.items[response.body["id"]] = []
            member.created.append(response.body["id"])

    def rename_collection(self) -> None:
        members = [m for m in self.members if m.created]
        if not members:
            return self.create_collection()
        member = self.rng.choice(members)
        cid = self.rng.choice(member.created)
        body = {"description": self.rng.choice(["for the team", "draft", "archive soon"])}
        self.call("PATCH", "/collections/{collection_id}", member, json=body, collection_id=cid)

    def delete_collection(self) -> None:
        members = [m for m in self.members if m.created]
        if not members:
            return self.create_collection()
        member = self.rng.choice(members)
        cid = member.created.pop(self.rng.randrange(len(member.created)))
        self.call("DELETE", "/collections/{collection_id}", member, collection_id=cid)
        member.items.pop(cid, None)

    def share_collection(self) -> None:
        member = self._member()
        cid = self._collection(member)
        if cid is None:
            return self.create_collection(member)
        self.call("POST", "/collections/{collection_id}/share", member, collection_id=cid)

    def export_json(self) -> None:
        member = self._member()
        cid = self._collection(member)
        if cid is None:
            return self.list_collections()
        self.call("GET", "/collections/{collection_id}/export.json", member, collection_id=cid)

    def export_csv(self) -> None:
        member = self._member()
        cid = self._collection(member)
        if cid is None:
            return self.list_collections()
        self.call("GET", "/collections/{collection_id}/export.csv", member, collection_id=cid)

    def sign_up(self) -> None:
        self._signups += 1
        email = f"new.teammate{self._signups}@shelf.dev"
        body = {"email": email, "name": f"New Teammate {self._signups}"}
        response = self.call("POST", "/users", json=body)
        if response.status == 201:
            self.members.append(Member(email, response.body["token"]))

    def admin_users(self) -> None:
        admins = [m for m in self.members if m.is_admin]
        self.call("GET", "/admin/users", self.rng.choice(admins))

    def year_in_review(self) -> None:
        self.call("GET", "/stats/year-in-review", self._member(), query="year=2026")


def in_process_sender(client: Any) -> Send:
    """A ``send`` function backed by FastAPI's ``TestClient`` (tests and sample recording)."""

    def send(method: str, path: str, headers: dict[str, str], body: Any) -> Response:
        response = client.request(method, path, headers=headers, json=body)
        is_json = response.headers.get("content-type", "").startswith("application/json")
        return Response(response.status_code, response.json() if is_json else None)

    return send


def http_sender(base_url: str, timeout: float = 10.0) -> Send:
    """A ``send`` function that makes real HTTP requests with the standard library."""
    base = base_url.rstrip("/")

    def send(method: str, path: str, headers: dict[str, str], body: Any) -> Response:
        data = json.dumps(body).encode() if body is not None else None
        all_headers = {"Accept": "application/json", **headers}
        if data is not None:
            all_headers["Content-Type"] = "application/json"
        request = urllib.request.Request(base + path, data=data, method=method, headers=all_headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status, raw, ctype = response.status, response.read(), response.headers
        except urllib.error.HTTPError as error:
            status, raw, ctype = error.code, error.read(), error.headers
        is_json = (ctype.get("Content-Type") or "").startswith("application/json")
        return Response(status, json.loads(raw) if is_json and raw else None)

    return send


def summarize(sent: list[Sent]) -> dict[str, Any]:
    """Totals by status and by route, for the CLI and CI logs."""
    by_status: dict[str, int] = {}
    by_route: dict[str, int] = {}
    for s in sent:
        by_status[str(s.status)] = by_status.get(str(s.status), 0) + 1
        key = f"{s.method} {s.route}"
        by_route[key] = by_route.get(key, 0) + 1
    return {
        "requests": len(sent),
        "by_status": dict(sorted(by_status.items())),
        "by_route": dict(sorted(by_route.items(), key=lambda kv: -kv[1])),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; exits non-zero if any request got a 5xx."""
    parser = argparse.ArgumentParser(description="Send realistic traffic to a Shelf server.")
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--mode", choices=["normal", "rare"], default="normal")
    parser.add_argument("--requests", type=int, default=500)
    parser.add_argument("--duration", type=float, default=None, help="stop after N seconds")
    parser.add_argument("--rate", type=float, default=None, help="requests per second")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)
    requests = args.requests if args.duration is None else 10**9
    generator = TrafficGenerator(http_sender(args.base_url), mode=args.mode, seed=args.seed)
    sent = generator.run(requests, rate=args.rate, duration=args.duration)
    summary = summarize(sent)
    print(json.dumps(summary, indent=2))
    return 1 if any(s.status >= 500 for s in sent) else 0


if __name__ == "__main__":
    sys.exit(main())
