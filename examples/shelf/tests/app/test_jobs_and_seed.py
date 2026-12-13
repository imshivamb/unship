"""Nightly job and seed data, run the way production runs them."""

import pytest
from fastapi.testclient import TestClient

from app import seed as seed_module
from app.db import connect
from app.jobs import nightly
from app.main import create_app
from tests.app.helpers import new_collection, new_item


def test_nightly_purges_old_trash_and_orphan_tags(client, alice, db, db_path) -> None:
    cid = new_collection(client, alice)
    old, recent, live = (new_item(client, alice, cid, url=f"https://a.com/{n}") for n in range(3))
    client.post(f"/items/{live['id']}/tags", json={"name": "kept"}, headers=alice)
    client.post(f"/items/{old['id']}/tags", json={"name": "orphaned"}, headers=alice)
    client.delete(f"/items/{recent['id']}", headers=alice)
    db.execute(
        "UPDATE items SET deleted_at = '2020-01-01T00:00:00+00:00' WHERE id = ?", (old["id"],)
    )
    db.commit()

    assert nightly.main(["--db", str(db_path)]) == {"items_purged": 1, "tags_pruned": 1}
    assert {r[0] for r in db.execute("SELECT id FROM items")} == {recent["id"], live["id"]}
    assert [r[0] for r in db.execute("SELECT name FROM tags")] == ["kept"]


def test_seed_is_deterministic_and_tokens_work(tmp_path, monkeypatch) -> None:
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    seed_module.main(["--db", str(a)])
    seed_module.main(["--db", str(b)])
    seed_module.main(["--db", str(tmp_path / "c.db"), "--rng-seed", "8"])
    with connect(a) as ca, connect(b) as cb, connect(tmp_path / "c.db") as cc:
        dump = list(ca.iterdump())
        assert dump == list(cb.iterdump())
        assert dump != list(cc.iterdump())
    raw_tokens = [seed_module.token_for(email) for email, _, _ in seed_module.USERS]
    assert not any(token in line for token in raw_tokens for line in dump)

    monkeypatch.setenv("SHELF_DB", str(a))
    email = seed_module.USERS[1][0]
    headers = {"Authorization": f"Bearer {seed_module.token_for(email)}"}
    with TestClient(create_app()) as client:
        assert client.get("/users/me", headers=headers).json()["email"] == email
        assert len(client.get("/collections", headers=headers).json()) >= 2


def test_seed_tokens_need_a_real_key_on_cloud_run(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("SHELF_SEED_KEY", raising=False)
    dev_token = seed_module.token_for("a@b.c")
    monkeypatch.setenv("SHELF_SEED_KEY", "k2")
    assert seed_module.token_for("a@b.c") != dev_token
    assert seed_module.share_token_for(1) != seed_module.token_for("a@b.c")

    monkeypatch.setenv("K_SERVICE", "shelf")
    assert seed_module.token_for("a@b.c")  # a real key is fine on Cloud Run
    monkeypatch.delenv("SHELF_SEED_KEY")
    with pytest.raises(RuntimeError, match="SHELF_SEED_KEY"):
        seed_module.main(["--db", str(tmp_path / "s.db")])
