"""Tagging, end to end."""

from tests.app.helpers import new_collection, new_item


def test_tags_are_normalized_idempotent_and_counted_per_user(client, alice, bob) -> None:
    cid = new_collection(client, alice)
    one, two = new_item(client, alice, cid), new_item(client, alice, cid, url="https://a.com/2")
    client.post(f"/items/{one['id']}/tags", json={"name": " Go "}, headers=alice)
    resp = client.post(f"/items/{one['id']}/tags", json={"name": "go"}, headers=alice)
    assert resp.json()["tags"] == ["go"]
    client.post(f"/items/{one['id']}/tags", json={"name": "rust"}, headers=alice)
    client.post(f"/items/{two['id']}/tags", json={"name": "go"}, headers=alice)
    client.delete(f"/items/{two['id']}", headers=alice)
    bob_item = new_item(client, bob, new_collection(client, bob))
    client.post(f"/items/{bob_item['id']}/tags", json={"name": "go"}, headers=bob)

    assert client.get("/tags", headers=alice).json() == [
        {"name": "go", "count": 1},
        {"name": "rust", "count": 1},
    ]
