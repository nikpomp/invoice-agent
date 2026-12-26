"""Deterministic checks. The LLM never decides whether an invoice is valid."""
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.extract import InvoiceFields, ungrounded_fields
from app.models import Invoice, PurchaseOrder

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
ROUNDING = Decimal("1.00")


def gstin_check_digit(first14: str) -> str:
    total = 0
    for i, char in enumerate(first14):
        product = ALPHABET.index(char) * (1 + i % 2)
        total += product // 36 + product % 36
    return ALPHABET[(36 - total % 36) % 36]


def valid_gstin(gstin: str) -> bool:
    return len(gstin) == 15 and all(c in ALPHABET for c in gstin) and gstin_check_digit(gstin[:14]) == gstin[14]


def issue(code: str, message: str) -> dict:
    return {"code": code, "message": message}


def find_issues(db: Session, f: InvoiceFields, text: str, invoice_id: int | None = None) -> list[dict]:
    issues = [issue("missing_field", f"Could not read {name.replace('_', ' ')}")
              for name in InvoiceFields.model_fields if getattr(f, name) is None]
    issues += [issue("not_in_document", f"{name.replace('_', ' ')} does not appear in the PDF text")
               for name in ungrounded_fields(f, text)]

    if f.vendor_gstin and not valid_gstin(f.vendor_gstin):
        issues.append(issue("invalid_gstin", "Vendor GSTIN fails its checksum"))
    if f.total is not None and f.total <= 0:
        issues.append(issue("invalid_total", "Total must be more than zero"))
    if None not in (f.subtotal, f.tax, f.total) and abs(f.subtotal + f.tax - f.total) > ROUNDING:
        issues.append(issue("arithmetic", f"Subtotal {f.subtotal} + tax {f.tax} does not equal total {f.total}"))

    if f.invoice_number and f.vendor_gstin:
        duplicate = select(Invoice.id).where(
            Invoice.invoice_number == f.invoice_number,
            Invoice.vendor_gstin == f.vendor_gstin,
            Invoice.status != "rejected",
        )
        if invoice_id is not None:
            duplicate = duplicate.where(Invoice.id != invoice_id)
        if (other := db.scalar(duplicate.limit(1))) is not None:
            issues.append(issue("duplicate", f"Same vendor and invoice number as invoice {other}"))

    if f.po_number:
        po = db.get(PurchaseOrder, f.po_number)
        if po is None:
            issues.append(issue("unknown_po", f"{f.po_number} does not exist"))
        else:
            if f.vendor_gstin and po.vendor_gstin != f.vendor_gstin:
                issues.append(issue("vendor_mismatch", f"{po.po_number} belongs to {po.vendor_name}"))
            if f.total is not None and po.billed + f.total > po.total + ROUNDING:
                issues.append(issue("over_po", f"Exceeds the {po.total - po.billed} left on {po.po_number}"))
    return issues
