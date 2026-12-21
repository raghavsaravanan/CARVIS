"""History reads: ``GET /v1/conversations``, ``GET /v1/conversations/{id}``, ``GET /v1/turns/{id}`` (M2 B6a).

Contract: ``docs/architecture/05-api-v1.md`` (provisional); design: the B6 design note, sections 1, 4 and 5.

**Authority.** The verified caller (``current_caller``) and the selected workspace (``X-Workspace-Id``, absent: the
personal workspace; malformed or repeated: 422; not a member: 404), resolved inside the route's one tenant transaction
by the garage helper. History is the caller's own: **every statement** filters by the conversation's owner
(``c.user_id = :u``) and the selected workspace (``c.workspace_id = :ws``), including the follow-up statements whose IDs
come from an earlier filtered statement (defense in depth; each is tested on its own). Row-level security is the second
layer: since M2 B5a (N-8) it too shows a conversation and its turns only to their user. Unknown, malformed, another user's and another
workspace's IDs all answer the same 404. No route reads a user, workspace or vehicle identifier from the query or the
body; only ``cursor`` and ``limit`` are read, each at most once.

**Order.** The list is newest first by conversation ID (UUIDv7: creation time to the millisecond, then random bits),
over the immutable ID, so the keyset cursor is exact; two conversations created in the same millisecond keep a stable
but unspecified relative order. Turns are in asking order, the authoritative ``(calls.generation, turns.seq)``, with an
opaque 11-character position cursor.

**Evidence.** ``evidence[]`` is read only from ``evidence_references``, in citation order, as recorded with the answer
(the version is never resolved to a later one). Its ``status`` is ``simulated`` in a synthetic workspace and
``unresolved`` in any other: the review state is not resolved, and nothing is ever presented as verified (D-13, D-20).
M4-2 adds the provenance of exactly the cited record version (:data:`_PROVENANCE`, :func:`provenance`): document title and
publisher, revision label, page, section, table and a specification's conditions; null where it does not resolve or was
erased (0018), and the source's words only where its rights allow excerpts. The export keeps the items as recorded.

**Simulated** (M2 B7f). ``simulated`` on a conversation and on a turn is the immutable ``synthetic`` marker of its
workspace (D-20): true exactly where Stage S answers, under ``CARVIS_BRAIN_PIN``, and its refusals too; false in every
other workspace. It is read in the same statement as the row, with no default: a marker that could not be read fails
the request rather than look real.

**Feedback** (M2 B6b). Each turn shows the caller's own report on it, or null, with its comment while one is held (B8b).

**Text.** ``question_text`` and ``answer_text`` are returned while they exist; ``text_available: false`` means no text
is held (never recorded, or removed under the 90-day rule; this version cannot say which). The list ``preview`` is the
first 120 characters of the first question still held, computed per request and never stored.

Reads take no locks and write nothing. Logs carry the event name, a fixed outcome and the elapsed time only.
"""
from __future__ import annotations

import base64
import binascii
import logging
import re
import struct
import time
import uuid
from datetime import datetime
from typing import Literal

from fastapi import Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from api_v1.auth import Caller, current_caller, tenant
from api_v1.errors import NOT_FOUND, VALIDATION_FAILED, ApiError, ErrorEnvelope
from api_v1.routes import DEFAULT_LIMIT, MAX_LIMIT, decode_cursor, encode_cursor, router, utc_timestamp
from brain.contracts import EvidenceError, SpecificationBody, digest, parse
from api_v1.vehicles import PG_INT_MAX, UUID_PATTERN, Snapshot, _workspace, workspace_header
from log_config import log_event

logger = logging.getLogger("carvis.v1")

PREVIEW_CHARACTERS = 120
POSITION_LENGTH = 11  # base64url, no padding, of 8 bytes

