"""Small helpers for building test data through the API."""


def new_collection(client, headers, name: str = "Reading") -> int:
    """Create a collection and return its id."""
    return client.post("/collections", json={"name": name}, headers=headers).json()["id"]


def new_item(client, headers, cid: int, **fields) -> dict:
    """Save an item into a collection and return it."""
    body = {"url": "https://example.com/a", "title": "A"} | fields
    return client.post(f"/collections/{cid}/items", json=body, headers=headers).json()
