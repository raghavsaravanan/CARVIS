"""The optional feedback comment, and the rest of the retention purge (M2 B8b).

Specification: the B8 design note (sections 5.1 and 6), ``docs/architecture/03-data-model.md``, ADR-0009 and D-4.

1. **feedback.comment.** At most 500 characters, written once by the report's author and never changed. ``carvis_worker``
   held the whole table (0009); it keeps the seven older columns, so it cannot read a comment.
2. **purge_expired()** also clears comments after 2112 hours and deletes stored webhook results after 336 hours and
   Idempotency-Key rows after 24 hours. Each of the four steps takes at most 1000 rows. One audit event holds the sum, and 0
   still means that nothing was due.
3. **Waiting.** Turns and comments lock their rows first, so a second server goes on to the next rows. ``carvis_maintenance``
   has no right to lock an event or a key. Two servers can then choose the same 1000 rows, and the second deletes none of them;
   it repeats the step while a due row exists.
4. ``idempotency_keys`` has no ID, and its key is the client's text, so the purge names a row by ``ctid``.

The downgrade refuses while a comment exists. Test hook: forced failures are honored only when ``CARVIS_ENV`` is ``local``.

Revision ID: 0017_feedback_comment
Revises: 0016_evidence_decisions
Create Date: 2026-12-14
"""

from __future__ import annotations

import importlib.util
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from alembic import op
from sqlalchemy import text

from db.roles import APP_ROLE, MAINTENANCE_ROLE, METADATA_SCHEMA, SCHEMA, WORKER_ROLE, as_owner, as_role

revision = "0017_feedback_comment"
down_revision = "0016_evidence_decisions"
branch_labels = None
depends_on = None

S = SCHEMA
FAIL_STEPS = ("column", "policies", "temporary_grant", "function", "downgrade_function", "downgrade_column")
WORKER_COLUMNS = "id, workspace_id, conversation_id, turn_id, user_id, kind, created_at"
COMMENT = ("comment text NULL CONSTRAINT feedback_comment_value "
           "CHECK (char_length(comment) BETWEEN 1 AND 500 AND comment ~ '[^[:space:]]')")
TEXT_DUE = "created_at < pg_catalog.now() - interval '2112 hours'"
EVENT_DUE = "received_at < pg_catalog.now() - interval '336 hours'"
KEY_DUE = "created_at < pg_catalog.now() - interval '24 hours'"

GRANTS = {"feedback": "SELECT (id, created_at), UPDATE (comment)", "webhook_events": "SELECT (id, received_at), DELETE",
          "idempotency_keys": "SELECT (ctid, created_at), DELETE"}
POLICIES = {
    ("feedback", "feedback_purge_read"): f"FOR SELECT TO {MAINTENANCE_ROLE} USING ({TEXT_DUE})",
    ("feedback", "feedback_purge_clear"): f"FOR UPDATE TO {MAINTENANCE_ROLE} USING ({TEXT_DUE} AND comment IS NOT NULL) "
                                          "WITH CHECK (comment IS NULL)",
    ("webhook_events", "webhook_events_purge_read"): f"FOR SELECT TO {MAINTENANCE_ROLE} USING ({EVENT_DUE})",
    ("webhook_events", "webhook_events_purge_delete"): f"FOR DELETE TO {MAINTENANCE_ROLE} USING ({EVENT_DUE})",
    ("idempotency_keys", "idempotency_keys_purge_read"): f"FOR SELECT TO {MAINTENANCE_ROLE} USING ({KEY_DUE})",
    ("idempotency_keys", "idempotency_keys_purge_delete"): f"FOR DELETE TO {MAINTENANCE_ROLE} USING ({KEY_DUE})",
}
INDEXES = {"feedback_purge_idx": "feedback (created_at) WHERE comment IS NOT NULL",
           "webhook_events_purge_idx": "webhook_events (received_at)",
           "idempotency_keys_purge_idx": "idempotency_keys (created_at)"}


def _me() -> str:
    """The current role as a quoted name, read at the moment of use.

    ``GRANT ... TO CURRENT_USER`` crashes the server process under Supabase's ``supautils`` (rehearsal on
    supabase/postgres 17.6.1.064, 2026-12-18), so grants and revokes name the role explicitly instead.
    """
    return op.get_bind().execute(text("SELECT pg_catalog.quote_ident(current_user)")).scalar_one()


def _clear(table: str, columns: str) -> str:
    """As in 0013: the row lock applies the UPDATE policy to the inner read, so a cleared row is neither counted nor
    locked."""
    return f"""WITH due AS MATERIALIZED (
    SELECT t.id FROM {S}.{table} AS t WHERE t.{TEXT_DUE}
    ORDER BY t.created_at, t.id LIMIT 1000 FOR NO KEY UPDATE)
  UPDATE {S}.{table} SET {columns} WHERE id IN (SELECT id FROM due);
  GET DIAGNOSTICS v_rows = ROW_COUNT;
  v_cleared := v_cleared + v_rows;"""


def _delete(table: str, row: str, due: str) -> str:
    """Each statement sees what the other server has committed, so the loop ends when nothing is due."""
    return f"""LOOP
    WITH due AS MATERIALIZED (
      SELECT t.{row} AS due_row FROM {S}.{table} AS t WHERE t.{due} ORDER BY t.{due.split()[0]} LIMIT 1000)
    DELETE FROM {S}.{table} WHERE {row} IN (SELECT due_row FROM due);
    GET DIAGNOSTICS v_rows = ROW_COUNT;
    v_cleared := v_cleared + v_rows;
    EXIT WHEN v_rows > 0 OR NOT EXISTS (SELECT 1 FROM {S}.{table} AS t WHERE t.{due});
  END LOOP;"""


