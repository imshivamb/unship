"""Search ranking on both branches of search_ranking_v2, with the flag config pinned."""

import json

import pytest

from tests.app.helpers import new_collection, new_item


@pytest.fixture
def seeded(client, alice, db) -> dict[str, int]:
    """An older title match, a newer notes-only match, and a non-match."""
    cid = new_collection(client, alice)
    ids = {
        "title_hit": new_item(client, alice, cid, url="https://a.com/1", title="Kafka in practice"),
        "notes_hit": new_item(
            client, alice, cid, url="https://a.com/2", title="Queues", notes="kafka"
        ),
        "miss": new_item(client, alice, cid, url="https://a.com/3", title="Unrelated"),
    }
    db.execute(
        "UPDATE items SET created_at = '2026-01-01T00:00:00+00:00' WHERE id = ?",
        (ids["title_hit"]["id"],),
    )
    db.commit()
    return {k: v["id"] for k, v in ids.items()}


def result_ids(client, headers, q: str = "kafka") -> list[int]:
    return [i["id"] for i in client.get(f"/search?q={q}", headers=headers).json()]


@pytest.fixture
def flags(tmp_path, monkeypatch):
    """Pin the flag config for one test instead of reading the shipped app/flags.json."""

    def use(config: dict) -> None:
        path = tmp_path / "flags.json"
        path.write_text(json.dumps(config))
        monkeypatch.setenv("SHELF_FLAGS_FILE", str(path))

    return use


@pytest.mark.parametrize(
    ("config", "order"),
    [
        ({"search_ranking_v2": True}, ["title_hit", "notes_hit"]),  # relevance
        ({"search_ranking_v2": False}, ["notes_hit", "title_hit"]),  # newest first
        ({}, ["notes_hit", "title_hit"]),  # unset: the code default (off)
    ],
)
def test_ranking_on_each_branch(client, alice, bob, seeded, flags, config, order) -> None:
    flags(config)
    assert result_ids(client, alice) == [seeded[key] for key in order]
    assert result_ids(client, bob) == []


def test_search_matches_tags_and_respects_limit(client, alice, seeded, flags) -> None:
    flags({"search_ranking_v2": True})
    client.post(f"/items/{seeded['miss']}/tags", json={"name": "streaming"}, headers=alice)
    assert result_ids(client, alice, "stream") == [seeded["miss"]]
    assert len(client.get("/search?q=a&limit=1", headers=alice).json()) == 1
