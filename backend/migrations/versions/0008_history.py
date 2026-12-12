"""Evidence references and the history-list index, with forced RLS (M2 B6a).

Specification: the B6 design note (sections 1, 2.1, 2.4, 2.5 and 10), ``docs/architecture/03-data-model.md``
(``evidence_references``), ``02-target-architecture.md`` ("``turns`` and ``evidence_references`` are written in one
transaction"), ``07-brain.md`` (immutable answer records), ``12-m2-roadmap.md`` (the B6/B7a coupling: ``evidence_id``,
``state_version`` and a digest, no foreign key until B7a's evidence schema exists), ADR-0003.

B6a is non-serving for evidence: no runtime caller passes references to the store until B7e/B7f.

**Invariants enforced in the database, for every DML path and every role subject to RLS:**

- ``turns.created_xact`` (``xid8``) defaults to ``pg_current_xact_id()``, the top-level transaction that inserted the
  turn, even inside a SAVEPOINT. It is set by a column default, not a trigger, and no role is granted it, so a caller
  can never supply or change it (``turns`` has no UPDATE grant). Turns written before this revision keep NULL and can
  never receive a reference (fail closed). ``turns_admit`` is not replaced.
- ``evidence_references_admit`` refuses a reference unless a verified principal is set (42501), the turn is visible
  to the invoker under RLS and belongs to a conversation the principal owns (23503, before any foreign-key check, which
  bypasses RLS), and the reference is written by the transaction that inserted the turn: both
  ``turns.created_xact = pg_current_xact_id()`` and ``turns.created_at = now()`` (the transaction start time, set by
  ``turns_admit`` and ungranted). The pair stays unique across a logical restore, which restarts the transaction
  counter (55000 ``evidence_references_same_release``). It derives ``id``, ``workspace_id``, ``conversation_id``, the
  citation ``ordinal`` (``max + 1`` for the turn; only the turn's own transaction can insert, so this cannot race) and
  ``created_at``.
- No runtime role may update, delete or truncate a reference; with the same-release rule, no later insert can append
  one either.
- A reference is visible exactly when its turn is (``EXISTS`` on ``turns`` in the SELECT policy, evaluated with the
  invoker's own policies), so a later user-scoped policy on ``turns`` (N-8, B5) applies to references unchanged.

Refusals carry a constraint name and use SQLSTATE 42501, 23503 or 55000, never 23514 (which is reserved for the
``*_value`` CHECKs, invalid input).

Downgrade refuses (fails closed) while ``evidence_references`` has rows, counted as ``carvis_owner`` with forced RLS
lifted inside the transaction, as in 0007. Test hook: forced failures are honored only when ``CARVIS_ENV`` is
``local``.

Revision ID: 0008_history
Revises: 0007_conversations
Create Date: 2026-12-12
"""

from __future__ import annotations

import os

from alembic import op
from sqlalchemy import text

from db.roles import APP_ROLE, ISSUER_ROLES, METADATA_SCHEMA, SCHEMA, WORKER_ROLE, as_owner

revision = "0008_history"
down_revision = "0007_conversations"
branch_labels = None
depends_on = None

S = SCHEMA
TABLE = "evidence_references"
ROUTINE = "evidence_references_admit()"
LIST_INDEX = "conversations_workspace_user_id_idx"
# Relations whose presence means another package changed the schema in a way this revision did not plan for. The
# governing rule is the task-contract stop (design section 2.5); this check is a backstop only.
UNPLANNED_RELATIONS = ("evidence_records",)
FAIL_STEPS = ("tables", "triggers", "policies", "downgrade_drop")
WORKSPACES = "nullif(pg_catalog.current_setting('app.workspace_ids', true), '')::pg_catalog.uuid[]"
USER = "nullif(pg_catalog.current_setting('app.user_id', true), '')::pg_catalog.uuid"
TENANT = f"workspace_id = ANY({WORKSPACES})"
INSERT_COLUMNS = ("turn_id", "evidence_id", "state_version", "digest")
MAX_REFERENCES = 32
# Explicit character list, no bracket range (POSIX ranges can be collation dependent), as in 0006.
DIGEST_CHARACTERS = "0123456789abcdef"


class HistoryMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().execute(text(sql))


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise HistoryMigrationError(f"forced failure at {step} (test hook)")


