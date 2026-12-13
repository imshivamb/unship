"""Spreadsheet exports."""

from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Font

EXPORT_COLUMNS = ("url", "title", "notes", "tags", "read_at", "created_at")


def build_workbook(collection_name: str, rows: list[dict]) -> bytes:
    """Render export rows as an .xlsx file with a bold header row."""
    book = Workbook()
    sheet = book.active
    sheet.title = collection_name[:31] or "Items"
    sheet.append(EXPORT_COLUMNS)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in rows:
        sheet.append([row[col] or "" for col in EXPORT_COLUMNS])
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()
