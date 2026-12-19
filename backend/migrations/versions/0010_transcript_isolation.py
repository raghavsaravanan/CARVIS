"""Transcripts are readable by their owner only, and the archive cascade gets its own role (M2 B5a, decision N-8).

Specification: the B5 design note (sections 4.1 and 5), ``docs/architecture/04-identity-tenancy-rls.md`` ("Policy
scope", "Function privileges"), ADR-0003. No table, column or row changes.

1. **Reads.** The four ``{table}_tenant_read`` policies of 0007 let every member of a workspace read every member's
   conversations. They are replaced: ``carvis_app`` reads a conversation only as its owner, and a call, a turn or a
   webhook event only while its parent is readable, so the owner is named in one place. ``carvis_worker`` still reads per
   workspace, but column by column: no question, answer, pending question, visual hypothesis or event response. The
   INSERT and UPDATE policies and the guards stay as in 0007.
2. **The archive cascade.** Archiving a vehicle ends every member's open conversation on it
   (``vehicles_end_conversations``). Run as the archiving member that UPDATE would now match nothing and raise nothing.
   The function keeps its body but becomes ``SECURITY DEFINER``, owned by ``carvis_cascade``: a role that sees only
   vehicles archived *by the current transaction* (``archived_xact``, written only by ``vehicles_guard``; the time keeps
   the pair unique after a logical restore) and what hangs off them, has no privilege on any text column, and may only
   end conversations and calls. The other triggers stay ``SECURITY INVOKER``; inside the cascade they run as this role,
   and the guards still refuse everything but the archive ending. Nobody may execute the function, so nobody can attach
   it to a table of their own (PostgreSQL checks EXECUTE when a trigger is created, not when it fires).
3. The catalog check decides by **revision** which of the two sets it requires (``db.catalog.BEFORE_N8``). A migration
   passes the revision it is going to, because Alembic records it afterwards.

The upgrade refuses unless the catalog is exactly 0009's, so it never replaces a policy, grant or function it does not
know, and never adopts an existing ``carvis_cascade``.

Downgrade widens who can read text, so it refuses (fails closed) while any turn or webhook event exists, or any
conversation holds a pending question or a visual hypothesis, counted as ``carvis_owner`` with forced RLS lifted inside
the transaction. Test hook: forced failures are honored only when ``CARVIS_ENV`` is ``local``.

Revision ID: 0010_transcript_isolation
Revises: 0009_feedback
Create Date: 2026-12-12
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from alembic import op
from sqlalchemy import text

from db.roles import (APP_ROLE, CASCADE_ROLE, ISSUER_ROLES, MARKER_0010, METADATA_SCHEMA, OWNER_ROLE, SCHEMA,
                      WORKER_ROLE, as_owner, as_role)

revision = "0010_transcript_isolation"
down_revision = "0009_feedback"
branch_labels = None
depends_on = None

S = SCHEMA
TABLES = ("conversations", "calls", "turns", "webhook_events")
# Parents first, like the row locks of 0007: vehicle, snapshot, conversation, call, then what hangs off the call.
LOCKED = ("vehicles", "vehicle_snapshots", *TABLES)
CASCADE = "vehicles_end_conversations"
CASCADE_TRIGGER = (f"CREATE TRIGGER {CASCADE} AFTER UPDATE OF archived_at ON {S}.vehicles FOR EACH ROW "
                   "WHEN (OLD.archived_at IS NULL AND NEW.archived_at IS NOT NULL) "
                   f"EXECUTE FUNCTION {S}.{CASCADE}()")
FAIL_STEPS = ("role", "policies", "worker_grants", "cascade_function", "temporary_grant", "cascade_trigger",
              "downgrade_cascade", "downgrade_policies")
WORKSPACES = "nullif(pg_catalog.current_setting('app.workspace_ids', true), '')::pg_catalog.uuid[]"
USER = "nullif(pg_catalog.current_setting('app.user_id', true), '')::pg_catalog.uuid"
# carvis_worker's columns: everything except the five that hold what a user said or was told.
WORKER_COLUMNS = {
    "conversations": ("id", "workspace_id", "user_id", "vehicle_snapshot_id", "created_at", "last_activity_at",
                      "ended_at", "ended_xact", "end_reason", "work_component", "work_operation", "work_spec_type",
                      "grounded_turn_id", "state_version"),
    "turns": ("id", "workspace_id", "conversation_id", "vehicle_snapshot_id", "call_id", "seq", "tool_call_id",
              "outcome", "refusal_reason", "latency_ms", "created_at", "created_xact"),
    "webhook_events": ("id", "workspace_id", "call_id", "event_key", "received_at"),
}


class TranscriptIsolationMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _me() -> str:
    """The current role as a quoted name, read at the moment of use.

    ``GRANT ... TO CURRENT_USER`` crashes the server process under Supabase's ``supautils`` (rehearsal on
    supabase/postgres 17.6.1.064, 2026-12-18), so grants and revokes name the role explicitly instead.
    """
    return op.get_bind().execute(text("SELECT pg_catalog.quote_ident(current_user)")).scalar_one()


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().execute(text(sql))


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise TranscriptIsolationMigrationError(f"forced failure at {step} (test hook)")


def _issuer_roles() -> list[str]:
    return [r[0] for r in op.get_bind().execute(
        text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]


def _revoke_function_from_public_and_issuers() -> None:
    for grantee in ("PUBLIC", *_issuer_roles()):
        _exec(f"REVOKE ALL ON FUNCTION {S}.{CASCADE}() FROM {grantee}")


@contextmanager
def _as_cascade() -> Iterator[None]:
    """Run as ``carvis_cascade`` through a temporary ``INHERIT FALSE, SET TRUE`` membership (doc 04; as 0003 and 0004)."""
    superuser = _scalar("SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = current_user")
    if not superuser:
        _exec(f"GRANT {CASCADE_ROLE} TO {_me()} WITH INHERIT FALSE, SET TRUE")
    with as_role(op.get_bind(), CASCADE_ROLE):
        yield
    _maybe_fail("temporary_grant")
    # Revoked only after success; on failure the transaction rollback removes the grant too.
    if not superuser:
        _exec(f"REVOKE {CASCADE_ROLE} FROM {_me()} GRANTED BY {_me()}")


def _lock_tables() -> None:
    """Every lock first, so a busy database stops this transaction before it changes anything. No single order fits every
    statement of the running code (an INSERT locks its own table before its trigger reads the parents), so under traffic
    this can deadlock: PostgreSQL then rolls one side back completely. Run it without traffic, or repeat it."""
    with as_owner(op.get_bind()):
        _exec("LOCK TABLE " + ", ".join(f"{S}.{table}" for table in LOCKED) + " IN ACCESS EXCLUSIVE MODE")


def _check_catalog(target: str, message: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise TranscriptIsolationMigrationError(f"{message}: " + ", ".join(found))


# --- Policies and grants --------------------------------------------------------------------------

def _tenant(table: str) -> str:
    return f"{table}.workspace_id = ANY({WORKSPACES})"


def _parent(table: str, parent: str, link: str) -> str:
    """``table``'s parent row is visible to the same role (RLS applies to it in turn)."""
    return (f"EXISTS (SELECT 1 FROM {S}.{parent} AS parent WHERE parent.id = {table}.{link} "
            f"AND parent.workspace_id = {table}.workspace_id)")


