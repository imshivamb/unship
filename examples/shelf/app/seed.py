"""Deterministic demo data for Shelf.

Run with ``python -m app.seed --reset``. The same seed always produces the same rows,
timestamps and tokens, so recordings can be replayed against fresh copies.

Seeded API and share tokens are HMACs keyed by ``SHELF_SEED_KEY``. Off Cloud Run a
public development key is used when it is unset; on Cloud Run the key is required, so the
live service never has tokens anyone could compute from this source code.
"""

import argparse
import hashlib
import hmac
import os
import random
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.auth import hash_token
from app.db import SCHEMA, connect, database_path
from app.services.urls import normalize_url

SEED = 7
BASE_TIME = datetime(2026, 8, 1, 9, 0, tzinfo=UTC)

USERS = [
    ("maya.chen@shelf.dev", "Maya Chen", True),
    ("tomas.reyes@shelf.dev", "Tomas Reyes", False),
    ("priya.nair@shelf.dev", "Priya Nair", False),
    ("jonas.berg@shelf.dev", "Jonas Berg", False),
    ("amara.okafor@shelf.dev", "Amara Okafor", False),
    ("li.wei@shelf.dev", "Li Wei", False),
    ("sofia.rossi@shelf.dev", "Sofia Rossi", False),
    ("dev.patel@shelf.dev", "Dev Patel", False),
]

COLLECTIONS = [
    ("Platform reading", "Infra and reliability posts the team should read"),
    ("Onboarding", "Start here if you are new"),
    ("Security", "Advisories and write-ups"),
    ("Design reviews", "Background for upcoming reviews"),
    ("Later", ""),
]

ARTICLES = [
    ("Postgres connection pooling explained", "https://www.postgresql.org/docs/pooling"),
    ("SQLite is not a toy database", "https://sqlite.org/whentouse.html"),
    ("Kubernetes pod disruption budgets", "https://kubernetes.io/docs/pdb"),
    ("Writing a good incident review", "https://sre.google/workbook/postmortem"),
    ("Python 3.12 performance notes", "https://docs.python.org/3/whatsnew/3.12.html"),
    ("Designing idempotent webhooks", "https://example.dev/blog/idempotent-webhooks"),
    ("Feature flags at scale", "https://example.dev/blog/flags-at-scale"),
    ("Docker image slimming checklist", "https://docs.docker.com/build/building/best-practices"),
    ("Threat modelling for small teams", "https://owasp.org/www-community/threat-modeling"),
    ("LLM evals in practice", "https://example.dev/blog/llm-evals"),
    ("Rate limiting algorithms", "https://example.dev/blog/rate-limiting"),
    ("The log is the database", "https://example.dev/blog/log-is-the-database"),
    ("Structured logging in Python", "https://www.structlog.org/en/stable/why.html"),
    ("API pagination patterns", "https://example.dev/blog/pagination"),
    ("Zero-downtime migrations", "https://example.dev/blog/zero-downtime-migrations"),
    ("Caching strategies compared", "https://example.dev/blog/caching"),
    ("Code review that scales", "https://example.dev/blog/code-review"),
    ("OpenTelemetry for beginners", "https://opentelemetry.io/docs/concepts"),
    ("Secrets management basics", "https://example.dev/blog/secrets"),
    ("Event sourcing trade-offs", "https://example.dev/blog/event-sourcing"),
    ("Kafka consumer groups", "https://kafka.apache.org/documentation/#consumerconfigs"),
    ("Testing with real databases", "https://example.dev/blog/test-real-db"),
    ("Readable SQL style guide", "https://www.sqlstyle.guide"),
    ("Cloud Run cold starts", "https://cloud.google.com/run/docs/tips/general"),
]

TAGS = ["databases", "infra", "security", "python", "process", "ai", "observability", "api"]


DEV_SEED_KEY = "shelf-dev-seed-key-not-secret"


def seed_key() -> bytes:
    """``SHELF_SEED_KEY``, or the public dev key when not running on Cloud Run."""
    key = os.environ.get("SHELF_SEED_KEY")
    if key:
        return key.encode()
    if os.environ.get("K_SERVICE"):
        raise RuntimeError("SHELF_SEED_KEY is required on Cloud Run; the dev key is public")
    return DEV_SEED_KEY.encode()


