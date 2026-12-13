"""Shared fixtures: a fresh SQLite database and a test client per test."""

import secrets
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth import hash_token
from app.db import connect, init_db, utcnow
from app.main import create_app


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point Shelf at an empty database file for this test."""
    path = tmp_path / "shelf.db"
    monkeypatch.setenv("SHELF_DB", str(path))
    init_db(path)
    return path


@pytest.fixture
def db(db_path: Path) -> Iterator[sqlite3.Connection]:
    """A direct connection to the test database."""
    conn = connect(db_path)
    yield conn
    conn.close()


@pytest.fixture
def client(db_path: Path) -> Iterator[TestClient]:
    """A test client running the full app against the test database."""
    with TestClient(create_app()) as test_client:
        yield test_client


def make_user(db: sqlite3.Connection, email: str, *, is_admin: bool = False) -> dict[str, str]:
    """Insert a user directly and return auth headers for it."""
    token = secrets.token_hex(16)
    db.execute(
        "INSERT INTO users (email, name, token_hash, is_admin, created_at) VALUES (?, ?, ?, ?, ?)",
        (email, email.split("@")[0], hash_token(token), int(is_admin), utcnow()),
    )
    db.commit()
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def alice(db: sqlite3.Connection) -> dict[str, str]:
    """Auth headers for a regular user."""
    return make_user(db, "alice@example.com")


@pytest.fixture
def bob(db: sqlite3.Connection) -> dict[str, str]:
    """Auth headers for a second regular user."""
    return make_user(db, "bob@example.com")


@pytest.fixture
def admin(db: sqlite3.Connection) -> dict[str, str]:
    """Auth headers for an admin user."""
    return make_user(db, "ops@example.com", is_admin=True)
