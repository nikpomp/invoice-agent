import hashlib
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.checks import find_issues
from app.extract import InvoiceFields, extract, pdf_text
from app.llm import LLMClient
from app.models import AuditEvent, Invoice, LedgerEntry, PurchaseOrder

FIELDS = list(InvoiceFields.model_fields)
# A reviewer can override a judgement call, but these make a posting wrong.
BLOCKING = {"duplicate", "unknown_po", "invalid_total"}


class Conflict(Exception):
    pass


def fields_of(invoice: Invoice) -> InvoiceFields:
    return InvoiceFields.model_construct(**{name: getattr(invoice, name) for name in FIELDS})


def ingest(db: Session, filename: str, content: bytes, llm: LLMClient | None, actor: str) -> Invoice:
    digest = hashlib.sha256(content).hexdigest()
    if existing := db.scalar(select(Invoice.id).where(Invoice.sha256 == digest)):
        raise Conflict(f"This file was already uploaded as invoice {existing}")
    text = pdf_text(content).replace("\x00", "")
    fields, extractor = extract(text, llm)
    invoice = Invoice(filename=filename[:255], sha256=digest, text=text, extractor=extractor,
                      issues=find_issues(db, fields, text), **fields.model_dump())
    db.add(invoice)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict("This file was already uploaded") from exc
    db.add(AuditEvent(invoice_id=invoice.id, actor=actor, action="uploaded", note=extractor))
    db.commit()
    return invoice


def _open_invoice(db: Session, invoice_id: int) -> Invoice | None:
    """Load and lock an invoice that is still waiting for a decision."""
    invoice = db.scalar(select(Invoice).where(Invoice.id == invoice_id).with_for_update())
    if invoice and invoice.status != "needs_review":
        raise Conflict(f"Invoice is already {invoice.status}")
    return invoice


def correct(db: Session, invoice_id: int, changes: dict[str, str | date | Decimal | None], actor: str) -> Invoice | None:
    invoice = _open_invoice(db, invoice_id)
    if invoice is None:
        return None
    before = {name: str(getattr(invoice, name)) for name in changes}
    for name, value in changes.items():
        setattr(invoice, name, value)
    invoice.issues = find_issues(db, fields_of(invoice), invoice.text, invoice.id)
    invoice.investigation = None
    note = "; ".join(f"{name}: {before[name]} -> {value}" for name, value in changes.items())
    db.add(AuditEvent(invoice_id=invoice.id, actor=actor, action="corrected", note=note))
    db.commit()
    return invoice


def approve(db: Session, invoice_id: int, note: str, actor: str) -> Invoice | None:
    invoice = _open_invoice(db, invoice_id)
    if invoice is None:
        return None
    # Lock the PO so two approvals cannot both spend the same remaining amount.
    po = db.get(PurchaseOrder, invoice.po_number, with_for_update=True) if invoice.po_number else None
    invoice.issues = find_issues(db, fields_of(invoice), invoice.text, invoice.id)
    codes = {i["code"] for i in invoice.issues}
    if invoice.total is None or codes & BLOCKING:
        raise Conflict("Fix or reject this invoice first: " + "; ".join(i["message"] for i in invoice.issues))
    if codes and not note.strip():
        raise Conflict("This invoice has open issues. Add a note explaining the approval")
    if po:
        po.billed += invoice.total
    invoice.status = "approved"
    db.add(LedgerEntry(invoice_id=invoice.id, po_number=invoice.po_number, amount=invoice.total))
    db.add(AuditEvent(invoice_id=invoice.id, actor=actor, action="approved", note=note))
    db.commit()
    return invoice


def reject(db: Session, invoice_id: int, note: str, actor: str) -> Invoice | None:
    invoice = _open_invoice(db, invoice_id)
    if invoice is None:
        return None
    if not note.strip():
        raise Conflict("Add a reason for rejecting this invoice")
    invoice.status = "rejected"
    db.add(AuditEvent(invoice_id=invoice.id, actor=actor, action="rejected", note=note))
    db.commit()
    return invoice
