"""Shop creation and invitations (M4-8b, ADR-0012; contract: ``docs/architecture/05-api-v1.md``, "Shops and invitations").

**Authority.** The verified caller and its own membership, never an ID from the body. ``POST /v1/workspaces`` and
``POST /v1/invitations/accept`` call the database's ``carvis.create_shop`` and ``carvis.accept_invitation`` (migration
0022), which read the caller from the tenant context and take the locks. Invitations are read, created and revoked by a
manager (``owner`` or ``admin``) of the shop: the application checks the caller's role, and row-level security is the
second layer. A technician gets 403 on a shop's invitation routes; a shop the caller is not in, a personal workspace and
an invitation the caller may not manage answer 404.

**Kinds of shop.** ``simulated: false`` makes a real shop. ``simulated: true`` makes a demonstration shop (``synthetic``
and ``demonstration``): a place to rehearse onboarding, at most three owned per user (409 ``demonstration_limit``). A
fixture shop (synthetic, made by the loader) has fixed members: creating an invitation there is 403, and accepting one
is refused by the database.

**The token** is 32 random bytes (``secrets.token_urlsafe``), returned once in the creating response with a link
``carvis://invite/<token>`` (a custom scheme until universal links exist). Only its SHA-256 is stored, and the
application cannot read even that (no SELECT on ``token_hash``). Invitation creation takes no ``Idempotency-Key``: a
replay would store the token in ``idempotency_keys.response``. The token is never logged.

**Limits.** Creating a shop, and creating, revoking and accepting an invitation, count against the caller's per-minute
shop limit (the rate of conversation starts); a replayed shop creation does not.

Logs carry the event name, the action, a fixed outcome and the elapsed time only.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import time
import uuid
from typing import Literal

from fastapi import Depends, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from typing_extensions import Annotated

from api_v1.auth import Caller, current_caller, tenant
from api_v1.errors import (ALREADY_MEMBER, DEMONSTRATION_LIMIT, FORBIDDEN, INVITATION_UNAVAILABLE, NOT_FOUND,
                           RATE_LIMITED, SERVER_ERROR, ApiError, ErrorEnvelope)
from api_v1.routes import DEFAULT_LIMIT, MAX_LIMIT, ListedWorkspace, decode_cursor, encode_cursor, router, utc_timestamp
from api_v1.vehicles import UUID_PATTERN, Text, _canonical_list_query, _idempotent, _savepoint, _sqlstate, idempotency_header
from log_config import log_event

logger = logging.getLogger("carvis.v1")
MANAGERS = ("owner", "admin")
LINK_SCHEME = "carvis://invite/"
TOKEN_PATTERN = r"^[A-Za-z0-9_-]{43}$"  # secrets.token_urlsafe(32)

# --- statements ------------------------------------------------------------------------------------------------------

PERSONAL = "SELECT w.id FROM carvis.workspaces AS w WHERE w.kind = 'personal' AND w.personal_owner_user_id = :u"
CREATE_SHOP = "SELECT carvis.create_shop(:name, :simulated)"
ACCEPT = "SELECT carvis.accept_invitation(:token)"
LISTED = ("SELECT w.id, w.kind, w.name, m.role, w.created_at, w.synthetic, w.demonstration FROM carvis.memberships AS m "
          "JOIN carvis.workspaces AS w ON w.id = m.workspace_id WHERE m.user_id = :u AND w.id = :ws")
SHOP = ("SELECT w.kind, w.synthetic, w.demonstration, m.role FROM carvis.memberships AS m JOIN carvis.workspaces AS w "
        "ON w.id = m.workspace_id WHERE m.user_id = :u AND m.workspace_id = :ws")
_STATUS = ("CASE WHEN i.accepted_by IS NOT NULL THEN 'accepted' WHEN i.revoked_at IS NOT NULL THEN 'revoked' "
           "WHEN i.expires_at <= now() THEN 'expired' ELSE 'pending' END AS status")
# The application's rule, the same as the row policy invitations_manager_read: a manager of the invitation's shop.
_INVITATION = (f"SELECT i.id, i.workspace_id, i.role, i.created_by, i.created_at, i.expires_at, i.revoked_at, "
               f"i.accepted_by, i.accepted_at, {_STATUS}, w.synthetic AS simulated FROM carvis.invitations AS i "
               "JOIN carvis.workspaces AS w ON w.id = i.workspace_id JOIN carvis.memberships AS m "
               "ON m.workspace_id = i.workspace_id AND m.user_id = :u AND m.role IN ('owner', 'admin')")
GET_INVITATION = f"{_INVITATION} WHERE i.id = :id"
LIST_INVITATIONS = f"{_INVITATION} WHERE i.workspace_id = :ws{{after}} ORDER BY i.id LIMIT :rows"
INSERT_INVITATION = ("INSERT INTO carvis.invitations (workspace_id, token_hash, created_by) VALUES (:ws, :hash, :u) "
                     "RETURNING id")
REVOKE = ("UPDATE carvis.invitations AS i SET revoked_at = now() WHERE i.id = :id AND i.revoked_at IS NULL "
          "AND i.accepted_by IS NULL RETURNING i.id")

SHOP_LIMIT_STATE = "CV005"
INVITATION_STATE = "CV003"
MEMBER_STATE = "CV004"

_ERRORS = {401: {"model": ErrorEnvelope, "description": "Missing or unacceptable credentials"},
           404: {"model": ErrorEnvelope, "description": "Not a shop or invitation the caller may manage (one answer)"},
           422: {"model": ErrorEnvelope, "description": "Invalid parameters or body"},
           500: {"model": ErrorEnvelope, "description": "Unexpected error"},
           503: {"model": ErrorEnvelope, "description": "Temporarily unavailable (retryable)"}}
_MANAGE = {**_ERRORS, 403: {"model": ErrorEnvelope, "description": "Not a manager of this shop, or a fixture shop"}}
_WRITE = {**_MANAGE, 429: {"model": ErrorEnvelope, "description": "Too many shop writes"}}


# --- models ----------------------------------------------------------------------------------------------------------

_STRICT = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class ShopCreate(BaseModel):
    model_config = _STRICT
    name: Annotated[Text, Field(min_length=1, max_length=100)]
    simulated: bool = Field(description="true: a demonstration shop (simulated, at most three owned); false: a real shop.")


class Invitation(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    role: Literal["member"]
    status: Literal["pending", "accepted", "revoked", "expired"]
    created_by: uuid.UUID
    created_at: str
    expires_at: str
    revoked_at: str | None
    accepted_by: uuid.UUID | None
    accepted_at: str | None
    simulated: bool  # the shop's synthetic marker: an invitation to a demonstration shop admits only to that shop


class CreatedInvitation(Invitation):
    token: str = Field(description="Shown once. Only its hash is stored; it cannot be read again.")
    link: str = Field(description="carvis://invite/<token>, to share with the person invited.")


class InvitationPage(BaseModel):
    items: list[Invitation]
    next_cursor: str | None


class InvitationAccept(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    token: str = Field(pattern=TOKEN_PATTERN)


# --- helpers ---------------------------------------------------------------------------------------------------------

def _stamp(value) -> str | None:
    return utc_timestamp(value) if value is not None else None


def _invitation(row) -> Invitation:
    return Invitation(id=row.id, workspace_id=row.workspace_id, role=row.role, status=row.status,
                      created_by=row.created_by, created_at=utc_timestamp(row.created_at),
                      expires_at=utc_timestamp(row.expires_at), revoked_at=_stamp(row.revoked_at),
                      accepted_by=row.accepted_by, accepted_at=_stamp(row.accepted_at), simulated=row.simulated)


def _listed(row) -> ListedWorkspace:
    return ListedWorkspace(id=row.id, kind=row.kind, name=row.name, role=row.role,
                           created_at=utc_timestamp(row.created_at), simulated=row.synthetic,
                           demonstration=row.demonstration)


def _id(raw: str, reason: str) -> uuid.UUID:
    """A path ID, or 404: a malformed one names nothing of the caller's."""
    if not UUID_PATTERN.fullmatch(raw.lower()):
        raise ApiError(NOT_FOUND, reason)
    return uuid.UUID(raw.lower())


