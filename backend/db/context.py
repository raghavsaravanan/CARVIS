"""Request session contexts (M2 B2b-2, B5b; doc 04 "Context carrier" and "Webhook path", ADR-0003).

Each ``/v1`` request runs two transactions on the pooled runtime login, each under one role:

1. **Bootstrap** (:func:`provision`): ``carvis_bootstrap`` calls ``carvis.ensure_principal`` for the verified
   principal, in READ COMMITTED, and commits ``(user_id, status)``.
2. **Tenant** (:func:`tenant_session`): ``carvis_app`` with ``app.user_id`` set and ``app.workspace_ids`` derived
   from the caller's memberships under row-level security, all before the caller's first query. The export (M2 B8d)
   uses :func:`snapshot_session`: the same, read only, with every statement reading one and the same moment.

A webhook has no principal. It starts with a **resolver** transaction (:func:`resolve_call`, M2 B5b): ``carvis_app``
with no user and no workspace set, where row-level security shows no row of any table and the one call is
``carvis.resolve_call``. The user comes only from the row it returns, and :func:`resolved_user` checks in a tenant
transaction that this user is active and still a member of the call's workspace.

An ``after_begin`` listener on :class:`RequestSession` installs the context and refuses any transaction whose
session carries none (:class:`ContextMissing`), before any statement is sent. One session factory and two context
managers are the only code that sets a context. Only ``SET TRANSACTION``, ``SET LOCAL`` and
``set_config(..., true)`` are used, so nothing survives commit, rollback or the connection's return to the pool.

Every statement this module sends is one of :data:`APPROVED_STATEMENTS`, written in driver form and executed with
``exec_driver_sql`` (no SQLAlchemy compilation), with every type, function and relation schema-qualified so the
caller's ``search_path`` resolves nothing. Tests compare the SQL captured at the driver with this list exactly.

Used by the ``/v1`` routes from B2c (:mod:`api_v1.auth`).
"""

from __future__ import annotations

import re
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import AsyncIterator, Iterable

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session

from db.roles import APP_ROLE, BOOTSTRAP_ROLE

CONTEXT_KEY = "carvis.request_context"
WORKSPACES_KEY = "carvis.workspace_ids"

# The complete set of SQL this module sends (driver form, psycopg pyformat placeholders).
SET_READ_COMMITTED = "SET TRANSACTION ISOLATION LEVEL READ COMMITTED"
SET_SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
SET_BOOTSTRAP_ROLE = f"SET LOCAL ROLE {BOOTSTRAP_ROLE}"
ENSURE_PRINCIPAL = ("SELECT p.user_id, p.status FROM carvis.ensure_principal(%(issuer)s, %(subject)s, %(email)s) "
                    "AS p")
SET_APP_ROLE = f"SET LOCAL ROLE {APP_ROLE}"
SET_USER_ID = "SELECT pg_catalog.set_config('app.user_id', %(user_id)s, true)"
SET_WORKSPACE_IDS = ("SELECT pg_catalog.set_config('app.workspace_ids', "
                     "COALESCE(pg_catalog.array_agg(m.workspace_id)::pg_catalog.text, '{}'), true), "
                     "pg_catalog.array_agg(m.workspace_id) FROM carvis.memberships AS m")
RESOLVE_CALL = ("SELECT r.call_id, r.workspace_id, r.user_id, r.generation "
                "FROM carvis.resolve_call(%(vapi_call_id)s) AS r")
USER_STATUS = "SELECT u.status FROM carvis.users AS u"  # row-level security: the user of the context, or nothing
APPROVED_STATEMENTS = (SET_READ_COMMITTED, SET_SNAPSHOT, SET_BOOTSTRAP_ROLE, ENSURE_PRINCIPAL, SET_APP_ROLE,
                       SET_USER_ID, SET_WORKSPACE_IDS, RESOLVE_CALL, USER_STATUS)
VAPI_CALL_ID = re.compile(r"[A-Za-z0-9-]{1,128}")


class ContextMissing(RuntimeError):
    """A request-path transaction began without a bootstrap or tenant context."""


class InactivePrincipal(RuntimeError):
    """A tenant transaction was requested for a user whose status is not ``active``."""


@dataclass(frozen=True)
class BootstrapContext:
    issuer: str
    subject: str
    email: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.issuer, str) or not isinstance(self.subject, str) \
                or not (self.email is None or isinstance(self.email, str)):
            raise TypeError("BootstrapContext takes strings")


@dataclass(frozen=True)
class ProvisionedUser:
    user_id: uuid.UUID
    status: str

    def __post_init__(self) -> None:
        if not isinstance(self.user_id, uuid.UUID):
            raise TypeError("ProvisionedUser.user_id must be a uuid.UUID")


@dataclass(frozen=True)
class TenantContext:
    user_id: uuid.UUID
    snapshot: bool = False  # read only, in one snapshot (REPEATABLE READ)

    def __post_init__(self) -> None:
        if not isinstance(self.user_id, uuid.UUID):
            raise TypeError("TenantContext.user_id must be a uuid.UUID")


@dataclass(frozen=True)
class ResolverContext:
    """No user and no workspace: only ``carvis.resolve_call`` returns anything."""


@dataclass(frozen=True)
class ResolvedCall:
    """The database's own identity for a Vapi call ID. It proves nothing about the user's status or membership."""
    call_id: uuid.UUID
    workspace_id: uuid.UUID
    user_id: uuid.UUID
    generation: int


