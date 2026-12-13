"""Admin and billing routes, including the payment provider webhook, end to end."""

import hashlib
import hmac
import json

import pytest

from app.db import utcnow

SECRET = "whsec_test"


@pytest.mark.parametrize("path", ["/admin/users", "/admin/billing/invoices"])
def test_admin_routes_are_admin_only(client, alice, path) -> None:
    assert client.get(path, headers=alice).status_code == 403
    assert client.get(path).status_code == 401


def test_admin_users_lists_everyone(client, admin, alice) -> None:
    rows = client.get("/admin/users", headers=admin).json()
    assert [(r["email"], r["is_admin"]) for r in rows] == [
        ("ops@example.com", True),
        ("alice@example.com", False),
    ]


def post_event(client, event: dict, secret: str = SECRET):
    body = json.dumps(event).encode()
    sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/webhooks/payments", content=body, headers={"X-Signature": sig})


def test_webhook_pays_invoice_once_and_rejects_forgeries(
    client, admin, alice, db, monkeypatch
) -> None:
    monkeypatch.setenv("SHELF_WEBHOOK_SECRET", SECRET)
    invoice_id = db.execute(
        "INSERT INTO invoices (user_id, amount_cents, currency, status, issued_at)"
        " VALUES (2, 1200, 'usd', 'open', ?)",
        (utcnow(),),
    ).lastrowid
    db.commit()
    event = {"id": "evt_1", "type": "invoice.paid", "invoice_id": invoice_id}

    assert post_event(client, event, secret="forged").status_code == 401
    assert post_event(client, event).json() == {"received": True, "duplicate": False}
    assert post_event(client, event).json() == {"received": True, "duplicate": True}
    paid = client.get("/admin/billing/invoices?status_filter=paid", headers=admin).json()
    assert [i["id"] for i in paid] == [invoice_id]