OWNER_READ = {
    "conversations": f"conversations.user_id = {USER}",
    "calls": _parent("calls", "conversations", "conversation_id"),
    "turns": _parent("turns", "conversations", "conversation_id"),
    "webhook_events": _parent("webhook_events", "calls", "call_id"),
}
READ_POLICIES = [
    statement for table in TABLES for statement in (
        f"DROP POLICY {table}_tenant_read ON {S}.{table}",
        f"CREATE POLICY {table}_owner_read ON {S}.{table} FOR SELECT TO {APP_ROLE} "
        f"USING ({_tenant(table)} AND {OWNER_READ[table]})",
        f"CREATE POLICY {table}_worker_read ON {S}.{table} FOR SELECT TO {WORKER_ROLE} USING ({_tenant(table)})")]

# Everything carvis_cascade can see follows from one fact: this transaction archived the vehicle.
ARCHIVED_HERE = ("vehicles.archived_xact = pg_catalog.pg_current_xact_id_if_assigned() "
                 "AND vehicles.archived_at = pg_catalog.now()")
_SNAPSHOT = _parent("conversations", "vehicle_snapshots", "vehicle_snapshot_id")
_CONVERSATION = _parent("calls", "conversations", "conversation_id")
CASCADE_POLICIES = [
    f"CREATE POLICY vehicles_cascade_read ON {S}.vehicles FOR SELECT TO {CASCADE_ROLE} USING ({ARCHIVED_HERE})",
    f"CREATE POLICY vehicle_snapshots_cascade_read ON {S}.vehicle_snapshots FOR SELECT TO {CASCADE_ROLE} "
    f"USING ({_parent('vehicle_snapshots', 'vehicles', 'vehicle_id')})",
    f"CREATE POLICY conversations_cascade_read ON {S}.conversations FOR SELECT TO {CASCADE_ROLE} USING ({_SNAPSHOT})",
    f"CREATE POLICY conversations_cascade_end ON {S}.conversations FOR UPDATE TO {CASCADE_ROLE} USING ({_SNAPSHOT})",
    f"CREATE POLICY calls_cascade_read ON {S}.calls FOR SELECT TO {CASCADE_ROLE} USING ({_CONVERSATION})",
    f"CREATE POLICY calls_cascade_end ON {S}.calls FOR UPDATE TO {CASCADE_ROLE} USING ({_CONVERSATION})",
]
CASCADE_GRANTS = {
    "vehicles": "SELECT (id, workspace_id, archived_at, archived_xact)",
    "vehicle_snapshots": "SELECT (id, workspace_id, vehicle_id)",
    "conversations": "SELECT (id, workspace_id, user_id, vehicle_snapshot_id, ended_at, ended_xact), "
                     "UPDATE (ended_at, end_reason)",
    "calls": "SELECT (id, workspace_id, conversation_id, status), UPDATE (status, ended_at, end_reason)",
}


