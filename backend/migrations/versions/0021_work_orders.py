"""Shop work orders (jobs), their activity log and observations (M4-8a, ADR-0012).

Specification: ADR-0012 ("Tables", "Database guarantees", "Who may do what", "Retention and deletion"),
``docs/architecture/03-data-model.md``, ``04-identity-tenancy-rls.md`` and ``05-api-v1.md``. Invitations, shop creation
and the ``demonstration`` marker are M4-8b; nothing of them is here.

1. **Tables.** ``work_orders``, ``work_order_events`` (append-only, no free text) and ``observations``, each with forced
   row-level security. Composite foreign keys keep a vehicle, a snapshot, an event and an observation in the work order's
   workspace; an event's observation belongs to its work order.
2. **``work_orders_guard``** (invoker, so the caller's row policies apply). At INSERT it refuses a personal workspace and
   an archived vehicle. At UPDATE it allows only the state machine (scheduled to in progress or cancelled, in progress to
   completed or cancelled, completed back to in progress); a snapshot is set only by the start, must be of the work
   order's vehicle and current (the vehicle locked ``FOR SHARE``, not archived, at the snapshot's version). It sets the
   start and completion times, ``completed_by`` from ``app.user_id``, clears the completion at a reopen, keeps a summary
   from changing once written (it may only be removed) and adds one to ``version`` on every update.
3. **``work_orders_assignee``** (``SECURITY DEFINER``, owned by ``carvis_account``, executable by nobody: only the trigger
   calls it). A new assignee must be an active member of the work order's shop. ``carvis_app`` cannot read other members'
   rows; ``carvis_account`` can, for the shops of the context (0019's policies), and is given nothing new.
4. **Roles** (ADR-0012, "Who may do what"). A manager is an ``owner`` or ``admin`` of the shop, read from the caller's own
   membership. ``carvis_app`` reads a work order assigned to the caller, or any in a shop the caller manages; inserts
   only as itself, and as a technician only one assigned to itself and scheduled; updates as a manager, or as the
   assignee keeping the assignment, cancelling only a job it created that never started. Column grants leave ``title``,
   ``reference``, the creator, the times and ``completed_by`` to nobody. Observations: read with their work order, sent
   only by the assignee of an in-progress one, acknowledged only by a manager, once (``observations_acknowledge`` sets the
   time). Events: inserted as the caller on a work order it can read; never updated or deleted.
5. **Purge** (0019's ``purge_account``, replaced): a due account's observation text and completion summaries become NULL
   and its assignments are removed, through ``carvis_maintenance`` policies whose ``WITH CHECK`` admits only that. Rows
   and events stay. The purge reads no text column.
6. **Idempotency.** ``create_work_order`` and ``create_observation`` are appended to ``idempotency_keys_operation``.

The downgrade refuses (fails closed) while a work order or a key of the two operations exists, then restores 0019's
purge and drops what this revision added. Test hook: forced failures are honored only when ``CARVIS_ENV`` is ``local``.

Revision ID: 0021_work_orders
Revises: 0020_profile_name
Create Date: 2026-12-19
"""

from __future__ import annotations

import importlib.util
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from alembic import op
from sqlalchemy import text

from db.catalog import OPERATION_CHECK, operation_check_definition, operation_check_values
from db.roles import (ACCOUNT_ROLE, APP_ROLE, ISSUER_ROLES, MAINTENANCE_ROLE, METADATA_SCHEMA, OWNER_ROLE, SCHEMA, as_owner,
                      as_role)

revision = "0021_work_orders"
down_revision = "0020_profile_name"
branch_labels = None
depends_on = None

S = SCHEMA
TABLES = ("work_orders", "observations", "work_order_events")  # in creation order
OPERATIONS = ("create_work_order", "create_observation")
FAIL_STEPS = ("tables", "policies", "functions", "purge", "temporary_grant", "downgrade_purge", "downgrade_tables")
USER = "NULLIF(pg_catalog.current_setting('app.user_id', true), '')::uuid"
WORKSPACES = "NULLIF(pg_catalog.current_setting('app.workspace_ids', true), '')::uuid[]"
TENANT = f"workspace_id = ANY ({WORKSPACES})"
STATUSES = ("scheduled", "in_progress", "completed", "cancelled")
EVENT_KINDS = ("created", "assigned", "started", "observation_sent", "observation_acknowledged", "completed",
               "reopened", "cancelled")


