from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.models import LedgerEntry, PurchaseOrder, SessionLocal


def codes(response):
    return {i["code"] for i in response.json()["issues"]}


def ledger_count():
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(LedgerEntry))


def test_clean_invoice_waits_for_a_person_then_posts(client, record, add_po, upload):
    add_po(record)
    invoice = upload(record).json()
    assert invoice["issues"] == [] and invoice["status"] == "needs_review"
    assert ledger_count() == 0
    assert client.post(f"/invoices/{invoice['id']}/approve", json={}).json()["status"] == "approved"
    assert ledger_count() == 1
    with SessionLocal() as db:
        assert db.get(PurchaseOrder, record["po_number"]).billed == record["total"]
    trail = client.get(f"/invoices/{invoice['id']}/audit").json()
    assert [(e["actor"], e["action"]) for e in trail] == [("asha", "uploaded"), ("asha", "approved")]


@pytest.mark.parametrize("po_changes, expected", [
    ({"total": "10.00"}, "over_po"),
    ({"vendor_gstin": "29ABCDE1234F1Z5"}, "vendor_mismatch"),
])
def test_po_problems_are_flagged_and_need_a_note(client, record, add_po, upload, po_changes, expected):
    add_po(record, **po_changes)
    response = upload(record)
    assert expected in codes(response)
    url = f"/invoices/{response.json()['id']}/approve"
    assert client.post(url, json={}).status_code == 409
    assert client.post(url, json={"note": "Agreed by phone"}).status_code == 200


def test_unknown_po_cannot_be_approved_even_with_a_note(client, record, upload):
    response = upload(record)
    assert codes(response) == {"unknown_po"}
    assert client.post(f"/invoices/{response.json()['id']}/approve", json={"note": "please"}).status_code == 409
    assert ledger_count() == 0


def test_same_file_is_refused_and_same_number_is_flagged(record, add_po, upload):
    add_po(record, total="99999999.00")
    assert upload(record).status_code == 201
    assert upload(record).status_code == 409
    assert "duplicate" in codes(upload(record, layout="b"))


def test_wrong_total_is_flagged(record, add_po, upload):
    add_po(record, total="99999999.00")
    assert "arithmetic" in codes(upload({**record, "total": record["total"] + 500}))


def test_correction_rechecks_the_invoice_and_is_audited(client, record, add_po, upload):
    add_po(record)
    invoice = upload({**record, "po_number": "PO-1"}).json()
    fixed = client.patch(f"/invoices/{invoice['id']}", json={"po_number": record["po_number"]})
    # The corrected number is not printed on the PDF, so that stays visible.
    assert codes(fixed) == {"not_in_document"}
    note = client.get(f"/invoices/{invoice['id']}/audit").json()[-1]["note"]
    assert note == f"po_number: PO-1 -> {record['po_number']}"
    assert client.patch(f"/invoices/{invoice['id']}", json={"total": "abc"}).status_code == 422


def test_decided_invoice_cannot_change(client, record, add_po, upload):
    add_po(record)
    url = f"/invoices/{upload(record).json()['id']}"
    assert client.post(f"{url}/reject", json={}).status_code == 409
    assert client.post(f"{url}/reject", json={"note": "Wrong goods"}).status_code == 200
    assert client.post(f"{url}/approve", json={}).status_code == 409
    assert client.patch(url, json={"total": "1.00"}).status_code == 409


def test_parallel_approvals_post_once(client, record, add_po, upload):
    add_po(record)
    url = f"/invoices/{upload(record).json()['id']}/approve"
    with ThreadPoolExecutor(8) as pool:
        statuses = sorted(r.status_code for r in pool.map(lambda _: client.post(url, json={}), range(8)))
    assert statuses == [200] + [409] * 7
    assert ledger_count() == 1


def test_two_invoices_cannot_both_spend_the_same_po(client, record, add_po, upload):
    add_po(record)
    ids = [upload({**record, "invoice_number": f"INV/26-{n}"}).json()["id"] for n in (111, 222)]
    with ThreadPoolExecutor(2) as pool:
        statuses = sorted(r.status_code for r in pool.map(lambda i: client.post(f"/invoices/{i}/approve", json={}), ids))
    assert statuses == [200, 409]


def test_access_and_bad_files(client):
    assert client.get("/invoices", headers={"X-API-Key": "wrong"}).status_code == 401
    bad = client.post("/invoices", files={"file": ("x.pdf", b"not a pdf", "application/pdf")})
    assert bad.status_code == 422
    big = client.post("/invoices", files={"file": ("x.pdf", b"0" * (5 * 1024 * 1024 + 1), "application/pdf")})
    assert big.status_code == 413
    assert client.get("/invoices/999/audit").status_code == 404