def _logged(action: str, outcome: str, started: float) -> None:
    log_event(logger, logging.INFO, "shop_write", stage=action, outcome=outcome,
              elapsed_ms=round((time.monotonic() - started) * 1000))


def _admit(caller: Caller, action: str, started: float) -> None:
    if not caller.runtime.shop_limit.admit(caller.user.user_id):
        _logged(action, "rate_limited", started)
        raise ApiError(RATE_LIMITED, "shop_rate_limited")


def _refusal(error: DBAPIError) -> tuple[str | None, str | None]:
    """The SQLSTATE and the database's own message of a refusal by a shop function (a fixed word, never input)."""
    orig = getattr(error, "orig", None)
    return getattr(orig, "sqlstate", None), getattr(getattr(orig, "diag", None), "message_primary", None)


async def _manager_of(session, caller: Caller, workspace: uuid.UUID):
    """The caller's membership of a shop it manages: 404 when not a member or a personal workspace, 403 otherwise."""
    row = (await session.execute(text(SHOP), {"u": caller.user.user_id, "ws": workspace})).first()
    if row is None or row.kind != "shop":
        raise ApiError(NOT_FOUND, "workspace_not_found")
    if row.role not in MANAGERS:
        raise ApiError(FORBIDDEN, "not_manager")
    return row


