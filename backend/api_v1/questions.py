"""Ask a typed question: ``POST /v1/conversations/{id}/questions`` (M4-5).

Contract: ``docs/architecture/05-api-v1.md``. Stage S works end to end without live Vapi, and the app has a fallback when
the microphone is unavailable.

**One answer path.** The question goes into the Brain's answer transaction (``brain.answer.respond``), the same one that
version 2 of ``/vapi-tool`` uses: the same pin (S0), gate, compiler, refusals, A2 last check and A6 freshness. It runs only
in a synthetic workspace (Stage S); anywhere else nothing answers and the reply is 409 ``answers_unavailable``. There is no
legacy or Qdrant fallback.

**Authority.** The caller owns the conversation, in any workspace they are a member of; unknown IDs and other users' are one
404. No ``X-Workspace-Id``: the ID names its workspace. The vehicle is the conversation's confirmed snapshot, read inside the
answer transaction; the body is only the question.

**Which call.** Every turn belongs to a call. A typed question goes on the conversation's current call: a voice call that is
live, or a ``created`` call (one no provider has bound: a typed call, or a voice call still waiting for its bind). With no open call it starts one without a bind nonce, which no
provider can ever bind; a voice call started later supersedes it as usual. An open call that is not current (a voice call
bound but not yet confirmed, or one whose provider lease has lapsed) is 409 ``call_in_progress``: a typed question never ends a voice
call; the app ends it first.

**Retries.** ``Idempotency-Key`` is required. It names one question of the conversation (``tool_call_id``, ``typed:`` and
its SHA-256), so a retry on the same call is the protocol's *repeat* (section 5): evaluated again under the same locks,
nothing added, and the stored text is returned only if it is still the same answer. A key reused with another question is
422 ``idempotency_key_reused``; a key whose question was asked on a call that is no longer current is 409
``stale_generation``, because it can be neither repeated there nor recorded twice: ask again with a new key.

**Freshness.** The reply is sent only within ``brain.answer.LIFETIME`` of A1 (A6). Later it is 503 (retryable) and the turn
stays recorded; a retry with the same key re-evaluates it.

Logs carry the event name, a fixed outcome and the elapsed time: never the question, the answer or the key.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy import text

# The store and brain.answer import this package (through api_v1.vehicles), so their names are read when a request runs,
# never while the modules load (see api_v1.conversations).
import conversation_store.store as store
from api_v1.auth import Caller, current_caller, database_errors, tenant, unavailable
from api_v1.errors import (ANSWERS_UNAVAILABLE, CALL_IN_PROGRESS, CONVERSATION_ENDED, IDEMPOTENCY_KEY_REUSED,
                           NOT_FOUND, RATE_LIMITED, SNAPSHOT_STALE, STALE_GENERATION, VALIDATION_FAILED, VEHICLE_ARCHIVED, ApiError,
                           ErrorEnvelope)
from api_v1.history import _TURN_COLUMNS, Turn, _feedback, _id_or_404, _references, _turn_fields
from api_v1.routes import router
from api_v1.vehicles import _idempotency_key, _savepoint, idempotency_header, storable_text
from log_config import log_event

logger = logging.getLogger("carvis.v1")
DEADLINE_SECONDS = 10.0  # instead of the /v1 deadline: finding the call, then the answer transaction (at most LIFETIME)
KEY_PREFIX = "typed:"
MAX_QUESTION = 2000  # store.MAX_QUESTION, which cannot be read while this module loads (a test keeps them equal)

# The conversation, the caller's own: its workspace's marker, whether it ended, whether its vehicle changed since.
STATE = ("SELECT s.vehicle_id, c.workspace_id, c.ended_at IS NOT NULL AS ended, "
         "(SELECT w.synthetic FROM carvis.workspaces AS w WHERE w.id = c.workspace_id) AS synthetic, "
         "v.version <> s.vehicle_version AS stale FROM carvis.conversations AS c "
         "JOIN carvis.vehicle_snapshots AS s ON s.id = c.vehicle_snapshot_id AND s.workspace_id = c.workspace_id "
         "JOIN carvis.vehicles AS v ON v.id = s.vehicle_id AND v.workspace_id = s.workspace_id "
         "WHERE c.id = :conversation AND c.user_id = :u AND c.workspace_id = ANY(:ws)")
# The conversation's newest open call, and whether it is current (store.CURRENT_CALL and store.OPEN_CALL, read at request
# time).
OPEN_CALL = ("SELECT k.id, {current} AS current FROM carvis.calls AS k "
             "WHERE k.conversation_id = :conversation AND k.workspace_id = ANY(:ws) AND k.status IN {open} "
             "ORDER BY k.generation DESC LIMIT 1")
# The key's turn on any call of the conversation: a key names one question of the conversation, not of one call.
STORED_QUESTION = ("SELECT t.call_id, t.question_text FROM carvis.turns AS t WHERE t.conversation_id = :conversation "
                   "AND t.workspace_id = ANY(:ws) AND t.tool_call_id = :key")
TURN = (f"SELECT {_TURN_COLUMNS} FROM carvis.turns AS t "
        "JOIN carvis.conversations AS c ON c.id = t.conversation_id AND c.workspace_id = t.workspace_id "
        "WHERE t.call_id = :call AND t.tool_call_id = :key AND c.workspace_id = :ws AND c.user_id = :u")

_RESPONSES = {
    401: {"model": ErrorEnvelope, "description": "Missing or unacceptable credentials"},
    404: {"model": ErrorEnvelope, "description": "Unknown conversation, or not yours (one response)"},
    409: {"model": ErrorEnvelope, "description": "The conversation has ended, its vehicle was archived or has changed "
                                                 "(`snapshot_stale`), a voice call is bound but not yet confirmed, or has lapsed "
                                                 "(`call_in_progress`), or answers are not available in this workspace "
                                                 "(`answers_unavailable`)"},
    422: {"model": ErrorEnvelope, "description": "Invalid body or Idempotency-Key, or the key was used for another "
                                                 "question"},
    429: {"model": ErrorEnvelope, "description": "Too many questions"},
    500: {"model": ErrorEnvelope, "description": "Unexpected error"},
    503: {"model": ErrorEnvelope, "description": "Temporarily unavailable, or the answer was not sent in time; retry "
                                                 "with the same Idempotency-Key"}}


def _question(value: str) -> str:
    if not value.strip():
        raise ValueError("the question is empty")
    return storable_text(value)


class QuestionAsk(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: Annotated[str, Field(min_length=1, max_length=MAX_QUESTION), AfterValidator(_question)]


class QuestionReply(BaseModel):
    status: str = Field(description="`answered`, or the refusal: `clarification`, `unsupported`, `incomplete`, "
                                    "`conflict`, `unverified` or `brain_unavailable`. Clients handle unknown values as a "
                                    "refusal.")
    text: str = Field(description="What to show, exactly as it would be spoken; it begins with \"Simulated data.\"")
    simulated: bool = Field(description="Always true: only a synthetic workspace is answered (Stage S).")
    turn: Turn | None = Field(description="The recorded turn whose text this is, with its evidence and provenance; null "
                                          "when the text is not a recorded turn's (a retry whose evaluation changed).")


@dataclass(frozen=True)
class TypedAnswer:
    """The transaction's result with the compiler's segment metadata of its text (``brain.compile.Segment``; VC-3). Only
    :func:`answer_turn` builds one, after ``brain.answer.respond`` returned; the voice plane signs speech tickets only from
    it (``voice.tickets.answer_ticket``), never from a string. The typed route sends only ``reply``."""
    reply: QuestionReply
    segments: tuple[Any, ...]


def _logged(outcome: str, started: float) -> None:
    log_event(logger, logging.INFO, "typed_question", outcome=outcome,
              elapsed_ms=round((time.monotonic() - started) * 1000))


def tool_call_id(key: str) -> str:
    """The turn's key on its call: never the client's key itself, and never one Vapi could send."""
    return KEY_PREFIX + hashlib.sha256(key.encode("ascii")).hexdigest()


async def _call(request: Request, caller: Caller, conversation: uuid.UUID, key: str, question: str,
                expected: uuid.UUID | None = None) -> tuple[uuid.UUID, bool]:
    """The call the question goes on, started if there is none, and whether this key already has a turn there. With
    ``expected`` (a voice session's call, VC-2) the question goes only on that call, while it is the conversation's newest
    open call; otherwise 409 ``stale_generation``, and no call is started."""
    async with tenant(request, caller) as session:
        params = {"conversation": conversation, "u": caller.user.user_id,
                  "ws": store.DurableConversationStore._workspaces(session)}
        state = (await session.execute(text(STATE), params)).first()
        if state is None:
            raise ApiError(NOT_FOUND, "conversation_not_found")
        # The locks of a new call, in the global order (vehicle, conversation): two first questions at once start one call.
        await session.execute(text(store.LOCK_VEHICLE), {"vehicle": state.vehicle_id, "wsid": state.workspace_id})
        await session.execute(text(store.LOCK_CONVERSATION), params)
        state = (await session.execute(text(STATE), params)).one()
        if state.synthetic is not True:  # checked again in the answer transaction; here so that nothing is written
            raise ApiError(ANSWERS_UNAVAILABLE, "answers_unavailable")
        # Archiving the vehicle ends the conversation (and changes its version): ended comes first. An edited vehicle
        # leaves a current call open, which could then never answer.
        if state.ended:
            raise ApiError(CONVERSATION_ENDED, "conversation_ended")
        if state.stale:
            raise ApiError(SNAPSHOT_STALE, "snapshot_stale")
        stored = (await session.execute(text(STORED_QUESTION), {**params, "key": key})).first()
        if stored is not None and stored.question_text is not None and stored.question_text != question:
            raise ApiError(IDEMPOTENCY_KEY_REUSED, "idempotency_key_reused")
        found = (await session.execute(text(OPEN_CALL.format(current=store.CURRENT_CALL, open=store.OPEN_CALL)),
                                       params)).first()
        if expected is not None and (found is None or found.id != expected):
            raise ApiError(STALE_GENERATION, "stale_generation")
        # Asked on a call that is over: it cannot be evaluated again there, and a new turn would record it twice.
        if stored is not None and (found is None or stored.call_id != found.id):
            raise ApiError(STALE_GENERATION, "question_on_ended_call")
        if found is not None and not found.current:
            raise ApiError(CALL_IN_PROGRESS, "call_in_progress")
        if found is None:
            result, error = await _savepoint(session, store.INSERT_CALL, {"conversation": conversation})
            if error is not None:
                raise {store.NOT_FOUND: ApiError(NOT_FOUND, "conversation_not_found"),
                       store.CONVERSATION_ENDED: ApiError(CONVERSATION_ENDED, "conversation_ended"),
                       store.VEHICLE_ARCHIVED: ApiError(VEHICLE_ARCHIVED, "vehicle_archived"),
                       store.SNAPSHOT_STALE: ApiError(SNAPSHOT_STALE, "snapshot_stale"),
                       }.get(store._refusal(error), error)
            return result.one().id, False
        return found.id, stored is not None


async def _turn(request: Request, caller: Caller, capture, key: str) -> Turn | None:
    async with tenant(request, caller) as session:
        params = {"call": capture.call_id, "key": key, "ws": capture.workspace_id, "u": caller.user.user_id}
        row = (await session.execute(text(TURN), params)).first()
        if row is None:  # purged in between
            return None
        references = await _references(session, [row.id], capture.workspace_id, caller.user.user_id)
        feedback = await _feedback(session, [row.id], capture.workspace_id, caller.user.user_id)
    return Turn(**_turn_fields(row, references, feedback))


@router.post("/conversations/{conversation_id}/questions", response_model=QuestionReply, responses=_RESPONSES,
             dependencies=[Depends(idempotency_header)], operation_id="ask_question",
             summary="Ask a typed question in your open conversation",
             description="Answered by the same answer transaction as a spoken question, for the conversation's confirmed "
                         "vehicle; only a synthetic workspace is answered (Stage S). `Idempotency-Key` is required: a "
                         "retry is evaluated again and returns the recorded text only while it is still the same answer.")
async def ask_question(conversation_id: str, body: QuestionAsk, request: Request,
                       caller: Caller = Depends(current_caller)) -> QuestionReply:
    started = time.monotonic()
    conversation = _id_or_404(conversation_id, "conversation_not_found")
    client_key = _idempotency_key(request)
    if client_key is None:
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    return await answer_question(request, caller, conversation, client_key, body.text, started=started)


async def answer_question(request: Request, caller: Caller, conversation: uuid.UUID, client_key: str, question: str, *,
                          session_call: uuid.UUID | None = None, started: float | None = None) -> QuestionReply:
    """The typed-question transaction for a validated question and ``Idempotency-Key``."""
    return (await answer_turn(request, caller, conversation, client_key, question, session_call=session_call,
                              started=started)).reply


async def answer_turn(request: Request, caller: Caller, conversation: uuid.UUID, client_key: str, question: str, *,
                      session_call: uuid.UUID | None = None, started: float | None = None) -> TypedAnswer:
    """:func:`answer_question` with the segments of its text. The voice utterance route (VC-2, VC-3) calls it unchanged for
    a technical turn, with ``session_call``: the turn then goes only on that call (:func:`_call`)."""
    started = time.monotonic() if started is None else started
    if not caller.runtime.question_limit.admit(caller.user.user_id):
        _logged("rate_limited", started)
        raise ApiError(RATE_LIMITED, "question_rate_limited")
    request.state.v1_deadline += DEADLINE_SECONDS - caller.runtime.deadline_seconds
    key = tool_call_id(client_key)
    call, repeat = await _call(request, caller, conversation, key, question, session_call)
    answers = store.DurableConversationStore(caller.runtime.session_factory)
    try:
        async with asyncio.timeout_at(request.state.v1_deadline):
            capture = await answers.capture(caller.user, call)
            if capture is None:  # changed since _call: a retry finds the current state
                _logged("call_changed", started)
                raise unavailable("call_changed")
            from brain.answer import respond
            reply = await respond(answers, caller.user, capture, pin=caller.runtime.brain_pin, tool_call_id=key,
                                        query=question, repeat=repeat, deadline=request.state.v1_deadline)
    except TimeoutError:
        raise unavailable("request_deadline") from None
    except database_errors() as exc:
        raise unavailable("database_unavailable") from exc
    if reply is None:
        _logged("not_stage_s", started)
        raise ApiError(ANSWERS_UNAVAILABLE, "answers_unavailable")
    if reply.text is None:  # the call stopped being current before the turn was recorded
        _logged("call_changed", started)
        raise unavailable("call_changed")
    turn = await _turn(request, caller, capture, key) if reply.kept else None
    if not reply.clock.fresh():  # A6, the last step before sending
        _logged("expired", started)
        raise unavailable("answer_expired")
    _logged(reply.status, started)
    return TypedAnswer(QuestionReply(status=reply.status, text=reply.text, simulated=True, turn=turn), reply.segments)
