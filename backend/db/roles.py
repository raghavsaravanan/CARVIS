"""CARVIS database roles, schemas and the owner context used by migrations (M2 Track B1).

Ownership model: the migration login is whatever privileged login a deployment provides (chosen in
B2/B10). It owns only the ``carvis_migrations`` metadata schema and its Alembic version table. Every
CARVIS schema object is owned by ``carvis_owner`` (``NOLOGIN``); migrations create such objects inside
:func:`as_owner`, so ownership never depends on which login ran the migration. Roles are
cluster-wide, so one CARVIS database per PostgreSQL cluster is supported.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import text
from sqlalchemy.engine import Connection

OWNER_ROLE = "carvis_owner"
APP_ROLE = "carvis_app"
WORKER_ROLE = "carvis_worker"
RUNTIME_ROLES = (APP_ROLE, WORKER_ROLE)
ROLES = (OWNER_ROLE, APP_ROLE, WORKER_ROLE)

SCHEMA = "carvis"
METADATA_SCHEMA = "carvis_migrations"
VERSION_TABLE = "alembic_version"
MARKER = "carvis:managed-by-migration:0002"

# M2 B2a (revision 0003_runtime_roles). ``ROLES`` above stays the B1 set, because 0002 uses it.
BOOTSTRAP_ROLE = "carvis_bootstrap"
PROVISIONER_ROLE = "carvis_provisioner"
B2A_ROLES = (BOOTSTRAP_ROLE, PROVISIONER_ROLE)
MARKER_0003 = "carvis:managed-by-migration:0003"
# M2 B5a (revision 0010_transcript_isolation): owns only vehicles_end_conversations(), the archive cascade.
CASCADE_ROLE = "carvis_cascade"
MARKER_0010 = "carvis:managed-by-migration:0010"
# M2 B5b (revision 0012_conversation_start): owns only resolve_call(), the webhook's one read before a tenant exists.
RESOLVER_ROLE = "carvis_resolver"
MARKER_0012 = "carvis:managed-by-migration:0012"
# M2 B8a (revision 0013_retention): owns only purge_expired(), the retention purge (D-4; B8b extended it).
MAINTENANCE_ROLE = "carvis_maintenance"
MARKER_0013 = "carvis:managed-by-migration:0013"
# M2 B7b-1 (revision 0015_knowledge_loader): an operator's login loads synthetic evidence as this role. It owns nothing, and
# no runtime login is a member (``db.runtime_login`` refuses one that is).
LOADER_ROLE = "carvis_loader"
MARKER_0015 = "carvis:managed-by-migration:0015"
# M2 B7a-2 (revision 0016_evidence_decisions): operators' logins that decide about evidence hold the first two WITH INHERIT TRUE.
# The third owns only the functions that check and record an update, and has no member.
REVIEWER_ROLE = "carvis_reviewer"
PUBLISHER_ROLE = "carvis_publisher"
KEEPER_ROLE = "carvis_keeper"
DECISION_ROLES = (REVIEWER_ROLE, PUBLISHER_ROLE, KEEPER_ROLE)
MARKER_0016 = "carvis:managed-by-migration:0016"
# M2 B8c (revision 0019_account_deletion): owns only the four functions of a user's own account and a shop's owners.
ACCOUNT_ROLE = "carvis_account"
MARKER_0019 = "carvis:managed-by-migration:0019"
# Issuer and host roles that may exist on a hosted PostgreSQL (Supabase); they must hold nothing on
# CARVIS objects (ADR-0002). Revoked only where they exist.
ISSUER_ROLES = ("anon", "authenticated", "service_role")


@contextmanager
def as_role(connection: Connection, role: str) -> Iterator[None]:
    """Like :func:`as_owner`, for any CARVIS role the login may ``SET ROLE`` to."""
    connection.execute(text(f"SET LOCAL ROLE {role}"))
    with _resetting(connection):
        yield


@contextmanager
def _resetting(connection: Connection) -> Iterator[None]:
    """``RESET ROLE`` afterwards, without hiding an error from inside: a failed statement aborts the transaction, so the
    reset fails too (``InFailedSqlTransaction``) and would replace the real error. ``SET LOCAL`` ends with the
    transaction, which then rolls back, so a reset that fails after an error is dropped; the error is raised."""
    try:
        yield
    except BaseException:
        try:
            connection.execute(text("RESET ROLE"))
        except Exception:  # noqa: BLE001 - the transaction is aborted; the original error matters
            pass
        raise
    connection.execute(text("RESET ROLE"))


@contextmanager
def as_owner(connection: Connection) -> Iterator[None]:
    """Run statements as ``carvis_owner``, then return to the login role.

    ``SET LOCAL`` keeps the switch inside the migration's transaction; ``RESET ROLE`` restores the
    login before Alembic updates the version table, which ``carvis_owner`` has no rights on.
    """
    connection.execute(text(f"SET LOCAL ROLE {OWNER_ROLE}"))
    with _resetting(connection):
        yield