_ERRORS = {401: {"model": ErrorEnvelope, "description": "Missing or unacceptable credentials"},
           404: {"model": ErrorEnvelope, "description": "Not found: unknown, not yours, or not in the selected "
                                                        "workspace (one response for all three)"},
           422: {"model": ErrorEnvelope, "description": "Invalid query parameters or X-Workspace-Id"},
           500: {"model": ErrorEnvelope, "description": "Unexpected error"},
           503: {"model": ErrorEnvelope, "description": "Temporarily unavailable (retryable)"}}

# --- statements (module constants; the statement-level isolation tests run exactly these) --------------------------

# The workspace's immutable synthetic marker (D-20), for a row of conversations ``c`` or turns ``t``. No COALESCE: a
# marker that cannot be read is NULL and fails the response model, never reads as "not simulated".
_SIMULATED = "(SELECT w.synthetic FROM carvis.workspaces AS w WHERE w.id = {alias}.workspace_id) AS simulated"
SIMULATED_EVIDENCE, UNRESOLVED_EVIDENCE = "simulated", "unresolved"

_PREVIEW = (f"(SELECT left(p.question_text, {PREVIEW_CHARACTERS}) FROM carvis.turns AS p "
            "JOIN carvis.calls AS pk ON pk.id = p.call_id AND pk.workspace_id = p.workspace_id "
            "WHERE p.conversation_id = c.id AND p.workspace_id = c.workspace_id AND p.question_text IS NOT NULL "
            "ORDER BY pk.generation, p.seq LIMIT 1)")
_TURN_COUNT = ("(SELECT count(*) FROM carvis.turns AS n "
               "WHERE n.conversation_id = c.id AND n.workspace_id = c.workspace_id)")
_LIST = ("SELECT c.id, c.created_at, c.last_activity_at, c.ended_at, c.end_reason, s.id AS snapshot_id, "
         "s.vehicle_id, CAST(s.config ->> 'year' AS integer) AS year, s.config ->> 'make' AS make, "
         f"s.config ->> 'model' AS model, {_TURN_COUNT} AS turn_count, {_PREVIEW} AS preview, "
         f"{_SIMULATED.format(alias='c')} "
         "FROM carvis.conversations AS c "
         "JOIN carvis.vehicle_snapshots AS s ON s.id = c.vehicle_snapshot_id AND s.workspace_id = c.workspace_id "
         "WHERE c.workspace_id = :ws AND c.user_id = :u{after} ORDER BY c.id DESC LIMIT :rows")
LIST_CONVERSATIONS = _LIST.format(after="")
LIST_CONVERSATIONS_AFTER = _LIST.format(after=" AND c.id < :after")
GET_SUMMARY = _LIST.format(after=" AND c.id = :id")  # one list item, for the response that creates it (M2 B5b)

_SNAPSHOT_COLUMNS = ("s.id AS snapshot_id, s.vehicle_id, s.vehicle_version, s.schema_version, s.config, "
                     "s.config_hash, s.source, s.confirmed_at")
GET_CONVERSATION = ("SELECT c.id, c.created_at, c.last_activity_at, c.ended_at, c.end_reason, "
                    f"{_SIMULATED.format(alias='c')}, "
                    f"{_SNAPSHOT_COLUMNS} FROM carvis.conversations AS c "
                    "JOIN carvis.vehicle_snapshots AS s ON s.id = c.vehicle_snapshot_id "
                    "AND s.workspace_id = c.workspace_id "
                    "WHERE c.id = :id AND c.workspace_id = :ws AND c.user_id = :u")

DELIVERY_COLUMNS = ("t.resolved_question, t.delivery, t.delivery_segment, t.delivery_segments, t.warning, "
                    "t.warning_noticed")  # VC-4a (0024)
_TURN_COLUMNS = ("t.id, t.conversation_id, t.created_at, t.outcome, t.refusal_reason, t.question_text, "
                 f"t.answer_text, {DELIVERY_COLUMNS}, {_SIMULATED.format(alias='t')}")