def _quoted(values) -> str:
    return ", ".join(f"'{value}'" for value in values)


def manager(table: str) -> str:
    """The caller is an owner or admin of the row's shop, read from its own membership (``memberships_self``)."""
    return (f"(EXISTS (SELECT 1 FROM {S}.memberships AS m WHERE m.workspace_id = {table}.workspace_id "
            f"AND m.user_id = {USER} AND m.role IN ('owner', 'admin')))")


def _work_order(table: str, condition: str = "") -> str:
    """The row's work order is visible to the caller (its own row policy applies inside), with ``condition``."""
    return (f"(EXISTS (SELECT 1 FROM {S}.work_orders AS w WHERE w.id = {table}.work_order_id "
            f"AND w.workspace_id = {table}.workspace_id{condition}))")


def due(user: str) -> str:
    """As 0019: the user is being deleted and the date is more than an hour past."""
    return (f"(EXISTS (SELECT 1 FROM {S}.users AS u WHERE u.id = {user} AND u.status = 'deleting' "
            "AND u.delete_after < (pg_catalog.now() - interval '1 hour')))")


TABLE_DDL = [
    f"""CREATE TABLE {S}.work_orders (
        id uuid PRIMARY KEY DEFAULT {S}.uuid_v7(),
        workspace_id uuid NOT NULL REFERENCES {S}.workspaces (id) ON DELETE RESTRICT,
        vehicle_id uuid NOT NULL,
        vehicle_snapshot_id uuid NULL,
        title text NOT NULL CONSTRAINT work_orders_title_value
            CHECK (char_length(title) BETWEEN 1 AND 120 AND title ~ '[^[:space:]]'),
        reference text NULL CONSTRAINT work_orders_reference_value
            CHECK (char_length(reference) BETWEEN 1 AND 40 AND reference ~ '[^[:space:]]'),
        assignee_user_id uuid NULL REFERENCES {S}.users (id) ON DELETE RESTRICT,
        status text NOT NULL DEFAULT 'scheduled' CONSTRAINT work_orders_status_value CHECK (status IN ({_quoted(STATUSES)})),
        created_by uuid NOT NULL REFERENCES {S}.users (id) ON DELETE RESTRICT,
        created_at timestamptz NOT NULL DEFAULT now(),
        started_at timestamptz NULL,
        completed_at timestamptz NULL,
        completed_by uuid NULL REFERENCES {S}.users (id) ON DELETE RESTRICT,
        completion_summary text NULL CONSTRAINT work_orders_summary_value
            CHECK (char_length(completion_summary) BETWEEN 1 AND 1000 AND completion_summary ~ '[^[:space:]]'),
        version integer NOT NULL DEFAULT 1 CONSTRAINT work_orders_version_positive CHECK (version >= 1),
        CONSTRAINT work_orders_vehicle_fk FOREIGN KEY (workspace_id, vehicle_id)
            REFERENCES {S}.vehicles (workspace_id, id) ON DELETE RESTRICT,
        CONSTRAINT work_orders_snapshot_fk FOREIGN KEY (workspace_id, vehicle_snapshot_id)
            REFERENCES {S}.vehicle_snapshots (workspace_id, id) ON DELETE RESTRICT,
        CONSTRAINT work_orders_workspace_id_id_key UNIQUE (workspace_id, id),
        CONSTRAINT work_orders_shape CHECK (
            (status <> 'scheduled' OR (vehicle_snapshot_id IS NULL AND started_at IS NULL))
            AND (status NOT IN ('in_progress', 'completed') OR (vehicle_snapshot_id IS NOT NULL AND started_at IS NOT NULL))
            AND ((status = 'completed') = (completed_at IS NOT NULL))
            AND ((completed_at IS NULL) = (completed_by IS NULL))
            AND (completion_summary IS NULL OR status = 'completed')))""",
    f"CREATE INDEX work_orders_workspace_idx ON {S}.work_orders (workspace_id, id)",
    f"CREATE INDEX work_orders_vehicle_idx ON {S}.work_orders (workspace_id, vehicle_id, status)",
    f"CREATE INDEX work_orders_assignee_idx ON {S}.work_orders (assignee_user_id)",
    f"CREATE INDEX work_orders_completed_by_idx ON {S}.work_orders (completed_by)",
    f"""CREATE TABLE {S}.observations (
        id uuid PRIMARY KEY DEFAULT {S}.uuid_v7(),
        workspace_id uuid NOT NULL,
        work_order_id uuid NOT NULL,
        author_user_id uuid NOT NULL REFERENCES {S}.users (id) ON DELETE RESTRICT,
        text text NULL CONSTRAINT observations_text_value
            CHECK (char_length(text) BETWEEN 1 AND 500 AND text ~ '[^[:space:]]'),
        created_at timestamptz NOT NULL DEFAULT now(),
        acknowledged_by uuid NULL REFERENCES {S}.users (id) ON DELETE RESTRICT,
        acknowledged_at timestamptz NULL,
        CONSTRAINT observations_work_order_fk FOREIGN KEY (workspace_id, work_order_id)
            REFERENCES {S}.work_orders (workspace_id, id) ON DELETE RESTRICT,
        CONSTRAINT observations_work_order_id_key UNIQUE (workspace_id, work_order_id, id),
        CONSTRAINT observations_acknowledged_shape CHECK ((acknowledged_by IS NULL) = (acknowledged_at IS NULL)))""",
    f"CREATE INDEX observations_author_idx ON {S}.observations (author_user_id)",
    f"""CREATE TABLE {S}.work_order_events (
        id uuid PRIMARY KEY DEFAULT {S}.uuid_v7(),
        workspace_id uuid NOT NULL,
        work_order_id uuid NOT NULL,
        kind text NOT NULL CONSTRAINT work_order_events_kind_value CHECK (kind IN ({_quoted(EVENT_KINDS)})),
        actor_user_id uuid NOT NULL REFERENCES {S}.users (id) ON DELETE RESTRICT,
        at timestamptz NOT NULL DEFAULT now(),
        observation_id uuid NULL,
        CONSTRAINT work_order_events_work_order_fk FOREIGN KEY (workspace_id, work_order_id)
            REFERENCES {S}.work_orders (workspace_id, id) ON DELETE RESTRICT,
        CONSTRAINT work_order_events_observation_fk FOREIGN KEY (workspace_id, work_order_id, observation_id)
            REFERENCES {S}.observations (workspace_id, work_order_id, id) ON DELETE RESTRICT,
        CONSTRAINT work_order_events_observation_shape
            CHECK ((observation_id IS NOT NULL) = (kind IN ('observation_sent', 'observation_acknowledged'))))""",
    f"CREATE INDEX work_order_events_work_order_idx ON {S}.work_order_events (workspace_id, work_order_id, at)",
]

