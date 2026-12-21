"""Voice sessions and utterances (ADR-0013; VC-2): the conversational orchestration plane's routes.

Contract: ``docs/architecture/05-api-v1.md``. Behind ``CARVIS_VOICE_SESSIONS`` (off by default): off, every route here
answers 404 to an authenticated caller.

**Session identity.** There is no ``voice_sessions`` table yet (VC-4). A session is a call generation that no provider
knows: start inserts the conversation's next call without a bind nonce (it supersedes the open call, as call start does),
and ``session_id`` is that call's ID. A call that was offered to Vapi (a bind nonce or a Vapi call ID) is never a session.
A session is over when its call is (ended, superseded, its conversation ended, its vehicle archived or edited).

**Authority.** The caller owns the session's conversation, in any workspace they are a member of; another user's, unknown
and malformed IDs are one 404. No ``X-Workspace-Id``: the ID names its workspace. The vehicle is the conversation's confirmed
snapshot; nothing in an utterance can name, change or confirm a vehicle (D-19; vehicle candidates are VC-5).

**An utterance** (``Idempotency-Key`` required) is classified by the fixture intent model, or by the untrusted
``device_intent`` the app sends, validated strictly (M1); the router decides (``voice.router``), defaulting to the Brain:

- ``answer``: a technical (or unclassified) turn runs the typed-question transaction unchanged
  (``api_v1.questions.answer_question``), on the session's own call, recorded exactly as a typed question: the same
  pin, gate, refusals, freshness, repeat semantics and synthetic-only rule (409 ``answers_unavailable`` elsewhere);
- ``clarification``: the model output was rejected; a reviewed clarification phrase;
- ``phrase`` and ``control``: a reviewed phrase, slots filled from server records, checked by the output guard (M5).

**Speech (VC-3).** ``text`` is what the app shows, verbatim: the turn's text, the Brain's refusal, or a rendered reviewed phrase,
never model-written text. ``speech`` is how it is read: ``spoken_text`` is its spoken form (``voice.spoken``), split into the
compiler's segments with their kinds (statement, condition, warning, caution) and whether each carries a value. For the
Brain's text (``kind: answer``) ``speech.ticket`` is a signed speech ticket (``voice.tickets``; M6) bound to the caller, the
conversation, the session, its generation, the turn and the utterance's key, with the hash of every segment and of the
whole spoken text: the app speaks nothing protected without it. Reviewed phrases carry no ticket in VC-3. Session start
returns the public key that verifies the tickets. ``context_version`` is 0 until session context exists (VC-4).

**Audit (M8).** Every utterance on a session the caller owns emits exactly one routing audit event without text
(``voice.audit``): a phrase, an answer, and a refusal alike, whether the refusal comes from the session's state (409
``conversation_ended``, ``stale_generation``, ``snapshot_stale``) or from the typed transaction (409, 422, 429, 503), with the
refusal's reason as the outcome. A request refused before that (authentication, the setting, the key, the body, the utterance
limit, a session that is unknown or not the caller's) writes none. The event's ``session`` is the conversation's log prefix
(as the store's lines) with the call ``generation``. Logs never carry the transcript, the phrase text or the key.
"""
from __future__ import annotations

import time
import uuid
from typing import Annotated, Literal

from fastapi import Depends, Request, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue
from sqlalchemy import text

# The store and api_v1.questions import this package, so their names are read when a request runs (see api_v1.conversations).
import api_v1.questions as questions
import conversation_store.store as store
from api_v1.auth import Caller, current_caller, tenant, unavailable
from api_v1.errors import (CONVERSATION_ENDED, NOT_FOUND, RATE_LIMITED, SNAPSHOT_STALE, STALE_GENERATION,
                           VALIDATION_FAILED, VEHICLE_ARCHIVED, ApiError, ErrorEnvelope)
from api_v1.history import Turn, _id_or_404
from api_v1.routes import router
from api_v1.vehicles import _idempotency_key, _savepoint, idempotency_header, storable_text
from voice import audit, fixture_model, intents, phrases, spoken, tickets
from voice.router import BRAIN, CLARIFY, CONTROL_ROUTE, decide

FOLLOW_UP_WINDOW_S = 10  # ADR-0013 §4, initial; the app keeps the window (VC-1, VC-4)
IDLE_TIMEOUT_S = 300
CONTEXT_VERSION = 0  # no session context before VC-4
MAX_TRANSCRIPT = 2000  # questions.MAX_QUESTION, unreadable while this module loads; a test keeps them equal

