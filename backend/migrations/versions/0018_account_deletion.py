"""Account deletion, restore, a shop's owners and the purge of a deleted account (M2 B8c).

Specification: the B8 design note, revision 3 (sections 2, 4, 5.2 to 5.5), the owner's conditions 7 to 9 of 2026-12-18,
``docs/architecture/03-data-model.md`` and ``04-identity-tenancy-rls.md`` ("Account lifecycle"), ADR-0009.

1. **users.delete_after,** set exactly while the status is ``deleting``.
2. **Role ``carvis_account``,** NOLOGIN, owns four ``SECURITY DEFINER`` functions that ``carvis_app`` may execute. None takes
   the acting user as an argument: each reads ``app.user_id`` and refuses without one.
   - ``request_account_deletion()``: the account lock, the caller's memberships read again, the shop locks in ID order,
     then rule 1 (the only active owner of a shop with another active member is refused, SQLSTATE ``CV001``), and
     ``deleting`` with a date 720 hours ahead. A repeated request returns the first date.
   - ``restore_account()``: the same locks; only while ``delete_after`` is in the future (else ``CV002``); then rule 3:
     in each shop where the returning user's membership is read again under the shop's lock and no other active owner
     exists, the returning user becomes an owner (owner's condition 7).
   - ``name_shop_owner(workspace, user)``: an active owner makes an active member an owner. Nobody's role falls.
   - ``shop_members(workspace, after, rows)``: the active members of a shop, for its active owners only.
   Its rights hold even if a body is wrong: its own ``users`` row and those of its shops' members; its own memberships
   and its shops'; a role may change only **to** ``owner``. No INSERT, no DELETE.
3. **Trigger ``memberships_active_owner``** (AFTER INSERT on memberships, shops only, as the inserting role): the account
   lock of the new member, then the shop lock; refused unless the new member is active and the shop then has an active
   owner. ``carvis_loader`` may read the ID and status of the members of synthetic shops for it.
4. **``carvis_maintenance``** gets three functions for ``carvis_app``: ``account_due(after)``, ``purge_account(user)`` and
   ``forget_identities()``. "Due" (status ``deleting`` and the date more than an hour past) is in every policy it uses, so
   no body can delete a row of an active or deleting user, or of a shop. It reads no text column but the identity provider's
   issuer and subject and Vapi's call ID, which the providers need.
5. **vehicle_snapshots_immutable** lets one thing through: a DELETE by ``carvis_maintenance`` (whose policy shows only a
   due user's personal workspace). UPDATE and TRUNCATE stay refused for all.

The upgrade refuses while a user is not active (no runtime path could make one) or while anything of this revision exists.
The downgrade refuses while a user is not active. Test hook: forced failures are honored only when ``CARVIS_ENV`` is
``local``.

Revision ID: 0018_account_deletion
Revises: 0017_feedback_comment
Create Date: 2026-12-18
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from alembic import op
from sqlalchemy import text

from db.roles import (ACCOUNT_ROLE, APP_ROLE, ISSUER_ROLES, LOADER_ROLE, MAINTENANCE_ROLE, MARKER_0018, METADATA_SCHEMA,
                      SCHEMA, as_owner, as_role)

revision = "0018_account_deletion"
down_revision = "0017_feedback_comment"
branch_labels = None
depends_on = None

S = SCHEMA
FAIL_STEPS = ("role", "column", "policies", "account_functions", "maintenance_functions", "temporary_grant",
              "downgrade_functions", "downgrade_role")
USER = "NULLIF(pg_catalog.current_setting('app.user_id', true), '')::uuid"
WORKSPACES = "NULLIF(pg_catalog.current_setting('app.workspace_ids', true), '')::uuid[]"
GRACE = "interval '720 hours'"


def due(user: str) -> str:
    """The user is being deleted and the date is more than an hour past: the purge may take the account."""
    return (f"(EXISTS (SELECT 1 FROM {S}.users AS u WHERE u.id = {user} AND u.status = 'deleting' "
            "AND u.delete_after < (pg_catalog.now() - interval '1 hour')))")


def _of_conversation(column: str) -> str:
    return f"(EXISTS (SELECT 1 FROM {S}.conversations AS c WHERE c.id = {column} AND {due('c.user_id')}))"


def _of_personal(column: str) -> str:
    return (f"(EXISTS (SELECT 1 FROM {S}.workspaces AS w WHERE w.id = {column} AND w.kind = 'personal' "
            f"AND {due('w.personal_owner_user_id')}))")


_EVENT_OF_DUE = (f"(EXISTS (SELECT 1 FROM {S}.calls AS k JOIN {S}.conversations AS c ON c.id = k.conversation_id "
                 f"WHERE k.id = webhook_events.call_id AND {due('c.user_id')}))")
DUE_ROWS = {  # table -> the rows of due users that the purge reads and deletes
    "conversations": due("conversations.user_id"),
    "calls": _of_conversation("calls.conversation_id"),
    "turns": _of_conversation("turns.conversation_id"),
    "evidence_references": _of_conversation("evidence_references.conversation_id"),
    "webhook_events": _EVENT_OF_DUE,
    "feedback": due("feedback.user_id"),
    "idempotency_keys": due("idempotency_keys.user_id"),
    "vehicles": _of_personal("vehicles.workspace_id"),
    "vehicle_snapshots": _of_personal("vehicle_snapshots.workspace_id"),
}
_USER_DUE = "(status = 'deleting' AND delete_after < (pg_catalog.now() - interval '1 hour'))"
_USER_EMPTIED = "(status = 'deleted' AND delete_after IS NULL AND email IS NULL AND display_name IS NULL)"

# The purge's rights beside 0013's and 0017's: key and filter columns, Vapi's call ID, the issuer and subject. No text.
MAINTENANCE_GRANTS = {
    "users": "SELECT (id, status, delete_after, auth_issuer, auth_subject, updated_at), "
             "UPDATE (status, delete_after, email, display_name, auth_issuer, auth_subject, updated_at)",
    "workspaces": "SELECT (id, kind, personal_owner_user_id)",
    "conversations": "SELECT (id, user_id), DELETE",
    "calls": "SELECT (id, conversation_id, vapi_call_id), DELETE",
    "turns": "SELECT (conversation_id), DELETE",
    "evidence_references": "SELECT (conversation_id), DELETE",
    "webhook_events": "SELECT (call_id)",  # DELETE since 0017
    "feedback": "SELECT (user_id), DELETE",
    "idempotency_keys": "SELECT (user_id)",  # DELETE since 0017
    "vehicles": "SELECT (id, workspace_id), DELETE",
    "vehicle_snapshots": "SELECT (id, workspace_id), DELETE",
}
ACCOUNT_GRANTS = {
    "users": "SELECT (id, status, delete_after, email, display_name), UPDATE (status, delete_after, updated_at)",
    "memberships": "SELECT (workspace_id, user_id, role), UPDATE (role)",
    "workspaces": "SELECT (id, kind, personal_owner_user_id)",
}
POLICIES = {
    # carvis_account: its own row and its shops' members; its own memberships and its shops'; a role only rises.
    ("users", "users_account_read"):
        f"FOR SELECT TO {ACCOUNT_ROLE} USING (id = {USER} OR EXISTS (SELECT 1 FROM {S}.memberships AS m "
        f"WHERE m.user_id = users.id AND m.workspace_id = ANY({WORKSPACES})))",
    ("users", "users_account_update"): f"FOR UPDATE TO {ACCOUNT_ROLE} USING (id = {USER}) WITH CHECK (id = {USER})",
    ("memberships", "memberships_account_read"):
        f"FOR SELECT TO {ACCOUNT_ROLE} USING (user_id = {USER} OR workspace_id = ANY({WORKSPACES}))",
    ("memberships", "memberships_account_promote"):
        f"FOR UPDATE TO {ACCOUNT_ROLE} USING (workspace_id = ANY({WORKSPACES})) "
        f"WITH CHECK (role = 'owner' AND workspace_id = ANY({WORKSPACES}))",
    ("workspaces", "workspaces_account_read"): f"FOR SELECT TO {ACCOUNT_ROLE} USING (id = ANY({WORKSPACES}))",
    # carvis_loader: the ID and status of the members of synthetic shops, for memberships_active_owner.
    ("users", "users_loader_read"):
        f"FOR SELECT TO {LOADER_ROLE} USING (EXISTS (SELECT 1 FROM {S}.memberships AS m WHERE m.user_id = users.id))",
    # carvis_maintenance: due accounts only. A deleted row stays readable, because PostgreSQL applies the SELECT policy to
    # the new row of an UPDATE that reads it, and forget_identities() reads deleted rows.
    ("users", "users_account_purge_read"):
        f"FOR SELECT TO {MAINTENANCE_ROLE} USING ({_USER_DUE} OR status = 'deleted')",
    ("users", "users_account_purge_update"):
        f"FOR UPDATE TO {MAINTENANCE_ROLE} USING ({_USER_DUE} OR status = 'deleted') WITH CHECK ({_USER_EMPTIED})",
    ("workspaces", "workspaces_account_purge_read"):
        f"FOR SELECT TO {MAINTENANCE_ROLE} USING (kind = 'personal' AND {due('workspaces.personal_owner_user_id')})",
    **{(table, f"{table}_account_purge_read"): f"FOR SELECT TO {MAINTENANCE_ROLE} USING ({rows})"
       for table, rows in DUE_ROWS.items()},
    **{(table, f"{table}_account_purge_delete"): f"FOR DELETE TO {MAINTENANCE_ROLE} USING ({rows})"
       for table, rows in DUE_ROWS.items()},
}
INDEXES = {"users_delete_after_idx": "users (delete_after) WHERE status = 'deleting'",
           "conversations_user_idx": "conversations (user_id)",
           "feedback_user_idx": "feedback (user_id)"}  # idempotency_keys has one since 0006

COLUMN = ("ALTER TABLE {s}.users ADD COLUMN delete_after timestamptz NULL, ADD CONSTRAINT users_delete_after_shape "
          "CHECK ((status = 'deleting') = (delete_after IS NOT NULL))").format(s=S)

_HEADER = "LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$"
_LOCK = "PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('carvis.{kind}:' || {value}::text, 0));"
_START = f"""  IF v_user IS NULL THEN
    RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'no user in the context';
  END IF;
  -- Every check below must see what another transaction committed while this one waited for a lock.
  IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
    RAISE EXCEPTION USING ERRCODE = '25000', MESSAGE = 'an account change requires READ COMMITTED';
  END IF;"""
# After the account lock, the caller's shops are read again: the context computed them before it, so a shop that the
# loader committed in between would be missing. From here on the loader's trigger waits for the same lock.
_RELOCK = f"""  {_LOCK.format(kind="account", value="v_user")}
  SELECT COALESCE(pg_catalog.array_agg(m.workspace_id ORDER BY m.workspace_id), '{{}}') INTO v_workspaces
    FROM {S}.memberships AS m WHERE m.user_id = v_user;
  PERFORM pg_catalog.set_config('app.workspace_ids', v_workspaces::text, true);
  FOR v_shop IN SELECT w.id FROM {S}.workspaces AS w WHERE w.id = ANY(v_workspaces) AND w.kind = 'shop' ORDER BY w.id
  LOOP
    {_LOCK.format(kind="shop_owner", value="v_shop")}
  END LOOP;"""
_OTHER_ACTIVE_OWNER = (f"EXISTS (SELECT 1 FROM {S}.memberships AS o JOIN {S}.users AS ou ON ou.id = o.user_id "
                       "WHERE o.workspace_id = {shop} AND o.role = 'owner' AND ou.status = 'active' AND o.user_id <> v_user)")

REQUEST = f"""CREATE FUNCTION {S}.request_account_deletion() RETURNS timestamptz
{_HEADER}
DECLARE v_user uuid := {USER}; v_workspaces uuid[]; v_shop uuid; v_status text; v_after timestamptz;
BEGIN
{_START}
{_RELOCK}
  SELECT u.status, u.delete_after INTO v_status, v_after FROM {S}.users AS u WHERE u.id = v_user;
  IF v_status = 'deleting' THEN
    RETURN v_after;  -- the first date stays
  END IF;
  IF v_status IS DISTINCT FROM 'active' THEN
    RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'the account is not active';
  END IF;
  -- Rule 1: a shop that has an active member has an active owner.
  SELECT w.id INTO v_shop FROM {S}.workspaces AS w
    JOIN {S}.memberships AS mine ON mine.workspace_id = w.id AND mine.user_id = v_user AND mine.role = 'owner'
   WHERE w.id = ANY(v_workspaces) AND w.kind = 'shop'
     AND NOT {_OTHER_ACTIVE_OWNER.format(shop="w.id")}
     AND EXISTS (SELECT 1 FROM {S}.memberships AS o JOIN {S}.users AS ou ON ou.id = o.user_id
                  WHERE o.workspace_id = w.id AND o.user_id <> v_user AND ou.status = 'active')
   ORDER BY w.id LIMIT 1;
  IF FOUND THEN
    RAISE EXCEPTION USING ERRCODE = 'CV001', MESSAGE = 'shop_needs_owner', DETAIL = v_shop::text;
  END IF;
  UPDATE {S}.users AS u SET status = 'deleting', delete_after = pg_catalog.now() + {GRACE}, updated_at = pg_catalog.now()
   WHERE u.id = v_user RETURNING u.delete_after INTO v_after;
  RETURN v_after;
