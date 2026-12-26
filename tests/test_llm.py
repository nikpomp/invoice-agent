"""LLM behaviour, tested with scripted replies so no key or network is needed."""
import json

import httpx
import pytest

from app.checks import valid_gstin
from app.extract import extract, extract_with_rules, ungrounded_fields
from app.llm import LLMClient, LLMError, get_llm
from app.main import app
from evals.generate import lines_for


def scripted(*replies):
    """A client that returns each reply in turn and records the requests."""
    queue, requests = list(replies), []

    def handle(request):
        requests.append(json.loads(request.content))
        reply = queue.pop(0)
        if isinstance(reply, int):
            return httpx.Response(reply)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", **reply}}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
    client = LLMClient("http://llm.test/v1", "key", "test-model", httpx.MockTransport(handle))
    client.requests = requests
    return client


def call(name, **args):
    return {"content": None, "tool_calls": [{"id": "c1", "type": "function",
                                             "function": {"name": name, "arguments": json.dumps(args)}}]}


def answer(record, **changes):
    keys = ("invoice_number", "invoice_date", "vendor_gstin", "po_number", "subtotal", "tax", "total")
    return {"content": json.dumps({**{k: str(record[k]) for k in keys}, **changes})}


def test_llm_fields_are_used_and_usage_is_counted(record):
    llm = scripted(answer(record))
    fields, source = extract("\n".join(lines_for("d", record)), llm)
    assert source == "llm:test-model" and fields.total == record["total"]
    assert llm.usage == {"prompt_tokens": 10, "completion_tokens": 5, "calls": 1}


def test_invented_value_is_caught(record):
    text = "\n".join(lines_for("d", record))
    fields, _ = extract(text, scripted(answer(record, po_number="PO-0000", total="12.34")))
    assert ungrounded_fields(fields, text) == ["po_number", "total"]


@pytest.mark.parametrize("reply", [500, {"content": "sorry"}, {"content": "[]"}])
def test_falls_back_to_rules_when_the_llm_fails(record, reply):
    text = "\n".join(lines_for("a", record))
    fields, source = extract(text, scripted(reply))
    assert source == "rules (LLM unavailable)" and fields == extract_with_rules(text)


def test_agent_uses_tools_and_only_advises(client, record, add_po, upload):
    add_po(record, total="10.00")
    invoice = upload(record).json()
    llm = scripted(call("get_purchase_order", po_number=record["po_number"]),
                   {"content": '```json\n{"recommendation": "approve", "explanation": "Looks fine."}\n```'})
    app.dependency_overrides[get_llm] = lambda: llm
    result = client.post(f"/invoices/{invoice['id']}/investigate").json()
    assert result["investigation"]["recommendation"] == "approve"
    assert result["investigation"]["trace"][0]["result"]["total"] == "10.00"
    assert result["status"] == "needs_review"
    assert json.loads(llm.requests[1]["messages"][-1]["content"])["po_number"] == record["po_number"]


@pytest.mark.parametrize("replies", [
    [call("get_purchase_order", po_number="PO-1")] * 6,
    [{"content": '{"recommendation": "pay_now", "explanation": "x"}'}],
])
def test_agent_failures_are_reported_and_change_nothing(client, record, upload, replies):
    invoice = upload(record).json()
    app.dependency_overrides[get_llm] = lambda: scripted(*replies)
    assert client.post(f"/invoices/{invoice['id']}/investigate").status_code == 502
    assert client.get("/invoices").json()[0]["investigation"] is None


def test_agent_has_no_tool_that_can_approve(client, record, upload):
    invoice = upload(record).json()
    llm = scripted(call("approve_invoice", invoice_id="1"), {"content": '{"recommendation": "reject", "explanation": "x"}'})
    app.dependency_overrides[get_llm] = lambda: llm
    result = client.post(f"/invoices/{invoice['id']}/investigate").json()
    assert result["investigation"]["trace"][0]["result"] == {"error": "unknown tool approve_invoice"}
    assert result["status"] == "needs_review"


def test_investigate_without_a_model(client, record, upload):
    assert client.post(f"/invoices/{upload(record).json()['id']}/investigate").status_code == 503


def test_gstin_checksum():
    assert valid_gstin("27AAPFU0939F1ZV")
    assert not valid_gstin("27AAPFU0939F1ZW")


def test_busy_provider_is_retried_then_reported(record, monkeypatch):
    waits = []
    monkeypatch.setattr("app.llm.time.sleep", waits.append)
    text = "\n".join(lines_for("d", record))
    assert extract(text, scripted(429, 503, answer(record)))[1] == "llm:test-model"
    assert waits == [2, 4]
    with pytest.raises(LLMError, match="429"):
        scripted(429, 429, 429).chat([])
