"""M2 B10, staging plan gap 4 (step B4, calls 1 and 2): the webhook recorder keeps shapes, never content.

The recorder stands in for the server during calls 1 and 2. What it writes must hold no secret, text, number or ID:
header names, field names, JSON types, list lengths, booleans it computed itself, and per-process fingerprints of IDs
(so that a repeated delivery is visible without the ID).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

from vapi import recorder

SECRET = "webhook-secret-value-0123456789"
HMAC_SECRET = "hmac-secret-value-9876543210"
CALL = "vapi-call-7f3a9c"
TOOL_IDS = ("call_tool_id_one", "call_tool_id_two")
QUESTION = "what is the torque for the 1234 bolt, my name is Jane Doe, jane@example.test"


def payload(tool_ids=TOOL_IDS, call=CALL) -> dict:
    return {"message": {
        "type": "tool-calls", "timestamp": 1765000000000,
        "call": {"id": call, "orgId": "org-123", "assistantId": "assistant-456",
                 "assistantOverrides": {"variableValues": {"carvis_call_id": "0190-call", "bind_nonce": "nonce-secret"}}},
        "toolCallList": [{"id": i, "type": "function", "function": {"name": "lookup_spec",
                                                                   "arguments": {"query": QUESTION}}} for i in tool_ids],
        "artifact": {"messages": [{"role": "user", "message": QUESTION, "time": 12.5}]}}}


@pytest.fixture
def lines(monkeypatch):
    written: list[str] = []
    monkeypatch.setattr(recorder, "_write", written.append)
    return written


def client(monkeypatch, plan="", hmac_secret=HMAC_SECRET) -> TestClient:
    monkeypatch.setenv("VAPI_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("RECORDER_HMAC_SECRET", hmac_secret)
    monkeypatch.setenv("RECORDER_PLAN", plan)
    monkeypatch.setattr(recorder, "_sleep", lambda seconds: _slept.append(seconds) or _noop())
    return TestClient(recorder.build_app())


_slept: list[float] = []


async def _noop():
    return None


def post(c: TestClient, body: dict, **headers) -> object:
    raw = json.dumps(body).encode()
    return c.post("/vapi-tool", content=raw, headers={"Content-Type": "application/json", **headers})


def test_ready_for_renders_health_check(monkeypatch, lines):
    c = client(monkeypatch)
    assert c.get("/readyz").status_code == 200 and c.get("/health").status_code == 200
    assert lines == []


def test_the_record_holds_shapes_and_nothing_of_the_content(monkeypatch, lines):
    c = client(monkeypatch)
    response = post(c, payload(), **{"X-Vapi-Secret": SECRET, "X-Call-Id": CALL, "X-Custom-Header": "custom-value-xyz"})
    assert response.status_code == 200
    assert [r["toolCallId"] for r in response.json()["results"]] == list(TOOL_IDS)
    assert all("recorder" in r["result"] for r in response.json()["results"])
    [line] = lines
    for secret in (SECRET, HMAC_SECRET, CALL, *TOOL_IDS, "Jane", "1234", "jane@example", "org-123", "assistant-456",
                   "nonce-secret", "0190-call", "custom-value-xyz", "12.5", "1765000000000"):
        assert secret not in line, secret
    record = json.loads(line)["carvis_recorder"]
    assert record["authorized"] is True and record["message_type"] == "tool-calls"
    assert {"x-vapi-secret", "x-call-id", "x-custom-header", "content-type"} <= set(record["headers"])
    assert record["x_call_id_equals_call_id"] is True
    assert record["body"]["message"]["call"]["assistantOverrides"]["variableValues"] == {
        "carvis_call_id": "str", "bind_nonce": "str"}
    assert record["body"]["message"]["toolCallList"] == ["list", 2, {"id": "str", "type": "str", "function": {
        "name": "str", "arguments": {"query": "str"}}}]
    assert record["body"]["message"]["timestamp"] == "number"
    assert len(record["tool_call_fingerprints"]) == 2 and record["tool_names"] == ["lookup_spec", "lookup_spec"]


def test_a_repeat_has_the_same_fingerprints_and_another_call_does_not(monkeypatch, lines):
    c = client(monkeypatch)
    for body in (payload(), payload(), payload(("other",), call="vapi-call-other")):
        post(c, body, **{"X-Vapi-Secret": SECRET})
    first, second, third = (json.loads(line)["carvis_recorder"] for line in lines)
    assert first["tool_call_fingerprints"] == second["tool_call_fingerprints"]
    assert first["call_fingerprint"] == second["call_fingerprint"] != third["call_fingerprint"]
    assert first["x_call_id_equals_call_id"] is None  # no header was sent
    assert second["seconds_since_start"] >= first["seconds_since_start"]


def test_fingerprints_differ_between_processes(monkeypatch, lines):
    for _ in range(2):
        post(client(monkeypatch), payload(), **{"X-Vapi-Secret": SECRET})
    assert json.loads(lines[0])["carvis_recorder"]["call_fingerprint"] != json.loads(lines[1])["carvis_recorder"][
        "call_fingerprint"]


@pytest.mark.parametrize("headers", [{}, {"X-Vapi-Secret": "wrong"}, {"X-Vapi-Secret": ""}])
def test_without_the_secret_only_header_names_are_kept_and_401(monkeypatch, lines, headers):
    c = client(monkeypatch)
    response = post(c, payload(), **headers)
    assert response.status_code == 401
    [line] = lines
    record = json.loads(line)["carvis_recorder"]
    assert record["authorized"] is False and "body" not in record and CALL not in line


def sign(body: bytes, message: bytes) -> str:
    return hmac.new(HMAC_SECRET.encode(), message, hashlib.sha256).hexdigest()


@pytest.mark.parametrize("form,message", [("body", lambda ts, raw: raw), ("timestamp.body", lambda ts, raw: ts + b"." + raw)])
def test_which_hmac_form_matches_is_recorded_without_the_signature(monkeypatch, lines, form, message):
    c = client(monkeypatch)
    raw = json.dumps(payload()).encode()
    timestamp = b"1765000000"
    signature = sign(raw, message(timestamp, raw))
    response = c.post("/vapi-tool", content=raw, headers={"Content-Type": "application/json", "X-Vapi-Secret": SECRET,
                                                          "X-Signature": signature, "X-Timestamp": timestamp.decode()})
    assert response.status_code == 200
    [line] = lines
    assert signature not in line
    assert json.loads(line)["carvis_recorder"]["hmac"] == {"x-signature": [f"{form}:hex"]}


def test_a_wrong_signature_matches_no_form(monkeypatch, lines):
    c = client(monkeypatch)
    post(c, payload(), **{"X-Vapi-Secret": SECRET, "X-Signature": "0" * 64})
    assert json.loads(lines[0])["carvis_recorder"]["hmac"] == {"x-signature": []}


def test_call_2_plan_delays_then_errors_then_answers(monkeypatch, lines):
    _slept.clear()
    c = client(monkeypatch, plan="delay:20,error,ok")
    first = post(c, payload(), **{"X-Vapi-Secret": SECRET})
    second = post(c, payload(), **{"X-Vapi-Secret": SECRET})
    third = post(c, payload(), **{"X-Vapi-Secret": SECRET})
    fourth = post(c, payload(), **{"X-Vapi-Secret": SECRET})
    assert _slept == [20.0]
    assert [r.status_code for r in (first, second, third, fourth)] == [200, 500, 200, 200]
    assert [json.loads(line)["carvis_recorder"]["plan_step"] for line in lines] == ["delay:20", "error", "ok", "ok"]


@pytest.mark.parametrize("plan", ["delay:x", "delay:200", "explode", "delay:-1"])
def test_an_unknown_plan_refuses_to_start(monkeypatch, plan):
    with pytest.raises(ValueError):
        client(monkeypatch, plan=plan)


def test_it_refuses_to_start_without_the_webhook_secret(monkeypatch):
    monkeypatch.delenv("VAPI_WEBHOOK_SECRET", raising=False)
    with pytest.raises(RuntimeError):
        recorder.build_app()


def test_a_large_or_broken_body_is_recorded_as_such(monkeypatch, lines):
    c = client(monkeypatch)
    big = c.post("/vapi-tool", content=b"{" + b" " * (300 * 1024) + b"}",
                 headers={"X-Vapi-Secret": SECRET, "Content-Type": "application/json"})
    broken = c.post("/vapi-tool", content=b"not json " + QUESTION.encode(), headers={"X-Vapi-Secret": SECRET})
    assert big.status_code == 413 and broken.status_code == 400
    assert [json.loads(line)["carvis_recorder"]["body"] for line in lines] == ["too_large", "not_json"]
    assert "Jane" not in "".join(lines)


def test_deep_nesting_and_odd_keys_are_cut(monkeypatch, lines):
    c = client(monkeypatch)
    deep: dict = {"leaf": 1}
    for _ in range(40):
        deep = {"d": deep}
    post(c, {"message": {"type": "status-update", "deep": deep, "jane@example.test": 1, "x" * 100: 2}},
         **{"X-Vapi-Secret": SECRET})
    [line] = lines
    assert "jane" not in line and "x" * 100 not in line and "<key>" in line and "<deep>" in line


def test_seconds_since_start_is_a_monotonic_offset(monkeypatch, lines):
    c = client(monkeypatch)
    post(c, payload(), **{"X-Vapi-Secret": SECRET})
    offset = json.loads(lines[0])["carvis_recorder"]["seconds_since_start"]
    assert isinstance(offset, float) and 0 <= offset < 60 and offset < time.time()