_PAGE = (f"SELECT {_TURN_COLUMNS}, k.generation, t.seq FROM carvis.turns AS t "
         "JOIN carvis.calls AS k ON k.id = t.call_id AND k.workspace_id = t.workspace_id "
         "JOIN carvis.conversations AS c ON c.id = t.conversation_id AND c.workspace_id = t.workspace_id "
         "WHERE c.id = :id AND c.workspace_id = :ws AND c.user_id = :u{after} "
         "ORDER BY k.generation, t.seq LIMIT :rows")
TURN_PAGE = _PAGE.format(after="")
TURN_PAGE_AFTER = _PAGE.format(after=" AND (k.generation, t.seq) > (:generation, :seq)")

# The provenance of exactly the cited record version (M4-2): the record with the cited digest, in a scope of the turn's own
# workspace, that has a decision of exactly the cited version (a decision's digest is its record's, by foreign key); never
# another version or another scope. No row, so every column NULL, when any of these does not hold.
_PROVENANCE = ("SELECT d.title, d.publisher, v.label AS revision, r.content, x.allow_excerpt "
               "FROM carvis.evidence_records AS r "
               "JOIN carvis.brain_decisions AS b ON b.record_id = r.id AND b.version = e.state_version "
               "JOIN carvis.document_revisions AS v ON v.id = r.revision_id "
               "JOIN carvis.source_documents AS d ON d.id = v.document_id "
               "LEFT JOIN carvis.source_rights AS x ON x.document_id = d.id "
               "WHERE r.id = e.evidence_id AND r.digest = e.digest "
               "AND r.scope_id IN (SELECT carvis.brain_scope_ids(c.workspace_id))")
REFERENCES = ("SELECT e.turn_id, e.ordinal, e.evidence_id, e.state_version, e.digest, "
              f"{_SIMULATED.format(alias='e')}, p.title, p.publisher, p.revision, p.content, "
              "p.allow_excerpt FROM carvis.evidence_references AS e "
              "JOIN carvis.turns AS t ON t.id = e.turn_id AND t.workspace_id = e.workspace_id "
              "AND t.conversation_id = e.conversation_id "
              "JOIN carvis.conversations AS c ON c.id = t.conversation_id AND c.workspace_id = t.workspace_id "
              f"LEFT JOIN LATERAL ({_PROVENANCE}) AS p ON true "
              "WHERE e.turn_id = ANY(:ids) AND c.user_id = :u AND c.workspace_id = :ws "
              "ORDER BY e.turn_id, e.ordinal")

FEEDBACK = ("SELECT f.turn_id, f.id, f.kind, f.comment, f.created_at FROM carvis.feedback AS f "
            "WHERE f.turn_id = ANY(:ids) AND f.workspace_id = :ws AND f.user_id = :u")

# The turn's own snapshot, through turns.vehicle_snapshot_id (equal to its conversation's by constraint).
GET_TURN = (f"SELECT {_TURN_COLUMNS}, {_SNAPSHOT_COLUMNS} FROM carvis.turns AS t "
            "JOIN carvis.conversations AS c ON c.id = t.conversation_id AND c.workspace_id = t.workspace_id "
            "JOIN carvis.vehicle_snapshots AS s ON s.id = t.vehicle_snapshot_id AND s.workspace_id = t.workspace_id "
            "WHERE t.id = :id AND c.workspace_id = :ws AND c.user_id = :u")


# --- models -------------------------------------------------------------------------------------------

class VehicleRef(BaseModel):
    vehicle_id: uuid.UUID
    snapshot_id: uuid.UUID
    year: int
    make: str
    model: str


class EvidenceItem(BaseModel):
    ordinal: int
    evidence_id: uuid.UUID
    version: int
    # This server version never resolves the source record, revision or review state. ``simulated`` (B7f, additive):
    # the record is synthetic evidence of Stage S; never shown as verified. Clients handle unknown values generically.
    status: Literal["unresolved", "simulated"] = Field(json_schema_extra={"enum": ["unresolved", "simulated"]})