# The caller's own call, in every status, with what decides whether it is a live session: never a filter, always data.
SESSION = ("SELECT k.conversation_id, k.generation, k.status IN {open} AND {current} AS current, "
           "k.vapi_call_id IS NULL AND k.bind_nonce_hash IS NULL AS voice, c.ended_at IS NOT NULL AS conversation_over, "
           "v.archived_at IS NOT NULL AS archived, v.version <> s.vehicle_version AS stale, s.config "
           "FROM carvis.calls AS k "
           "JOIN carvis.conversations AS c ON c.id = k.conversation_id AND c.workspace_id = k.workspace_id "
           "JOIN carvis.vehicle_snapshots AS s ON s.id = c.vehicle_snapshot_id AND s.workspace_id = c.workspace_id "
           "JOIN carvis.vehicles AS v ON v.id = s.vehicle_id AND v.workspace_id = s.workspace_id "
           "WHERE k.id = :call AND c.user_id = :u AND k.workspace_id = ANY(:ws)")


def _errors(**described: str) -> dict:
    common = {"401": "Missing or unacceptable credentials",
              "404": "Unknown, not yours (one response), or voice sessions are off",
              "422": "Invalid request", "500": "Unexpected error", "503": "Temporarily unavailable (retryable)"}
    return {int(status): {"model": ErrorEnvelope, "description": description}
            for status, description in sorted({**common, **{k[1:]: v for k, v in described.items()}}.items())}


class Policy(BaseModel):
    follow_up_window_s: int = Field(description="Seconds the app listens without a wake word after CARVIS speaks.")
    idle_timeout_s: int = Field(description="Seconds without a turn after which the app ends the session.")


class SpeechKey(BaseModel):
    algorithm: Literal["Ed25519"]
    key_id: str = Field(description="The first 16 hexadecimal digits of the SHA-256 of the public key.")
    public_key: str = Field(description="The raw 32-byte Ed25519 public key, base64url without padding.")


class SessionStarted(BaseModel):
    session_id: uuid.UUID = Field(description="The session; until VC-4 it is the ID of its call generation.")
    generation: int
    policy: Policy
    speech_key: SpeechKey = Field(description="The key that verifies this server's speech tickets (VC-3). A release "
                                              "build verifies with its bundled key instead and needs this one to match.")


def _transcript(value: str) -> str:
    if not value.strip():
        raise ValueError("the transcript is empty")
    return storable_text(value)