async def _listed_shop(session, caller: Caller, workspace: uuid.UUID) -> ListedWorkspace:
    row = (await session.execute(text(LISTED), {"u": caller.user.user_id, "ws": workspace})).first()
    if row is None:
        raise ApiError(SERVER_ERROR, "unhandled_error")  # the function just made the membership; never guess one
    return _listed(row)


# --- routes ----------------------------------------------------------------------------------------------------------

@router.post("/workspaces", status_code=201, response_model=ListedWorkspace,
             responses={**_ERRORS, 409: {"model": ErrorEnvelope, "description": "demonstration_limit"},
                        429: {"model": ErrorEnvelope, "description": "Too many shop writes"}},
             dependencies=[Depends(idempotency_header)], operation_id="create_shop", summary="Create a shop",
             description="The caller becomes its owner. `simulated: true` makes a demonstration shop for rehearsing "
                         "onboarding: simulated, isolated from every real shop, with no knowledge scope; at most three "
                         "owned per user. Its jobs and invitations stay inside it.")
async def create_shop(body: ShopCreate, request: Request, caller: Caller = Depends(current_caller)):
    started = time.monotonic()
    user = caller.user.user_id
    async with tenant(request, caller) as session:
        personal = (await session.execute(text(PERSONAL), {"u": user})).all()
        if len(personal) != 1:
            raise ApiError(SERVER_ERROR, "unhandled_error")  # ensure_principal guarantees exactly one
        # The key lives in the caller's personal workspace: the shop does not exist yet.
        async with _idempotent(request, session, personal[0].id, caller, "create_shop", {},
                               {"name": body.name, "simulated": body.simulated}) as slot:
            if slot is not None and slot.replay is not None:
                _logged("create_shop", "replayed", started)
                return slot.replay
            _admit(caller, "create_shop", started)
            try:
                shop = (await session.execute(text(CREATE_SHOP), {"name": body.name, "simulated": body.simulated}
                                              )).scalar_one()
            except DBAPIError as error:
                if _refusal(error)[0] == SHOP_LIMIT_STATE:
                    _logged("create_shop", "refused", started)
                    raise ApiError(DEMONSTRATION_LIMIT, "demonstration_limit") from None
                raise
            created = await _listed_shop(session, caller, shop)
            if slot is not None:
                await slot.complete(201, created)
    _logged("create_shop", "done", started)
    return JSONResponse(jsonable_encoder(created), status_code=201)


@router.get("/workspaces/{workspace_id}/invitations", response_model=InvitationPage, responses=_MANAGE,
            operation_id="list_invitations", summary="A shop's invitations, for its managers",
            description="Every invitation of the shop with its status. The token is never shown again.")
async def list_invitations(workspace_id: str, request: Request, caller: Caller = Depends(current_caller),
                           limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
                           cursor: str | None = Query(None, max_length=64)) -> InvitationPage:
    _canonical_list_query(request)
    workspace = _id(workspace_id, "workspace_not_found")
    params = {"ws": workspace, "u": caller.user.user_id, "rows": limit + 1}
    after = ""
    if cursor is not None:
        after, params["after"] = " AND i.id > :after", decode_cursor(cursor)
    async with tenant(request, caller) as session:
        await _manager_of(session, caller, workspace)
        rows = (await session.execute(text(LIST_INVITATIONS.format(after=after)), params)).all()
    page = rows[:limit]
    return InvitationPage(items=[_invitation(r) for r in page],
                          next_cursor=encode_cursor(page[-1].id) if len(rows) > limit else None)