class CitedEvidence(EvidenceItem):
    """An item of a turn read, with the provenance of the cited record version (M4-2, additive). Every field is null when
    it is not known for exactly that version: the version or digest does not match, the record is not in a scope of the
    turn's workspace, or the source was removed (0018). ``section``, ``table`` and ``conditions`` are the source's words,
    so they are null unless the source's rights allow excerpts. ``status`` is unchanged: never ``verified``."""
    title: str | None
    publisher: str | None
    revision: str | None  # the document revision's label
    page: int | None
    section: str | None
    table: str | None
    conditions: list[str] | None  # a specification's own conditions, as recorded; null for other kinds


class FeedbackView(BaseModel):
    id: uuid.UUID
    kind: Literal["incorrect", "unhelpful", "missing"]
    comment: str | None  # null: none was written, or it was removed under the 90-day rule (B8b)
    created_at: str


class Delivery(BaseModel):
    """How a spoken answer was delivered and where its warning stands (VC-4a; ADR-0013 §4 and the owner's amendment of
    2026-12-20). Reported by the app (``POST /v1/turns/{id}/delivery``); null on the turn while nothing is recorded."""
    playback: Literal["complete", "interrupted"] | None = Field(
        description="Read to the end, or stopped (\"Not read to the end\"); null: not reported.")
    segment: int | None = Field(description="The segment reached, 1-based.")
    segments: int | None = Field(description="How many segments the readout had.")
    warning: Literal["generated", "partial", "played", "acknowledged"] | None = Field(
        description="`generated`: in the answer, not yet reached; `partial`: not heard in full (unresolved); `played`: "
                    "read in full, not acknowledged; `acknowledged`: the technician tapped the card. Null: no warning.")
    noticed: bool = Field(description="While `partial`: the unheard-warning notice was heard in full.")


def delivery_of(row) -> Delivery | None:
    """The delivery columns of a turn row, or None when none of them is recorded."""
    if row.delivery is None and row.warning is None:
        return None
    return Delivery(playback=row.delivery, segment=row.delivery_segment, segments=row.delivery_segments,
                    warning=row.warning, noticed=row.warning_noticed)


class Turn(BaseModel):
    id: uuid.UUID
    conversation_id: uuid.UUID
    created_at: str
    outcome: Literal["answered", "refused", "clarification", "error"]
    refusal_reason: str | None
    question_text: str | None
    answer_text: str | None
    text_available: bool
    evidence: list[CitedEvidence]
    feedback: FeedbackView | None  # the caller's own report on this turn (B6b)
    simulated: bool  # Stage S: synthetic evidence, labelled "Simulated data." (B7f; false outside a synthetic workspace)
    # VC-4a (ADR-0013 M3; additive): the standalone question the Brain answered, under the 90-day text rule. Null until the
    # follow-up resolver (VC-4b) records one, and once the text is removed.
    resolved_question: str | None
    delivery: Delivery | None  # VC-4a: how it was read aloud and its warning state; null when nothing is recorded


class TurnPage(BaseModel):
    items: list[Turn]
    next_cursor: str | None


class ConversationSummary(BaseModel):
    id: uuid.UUID
    status: Literal["open", "ended"]
    end_reason: Literal["superseded", "vehicle_archived", "user"] | None
    created_at: str
    last_activity_at: str
    ended_at: str | None
    vehicle: VehicleRef
    turn_count: int
    preview: str | None
    simulated: bool  # a conversation of a synthetic workspace (Stage S, B7f)


class ConversationPage(BaseModel):
    items: list[ConversationSummary]
    next_cursor: str | None


