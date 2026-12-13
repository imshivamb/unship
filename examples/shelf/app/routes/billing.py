"""Billing: invoice listing for admins and the payment provider's webhook."""

import hashlib
import hmac
import json
import os
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request, status
from pydantic import BaseModel

from app.auth import AdminUser, Db
from app.db import utcnow

router = APIRouter(tags=["billing"])

EVENT_STATUSES = {"invoice.paid": "paid", "invoice.payment_failed": "failed"}


class Invoice(BaseModel):
    id: int
    user_id: int
    amount_cents: int
    currency: str
    status: str
    issued_at: str


class WebhookAck(BaseModel):
    received: bool
    duplicate: bool


@router.get("/admin/billing/invoices")
def list_invoices(_: AdminUser, db: Db, status_filter: str | None = None) -> list[Invoice]:
    """All invoices, newest first, optionally filtered by status."""
    sql, params = "SELECT * FROM invoices", ()
    if status_filter:
        sql, params = sql + " WHERE status = ?", (status_filter,)
    rows = db.execute(sql + " ORDER BY issued_at DESC, id DESC", params).fetchall()
    return [Invoice(**dict(r)) for r in rows]


def verify_signature(secret: str, body: bytes, signature: str) -> bool:
    """Check the provider's hex HMAC-SHA256 signature of the raw request body."""
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


@router.post("/webhooks/payments")
async def payment_webhook(
    request: Request, db: Db, x_signature: Annotated[str, Header()] = ""
) -> WebhookAck:
    """Record a payment event from the provider and update the invoice it refers to."""
    secret = os.environ.get("SHELF_WEBHOOK_SECRET")
    if not secret:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Webhook not configured")
    body = await request.body()
    if not verify_signature(secret, body, x_signature):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Bad signature")
    event = json.loads(body)
    seen = db.execute(
        "SELECT 1 FROM payment_events WHERE provider_event_id = ?", (event["id"],)
    ).fetchone()
    if seen:
        return WebhookAck(received=True, duplicate=True)
    invoice_id = event.get("invoice_id")
    db.execute(
        "INSERT INTO payment_events (provider_event_id, type, invoice_id, received_at)"
        " VALUES (?, ?, ?, ?)",
        (event["id"], event["type"], invoice_id, utcnow()),
    )
    if event["type"] in EVENT_STATUSES and invoice_id is not None:
        db.execute(
            "UPDATE invoices SET status = ? WHERE id = ?",
            (EVENT_STATUSES[event["type"]], invoice_id),
        )
    return WebhookAck(received=True, duplicate=False)
