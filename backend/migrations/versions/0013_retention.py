"""``audit_events`` and the purge of expired turn text (M2 B8a, the part of B8 that B5c and B5d need).

Specification: the B5 design note (sections 4.4 and 9), ``docs/architecture/04-identity-tenancy-rls.md`` and ADR-0009
(D-4: turn text is kept at most 90 days, audit events one year).

1. **audit_events.** Append-only, for every role. ``carvis_app`` may add one kind of row, the conflict of its own call,
   and reads nothing. There is no text column. ``workspace_id``, ``actor_user_id`` and ``target_id`` have no foreign key:
   an event outlives what it names, and the insert trigger proves the call and its user instead.
2. **carvis_maintenance.** Owns only ``purge_expired()``. It sees the ID and the age of turns older than 2112 hours (88
   days, in hours because a day's length follows the time zone) and may set their two texts to NULL, nothing else.
3. **purge_expired().** One call clears at most 1000 turns and writes one audit event with their number. It waits for a
   locked turn and never skips one, so 0 means that nothing was due. Who calls it can do nothing but what is due.

The upgrade refuses unless the catalog is exactly its predecessor's, and never adopts an existing role. The downgrade
refuses while a turn holds text or any audit event exists. Test hook: forced failures are honored only when
``CARVIS_ENV`` is ``local``.

Revision ID: 0013_retention
Revises: 0012_conversation_start
Create Date: 2026-12-13
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from alembic import op
from sqlalchemy import text

from db.roles import (APP_ROLE, ISSUER_ROLES, MAINTENANCE_ROLE, MARKER_0013, METADATA_SCHEMA, SCHEMA, as_owner,
                      as_role)

revision = "0013_retention"
down_revision = "0012_conversation_start"
branch_labels = None
depends_on = None

S = SCHEMA
AUDIT = "audit_events"
PURGE = "purge_expired()"
OWNED = ("audit_events_admit()", "audit_events_immutable()")
WORKSPACES = "nullif(pg_catalog.current_setting('app.workspace_ids', true), '')::pg_catalog.uuid[]"
DUE = "created_at < pg_catalog.now() - interval '2112 hours'"
FAIL_STEPS = ("role", "audit", "policies", "function", "temporary_grant", "downgrade_function", "downgrade_tables")

TABLE = f"""CREATE TABLE {S}.{AUDIT} (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL,
    workspace_id uuid NULL,
    actor_user_id uuid NULL,
    action text NOT NULL CONSTRAINT audit_events_action CHECK (action IN ('call_bind_conflict', 'retention_purge')),
    target_id uuid NULL,
    request_id text NULL CONSTRAINT audit_events_request_id CHECK (request_id ~ '^[0-9a-f]{{32}}$'),
    row_count integer NULL,
    CONSTRAINT audit_events_shape CHECK (CASE action
        WHEN 'call_bind_conflict' THEN workspace_id IS NOT NULL AND actor_user_id IS NOT NULL AND target_id IS NOT NULL
            AND row_count IS NULL
        WHEN 'retention_purge' THEN row_count IS NOT NULL AND row_count >= 0 AND workspace_id IS NULL
            AND actor_user_id IS NULL AND target_id IS NULL AND request_id IS NULL
        ELSE false END))"""

# Runs as the caller, so row-level security hides every other user's call from the proof (0010).
AUDIT_ADMIT = f"""CREATE FUNCTION {S}.audit_events_admit() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  NEW.id := {S}.uuid_v7();
  NEW.created_at := pg_catalog.now();
  NEW.actor_user_id := NULL;
  IF NEW.action = 'call_bind_conflict' THEN
    NEW.actor_user_id := nullif(pg_catalog.current_setting('app.user_id', true), '')::pg_catalog.uuid;
    IF NOT EXISTS (
        SELECT 1 FROM {S}.calls AS k
        JOIN {S}.conversations AS c ON c.id = k.conversation_id AND c.workspace_id = k.workspace_id
        WHERE k.id = NEW.target_id AND k.workspace_id = NEW.workspace_id AND c.user_id = NEW.actor_user_id) THEN
      RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'audit_events_own_call',
        MESSAGE = 'the event must name a call of the current user';
    END IF;
  END IF;
  RETURN NEW;
