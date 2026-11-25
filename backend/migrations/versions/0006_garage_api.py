"""Garage API support: explicit restore of archived vehicles, and Idempotency-Key storage (M2 B3b).

Specification: ``docs/architecture/05-api-v1.md`` (vehicles, Idempotency-Key), ``03-data-model.md`` (vehicles),
the B3b design note; owner direction 2026-11-25 (explicit restoration preserving identity and history).

1. ``carvis.vehicles_guard()`` is replaced. An archived vehicle accepts exactly one update, the restore: clearing
   ``archived_at`` with every other column unchanged (the whole row is compared as JSON apart from ``archived_at``,
   ``version`` and ``updated_at``, so a column added later can never be edited through a restore). The restore
   increments ``version`` like every update, so any confirmation prepared before archiving is refused as stale.
   Every other update of an archived vehicle is still refused (``vehicles_archived_is_terminal``). Snapshots are
   untouched (immutable since 0005). ``vehicles_vin_decode_has_vin`` keeps a vehicle recorded as decoded from a VIN
   from losing that VIN, so no snapshot can claim decode provenance without one.
2. ``carvis.idempotency_keys``: one row per (workspace, user, operation, key), with the request fingerprint and, once
   the operation succeeded in the same transaction, its status and response. Forced RLS binds rows to the caller's
   user and workspaces; a completed row can never be updated again. ``carvis_app`` may read, insert the key columns
   and complete a row; nothing else.

Downgrade refuses while ``idempotency_keys`` has rows (counted as the owner with forced RLS lifted inside the
transaction), then restores the 0005 guard and drops the table. Test hook: as in 0004 and 0005.

Revision ID: 0006_garage_api
Revises: 0005_garage
Create Date: 2026-11-25
"""

from __future__ import annotations

import os

from alembic import op
from sqlalchemy import text

from db.roles import APP_ROLE, ISSUER_ROLES, METADATA_SCHEMA, SCHEMA, as_owner

revision = "0006_garage_api"
down_revision = "0005_garage"
branch_labels = None
depends_on = None

S = SCHEMA
TABLE = "idempotency_keys"
OPERATIONS = ("create_vehicle", "confirm_vehicle")
KEY_CHARACTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._:-"
FAIL_STEPS = ("guard", "table", "downgrade_drop")
WORKSPACES = "nullif(pg_catalog.current_setting('app.workspace_ids', true), '')::pg_catalog.uuid[]"
USER = "nullif(pg_catalog.current_setting('app.user_id', true), '')::pg_catalog.uuid"
OWN = f"workspace_id = ANY({WORKSPACES}) AND user_id = {USER}"


class GarageApiMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().execute(text(sql))


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise GarageApiMigrationError(f"forced failure at {step} (test hook)")


