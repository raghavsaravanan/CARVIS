"""Feedback categories on answers, deletable by their author, with forced RLS (M2 B6b).

Specification: the B6b design note (sections 1 and 2), ``docs/architecture/03-data-model.md`` (``feedback``),
``04-identity-tenancy-rls.md`` ("Policy scope"), ``05-api-v1.md`` (feedback routes and the Idempotency-Key exception).

1. ``carvis.feedback``: one report per turn, one of three categories. There is no text column other than ``kind``: P13's
   optional comment is B8's, with the purge it depends on.
2. ``feedback_admit`` (BEFORE INSERT) refuses a report unless a verified principal is set (42501) and the turn is
   visible to the invoker under RLS and belongs to a conversation the principal owns (23503
   ``feedback_turn_visible``). It runs before the unique and foreign-key checks, which bypass RLS, so neither can
   reveal another user's turn or report. It derives every column except ``turn_id`` and ``kind``, and issues no DML.
3. ``carvis_app`` reads, inserts and deletes only its user's own reports; ``carvis_worker`` reads per workspace (the
   pilot report). No runtime role may update one.
4. Deleting a report also deletes its Idempotency-Key row (the one documented exception to the key rules). PostgreSQL
   has no column-level DELETE, so ``idempotency_keys_own_feedback_delete``, the table's only DELETE policy, is what
   keeps the garage operations' rows out of reach.
5. The ``idempotency_keys_operation`` CHECK is a closed list that another package may also have extended: this revision
   appends to the list it finds, and the downgrade removes only its own value. Either stops if the CHECK is not exactly
   the shape PostgreSQL renders for such a list.

Downgrade refuses (fails closed) while ``feedback`` has rows or a ``create_feedback`` key row exists, counted as
``carvis_owner`` with forced RLS lifted inside the transaction, as in 0007. Test hook: forced failures are honored only
when ``CARVIS_ENV`` is ``local``.

Revision ID: 0009_feedback
Revises: 0008_history
Create Date: 2026-12-12
"""

from __future__ import annotations

import os

from alembic import op
from sqlalchemy import text

from db.catalog import OPERATION_CHECK, operation_check_definition, operation_check_values
from db.roles import APP_ROLE, ISSUER_ROLES, METADATA_SCHEMA, SCHEMA, WORKER_ROLE, as_owner

revision = "0009_feedback"
down_revision = "0008_history"
branch_labels = None
depends_on = None

S = SCHEMA
TABLE = "feedback"
KEYS = "idempotency_keys"
ROUTINE = "feedback_admit()"
KEYS_DELETE_POLICY = f"{KEYS}_own_feedback_delete"
OPERATION = "create_feedback"
BASE_OPERATIONS = ("create_vehicle", "confirm_vehicle")
KINDS = ("incorrect", "unhelpful", "missing")
INSERT_COLUMNS = ("turn_id", "kind")
FAIL_STEPS = ("tables", "triggers", "policies", "operations", "downgrade_drop")
WORKSPACES = "nullif(pg_catalog.current_setting('app.workspace_ids', true), '')::pg_catalog.uuid[]"
USER = "nullif(pg_catalog.current_setting('app.user_id', true), '')::pg_catalog.uuid"
TENANT = f"workspace_id = ANY({WORKSPACES})"
OWN = f"{TENANT} AND user_id = {USER}"


class FeedbackMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().execute(text(sql))


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise FeedbackMigrationError(f"forced failure at {step} (test hook)")


def _issuer_roles() -> list[str]:
    return [r[0] for r in op.get_bind().execute(
        text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]


def _revoke_public_and_issuers(statement: str) -> None:
    """``statement`` contains ``{grantee}``; applied to PUBLIC and each existing issuer role."""
    for grantee in ("PUBLIC", *_issuer_roles()):
        _exec(statement.format(grantee=grantee))


# --- Preflight ----------------------------------------------------------------------------------

def _preflight() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise FeedbackMigrationError("Revision 0008_history must be the current revision.")
    # Catalog joins, not to_regclass: that needs USAGE on the schema, which the migration login lacks.
    for name in (TABLE, f"{TABLE}_workspace_created_idx"):
        if _scalar("SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n "
                   "ON n.oid = c.relnamespace WHERE n.nspname = :s AND c.relname = :n", s=S, n=name):
            raise FeedbackMigrationError(f"{S}.{name} already exists; refusing to adopt it.")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n "
               "ON n.oid = t.typnamespace WHERE n.nspname = :s AND t.typname = :n", s=S, n=TABLE):
        raise FeedbackMigrationError(f"A type named {S}.{TABLE} already exists; refusing to adopt it.")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n "
               "ON n.oid = p.pronamespace WHERE n.nspname = :s AND p.proname = :n", s=S, n=ROUTINE.split("(")[0]):
        raise FeedbackMigrationError(f"{S}.{ROUTINE} already exists; refusing to adopt it.")
    if OPERATION in _operations():
        raise FeedbackMigrationError(f"{OPERATION_CHECK} already allows {OPERATION}; refusing to adopt it.")