END
$fn$"""

RESTORE = f"""CREATE FUNCTION {S}.restore_account() RETURNS boolean
{_HEADER}
DECLARE v_user uuid := {USER}; v_workspaces uuid[]; v_shop uuid; v_status text; v_after timestamptz;
BEGIN
{_START}
{_RELOCK}
  SELECT u.status, u.delete_after INTO v_status, v_after FROM {S}.users AS u WHERE u.id = v_user;
  IF v_status = 'active' THEN
    RETURN false;
  END IF;
  IF v_status IS DISTINCT FROM 'deleting' OR v_after <= pg_catalog.clock_timestamp() THEN
    RAISE EXCEPTION USING ERRCODE = 'CV002', MESSAGE = 'account_deletion_started';
  END IF;
  UPDATE {S}.users AS u SET status = 'active', delete_after = NULL, updated_at = pg_catalog.now() WHERE u.id = v_user;
  -- Rule 3 (owner's condition 7): only with a membership read again under the shop's lock, in a shop, and only where no
  -- other active owner exists. The returning account is active from the statement above.
  UPDATE {S}.memberships AS m SET role = 'owner'
   WHERE m.user_id = v_user AND m.workspace_id = ANY(v_workspaces) AND m.role <> 'owner'
     AND EXISTS (SELECT 1 FROM {S}.workspaces AS w WHERE w.id = m.workspace_id AND w.kind = 'shop')
     AND NOT {_OTHER_ACTIVE_OWNER.format(shop="m.workspace_id")};
  RETURN true;
END
$fn$"""

NAME_OWNER = f"""CREATE FUNCTION {S}.name_shop_owner(p_workspace uuid, p_user uuid) RETURNS text
{_HEADER}
DECLARE v_user uuid := {USER}; v_kind text; v_role text; v_status text;
BEGIN
{_START}
  IF p_workspace IS NULL OR p_user IS NULL OR NOT p_workspace = ANY(COALESCE({WORKSPACES}, '{{}}')) THEN
    RETURN 'not_found';
  END IF;
  {_LOCK.format(kind="shop_owner", value="p_workspace")}
  SELECT w.kind, m.role, u.status INTO v_kind, v_role, v_status FROM {S}.workspaces AS w
    JOIN {S}.memberships AS m ON m.workspace_id = w.id AND m.user_id = v_user
    JOIN {S}.users AS u ON u.id = v_user
   WHERE w.id = p_workspace;
  IF NOT FOUND OR v_kind <> 'shop' THEN
    RETURN 'not_found';
  END IF;
  -- Read again under the lock: a caller whose own deletion committed meanwhile is refused.
  IF v_role <> 'owner' OR v_status <> 'active' THEN
    RETURN 'forbidden';
  END IF;
  UPDATE {S}.memberships AS m SET role = 'owner'
   WHERE m.workspace_id = p_workspace AND m.user_id = p_user
     AND EXISTS (SELECT 1 FROM {S}.users AS t WHERE t.id = p_user AND t.status = 'active');
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  RETURN 'named';
END
$fn$"""

MEMBERS = f"""CREATE FUNCTION {S}.shop_members(p_workspace uuid, p_after uuid, p_rows integer)
RETURNS TABLE (user_id uuid, email text, display_name text, role text)
{_HEADER}
#variable_conflict use_column
DECLARE v_user uuid := {USER};
BEGIN
  IF v_user IS NULL THEN
    RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'no user in the context';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM {S}.workspaces AS w JOIN {S}.memberships AS m ON m.workspace_id = w.id
                   JOIN {S}.users AS u ON u.id = m.user_id
                  WHERE w.id = p_workspace AND w.kind = 'shop' AND m.user_id = v_user AND m.role = 'owner'
                    AND u.status = 'active') THEN
    RETURN;
  END IF;
  RETURN QUERY SELECT m.user_id, u.email, u.display_name, m.role FROM {S}.memberships AS m
    JOIN {S}.users AS u ON u.id = m.user_id
   WHERE m.workspace_id = p_workspace AND u.status = 'active' AND (p_after IS NULL OR m.user_id > p_after)
   ORDER BY m.user_id LIMIT LEAST(GREATEST(COALESCE(p_rows, 1), 1), 101);