_REFUSE = "RAISE EXCEPTION USING ERRCODE = '{code}', CONSTRAINT = '{name}', MESSAGE = 'work order refused: {why}';"

GUARD = f"""CREATE FUNCTION {S}.work_orders_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE v_kind text; v_archived timestamptz; v_vehicle uuid; v_version integer; v_current integer;
BEGIN
  IF TG_OP = 'INSERT' THEN
    -- Read as the inserting role: a workspace or vehicle it cannot see is left to the row policy and the keys.
    SELECT w.kind INTO v_kind FROM {S}.workspaces AS w WHERE w.id = NEW.workspace_id;
    IF v_kind = 'personal' THEN
      {_REFUSE.format(code="23514", name="work_orders_shop_only", why="a personal workspace has no work orders")}
    END IF;
    SELECT v.archived_at INTO v_archived FROM {S}.vehicles AS v
     WHERE v.id = NEW.vehicle_id AND v.workspace_id = NEW.workspace_id;
    IF v_archived IS NOT NULL THEN
      {_REFUSE.format(code="55000", name="work_orders_vehicle_active", why="the vehicle is archived")}
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
       (OLD.status = 'scheduled' AND NEW.status IN ('in_progress', 'cancelled'))
    OR (OLD.status = 'in_progress' AND NEW.status IN ('completed', 'cancelled'))
    OR (OLD.status = 'completed' AND NEW.status = 'in_progress')) THEN
    {_REFUSE.format(code="55000", name="work_orders_transition", why="this status change is not allowed")}
  END IF;
  IF NEW.vehicle_snapshot_id IS DISTINCT FROM OLD.vehicle_snapshot_id THEN
    IF NOT (OLD.status = 'scheduled' AND NEW.status = 'in_progress') THEN
      {_REFUSE.format(code="55000", name="work_orders_snapshot_fixed", why="the snapshot is set only by the start")}
    END IF;
    SELECT s.vehicle_id, s.vehicle_version INTO v_vehicle, v_version FROM {S}.vehicle_snapshots AS s
     WHERE s.id = NEW.vehicle_snapshot_id;
    IF v_vehicle IS DISTINCT FROM NEW.vehicle_id THEN
      {_REFUSE.format(code="23514", name="work_orders_snapshot_vehicle", why="not a snapshot of this vehicle")}
    END IF;
    -- As 0007's conversations_admit: a concurrent edit or archive waits for, or is seen by, the start.
    SELECT v.version, v.archived_at INTO v_current, v_archived FROM {S}.vehicles AS v WHERE v.id = NEW.vehicle_id
       FOR SHARE;
    IF v_archived IS NOT NULL THEN
      {_REFUSE.format(code="55000", name="work_orders_vehicle_active", why="the vehicle is archived")}
    END IF;
    IF v_current IS DISTINCT FROM v_version THEN
      {_REFUSE.format(code="55000", name="work_orders_snapshot_current", why="the vehicle changed since the snapshot")}
    END IF;
  END IF;
  IF OLD.status = 'scheduled' AND NEW.status = 'in_progress' THEN
    NEW.started_at := pg_catalog.now();
  END IF;
  IF NEW.status = 'completed' AND OLD.status <> 'completed' THEN
    NEW.completed_at := pg_catalog.now();
    NEW.completed_by := {USER};
  ELSIF OLD.status = 'completed' AND NEW.status <> 'completed' THEN
    NEW.completed_at := NULL;
    NEW.completed_by := NULL;
    NEW.completion_summary := NULL;
  ELSIF NEW.completion_summary IS NOT NULL AND NEW.completion_summary IS DISTINCT FROM OLD.completion_summary THEN
    {_REFUSE.format(code="55000", name="work_orders_summary_fixed", why="a summary is written only at completion")}
  END IF;
  NEW.version := OLD.version + 1;
  RETURN NEW;
END
$fn$"""

