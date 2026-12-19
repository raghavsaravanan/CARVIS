"""Version 2 of ``/vapi-tool`` (M2 B5d; B5 design 6.4; ``docs/architecture/06-vapi-ingress.md``). Off until B5e.

**Authority.** The payload names a Vapi call and a question, nothing else. User, workspace and vehicle come from the row
that ``resolve_call`` finds for the call ID; every other identity, tenant or vehicle field of the payload is ignored, or
compared with the confirmed snapshot and refused. No tool creates or changes vehicle context.

**What is sent is read back.** A tool call's result is committed first, as one event and, for a question, its turn. The
response is then rendered from those rows, read in a new transaction that shows them only while the call is current. So a
first answer and a replay are the same bytes, and after an end, a switch, an archive or an edit nothing is sent.

**Stage S (M2 B7e).** A question in a synthetic workspace is answered by the Brain's answer transaction
(``brain.answer``), which records its turn itself, under the pin of ``V1Runtime.brain_pin``. Its text, refusals too, is
spoken as it is and begins with "Simulated data."; it is sent only while :meth:`brain.answer.Clock.fresh` holds. A repeat
is evaluated again. In every other workspace a question that passes :func:`vapi.question.check` goes to the injected
``Lookup``; the server's (``main._snapshot_lookup``) refuses it with ``brain_unavailable`` without searching anything, and
the refusal is recorded as a turn. Only the Brain answers in version 2; tests of the transport inject a lookup of their own.

No database connection is held while the request waits for a bind, asks Vapi or looks something up. Nothing here falls back
to the legacy handler. Logs carry fixed codes, counts, times and fingerprints: no question, answer or payload.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, Awaitable, Callable

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from api_v1.auth import V1Runtime, database_errors
from api_v1.vehicles import storable_text
from brain import answer as brain
from brain.compile import UNAVAILABLE as BRAIN_UNAVAILABLE
from brain.compile import refusal as brain_refusal
from conversation import TOOL_NAMES, tool_arguments, tool_name
from conversation_store.store import (INVALID_INPUT, MAX_ANSWER, MAX_QUESTION, ConversationRefused,
                                      DurableConversationStore, Refused)
from db.context import VAPI_CALL_ID, ProvisionedUser, ResolvedCall, resolve_call, resolved_user
from log_config import log_event, register_values
from request_limits import BodyLimit, KiB, limited_receive
from spec_retrieval import LookupResult, SpecificationRefusal, format_records, ungrounded_numbers
from spec_schema import VARIANTS
from vapi import question
from vapi.client import ENDED, LIVE
from webhook_auth import WEBHOOK_SECRET_HEADER, rotating_secret_authorized

logger = logging.getLogger("carvis.vapi")

BODY_LIMIT = BodyLimit(256 * KiB)
DEADLINE_SECONDS = 12.0  # the whole request; Vapi gives up after 15
WAIT_SECONDS = 3.0  # for a bind that has not landed yet
POLL_SECONDS = 0.25
MAX_WAITING = 8
MAX_TOOL_CALLS = 8
TOOL_CALL_ID = re.compile(r"[ -~]{1,128}")
UNKNOWN_TOOL = "unknown"  # stored, logged and sent instead of a name that is not ours
register_values("tool", [UNKNOWN_TOOL])

# Results without technical content and without an event.
CALL_NOT_READY, STALE_CALL, BUSY, INVALID_REQUEST = "call_not_ready", "stale_call", "busy", "invalid_request"
UNAVAILABLE = "unavailable"
# ``simulated`` (M2 B7f): true on every reply of the Brain (Stage S, synthetic evidence); absent from every other result.
RESULT_KEYS = ("status", "source_grounded", "answer", "source", "reason", "retryable", "simulated")
REASONS = {question.VEHICLE_CONFLICT: "The request names a different vehicle than the confirmed one.",
           question.CLARIFICATION: "Please ask again with only the part, the job and the specification you need."}

Lookup = Callable[[str, dict[str, str], dict[str, str]], Awaitable[LookupResult]]


def _entry(tool: str, tool_call_id: str, result: dict[str, Any]) -> dict[str, Any]:
    entry = {"name": tool, "toolCallId": tool_call_id, "result": json.dumps(
        {key: result[key] for key in RESULT_KEYS if key in result}, ensure_ascii=False)}
    if "answer" in result:
        # Vapi speaks this text as it is and does not ask the model to word it.
        entry["message"] = {"type": "request-complete", "role": "assistant", "content": result["answer"]}
    return entry


def without_event(tool: str, tool_call_id: str, code: str) -> dict[str, Any]:
    return _entry(tool, tool_call_id, {"status": code, **({"retryable": True} if code == CALL_NOT_READY else {})})


def render(tool: str, tool_call_id: str, event: dict[str, Any], answer_text: str | None) -> dict[str, Any]:
    """The one way from a stored event to an entry, for a first answer and for a replay."""
    if event.get("tool") != tool:  # this ID already means another tool
        return without_event(tool, tool_call_id, INVALID_REQUEST)
    if event.get("status") != "answered":  # a refusal of the Brain has its text in the turn, too (M2 B7e)
        return _entry(tool, tool_call_id, {**event, **({"answer": answer_text} if answer_text is not None else {})})
    if answer_text is None:  # purged after its 88 days
        return without_event(tool, tool_call_id, UNAVAILABLE)
    return _entry(tool, tool_call_id, {**event, "answer": answer_text})


class _ToolCall:
    """One entry of the request: what may be used of it, and ``code`` once it is refused without an event."""

    def __init__(self, raw: object, index: int) -> None:
        raw = raw if isinstance(raw, dict) else {}
        given = raw.get("id")
        valid = isinstance(given, str) and TOOL_CALL_ID.fullmatch(given) is not None
        self.id = given if valid else ""
        name = tool_name(raw)
        self.tool = name if name in TOOL_NAMES else UNKNOWN_TOOL
        try:
            self.args = tool_arguments(raw)
        except (ValueError, RecursionError):
            self.args = {}
        self.code = None if valid and index < MAX_TOOL_CALLS and self._storable() else INVALID_REQUEST
        self.reply: brain.Reply | None = None  # the Brain's, in a synthetic workspace

    def _storable(self) -> bool:
        try:
            storable_text(self.args.get("query"))
        except ValueError:
            return False
        return True

    def text(self, name: str) -> str:
        value = self.args.get(name)
        return "" if value is None else str(value).strip()


async def handle(request: Request, runtime: V1Runtime, lookup: Lookup) -> JSONResponse:
    if not rotating_secret_authorized(request.headers.get(WEBHOOK_SECRET_HEADER)):  # before a byte of the body is read
        return JSONResponse({"detail": "Unauthorized"}, 401)
    started = time.monotonic()
    deadline = asyncio.get_running_loop().time() + DEADLINE_SECONDS
    message = await _message(request)
    kind = message.get("type")
    ended = kind == "end-of-call-report" or (kind == "status-update" and message.get("status") == "ended")
    if kind != "tool-calls" and not ended:
        return JSONResponse({})

    call = message.get("call")
    vapi_call_id = call.get("id") if isinstance(call, dict) else None
    known = isinstance(vapi_call_id, str) and VAPI_CALL_ID.fullmatch(vapi_call_id) is not None
    if known and request.headers.getlist("x-call-id") not in ([], [vapi_call_id]):
        raise HTTPException(400, "X-Call-Id does not match the call.")
    if ended:
        outcome = await _end(runtime, vapi_call_id, deadline) if known else "invalid_call_id"
        log_event(logger, logging.INFO, "vapi_call_ended", outcome=outcome, elapsed_ms=_elapsed(started))
        return JSONResponse({})

    listed = message.get("toolCallList")
    calls = [_ToolCall(raw, index) for index, raw in enumerate(listed if isinstance(listed, list) else [])]
    if not known:
        entries = [without_event(c.tool, c.id, INVALID_REQUEST) for c in calls[:MAX_TOOL_CALLS]]
    else:
        entries = await _Work(runtime, lookup, vapi_call_id, calls, deadline).run()
    log_event(logger, logging.INFO, "vapi_tool_calls", tool_calls=len(calls), vapi_call_id=vapi_call_id if known else None,
              elapsed_ms=_elapsed(started))
    return JSONResponse({"results": entries})


def _elapsed(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


async def _message(request: Request) -> dict[str, Any]:
    """The body's ``message``; 413 and 400 otherwise. The route's own, larger limit stays for legacy."""
    try:
        payload = json.loads(await Request(request.scope, limited_receive(request, BODY_LIMIT, {})).body())
    except (ValueError, RecursionError, ClientDisconnect):
        payload = None
    message = payload.get("message") if isinstance(payload, dict) else None
    if not isinstance(message, dict):
        raise HTTPException(400, "Expected a JSON object with a message.")
    return message


async def _end(runtime: V1Runtime, vapi_call_id: str, deadline: float) -> str:
    """Vapi says that the call is over. A lost or failed end costs at most the rest of the call's minute."""
    try:
        async with asyncio.timeout_at(deadline):
            factory = runtime.session_factory
            if factory is None:
                return UNAVAILABLE
            if runtime.login_gate is not None:
                await runtime.login_gate.ensure()
            call = await resolve_call(factory, vapi_call_id)
            user = await resolved_user(factory, call) if call is not None else None
            if user is None:
                return "not_found"
            ended = await DurableConversationStore(factory).end_call(user, call.call_id, call.generation, "provider")
            return "ended" if ended else "already_over"
    except database_errors() as exc:
        log_event(logger, logging.ERROR, "vapi_webhook_unavailable", error=type(exc).__name__)
        return UNAVAILABLE