# --- The operation CHECK: append, never rewrite (design section 2.3) --------------------------------

def _operations() -> list[str]:
    """The values the CHECK allows, in order; stops unless it is the canonical list with B3b's operations."""
    definition = operation_check_definition(op.get_bind())
    values = operation_check_values(definition)
    if values is None:
        raise FeedbackMigrationError(f"{OPERATION_CHECK} is missing or not the expected list of operations; stop and "
                                     "review it before migrating.")
    missing = [name for name in BASE_OPERATIONS if name not in values]
    if missing:
        raise FeedbackMigrationError(f"{OPERATION_CHECK} lacks {', '.join(missing)}; stop and review it before "
                                     "migrating.")
    return values


def _set_operations(values: list[str]) -> None:
    # The values matched the canonical shape (lowercase letters, digits and underscores only), so quoting is exact.
    allowed = ", ".join(f"'{value}'" for value in values)
    _exec(f"ALTER TABLE {S}.{KEYS} DROP CONSTRAINT {OPERATION_CHECK}")
    _exec(f"ALTER TABLE {S}.{KEYS} ADD CONSTRAINT {OPERATION_CHECK} CHECK (operation IN ({allowed}))")


# --- Table, trigger, policies and grants --------------------------------------------------------------

TABLE_DDL = [
    f"""CREATE TABLE {S}.{TABLE} (
        id uuid PRIMARY KEY DEFAULT {S}.uuid_v7(),
        workspace_id uuid NOT NULL,
        conversation_id uuid NOT NULL,
        turn_id uuid NOT NULL,
        user_id uuid NOT NULL REFERENCES {S}.users (id) ON DELETE RESTRICT,
        kind text NOT NULL CONSTRAINT {TABLE}_kind_value CHECK (kind IN ({", ".join(f"'{k}'" for k in KINDS)})),
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT {TABLE}_turn_fk FOREIGN KEY (workspace_id, conversation_id, turn_id)
            REFERENCES {S}.turns (workspace_id, conversation_id, id) ON DELETE RESTRICT,
        CONSTRAINT {TABLE}_one_per_turn UNIQUE (turn_id))""",
    f"CREATE INDEX {TABLE}_workspace_created_idx ON {S}.{TABLE} (workspace_id, created_at)",
]

HEADER = "RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$"


