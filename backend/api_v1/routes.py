"""``GET /v1/me``, ``PATCH /v1/me`` and ``GET /v1/workspaces`` (M2 B2c, M4-2b; contract: ``docs/architecture/05-api-v1.md``).

The routes are user-scoped: they reach only the caller's own user row and memberships, inside the tenant unit of
work (RLS second layer) and with an explicit application filter on the caller's user ID. Caller-supplied
identifiers (``user_id``, ``workspace_id``, ``shop_id``, ``X-Workspace-Id``) are ignored. Timestamps are UTC,
``YYYY-MM-DDTHH:MM:SSZ``. The workspace cursor is opaque to clients (base64url of the last item's 16 ID bytes).

``PATCH /v1/me`` changes only the caller's display name. The database lets ``carvis_app`` update ``display_name`` and
``updated_at`` of its own active row and nothing else (migration 0020, policy ``users_self_update``).
"""

from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy import bindparam, text
from sqlalchemy.types import Integer, Uuid

from api_v1.auth import INVALID_TOKEN_CHALLENGE, Caller, current_caller, tenant
from api_v1.errors import (PREFIX, SERVER_ERROR, UNAUTHORIZED, VALIDATION_FAILED, ApiError, ErrorEnvelope,
                           v1_route_class)
from request_limits import DEFAULT_BODY_LIMIT_BYTES, BodyLimit

DEFAULT_LIMIT = 25
MAX_LIMIT = 100

_ERRORS = {401: {"model": ErrorEnvelope, "description": "Missing or unacceptable credentials"},
           500: {"model": ErrorEnvelope, "description": "Unexpected error"},
           503: {"model": ErrorEnvelope, "description": "Temporarily unavailable (retryable)"}}
_ERRORS_WITH_QUERY = {**_ERRORS, 422: {"model": ErrorEnvelope, "description": "Invalid parameters"}}
_ERRORS_WITH_BODY = {**_ERRORS, 422: {"model": ErrorEnvelope, "description": "Invalid body"}}

# Router-level: every /v1 route requires the caller; FastAPI runs the dependency once per request.
router = APIRouter(prefix=PREFIX, dependencies=[Depends(current_caller)],
                   route_class=v1_route_class({}, BodyLimit(DEFAULT_BODY_LIMIT_BYTES)))

ME_QUERY = text("SELECT u.id, u.email, u.display_name, u.created_at FROM carvis.users AS u "
                "WHERE u.id = :user_id").bindparams(bindparam("user_id", type_=Uuid))
_WORKSPACES = ("SELECT w.id, w.kind, w.name, m.role, w.created_at, w.synthetic, w.demonstration FROM carvis.memberships AS m "
               "JOIN carvis.workspaces AS w ON w.id = m.workspace_id WHERE m.user_id = :user_id{after} "
               "ORDER BY w.id LIMIT :rows")
# The policy admits only the caller's own active row; no row back means the account is no longer active.
SET_DISPLAY_NAME = text("UPDATE carvis.users AS u SET display_name = :display_name, updated_at = now() "
                        "WHERE u.id = :user_id RETURNING u.id").bindparams(bindparam("user_id", type_=Uuid))
WORKSPACES_QUERY = text(_WORKSPACES.format(after="")).bindparams(
    bindparam("user_id", type_=Uuid), bindparam("rows", type_=Integer))
WORKSPACES_AFTER_QUERY = text(_WORKSPACES.format(after=" AND w.id > :after")).bindparams(
    bindparam("user_id", type_=Uuid), bindparam("after", type_=Uuid), bindparam("rows", type_=Integer))


