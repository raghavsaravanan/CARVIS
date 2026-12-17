"""The webhook recorder for calls 1 and 2 of the live test (M2 B10, staging plan step B4; gates G-V1, G-V3, G-V4, G-V6).

    cd backend && uvicorn vapi.recorder:app --host 0.0.0.0 --port $PORT

Render runs it instead of the API for the first two staging calls. It answers ``/readyz`` and ``/health`` (Render's
health check) and ``POST /vapi-tool``. It never imports the API, opens no database and looks nothing up: every tool call
gets the fixed result :data:`RESULT`.

**What it writes** is one JSON line per request on standard output (Render's log), with shapes only:

- header names, never values; whether ``X-Vapi-Secret`` equals ``VAPI_WEBHOOK_SECRET`` and whether ``X-Call-Id`` equals
  ``message.call.id`` (booleans it computes);
- for each signature-like header, which HMAC-SHA256 forms with ``RECORDER_HMAC_SECRET`` match (``body`` or
  ``timestamp.body``, hex or base64), never the signature;
- the body as field names and JSON types (strings, numbers and booleans become their type, lists their length and the
  shape of the first item), cut at depth 12; a key that is not a plain field name becomes ``<key>``;
- fingerprints of the call ID and each tool-call ID: an HMAC with a key made at start and never written, so a repeated
  delivery shows the same fingerprint, and nothing can be traced back after the process ends;
- tool names only if they are CARVIS's own; the seconds since the process started.

Without the right secret only the header names are written, and the answer is 401.

**Call 2** sets ``RECORDER_PLAN``, steps applied to successive authorized ``tool-calls`` requests: ``ok``, ``error``
(500) or ``delay:N`` (N seconds, at most 60, then ok). After the last step every request is ``ok``.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from conversation import TOOL_NAMES

MAX_BODY = 256 * 1024
MAX_DEPTH = 12
MAX_DELAY_SECONDS = 60
RESULT = "recorder: no answer during the recording calls"
FIELD = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
STEP = re.compile(r"ok|error|delay:(\d{1,2})")


def _write(line: str) -> None:
    print(line, file=sys.stdout, flush=True)


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


def shape(value: object, depth: int = 0) -> object:
    if depth >= MAX_DEPTH:
        return "<deep>"
    if isinstance(value, dict):
        out: dict = {}
        for key, item in value.items():
            name = key if isinstance(key, str) and FIELD.fullmatch(key) else "<key>"
            out[name] = shape(item, depth + 1)
        return out
    if isinstance(value, list):
        return ["list", len(value), *([shape(value[0], depth + 1)] if value else [])]
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "str"
    return "null"


def parse_plan(text: str) -> list[str]:
    steps = [step.strip() for step in text.split(",") if step.strip()]
    for step in steps:
        match = STEP.fullmatch(step)
        if not match or (match.group(1) is not None and not 0 <= int(match.group(1)) <= MAX_DELAY_SECONDS):
            raise ValueError("RECORDER_PLAN: steps are ok, error or delay:N with N from 0 to 60")
    return steps


def _hmac_forms(headers: dict[str, str], raw: bytes, key: str) -> dict[str, list[str]]:
    timestamps = [value.encode() for name, value in headers.items() if "timestamp" in name]
    out = {}
    for name, value in headers.items():
        if "signature" not in name and name not in ("x-hmac", "x-vapi-signature"):
            continue
        matched = []
        candidates = [("body", raw), *(("timestamp.body", ts + b"." + raw) for ts in timestamps)]
        for form, message in candidates:
            digest = hmac.new(key.encode(), message, hashlib.sha256).digest()
            for encoding, text in (("hex", digest.hex()), ("base64", base64.b64encode(digest).decode())):
                given = value.strip().removeprefix("sha256=")
                if key and hmac.compare_digest(given.encode(), text.encode()):
                    matched.append(f"{form}:{encoding}")
        out[name] = sorted(set(matched))
    return out


def _tool_name(tool_call: dict) -> str:
    function = tool_call.get("function")
    name = function.get("name") if isinstance(function, dict) else None
    return name if name in TOOL_NAMES else "unknown"


def build_app() -> FastAPI:
    secret = (os.getenv("VAPI_WEBHOOK_SECRET") or "").strip()
    if not secret:
        raise RuntimeError("VAPI_WEBHOOK_SECRET is not set")
    hmac_key = (os.getenv("RECORDER_HMAC_SECRET") or "").strip()
    plan = parse_plan(os.getenv("RECORDER_PLAN") or "")
    fingerprint_key = secrets.token_bytes(32)
    started = time.monotonic()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def fingerprint(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        return hmac.new(fingerprint_key, value.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()[:16]

    def record(**fields) -> None:
        fields["seconds_since_start"] = round(time.monotonic() - started, 3)
        _write(json.dumps({"carvis_recorder": fields}, sort_keys=True))

    @app.get("/readyz")
    @app.get("/health")
    async def ready() -> dict:
        return {"status": "ready", "recorder": True}

    @app.post("/vapi-tool")
    async def vapi_tool(request: Request) -> JSONResponse:
        headers = {name.lower(): value for name, value in request.headers.items()}
        names = sorted(headers)
        authorized = hmac.compare_digest(headers.get("x-vapi-secret", "").encode(), secret.encode())
        if not authorized:
            record(authorized=False, headers=names)
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_BODY:
                record(authorized=True, headers=names, body="too_large")
                return JSONResponse({"error": "too_large"}, status_code=413)
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            record(authorized=True, headers=names, body="not_json")
            return JSONResponse({"error": "not_json"}, status_code=400)
        message = body.get("message") if isinstance(body, dict) else None
        message = message if isinstance(message, dict) else {}
        call = message.get("call") if isinstance(message.get("call"), dict) else {}
        tool_calls = [c for c in message.get("toolCallList") or [] if isinstance(c, dict)] \
            if isinstance(message.get("toolCallList"), list) else []
        kind = message.get("type") if message.get("type") in (
            "tool-calls", "status-update", "end-of-call-report", "speech-update", "transcript", "conversation-update",
            "user-interrupted", "hang", "function-call", "assistant-request") else "other"
        step = plan.pop(0) if kind == "tool-calls" and plan else "ok"
        x_call_id = headers.get("x-call-id")
        record(authorized=True, headers=names, message_type=kind, plan_step=step, body=shape(body),
               x_call_id_equals_call_id=None if x_call_id is None else x_call_id == call.get("id"),
               hmac=_hmac_forms(headers, raw, hmac_key),
               call_fingerprint=fingerprint(call.get("id")),
               tool_call_fingerprints=[fingerprint(c.get("id")) for c in tool_calls],
               tool_names=[_tool_name(c) for c in tool_calls])
        if step == "error":
            return JSONResponse({"error": "recorder"}, status_code=500)
        if step.startswith("delay:"):
            await _sleep(float(step.split(":")[1]))
        if kind != "tool-calls":
            return JSONResponse({})
        return JSONResponse({"results": [{"toolCallId": c.get("id"), "result": RESULT} for c in tool_calls
                                         if isinstance(c.get("id"), str)]})

    return app


def __getattr__(name: str):
    if name == "app":  # built when uvicorn asks for it, so importing this module in a test needs no setting
        return build_app()
    raise AttributeError(name)