ASSIGNEE = f"""CREATE FUNCTION {S}.work_orders_assignee() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  IF NEW.assignee_user_id IS NULL OR (TG_OP = 'UPDATE' AND NEW.assignee_user_id IS NOT DISTINCT FROM OLD.assignee_user_id)
  THEN
    RETURN NEW;
  END IF;
  -- As carvis_account, which sees the members of the context's shops only (0019).
  IF NOT EXISTS (SELECT 1 FROM {S}.memberships AS m JOIN {S}.users AS u ON u.id = m.user_id
                  WHERE m.workspace_id = NEW.workspace_id AND m.user_id = NEW.assignee_user_id
                    AND u.status = 'active') THEN
    {_REFUSE.format(code="23514", name="work_orders_assignee_active", why="the assignee is not an active member")}
  END IF;
  RETURN NEW;
END
$fn$"""

ACKNOWLEDGE = f"""CREATE FUNCTION {S}.observations_acknowledge() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  IF OLD.acknowledged_by IS NULL AND NEW.acknowledged_by IS NOT NULL THEN
    NEW.acknowledged_at := pg_catalog.now();
  END IF;
  RETURN NEW;
END
$fn$"""

EVENTS_IMMUTABLE = f"""CREATE FUNCTION {S}.work_order_events_immutable() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  RAISE EXCEPTION USING ERRCODE = '55000', CONSTRAINT = 'work_order_events_immutable',
    MESSAGE = 'work order events are append-only';
END
$fn$"""

INVOKER_FUNCTIONS = {"work_orders_guard()": GUARD, "observations_acknowledge()": ACKNOWLEDGE,
                     "work_order_events_immutable()": EVENTS_IMMUTABLE}
DEFINER_FUNCTION = "work_orders_assignee()"

TRIGGERS = [
    f"CREATE TRIGGER work_orders_assignee BEFORE INSERT OR UPDATE OF assignee_user_id ON {S}.work_orders "
    f"FOR EACH ROW EXECUTE FUNCTION {S}.work_orders_assignee()",
    f"CREATE TRIGGER work_orders_guard BEFORE INSERT OR UPDATE ON {S}.work_orders "
    f"FOR EACH ROW EXECUTE FUNCTION {S}.work_orders_guard()",
    f"CREATE TRIGGER observations_acknowledge BEFORE UPDATE ON {S}.observations "
    f"FOR EACH ROW EXECUTE FUNCTION {S}.observations_acknowledge()",
    f"CREATE TRIGGER work_order_events_immutable BEFORE UPDATE OR DELETE ON {S}.work_order_events "
    f"FOR EACH ROW EXECUTE FUNCTION {S}.work_order_events_immutable()",
    f"CREATE TRIGGER work_order_events_no_truncate BEFORE TRUNCATE ON {S}.work_order_events "
    f"FOR EACH STATEMENT EXECUTE FUNCTION {S}.work_order_events_immutable()",
]