class UtteranceAsk(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    transcript: Annotated[str, Field(min_length=1, max_length=MAX_TRANSCRIPT), AfterValidator(_transcript)]
    device_intent: JsonValue = Field(None, description="An on-device model's structured intent: untrusted, validated "
                                                       "strictly; an invalid one gets a clarification.")


class SpeechSegment(BaseModel):
    spoken: str = Field(description="The segment's spoken form.")
    kind: Literal["statement", "condition", "warning", "caution"]
    values: bool = Field(description="It carries a number, unit, symbol or code: read again from its start if a duck "
                                     "overlapped it.")


class Speech(BaseModel):
    ticket: str | None = Field(description="The signed speech ticket of the Brain's text (`kind: answer`); null for a "
                                            "reviewed phrase, and when the text may not be spoken.")
    spoken_text: str = Field(description="How `text` is read: its spoken form, the segments joined by single spaces.")
    spoken_form: str = Field(description="The version of the spoken form.")
    segments: list[SpeechSegment] = Field(description="The compiler's segments of `text`, in order, as they are read.")


class UtteranceReply(BaseModel):
    kind: Literal["answer", "clarification", "phrase", "control"] = Field(
        description="`answer`: the Brain's turn (answer or refusal); `clarification`: say it again; `phrase`: a reviewed "
                    "conversational phrase; `control`: a control word was heard (see `control`). Clients treat unknown "
                    "values as `phrase`.")
    status: str | None = Field(description="For `answer`: `answered` or the refusal, as for a typed question; else null.")
    control: str | None = Field(description="For `control`: `stop`, `wait`, `repeat`, `continue` or `end`; else null.")
    turn: Turn | None = Field(description="For `answer`: the recorded turn, as in the turn reads; else null.")
    text: str = Field(description="What to show, verbatim: the turn's text, the Brain's refusal, or a reviewed phrase.")
    speech: Speech
    context_version: int = Field(description="Always 0 until session context exists (VC-4).")


async def voice_sessions_on(caller: Caller = Depends(current_caller)) -> None:
    """The setting, as the first route dependency: it runs right after the caller is authenticated (the router's own
    dependency, solved once per request) and before the route's headers and body are validated, so an authenticated caller
    gets 404 while the setting is off, whatever the request holds."""
    if not caller.runtime.voice_sessions:
        raise ApiError(NOT_FOUND, "voice_sessions_off")


async def _session(request: Request, caller: Caller, session_id: uuid.UUID):
    """The caller's session row (any state); 404 unless it is the caller's call and no provider's."""
    async with tenant(request, caller) as session:
        row = (await session.execute(
            text(SESSION.format(open=store.OPEN_CALL, current=store.CURRENT_CALL)),
            {"call": session_id, "u": caller.user.user_id,
             "ws": store.DurableConversationStore._workspaces(session)})).first()
    if row is None or not row.voice:
        raise ApiError(NOT_FOUND, "session_not_found")
    return row


def _live(row) -> None:
    """409 unless the session can take an utterance: its conversation open, its call current, its snapshot current."""
    if row.conversation_over:
        raise ApiError(CONVERSATION_ENDED, "conversation_ended")
    if not row.current:
        raise ApiError(STALE_GENERATION, "stale_generation")
    if row.archived or row.stale:
        raise ApiError(SNAPSHOT_STALE, "snapshot_stale")


def _prefix(value: uuid.UUID | None) -> str | None:
    return value.hex[-8:] if value is not None else None


def _speech(segments: tuple[tickets.SpokenSegment, ...], ticket: str | None) -> Speech:
    return Speech(ticket=ticket, spoken_text=tickets.spoken_text(segments), spoken_form=spoken.VERSION,
                  segments=[SpeechSegment(spoken=s.spoken, kind=s.kind, values=s.values) for s in segments])


def _key(caller: Caller) -> tickets.SpeechKey:
    key = caller.runtime.speech_key
    if not isinstance(key, tickets.SpeechKey):  # load_settings refuses boot without one while the routes are on
        raise unavailable("speech_key_missing")
    return key


def _vehicle(config: dict) -> str:
    """The vehicle slot: the confirmed snapshot's make and model, a server record (the guard still checks it)."""
    return " ".join(str(config.get(name) or "").strip() for name in ("make", "model")).strip()


@router.post("/conversations/{conversation_id}/voice-sessions", status_code=201, response_model=SessionStarted,
             dependencies=[Depends(voice_sessions_on)],
             responses=_errors(_409="The conversation has ended, or its vehicle was archived or has changed",
                               _429="Too many conversations, calls and sessions started"),
             operation_id="start_voice_session", summary="Start a voice session in your open conversation",
             description="Behind CARVIS_VOICE_SESSIONS (off: 404). Starts the conversation's next call generation with no "
                         "provider and supersedes its open call. Not idempotent; an Idempotency-Key is ignored.")
async def start_voice_session(conversation_id: str, request: Request,
                              caller: Caller = Depends(current_caller)) -> SessionStarted:
    conversation = _id_or_404(conversation_id, "conversation_not_found")
    key = _key(caller)
    if not caller.runtime.conversation_limit.admit(caller.user.user_id):
        raise ApiError(RATE_LIMITED, "conversation_rate_limited")
    async with tenant(request, caller) as session:
        result, error = await _savepoint(session, store.INSERT_CALL, {"conversation": conversation})
        if error is not None:
            raise {store.NOT_FOUND: ApiError(NOT_FOUND, "conversation_not_found"),
                   store.CONVERSATION_ENDED: ApiError(CONVERSATION_ENDED, "conversation_ended"),
                   store.VEHICLE_ARCHIVED: ApiError(VEHICLE_ARCHIVED, "vehicle_archived"),
                   store.SNAPSHOT_STALE: ApiError(SNAPSHOT_STALE, "snapshot_stale"),
                   }.get(store._refusal(error), error)
        call = result.one()
    return SessionStarted(session_id=call.id, generation=call.generation,
                          policy=Policy(follow_up_window_s=FOLLOW_UP_WINDOW_S, idle_timeout_s=IDLE_TIMEOUT_S),
                          speech_key=SpeechKey(algorithm=tickets.ALGORITHM, key_id=key.key_id,
                                               public_key=tickets.b64url(key.public)))


@router.post("/voice-sessions/{session_id}/utterances", response_model=UtteranceReply,
             dependencies=[Depends(voice_sessions_on), Depends(idempotency_header)],
             responses=_errors(_409="The session is over (`stale_generation`), its conversation has ended, its vehicle "
                                    "has changed (`snapshot_stale`), or answers are not available in this workspace "
                                    "(`answers_unavailable`)",
                               _422="Invalid body or Idempotency-Key, or the key was used for another question",
                               _429="Too many utterances or questions",
                               _503="Temporarily unavailable, or the answer was not sent in time; retry with the same "
                                    "Idempotency-Key"),
             operation_id="send_utterance", summary="Send what the technician said in your voice session",
             description="Behind CARVIS_VOICE_SESSIONS (off: 404). The server classifies the utterance (or validates the "
                         "app's `device_intent`) and routes it, defaulting to the Brain: a technical turn is the typed "
                         "question's transaction, unchanged. Never returns model-written text; the Brain's text comes "
                         "with a signed speech ticket (`speech.ticket`).")
async def send_utterance(session_id: str, body: UtteranceAsk, request: Request,
                         caller: Caller = Depends(current_caller)) -> UtteranceReply:
    started = time.monotonic()
    call = _id_or_404(session_id, "session_not_found")
    client_key = _idempotency_key(request)
    if client_key is None:
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    key = _key(caller)
    if not caller.runtime.utterance_limit.admit(caller.user.user_id):
        raise ApiError(RATE_LIMITED, "utterance_rate_limited")
    row = await _session(request, caller, call)

    device = body.device_intent is not None
    output = body.device_intent if device else fixture_model.classify(body.transcript)
    result = intents.validate(output, body.transcript, phrase_ids=phrases.LIBRARY.phrases)
    decision = decide(result)
    accepted = isinstance(result, intents.Intent)

    def emitted(outcome: str, *, turn: uuid.UUID | None = None, guard: str = "not_applicable",
                phrase: str | None = None, fallback: bool = False) -> None:
        audit.emit(audit.RoutingEvent(
            session=store._session_prefix(row.conversation_id), generation=row.generation, turn=_prefix(turn), intent=decision.intent, route=decision.route,
            model="device" if device else fixture_model.MODEL_ID,
            model_version="unversioned" if device else fixture_model.MODEL_VERSION,
            schema_result="valid" if accepted else result.reason, grounding_result="not_applicable",
            guard_result=guard, fallback=decision.fallback or fallback,
            inherited_slots=result.inherited() if accepted else (),
            confidence_bucket=intents.confidence_bucket(result.confidence if accepted else None), phrase=phrase,
            outcome=outcome, elapsed_ms=round((time.monotonic() - started) * 1000)))

    try:
        _live(row)
    except ApiError as refused:  # the same event as a refusal from the typed transaction below
        emitted(refused.reason)
        raise
    if decision.route == BRAIN:
        try:
            # The Brain gets the transcript after the inbound normalizer (ADR-0013 M2); the model saw it as heard.
            answered = await questions.answer_turn(request, caller, row.conversation_id, client_key,
                                                   spoken.normalize_heard(body.transcript), session_call=call,
                                                   started=started)
        except ApiError as refused:
            emitted(refused.reason)
            raise
        reply = answered.reply
        emitted(reply.status, turn=reply.turn.id if reply.turn is not None else None)
        segments = tickets.spoken_segments(answered.segments)
        ticket = tickets.answer_ticket(key, answered, segments, tickets.Binding(
            user=caller.user.user_id, conversation=row.conversation_id, session=call, generation=row.generation,
            utterance=tickets.utterance(client_key)))
        return UtteranceReply(kind="answer", status=reply.status, control=None, turn=reply.turn, text=reply.text,
                              speech=_speech(segments, ticket), context_version=CONTEXT_VERSION)

    slots = phrases.LIBRARY.phrases[decision.phrase_id].slots
    values = {"vehicle": _vehicle(row.config or {})} if "vehicle" in slots else {}
    rendered = phrases.render(decision.phrase_id, values, seed=f"{call}:{client_key}")
    emitted("fallback" if rendered.fallback else "rendered", guard=rendered.guard_result, phrase=rendered.phrase_id,
            fallback=rendered.fallback)
    kind = "clarification" if decision.route == CLARIFY else "control" if decision.route == CONTROL_ROUTE else "phrase"
    from brain.compile import STATEMENT, Segment

    return UtteranceReply(kind=kind, status=None, control=decision.control, turn=None, text=rendered.text,
                          speech=_speech(tickets.spoken_segments((Segment(rendered.text, STATEMENT),)), None),
                          context_version=CONTEXT_VERSION)


@router.post("/voice-sessions/{session_id}/end", status_code=204, response_class=Response, responses=_errors(),
             dependencies=[Depends(voice_sessions_on)],
             operation_id="end_voice_session", summary="End your voice session",
             description="Behind CARVIS_VOICE_SESSIONS (off: 404). Ends the session's call generation; 204 whether it was "
                         "open or already over.")
async def end_voice_session(session_id: str, request: Request, caller: Caller = Depends(current_caller)) -> Response:
    call = _id_or_404(session_id, "session_not_found")
    row = await _session(request, caller, call)
    async with tenant(request, caller) as session:
        await session.execute(text(store.END_CALL), {
            "call": call, "generation": row.generation, "reason": "app", "u": caller.user.user_id,
            "ws": store.DurableConversationStore._workspaces(session)})
    return Response(status_code=204)
