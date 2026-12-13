"""Share links, end to end."""

from tests.app.helpers import new_collection, new_item


def test_share_link_gives_public_read_only_view(client, alice, bob) -> None:
    cid = new_collection(client, alice, "Team picks")
    item = new_item(client, alice, cid, title="Good post", notes="private note")
    client.post(f"/items/{item['id']}/tags", json={"name": "infra"}, headers=alice)
    assert client.post(f"/collections/{cid}/share", headers=bob).status_code == 404

    link = client.post(f"/collections/{cid}/share", headers=alice)
    assert link.status_code == 201
    assert client.get(link.json()["path"]).json() == {
        "name": "Team picks",
        "description": "",
        "owner": "alice",
        "items": [{"url": "https://example.com/a", "title": "Good post", "tags": ["infra"]}],
    }
    assert client.get("/shared/nope").status_code == 404