_SELF = f"(assignee_user_id = {USER})"
POLICIES = {
    # carvis_app: a technician reads what is assigned to it; a manager everything of its shop.
    ("work_orders", "work_orders_read"):
        f"FOR SELECT TO {APP_ROLE} USING ({TENANT} AND ({_SELF} OR {manager('work_orders')}))",
    ("work_orders", "work_orders_insert"):
        f"FOR INSERT TO {APP_ROLE} WITH CHECK ({TENANT} AND created_by = {USER} "
        f"AND ({manager('work_orders')} OR ({_SELF} AND status = 'scheduled')))",
    ("work_orders", "work_orders_manager_update"):
        f"FOR UPDATE TO {APP_ROLE} USING ({TENANT} AND {manager('work_orders')})",
    # The assignee keeps the assignment, and cancels only a job it created that never started.
    ("work_orders", "work_orders_assignee_update"):
        f"FOR UPDATE TO {APP_ROLE} USING ({TENANT} AND {_SELF}) "
        f"WITH CHECK ({_SELF} AND (status <> 'cancelled' OR (created_by = {USER} AND started_at IS NULL)))",
    ("observations", "observations_read"): f"FOR SELECT TO {APP_ROLE} USING {_work_order('observations')}",
    ("observations", "observations_insert"):
        f"FOR INSERT TO {APP_ROLE} WITH CHECK (author_user_id = {USER} AND text IS NOT NULL AND "
        f"{_work_order('observations', f' AND w.status = {chr(39)}in_progress{chr(39)} AND w.assignee_user_id = {USER}')})",
    ("observations", "observations_acknowledge"):
        f"FOR UPDATE TO {APP_ROLE} USING (acknowledged_by IS NULL AND {manager('observations')}) "
        f"WITH CHECK (acknowledged_by = {USER} AND {manager('observations')})",
    ("work_order_events", "work_order_events_insert"):
        f"FOR INSERT TO {APP_ROLE} WITH CHECK (actor_user_id = {USER} AND {_work_order('work_order_events')})",
    # carvis_maintenance: only what the purge of a due account removes (ADR-0012, "Retention and deletion").
    ("observations", "observations_account_purge_read"):
        f"FOR SELECT TO {MAINTENANCE_ROLE} USING ({due('observations.author_user_id')})",
    ("observations", "observations_account_purge_clear"):
        f"FOR UPDATE TO {MAINTENANCE_ROLE} USING ({due('observations.author_user_id')}) WITH CHECK (text IS NULL)",
    # PostgreSQL applies the SELECT policy to the new row of an UPDATE that reads rows (as 0019's users policy), and an
    # unassigned row may name nobody who is due: so unassigned rows stay readable, by their key columns only.
    ("work_orders", "work_orders_account_purge_read"):
        f"FOR SELECT TO {MAINTENANCE_ROLE} USING "
        f"({due('work_orders.completed_by')} OR {due('work_orders.assignee_user_id')} OR assignee_user_id IS NULL)",
    ("work_orders", "work_orders_account_purge_summary"):
        f"FOR UPDATE TO {MAINTENANCE_ROLE} USING ({due('work_orders.completed_by')}) "
        "WITH CHECK (completion_summary IS NULL)",
    ("work_orders", "work_orders_account_purge_unassign"):
        f"FOR UPDATE TO {MAINTENANCE_ROLE} USING ({due('work_orders.assignee_user_id')}) "
        "WITH CHECK (assignee_user_id IS NULL)",
}

