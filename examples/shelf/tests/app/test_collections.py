"""Collection lifecycle and ownership, end to end."""


def test_collection_lifecycle(client, alice) -> None:
    created = client.post(
        "/collections", json={"name": "Infra", "description": "ops"}, headers=alice
    ).json()
    cid = created["id"]
    assert client.get("/collections", headers=alice).json() == [created]
    patched = client.patch(f"/collections/{cid}", json={"name": "Platform"}, headers=alice).json()
    assert (patched["name"], patched["description"]) == ("Platform", "ops")
    assert client.delete(f"/collections/{cid}", headers=alice).status_code == 204
    assert client.get(f"/collections/{cid}", headers=alice).status_code == 404


def test_other_users_collections_are_invisible(client, alice, bob) -> None:
    cid = client.post("/collections", json={"name": "Mine"}, headers=alice).json()["id"]
    assert client.get(f"/collections/{cid}", headers=bob).status_code == 404
    assert client.delete(f"/collections/{cid}", headers=bob).status_code == 404
    assert client.get("/collections", headers=bob).json() == []
