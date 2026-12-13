"""The replay-only auth override: works in the harness, impossible in production."""

import pytest
from fastapi.testclient import TestClient

from app.auth import hash_token
from app.main import create_app
from app.replay_app import NOW_HEADER, REPLAY_HEADER, create_replay_app
from app.seed import USERS, seed, token_for


@pytest.fixture
def seeded_db(db_path, db) -> None:
    seed(db)


def principal_of(email: str) -> dict[str, str]:
    return {REPLAY_HEADER: hash_token(token_for(email))}


def test_recorded_principals_authenticate_only_in_the_replay_app(seeded_db) -> None:
    admin_email, user_email = USERS[0][0], USERS[1][0]
    with TestClient(create_replay_app()) as replay:
        assert replay.get("/users/me", headers=principal_of(user_email)).json()["email"] == (
            user_email
        )
        assert replay.get("/admin/users", headers=principal_of(admin_email)).status_code == 200
        assert replay.get("/admin/users", headers=principal_of(user_email)).status_code == 403
        assert replay.get("/users/me", headers={REPLAY_HEADER: "0" * 64}).status_code == 401
        assert replay.get("/users/me").status_code == 401

    with TestClient(create_app()) as production:
        assert production.get("/users/me", headers=principal_of(user_email)).status_code == 401


def test_replay_app_refuses_to_run_on_cloud_run(monkeypatch) -> None:
    monkeypatch.setenv("K_SERVICE", "shelf")
    with pytest.raises(RuntimeError, match="Cloud Run"):
        create_replay_app()


def test_replay_app_serves_each_request_at_its_recorded_time(seeded_db, db) -> None:
    headers = {**principal_of(USERS[1][0]), NOW_HEADER: "2026-09-30T08:15:00.250+00:00"}
    with TestClient(create_replay_app()) as replay:
        created = replay.post("/collections", json={"name": "Pinned"}, headers=headers).json()
        assert created["created_at"] == "2026-09-30T08:15:00+00:00"
        unpinned = replay.post(
            "/collections", json={"name": "Now"}, headers=principal_of(USERS[1][0])
        ).json()
    assert unpinned["created_at"] > "2026-10-01"
    with TestClient(create_app()) as production:
        token_headers = {
            "Authorization": f"Bearer {token_for(USERS[1][0])}",
            **{NOW_HEADER: "2000-01-01T00:00:00+00:00"},
        }
        ignored = production.post("/collections", json={"name": "X"}, headers=token_headers)
    assert ignored.json()["created_at"] > "2026-10-01"
