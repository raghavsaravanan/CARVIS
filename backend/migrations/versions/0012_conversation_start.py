"""``resolve_call``, its role, and the Idempotency-Key operation of ``POST /v1/conversations`` (M2 B5b).

Specification: the B5 design note (section 4.2), ``docs/architecture/04-identity-tenancy-rls.md`` ("Webhook path and
``resolve_call``"), ADR-0003 and ADR-0005. No table, column or row changes.

1. **The operation.** ``create_conversation`` is appended to ``idempotency_keys_operation`` as 0009 does it: the current
   list is read, an unknown shape is refused, and only this value is added or, on the way down, removed.
2. **The resolver.** A webhook knows a Vapi call ID and no user. ``carvis.resolve_call`` turns the ID of an open, bound
   call into its row's IDs, and every other input into the same empty result. It is ``SECURITY DEFINER``, owned by
   ``carvis_resolver``: a role that may read five columns of ``calls`` and three of ``conversations``, through policies
   that show it only bound calls and open conversations. It returns nothing once a user or a workspace is set, so no
   ``/v1`` request can learn of another tenant's call. Until B5c no call can be bound, so it returns nothing at all.

The upgrade refuses unless the catalog is exactly its predecessor's, and never adopts an existing ``carvis_resolver``.
The downgrade refuses while a ``create_conversation`` key exists. Test hook: forced failures are honored only when
``CARVIS_ENV`` is ``local``.

Revision ID: 0012_conversation_start
Revises: 0011_knowledge
Create Date: 2026-12-13
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from alembic import op
from sqlalchemy import text

from db.catalog import OPERATION_CHECK, operation_check_definition, operation_check_values
from db.roles import (APP_ROLE, ISSUER_ROLES, MARKER_0012, METADATA_SCHEMA, RESOLVER_ROLE, SCHEMA, as_owner, as_role)

revision = "0012_conversation_start"
down_revision = "0011_knowledge"
branch_labels = None
depends_on = None

S = SCHEMA
KEYS = "idempotency_keys"
OPERATION = "create_conversation"
FUNCTION = "resolve_call(pg_catalog.text)"
FAIL_STEPS = ("role", "operations", "policies", "function", "temporary_grant", "downgrade_operations",
              "downgrade_function")

GRANTS = {"calls": ("id", "workspace_id", "conversation_id", "generation", "vapi_call_id"),
          "conversations": ("id", "workspace_id", "user_id")}
POLICIES = {
    "calls": f"CREATE POLICY calls_resolver_read ON {S}.calls FOR SELECT TO {RESOLVER_ROLE} "
             "USING (status IN ('bound', 'active') AND vapi_call_id IS NOT NULL)",
    "conversations": f"CREATE POLICY conversations_resolver_read ON {S}.conversations FOR SELECT TO {RESOLVER_ROLE} "
                     "USING (ended_at IS NULL)",
}
RESOLVE_CALL = f"""
CREATE FUNCTION {S}.resolve_call(p_vapi_call_id pg_catalog.text)
RETURNS TABLE (call_id pg_catalog.uuid, workspace_id pg_catalog.uuid, user_id pg_catalog.uuid, generation pg_catalog.int4)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
  SELECT k.id, k.workspace_id, c.user_id, k.generation
  FROM {S}.calls AS k
  JOIN {S}.conversations AS c ON c.id = k.conversation_id AND c.workspace_id = k.workspace_id
  WHERE k.vapi_call_id = p_vapi_call_id AND pg_catalog.length(p_vapi_call_id) BETWEEN 1 AND 128
    -- Only before a tenant exists: inside a user's or a workspace's context nobody resolves anything.
    AND COALESCE(pg_catalog.current_setting('app.user_id', true), '') = ''
    AND COALESCE(pg_catalog.current_setting('app.workspace_ids', true), '') = ''