class ConversationDetail(BaseModel):
    id: uuid.UUID
    status: Literal["open", "ended"]
    end_reason: Literal["superseded", "vehicle_archived", "user"] | None
    created_at: str
    last_activity_at: str
    ended_at: str | None
    vehicle: Snapshot  # the snapshot of every turn in ``turns`` (bound by constraint)
    turns: TurnPage
    simulated: bool  # a conversation of a synthetic workspace (Stage S, B7f)


class TurnDetail(Turn):
    vehicle: Snapshot  # this turn's own snapshot


# --- helpers ------------------------------------------------------------------------------------------

def _id_or_404(raw: str, reason: str) -> uuid.UUID:
    if not UUID_PATTERN.fullmatch(raw.lower()):
        raise ApiError(NOT_FOUND, reason)
    return uuid.UUID(raw.lower())


def _canonical_query(request: Request) -> None:
    """``cursor`` and ``limit`` at most once each; ``limit`` as plain decimal digits (no sign, space, point or
    underscore). Every other parameter is ignored and never used."""
    query = request.query_params
    if any(len(query.getlist(name)) > 1 for name in ("limit", "cursor")):
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    if "limit" in query and not re.fullmatch(r"[0-9]{1,4}", query["limit"]):
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")


def encode_position(generation: int, seq: int) -> str:
    return base64.urlsafe_b64encode(struct.pack(">II", generation, seq)).rstrip(b"=").decode("ascii")


def decode_position(cursor: str) -> tuple[int, int]:
    """The ``(generation, seq)`` inside an opaque turn-page cursor, or 422. It only bounds the caller's own rows."""
    if len(cursor) != POSITION_LENGTH or not cursor.isascii():
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    try:
        raw = base64.urlsafe_b64decode(cursor + "=")
    except (binascii.Error, ValueError):
        raise ApiError(VALIDATION_FAILED, "invalid_parameter") from None
    if len(raw) != 8:
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    generation, seq = struct.unpack(">II", raw)
    if not (1 <= generation <= PG_INT_MAX and 1 <= seq <= PG_INT_MAX) or encode_position(generation, seq) != cursor:
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    return generation, seq


def _stamp(value: datetime | None) -> str | None:
    return utc_timestamp(value) if value is not None else None


def conversation_summary(row) -> ConversationSummary:
    return ConversationSummary(
        id=row.id, status="ended" if row.ended_at is not None else "open", end_reason=row.end_reason,
        created_at=utc_timestamp(row.created_at), last_activity_at=utc_timestamp(row.last_activity_at),
        ended_at=_stamp(row.ended_at),
        vehicle=VehicleRef(vehicle_id=row.vehicle_id, snapshot_id=row.snapshot_id, year=row.year, make=row.make,
                           model=row.model),
        turn_count=row.turn_count, preview=row.preview, simulated=row.simulated)


def _snapshot(row) -> Snapshot:
    return Snapshot(id=row.snapshot_id, vehicle_id=row.vehicle_id, vehicle_version=row.vehicle_version,
                    schema_version=row.schema_version, config=row.config, config_hash=row.config_hash,
                    source=row.source, confirmed_at=utc_timestamp(row.confirmed_at))


def _turn_fields(row, references: dict[uuid.UUID, list[EvidenceItem]],
                 feedback: dict[uuid.UUID, FeedbackView]) -> dict:
    return {"id": row.id, "conversation_id": row.conversation_id, "created_at": utc_timestamp(row.created_at),
            "outcome": row.outcome, "refusal_reason": row.refusal_reason, "question_text": row.question_text,
            "answer_text": row.answer_text,
            "text_available": row.question_text is not None or row.answer_text is not None,
            "evidence": references.get(row.id, []), "feedback": feedback.get(row.id), "simulated": row.simulated,
            "resolved_question": row.resolved_question, "delivery": delivery_of(row)}