class _Work:
    """The tool calls of one request, for one Vapi call."""

    def __init__(self, runtime: V1Runtime, lookup: Lookup, vapi_call_id: str, calls: list[_ToolCall],
                 deadline: float) -> None:
        self.runtime, self.lookup, self.vapi_call_id = runtime, lookup, vapi_call_id
        self.calls, self.deadline = calls, deadline
        self.store = DurableConversationStore(runtime.session_factory)
        self.errors = database_errors()

    async def run(self) -> list[dict[str, Any]]:
        stored: dict[str, tuple[dict, str | None]] = {}
        sendable = False
        try:
            async with asyncio.timeout_at(self.deadline):
                if self._admitted():
                    ready = await self._ready()
                    if isinstance(ready, str):
                        self._refuse_the_rest(ready)
                    else:
                        user, call = ready
                        for tool_call in self._open():
                            tool_call.code = await self._one(user, call, tool_call)
                        if waiting := self._open():  # only these wrote or repeat an event
                            stored = await self.store.read_back(user, call.call_id, [c.id for c in waiting])
                sendable = True
        except self.errors as exc:
            log_event(logger, logging.ERROR, "vapi_webhook_unavailable", error=type(exc).__name__)
        if not sendable:
            self._refuse_the_rest(UNAVAILABLE)
        entries = []
        for c in self.calls:
            code = c.code or (None if c.id in stored or (c.reply and not c.reply.kept) else STALE_CALL)
            if code:
                entries.append(without_event(c.tool, c.id, code))
            elif c.reply is not None:
                entries.append(_spoken(c, stored.get(c.id)))
            else:
                entries.append(render(c.tool, c.id, *stored[c.id]))
            log_event(logger, logging.INFO, "vapi_tool_call", tool=c.tool, tool_call_id=c.id,
                      outcome=json.loads(entries[-1]["result"])["status"])
        return entries

    def _open(self) -> list[_ToolCall]:
        return [c for c in self.calls if c.code is None]

    def _refuse_the_rest(self, code: str) -> None:
        for c in self._open():
            c.code = code

    def _admitted(self) -> bool:
        """The limits. A refused tool call gets an ordinary answer, so that nothing is sent again by itself."""
        total = self.runtime.tool_total.admit(None)
        for c in self._open():
            if not (total and self.runtime.tool_limit.admit(self.vapi_call_id)):
                c.code = BUSY
        return bool(self._open())

    # -- the call -------------------------------------------------------------------------------------

    async def _ready(self) -> tuple[ProvisionedUser, ResolvedCall] | str:
        """The current call and its user, or why there is none. Waits for a bind; holds no connection between polls."""
        if self.runtime.session_factory is None:
            return UNAVAILABLE
        if self.runtime.login_gate is not None:
            await self.runtime.login_gate.ensure()
        loop, waiting = asyncio.get_running_loop(), self.runtime.tool_waiting
        until, mine = loop.time() + WAIT_SECONDS, False
        try:
            while (found := await self._find()) is None:
                if not mine:
                    if self.vapi_call_id in waiting:
                        return BUSY
                    if len(waiting) >= MAX_WAITING:
                        return CALL_NOT_READY
                    waiting.add(self.vapi_call_id)
                    mine = True
                if loop.time() + POLL_SECONDS > until:
                    return CALL_NOT_READY
                await asyncio.sleep(POLL_SECONDS)
            return found
        finally:
            if mine:
                waiting.discard(self.vapi_call_id)

    async def _find(self) -> tuple[ProvisionedUser, ResolvedCall] | str | None:
        """``None``: not bound, or bound and not confirmed yet. Both can still change."""
        factory = self.runtime.session_factory
        call = await resolve_call(factory, self.vapi_call_id)
        if call is None:
            return None
        user = await resolved_user(factory, call)
        if user is None:
            return CALL_NOT_READY
        lease = await self.store.lease(user, call.call_id)
        status, fresh = lease or (None, False)
        if status == "bound":
            return None
        if status != "active":
            return STALE_CALL
        if fresh:
            return user, call
        answer = await self.runtime.vapi.check(self.vapi_call_id, str(call.call_id))
        if answer == LIVE:
            live = await self.store.confirm_live(user, call.call_id, self.vapi_call_id)
            return (user, call) if live else STALE_CALL
        if answer == ENDED:
            await self.store.end_call(user, call.call_id, call.generation, "provider")
            return STALE_CALL
        return CALL_NOT_READY

    # -- one tool call --------------------------------------------------------------------------------

    async def _one(self, user: ProvisionedUser, call: ResolvedCall, c: _ToolCall) -> str | None:
        """Make sure that an event for this ID is stored (``None``), or say why there is none."""
        started = time.monotonic()
        query = c.args.get("query")
        asks = c.tool == "lookup_spec" and isinstance(query, str) and bool(query.strip()) and len(query) <= MAX_QUESTION
        try:
            repeat = await self.store.replay(user, call.call_id, c.id) is not None
            if repeat and not asks:
                return None
            capture = await self.store.capture(user, call.call_id)
            if capture is None:
                return STALE_CALL
            if asks:
                c.reply = await brain.respond(self.store, user, capture, pin=self.runtime.brain_pin, tool_call_id=c.id,
                                              query=query, repeat=repeat, deadline=self.deadline)
                if c.reply is not None:
                    return None if c.reply.text is not None else STALE_CALL
                if repeat:
                    return None
                result, turn = await self._lookup(capture.config, query, c)
                done = await self.store.release(
                    user, capture, tool_call_id=c.id, response={"tool": c.tool, **result}, question_text=query,
                    latency_ms=_elapsed(started), **turn)
            else:
                result, state = _without_lookup(c)
                done = await self.store.record_event(user, capture, c.id, {"tool": c.tool, **result}, state)
        except ConversationRefused:
            return STALE_CALL
        except self.errors as exc:
            log_event(logger, logging.ERROR, "vapi_webhook_unavailable", error=type(exc).__name__)
            return UNAVAILABLE
        if isinstance(done, Refused):
            return UNAVAILABLE if done.code == INVALID_INPUT else STALE_CALL
        return None

    async def _lookup(self, config: dict, query: str, c: _ToolCall) -> tuple[dict[str, Any], dict[str, Any]]:
        """The stored result, and what its turn records. The answer's text is in the turn only."""
        def refused(code: str, reason: str | None = None) -> tuple[dict, dict]:
            outcome = {"clarification": "clarification", "ambiguous": "clarification", "lookup_failed": "error"}
            return ({"status": code, "source_grounded": False, **({"reason": reason} if reason else {})},
                    {"outcome": outcome.get(code, "refused"), "refusal_reason": code})

        vehicle = question.vehicle_of(config)
        args = {name: value for name in ("year", "make", "model", *question.CODES, *VARIANTS) if (value := c.text(name))}
        if (code := question.check(query, args, vehicle)) is not None:
            return refused(code, REASONS[code])
        context = {name: vehicle[name] for name in VARIANTS if name in vehicle}
        context.update({name: question.code_of(args[name]) for name in question.CODES if name in args})
        try:
            found = await self.lookup(query, vehicle, context)
            answer = format_records(found.records, include_vehicle=False)
        except SpecificationRefusal as exc:
            return refused(exc.code, str(exc))  # a fixed text of spec_retrieval
        except Exception as exc:  # noqa: BLE001 - an outage is reported, never guessed around
            log_event(logger, logging.ERROR, "vapi_lookup_failed", error=type(exc).__name__)
            return refused("lookup_failed")
        if ungrounded_numbers(answer, found.records):
            return refused("unverified")
        if not 0 < len(answer) <= MAX_ANSWER:  # never cut
            return refused(UNAVAILABLE)
        record = found.records[0]
        return ({"status": "answered", "source_grounded": True, "source": found.source},
                {"outcome": "answered", "answer_text": answer, "state": {
                    "work_component": record.component, "work_operation": record.operation,
                    "work_spec_type": record.spec_type}})