def _issuer_roles() -> list[str]:
    return [r[0] for r in op.get_bind().execute(
        text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]


def _revoke_public_and_issuers(statement: str) -> None:
    for grantee in ("PUBLIC", *_issuer_roles()):
        _exec(statement.format(grantee=grantee))


RESTORABLE_GUARD = f"""
CREATE OR REPLACE FUNCTION {S}.vehicles_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  IF OLD.archived_at IS NOT NULL THEN
    -- The only update an archived vehicle accepts is the restore: archived_at cleared, nothing else changed.
    IF NEW.archived_at IS NULL
       AND (pg_catalog.to_jsonb(NEW) - ARRAY['archived_at', 'version', 'updated_at']::pg_catalog.text[])
         = (pg_catalog.to_jsonb(OLD) - ARRAY['archived_at', 'version', 'updated_at']::pg_catalog.text[]) THEN
      NEW.version := OLD.version + 1;
      NEW.updated_at := pg_catalog.now();
      RETURN NEW;
    END IF;
    RAISE EXCEPTION USING ERRCODE = '55000', CONSTRAINT = 'vehicles_archived_is_terminal',
      MESSAGE = 'vehicle refused: an archived vehicle can only be restored';
  END IF;
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id
     OR NEW.source IS DISTINCT FROM OLD.source OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'vehicles_identity_immutable',
      MESSAGE = 'vehicle refused: identity columns are immutable';
  END IF;
  -- Every update, archiving included, is exactly one new version; the caller's values are ignored.
  NEW.version := OLD.version + 1;
  NEW.updated_at := pg_catalog.now();
  IF NEW.archived_at IS NOT NULL THEN
    NEW.archived_at := pg_catalog.now();
  END IF;
  RETURN NEW;
END
$fn$"""

TABLE_DDL = f"""
CREATE TABLE {S}.{TABLE} (
    workspace_id uuid NOT NULL REFERENCES {S}.workspaces (id) ON DELETE RESTRICT,
    user_id uuid NOT NULL REFERENCES {S}.users (id) ON DELETE RESTRICT,
    operation text NOT NULL CONSTRAINT idempotency_keys_operation
        CHECK (operation IN ({", ".join(f"'{o}'" for o in OPERATIONS)})),
    key text NOT NULL CONSTRAINT idempotency_keys_key_format CHECK (key ~ '^[{KEY_CHARACTERS}]{{1,128}}$'),
    fingerprint text NOT NULL CONSTRAINT idempotency_keys_fingerprint_format
        CHECK (fingerprint ~ '^[0123456789abcdef]{{64}}$'),
    status_code smallint NULL CONSTRAINT idempotency_keys_status CHECK (status_code BETWEEN 200 AND 299),
    response jsonb NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT idempotency_keys_completed CHECK ((status_code IS NULL) = (response IS NULL)),
    CONSTRAINT idempotency_keys_pkey PRIMARY KEY (workspace_id, user_id, operation, key))"""

POLICIES = [
    f"CREATE POLICY idempotency_keys_own_read ON {S}.{TABLE} FOR SELECT TO {APP_ROLE} USING ({OWN})",
    f"CREATE POLICY idempotency_keys_own_insert ON {S}.{TABLE} FOR INSERT TO {APP_ROLE} WITH CHECK ({OWN})",
    # A row is completed once; a completed row is never visible to UPDATE again.
    f"CREATE POLICY idempotency_keys_own_complete ON {S}.{TABLE} FOR UPDATE TO {APP_ROLE} "
    f"USING ({OWN} AND status_code IS NULL) WITH CHECK ({OWN})",
]

GRANTS = [
    f"GRANT SELECT ON {S}.{TABLE} TO {APP_ROLE}",
    f"GRANT INSERT (workspace_id, user_id, operation, key, fingerprint) ON {S}.{TABLE} TO {APP_ROLE}",
    f"GRANT UPDATE (status_code, response) ON {S}.{TABLE} TO {APP_ROLE}",
]


def _preflight() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise GarageApiMigrationError("Revision 0005_garage must be the current revision.")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
               "WHERE n.nspname = :s AND c.relname = :t", s=S, t=TABLE) or \
            _scalar("SELECT count(*) FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace "
                    "WHERE n.nspname = :s AND t.typname = :t", s=S, t=TABLE):
        raise GarageApiMigrationError(f"{S}.{TABLE} already exists; refusing to adopt it.")


def upgrade() -> None:
    _preflight()
    with as_owner(op.get_bind()):
        _exec(RESTORABLE_GUARD)
        # A vehicle recorded as coming from a VIN decode always keeps its VIN (snapshot provenance).
        _exec(f"ALTER TABLE {S}.vehicles ADD CONSTRAINT vehicles_vin_decode_has_vin "
              "CHECK (source <> 'vin_decode' OR vin IS NOT NULL)")
        _maybe_fail("guard")
        _exec(TABLE_DDL)
        _exec(f"CREATE INDEX idempotency_keys_user_idx ON {S}.{TABLE} (user_id, created_at)")
        _exec(f"ALTER TABLE {S}.{TABLE} ENABLE ROW LEVEL SECURITY")
        _exec(f"ALTER TABLE {S}.{TABLE} FORCE ROW LEVEL SECURITY")
        _revoke_public_and_issuers(f"REVOKE ALL ON TABLE {S}.{TABLE} FROM {{grantee}}")
        _revoke_public_and_issuers(f"REVOKE ALL ON TYPE {S}.{TABLE} FROM {{grantee}}")
        for statement in POLICIES + GRANTS:
            _exec(statement)
        _maybe_fail("table")
    _postconditions()


def _postconditions() -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"))
    if found:
        raise GarageApiMigrationError("Catalog check failed: " + ", ".join(found))


def downgrade() -> None:
    with as_owner(op.get_bind()):
        _exec(f"ALTER TABLE {S}.{TABLE} NO FORCE ROW LEVEL SECURITY")
        rows = _scalar(f"SELECT count(*) FROM {S}.{TABLE}")
        _exec(f"ALTER TABLE {S}.{TABLE} FORCE ROW LEVEL SECURITY")
    if rows:
        raise GarageApiMigrationError("idempotency_keys contains rows; refusing to drop them (doc 08).")
    with as_owner(op.get_bind()):
        _exec(_terminal_guard())
        _exec(f"ALTER TABLE {S}.vehicles DROP CONSTRAINT vehicles_vin_decode_has_vin")
        _maybe_fail("downgrade_drop")
        _exec(f"DROP TABLE {S}.{TABLE}")
    _postconditions()


def _terminal_guard() -> str:
    """The 0005 guard (archive terminal), loaded from that revision's file so the two can never diverge."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).with_name("0005_garage.py")
    spec = importlib.util.spec_from_file_location("carvis_migration_0005", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.VEHICLES_GUARD.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