END
$fn$"""

ACCOUNT_FUNCTIONS = {"request_account_deletion()": REQUEST, "restore_account()": RESTORE,
                     "name_shop_owner(uuid, uuid)": NAME_OWNER, "shop_members(uuid, uuid, integer)": MEMBERS}

ACCOUNT_DUE = f"""CREATE FUNCTION {S}.account_due(p_after uuid)
RETURNS TABLE (user_id uuid, auth_issuer text, auth_subject text, vapi_call_ids text[])
{_HEADER}
#variable_conflict use_column
BEGIN
  RETURN QUERY SELECT u.id, u.auth_issuer, u.auth_subject,
         ARRAY(SELECT k.vapi_call_id FROM {S}.calls AS k JOIN {S}.conversations AS c ON c.id = k.conversation_id
                WHERE c.user_id = u.id AND k.vapi_call_id IS NOT NULL ORDER BY k.id)
    FROM {S}.users AS u
   WHERE {_USER_DUE.replace("status", "u.status").replace("delete_after", "u.delete_after")}
     AND (p_after IS NULL OR u.id > p_after)
   ORDER BY u.id LIMIT 1;
END
$fn$"""

PURGE_ACCOUNT = f"""CREATE FUNCTION {S}.purge_account(p_user uuid) RETURNS boolean
{_HEADER}
DECLARE v_personal uuid;
BEGIN
  IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
    RAISE EXCEPTION USING ERRCODE = '25000', MESSAGE = 'the purge requires READ COMMITTED';
  END IF;
  -- One server purges; another waits here, then finds the row no longer due.
  PERFORM 1 FROM {S}.users AS u WHERE u.id = p_user
     AND {_USER_DUE.replace("status", "u.status").replace("delete_after", "u.delete_after")} FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  -- One statement: a conversation names its grounded turn, and a turn its conversation (both ON DELETE RESTRICT).
  -- Feedback is deleted by the user alone, so also in a workspace the user has left.
  WITH f AS (DELETE FROM {S}.feedback AS f WHERE f.user_id = p_user),
       c AS (SELECT c.id FROM {S}.conversations AS c WHERE c.user_id = p_user),
       e AS (DELETE FROM {S}.evidence_references AS e WHERE e.conversation_id IN (SELECT id FROM c)),
       k AS (SELECT k.id FROM {S}.calls AS k WHERE k.conversation_id IN (SELECT id FROM c)),
       w AS (DELETE FROM {S}.webhook_events AS w WHERE w.call_id IN (SELECT id FROM k)),
       t AS (DELETE FROM {S}.turns AS t WHERE t.conversation_id IN (SELECT id FROM c)),
       d AS (DELETE FROM {S}.calls AS d WHERE d.id IN (SELECT id FROM k))
  DELETE FROM {S}.conversations AS x WHERE x.id IN (SELECT id FROM c);
  DELETE FROM {S}.idempotency_keys AS i WHERE i.user_id = p_user;
  SELECT w.id INTO v_personal FROM {S}.workspaces AS w WHERE w.kind = 'personal' AND w.personal_owner_user_id = p_user;
  DELETE FROM {S}.vehicle_snapshots AS s WHERE s.workspace_id = v_personal;
  DELETE FROM {S}.vehicles AS v WHERE v.workspace_id = v_personal;
  UPDATE {S}.users AS u SET status = 'deleted', delete_after = NULL, email = NULL, display_name = NULL,
         updated_at = pg_catalog.now() WHERE u.id = p_user;
  RETURN true;