PURGE_EXPIRED = f"""CREATE OR REPLACE FUNCTION {S}.purge_expired() RETURNS integer
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE v_cleared integer := 0; v_rows integer;
BEGIN
  {_clear("turns", "question_text = NULL, answer_text = NULL")}
  {_clear("feedback", "comment = NULL")}
  {_delete("webhook_events", "id", EVENT_DUE)}
  {_delete("idempotency_keys", "ctid", KEY_DUE)}
  INSERT INTO {S}.audit_events (action, row_count) VALUES ('retention_purge', v_cleared);
  RETURN v_cleared;
END
$fn$"""


class CommentMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _purge_0013() -> str:
    spec = importlib.util.spec_from_file_location("retention_0013", Path(__file__).with_name("0013_retention.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PURGE_EXPIRED.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().exec_driver_sql(sql)


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise CommentMigrationError(f"forced failure at {step} (test hook)")


def _check_catalog(target: str, message: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise CommentMigrationError(f"{message}: " + ", ".join(found))


@contextmanager
def _as_maintenance() -> Iterator[None]:
    """Run as ``carvis_maintenance`` with CREATE on the schema, both for this transaction only (doc 04; as 0013)."""
    with as_owner(op.get_bind()):
        _exec(f"GRANT CREATE ON SCHEMA {S} TO {MAINTENANCE_ROLE}")
    superuser = _scalar("SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = current_user")
    if not superuser:
        _exec(f"GRANT {MAINTENANCE_ROLE} TO {_me()} WITH INHERIT FALSE, SET TRUE")
    with as_role(op.get_bind(), MAINTENANCE_ROLE):
        yield
    _maybe_fail("temporary_grant")
    # Revoked only after success; on failure the transaction rollback removes both grants too.
    if not superuser:
        _exec(f"REVOKE {MAINTENANCE_ROLE} FROM {_me()} GRANTED BY {_me()}")
    with as_owner(op.get_bind()):
        _exec(f"REVOKE CREATE ON SCHEMA {S} FROM {MAINTENANCE_ROLE}")


def upgrade() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise CommentMigrationError(f"Revision {down_revision} must be the current revision.")
    # Also refuses a comment column or a policy of this revision that is already there.
    _check_catalog(down_revision, f"The catalog is not that of {down_revision}; stop and review it before migrating")
    with as_owner(op.get_bind()):
        _exec(f"ALTER TABLE {S}.feedback ADD COLUMN {COMMENT}")
        _exec(f"GRANT INSERT (comment) ON {S}.feedback TO {APP_ROLE}")
        _exec(f"REVOKE SELECT ON {S}.feedback FROM {WORKER_ROLE}")
        _exec(f"GRANT SELECT ({WORKER_COLUMNS}) ON {S}.feedback TO {WORKER_ROLE}")
        _maybe_fail("column")
        for table, privileges in GRANTS.items():
            _exec(f"GRANT {privileges} ON {S}.{table} TO {MAINTENANCE_ROLE}")
        for (table, name), rule in POLICIES.items():
            _exec(f"CREATE POLICY {name} ON {S}.{table} {rule}")
        for name, target in INDEXES.items():
            _exec(f"CREATE INDEX {name} ON {S}.{target}")
        _maybe_fail("policies")
    with _as_maintenance():
        _exec(PURGE_EXPIRED)  # keeps the owner and the ACL
    _maybe_fail("function")
    _check_catalog(revision, "Catalog check failed")


def downgrade() -> None:
    with as_owner(op.get_bind()):
        # Counted as the owner with forced row security lifted. The ALTER holds an ACCESS EXCLUSIVE lock to the end, so no
        # comment can be added after the count.
        _exec(f"ALTER TABLE {S}.feedback NO FORCE ROW LEVEL SECURITY")
        present = _scalar(f"SELECT count(*) FROM {S}.feedback WHERE comment IS NOT NULL")
        _exec(f"ALTER TABLE {S}.feedback FORCE ROW LEVEL SECURITY")
    if present:
        raise CommentMigrationError("feedback holds comments, which would be lost. Fix forward instead.")
    with _as_maintenance():
        _exec(_purge_0013())
    _maybe_fail("downgrade_function")
    with as_owner(op.get_bind()):
        for name in INDEXES:
            _exec(f"DROP INDEX {S}.{name}")
        for table, name in POLICIES:
            _exec(f"DROP POLICY {name} ON {S}.{table}")
        for table in GRANTS:
            _exec(f"REVOKE ALL ON {S}.{table} FROM {MAINTENANCE_ROLE}")  # the column privileges too
        _exec(f"REVOKE INSERT (comment) ON {S}.feedback FROM {APP_ROLE}")  # a dropped column would keep the grant
        _exec(f"ALTER TABLE {S}.feedback DROP COLUMN comment")
        _exec(f"REVOKE ALL ON {S}.feedback FROM {WORKER_ROLE}")
        _exec(f"GRANT SELECT ON {S}.feedback TO {WORKER_ROLE}")
        _maybe_fail("downgrade_column")
    _check_catalog(down_revision, "Catalog check failed")