class RequestSession(Session):
    """The only session class with the context listener; other sessions are unaffected."""


def _after_begin(session: Session, transaction, connection) -> None:
    if transaction.nested:
        return  # a SAVEPOINT keeps the root transaction's context; nothing is re-derived
    context = session.info.get(CONTEXT_KEY)
    if isinstance(context, BootstrapContext):
        connection.exec_driver_sql(SET_READ_COMMITTED)  # must precede any query in the transaction
        connection.exec_driver_sql(SET_BOOTSTRAP_ROLE)
    elif isinstance(context, TenantContext):
        if context.snapshot:
            connection.exec_driver_sql(SET_SNAPSHOT)  # the next query takes the snapshot; PostgreSQL refuses it later
        connection.exec_driver_sql(SET_APP_ROLE)
        connection.exec_driver_sql(SET_USER_ID, {"user_id": str(context.user_id)})
        row = connection.exec_driver_sql(SET_WORKSPACE_IDS).one()
        session.info[WORKSPACES_KEY] = frozenset(row[1] or ())
    elif isinstance(context, ResolverContext):
        connection.exec_driver_sql(SET_APP_ROLE)
    else:
        raise ContextMissing("request-path transaction without a bootstrap, tenant or resolver context")


def register_listener() -> None:
    """Attach the listener to :class:`RequestSession` once (idempotent)."""
    if not event.contains(RequestSession, "after_begin", _after_begin):
        event.listen(RequestSession, "after_begin", _after_begin)


register_listener()


def create_request_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, sync_session_class=RequestSession, autoflush=False, expire_on_commit=False)


@asynccontextmanager
async def _session_with(factory: async_sessionmaker[AsyncSession], context) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        session.info[CONTEXT_KEY] = context
        try:
            async with session.begin():
                await session.connection()  # runs the listener now, before the caller's first query
                yield session
        finally:
            session.info.pop(CONTEXT_KEY, None)
            session.info.pop(WORKSPACES_KEY, None)


def bootstrap_session(factory: async_sessionmaker[AsyncSession], context: BootstrapContext):
    if not isinstance(context, BootstrapContext):
        raise TypeError("bootstrap_session takes a BootstrapContext")
    return _session_with(factory, context)


def tenant_session(factory: async_sessionmaker[AsyncSession], user: ProvisionedUser):
    """A tenant unit of work for an active provisioned user; the workspace set is in ``info[WORKSPACES_KEY]``."""
    return _session_with(factory, _tenant_context(user))


def snapshot_session(factory: async_sessionmaker[AsyncSession], user: ProvisionedUser):
    """:func:`tenant_session` that only reads, with every statement in one snapshot (the export, M2 B8d)."""
    return _session_with(factory, _tenant_context(user, snapshot=True))


def account_session(factory: async_sessionmaker[AsyncSession], user: ProvisionedUser):
    """:func:`tenant_session` that also admits a user whose account is being deleted (M2 B8c): only the three account
    routes use it, to request, read and restore the deletion."""
    return _session_with(factory, _tenant_context(user, also=("deleting",)))


def _tenant_context(user: ProvisionedUser, snapshot: bool = False, also: tuple[str, ...] = ()) -> TenantContext:
    if not isinstance(user, ProvisionedUser):
        raise TypeError("a tenant transaction takes a ProvisionedUser")
    if user.status != "active" and user.status not in also:
        raise InactivePrincipal("tenant transaction refused for a non-active user")
    return TenantContext(user.user_id, snapshot)


async def provision(factory: async_sessionmaker[AsyncSession], context: BootstrapContext) -> ProvisionedUser:
    """Find or create the principal's user, personal workspace and owner membership (one committed transaction)."""
    async with bootstrap_session(factory, context) as session:
        connection = await session.connection()
        row = (await connection.exec_driver_sql(
            ENSURE_PRINCIPAL, {"issuer": context.issuer, "subject": context.subject, "email": context.email})).one()
    return ProvisionedUser(user_id=row[0], status=row[1])


async def resolve_call(factory: async_sessionmaker[AsyncSession], vapi_call_id: str) -> ResolvedCall | None:
    """The open, bound call with this Vapi ID, or ``None`` for everything else (unknown, unbound, ended, malformed)."""
    if not isinstance(vapi_call_id, str) or not VAPI_CALL_ID.fullmatch(vapi_call_id):
        return None
    async with _session_with(factory, ResolverContext()) as session:
        connection = await session.connection()
        row = (await connection.exec_driver_sql(RESOLVE_CALL, {"vapi_call_id": vapi_call_id})).one_or_none()
    return ResolvedCall(*row) if row is not None else None


async def resolved_user(factory: async_sessionmaker[AsyncSession], call: ResolvedCall) -> ProvisionedUser | None:
    """The call's user for :func:`tenant_session`, or ``None`` unless active and still a member of its workspace."""
    if not isinstance(call, ResolvedCall):
        raise TypeError("resolved_user takes a ResolvedCall")
    async with _session_with(factory, TenantContext(call.user_id)) as session:
        status = (await (await session.connection()).exec_driver_sql(USER_STATUS)).scalar_one_or_none()
        member = call.workspace_id in session.info[WORKSPACES_KEY]
    return ProvisionedUser(call.user_id, status) if status == "active" and member else None


def unapproved(statements: Iterable[str]) -> list[str]:
    """Statements that are not exactly one of :data:`APPROVED_STATEMENTS` (C14b; fail closed)."""
    return [statement for statement in statements if statement not in APPROVED_STATEMENTS]
