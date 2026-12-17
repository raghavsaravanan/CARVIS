"""Feedback on an answer: ``POST`` and ``DELETE /v1/turns/{id}/feedback`` (M2 B6b).

Contract: ``docs/architecture/05-api-v1.md`` (provisional); design: the B6b design note, sections 1, 3, 4 and 5.

**Authority.** The verified caller and the selected workspace, as in history (``api_v1.history``): the turn is looked up
by ID, workspace and conversation owner, so an unknown, malformed, another user's or another workspace's ID is one 404.
The body carries only the category and an optional comment; the vehicle, user, workspace and conversation are never read from the request. The
database derives the report's links and owner from the turn (``feedback_admit``), and row-level security lets a user
reach only their own reports and, on ``idempotency_keys``, delete only their own ``create_feedback`` rows.

**One report per turn** (``feedback_one_per_turn``; 409 ``feedback_exists``). To change a category, delete the report and
send a new one. Feedback never changes a turn, a source or a specification (J-08).

**Comment** (M2 B8b). Optional, 1 to 500 characters. ``feedback.comment`` is its only copy: the stored response, the key's
fingerprint (which holds only whether there is one; a hash of a short text can be guessed) and the logs do not have it. A
retry with the same key and another comment therefore replays the first answer. While ``CARVIS_FEEDBACK_COMMENTS`` is off, a
comment is refused before the key is claimed, and never dropped silently.

**DELETE** removes the report and then, only if it removed one, the stored Idempotency-Key row of the request that
created it, so no trace of a deleted report is kept (the one documented exception to the key rules). The condition
matters: each READ COMMITTED statement sees its own snapshot, so a POST may commit between the two statements. If the
first statement deleted a row, its uncommitted delete makes every other POST for the turn wait, and the second statement
can only meet the old key row. If it deleted nothing, a key row that appears afterwards belongs to a newer report.

Logs carry the event name and a fixed outcome (the category, ``replayed``, ``deleted`` or ``absent``) only.
"""
from __future__ import annotations

import logging
import time
import uuid
from typing import Annotated, Literal

from fastapi import Depends, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy import text

from api_v1.auth import Caller, current_caller, tenant
from api_v1.errors import (FEEDBACK_COMMENT_DISABLED, FEEDBACK_EXISTS, NOT_FOUND, VALIDATION_FAILED, ApiError,
                           ErrorEnvelope)
from api_v1.routes import router, utc_timestamp
from api_v1.vehicles import (UUID_PATTERN, Text, _idempotent, _savepoint, _sqlstate, _workspace, idempotency_header,
                             workspace_header)
from log_config import log_event

logger = logging.getLogger("carvis.v1")
OPERATION = "create_feedback"

_ERRORS = {401: {"model": ErrorEnvelope, "description": "Missing or unacceptable credentials"},
           404: {"model": ErrorEnvelope, "description": "Not found: unknown, not yours, or not in the selected "
                                                        "workspace (one response for all three)"},
           422: {"model": ErrorEnvelope, "description": "Invalid body, X-Workspace-Id or Idempotency-Key"},
           500: {"model": ErrorEnvelope, "description": "Unexpected error"},
           503: {"model": ErrorEnvelope, "description": "Temporarily unavailable (retryable)"}}

# --- statements (module constants; the statement-level isolation tests run exactly these) --------------------------

FIND_TURN = ("SELECT t.id FROM carvis.turns AS t "
             "JOIN carvis.conversations AS c ON c.id = t.conversation_id AND c.workspace_id = t.workspace_id "
             "WHERE t.id = :turn AND c.workspace_id = :ws AND c.user_id = :u")
INSERT_FEEDBACK = ("INSERT INTO carvis.feedback (turn_id, kind, comment) VALUES (:turn, :kind, :comment) "
                   "RETURNING id, turn_id, kind, created_at")
DELETE_FEEDBACK = ("DELETE FROM carvis.feedback WHERE turn_id = :turn AND workspace_id = :ws AND user_id = :u "
                   "RETURNING 1")
# The stored response is the server's own (``FeedbackCreated``), so its turn_id is the canonical text of the UUID.
DELETE_KEY = ("DELETE FROM carvis.idempotency_keys WHERE workspace_id = :ws AND user_id = :u "
              f"AND operation = '{OPERATION}' AND response ->> 'turn_id' = CAST(:turn AS text)")


# --- models -------------------------------------------------------------------------------------------

Kind = Literal["incorrect", "unhelpful", "missing"]


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("the comment must not be only white space")
    return value


Comment = Annotated[Text, AfterValidator(_not_blank), Field(min_length=1, max_length=500)]


class FeedbackCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Kind
    comment: Comment | None = Field(None, description="Optional; not only white space. Null is the same as no comment. "
                                                      "Accepted only while `features.feedback_comment` of GET /v1/me is "
                                                      "true.")


class FeedbackCreated(BaseModel):
    id: uuid.UUID
    turn_id: uuid.UUID
    kind: Kind
    created_at: str


# --- helpers ------------------------------------------------------------------------------------------

def _turn_id(raw: str) -> uuid.UUID:
    if not UUID_PATTERN.fullmatch(raw.lower()):
        raise ApiError(NOT_FOUND, "turn_not_found")
    return uuid.UUID(raw.lower())


async def _own_turn(session, params: dict) -> None:
    """The caller's own turn in the selected workspace, or 404."""
    if (await session.execute(text(FIND_TURN), params)).first() is None:
        raise ApiError(NOT_FOUND, "turn_not_found")


def _logged(event: str, outcome: str, started: float) -> None:
    log_event(logger, logging.INFO, event, outcome=outcome, elapsed_ms=round((time.monotonic() - started) * 1000))


# --- routes -------------------------------------------------------------------------------------------

@router.post("/turns/{turn_id}/feedback", status_code=201, response_model=FeedbackCreated,
             responses={**_ERRORS, 409: {"model": ErrorEnvelope, "description": "This answer already has feedback"}},
             dependencies=[Depends(workspace_header), Depends(idempotency_header)], operation_id="create_feedback",
             summary="Report one of your answers as incorrect, unhelpful or missing information",
             description="One report per turn. To change the category or the comment, delete the report and send a new one. "
                         "The response does not repeat the comment. While comments are turned off, one is 422 "
                         "`feedback_comment_disabled` and nothing is stored.")
async def create_feedback(turn_id: str, body: FeedbackCreate, request: Request,
                          caller: Caller = Depends(current_caller)):
    started = time.monotonic()
    tid = _turn_id(turn_id)
    if body.comment is not None and not caller.runtime.feedback_comments:
        raise ApiError(FEEDBACK_COMMENT_DISABLED, "feedback_comment_disabled")
    # Without a comment this is the body of B6b, so that a retry across the deployment still finds its key.
    fingerprinted = {"kind": body.kind, **({"has_comment": True} if body.comment is not None else {})}
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        async with _idempotent(request, session, workspace, caller, OPERATION, {"turn_id": str(tid)},
                               fingerprinted) as slot:
            if slot is not None and slot.replay is not None:
                _logged("feedback_create", "replayed", started)
                return slot.replay
            await _own_turn(session, {"turn": tid, "ws": workspace, "u": caller.user.user_id})
            result, error = await _savepoint(session, INSERT_FEEDBACK, {"turn": tid, "kind": body.kind,
                                                                          "comment": body.comment})
            if error is not None:
                _, constraint = _sqlstate(error)
                mapped = {"feedback_one_per_turn": ApiError(FEEDBACK_EXISTS, "feedback_exists"),
                          # PostgreSQL may know a white-space character that Python does not.
                          "feedback_comment_value": ApiError(VALIDATION_FAILED, "invalid_parameter"),
                          # Unreachable after the lookup (turns and their owners are immutable); kept fail-closed.
                          "feedback_turn_visible": ApiError(NOT_FOUND, "turn_not_found")}.get(constraint)
                raise mapped or error
            row = result.first()
            created = FeedbackCreated(id=row.id, turn_id=row.turn_id, kind=row.kind,
                                      created_at=utc_timestamp(row.created_at))
            if slot is not None:
                await slot.complete(201, created)
    _logged("feedback_create", created.kind, started)
    return JSONResponse(jsonable_encoder(created), status_code=201)


@router.delete("/turns/{turn_id}/feedback", status_code=204, response_class=Response,
               responses={**_ERRORS, 422: {"model": ErrorEnvelope, "description": "Invalid X-Workspace-Id"}},
               dependencies=[Depends(workspace_header)], operation_id="delete_feedback",
               summary="Delete your report on one of your answers",
               description="204 whether or not a report existed. The Idempotency-Key used to create the report is "
                           "deleted with it: using that key again is a new request.")
async def delete_feedback(turn_id: str, request: Request, caller: Caller = Depends(current_caller)):
    started = time.monotonic()
    tid = _turn_id(turn_id)
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        params = {"turn": tid, "ws": workspace, "u": caller.user.user_id}
        await _own_turn(session, params)
        deleted = (await session.execute(text(DELETE_FEEDBACK), params)).first() is not None
        if deleted:  # never otherwise: see the module docstring
            await session.execute(text(DELETE_KEY), params)
    _logged("feedback_delete", "deleted" if deleted else "absent", started)
    return Response(status_code=204)