def _derive(label: str) -> str:
    return hmac.new(seed_key(), label.encode(), hashlib.sha256).hexdigest()[:32]


def token_for(email: str) -> str:
    """Stable API token for a seeded user, so traffic scripts can authenticate."""
    return _derive(f"user:{email}")


def share_token_for(collection_id: int) -> str:
    """Stable share-link token for a seeded collection."""
    return _derive(f"share:{collection_id}")


def _ts(minutes: int) -> str:
    return (BASE_TIME + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def seed(conn: sqlite3.Connection, rng_seed: int = SEED) -> None:
    """Fill an empty database with users, collections, items, tags, shares and invoices."""
    rng = random.Random(rng_seed)
    conn.executescript(SCHEMA)
    for name in TAGS:
        conn.execute("INSERT INTO tags (name) VALUES (?)", (name,))
    clock = 0
    for email, name, is_admin in USERS:
        clock += rng.randint(30, 600)
        user_id = conn.execute(
            "INSERT INTO users (email, name, token_hash, is_admin, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (email, name, hash_token(token_for(email)), int(is_admin), _ts(clock)),
        ).lastrowid
        for col_name, description in rng.sample(COLLECTIONS, rng.randint(2, 4)):
            clock += rng.randint(5, 240)
            col_id = conn.execute(
                "INSERT INTO collections (owner_id, name, description, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (user_id, col_name, description, _ts(clock), _ts(clock)),
            ).lastrowid
            for title, url in rng.sample(ARTICLES, rng.randint(5, 12)):
                clock += rng.randint(10, 900)
                read_at = _ts(clock + rng.randint(60, 4000)) if rng.random() < 0.4 else None
                deleted_at = _ts(clock + rng.randint(60, 600)) if rng.random() < 0.05 else None
                item_id = conn.execute(
                    "INSERT INTO items (collection_id, url, title, notes, word_count, read_at,"
                    " created_at, deleted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        col_id,
                        normalize_url(url),
                        title,
                        "",
                        rng.randint(300, 4000),
                        read_at,
                        _ts(clock),
                        deleted_at,
                    ),
                ).lastrowid
                for tag_id in rng.sample(range(1, len(TAGS) + 1), rng.randint(0, 2)):
                    conn.execute(
                        "INSERT INTO item_tags (item_id, tag_id) VALUES (?, ?)", (item_id, tag_id)
                    )
            conn.execute("UPDATE collections SET updated_at = ? WHERE id = ?", (_ts(clock), col_id))
            if rng.random() < 0.25:
                share_token = share_token_for(col_id)
                conn.execute(
                    "INSERT INTO shares (token, collection_id, created_by, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (share_token, col_id, user_id, _ts(clock)),
                )
        for month in range(rng.randint(0, 3)):
            conn.execute(
                "INSERT INTO invoices (user_id, amount_cents, currency, status, issued_at)"
                " VALUES (?, ?, 'usd', ?, ?)",
                (user_id, 900, rng.choice(["paid", "paid", "open"]), _ts(month * 43_200)),
            )
    conn.commit()


def main(argv: list[str] | None = None) -> Path:
    """Seed the database at ``--db`` (default: SHELF_DB), optionally wiping it first."""
    parser = argparse.ArgumentParser(description="Seed Shelf with deterministic demo data.")
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--reset", action="store_true", help="delete the file first")
    parser.add_argument("--rng-seed", type=int, default=SEED, help="random seed for the data")
    args = parser.parse_args(argv)
    seed_key()  # fail before touching the database
    path = args.db or database_path()
    if args.reset:
        path.unlink(missing_ok=True)
    with connect(path) as conn:
        conn.executescript(SCHEMA)
        if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
            raise SystemExit(f"{path} already has data; use --reset")
        seed(conn, rng_seed=args.rng_seed)
    print(f"seeded {path}")
    return path


if __name__ == "__main__":
    main()