def utc_timestamp(value: datetime) -> str:
    """The frozen ``/v1`` timestamp form, whatever the session ``TimeZone``: UTC, whole seconds, ``Z``."""
    if value.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def encode_cursor(workspace_id: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(workspace_id.bytes).rstrip(b"=").decode("ascii")


def decode_cursor(cursor: str) -> uuid.UUID:
    """The workspace ID inside an opaque cursor, or 422. Never authority: it only bounds the caller's own rows."""
    if len(cursor) != 22 or not cursor.isascii():
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    try:
        raw = base64.urlsafe_b64decode(cursor + "==")
    except (binascii.Error, ValueError):
        raise ApiError(VALIDATION_FAILED, "invalid_parameter") from None
    if len(raw) != 16 or encode_cursor(uuid.UUID(bytes=raw)) != cursor:
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    return uuid.UUID(bytes=raw)


class Features(BaseModel):
    feedback_comment: bool  # whether a feedback report may hold a comment now (M2 B8b)


class Me(BaseModel):
    id: uuid.UUID
    email: str | None
    display_name: str | None
    created_at: str
    features: Features


def _storable(value: str) -> str:
    from api_v1.vehicles import storable_text  # imported late: the vehicles module imports this one

    return storable_text(value)


# Trimmed first (str_strip_whitespace), then 1 to 80 characters; 0004's CHECK allows 200.
DisplayName = Annotated[str, Field(min_length=1, max_length=80, json_schema_extra={"pattern": "^[^\\u0000]*$"}),
                        AfterValidator(_storable)]


class MePatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    display_name: DisplayName | None  # required; null clears the name


class Workspace(BaseModel):
    id: uuid.UUID
    kind: Literal["personal", "shop"]
    name: str
    role: Literal["owner", "admin", "member"]
    created_at: str


class ListedWorkspace(Workspace):
    simulated: bool  # the workspace's immutable synthetic marker (D-20): Stage S, "Simulated data only" (M4-2, additive)
    demonstration: bool  # a user's own simulated shop, for rehearsing onboarding (M4-8b, ADR-0012, additive)


class WorkspacePage(BaseModel):
    items: list[ListedWorkspace]
    next_cursor: str | None


@router.get("/me", response_model=Me, responses=_ERRORS, operation_id="get_me", summary="The caller's profile")
async def get_me(request: Request, caller: Caller = Depends(current_caller)) -> Me:
    async with tenant(request, caller) as session:
        rows = (await session.execute(ME_QUERY, {"user_id": caller.user.user_id})).all()
    if len(rows) != 1:
        raise ApiError(SERVER_ERROR, "unhandled_error")  # the context invariant is broken; never guess a row
    row = rows[0]
    return Me(id=row.id, email=row.email, display_name=row.display_name, created_at=utc_timestamp(row.created_at),
              features=Features(feedback_comment=caller.runtime.feedback_comments))


@router.patch("/me", response_model=Me, responses=_ERRORS_WITH_BODY, operation_id="update_me",
              summary="Change the caller's display name",
              description="Only `display_name`: trimmed, 1 to 80 characters, or null to clear it. Answers as GET /v1/me.")
async def update_me(body: MePatch, request: Request, caller: Caller = Depends(current_caller)) -> Me:
    async with tenant(request, caller) as session:
        changed = (await session.execute(SET_DISPLAY_NAME, {"display_name": body.display_name,
                                                            "user_id": caller.user.user_id})).all()
        if len(changed) != 1:
            # The account stopped being active after the caller was admitted (for example a deletion just began).
            raise ApiError(UNAUTHORIZED, "inactive_user", INVALID_TOKEN_CHALLENGE)
        rows = (await session.execute(ME_QUERY, {"user_id": caller.user.user_id})).all()
    row = rows[0]
    return Me(id=row.id, email=row.email, display_name=row.display_name, created_at=utc_timestamp(row.created_at),
              features=Features(feedback_comment=caller.runtime.feedback_comments))


@router.get("/workspaces", response_model=WorkspacePage, responses=_ERRORS_WITH_QUERY,
            operation_id="list_workspaces", summary="The caller's workspace memberships")
async def list_workspaces(request: Request, caller: Caller = Depends(current_caller),
                          limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
                          cursor: str | None = Query(None, max_length=64)) -> WorkspacePage:
    after = decode_cursor(cursor) if cursor is not None else None
    params = {"user_id": caller.user.user_id, "rows": limit + 1}
    async with tenant(request, caller) as session:
        if after is None:
            rows = (await session.execute(WORKSPACES_QUERY, params)).all()
        else:
            rows = (await session.execute(WORKSPACES_AFTER_QUERY, {**params, "after": after})).all()
    page = rows[:limit]
    items = [ListedWorkspace(id=row.id, kind=row.kind, name=row.name, role=row.role,
                             created_at=utc_timestamp(row.created_at), simulated=row.synthetic,
                             demonstration=row.demonstration) for row in page]
    next_cursor = encode_cursor(page[-1].id) if len(rows) > limit else None
    return WorkspacePage(items=items, next_cursor=next_cursor)


# Garage routes (M2 B3b) register on this router (same prefix, caller dependency and envelope). Imported last because
# the vehicles module reuses this module's router, pagination and timestamp helpers.
import api_v1.vehicles  # noqa: E402,F401
