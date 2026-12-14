"""Vapi's own record of a call: is this call ours, unchanged, and live? (M2 B5c; factor F2 of ADR-0005.)

Nobody else may answer that: not the phone, not a webhook's payload, not a model. :meth:`VapiClient.check` asks
``GET /call/{id}`` with the private key and returns :data:`LIVE`, :data:`ENDED` or :data:`UNCLEAR`. Everything that is not
exactly the expected record is unclear: an unreachable provider, a missing or extra field, an unknown status.

What the record must show, always: the requested ID; our assistant's ID; overrides that hold only our two variables, with
this row's call ID; and no field outside :data:`PERMITTED_FIELDS`. A client that changed the prompt, a tool, the voice or
the server is therefore refused. For the *first bind* (``nonce_hash`` given) also: a call created within 120 seconds whose
nonce hashes to the row's. A call that is already bound has used its nonce up and can be an hour old, so neither is asked.

The shape of the record is an assumption until a captured call confirms it (gate G-V2). A wrong assumption refuses every
bind. No setting builds this client before B5e; every test gives it an in-memory transport (``tests/conftest.py``).

Privacy: the URL holds the call ID, so the ``httpx`` loggers are silenced. Errors are told apart by type, never by text.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from datetime import datetime, timezone
from typing import Callable

import httpx

from garage.vpic import quiet_http_loggers
from log_config import log_event

logger = logging.getLogger("carvis.vapi")

URL = "https://api.vapi.ai/call/"
DEADLINE = 3.0  # waiting for a slot included
MAX_CONCURRENT = 4
MAX_RESPONSE_BYTES = 256 * 1024
MAX_AGE_SECONDS = 120
LIVE, ENDED, UNCLEAR = "live", "ended", "unclear"
LIVE_STATUSES = ("queued", "ringing", "in-progress")
ENDED_STATUS = "ended"
# What a record may hold. Nothing here can change the assistant; every other field (an inline assistant, a squad, a
# workflow, a phone number, or one nobody has seen yet) refuses the record.
PERMITTED_FIELDS = frozenset({
    "id", "orgId", "type", "status", "createdAt", "updatedAt", "startedAt", "endedAt", "endedReason", "assistantId",
    "assistantOverrides", "cost", "costs", "costBreakdown", "messages", "transcript", "recordingUrl",
    "stereoRecordingUrl", "summary", "artifact", "analysis", "monitor", "transport", "webCallUrl"})


class _Unclear(Exception):
    """No usable record."""


def nonce_digest(nonce: str) -> str:
    return hashlib.sha256(nonce.encode("utf-8", "surrogatepass")).hexdigest()


def classify(record: object, *, vapi_call_id: str, assistant_id: str, call_id: str, nonce_hash: str | None,
             now: datetime) -> str:
    if not isinstance(record, dict) or not PERMITTED_FIELDS.issuperset(record):
        return UNCLEAR
    overrides = record.get("assistantOverrides")
    variables = overrides.get("variableValues") if isinstance(overrides, dict) and len(overrides) == 1 else None
    if not (isinstance(variables, dict) and set(variables) == {"carvis_call_id", "bind_nonce"}
            and record.get("id") == vapi_call_id and record.get("assistantId") == assistant_id
            and variables["carvis_call_id"] == call_id):
        return UNCLEAR
    status = record.get("status")
    if status == ENDED_STATUS:
        return ENDED
    if status not in LIVE_STATUSES:
        return UNCLEAR
    if nonce_hash is not None:
        nonce = variables["bind_nonce"]
        if not isinstance(nonce, str) or not hmac.compare_digest(nonce_digest(nonce), nonce_hash):
            return UNCLEAR
        try:
            age = (now - datetime.fromisoformat(record.get("createdAt"))).total_seconds()
        except (TypeError, ValueError):  # absent, not a string, not a time, or without a time zone
            return UNCLEAR
        if abs(age) > MAX_AGE_SECONDS:
            return UNCLEAR
    return LIVE


class VapiClient:
    """One per process. ``client`` is an ``httpx.AsyncClient`` that the owner builds with ``trust_env=False`` (no proxy from
    the environment may see the key) and closes."""

    def __init__(self, client: httpx.AsyncClient, private_key: str, assistant_id: str,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        quiet_http_loggers()
        self._client = client
        self._headers = {"Authorization": f"Bearer {private_key}", "Accept": "application/json",
                         "Accept-Encoding": "identity"}
        self._assistant_id = assistant_id
        self._clock = clock
        self._slots = asyncio.Semaphore(MAX_CONCURRENT)

    async def check(self, vapi_call_id: str, call_id: str, nonce_hash: str | None = None) -> str:
        """``vapi_call_id`` must already match ``db.context.VAPI_CALL_ID``: it goes into the path."""
        try:
            async with asyncio.timeout(DEADLINE):
                async with self._slots:
                    body = await self._fetch(vapi_call_id)
            record = json.loads(body)
        except (_Unclear, TimeoutError, httpx.HTTPError, OSError, ValueError, RecursionError) as exc:
            log_event(logger, logging.WARNING, "vapi_call_unreadable", error=type(exc).__name__)
            return UNCLEAR
        return classify(record, vapi_call_id=vapi_call_id, assistant_id=self._assistant_id, call_id=call_id,
                        nonce_hash=nonce_hash, now=self._clock())

    async def _fetch(self, vapi_call_id: str) -> bytes:
        async with self._client.stream("GET", URL + vapi_call_id, headers=self._headers, timeout=DEADLINE,
                                       follow_redirects=False) as response:
            if response.status_code in (401, 403):
                log_event(logger, logging.ERROR, "vapi_key_refused")
            if response.status_code != 200:
                raise _Unclear
            # The request asks for an uncompressed answer. A compressed one is refused unread: a few bytes could become
            # many megabytes before any limit is asked.
            if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
                raise _Unclear
            body = bytearray()
            async for chunk in response.aiter_bytes():  # nothing to decode
                if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise _Unclear
                body += chunk
            return bytes(body)
