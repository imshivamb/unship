"""Collection exports in JSON, CSV and Excel formats."""

import csv
import io
import sqlite3

from fastapi import APIRouter, Response

from app.auth import CurrentUser, Db
from app.routes.collections import collection_out, get_owned_collection
from app.routes.items import item_tags
from app.services.spreadsheets import EXPORT_COLUMNS, build_workbook

router = APIRouter(tags=["export"])

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
FORMULA_PREFIXES = ("=", "+", "-", "@")


def export_rows(db: sqlite3.Connection, collection_id: int) -> list[dict]:
    """Flat rows for every live item in a collection, oldest first."""
    rows = db.execute(
        "SELECT * FROM items WHERE collection_id = ? AND deleted_at IS NULL"
        " ORDER BY created_at, id",
        (collection_id,),
    ).fetchall()
    return [
        {
            "url": r["url"],
            "title": r["title"],
            "notes": r["notes"],
            "tags": ",".join(item_tags(db, r["id"])),
            "read_at": r["read_at"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


def neutralize_formula(value: str) -> str:
    """Prefix a quote so spreadsheet apps show the text instead of evaluating it."""
    return "'" + value


def csv_cell(value: str | None) -> str:
    """A CSV-safe cell: user text that starts like a formula is neutralized."""
    text = value or ""
    return neutralize_formula(text) if text.startswith(FORMULA_PREFIXES) else text


def attachment(filename: str) -> dict[str, str]:
    """Content-Disposition header that makes browsers download the response."""
    return {"Content-Disposition": f'attachment; filename="{filename}"'}


@router.get("/collections/{collection_id}/export.json")
def export_json(collection_id: int, user: CurrentUser, db: Db) -> dict:
    """The collection and its items as JSON."""
    collection = get_owned_collection(db, collection_id, user)
    return {
        "collection": collection_out(collection).model_dump(),
        "items": export_rows(db, collection_id),
    }


@router.get("/collections/{collection_id}/export.csv")
def export_csv(collection_id: int, user: CurrentUser, db: Db) -> Response:
    """The collection's items as CSV."""
    get_owned_collection(db, collection_id, user)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=EXPORT_COLUMNS)
    writer.writeheader()
    for row in export_rows(db, collection_id):
        writer.writerow({column: csv_cell(row[column]) for column in EXPORT_COLUMNS})
    return Response(
        buffer.getvalue(),
        media_type="text/csv",
        headers=attachment(f"collection-{collection_id}.csv"),
    )


@router.get("/collections/{collection_id}/export.xlsx")
def export_xlsx(collection_id: int, user: CurrentUser, db: Db) -> Response:
    """The collection's items as an Excel workbook."""
    collection = get_owned_collection(db, collection_id, user)
    content = build_workbook(collection["name"], export_rows(db, collection_id))
    return Response(
        content, media_type=XLSX_TYPE, headers=attachment(f"collection-{collection_id}.xlsx")
    )
