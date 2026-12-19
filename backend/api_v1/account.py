"""Account deletion and a shop's owners (M2 B8c; contract: ``docs/architecture/05-api-v1.md``, "Account lifecycle").

Three routes concern the caller's own account and sit on :data:`account_router`, whose dependency also admits a user whose
account is being deleted (:func:`api_v1.auth.account_caller`): ``DELETE /v1/me``, ``GET /v1/me/deletion`` and
``POST /v1/me/restore``. Every other ``/v1`` route refuses that user with 401. Two routes let a shop's owner see its active
members and make one of them an owner; they sit on the normal router.

The database decides everything (migration 0019): ``carvis.request_account_deletion()``, ``restore_account()``,
``name_shop_owner()`` and ``shop_members()`` read the user from the tenant context, never from the request, and take the
locks that keep an active owner in every shop that has an active member. ``X-Workspace-Id`` is ignored. Each request runs in
one tenant transaction: a refused deletion ends nothing.
"""
from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import bindparam, text
from sqlalchemy import exc as sa_exc
from sqlalchemy.types import Integer, Uuid

from api_v1.auth import Caller, account_caller, current_caller, tenant
from api_v1.errors import (ACCOUNT_DELETION_STARTED, FORBIDDEN, NOT_FOUND, PREFIX, RATE_LIMITED, SHOP_NEEDS_OWNER,
                           ApiError, ErrorEnvelope, v1_route_class)
from api_v1.vehicles import UUID_PATTERN
from api_v1.routes import DEFAULT_LIMIT, MAX_LIMIT, decode_cursor, encode_cursor, router, utc_timestamp
from request_limits import DEFAULT_BODY_LIMIT_BYTES, BodyLimit

SHOP_NEEDS_OWNER_STATE = "CV001"
DELETION_STARTED_STATE = "CV002"

_BASE = {401: {"model": ErrorEnvelope, "description": "Missing or unacceptable credentials"},
         429: {"model": ErrorEnvelope, "description": "Too many requests"},
         500: {"model": ErrorEnvelope, "description": "Unexpected error"},
         503: {"model": ErrorEnvelope, "description": "Temporarily unavailable (retryable)"}}
_CONFLICT = {409: {"model": ErrorEnvelope, "description": "shop_needs_owner (details.workspace_id) or "
                                                          "account_deletion_started"}}
_SHOP = {403: {"model": ErrorEnvelope, "description": "The caller is not an owner of this shop"},
         404: {"model": ErrorEnvelope, "description": "Not a shop of the caller, or not one of its active members"}}

# The three account routes admit a user whose account is being deleted; every other /v1 route does not.
account_router = APIRouter(prefix=PREFIX, dependencies=[Depends(account_caller)],
                           route_class=v1_route_class({}, BodyLimit(DEFAULT_BODY_LIMIT_BYTES)))

# The caller's open conversations end with the request (0007 ends their calls), in the same transaction as the request.
END_OPEN_CONVERSATIONS = text(
    "UPDATE carvis.conversations AS c SET ended_at = now(), end_reason = 'user' "
    "WHERE c.user_id = :user_id AND c.ended_at IS NULL").bindparams(bindparam("user_id", type_=Uuid))
REQUEST_DELETION = text("SELECT carvis.request_account_deletion()")
RESTORE = text("SELECT carvis.restore_account()")
DELETION_STATE = text("SELECT u.status, u.delete_after FROM carvis.users AS u WHERE u.id = :user_id").bindparams(
    bindparam("user_id", type_=Uuid))
OWN_MEMBERSHIP = text(
    "SELECT w.kind, m.role FROM carvis.memberships AS m JOIN carvis.workspaces AS w ON w.id = m.workspace_id "
    "WHERE m.user_id = :user_id AND m.workspace_id = :workspace_id").bindparams(
    bindparam("user_id", type_=Uuid), bindparam("workspace_id", type_=Uuid))
MEMBERS = text("SELECT s.user_id, s.email, s.display_name, s.role "
               "FROM carvis.shop_members(:workspace_id, :after, :rows) AS s").bindparams(
    bindparam("workspace_id", type_=Uuid), bindparam("after", type_=Uuid), bindparam("rows", type_=Integer))
NAME_OWNER = text("SELECT carvis.name_shop_owner(:workspace_id, :user_id)").bindparams(
    bindparam("workspace_id", type_=Uuid), bindparam("user_id", type_=Uuid))


class Deletion(BaseModel):
    status: Literal["active", "deleting"]
    delete_after: str | None


class Member(BaseModel):
    user_id: uuid.UUID
    email: str | None
    display_name: str | None
    role: Literal["owner", "admin", "member"]


class MemberPage(BaseModel):
    items: list[Member]
    next_cursor: str | None


def _admit(caller: Caller) -> None:
    if not caller.runtime.account_limit.admit(caller.user.user_id):
        raise ApiError(RATE_LIMITED, "account_rate_limited")


def _state(error: sa_exc.DBAPIError) -> str | None:
    return getattr(getattr(error, "orig", None), "sqlstate", None)