END
$fn$"""

FORGET = f"""CREATE FUNCTION {S}.forget_identities() RETURNS integer
{_HEADER}
DECLARE v_rows integer;
BEGIN
  -- A day after the purge every token from before the provider's deletion has expired (they live an hour).
  UPDATE {S}.users AS u SET auth_issuer = 'deleted', auth_subject = u.id::text
   WHERE u.status = 'deleted' AND u.updated_at < pg_catalog.now() - interval '24 hours'
     AND (u.auth_issuer <> 'deleted' OR u.auth_subject <> u.id::text);
  GET DIAGNOSTICS v_rows = ROW_COUNT;
  RETURN v_rows;
END
$fn$"""

MAINTENANCE_FUNCTIONS = {"account_due(uuid)": ACCOUNT_DUE, "purge_account(uuid)": PURGE_ACCOUNT,
                         "forget_identities()": FORGET}

ACTIVE_OWNER = f"""CREATE FUNCTION {S}.memberships_active_owner() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE v_kind text;
BEGIN
  -- Runs as the inserting role, under its row policies: a workspace it cannot see is refused.
  SELECT w.kind INTO v_kind FROM {S}.workspaces AS w WHERE w.id = NEW.workspace_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'memberships_active_owner',
      MESSAGE = 'membership refused: workspace not visible';
  END IF;
  IF v_kind <> 'shop' THEN
    RETURN NULL;
  END IF;
  IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
    RAISE EXCEPTION USING ERRCODE = '25000', CONSTRAINT = 'memberships_active_owner',
      MESSAGE = 'a new shop member requires READ COMMITTED';
  END IF;
  -- The order of every writer: the account, then the shop.
  {_LOCK.format(kind="account", value="NEW.user_id")}
  {_LOCK.format(kind="shop_owner", value="NEW.workspace_id")}
  IF NOT EXISTS (SELECT 1 FROM {S}.users AS u WHERE u.id = NEW.user_id AND u.status = 'active') THEN
    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'memberships_active_owner',
      MESSAGE = 'membership refused: the new member is not active';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM {S}.memberships AS m JOIN {S}.users AS u ON u.id = m.user_id
                  WHERE m.workspace_id = NEW.workspace_id AND m.role = 'owner' AND u.status = 'active') THEN
    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'memberships_active_owner',
      MESSAGE = 'membership refused: the shop has no active owner';
  END IF;
  RETURN NULL;
