"""Start a conversation: ``POST /v1/conversations`` (M2 B5b).

Contract: ``docs/architecture/05-api-v1.md`` (provisional); design: the B5 design note, section 6.1.

**Authority.** The verified caller and the selected workspace, as in history (``api_v1.history``). The body names one
confirmed vehicle snapshot and nothing else: an unknown one, another tenant's and one of the caller's other workspaces
are one 404. The database derives the user, the workspace and the time, and refuses a snapshot that is no longer the
vehicle's current version or an archived vehicle (``conversations_admit``, under the vehicle's row lock).

**One open conversation per user.** Starting one ends the caller's other open conversations and their calls. The
Idempotency-Key, the new conversation and what it ends commit in one transaction, so a retry with the same key returns
the stored 201 and ends nothing; its ``status`` is the one at creation. The current state comes from GET.

It uses the conversation store's statements, not its ``create``: the store commits its own transaction, and the key row
must commit with the conversation.

Logs carry the event name, a fixed outcome and the elapsed time only.
"""
from __future__ import annotations

import logging
import time
import uuid

from fastapi import Depends, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

# The store and this package import each other (the store uses vehicles.storable_text), so its names are read when a
# request runs, never while the modules load.
import conversation_store.store as store
from api_v1.auth import Caller, current_caller, tenant
from api_v1.errors import (CONVERSATION_CONFLICT, NOT_FOUND, RATE_LIMITED, SNAPSHOT_STALE, VEHICLE_ARCHIVED, ApiError,
                           ErrorEnvelope)
from api_v1.history import GET_SUMMARY, ConversationSummary, conversation_summary
from api_v1.routes import router
from api_v1.vehicles import _idempotent, _savepoint, _workspace, idempotency_header, workspace_header
from log_config import log_event

logger = logging.getLogger("carvis.v1")
OPERATION = "create_conversation"

_RESPONSES = {
    401: {"model": ErrorEnvelope, "description": "Missing or unacceptable credentials"},
    404: {"model": ErrorEnvelope, "description": "Unknown snapshot, or not in the selected workspace (one response)"},
    409: {"model": ErrorEnvelope, "description": "The vehicle changed since the snapshot (`snapshot_stale`), is "
                                                 "archived, or another open conversation could not be ended"},
    422: {"model": ErrorEnvelope, "description": "Invalid body, X-Workspace-Id or Idempotency-Key"},
    429: {"model": ErrorEnvelope, "description": "Too many conversations started"},
    500: {"model": ErrorEnvelope, "description": "Unexpected error"},
    503: {"model": ErrorEnvelope, "description": "Temporarily unavailable (retryable)"}}


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    vehicle_snapshot_id: str = Field(
        pattern=r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$",
        description="A confirmed snapshot of the vehicle's current version, from the confirm request.")


def _refusal(error) -> Exception:
    """The answer for a refusal by the database, by constraint name; anything else stays a database error."""
    return {store.NOT_FOUND: ApiError(NOT_FOUND, "snapshot_not_found"),
            store.SNAPSHOT_STALE: ApiError(SNAPSHOT_STALE, "snapshot_stale"),
            store.VEHICLE_ARCHIVED: ApiError(VEHICLE_ARCHIVED, "vehicle_archived"),
            store.CONVERSATION_CONFLICT: ApiError(CONVERSATION_CONFLICT, "conversation_conflict"),
            }.get(store._refusal(error), error)


def _logged(outcome: str, started: float) -> None:
    log_event(logger, logging.INFO, "conversation_create", outcome=outcome,
              elapsed_ms=round((time.monotonic() - started) * 1000))


@router.post("/conversations", status_code=201, response_model=ConversationSummary, responses=_RESPONSES,
             dependencies=[Depends(workspace_header), Depends(idempotency_header)], operation_id="create_conversation",
             summary="Start a conversation about a confirmed vehicle",
             description="Ends your other open conversations and their calls. A retry with the same Idempotency-Key "
                         "returns the first response and ends nothing; read the current state with GET.")
async def create_conversation(body: ConversationCreate, request: Request, caller: Caller = Depends(current_caller)):
    started = time.monotonic()
    snapshot = uuid.UUID(body.vehicle_snapshot_id)
    user = caller.user.user_id
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        async with _idempotent(request, session, workspace, caller, OPERATION, {},
                               {"vehicle_snapshot_id": str(snapshot)}) as slot:
            if slot is not None and slot.replay is not None:
                _logged("replayed", started)
                return slot.replay
            # Only a new start counts: a retry gets its first response, whatever the limit. Raising releases the key.
            if not request.app.state.v1.conversation_limit.admit(user):
                _logged("rate_limited", started)
                raise ApiError(RATE_LIMITED, "conversation_rate_limited")
            # The trigger alone would accept a snapshot in any of the caller's workspaces.
            if (await session.execute(text(store.SNAPSHOT_IN_WORKSPACE),
                                      {"snapshot": snapshot, "wsid": workspace})).first() is None:
                raise ApiError(NOT_FOUND, "snapshot_not_found")
            result, error = await _savepoint(session, store.INSERT_CONVERSATION, {"snapshot": snapshot})
            if error is not None:
                raise _refusal(error)
            row = (await session.execute(text(GET_SUMMARY), {"id": result.one().id, "ws": workspace, "u": user,
                                                             "rows": 1})).one()
            created = conversation_summary(row)
            if slot is not None:
                await slot.complete(201, created)
    _logged("created", started)
    return JSONResponse(jsonable_encoder(created), status_code=201)
