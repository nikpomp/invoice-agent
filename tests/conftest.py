import os

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://invoices:invoices@localhost:5432/invoices_test")
os.environ["REVIEWER_KEYS"] = "asha:test-key"
os.environ["LLM_API_KEY"] = ""

import random

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models import Base, engine
from evals.generate import lines_for, make_record, render


@pytest.fixture
def client():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with TestClient(app, headers={"X-API-Key": "test-key"}) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def record():
    return make_record(random.Random(1))


@pytest.fixture
def add_po(client):
    def add(record, **changes):
        body = {"po_number": record["po_number"], "vendor_name": record["vendor"],
                "vendor_gstin": record["vendor_gstin"], "total": str(record["total"]), **changes}
        assert client.post("/purchase-orders", json=body).status_code == 201
    return add


@pytest.fixture
def upload(client):
    def send(record, layout="a", extra=()):
        pdf = render(lines_for(layout, record) + list(extra))
        return client.post("/invoices", files={"file": ("invoice.pdf", pdf, "application/pdf")})
    return send