@router.post("/workspaces/{workspace_id}/invitations", status_code=201, response_model=CreatedInvitation,
             responses=_WRITE, operation_id="create_invitation", summary="Invite a technician (managers)",
             description="Answers the token once, with its link; it is never stored or shown again. The invitation "
                         "admits one person, as `member`, to this shop only, for 7 days. No `Idempotency-Key`: a retry "
                         "makes another invitation. A fixture shop has fixed members (403).")
async def create_invitation(workspace_id: str, request: Request, caller: Caller = Depends(current_caller)):
    started = time.monotonic()
    workspace = _id(workspace_id, "workspace_not_found")
    user = caller.user.user_id
    async with tenant(request, caller) as session:
        shop = await _manager_of(session, caller, workspace)
        if shop.synthetic and not shop.demonstration:
            raise ApiError(FORBIDDEN, "fixture_shop")
        _admit(caller, "invite", started)
        token = secrets.token_urlsafe(32)
        result, error = await _savepoint(session, INSERT_INVITATION, {
            "ws": workspace, "hash": hashlib.sha256(token.encode("utf-8")).hexdigest(), "u": user})
        if error is not None:
            if _sqlstate(error)[1] in ("invitations_shop_only", "invitations_not_fixture"):
                raise ApiError(FORBIDDEN, "fixture_shop") from None
            raise error
        invitation = result.one().id
        row = (await session.execute(text(GET_INVITATION), {"id": invitation, "u": user})).one()
    _logged("invite", "done", started)
    created = CreatedInvitation(**_invitation(row).model_dump(), token=token, link=LINK_SCHEME + token)
    return JSONResponse(jsonable_encoder(created), status_code=201)


@router.delete("/invitations/{invitation_id}", response_model=Invitation,
               responses={**_WRITE, 409: {"model": ErrorEnvelope, "description": "invitation_unavailable (accepted)"}},
               operation_id="revoke_invitation", summary="Revoke an invitation (managers)",
               description="Also 200 when it was revoked already. 409 once it was accepted.")
async def revoke_invitation(invitation_id: str, request: Request, caller: Caller = Depends(current_caller)) -> Invitation:
    started = time.monotonic()
    invitation = _id(invitation_id, "invitation_not_found")
    user = caller.user.user_id
    _admit(caller, "revoke", started)
    async with tenant(request, caller) as session:
        if (await session.execute(text(GET_INVITATION), {"id": invitation, "u": user})).first() is None:
            raise ApiError(NOT_FOUND, "invitation_not_found")
        await session.execute(text(REVOKE), {"id": invitation})
        row = (await session.execute(text(GET_INVITATION), {"id": invitation, "u": user})).one()
    if row.status == "accepted":
        raise ApiError(INVITATION_UNAVAILABLE, "invitation_unavailable", details={"reason": "used"})
    _logged("revoke", "done", started)
    return _invitation(row)


@router.post("/invitations/accept", response_model=ListedWorkspace,
             responses={**_ERRORS, 409: {"model": ErrorEnvelope,
                                         "description": "invitation_unavailable (details.reason: expired, revoked, used "
                                                        "or shop_unavailable) or already_member"},
                        429: {"model": ErrorEnvelope, "description": "Too many shop writes"}},
             operation_id="accept_invitation", summary="Join the shop of an invitation",
             description="The caller becomes a `member` of that shop, and of no other. Once per invitation.")
async def accept_invitation(body: InvitationAccept, request: Request, caller: Caller = Depends(current_caller)):
    started = time.monotonic()
    _admit(caller, "accept", started)
    async with tenant(request, caller) as session:
        try:
            shop = (await session.execute(text(ACCEPT), {"token": body.token})).scalar_one()
        except DBAPIError as error:
            state, word = _refusal(error)
            _logged("accept", "refused", started)
            if state == MEMBER_STATE:
                raise ApiError(ALREADY_MEMBER, "already_member") from None
            if state == INVITATION_STATE and word in ("expired", "revoked", "used"):
                raise ApiError(INVITATION_UNAVAILABLE, "invitation_unavailable", details={"reason": word}) from None
            if state == INVITATION_STATE:  # unknown, or (defence in depth) a fixture shop's
                raise ApiError(NOT_FOUND, "invitation_not_found") from None
            if _sqlstate(error)[1] == "memberships_active_owner":  # the shop has no active owner any more
                raise ApiError(INVITATION_UNAVAILABLE, "invitation_unavailable",
                               details={"reason": "shop_unavailable"}) from None
            raise
        joined = await _listed_shop(session, caller, shop)
    _logged("accept", "done", started)
    return joined