def evidence_status(simulated: bool | None) -> str:
    """``simulated`` for evidence of a synthetic workspace, ``unresolved`` otherwise; an unread marker fails closed."""
    if simulated is None:
        raise RuntimeError("the workspace's synthetic marker was not readable")
    return SIMULATED_EVIDENCE if simulated else UNRESOLVED_EVIDENCE


def provenance(row) -> dict:
    """The provenance fields of one reference row of :data:`REFERENCES`. The record's content is used only when it is the
    cited bytes (its digest is the cited one) and passes the evidence contract; erased content (0018) does not."""
    found = {"title": row.title, "publisher": row.publisher, "revision": row.revision, "page": None, "section": None,
             "table": None, "conditions": None}
    try:
        evidence = parse(row.content) if row.content is not None and digest(row.content) == row.digest else None
    except EvidenceError:
        evidence = None
    if evidence is None:
        return found
    found["page"] = evidence.source.page
    if row.allow_excerpt is True:  # the source's words, only where its rights allow excerpts (brain/compile.py)
        found.update(section=evidence.source.section, table=evidence.source.table)
        if isinstance(evidence.body, SpecificationBody):
            found["conditions"] = list(evidence.body.conditions)
    return found


async def _references(session, turn_ids: list[uuid.UUID], workspace: uuid.UUID,
                      user: uuid.UUID) -> dict[uuid.UUID, list[CitedEvidence]]:
    if not turn_ids:
        return {}
    found: dict[uuid.UUID, list[CitedEvidence]] = {}
    for row in (await session.execute(text(REFERENCES), {"ids": turn_ids, "u": user, "ws": workspace})).all():
        found.setdefault(row.turn_id, []).append(CitedEvidence(ordinal=row.ordinal, evidence_id=row.evidence_id,
                                                               version=row.state_version,
                                                               status=evidence_status(row.simulated),
                                                               **provenance(row)))
    return found


async def _feedback(session, turn_ids: list[uuid.UUID], workspace: uuid.UUID,
                    user: uuid.UUID) -> dict[uuid.UUID, FeedbackView]:
    if not turn_ids:
        return {}
    rows = (await session.execute(text(FEEDBACK), {"ids": turn_ids, "u": user, "ws": workspace})).all()
    return {row.turn_id: FeedbackView(id=row.id, kind=row.kind, comment=row.comment,
                                      created_at=utc_timestamp(row.created_at))
            for row in rows}


def _logged(outcome: str, started: float) -> None:
    log_event(logger, logging.INFO, "history_read", outcome=outcome,
              elapsed_ms=round((time.monotonic() - started) * 1000))


# --- routes -------------------------------------------------------------------------------------------

@router.get("/conversations", response_model=ConversationPage, responses=_ERRORS, operation_id="list_conversations",
            dependencies=[Depends(workspace_header)], summary="Your conversations in the selected workspace",
            description="Newest first by conversation ID (creation time to the millisecond; conversations created in "
                        "the same millisecond keep a stable but unspecified relative order). `preview` is the first "
                        "120 characters of the first question still held, or null.")
async def list_conversations(request: Request, caller: Caller = Depends(current_caller),
                             limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
                             cursor: str | None = Query(None, max_length=64)) -> ConversationPage:
    started = time.monotonic()
    _canonical_query(request)
    after = decode_cursor(cursor) if cursor is not None else None
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        params = {"ws": workspace, "u": caller.user.user_id, "rows": limit + 1}
        if after is None:
            rows = (await session.execute(text(LIST_CONVERSATIONS), params)).all()
        else:
            rows = (await session.execute(text(LIST_CONVERSATIONS_AFTER), {**params, "after": after})).all()
    page = rows[:limit]
    items = [conversation_summary(row) for row in page]
    _logged("listed", started)
    return ConversationPage(items=items, next_cursor=encode_cursor(page[-1].id) if len(rows) > limit else None)


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail, responses=_ERRORS,
            operation_id="get_conversation", dependencies=[Depends(workspace_header)],
            summary="One of your conversations, with a page of its turns in asking order",
            description="`vehicle` is the confirmed snapshot of the conversation and of every turn in it. `cursor` "
                        "and `limit` page `turns`.")
