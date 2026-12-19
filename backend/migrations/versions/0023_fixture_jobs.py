"""The loader's access to a fixture shop's job data (M4-8c, ADR-0012 "Synthetic shops").

Specification: ADR-0012 ("Synthetic shops": a fixture shop's first fictional vehicles and work orders come only from
``carvis_loader``), ``docs/architecture/04-identity-tenancy-rls.md`` and ``backend/brain/entries.py`` (command ``jobs``).

Before this revision ``carvis_loader`` holds nothing on the five job tables. It gets, on ``vehicles``,
``vehicle_snapshots``, ``work_orders``, ``observations`` and ``work_order_events``, a read policy and an insert policy
whose rows must be in a **fixture shop** (synthetic and not a demonstration shop, as 0022's loader policies), and the
column grants that the loaded rows need:

1. **Vehicles.** INSERT of the identity and variant columns; SELECT of the row, because ``vehicle_snapshots_confirm``
   (0005) reads the whole vehicle ``FOR SHARE`` as the inserting role. Locking a row needs an UPDATE grant and an UPDATE
   policy, so the loader gets UPDATE of ``version`` with ``vehicles_loader_lock``, whose ``WITH CHECK (false)`` admits no
   update at all: it can lock a fixture vehicle and change none.
2. **Snapshots** go through ``vehicle_snapshots_confirm`` as for everybody: the loader supplies the vehicle and its
   version, and the trigger sets every other column (its ID too) from the vehicle and ``app.user_id``. The loader reads
   back only the key columns and the time.
3. **Work orders** are inserted whole, so a fixture shop has its history (completed jobs with their summaries). 0021's
   ``work_orders_guard`` stays as it is: at INSERT it refuses a personal workspace and an archived vehicle, and the shape
   constraint keeps status, snapshot and times together. What only a loader can supply, because ``carvis_app`` has no
   grant on those columns, its insert policy checks: a snapshot is one of that vehicle, and ``created_at``,
   ``started_at`` and ``completed_at`` follow each other and are not in the future. ``work_orders_assignee`` (0021) still
   requires the assignee to be an active member.
4. **Observations and events** are inserted with their times and people; events stay append-only (0021).
5. ``carvis.uuid_v7()``: the loader may execute it, because a snapshot's ID is its default and the trigger's value.

6. **The guard trigger** ``loader_fixture_only`` (``BEFORE INSERT``, one row at a time) on each of the five tables. Row
   triggers run in name order and all of them before the insert policy's ``WITH CHECK``, so without it a loader row
   for a real or demonstration shop would meet 0021's ``work_orders_assignee`` first: a definer that reads memberships
   through ``app.workspace_ids``, which the loader sets itself, and whose answer (refused by the policy, or refused as
   an inactive assignee) would tell it who belongs to that shop. The guard's name sorts before every other trigger on
   these tables; when ``current_user`` is ``carvis_loader`` (only reached by ``SET ROLE``, doc 04) it refuses with
   42501 unless the row's shop, for a snapshot its vehicle's, is a fixture shop that the loader sees (synthetic, a
   shop, not a demonstration shop). For every other role it does nothing. It covers the tables whose triggers are safe
   today too (the invoker triggers read as the loader, and ``observations`` and ``work_order_events`` have none at
   INSERT), so that a later trigger cannot reopen this.

Nothing else changes: no table, and no existing function or trigger. The downgrade drops the guard, revokes the grants
and drops the policies; the loaded rows stay, and only the loader loses its access to them. Test hook: forced failures
are honored only when ``CARVIS_ENV`` is ``local``.

Revision ID: 0023_fixture_jobs
Revises: 0022_shops_invitations
Create Date: 2026-12-19
"""

from __future__ import annotations

import os

from alembic import op
from sqlalchemy import text

from db.roles import ISSUER_ROLES, LOADER_ROLE, METADATA_SCHEMA, SCHEMA, as_owner

revision = "0023_fixture_jobs"
down_revision = "0022_shops_invitations"
branch_labels = None
depends_on = None

S = SCHEMA
FAIL_STEPS = ("policies", "downgrade")
TABLES = ("vehicles", "vehicle_snapshots", "work_orders", "observations", "work_order_events")
_FIXTURE = (f"EXISTS (SELECT 1 FROM {S}.workspaces AS p WHERE p.id = {{table}}.workspace_id AND p.synthetic "
            "AND NOT p.demonstration)")


def fixture(table: str) -> str:
    """As 0022: the row's workspace is a fixture shop (the loader sees no other workspace either)."""
    return _FIXTURE.format(table=table)


_WORK_ORDER = (f"{fixture('work_orders')} AND (vehicle_snapshot_id IS NULL OR EXISTS (SELECT 1 FROM "
               f"{S}.vehicle_snapshots AS s WHERE s.id = work_orders.vehicle_snapshot_id "
               "AND s.vehicle_id = work_orders.vehicle_id)) "
               "AND created_at <= COALESCE(started_at, created_at) "
               "AND COALESCE(started_at, created_at) <= COALESCE(completed_at, started_at, created_at) "
               "AND COALESCE(completed_at, started_at, created_at) <= now()")