GRANTS = {
    (APP_ROLE, "work_orders"): "SELECT, INSERT (workspace_id, vehicle_id, title, reference, assignee_user_id, created_by), "
                               "UPDATE (status, vehicle_snapshot_id, assignee_user_id, completion_summary)",
    (APP_ROLE, "observations"): "SELECT, INSERT (workspace_id, work_order_id, author_user_id, text), "
                                "UPDATE (acknowledged_by)",
    (APP_ROLE, "work_order_events"): "INSERT (workspace_id, work_order_id, kind, actor_user_id, observation_id)",
    (MAINTENANCE_ROLE, "work_orders"): "SELECT (completed_by, assignee_user_id), "
                                       "UPDATE (completion_summary, assignee_user_id)",
    (MAINTENANCE_ROLE, "observations"): "SELECT (author_user_id), UPDATE (text)",
}

# 0019's purge with three statements before the user row is emptied. No text column is read.
_CLEAR = f"""  UPDATE {S}.observations AS o SET text = NULL WHERE o.author_user_id = p_user;
  UPDATE {S}.work_orders AS w SET completion_summary = NULL WHERE w.completed_by = p_user;
  UPDATE {S}.work_orders AS w SET assignee_user_id = NULL WHERE w.assignee_user_id = p_user;
"""
_ANCHOR = f"  UPDATE {S}.users AS u SET status = 'deleted'"


