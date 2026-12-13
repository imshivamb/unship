"""Pocket import, end to end."""

from tests.app.helpers import new_collection, new_item

EXPORT = """<!DOCTYPE html><html><body><h1>Unread</h1><ul>
<li><a href="https://a.com/1" time_added="1600000000" tags="python,web">First post</a></li>
<li><a href="https://a.com/2" time_added="1600000001" tags="">Second</a></li>
<li><a href="https://a.com/3" time_added="1600000002" tags="">  </a></li>
</ul></body></html>"""


def test_import_skips_existing_urls_and_keeps_tags(client, alice, bob) -> None:
    cid = new_collection(client, alice)
    new_item(client, alice, cid, url="https://a.com/2", title="Already here")
    body = {"collection_id": cid, "html": EXPORT}
    assert client.post("/imports/pocket", json=body, headers=bob).status_code == 404

    resp = client.post("/imports/pocket", json=body, headers=alice)
    assert resp.json() == {"imported": 2, "skipped": 1}
    items = {i["url"]: i for i in client.get(f"/collections/{cid}/items", headers=alice).json()}
    assert items["https://a.com/1"]["tags"] == ["python", "web"]
    assert items["https://a.com/3"]["title"] == "https://a.com/3"