def _issuer_roles() -> list[str]:
    return [r[0] for r in op.get_bind().execute(
        text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]


def _revoke_public_and_issuers(statement: str) -> None:
    """``statement`` contains ``{grantee}``; applied to PUBLIC and each existing issuer role."""
    for grantee in ("PUBLIC", *_issuer_roles()):
        _exec(statement.format(grantee=grantee))


# --- Preflight ----------------------------------------------------------------------------------

def _relation_exists(name: str) -> bool:
    # Catalog joins, not to_regclass: that needs USAGE on the schema, which the migration login lacks.
    return bool(_scalar("SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n "
                        "ON n.oid = c.relnamespace WHERE n.nspname = :s AND c.relname = :n", s=S, n=name))


def _preflight() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise HistoryMigrationError("Revision 0007_conversations must be the current revision.")
    for name in UNPLANNED_RELATIONS:
        if _relation_exists(name):
            raise HistoryMigrationError(f"{S}.{name} exists: the evidence schema has merged first; stop and review "
                                        "the B6/B7a foreign-key coupling before migrating.")
    for name in (TABLE, LIST_INDEX, f"{TABLE}_workspace_turn_idx"):
        if _relation_exists(name):
            raise HistoryMigrationError(f"{S}.{name} already exists; refusing to adopt it.")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n "
               "ON n.oid = t.typnamespace WHERE n.nspname = :s AND t.typname = :n", s=S, n=TABLE):
        raise HistoryMigrationError(f"A type named {S}.{TABLE} already exists; refusing to adopt it.")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n "
               "ON n.oid = p.pronamespace WHERE n.nspname = :s AND p.proname = :n", s=S, n=ROUTINE.split("(")[0]):
        raise HistoryMigrationError(f"{S}.{ROUTINE} already exists; refusing to adopt it.")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
               "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = :s "
               "AND c.relname = 'turns' AND a.attname = 'created_xact' AND NOT a.attisdropped", s=S):
        raise HistoryMigrationError(f"{S}.turns.created_xact already exists; refusing to adopt it.")


# --- Tables ---------------------------------------------------------------------------------------

TABLE_DDL = [
    # The release stamp. Two statements on purpose: SET DEFAULT changes no existing row, so turns written before this
    # revision keep NULL and can never receive a reference. No role is granted the column.
    f"ALTER TABLE {S}.turns ADD COLUMN created_xact pg_catalog.xid8 NULL",
    f"ALTER TABLE {S}.turns ALTER COLUMN created_xact SET DEFAULT pg_catalog.pg_current_xact_id()",
    f"""CREATE TABLE {S}.{TABLE} (
        id uuid PRIMARY KEY DEFAULT {S}.uuid_v7(),
        workspace_id uuid NOT NULL,
        conversation_id uuid NOT NULL,
        turn_id uuid NOT NULL,
        ordinal smallint NOT NULL CONSTRAINT {TABLE}_ordinal_value CHECK (ordinal BETWEEN 1 AND {MAX_REFERENCES}),
        -- No foreign key until B7a's evidence schema exists (roadmap: whichever of B6 and B7a merges second adds it).
        evidence_id uuid NOT NULL,
        state_version integer NOT NULL CONSTRAINT {TABLE}_state_version_value CHECK (state_version >= 0),
        digest text NOT NULL CONSTRAINT {TABLE}_digest_value CHECK (digest ~ '^[{DIGEST_CHARACTERS}]{{64}}$'),
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT {TABLE}_turn_fk FOREIGN KEY (workspace_id, conversation_id, turn_id)
            REFERENCES {S}.turns (workspace_id, conversation_id, id) ON DELETE RESTRICT,
        CONSTRAINT {TABLE}_turn_id_ordinal_key UNIQUE (turn_id, ordinal),
        CONSTRAINT {TABLE}_turn_id_evidence_id_key UNIQUE (turn_id, evidence_id))""",
    f"CREATE INDEX {TABLE}_workspace_turn_idx ON {S}.{TABLE} (workspace_id, turn_id, ordinal)",
    # The history list: the caller's conversations in the selected workspace, newest first by id.
    f"CREATE INDEX {LIST_INDEX} ON {S}.conversations (workspace_id, user_id, id DESC)",
]

# --- Trigger function -----------------------------------------------------------------------------

HEADER = "RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$"