async def get_conversation(conversation_id: str, request: Request, caller: Caller = Depends(current_caller),
                           limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
                           cursor: str | None = Query(None, max_length=64)) -> ConversationDetail:
    started = time.monotonic()
    cid = _id_or_404(conversation_id, "conversation_not_found")
    _canonical_query(request)
    position = decode_position(cursor) if cursor is not None else None
    user = caller.user.user_id
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        conversation = (await session.execute(text(GET_CONVERSATION),
                                              {"id": cid, "ws": workspace, "u": user})).first()
        if conversation is None:
            _logged("not_found", started)
            raise ApiError(NOT_FOUND, "conversation_not_found")
        params = {"id": cid, "ws": workspace, "u": user, "rows": limit + 1}
        if position is None:
            rows = (await session.execute(text(TURN_PAGE), params)).all()
        else:
            rows = (await session.execute(text(TURN_PAGE_AFTER), {
                **params, "generation": position[0], "seq": position[1]})).all()
        page = rows[:limit]
        references = await _references(session, [row.id for row in page], workspace, user)
        feedback = await _feedback(session, [row.id for row in page], workspace, user)
    turns = TurnPage(items=[Turn(**_turn_fields(row, references, feedback)) for row in page],
                     next_cursor=encode_position(page[-1].generation, page[-1].seq) if len(rows) > limit else None)
    _logged("detail", started)
    return ConversationDetail(
        id=conversation.id, status="ended" if conversation.ended_at is not None else "open",
        end_reason=conversation.end_reason, created_at=utc_timestamp(conversation.created_at),
        last_activity_at=utc_timestamp(conversation.last_activity_at), ended_at=_stamp(conversation.ended_at),
        vehicle=_snapshot(conversation), turns=turns, simulated=conversation.simulated)


@router.get("/turns/{turn_id}", response_model=TurnDetail, responses=_ERRORS, operation_id="get_turn",
            dependencies=[Depends(workspace_header)], summary="One of your turns, with its own vehicle snapshot",
            description="`evidence[].status` is `simulated` in a synthetic workspace (Stage S) and `unresolved` in "
                        "any other: the source record, revision and review state are not resolved, and no evidence is "
                        "presented as verified. `simulated` is true exactly in a synthetic workspace.")
async def get_turn(turn_id: str, request: Request, caller: Caller = Depends(current_caller)) -> TurnDetail:
    started = time.monotonic()
    tid = _id_or_404(turn_id, "turn_not_found")
    user = caller.user.user_id
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        row = (await session.execute(text(GET_TURN), {"id": tid, "ws": workspace, "u": user})).first()
        if row is None:
            _logged("not_found", started)
            raise ApiError(NOT_FOUND, "turn_not_found")
        references = await _references(session, [row.id], workspace, user)
        feedback = await _feedback(session, [row.id], workspace, user)
    _logged("turn", started)
    return TurnDetail(**_turn_fields(row, references, feedback), vehicle=_snapshot(row))


# These use names of this module, so they are imported once it is complete: POST /v1/conversations (M2 B5b), start, bind
# and end of a call (M2 B5c), and the export (M2 B8d).
import api_v1.conversations  # noqa: E402,F401
import api_v1.calls  # noqa: E402,F401
import api_v1.export  # noqa: E402,F401
import api_v1.coverage  # noqa: E402,F401  (M4-2)
import api_v1.questions  # noqa: E402,F401  (M4-5)
import api_v1.jobs  # noqa: E402,F401  (M4-8a)
import api_v1.shops  # noqa: E402,F401  (M4-8b)
import api_v1.voice_sessions  # noqa: E402,F401  (VC-2)
import api_v1.integrations  # noqa: E402,F401  (M4-8c)
