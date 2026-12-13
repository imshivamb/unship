"""Item lifecycle, end to end."""

from app.services.reading import estimate_read_minutes_by_chars
from app.services.urls import canonical_url
from tests.app.helpers import new_collection, new_item


def test_item_lifecycle(client, alice, db) -> None:
    cid = new_collection(client, alice)
    first = new_item(
        client, alice, cid, url="HTTPS://Example.com/Post/?utm_source=x&id=3#top", word_count=1000
    )
    assert (first["url"], first["read_minutes"]) == ("https://example.com/Post?id=3", 5)
    second = new_item(client, alice, cid, url="https://a.com/2", title="Second")

    patched = client.patch(f"/items/{first['id']}", json={"notes": "good"}, headers=alice).json()
    assert (patched["title"], patched["notes"]) == ("A", "good")
    read = client.post(f"/items/{first['id']}/read", headers=alice).json()
    again = client.post(f"/items/{first['id']}/read", headers=alice).json()
    assert read["read_at"] and again["read_at"] == read["read_at"]

    listed = client.get(f"/collections/{cid}/items", headers=alice).json()
    assert [i["id"] for i in listed] == [second["id"], first["id"]]
    unread = client.get(f"/collections/{cid}/items?unread=true", headers=alice).json()
    assert [i["id"] for i in unread] == [second["id"]]

    assert client.delete(f"/items/{second['id']}", headers=alice).status_code == 204
    assert client.get(f"/items/{second['id']}", headers=alice).status_code == 404
    trashed = db.execute("SELECT deleted_at FROM items WHERE id = ?", (second["id"],)).fetchone()
    assert trashed["deleted_at"] is not None
    assert client.get(f"/collections/{cid}", headers=alice).json()["item_count"] == 1


def test_other_users_items_are_invisible(client, alice, bob) -> None:
    cid = new_collection(client, alice)
    item = new_item(client, alice, cid)
    assert client.get(f"/items/{item['id']}", headers=bob).status_code == 404
    assert (
        client.post(f"/items/{item['id']}/tags", json={"name": "x"}, headers=bob).status_code == 404
    )
    body = {"url": "https://x.y", "title": "x"}
    assert client.post(f"/collections/{cid}/items", json=body, headers=bob).status_code == 404


def test_url_and_reading_helpers() -> None:
    assert canonical_url("HTTPS://A.com/X/?q=1#f") == "https://a.com/x"
    assert estimate_read_minutes_by_chars("x" * 3001) == 3