END
$fn$"""
ACTIVE_OWNER_TRIGGER = (f"CREATE TRIGGER memberships_active_owner AFTER INSERT ON {S}.memberships FOR EACH ROW "
                        f"EXECUTE FUNCTION {S}.memberships_active_owner()")


def snapshot_guard(purge: bool) -> str:
    """0005's guard; from 0018 a DELETE by the purge passes, and its policy decides which rows."""
    let_through = ("""  IF TG_OP = 'DELETE' AND current_user = 'carvis_maintenance' THEN
    RETURN OLD;
  END IF;
""" if purge else "")
    return f"""CREATE OR REPLACE FUNCTION {S}.vehicle_snapshots_immutable() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
{let_through}  RAISE EXCEPTION USING ERRCODE = '55000', CONSTRAINT = 'vehicle_snapshots_immutable',
    MESSAGE = 'vehicle snapshots are immutable';
END
$fn$"""


class AccountMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().exec_driver_sql(sql)


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise AccountMigrationError(f"forced failure at {step} (test hook)")


def _check_catalog(target: str, message: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise AccountMigrationError(f"{message}: " + ", ".join(found))


def _me() -> str:
    """The current role as a quoted name, read when it is used (as 0017 since #62: ``GRANT ... TO CURRENT_USER`` crashes
    the server process under Supabase's ``supautils``)."""
    return op.get_bind().execute(text("SELECT pg_catalog.quote_ident(current_user)")).scalar_one()


def _close(what: str) -> None:
    """No PUBLIC and no issuer role on a new routine."""
    issuers = [row[0] for row in op.get_bind().execute(
        text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]
    for grantee in ("PUBLIC", *issuers):
        _exec(f"REVOKE ALL ON FUNCTION {what} FROM {grantee}")


@contextmanager
def _as_definer(role: str) -> Iterator[None]:
    """Run as a definer owner with CREATE on the schema, both for this transaction only (doc 04; as 0017)."""
    with as_owner(op.get_bind()):
        _exec(f"GRANT CREATE ON SCHEMA {S} TO {role}")
    superuser = _scalar("SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = current_user")
    if not superuser:
        _exec(f"GRANT {role} TO {_me()} WITH INHERIT FALSE, SET TRUE")
    with as_role(op.get_bind(), role):
        yield
    _maybe_fail("temporary_grant")
    # Revoked only after success; on failure the transaction rollback removes both grants too.
    if not superuser:
        _exec(f"REVOKE {role} FROM {_me()} GRANTED BY {_me()}")
    with as_owner(op.get_bind()):
        _exec(f"REVOKE CREATE ON SCHEMA {S} FROM {role}")


def _users_not_active() -> int:
    """Counted as the owner with forced row security lifted. The ALTER holds an ACCESS EXCLUSIVE lock to the end."""
    with as_owner(op.get_bind()):
        _exec(f"ALTER TABLE {S}.users NO FORCE ROW LEVEL SECURITY")
        found = _scalar(f"SELECT count(*) FROM {S}.users WHERE status <> 'active'")
        _exec(f"ALTER TABLE {S}.users FORCE ROW LEVEL SECURITY")
    return found


def upgrade() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise AccountMigrationError(f"Revision {down_revision} must be the current revision.")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_roles WHERE rolname = :r", r=ACCOUNT_ROLE):
        raise AccountMigrationError(f"Role {ACCOUNT_ROLE} already exists; refusing to adopt it.")
    # Also refuses a column, function, trigger or policy of this revision that is already there.
    _check_catalog(down_revision, f"The catalog is not that of {down_revision}; stop and review it before migrating")
    if _users_not_active():
        raise AccountMigrationError("A user is not active, which no earlier revision can do; stop and review it.")

    # As 0003: a login-level createrole_self_grant must not add a SET or INHERIT membership.
    _exec("SET LOCAL createrole_self_grant = ''")
    _exec(f"CREATE ROLE {ACCOUNT_ROLE} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS")
    _exec(f"COMMENT ON ROLE {ACCOUNT_ROLE} IS '{MARKER_0018}'")
    _maybe_fail("role")

    with as_owner(op.get_bind()):
        _exec(COLUMN)
        _maybe_fail("column")
        _exec(f"GRANT USAGE ON SCHEMA {S} TO {ACCOUNT_ROLE}")
        for table, privileges in ACCOUNT_GRANTS.items():
            _exec(f"GRANT {privileges} ON {S}.{table} TO {ACCOUNT_ROLE}")
        for table, privileges in MAINTENANCE_GRANTS.items():
            _exec(f"GRANT {privileges} ON {S}.{table} TO {MAINTENANCE_ROLE}")
        _exec(f"GRANT SELECT (id, status) ON {S}.users TO {LOADER_ROLE}")
        for (table, name), rule in POLICIES.items():
            _exec(f"CREATE POLICY {name} ON {S}.{table} {rule}")
        for name, target in INDEXES.items():
            _exec(f"CREATE INDEX {name} ON {S}.{target}")
        _exec(ACTIVE_OWNER)
        _close(f"{S}.memberships_active_owner()")
        _exec(ACTIVE_OWNER_TRIGGER)
        _exec(snapshot_guard(purge=True))  # keeps the owner and the ACL
        _maybe_fail("policies")

    with _as_definer(ACCOUNT_ROLE):
        _exec(f"ALTER DEFAULT PRIVILEGES FOR ROLE {ACCOUNT_ROLE} REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC")
        for signature, body in ACCOUNT_FUNCTIONS.items():
            _exec(body)
            _close(f"{S}.{signature}")
            _exec(f"GRANT EXECUTE ON FUNCTION {S}.{signature} TO {APP_ROLE}")
    _maybe_fail("account_functions")
    with _as_definer(MAINTENANCE_ROLE):
        for signature, body in MAINTENANCE_FUNCTIONS.items():
            _exec(body)
            _close(f"{S}.{signature}")
            _exec(f"GRANT EXECUTE ON FUNCTION {S}.{signature} TO {APP_ROLE}")
    _maybe_fail("maintenance_functions")
    _check_catalog(revision, "Catalog check failed")


def downgrade() -> None:
    if _users_not_active():
        raise AccountMigrationError("A user is being deleted or was deleted, which the earlier revision cannot hold. "
                                    "Fix forward instead.")
    with _as_definer(MAINTENANCE_ROLE):
        for signature in MAINTENANCE_FUNCTIONS:
            _exec(f"DROP FUNCTION {S}.{signature}")
    with _as_definer(ACCOUNT_ROLE):
        for signature in ACCOUNT_FUNCTIONS:
            _exec(f"DROP FUNCTION {S}.{signature}")
        _exec(f"ALTER DEFAULT PRIVILEGES FOR ROLE {ACCOUNT_ROLE} GRANT EXECUTE ON FUNCTIONS TO PUBLIC")
    _maybe_fail("downgrade_functions")
    with as_owner(op.get_bind()):
        _exec(snapshot_guard(purge=False))
        _exec(f"DROP TRIGGER memberships_active_owner ON {S}.memberships")
        _exec(f"DROP FUNCTION {S}.memberships_active_owner()")
        for name in INDEXES:
            _exec(f"DROP INDEX {S}.{name}")
        for table, name in POLICIES:
            _exec(f"DROP POLICY {name} ON {S}.{table}")
        # Column privileges go with a REVOKE of the same privilege on the column; the table-level ones of 0017 stay.
        for table, privileges in MAINTENANCE_GRANTS.items():
            _exec(f"REVOKE {privileges} ON {S}.{table} FROM {MAINTENANCE_ROLE}")
        _exec(f"REVOKE SELECT (id, status) ON {S}.users FROM {LOADER_ROLE}")
        for table in ACCOUNT_GRANTS:
            _exec(f"REVOKE ALL ON {S}.{table} FROM {ACCOUNT_ROLE}")
        _exec(f"REVOKE USAGE ON SCHEMA {S} FROM {ACCOUNT_ROLE}")
        _exec(f"ALTER TABLE {S}.users DROP CONSTRAINT users_delete_after_shape, DROP COLUMN delete_after")
    _exec(f"DROP ROLE {ACCOUNT_ROLE}")
    _maybe_fail("downgrade_role")
    _check_catalog(down_revision, "Catalog check failed")