def _refuse(code: str, name: str, message: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', CONSTRAINT = '{name}', MESSAGE = '{message}';"


FEEDBACK_ADMIT = f"""
CREATE FUNCTION {S}.{ROUTINE} {HEADER}
DECLARE
  v_user pg_catalog.uuid;
  v_turn record;
BEGIN
  v_user := {USER};
  IF v_user IS NULL THEN
    {_refuse("42501", f"{TABLE}_principal", "feedback refused: no verified principal")}
  END IF;
  -- The turn as the invoking role (RLS applies), with its conversation's owner: another tenant's or another user's
  -- turn is refused exactly like a missing one, before the unique and foreign-key checks (which bypass RLS).
  -- Everything read here is immutable, so no lock is needed.
  SELECT t.workspace_id, t.conversation_id, c.user_id INTO v_turn
    FROM {S}.turns AS t JOIN {S}.conversations AS c ON c.id = t.conversation_id AND c.workspace_id = t.workspace_id
    WHERE t.id = NEW.turn_id;
  IF NOT FOUND OR NOT COALESCE(v_turn.user_id = v_user, false) THEN
    {_refuse("23503", f"{TABLE}_turn_visible", "feedback refused: turn not found")}
  END IF;
  NEW.id := {S}.uuid_v7();
  NEW.workspace_id := v_turn.workspace_id;
  NEW.conversation_id := v_turn.conversation_id;
  NEW.user_id := v_user;
  NEW.created_at := pg_catalog.now();
  RETURN NEW;
END
$fn$"""

TRIGGERS = [
    FEEDBACK_ADMIT,
    f"CREATE TRIGGER {TABLE}_admit BEFORE INSERT ON {S}.{TABLE} FOR EACH ROW EXECUTE FUNCTION {S}.{ROUTINE}",
]

POLICIES = [
    f"CREATE POLICY {TABLE}_own_read ON {S}.{TABLE} FOR SELECT TO {APP_ROLE} USING ({OWN})",
    f"CREATE POLICY {TABLE}_own_insert ON {S}.{TABLE} FOR INSERT TO {APP_ROLE} WITH CHECK ({OWN})",
    f"CREATE POLICY {TABLE}_own_delete ON {S}.{TABLE} FOR DELETE TO {APP_ROLE} USING ({OWN})",
    f"CREATE POLICY {TABLE}_tenant_read ON {S}.{TABLE} FOR SELECT TO {WORKER_ROLE} USING ({TENANT})",
    f"CREATE POLICY {KEYS_DELETE_POLICY} ON {S}.{KEYS} FOR DELETE TO {APP_ROLE} "
    f"USING ({OWN} AND operation = '{OPERATION}')",
]

GRANTS = [
    f"GRANT SELECT, DELETE ON {S}.{TABLE} TO {APP_ROLE}",
    f"GRANT INSERT ({', '.join(INSERT_COLUMNS)}) ON {S}.{TABLE} TO {APP_ROLE}",
    f"GRANT SELECT ON {S}.{TABLE} TO {WORKER_ROLE}",
    f"GRANT DELETE ON {S}.{KEYS} TO {APP_ROLE}",
]


def upgrade() -> None:
    _preflight()
    with as_owner(op.get_bind()):
        for statement in TABLE_DDL:
            _exec(statement)
        _maybe_fail("tables")
        for statement in TRIGGERS:
            _exec(statement)
        _revoke_public_and_issuers(f"REVOKE ALL ON FUNCTION {S}.{ROUTINE} FROM {{grantee}}")
        _maybe_fail("triggers")
        _exec(f"ALTER TABLE {S}.{TABLE} ENABLE ROW LEVEL SECURITY")
        _exec(f"ALTER TABLE {S}.{TABLE} FORCE ROW LEVEL SECURITY")
        _revoke_public_and_issuers(f"REVOKE ALL ON TABLE {S}.{TABLE} FROM {{grantee}}")
        # A table's row type has a NULL ACL, which grants PUBLIC USAGE.
        _revoke_public_and_issuers(f"REVOKE ALL ON TYPE {S}.{TABLE} FROM {{grantee}}")
        for statement in POLICIES + GRANTS:
            _exec(statement)
        _maybe_fail("policies")
        _set_operations([*_operations(), OPERATION])
        _maybe_fail("operations")
    _postconditions()


def _postconditions() -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"))
    if found:
        raise FeedbackMigrationError("Catalog check failed: " + ", ".join(found))


def _rows_present(table: str, where: str = "true") -> bool:
    """Whether ``table`` has matching rows, counted as carvis_owner with forced RLS lifted for this transaction. The
    ALTER takes an ACCESS EXCLUSIVE lock that is held to the end, so no row can be added after the count."""
    with as_owner(op.get_bind()):
        _exec(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
        present = bool(_scalar(f"SELECT count(*) FROM {S}.{table} WHERE {where}"))
        _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
    return present


def downgrade() -> None:
    for table, where, what in ((TABLE, "true", f"{TABLE} contains rows"),
                               (KEYS, f"operation = '{OPERATION}'", f"{KEYS} contains {OPERATION} rows")):
        if _rows_present(table, where):
            raise FeedbackMigrationError(f"{what}; refusing to drop them (doc 08: no data-destroying DDL without a "
                                         "preflight and a verified backup).")
    remaining = _operations()
    if OPERATION not in remaining:
        raise FeedbackMigrationError(f"{OPERATION_CHECK} does not allow {OPERATION}; stop and review it.")
    remaining.remove(OPERATION)
    with as_owner(op.get_bind()):
        _exec(f"DROP POLICY {KEYS_DELETE_POLICY} ON {S}.{KEYS}")
        _exec(f"REVOKE DELETE ON {S}.{KEYS} FROM {APP_ROLE}")
        _set_operations(remaining)
        _maybe_fail("downgrade_drop")
        _exec(f"DROP TABLE {S}.{TABLE}")  # with its trigger, policies and grants
        _exec(f"DROP FUNCTION {S}.{ROUTINE}")
    _postconditions()