def _refuse(code: str, name: str, message: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', CONSTRAINT = '{name}', MESSAGE = '{message}';"


EVIDENCE_REFERENCES_ADMIT = f"""
CREATE FUNCTION {S}.{ROUTINE} {HEADER}
DECLARE
  v_user pg_catalog.uuid;
  v_turn record;
BEGIN
  v_user := {USER};
  IF v_user IS NULL THEN
    {_refuse("42501", f"{TABLE}_principal", "reference refused: no verified principal")}
  END IF;
  -- The turn as the invoking role (RLS applies), with its conversation's owner: another tenant's or another user's
  -- turn is refused exactly like a missing one, before the foreign-key check (which would bypass RLS).
  SELECT t.workspace_id, t.conversation_id, t.created_xact, t.created_at, c.user_id INTO v_turn
    FROM {S}.turns AS t JOIN {S}.conversations AS c ON c.id = t.conversation_id AND c.workspace_id = t.workspace_id
    WHERE t.id = NEW.turn_id;
  IF NOT FOUND OR NOT COALESCE(v_turn.user_id = v_user, false) THEN
    {_refuse("23503", f"{TABLE}_turn_visible", "reference refused: turn not found")}
  END IF;
  -- Written with its turn: the turn's top-level transaction and its transaction start time, both derived and
  -- ungranted. Either alone is not unique for the life of the data (a logical restore restarts the counter).
  IF NOT COALESCE(v_turn.created_xact = pg_catalog.pg_current_xact_id() AND v_turn.created_at = pg_catalog.now(),
                  false) THEN
    {_refuse("55000", f"{TABLE}_same_release", "reference refused: references are written with their turn")}
  END IF;
  NEW.id := {S}.uuid_v7();
  NEW.workspace_id := v_turn.workspace_id;
  NEW.conversation_id := v_turn.conversation_id;
  NEW.ordinal := COALESCE((SELECT pg_catalog.max(e.ordinal) FROM {S}.{TABLE} AS e WHERE e.turn_id = NEW.turn_id), 0)
                 + 1;
  NEW.created_at := pg_catalog.now();
  RETURN NEW;
END
$fn$"""

TRIGGERS = [
    EVIDENCE_REFERENCES_ADMIT,
    f"CREATE TRIGGER {TABLE}_admit BEFORE INSERT ON {S}.{TABLE} FOR EACH ROW EXECUTE FUNCTION {S}.{ROUTINE}",
]

# A reference is visible exactly when its turn is: the subquery runs with the invoker's own policies on turns.
VISIBLE_TURN = (f"EXISTS (SELECT 1 FROM {S}.turns AS t WHERE t.id = {TABLE}.turn_id "
                f"AND t.workspace_id = {TABLE}.workspace_id)")
POLICIES = [
    f"CREATE POLICY {TABLE}_tenant_read ON {S}.{TABLE} FOR SELECT TO {APP_ROLE}, {WORKER_ROLE} "
    f"USING ({TENANT} AND {VISIBLE_TURN})",
    f"CREATE POLICY {TABLE}_tenant_insert ON {S}.{TABLE} FOR INSERT TO {APP_ROLE} WITH CHECK ({TENANT})",
]

GRANTS = [
    f"GRANT SELECT ON {S}.{TABLE} TO {APP_ROLE}, {WORKER_ROLE}",
    f"GRANT INSERT ({', '.join(INSERT_COLUMNS)}) ON {S}.{TABLE} TO {APP_ROLE}",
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
    _postconditions()


def _postconditions() -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"))
    if found:
        raise HistoryMigrationError("Catalog check failed: " + ", ".join(found))


def _rows_present() -> bool:
    """Whether evidence_references has rows, counted as carvis_owner with forced RLS lifted for this transaction."""
    with as_owner(op.get_bind()):
        _exec(f"ALTER TABLE {S}.{TABLE} NO FORCE ROW LEVEL SECURITY")
        present = bool(_scalar(f"SELECT count(*) FROM {S}.{TABLE}"))
        _exec(f"ALTER TABLE {S}.{TABLE} FORCE ROW LEVEL SECURITY")
    return present


def downgrade() -> None:
    if _rows_present():
        raise HistoryMigrationError(f"{TABLE} contains rows; refusing to drop it (doc 08: no data-destroying DDL "
                                    "without a preflight and a verified backup).")
    with as_owner(op.get_bind()):
        _exec(f"DROP TABLE {S}.{TABLE}")
        _maybe_fail("downgrade_drop")
        _exec(f"DROP FUNCTION {S}.{ROUTINE}")
        _exec(f"DROP INDEX {S}.{LIST_INDEX}")
        # The stamp holds only transaction IDs, which carry no information once their transactions have committed.
        _exec(f"ALTER TABLE {S}.turns ALTER COLUMN created_xact DROP DEFAULT")
        _exec(f"ALTER TABLE {S}.turns DROP COLUMN created_xact")
    _postconditions()
