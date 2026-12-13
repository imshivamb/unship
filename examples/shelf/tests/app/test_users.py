"""Sign-up and bearer-token auth, end to end."""

import pytest

from app.auth import hash_token


def test_sign_up_then_authenticate(client) -> None:
    resp = client.post("/users", json={"email": "New@Example.com", "name": "New"})
    assert resp.status_code == 201
    body = resp.json()
    me = client.get("/users/me", headers={"Authorization": f"Bearer {body['token']}"}).json()
    assert (me["id"], me["email"]) == (body["id"], "new@example.com")
    assert "token" not in me
    dup = client.post("/users", json={"email": "NEW@example.com", "name": "Again"})
    assert dup.status_code == 409


def test_only_token_hashes_are_stored(client, db) -> None:
    token = client.post("/users", json={"email": "h@example.com", "name": "H"}).json()["token"]
    row = db.execute("SELECT token_hash FROM users WHERE email = 'h@example.com'").fetchone()
    assert row["token_hash"] == hash_token(token)
    assert token not in "\n".join(db.iterdump())


@pytest.mark.parametrize("header", [None, "", "Bearer", "Basic abc", "Bearer nope"])
def test_bad_auth_headers_are_rejected(client, alice, header) -> None:
    headers = {} if header is None else {"Authorization": header}
    assert client.get("/users/me", headers=headers).status_code == 401