def _spoken(c: _ToolCall, stored: tuple[dict, str | None] | None) -> dict[str, Any]:
    """The Brain's reply, sent at once (A6): the stored turn's text if it was kept, otherwise its own text."""
    reply = c.reply
    if not reply.clock.fresh():
        return _entry(c.tool, c.id, {"status": BRAIN_UNAVAILABLE, "source_grounded": False,
                                     "answer": brain_refusal(BRAIN_UNAVAILABLE, True), "simulated": True})
    if reply.kept:  # the stored response carries "simulated" (brain.answer)
        return render(c.tool, c.id, *stored)
    return _entry(c.tool, c.id, {"status": reply.status, "source_grounded": False, "answer": reply.text,
                                 "simulated": True})


def _without_lookup(c: _ToolCall) -> tuple[dict[str, Any], dict[str, Any]]:
    """The fixed result of a tool that looks nothing up, and its change of the work context."""
    if c.tool == "confirm_vehicle":
        return {"status": "confirm_in_app"}, {}
    if c.tool == "look_at_part":
        return {"status": "not_available"}, {}
    if c.tool == UNKNOWN_TOOL:
        return {"status": "unknown_tool"}, {}
    given = {name: question.code_of(value) for name in ("component", "operation") if (value := c.text(name))}
    clear = c.args.get("clear") or False
    if (c.tool != "set_work_context" or not (given or clear) or not isinstance(clear, bool)
            or any(code not in question.CODES[name] for name, code in given.items())):
        return {"status": INVALID_REQUEST}, {}
    # Another part: what was known about the old one no longer counts.
    state = dict.fromkeys(("work_component", "work_operation", "work_spec_type")) if clear or "component" in given else {}
    return {"status": "remembered"}, {**state, **{f"work_{name}": code for name, code in given.items()}}