def _uuid(value: str, reason: str = "workspace_not_found") -> uuid.UUID:
    """A path ID, or 404: a malformed one names nothing of the caller's (as ``history._id_or_404``)."""
    if not UUID_PATTERN.fullmatch(value.lower()):
        raise ApiError(NOT_FOUND, reason)
    return uuid.UUID(value.lower())


@account_router.delete("/me", response_model=Deletion, responses={**_BASE, **_CONFLICT}, operation_id="delete_me",
                       summary="Delete the caller's account after 30 days",
                       description="Ends the caller's open conversation. From now on every other route answers 401 "
                                   "until the account is restored. Repeated, it answers the same date.")
async def delete_me(request: Request, caller: Caller = Depends(account_caller)) -> Deletion:
    _admit(caller)
    async with tenant(request, caller, account=True) as session:
        try:
            await session.execute(END_OPEN_CONVERSATIONS, {"user_id": caller.user.user_id})
            after = (await session.execute(REQUEST_DELETION)).scalar_one()
        except sa_exc.DBAPIError as error:
            if _state(error) == SHOP_NEEDS_OWNER_STATE:
                shop = str(uuid.UUID(error.orig.diag.message_detail))  # the database's own ID, never caller input
                raise ApiError(SHOP_NEEDS_OWNER, "shop_needs_owner", details={"workspace_id": shop}) from None
            raise
    return Deletion(status="deleting", delete_after=utc_timestamp(after))


@account_router.get("/me/deletion", response_model=Deletion, responses=_BASE, operation_id="get_my_deletion",
                    summary="Whether the caller's account is being deleted")
async def get_my_deletion(request: Request, caller: Caller = Depends(account_caller)) -> Deletion:
    _admit(caller)
    async with tenant(request, caller, account=True) as session:
        status, after = (await session.execute(DELETION_STATE, {"user_id": caller.user.user_id})).one()
    if status not in ("active", "deleting"):
        raise ApiError(NOT_FOUND, "member_not_found")  # never reached: the dependency refused it already
    return Deletion(status=status, delete_after=utc_timestamp(after) if after is not None else None)


@account_router.post("/me/restore", status_code=204, response_class=Response, responses={**_BASE, **_CONFLICT},
                     operation_id="restore_me", summary="Keep the caller's account",
                     description="Also 204 when the account is active. 409 once the date has passed.")
async def restore_me(request: Request, caller: Caller = Depends(account_caller)) -> Response:
    _admit(caller)
    async with tenant(request, caller, account=True) as session:
        try:
            await session.execute(RESTORE)
        except sa_exc.DBAPIError as error:
            if _state(error) == DELETION_STARTED_STATE:
                raise ApiError(ACCOUNT_DELETION_STARTED, "account_deletion_started") from None
            raise
    return Response(status_code=204)


async def _shop_of_owner(session, caller: Caller, workspace: uuid.UUID) -> None:
    rows = (await session.execute(OWN_MEMBERSHIP, {"user_id": caller.user.user_id, "workspace_id": workspace})).all()
    if not rows or rows[0].kind != "shop":
        raise ApiError(NOT_FOUND, "workspace_not_found")
    if rows[0].role != "owner":
        raise ApiError(FORBIDDEN, "not_owner")


@router.get("/workspaces/{workspace_id}/members", response_model=MemberPage,
            responses={**_BASE, **_SHOP, 422: {"model": ErrorEnvelope, "description": "Invalid parameters"}},
            operation_id="list_shop_members", summary="A shop's active members, for its owners")
async def list_shop_members(request: Request, workspace_id: str, caller: Caller = Depends(current_caller),
                            limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
                            cursor: str | None = Query(None, max_length=64)) -> MemberPage:
    _admit(caller)
    workspace = _uuid(workspace_id)
    after = decode_cursor(cursor) if cursor is not None else None
    async with tenant(request, caller) as session:
        await _shop_of_owner(session, caller, workspace)
        rows = (await session.execute(MEMBERS, {"workspace_id": workspace, "after": after, "rows": limit + 1})).all()
    page = rows[:limit]
    return MemberPage(items=[Member(user_id=r.user_id, email=r.email, display_name=r.display_name, role=r.role)
                             for r in page],
                      next_cursor=encode_cursor(page[-1].user_id) if len(rows) > limit else None)


@router.put("/workspaces/{workspace_id}/owners/{user_id}", status_code=204, response_class=Response,
            responses={**_BASE, **_SHOP, 422: {"model": ErrorEnvelope, "description": "Invalid parameters"}},
            operation_id="name_shop_owner", summary="Make an active member an owner",
            description="Takes effect at once and takes nobody's role away. Also 204 when already an owner.")
async def name_shop_owner(request: Request, workspace_id: str, user_id: str,
                          caller: Caller = Depends(current_caller)) -> Response:
    _admit(caller)
    workspace, member = _uuid(workspace_id), _uuid(user_id, "member_not_found")
    async with tenant(request, caller) as session:
        await _shop_of_owner(session, caller, workspace)
        outcome = (await session.execute(NAME_OWNER, {"workspace_id": workspace, "user_id": member})).scalar_one()
    if outcome == "forbidden":
        raise ApiError(FORBIDDEN, "not_owner")
    if outcome != "named":
        raise ApiError(NOT_FOUND, "member_not_found")
    return Response(status_code=204)