END
$fn$"""
AUDIT_IMMUTABLE = f"""CREATE FUNCTION {S}.audit_events_immutable() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  RAISE EXCEPTION USING ERRCODE = '55000', CONSTRAINT = 'audit_events_immutable', MESSAGE = 'audit events are append-only';
END
$fn$"""
TRIGGERS = (
    f"CREATE TRIGGER audit_events_admit BEFORE INSERT ON {S}.{AUDIT} FOR EACH ROW "
    f"EXECUTE FUNCTION {S}.audit_events_admit()",
    f"CREATE TRIGGER audit_events_immutable BEFORE UPDATE OR DELETE ON {S}.{AUDIT} FOR EACH ROW "
    f"EXECUTE FUNCTION {S}.audit_events_immutable()",
    f"CREATE TRIGGER audit_events_no_truncate BEFORE TRUNCATE ON {S}.{AUDIT} FOR EACH STATEMENT "
    f"EXECUTE FUNCTION {S}.audit_events_immutable()",
)
TURN_POLICIES = (
    f"CREATE POLICY turns_purge_read ON {S}.turns FOR SELECT TO {MAINTENANCE_ROLE} USING ({DUE})",
    f"CREATE POLICY turns_purge_clear ON {S}.turns FOR UPDATE TO {MAINTENANCE_ROLE} "
    f"USING ({DUE} AND (question_text IS NOT NULL OR answer_text IS NOT NULL)) "
    "WITH CHECK (question_text IS NULL AND answer_text IS NULL)",
)
AUDIT_POLICIES = (
    f"CREATE POLICY audit_events_conflict_insert ON {S}.{AUDIT} FOR INSERT TO {APP_ROLE} "
    f"WITH CHECK (action = 'call_bind_conflict' AND workspace_id = ANY ({WORKSPACES}))",
    f"CREATE POLICY audit_events_purge_insert ON {S}.{AUDIT} FOR INSERT TO {MAINTENANCE_ROLE} "
    "WITH CHECK (action = 'retention_purge')",
)
TURN_GRANTS = "SELECT (id, created_at), UPDATE (question_text, answer_text)"
# The row lock applies the UPDATE policy to the inner read too, so a cleared turn is neither counted nor locked.
# MATERIALIZED keeps the limit under every plan.
PURGE_EXPIRED = f"""CREATE FUNCTION {S}.{PURGE} RETURNS integer
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE v_cleared integer;
BEGIN
  WITH due AS MATERIALIZED (
    SELECT t.id FROM {S}.turns AS t WHERE t.{DUE}
    ORDER BY t.created_at, t.id LIMIT 1000 FOR NO KEY UPDATE)
  UPDATE {S}.turns SET question_text = NULL, answer_text = NULL WHERE id IN (SELECT id FROM due);
  GET DIAGNOSTICS v_cleared = ROW_COUNT;
  INSERT INTO {S}.{AUDIT} (action, row_count) VALUES ('retention_purge', v_cleared);
  RETURN v_cleared;