$fn$"""


class ConversationStartMigrationError(RuntimeError):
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
        raise ConversationStartMigrationError(f"forced failure at {step} (test hook)")


@contextmanager
def _as_resolver() -> Iterator[None]:
    """Run as ``carvis_resolver`` through a temporary ``INHERIT FALSE, SET TRUE`` membership (doc 04; as 0004, 0010)."""
    superuser = _scalar("SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = current_user")
    if not superuser:
        _exec(f"GRANT {RESOLVER_ROLE} TO {_me()} WITH INHERIT FALSE, SET TRUE")
    with as_role(op.get_bind(), RESOLVER_ROLE):
        yield
    _maybe_fail("temporary_grant")
    # Revoked only after success; on failure the transaction rollback removes the grant too.
    if not superuser:
        _exec(f"REVOKE {RESOLVER_ROLE} FROM {_me()} GRANTED BY {_me()}")


def _check_catalog(target: str, message: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise ConversationStartMigrationError(f"{message}: " + ", ".join(found))


# --- The operation CHECK: append or remove one value, never rewrite the list ---------------------------

def _operations() -> list[str]:
    values = operation_check_values(operation_check_definition(op.get_bind()))
    if values is None:
        raise ConversationStartMigrationError(f"{OPERATION_CHECK} is missing or not the expected list of operations; "
                                              "stop and review it before migrating.")
    return values


def _set_operations(values: list[str]) -> None:
    # The values matched the canonical shape (lowercase letters, digits and underscores only), so quoting is exact.
    allowed = ", ".join(f"'{value}'" for value in values)
    _exec(f"ALTER TABLE {S}.{KEYS} DROP CONSTRAINT {OPERATION_CHECK}")
    _exec(f"ALTER TABLE {S}.{KEYS} ADD CONSTRAINT {OPERATION_CHECK} CHECK (operation IN ({allowed}))")


# --- Upgrade --------------------------------------------------------------------------------------

def _preflight() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise ConversationStartMigrationError(f"Revision {down_revision} must be the current revision.")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_roles WHERE rolname = :r", r=RESOLVER_ROLE):
        raise ConversationStartMigrationError(f"Role {RESOLVER_ROLE} already exists; refusing to adopt it.")
    # Also refuses a resolve_call of any signature and a policy under a new name.
    _check_catalog(down_revision, f"The catalog is not that of {down_revision}; stop and review it before migrating")
    if OPERATION in _operations():
        raise ConversationStartMigrationError(f"{OPERATION_CHECK} already allows {OPERATION}; refusing to adopt it.")


def upgrade() -> None:
    _preflight()
    # As 0003: a login-level createrole_self_grant must not add a SET or INHERIT membership.
    _exec("SET LOCAL createrole_self_grant = ''")
    _exec(f"CREATE ROLE {RESOLVER_ROLE} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS")
    _exec(f"COMMENT ON ROLE {RESOLVER_ROLE} IS '{MARKER_0012}'")
    _maybe_fail("role")

    with as_owner(op.get_bind()):
        _set_operations([*_operations(), OPERATION])
        _maybe_fail("operations")
        _exec(f"GRANT USAGE ON SCHEMA {S} TO {RESOLVER_ROLE}")
        for table, columns in GRANTS.items():
            _exec(f"GRANT SELECT ({', '.join(columns)}) ON {S}.{table} TO {RESOLVER_ROLE}")
            _exec(POLICIES[table])
        _maybe_fail("policies")
        # Temporary CREATE so carvis_resolver can own a routine in carvis (doc 04, as carvis_provisioner in 0004).
        _exec(f"GRANT CREATE ON SCHEMA {S} TO {RESOLVER_ROLE}")

    with _as_resolver():
        _exec(f"ALTER DEFAULT PRIVILEGES FOR ROLE {RESOLVER_ROLE} REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC")
        _exec(RESOLVE_CALL)
        issuers = [row[0] for row in op.get_bind().execute(
            text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"),
            {"r": list(ISSUER_ROLES)})]
        for grantee in ("PUBLIC", *issuers):
            _exec(f"REVOKE ALL ON FUNCTION {S}.{FUNCTION} FROM {grantee}")
        _exec(f"GRANT EXECUTE ON FUNCTION {S}.{FUNCTION} TO {APP_ROLE}")
    with as_owner(op.get_bind()):
        _exec(f"REVOKE CREATE ON SCHEMA {S} FROM {RESOLVER_ROLE}")
    _maybe_fail("function")

    _check_catalog(revision, "Catalog check failed")


# --- Downgrade ------------------------------------------------------------------------------------

def downgrade() -> None:
    with as_owner(op.get_bind()):
        # Counted with forced RLS lifted for this transaction. The ALTER holds an ACCESS EXCLUSIVE lock to the end, so no
        # key can be added after the count.
        _exec(f"ALTER TABLE {S}.{KEYS} NO FORCE ROW LEVEL SECURITY")
        present = _scalar(f"SELECT count(*) FROM {S}.{KEYS} WHERE operation = '{OPERATION}'")
        _exec(f"ALTER TABLE {S}.{KEYS} FORCE ROW LEVEL SECURITY")
    if present:
        raise ConversationStartMigrationError(f"{KEYS} contains {OPERATION} rows; refusing to drop them (doc 08: no "
                                              "data-destroying DDL without a preflight and a verified backup).")
    remaining = _operations()
    if OPERATION not in remaining:
        raise ConversationStartMigrationError(f"{OPERATION_CHECK} does not allow {OPERATION}; stop and review it.")
    remaining.remove(OPERATION)
    with as_owner(op.get_bind()):
        _set_operations(remaining)
    _maybe_fail("downgrade_operations")
    with _as_resolver():
        _exec(f"DROP FUNCTION {S}.{FUNCTION}")
        _exec(f"ALTER DEFAULT PRIVILEGES FOR ROLE {RESOLVER_ROLE} GRANT EXECUTE ON FUNCTIONS TO PUBLIC")
    with as_owner(op.get_bind()):
        for table in GRANTS:
            _exec(f"DROP POLICY {table}_resolver_read ON {S}.{table}")
            # A table-level REVOKE also removes the column privileges.
            _exec(f"REVOKE ALL ON {S}.{table} FROM {RESOLVER_ROLE}")
        _exec(f"REVOKE USAGE ON SCHEMA {S} FROM {RESOLVER_ROLE}")
    _exec(f"DROP ROLE {RESOLVER_ROLE}")
    _maybe_fail("downgrade_function")
    _check_catalog(down_revision, "Catalog check failed")