# --- The cascade function -------------------------------------------------------------------------

def _revision_0007():
    """0007's module: its function body, read policies and grants are what this revision replaces and restores."""
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("conversations_0007",
                                                  Path(__file__).with_name("0007_conversations.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _as_definer(function: str) -> str:
    """The same function text with SECURITY DEFINER; the body is not touched."""
    header, body = function.split("AS $fn$", 1)
    if header.count("SECURITY INVOKER") != 1:
        raise TranscriptIsolationMigrationError(f"{CASCADE}() of 0007 is not a SECURITY INVOKER function.")
    return header.replace("SECURITY INVOKER", "SECURITY DEFINER") + "AS $fn$" + body


def _drop_cascade() -> None:
    _exec(f"DROP TRIGGER {CASCADE} ON {S}.vehicles")
    _exec(f"DROP FUNCTION {S}.{CASCADE}()")


# --- Upgrade --------------------------------------------------------------------------------------

def _preflight(function_0007: str) -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise TranscriptIsolationMigrationError(f"Revision {down_revision} must be the current revision.")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_roles WHERE rolname = :r", r=CASCADE_ROLE):
        raise TranscriptIsolationMigrationError(f"Role {CASCADE_ROLE} already exists; refusing to adopt it.")
    # The exact policies, grants, triggers and roles of the predecessor, and no policy under a new name.
    _check_catalog(down_revision, f"The catalog is not that of {down_revision}; stop and review it before migrating")
    body = function_0007.split("$fn$")[1]
    if _scalar("SELECT p.prosrc FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
               "WHERE n.nspname = :s AND p.proname = :n AND p.pronargs = 0", s=S, n=CASCADE) != body:
        raise TranscriptIsolationMigrationError(f"{S}.{CASCADE}() is not the function of 0007; refusing to replace it.")


def upgrade() -> None:
    function = _revision_0007().VEHICLES_END_CONVERSATIONS
    _preflight(function)
    _lock_tables()

    # As 0003: a login-level createrole_self_grant must not add a SET or INHERIT membership.
    _exec("SET LOCAL createrole_self_grant = ''")
    _exec(f"CREATE ROLE {CASCADE_ROLE} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS")
    _exec(f"COMMENT ON ROLE {CASCADE_ROLE} IS '{MARKER_0010}'")
    _maybe_fail("role")

    with as_owner(op.get_bind()):
        for statement in READ_POLICIES + CASCADE_POLICIES:
            _exec(statement)
        _maybe_fail("policies")
        for table, columns in WORKER_COLUMNS.items():
            _exec(f"REVOKE SELECT ON {S}.{table} FROM {WORKER_ROLE}")
            _exec(f"GRANT SELECT ({', '.join(columns)}) ON {S}.{table} TO {WORKER_ROLE}")
        _maybe_fail("worker_grants")
        _exec(f"GRANT USAGE ON SCHEMA {S} TO {CASCADE_ROLE}")
        for table, privileges in CASCADE_GRANTS.items():
            _exec(f"GRANT {privileges} ON {S}.{table} TO {CASCADE_ROLE}")
        _drop_cascade()
        # Temporary CREATE so carvis_cascade can own a routine in carvis (doc 04, as carvis_provisioner in 0004).
        _exec(f"GRANT CREATE ON SCHEMA {S} TO {CASCADE_ROLE}")

    with _as_cascade():
        _exec(f"ALTER DEFAULT PRIVILEGES FOR ROLE {CASCADE_ROLE} REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC")
        _exec(_as_definer(function))
        _revoke_function_from_public_and_issuers()
        # Only to create the trigger below; revoked again after it.
        _exec(f"GRANT EXECUTE ON FUNCTION {S}.{CASCADE}() TO {OWNER_ROLE}")
    _maybe_fail("cascade_function")

    with as_owner(op.get_bind()):
        _exec(CASCADE_TRIGGER)
        _exec(f"REVOKE CREATE ON SCHEMA {S} FROM {CASCADE_ROLE}")
    with _as_cascade():
        _exec(f"REVOKE EXECUTE ON FUNCTION {S}.{CASCADE}() FROM {OWNER_ROLE}")
    _maybe_fail("cascade_trigger")

    _check_catalog(revision, "Catalog check failed")


# --- Downgrade ------------------------------------------------------------------------------------

def _text_present() -> list[str]:
    """What holds conversation text, counted as carvis_owner with forced RLS lifted for this transaction. The tables are
    already locked, so nothing can be added after the count."""
    present = []
    with as_owner(op.get_bind()):
        for table, where, what in (
                ("turns", "true", "turns"), ("webhook_events", "true", "webhook_events"),
                ("conversations", "pending_question IS NOT NULL", "conversations.pending_question"),
                ("conversations", "visual_hypothesis IS NOT NULL", "conversations.visual_hypothesis")):
            _exec(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
            if _scalar(f"SELECT count(*) FROM {S}.{table} WHERE {where}"):
                present.append(what)
            _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
    return present


def downgrade() -> None:
    _lock_tables()
    present = _text_present()
    if present:
        raise TranscriptIsolationMigrationError(
            "Conversation text exists (" + ", ".join(present) + "); refusing to make it readable by the whole "
            "workspace again. Fix forward instead.")
    previous = _revision_0007()
    with as_owner(op.get_bind()):
        _drop_cascade()
        _exec(previous.VEHICLES_END_CONVERSATIONS)
        _revoke_function_from_public_and_issuers()
        _exec(CASCADE_TRIGGER)
    _maybe_fail("downgrade_cascade")
    with _as_cascade():
        _exec(f"ALTER DEFAULT PRIVILEGES FOR ROLE {CASCADE_ROLE} GRANT EXECUTE ON FUNCTIONS TO PUBLIC")
    restored = [statement for statement in previous.POLICIES if "_tenant_read " in statement]
    with as_owner(op.get_bind()):
        for statement in CASCADE_POLICIES:
            _, _, name, _, table, *_ = statement.split()
            _exec(f"DROP POLICY {name} ON {table}")
        for table in TABLES:
            _exec(f"DROP POLICY {table}_owner_read ON {S}.{table}")
            _exec(f"DROP POLICY {table}_worker_read ON {S}.{table}")
        for statement in restored:
            _exec(statement)
        for table, columns in WORKER_COLUMNS.items():
            _exec(f"REVOKE SELECT ({', '.join(columns)}) ON {S}.{table} FROM {WORKER_ROLE}")
            _exec(f"GRANT SELECT ON {S}.{table} TO {WORKER_ROLE}")
        for table in CASCADE_GRANTS:
            # A table-level REVOKE also removes the column privileges.
            _exec(f"REVOKE ALL ON {S}.{table} FROM {CASCADE_ROLE}")
        _exec(f"REVOKE USAGE ON SCHEMA {S} FROM {CASCADE_ROLE}")
    _exec(f"DROP ROLE {CASCADE_ROLE}")
    _maybe_fail("downgrade_policies")
    _check_catalog(down_revision, "Catalog check failed")