END
$fn$"""


class RetentionMigrationError(RuntimeError):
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
        raise RetentionMigrationError(f"forced failure at {step} (test hook)")


@contextmanager
def _as_maintenance() -> Iterator[None]:
    """Run as ``carvis_maintenance`` through a temporary ``INHERIT FALSE, SET TRUE`` membership (doc 04; as 0012)."""
    superuser = _scalar("SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = current_user")
    if not superuser:
        _exec(f"GRANT {MAINTENANCE_ROLE} TO {_me()} WITH INHERIT FALSE, SET TRUE")
    with as_role(op.get_bind(), MAINTENANCE_ROLE):
        yield
    _maybe_fail("temporary_grant")
    # Revoked only after success; on failure the transaction rollback removes the grant too.
    if not superuser:
        _exec(f"REVOKE {MAINTENANCE_ROLE} FROM {_me()} GRANTED BY {_me()}")


def _check_catalog(target: str, message: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise RetentionMigrationError(f"{message}: " + ", ".join(found))


def _close(what: str) -> None:
    """No PUBLIC and no issuer role on a new object: ``FUNCTION f()``, ``TABLE t`` or ``TYPE t``."""
    issuers = [row[0] for row in op.get_bind().execute(
        text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]
    for grantee in ("PUBLIC", *issuers):
        _exec(f"REVOKE ALL ON {what} FROM {grantee}")


# --- Upgrade --------------------------------------------------------------------------------------

def _preflight() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise RetentionMigrationError(f"Revision {down_revision} must be the current revision.")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_roles WHERE rolname = :r", r=MAINTENANCE_ROLE):
        raise RetentionMigrationError(f"Role {MAINTENANCE_ROLE} already exists; refusing to adopt it.")
    # Also refuses an audit_events or a purge_expired that is already there.
    _check_catalog(down_revision, f"The catalog is not that of {down_revision}; stop and review it before migrating")


def upgrade() -> None:
    _preflight()
    # As 0003: a login-level createrole_self_grant must not add a SET or INHERIT membership.
    _exec("SET LOCAL createrole_self_grant = ''")
    _exec(f"CREATE ROLE {MAINTENANCE_ROLE} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS")
    _exec(f"COMMENT ON ROLE {MAINTENANCE_ROLE} IS '{MARKER_0013}'")
    _maybe_fail("role")

    with as_owner(op.get_bind()):
        _exec(f"GRANT USAGE ON SCHEMA {S} TO {MAINTENANCE_ROLE}")
        _exec(f"GRANT EXECUTE ON FUNCTION {S}.uuid_v7() TO {MAINTENANCE_ROLE}")
        _exec(TABLE)
        for statement in (AUDIT_ADMIT, AUDIT_IMMUTABLE, *TRIGGERS):
            _exec(statement)
        # A table's row type has a NULL ACL, which grants PUBLIC USAGE.
        for what in (*(f"FUNCTION {S}.{signature}" for signature in OWNED), f"TABLE {S}.{AUDIT}", f"TYPE {S}.{AUDIT}"):
            _close(what)
        _maybe_fail("audit")
        _exec(f"ALTER TABLE {S}.{AUDIT} ENABLE ROW LEVEL SECURITY")
        _exec(f"ALTER TABLE {S}.{AUDIT} FORCE ROW LEVEL SECURITY")
        _exec(f"GRANT INSERT (workspace_id, action, target_id, request_id) ON {S}.{AUDIT} TO {APP_ROLE}")
        _exec(f"GRANT INSERT (action, row_count) ON {S}.{AUDIT} TO {MAINTENANCE_ROLE}")
        _exec(f"GRANT {TURN_GRANTS} ON {S}.turns TO {MAINTENANCE_ROLE}")
        for statement in (*TURN_POLICIES, *AUDIT_POLICIES):
            _exec(statement)
        # Keeps a pass that finds nothing cheap.
        _exec(f"CREATE INDEX turns_purge_idx ON {S}.turns (created_at, id) "
              "WHERE question_text IS NOT NULL OR answer_text IS NOT NULL")
        _maybe_fail("policies")
        # Temporary CREATE so carvis_maintenance can own a routine in carvis (doc 04, as carvis_provisioner in 0004).
        _exec(f"GRANT CREATE ON SCHEMA {S} TO {MAINTENANCE_ROLE}")

    with _as_maintenance():
        _exec(f"ALTER DEFAULT PRIVILEGES FOR ROLE {MAINTENANCE_ROLE} REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC")
        _exec(PURGE_EXPIRED)
        _close(f"FUNCTION {S}.{PURGE}")
        _exec(f"GRANT EXECUTE ON FUNCTION {S}.{PURGE} TO {APP_ROLE}")
    with as_owner(op.get_bind()):
        _exec(f"REVOKE CREATE ON SCHEMA {S} FROM {MAINTENANCE_ROLE}")
    _maybe_fail("function")

    _check_catalog(revision, "Catalog check failed")


# --- Downgrade ------------------------------------------------------------------------------------

def _present() -> list[str]:
    """What a downgrade would lose or keep too long, counted as the owner with forced row security lifted. The ALTER holds
    an ACCESS EXCLUSIVE lock to the end, so nothing can be added after the count."""
    counts = {"turns with text": f"SELECT count(*) FROM {S}.turns WHERE question_text IS NOT NULL OR answer_text IS NOT NULL",
              AUDIT: f"SELECT count(*) FROM {S}.{AUDIT}"}
    with as_owner(op.get_bind()):
        for table in ("turns", AUDIT):
            _exec(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
        present = [name for name, sql in counts.items() if _scalar(sql)]
        for table in ("turns", AUDIT):
            _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
    return present


def downgrade() -> None:
    present = _present()
    if present:
        raise RetentionMigrationError("Rows exist (" + ", ".join(present) + "); text would never be cleared, and an audit "
                                      "event is kept for its year. Fix forward instead.")
    with _as_maintenance():
        _exec(f"DROP FUNCTION {S}.{PURGE}")
        _exec(f"ALTER DEFAULT PRIVILEGES FOR ROLE {MAINTENANCE_ROLE} GRANT EXECUTE ON FUNCTIONS TO PUBLIC")
    _maybe_fail("downgrade_function")
    with as_owner(op.get_bind()):
        _exec(f"DROP INDEX {S}.turns_purge_idx")
        for name in ("turns_purge_read", "turns_purge_clear"):
            _exec(f"DROP POLICY {name} ON {S}.turns")
        _exec(f"DROP TABLE {S}.{AUDIT}")
        for signature in OWNED:
            _exec(f"DROP FUNCTION {S}.{signature}")
        # A table-level REVOKE also removes the column privileges.
        _exec(f"REVOKE ALL ON {S}.turns FROM {MAINTENANCE_ROLE}")
        _exec(f"REVOKE ALL ON FUNCTION {S}.uuid_v7() FROM {MAINTENANCE_ROLE}")
        _exec(f"REVOKE USAGE ON SCHEMA {S} FROM {MAINTENANCE_ROLE}")
    _exec(f"DROP ROLE {MAINTENANCE_ROLE}")
    _maybe_fail("downgrade_tables")
    _check_catalog(down_revision, "Catalog check failed")