def _purge_0019() -> str:
    """0019's ``purge_account`` text, loaded from that revision's file so the two can never diverge."""
    path = Path(__file__).with_name("0019_account_deletion.py")
    spec = importlib.util.spec_from_file_location("carvis_migration_0019", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PURGE_ACCOUNT.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


def purge(work_orders: bool) -> str:
    body = _purge_0019()
    if not work_orders:
        return body
    if body.count(_ANCHOR) != 1:
        raise WorkOrdersMigrationError("0019's purge_account is not the expected text; stop and review it.")
    return body.replace(_ANCHOR, _CLEAR + _ANCHOR, 1)


class WorkOrdersMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().exec_driver_sql(sql)


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise WorkOrdersMigrationError(f"forced failure at {step} (test hook)")


def _check_catalog(target: str, message: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise WorkOrdersMigrationError(f"{message}: " + ", ".join(found))


def _me() -> str:
    """The current role as a quoted name (as 0017 and 0019: never ``GRANT ... TO CURRENT_USER``)."""
    return op.get_bind().execute(text("SELECT pg_catalog.quote_ident(current_user)")).scalar_one()


def _issuers() -> list[str]:
    return [row[0] for row in op.get_bind().execute(
        text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]


def _close(statement: str) -> None:
    """``statement`` contains ``{grantee}``; applied to PUBLIC and each existing issuer role."""
    for grantee in ("PUBLIC", *_issuers()):
        _exec(statement.format(grantee=grantee))


@contextmanager
def _as_definer(role: str) -> Iterator[None]:
    """As 0019: run as a definer owner with CREATE on the schema, both for this transaction only."""
    with as_owner(op.get_bind()):
        _exec(f"GRANT CREATE ON SCHEMA {S} TO {role}")
    superuser = _scalar("SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = current_user")
    if not superuser:
        _exec(f"GRANT {role} TO {_me()} WITH INHERIT FALSE, SET TRUE")
    with as_role(op.get_bind(), role):
        yield
    _maybe_fail("temporary_grant")
    if not superuser:
        _exec(f"REVOKE {role} FROM {_me()} GRANTED BY {_me()}")
    with as_owner(op.get_bind()):
        _exec(f"REVOKE CREATE ON SCHEMA {S} FROM {role}")


# --- The operation CHECK: append or remove values, never rewrite the list (as 0009 and 0012) ----------------------

def _operations() -> list[str]:
    values = operation_check_values(operation_check_definition(op.get_bind()))
    if values is None:
        raise WorkOrdersMigrationError(f"{OPERATION_CHECK} is missing or not the expected list of operations; "
                                       "stop and review it before migrating.")
    return values


def _set_operations(values: list[str]) -> None:
    allowed = ", ".join(f"'{value}'" for value in values)
    _exec(f"ALTER TABLE {S}.idempotency_keys DROP CONSTRAINT {OPERATION_CHECK}")
    _exec(f"ALTER TABLE {S}.idempotency_keys ADD CONSTRAINT {OPERATION_CHECK} CHECK (operation IN ({allowed}))")


# --- Upgrade and downgrade --------------------------------------------------------------------------------------

def upgrade() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise WorkOrdersMigrationError(f"Revision {down_revision} must be the current revision.")
    # Also refuses a table, function, trigger, grant or policy of this revision that is already there (each is unexpected
    # at 0020), except a table, which the catalog does not name: checked here.
    _check_catalog(down_revision, f"The catalog is not that of {down_revision}; stop and review it before migrating")
    for name in TABLES:
        if _scalar("SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                   "WHERE n.nspname = :s AND c.relname = :n", s=S, n=name) or _scalar(
                "SELECT count(*) FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace "
                "WHERE n.nspname = :s AND t.typname = :n", s=S, n=name):
            raise WorkOrdersMigrationError(f"{S}.{name} already exists; refusing to adopt it.")
    if set(OPERATIONS) & set(_operations()):
        raise WorkOrdersMigrationError(f"{OPERATION_CHECK} already allows a work-order operation; refusing to adopt it.")

    with as_owner(op.get_bind()):
        for statement in TABLE_DDL:
            _exec(statement)
        for table in TABLES:
            _exec(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
            _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
            _close(f"REVOKE ALL ON TABLE {S}.{table} FROM {{grantee}}")
            _close(f"REVOKE ALL ON TYPE {S}.{table} FROM {{grantee}}")  # a row type's NULL ACL grants PUBLIC USAGE
        _set_operations([*_operations(), *OPERATIONS])
        _maybe_fail("tables")
        for (role, table), privileges in GRANTS.items():
            _exec(f"GRANT {privileges} ON {S}.{table} TO {role}")
        for (table, name), rule in POLICIES.items():
            _exec(f"CREATE POLICY {name} ON {S}.{table} {rule}")
        _maybe_fail("policies")
        for signature, body in INVOKER_FUNCTIONS.items():
            _exec(body)
            _close(f"REVOKE ALL ON FUNCTION {S}.{signature} FROM {{grantee}}")
    with _as_definer(ACCOUNT_ROLE):
        _exec(ASSIGNEE)
        _close(f"REVOKE ALL ON FUNCTION {S}.{DEFINER_FUNCTION} FROM {{grantee}}")
        _exec(f"GRANT EXECUTE ON FUNCTION {S}.{DEFINER_FUNCTION} TO {OWNER_ROLE}")  # for CREATE TRIGGER only (as 0016)
    with as_owner(op.get_bind()):
        for statement in TRIGGERS:
            _exec(statement)
    with _as_definer(ACCOUNT_ROLE):
        _exec(f"REVOKE EXECUTE ON FUNCTION {S}.{DEFINER_FUNCTION} FROM {OWNER_ROLE}")
    _maybe_fail("functions")
    with _as_definer(MAINTENANCE_ROLE):
        _exec(purge(work_orders=True))  # CREATE OR REPLACE keeps the owner and the ACL
    _maybe_fail("purge")
    _check_catalog(revision, "Catalog check failed")


def downgrade() -> None:
    with as_owner(op.get_bind()):
        # Counted with forced RLS lifted for this transaction; the ALTER holds an ACCESS EXCLUSIVE lock to the end.
        for table in ("work_orders", "idempotency_keys"):
            _exec(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
        rows = _scalar(f"SELECT count(*) FROM {S}.work_orders")
        keys = _scalar(f"SELECT count(*) FROM {S}.idempotency_keys WHERE operation IN ({_quoted(OPERATIONS)})")
        for table in ("work_orders", "idempotency_keys"):
            _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
    if rows or keys:
        raise WorkOrdersMigrationError("Work orders or their Idempotency-Key rows exist; refusing to drop them (doc 08: "
                                       "no data-destroying DDL without a preflight and a verified backup).")
    remaining = _operations()
    if not set(OPERATIONS) <= set(remaining):
        raise WorkOrdersMigrationError(f"{OPERATION_CHECK} does not allow the work-order operations; stop and review it.")
    with _as_definer(MAINTENANCE_ROLE):
        _exec(purge(work_orders=False))
    _maybe_fail("downgrade_purge")
    with as_owner(op.get_bind()):
        for table in reversed(TABLES):
            _exec(f"DROP TABLE {S}.{table}")  # its triggers, policies and grants go with it
        for signature in INVOKER_FUNCTIONS:
            _exec(f"DROP FUNCTION {S}.{signature}")
        _set_operations([value for value in remaining if value not in OPERATIONS])
    with _as_definer(ACCOUNT_ROLE):
        _exec(f"DROP FUNCTION {S}.{DEFINER_FUNCTION}")
    _maybe_fail("downgrade_tables")
    _check_catalog(down_revision, "Catalog check failed")