GRANTS = {
    "vehicles": "SELECT, INSERT (id, workspace_id, year, make, model, trim, engine, transmission, drivetrain, "
                "not_applicable), UPDATE (version)",
    "vehicle_snapshots": "SELECT (id, workspace_id, vehicle_id, confirmed_at), INSERT (vehicle_id, vehicle_version)",
    "work_orders": "SELECT ({c}), INSERT ({c})".format(c="id, workspace_id, vehicle_id, vehicle_snapshot_id, title, "
                                                         "reference, assignee_user_id, status, created_by, created_at, "
                                                         "started_at, completed_at, completed_by, completion_summary"),
    "observations": "SELECT ({c}), INSERT ({c})".format(c="id, workspace_id, work_order_id, author_user_id, text, "
                                                          "created_at, acknowledged_by, acknowledged_at"),
    "work_order_events": "SELECT ({c}), INSERT ({c})".format(c="id, workspace_id, work_order_id, kind, actor_user_id, at, "
                                                               "observation_id"),
}

POLICIES = {
    **{(table, f"{table}_loader_read"): f"FOR SELECT TO {LOADER_ROLE} USING ({fixture(table)})" for table in TABLES},
    **{(table, f"{table}_loader_insert"): f"FOR INSERT TO {LOADER_ROLE} WITH CHECK ({fixture(table)})"
       for table in TABLES if table != "work_orders"},
    ("work_orders", "work_orders_loader_insert"): f"FOR INSERT TO {LOADER_ROLE} WITH CHECK ({_WORK_ORDER})",
    # For vehicle_snapshots_confirm's FOR SHARE only: no update passes.
    ("vehicles", "vehicles_loader_lock"): f"FOR UPDATE TO {LOADER_ROLE} USING ({fixture('vehicles')}) WITH CHECK (false)",
}


# Before every other row trigger on the five tables (they fire in name order), and before the insert policy.
GUARD_NAME = "loader_fixture_only"
GUARD = f"""CREATE FUNCTION {S}.{GUARD_NAME}() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE v_workspace uuid;
BEGIN
  IF current_user <> '{LOADER_ROLE}' THEN
    RETURN NEW;
  END IF;
  -- Read as the loader, which sees fixture shops and their vehicles only. A snapshot's workspace is set later, by
  -- vehicle_snapshots_confirm, from its vehicle.
  IF TG_TABLE_NAME = 'vehicle_snapshots' THEN
    SELECT v.workspace_id INTO v_workspace FROM {S}.vehicles AS v WHERE v.id = NEW.vehicle_id;
  ELSE
    v_workspace := NEW.workspace_id;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM {S}.workspaces AS w WHERE w.id = v_workspace AND w.synthetic AND w.kind = 'shop'
                    AND NOT w.demonstration) THEN
    RAISE EXCEPTION USING ERRCODE = '42501', CONSTRAINT = '{GUARD_NAME}', MESSAGE = 'refused: not a fixture shop';
  END IF;
  RETURN NEW;
END
$fn$"""


class FixtureJobsMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().exec_driver_sql(sql)


def _close(statement: str) -> None:
    """As 0022: ``statement`` contains ``{grantee}``; applied to PUBLIC and each existing issuer role."""
    issuers = [row[0] for row in op.get_bind().execute(
        text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]
    for grantee in ("PUBLIC", *issuers):
        _exec(statement.format(grantee=grantee))


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise FixtureJobsMigrationError(f"forced failure at {step} (test hook)")


def _check_catalog(target: str, message: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise FixtureJobsMigrationError(f"{message}: " + ", ".join(found))


def upgrade() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise FixtureJobsMigrationError(f"Revision {down_revision} must be the current revision.")
    # Also refuses a grant to the loader or a policy of this revision that is already there.
    _check_catalog(down_revision, f"The catalog is not that of {down_revision}; stop and review it before migrating")
    with as_owner(op.get_bind()):
        for table, privileges in GRANTS.items():
            _exec(f"GRANT {privileges} ON {S}.{table} TO {LOADER_ROLE}")
        _exec(f"GRANT EXECUTE ON FUNCTION {S}.uuid_v7() TO {LOADER_ROLE}")
        for (table, name), rule in POLICIES.items():
            _exec(f"CREATE POLICY {name} ON {S}.{table} {rule}")
        _exec(GUARD)
        _close(f"REVOKE ALL ON FUNCTION {S}.{GUARD_NAME}() FROM {{grantee}}")
        for table in TABLES:
            _exec(f"CREATE TRIGGER {GUARD_NAME} BEFORE INSERT ON {S}.{table} FOR EACH ROW "
                  f"EXECUTE FUNCTION {S}.{GUARD_NAME}()")
        _maybe_fail("policies")
    _check_catalog(revision, "Catalog check failed")


def downgrade() -> None:
    with as_owner(op.get_bind()):
        for table in TABLES:
            _exec(f"DROP TRIGGER {GUARD_NAME} ON {S}.{table}")
        _exec(f"DROP FUNCTION {S}.{GUARD_NAME}()")
        for table, name in POLICIES:
            _exec(f"DROP POLICY {name} ON {S}.{table}")
        for table in GRANTS:
            _exec(f"REVOKE ALL ON {S}.{table} FROM {LOADER_ROLE}")  # its column privileges go with it
        _exec(f"REVOKE EXECUTE ON FUNCTION {S}.uuid_v7() FROM {LOADER_ROLE}")
        _maybe_fail("downgrade")
    _check_catalog(down_revision, "Catalog check failed")
