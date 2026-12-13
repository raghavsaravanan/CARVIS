"""Start, bind and end a call (M2 B5c).

Contract: ``docs/architecture/05-api-v1.md`` (provisional until live validation, D-9); design: the B5 design note, sections
6.2, 6.3 and 6.5; ADR-0005.

**Authority.** The caller owns the conversation the call belongs to, in any workspace they are a member of. Unknown IDs
and other users' are one 404. No ``X-Workspace-Id``: the IDs name their workspace.

**Start** makes the next call of an open conversation and a nonce of 32 random bytes. Only its hash is stored, so the nonce
cannot be returned again: a retry starts the next call and supersedes this one, and an ``Idempotency-Key`` is ignored.

**Bind** connects the call to the Vapi call that the app then started, once:

1. the stored row is the caller's, still waiting, and the nonce is its own;
2. Vapi's record shows our unchanged assistant, a live call and the same nonce (``vapi.client``);
3. under the vehicle's and the conversation's locks the row becomes ``bound``, and the nonce is used up;
4. Vapi is asked again, because the call may have ended before step 3 without anybody to tell. Only now can the call
   become ``active``, which is what every tool call needs.

No database connection is held while Vapi is asked. A repeated bind of the same Vapi call goes on at step 4. A Vapi call
that belongs to another row is refused and leaves an audit event; if the event cannot be stored, the answer is 503.

Start and bind answer 503 unless the app holds the version 2 ingress, which no setting can give it before B5e. End always
works. Logs carry event names, fixed outcomes and times: no nonce, no Vapi call ID.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import secrets
import time
import uuid

from fastapi import Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

import conversation_store.store as store  # names are read when a request runs (see api_v1.conversations)
from api_v1.auth import Caller, current_caller, tenant, unavailable
from api_v1.errors import (BIND_CONFLICT, BIND_UNVERIFIED, CONVERSATION_ENDED, NOT_FOUND, RATE_LIMITED, SNAPSHOT_STALE,
                           STALE_GENERATION, VEHICLE_ARCHIVED, ApiError, ErrorEnvelope, request_id_of)
from api_v1.history import _id_or_404
from api_v1.routes import router, utc_timestamp
from api_v1.vehicles import _savepoint
from log_config import log_event
from vapi.client import ENDED, LIVE, nonce_digest

logger = logging.getLogger("carvis.v1")
BIND_DEADLINE_SECONDS = 10.0  # instead of the /v1 deadline: two provider checks


def _errors(**described: str) -> dict:
    common = {"401": "Missing or unacceptable credentials", "404": "Unknown, or not yours (one response)",
              "422": "Invalid request", "500": "Unexpected error", "503": "Temporarily unavailable (retryable)"}
    return {int(status): {"model": ErrorEnvelope, "description": description}
            for status, description in sorted({**common, **{k[1:]: v for k, v in described.items()}}.items())}


class VapiVariables(BaseModel):
    carvis_call_id: uuid.UUID
    bind_nonce: str


class CallStarted(BaseModel):
    call_id: uuid.UUID
    generation: int
    bind_nonce: str = Field(description="Single use, about 60 seconds. Never store or log it.")
    bind_expires_at: str
    vapi_variables: VapiVariables = Field(description="The only overrides the Vapi call may be started with, as its "
                                                      "`variableValues`.")


class BindRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    vapi_call_id: str = Field(pattern=r"^[A-Za-z0-9-]{1,128}$")  # as db.context.VAPI_CALL_ID
    bind_nonce: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class CallBound(BaseModel):
    status: str = Field("bound", pattern="^bound$")


class _Taken(Exception):
    """The Vapi call belongs to another row; rolls the transaction back."""


def _logged(event: str, outcome: str, started: float) -> None:
    log_event(logger, logging.INFO, event, outcome=outcome, elapsed_ms=round((time.monotonic() - started) * 1000))


def _ingress(caller: Caller):
    if caller.runtime.vapi is None:
        raise unavailable("ingress_not_v2")
    return caller.runtime.vapi


@router.post("/conversations/{conversation_id}/calls", status_code=201, response_model=CallStarted,
             responses=_errors(_409="The conversation has ended, or its vehicle was archived or has changed",
                               _429="Too many conversations and calls started"),
             operation_id="start_call", summary="Start a call in your open conversation",
             description="Supersedes the conversation's open call. Not idempotent: a retry starts another call and the "
                         "previous nonce stops working. An Idempotency-Key is ignored.")
async def start_call(conversation_id: str, request: Request, caller: Caller = Depends(current_caller)) -> CallStarted:
    started = time.monotonic()
    conversation = _id_or_404(conversation_id, "conversation_not_found")
    _ingress(caller)
    if not caller.runtime.conversation_limit.admit(caller.user.user_id):
        _logged("call_start", "rate_limited", started)
        raise ApiError(RATE_LIMITED, "conversation_rate_limited")
    nonce = secrets.token_urlsafe(32)
    async with tenant(request, caller) as session:
        result, error = await _savepoint(session, store.START_CALL, {
            "conversation": conversation, "nonce_hash": nonce_digest(nonce)})
        if error is not None:
            raise {store.NOT_FOUND: ApiError(NOT_FOUND, "conversation_not_found"),
                   store.CONVERSATION_ENDED: ApiError(CONVERSATION_ENDED, "conversation_ended"),
                   store.VEHICLE_ARCHIVED: ApiError(VEHICLE_ARCHIVED, "vehicle_archived"),
                   store.SNAPSHOT_STALE: ApiError(SNAPSHOT_STALE, "snapshot_stale"),
                   }.get(store._refusal(error), error)
        call = result.one()
    _logged("call_start", "started", started)
    return CallStarted(call_id=call.id, generation=call.generation, bind_nonce=nonce,
                       bind_expires_at=utc_timestamp(call.bind_expires_at),
                       vapi_variables=VapiVariables(carvis_call_id=call.id, bind_nonce=nonce))


# --- bind ---------------------------------------------------------------------------------------------

def _params(session, caller: Caller, call_id: uuid.UUID) -> dict:
    return {"call": call_id, "u": caller.user.user_id, "ws": store.DurableConversationStore._workspaces(session)}


async def _read(session, caller: Caller, call_id: uuid.UUID):
    row = (await session.execute(text(store.BIND_READ), _params(session, caller, call_id))).first()
    if row is None:
        raise ApiError(NOT_FOUND, "call_not_found")
    return row


async def _lock(session, params: dict, row) -> None:
    """The vehicle, then the conversation, in the global order; the statement after it locks the call. An edit or an end that
    is not committed yet is waited for, so the statement decides on what is true until this transaction commits."""
    await session.execute(text(store.LOCK_VEHICLE), {"vehicle": row.vehicle_id, "wsid": row.workspace_id})
    await session.execute(text(store.LOCK_CONVERSATION), {**params, "conversation": row.conversation_id})


def _bound_already(row, body: BindRequest) -> bool:
    """Whether the row is already bound to this Vapi call; ``False`` when it waits for this nonce. Otherwise raises."""
    if (row.status in ("ended", "failed") or row.conversation_over or row.archived or row.edited or row.too_old):
        raise ApiError(STALE_GENERATION, "stale_generation")
    if row.vapi_call_id is not None:
        if row.vapi_call_id != body.vapi_call_id:
            raise _Taken
        return True
    if not (row.bind_nonce_hash is not None and row.nonce_alive
            and hmac.compare_digest(nonce_digest(body.bind_nonce), row.bind_nonce_hash)):
        raise ApiError(BIND_UNVERIFIED, "bind_unverified")
    return False


async def _bind(request: Request, caller: Caller, call_id: uuid.UUID, body: BindRequest) -> None:
    """Steps 1 to 3: on return the row is bound to this Vapi call."""
    async with tenant(request, caller) as session:
        row = await _read(session, caller, call_id)
    if _bound_already(row, body):
        return
    digest = nonce_digest(body.bind_nonce)
    if await caller.runtime.vapi.check(body.vapi_call_id, str(call_id), digest) != LIVE:
        raise ApiError(BIND_UNVERIFIED, "bind_unverified")
    async with tenant(request, caller) as session:
        params = _params(session, caller, call_id)
        await _lock(session, params, row)
        result, error = await _savepoint(session, store.BIND_CALL, {
            **params, "vapi_call_id": body.vapi_call_id, "nonce_hash": digest})
        if error is not None and store._diagnostics(error)[1] == store.VAPI_CALL_TAKEN:
            raise _Taken
        # The guard refuses what the statement's own conditions let through a moment earlier (the nonce's last instant).
        if error is not None and store._refusal(error) is None:
            raise error
        if error is not None or result.first() is None:
            # Something committed since step 1. The same bind by another request is the one case that goes on.
            if not _bound_already(await _read(session, caller, call_id), body):
                raise ApiError(BIND_UNVERIFIED, "bind_unverified")


async def _confirm(request: Request, caller: Caller, call_id: uuid.UUID, vapi_call_id: str) -> None:
    """Step 4. Nothing is said to have succeeded unless the row was changed."""
    answer = await caller.runtime.vapi.check(vapi_call_id, str(call_id))
    confirmed = False
    if answer in (LIVE, ENDED):
        async with tenant(request, caller) as session:
            params = _params(session, caller, call_id)
            row = await _read(session, caller, call_id)
            await _lock(session, params, row)
            if answer == LIVE:
                result, error = await _savepoint(session, store.CONFIRM_CALL, {**params, "vapi_call_id": vapi_call_id})
                if error is not None and store._refusal(error) is None:
                    raise error
                confirmed = error is None and result.first() is not None
            else:
                await session.execute(text(store.END_CALL), {**params, "generation": row.generation,
                                                             "reason": "provider"})
        if not confirmed:
            raise ApiError(STALE_GENERATION, "stale_generation")
        return
    raise ApiError(BIND_UNVERIFIED, "bind_unverified")


@router.post("/calls/{call_id}/bind", response_model=CallBound,
             responses=_errors(_403="Vapi did not confirm the call, or the nonce is not this call's or has expired "
                                    "(`bind_unverified`, retryable until `bind_expires_at`)",
                               _409="The call is over (`stale_generation`), or one of the two calls is already "
                                    "connected to another (`bind_conflict`)",
                               _422="Invalid body", _429="Too many attempts"),
             operation_id="bind_call", summary="Connect your call to the Vapi call the app started",
             description="Repeat it after any retryable answer; a bind that already happened is confirmed again. After "
                         "`bind_expires_at` start a new call.")
async def bind_call(call_id: str, body: BindRequest, request: Request,
                    caller: Caller = Depends(current_caller)) -> CallBound:
    started = time.monotonic()
    call = _id_or_404(call_id, "call_not_found")
    runtime = caller.runtime
    _ingress(caller)
    if not (runtime.bind_limit.admit(caller.user.user_id) and runtime.bind_total.admit(None)):
        _logged("call_bind", "rate_limited", started)
        raise ApiError(RATE_LIMITED, "bind_rate_limited")
    request.state.v1_deadline += BIND_DEADLINE_SECONDS - runtime.deadline_seconds
    try:
        async with asyncio.timeout_at(request.state.v1_deadline):
            try:
                await _bind(request, caller, call, body)
                await _confirm(request, caller, call, body.vapi_call_id)
            except _Taken:
                async with tenant(request, caller) as session:
                    row = await _read(session, caller, call)
                    await session.execute(text(store.INSERT_BIND_CONFLICT), {
                        "wsid": row.workspace_id, "call": call, "request_id": request_id_of(request)})
                raise ApiError(BIND_CONFLICT, "bind_conflict") from None
    except TimeoutError:
        raise unavailable("request_deadline") from None
    except ApiError as exc:
        _logged("call_bind", exc.reason, started)
        raise
    _logged("call_bind", "bound", started)
    return CallBound()


@router.post("/calls/{call_id}/end", status_code=204, response_class=Response, responses=_errors(),
             operation_id="end_call", summary="End your call",
             description="204 whether the call was open or already over.")
async def end_call(call_id: str, request: Request, caller: Caller = Depends(current_caller)) -> Response:
    started = time.monotonic()
    call = _id_or_404(call_id, "call_not_found")
    async with tenant(request, caller) as session:
        row = await _read(session, caller, call)
        ended = (await session.execute(text(store.END_CALL), {
            **_params(session, caller, call), "generation": row.generation, "reason": "app"})).first()
    _logged("call_end", "ended" if ended is not None else "already_over", started)
    return Response(status_code=204)
