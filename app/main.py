from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from secrets import compare_digest

from fastapi import Depends, FastAPI, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import agent, service
from app.config import get_settings
from app.extract import InvoiceFields, UnreadableInvoice
from app.llm import LLMClient, LLMError, get_llm
from app.models import AuditEvent, Base, Invoice, PurchaseOrder, SessionLocal, engine

MAX_BYTES = 5 * 1024 * 1024


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(engine)
    yield


app = FastAPI(title="Invoice Agent", lifespan=lifespan)


def get_db():
    with SessionLocal() as db:
        yield db


def reviewer(x_api_key: str = Header(default="")) -> str:
    for key, name in get_settings().reviewers.items():
        if compare_digest(key.encode(), x_api_key.encode()):
            return name
    raise HTTPException(401, "Missing or unknown API key")


class InvoiceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    filename: str
    status: str
    extractor: str
    invoice_number: str | None
    invoice_date: date | None
    vendor_gstin: str | None
    po_number: str | None
    subtotal: Decimal | None
    tax: Decimal | None
    total: Decimal | None
    issues: list[dict]
    investigation: dict | None


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    actor: str
    action: str
    note: str
    created_at: datetime


class PurchaseOrderIn(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    po_number: str
    vendor_name: str
    vendor_gstin: str
    total: Decimal


class Decision(BaseModel):
    note: str = ""


def found(invoice: Invoice | None) -> Invoice:
    if invoice is None:
        raise HTTPException(404, "Invoice not found")
    return invoice


@app.exception_handler(service.Conflict)
def _conflict(_, exc):
    return JSONResponse({"detail": str(exc)}, 409)


@app.exception_handler(UnreadableInvoice)
def _unreadable(_, exc):
    return JSONResponse({"detail": str(exc)}, 422)


@app.exception_handler(LLMError)
def _llm(_, exc):
    return JSONResponse({"detail": str(exc)}, 502)


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(Path(__file__).parent / "index.html")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/purchase-orders", status_code=201)
def add_purchase_order(body: PurchaseOrderIn, db: Session = Depends(get_db), _: str = Depends(reviewer)) -> PurchaseOrderIn:
    if db.get(PurchaseOrder, body.po_number):
        raise HTTPException(409, "Purchase order already exists")
    db.add(PurchaseOrder(**body.model_dump()))
    db.commit()
    return body


@app.post("/invoices", status_code=201, response_model=InvoiceOut)
def upload(file: UploadFile, db: Session = Depends(get_db), actor: str = Depends(reviewer),
           llm: LLMClient | None = Depends(get_llm)):
    content = file.file.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise HTTPException(413, "File is larger than 5 MB")
    return service.ingest(db, file.filename or "invoice.pdf", content, llm, actor)


@app.get("/invoices", response_model=list[InvoiceOut])
def list_invoices(status: str | None = None, db: Session = Depends(get_db), _: str = Depends(reviewer)):
    query = select(Invoice).order_by(Invoice.id.desc()).limit(100)
    return db.scalars(query.where(Invoice.status == status) if status else query).all()


@app.get("/invoices/{invoice_id}/audit", response_model=list[AuditOut])
def audit(invoice_id: int, db: Session = Depends(get_db), _: str = Depends(reviewer)):
    found(db.get(Invoice, invoice_id))
    return db.scalars(select(AuditEvent).where(AuditEvent.invoice_id == invoice_id).order_by(AuditEvent.id)).all()


@app.patch("/invoices/{invoice_id}", response_model=InvoiceOut)
def correct(invoice_id: int, body: InvoiceFields, db: Session = Depends(get_db), actor: str = Depends(reviewer)):
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(422, "No fields to change")
    if unreadable := [name for name, value in changes.items() if value is None]:
        raise HTTPException(422, f"Not a valid value: {', '.join(unreadable)}")
    return found(service.correct(db, invoice_id, changes, actor))


@app.post("/invoices/{invoice_id}/investigate", response_model=InvoiceOut)
def investigate(invoice_id: int, db: Session = Depends(get_db), actor: str = Depends(reviewer),
                llm: LLMClient | None = Depends(get_llm)):
    invoice = found(db.get(Invoice, invoice_id))
    if llm is None:
        raise HTTPException(503, "No LLM is configured")
    invoice.investigation = agent.investigate(db, invoice, llm)
    db.add(AuditEvent(invoice_id=invoice.id, actor=f"agent for {actor}", action="investigated",
                      note=invoice.investigation["recommendation"]))
    db.commit()
    return invoice


@app.post("/invoices/{invoice_id}/approve", response_model=InvoiceOut)
def approve(invoice_id: int, body: Decision, db: Session = Depends(get_db), actor: str = Depends(reviewer)):
    return found(service.approve(db, invoice_id, body.note, actor))


@app.post("/invoices/{invoice_id}/reject", response_model=InvoiceOut)
def reject(invoice_id: int, body: Decision, db: Session = Depends(get_db), actor: str = Depends(reviewer)):
    return found(service.reject(db, invoice_id, body.note, actor))
