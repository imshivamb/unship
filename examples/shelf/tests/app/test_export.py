"""Collection exports in every format, end to end."""

import csv
import io

import pytest
from openpyxl import load_workbook

from tests.app.helpers import new_collection, new_item


@pytest.fixture
def cid(client, alice) -> int:
    cid = new_collection(client, alice, "Infra")
    first = new_item(client, alice, cid, title="One", url="https://a.com/1")
    new_item(client, alice, cid, title="Two", url="https://a.com/2", notes="n")
    client.post(f"/items/{first['id']}/tags", json={"name": "ops"}, headers=alice)
    return cid


def test_export_json_and_csv(client, alice, cid) -> None:
    body = client.get(f"/collections/{cid}/export.json", headers=alice).json()
    assert body["collection"]["name"] == "Infra"
    assert [(r["title"], r["tags"]) for r in body["items"]] == [("One", "ops"), ("Two", "")]

    resp = client.get(f"/collections/{cid}/export.csv", headers=alice)
    assert "attachment" in resp.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(resp.text)))
    assert [(r["url"], r["notes"], r["tags"]) for r in rows] == [
        ("https://a.com/1", "", "ops"),
        ("https://a.com/2", "n", ""),
    ]


def test_export_xlsx(client, alice, cid) -> None:
    resp = client.get(f"/collections/{cid}/export.xlsx", headers=alice)
    sheet = load_workbook(io.BytesIO(resp.content)).active
    values = [[c.value for c in row] for row in sheet.iter_rows()]
    assert (sheet.title, values[0][:2]) == ("Infra", ["url", "title"])
    assert [v[1] for v in values[1:]] == ["One", "Two"]


def test_exports_are_owner_only(client, bob, cid) -> None:
    for fmt in ("json", "csv", "xlsx"):
        assert client.get(f"/collections/{cid}/export.{fmt}", headers=bob).status_code == 404


def test_csv_export_neutralizes_formulas(client, alice) -> None:
    cid = new_collection(client, alice)
    new_item(client, alice, cid, title='=HYPERLINK("http://evil")', notes="@SUM(A1)")
    rows = list(
        csv.DictReader(
            io.StringIO(client.get(f"/collections/{cid}/export.csv", headers=alice).text)
        )
    )
    assert rows[0]["title"] == '\'=HYPERLINK("http://evil")'
    assert rows[0]["notes"] == "'@SUM(A1)"
    assert rows[0]["url"] == "https://example.com/a"
