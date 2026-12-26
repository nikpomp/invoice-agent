"""Create labelled synthetic invoices in six layouts.

Layouts a-c are for development. Layouts d-f are held out: do not tune the
extractor or the prompt against them, or the reported score stops meaning much.

    python -m evals.generate --per-layout 20
"""
import argparse
import io
import json
import random
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from app.checks import gstin_check_digit

DATA = Path(__file__).parent / "data"
DEV, HELD_OUT = ("a", "b", "c"), ("d", "e", "f")
VENDORS = ["Sharma Steel Works", "Kaveri Office Supplies", "Metro Packaging Co", "Bluepeak Electricals", "Anand Logistics"]
ITEMS = ["A4 paper ream", "Copper cable 10m", "Corrugated box", "LED panel", "Freight charges", "Steel rod 12mm"]


def make_gstin(rng: random.Random) -> str:
    letters = lambda n: "".join(rng.choices("ABCDEFGHJKLMNPRSTUVWXYZ", k=n))
    base = f"{rng.choice(['09', '27', '29', '07'])}{letters(5)}{rng.randint(1000, 9999)}{letters(1)}1Z"
    return base + gstin_check_digit(base)


def money(value: Decimal) -> str:
    return f"{value:,.2f}"


def make_record(rng: random.Random) -> dict:
    items = [(rng.choice(ITEMS), rng.randint(1, 40), Decimal(rng.randint(5000, 250000)) / 100) for _ in range(rng.randint(1, 6))]
    subtotal = sum((q * price for _, q, price in items), Decimal(0))
    half = (subtotal * Decimal("0.09")).quantize(Decimal("0.01"))
    return {
        "vendor": rng.choice(VENDORS), "items": items, "buyer_gstin": make_gstin(rng), "half_tax": half,
        "invoice_number": f"{rng.choice(['INV', 'SSW', 'KO', 'BP'])}/{rng.randint(24, 26)}-{rng.randint(100, 9999)}",
        "invoice_date": date(2026, 1, 1) + timedelta(days=rng.randint(0, 340)),
        "vendor_gstin": make_gstin(rng), "po_number": f"PO-{rng.randint(1000, 9999)}",
        "subtotal": subtotal, "tax": half * 2, "total": subtotal + half * 2,
    }


def lines_for(layout: str, r: dict) -> list[str]:
    d, items = r["invoice_date"], r["items"]
    rows = [f"{name}   {qty}   {money(price)}   {money(qty * price)}" for name, qty, price in items]
    sub, half, tax, total = money(r["subtotal"]), money(r["half_tax"]), money(r["tax"]), money(r["total"])
    return {
        "a": [r["vendor"], f"GSTIN: {r['vendor_gstin']}", "TAX INVOICE", f"Invoice No: {r['invoice_number']}",
              f"Invoice Date: {d:%d/%m/%Y}", f"PO No: {r['po_number']}", f"Bill To: Acme Retail  GSTIN: {r['buyer_gstin']}",
              "Item   Qty   Rate   Amount", *rows, f"Subtotal: {sub}", f"CGST 9%: {half}", f"SGST 9%: {half}", f"Grand Total: Rs. {total}"],
        "b": ["INVOICE", f"From: {r['vendor']}", f"Supplier GSTIN {r['vendor_gstin']}", f"Invoice # {r['invoice_number']}",
              f"Date {d:%d %b %Y}", f"Purchase Order {r['po_number']}", "Description Qty Price Total", *rows,
              f"Taxable Value INR {sub}", f"IGST 18% INR {tax}", f"Total INR {total}", f"Buyer GSTIN {r['buyer_gstin']}"],
        "c": [r["vendor"].upper(), f"GST Reg: {r['vendor_gstin']}", f"Invoice Number - {r['invoice_number']}", f"Date - {d:%d-%m-%Y}",
              f"PO Number - {r['po_number']}", *rows, f"Sub-total {sub}", f"GST {tax}", f"Total Amount {total}", "Payment due in 30 days"],
        "d": ["Billed to: Acme Retail Pvt Ltd", f"GSTIN {r['buyer_gstin']}", f"Seller: {r['vendor']}", f"Seller GSTIN {r['vendor_gstin']}",
              f"Bill No. {r['invoice_number']}", f"Dated {d:%d.%m.%Y}", f"Your order ref: {r['po_number']}", *rows,
              f"Net amount {sub}", f"Add: CGST @ 9% {half}", f"Add: SGST @ 9% {half}", f"Amount payable {total}"],
        "e": [f"{r['vendor']} | {r['vendor_gstin']}", f"Document {r['invoice_number']} issued {d:%d %B %Y}",
              f"Against {r['po_number']} for Acme Retail ({r['buyer_gstin']})", *rows,
              f"Value of goods Rs. {sub}", f"Integrated tax Rs. {tax}", f"Balance due Rs. {total}", f"Previous balance Rs. {money(r['total'] / 2)}"],
        "f": ["Tax Invoice   Date   Order", f"{r['invoice_number']}   {d:%Y-%m-%d}   {r['po_number']}",
              f"Supplier {r['vendor']} {r['vendor_gstin']}", f"Customer Acme Retail {r['buyer_gstin']}", *rows,
              "Before tax   Tax   Payable", f"{sub}   {tax}   {total}"],
    }[layout]


def render(lines: list[str]) -> bytes:
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=A4, invariant=1)
    text = canvas.beginText(50, 790)
    text.setFont("Helvetica", 10)
    text.setLeading(17)
    for line in lines:
        text.textLine(line)
    canvas.drawText(text)
    canvas.save()
    return buffer.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--per-layout", type=int, default=20)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    rng = random.Random(args.seed)
    DATA.mkdir(exist_ok=True)
    labels = []
    for layout in DEV + HELD_OUT:
        for n in range(args.per_layout):
            record = make_record(rng)
            name = f"{layout}{n:03}.pdf"
            (DATA / name).write_bytes(render(lines_for(layout, record)))
            keys = ("invoice_number", "invoice_date", "vendor_gstin", "po_number", "subtotal", "tax", "total")
            labels.append({"file": name, "split": "dev" if layout in DEV else "held_out", "layout": layout,
                           "fields": {k: str(record[k]) for k in keys}})
    (DATA / "labels.json").write_text(json.dumps(labels, indent=1))
    print(f"Wrote {len(labels)} invoices to {DATA}")


if __name__ == "__main__":
    main()
