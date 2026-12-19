"""Shop creation, demonstration shops and invitations (M4-8b, ADR-0012).

Specification: ADR-0012 ("Synthetic shops", "Privileged writes", "Idempotency", "Retention and deletion"),
``docs/architecture/03-data-model.md``, ``04-identity-tenancy-rls.md`` and ``05-api-v1.md``.

1. **``workspaces.demonstration``** (``boolean NOT NULL DEFAULT false``, ``CHECK (NOT demonstration OR synthetic)``): a
   user's own simulated shop, for rehearsing onboarding. Only ``create_shop`` sets it; ``workspaces_synthetic_immutable``
   now also keeps it from changing. Fixture shops (synthetic, not demonstration) stay the loader's.
2. **The loader never reaches a demonstration shop.** Its read and insert policies on ``workspaces``, ``memberships`` and
   ``brain_scopes`` ask for ``synthetic AND NOT demonstration``, so it can neither see such a shop nor give it a member or
   a Brain scope. No other role inserts a Brain scope, so a demonstration shop has none.
3. **``invitations``** (forced row-level security): ``role`` is ``member`` only; ``token_hash`` is the server's SHA-256 of
   a 32-byte random token, which is never stored; it expires 168 hours (7 days) after creation; it is revoked or accepted
   once. ``carvis_app`` may read every column but ``token_hash``; a manager (``owner`` or ``admin``) of the shop reads,
   creates and revokes. ``invitations_guard`` (invoker) refuses a personal workspace and a fixture shop at INSERT, and
   at UPDATE only lets an open invitation be revoked or accepted, once, setting the time itself.
4. **Two ``SECURITY DEFINER`` functions of ``carvis_account``**, executable by ``carvis_app``, pinned ``search_path``,
   neither taking a user (the caller is ``app.user_id``):
   - ``create_shop(name, simulated)``: under the caller's account lock, the caller's memberships are read again; a
     simulated shop is refused (``CV005``) when the caller already owns three demonstration shops. The new shop's ID is
     added to ``app.workspace_ids``, so the deferred ``shop_owner_presence`` and ``memberships_active_owner`` see it, and
     the caller becomes its owner. Returns the ID.
   - ``accept_invitation(token)``: hashes the token, locks the invitation (``FOR UPDATE``), then the caller's account and
     the shop (the order of ``memberships_active_owner``); refuses (``CV003``) an unknown, revoked, used or expired one
     and a fixture shop, and (``CV004``) a caller who is already a member; then records the acceptance and adds the caller
     as ``member``. Returns the shop's ID.
   ``carvis_account`` gets: INSERT on ``workspaces`` and ``memberships`` through policies that admit only a new shop's
   owner and an invited member; the reading and accepting of the one invitation whose hash the function put in
   ``app.invitation_hash``; ``synthetic`` and ``demonstration`` of the context's workspaces; EXECUTE on ``uuid_v7()``. The
   triggers it fires need no new SELECT policy: 0019's policies over ``app.workspace_ids`` already show the shop, its
   members and its owners.
5. **Idempotency.** ``create_shop`` is appended to ``idempotency_keys_operation`` (its key lives in the caller's personal
   workspace). Invitation creation takes no key: a replay would store the token in ``idempotency_keys.response``.
6. **Retention and deletion.** Nothing changes in ``purge_account``: an invitation's ``created_by`` and ``accepted_by``
   point to the emptied user row, as memberships do. A demonstration shop is a shop for ``request_account_deletion``'s
   rule 1 (``CV001``).

The downgrade refuses (fails closed) while an invitation, a demonstration shop or a ``create_shop`` key exists: without
the marker the loader would reach that shop. Real shops made by ``create_shop`` stay ordinary shops. Test hook: forced
failures are honored only when ``CARVIS_ENV`` is ``local``.

Revision ID: 0022_shops_invitations
Revises: 0021_work_orders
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
from db.roles import ACCOUNT_ROLE, APP_ROLE, ISSUER_ROLES, METADATA_SCHEMA, SCHEMA, as_owner, as_role

revision = "0022_shops_invitations"
down_revision = "0021_work_orders"
branch_labels = None
depends_on = None

S = SCHEMA
OPERATION = "create_shop"
DEMONSTRATION_LIMIT = 3
FAIL_STEPS = ("column", "table", "policies", "functions", "temporary_grant", "downgrade_functions", "downgrade_table")
USER = "NULLIF(pg_catalog.current_setting('app.user_id', true), '')::uuid"
WORKSPACES = "NULLIF(pg_catalog.current_setting('app.workspace_ids', true), '')::uuid[]"
INVITATION_HASH = "NULLIF(pg_catalog.current_setting('app.invitation_hash', true), '')"
TENANT = f"workspace_id = ANY ({WORKSPACES})"
LIFETIME = "interval '168 hours'"


def manager(table: str) -> str:
    """As 0021: the caller is an owner or admin of the row's shop, read from its own membership."""
    return (f"(EXISTS (SELECT 1 FROM {S}.memberships AS m WHERE m.workspace_id = {table}.workspace_id "
            f"AND m.user_id = {USER} AND m.role IN ('owner', 'admin')))")


COLUMN = (f"ALTER TABLE {S}.workspaces ADD COLUMN demonstration boolean NOT NULL DEFAULT false, "
          "ADD CONSTRAINT workspaces_demonstration_synthetic CHECK (NOT demonstration OR synthetic)")

TABLE_DDL = [
    f"""CREATE TABLE {S}.invitations (
        id uuid PRIMARY KEY DEFAULT {S}.uuid_v7(),
        workspace_id uuid NOT NULL REFERENCES {S}.workspaces (id) ON DELETE RESTRICT,
        role text NOT NULL DEFAULT 'member' CONSTRAINT invitations_role_value CHECK (role = 'member'),
        token_hash text NOT NULL CONSTRAINT invitations_token_hash_value CHECK (token_hash ~ '^[0123456789abcdef]{{64}}$'),
        created_by uuid NOT NULL REFERENCES {S}.users (id) ON DELETE RESTRICT,
        created_at timestamptz NOT NULL DEFAULT now(),
        expires_at timestamptz NOT NULL DEFAULT now() + {LIFETIME},
        revoked_at timestamptz NULL,
        accepted_by uuid NULL REFERENCES {S}.users (id) ON DELETE RESTRICT,
        accepted_at timestamptz NULL,
        CONSTRAINT invitations_token_hash_key UNIQUE (token_hash),
        CONSTRAINT invitations_lifetime CHECK (expires_at = created_at + {LIFETIME}),
        CONSTRAINT invitations_shape CHECK ((accepted_by IS NULL) = (accepted_at IS NULL)
            AND (revoked_at IS NULL OR accepted_at IS NULL)))""",
    f"CREATE INDEX invitations_workspace_idx ON {S}.invitations (workspace_id, id)",
    f"CREATE INDEX invitations_created_by_idx ON {S}.invitations (created_by)",
    f"CREATE INDEX invitations_accepted_by_idx ON {S}.invitations (accepted_by)",
]

_REFUSE = "RAISE EXCEPTION USING ERRCODE = '{code}', CONSTRAINT = '{name}', MESSAGE = 'invitation refused: {why}';"

GUARD = f"""CREATE FUNCTION {S}.invitations_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE v_kind text; v_synthetic boolean; v_demonstration boolean;
BEGIN
  IF TG_OP = 'INSERT' THEN
    -- Read as the inserting role: a workspace it cannot see is left to the row policy and the key.
    SELECT w.kind, w.synthetic, w.demonstration INTO v_kind, v_synthetic, v_demonstration
      FROM {S}.workspaces AS w WHERE w.id = NEW.workspace_id;
    IF v_kind = 'personal' THEN
      {_REFUSE.format(code="23514", name="invitations_shop_only", why="a personal workspace has no invitations")}
    END IF;
    IF v_synthetic AND NOT v_demonstration THEN
      {_REFUSE.format(code="23514", name="invitations_not_fixture", why="a fixture shop has no invitations")}
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.revoked_at IS NOT NULL OR OLD.accepted_by IS NOT NULL THEN
    {_REFUSE.format(code="55000", name="invitations_closed", why="the invitation was revoked or accepted")}
  END IF;
  IF NEW.revoked_at IS DISTINCT FROM OLD.revoked_at THEN
    NEW.revoked_at := pg_catalog.now();
  END IF;
  IF NEW.accepted_by IS DISTINCT FROM OLD.accepted_by THEN
    IF OLD.expires_at <= pg_catalog.now() THEN
      {_REFUSE.format(code="55000", name="invitations_expired", why="the invitation expired")}
    END IF;
    NEW.accepted_at := pg_catalog.now();
  END IF;
  RETURN NEW;
END
$fn$"""
TRIGGER = (f"CREATE TRIGGER invitations_guard BEFORE INSERT OR UPDATE ON {S}.invitations "
           f"FOR EACH ROW EXECUTE FUNCTION {S}.invitations_guard()")

_HEADER = "LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$"
_LOCK = "PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('carvis.{kind}:' || {value}::text, 0));"
# As 0019's _START.
_START = """  IF v_user IS NULL THEN
    RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'no user in the context';
  END IF;
  -- Every check below must see what another transaction committed while this one waited for a lock.
  IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
    RAISE EXCEPTION USING ERRCODE = '25000', MESSAGE = 'a shop change requires READ COMMITTED';
  END IF;"""
# Under the account lock: the caller still active, and its memberships read again (the context computed them earlier).
_ACTIVE_MEMBERSHIPS = f"""  IF NOT EXISTS (SELECT 1 FROM {S}.users AS u WHERE u.id = v_user AND u.status = 'active') THEN
    RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'the account is not active';
  END IF;
  SELECT COALESCE(pg_catalog.array_agg(m.workspace_id ORDER BY m.workspace_id), '{{}}') INTO v_workspaces
    FROM {S}.memberships AS m WHERE m.user_id = v_user;"""

CREATE_SHOP = f"""CREATE FUNCTION {S}.create_shop(p_name text, p_simulated boolean) RETURNS uuid
{_HEADER}
DECLARE v_user uuid := {USER}; v_workspaces uuid[]; v_owned integer; v_shop uuid;
BEGIN
{_START}
  IF p_simulated IS NULL OR p_name IS NULL OR pg_catalog.btrim(p_name) = '' THEN
    RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'a shop needs a name and a kind';
  END IF;
  {_LOCK.format(kind="account", value="v_user")}
{_ACTIVE_MEMBERSHIPS}
  PERFORM pg_catalog.set_config('app.workspace_ids', v_workspaces::text, true);
  IF p_simulated THEN
    -- Counted under the account lock: a concurrent create of the same caller waits, then counts this one.
    SELECT pg_catalog.count(*) INTO v_owned FROM {S}.memberships AS m JOIN {S}.workspaces AS w ON w.id = m.workspace_id
     WHERE m.user_id = v_user AND m.role = 'owner' AND w.demonstration;
    IF v_owned >= {DEMONSTRATION_LIMIT} THEN
      RAISE EXCEPTION USING ERRCODE = 'CV005', MESSAGE = 'demonstration_limit';
    END IF;
  END IF;
  v_shop := {S}.uuid_v7();
  -- Before the INSERTs: the policies, memberships_active_owner and the deferred shop_owner_presence look the shop up here.
  PERFORM pg_catalog.set_config('app.workspace_ids', (v_workspaces || v_shop)::text, true);
  INSERT INTO {S}.workspaces (id, kind, name, synthetic, demonstration)
    VALUES (v_shop, 'shop', p_name, p_simulated, p_simulated);
  INSERT INTO {S}.memberships (workspace_id, user_id, role) VALUES (v_shop, v_user, 'owner');
  RETURN v_shop;
END
$fn$"""

ACCEPT = f"""CREATE FUNCTION {S}.accept_invitation(p_token text) RETURNS uuid
{_HEADER}
DECLARE v_user uuid := {USER}; v_workspaces uuid[]; v_id uuid; v_shop uuid; v_expires timestamptz;
  v_revoked timestamptz; v_accepted uuid; v_kind text; v_synthetic boolean; v_demonstration boolean;
BEGIN
{_START}
  IF p_token IS NULL OR pg_catalog.length(p_token) NOT BETWEEN 1 AND 128 THEN
    RAISE EXCEPTION USING ERRCODE = 'CV003', MESSAGE = 'not_found';
  END IF;
  -- The only invitation carvis_account may read or accept is the one whose hash is here (its row policies).
  PERFORM pg_catalog.set_config('app.invitation_hash',
    pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(p_token, 'UTF8')), 'hex'), true);
  SELECT i.id, i.workspace_id, i.expires_at, i.revoked_at, i.accepted_by
    INTO v_id, v_shop, v_expires, v_revoked, v_accepted
    FROM {S}.invitations AS i WHERE i.token_hash = {INVITATION_HASH} FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION USING ERRCODE = 'CV003', MESSAGE = 'not_found';
  END IF;
  -- The invitation, then the account and the shop, in memberships_active_owner's order.
  {_LOCK.format(kind="account", value="v_user")}
  {_LOCK.format(kind="shop_owner", value="v_shop")}
  IF v_revoked IS NOT NULL THEN
    RAISE EXCEPTION USING ERRCODE = 'CV003', MESSAGE = 'revoked';
  END IF;
  IF v_accepted IS NOT NULL THEN
    RAISE EXCEPTION USING ERRCODE = 'CV003', MESSAGE = 'used';
  END IF;
  IF v_expires <= pg_catalog.now() THEN
    RAISE EXCEPTION USING ERRCODE = 'CV003', MESSAGE = 'expired';
  END IF;
{_ACTIVE_MEMBERSHIPS}
  IF v_shop = ANY(v_workspaces) THEN
    RAISE EXCEPTION USING ERRCODE = 'CV004', MESSAGE = 'already_member';
  END IF;
  PERFORM pg_catalog.set_config('app.workspace_ids', (v_workspaces || v_shop)::text, true);
  SELECT w.kind, w.synthetic, w.demonstration INTO v_kind, v_synthetic, v_demonstration
    FROM {S}.workspaces AS w WHERE w.id = v_shop;
  IF v_kind IS DISTINCT FROM 'shop' OR (v_synthetic AND NOT v_demonstration) THEN
    RAISE EXCEPTION USING ERRCODE = 'CV003', MESSAGE = 'fixture_shop';
  END IF;
  UPDATE {S}.invitations AS i SET accepted_by = v_user WHERE i.id = v_id;
  INSERT INTO {S}.memberships (workspace_id, user_id, role) VALUES (v_shop, v_user, 'member');
  RETURN v_shop;
END
$fn$"""

DEFINERS = {"create_shop(text, boolean)": CREATE_SHOP, "accept_invitation(text)": ACCEPT}

GRANTS = {
    (APP_ROLE, "invitations"): "SELECT (id, workspace_id, role, created_by, created_at, expires_at, revoked_at, "
                               "accepted_by, accepted_at), INSERT (workspace_id, token_hash, created_by), "
                               "UPDATE (revoked_at)",
    (ACCOUNT_ROLE, "invitations"): "SELECT (id, workspace_id, token_hash, expires_at, revoked_at, accepted_by), "
                                   "UPDATE (accepted_by)",
    (ACCOUNT_ROLE, "workspaces"): "SELECT (synthetic, demonstration), "
                                  "INSERT (id, kind, name, synthetic, demonstration)",
    (ACCOUNT_ROLE, "memberships"): "INSERT (workspace_id, user_id, role)",
}

_ONE_INVITATION = f"(token_hash = {INVITATION_HASH})"
_NOT_DEMONSTRATION = f"EXISTS (SELECT 1 FROM {S}.workspaces AS p WHERE p.id = {{table}}.workspace_id AND p.synthetic AND NOT p.demonstration)"
NEW_POLICIES = {
    # carvis_app: a manager of the shop reads, invites and revokes.
    ("invitations", "invitations_manager_read"):
        f"FOR SELECT TO {APP_ROLE} USING ({TENANT} AND {manager('invitations')})",
    ("invitations", "invitations_manager_insert"):
        f"FOR INSERT TO {APP_ROLE} WITH CHECK ({TENANT} AND created_by = {USER} AND {manager('invitations')})",
    ("invitations", "invitations_manager_revoke"):
        f"FOR UPDATE TO {APP_ROLE} USING ({TENANT} AND {manager('invitations')} AND revoked_at IS NULL "
        f"AND accepted_by IS NULL) WITH CHECK ({TENANT} AND {manager('invitations')})",
    # carvis_account (accept_invitation): the one invitation of the hash in the context, accepted by the caller.
    ("invitations", "invitations_account_read"): f"FOR SELECT TO {ACCOUNT_ROLE} USING {_ONE_INVITATION}",
    ("invitations", "invitations_account_accept"):
        f"FOR UPDATE TO {ACCOUNT_ROLE} USING {_ONE_INVITATION} WITH CHECK ({_ONE_INVITATION} AND accepted_by = {USER})",
    # carvis_account (create_shop): a shop of the context, real or a demonstration shop.
    ("workspaces", "workspaces_account_create"):
        f"FOR INSERT TO {ACCOUNT_ROLE} WITH CHECK (kind = 'shop' AND demonstration = synthetic "
        f"AND id = ANY ({WORKSPACES}))",
    # The caller only: as the owner of a shop that has no member yet, or as a member with an invitation it accepted.
    ("memberships", "memberships_account_join"):
        f"FOR INSERT TO {ACCOUNT_ROLE} WITH CHECK (user_id = {USER} AND {TENANT} AND ("
        f"(role = 'owner' AND NOT EXISTS (SELECT 1 FROM {S}.memberships AS o WHERE o.workspace_id = memberships.workspace_id)) "
        f"OR (role = 'member' AND EXISTS (SELECT 1 FROM {S}.invitations AS i "
        f"WHERE i.workspace_id = memberships.workspace_id AND i.accepted_by = {USER}))))",
}
# carvis_loader: 0015's policies, narrowed to fixture shops (ALTER POLICY; the downgrade restores 0015's text).
LOADER_0015 = {
    ("workspaces", "workspaces_loader_read"): ("USING", "synthetic AND kind = 'shop'"),
    ("workspaces", "workspaces_loader_insert"): ("WITH CHECK", "synthetic AND kind = 'shop'"),
    ("memberships", "memberships_loader_read"):
        ("USING", f"EXISTS (SELECT 1 FROM {S}.workspaces AS p WHERE p.id = workspace_id AND p.synthetic)"),
    ("memberships", "memberships_loader_insert"):
        ("WITH CHECK", f"EXISTS (SELECT 1 FROM {S}.workspaces AS p WHERE p.id = workspace_id AND p.synthetic)"),
    ("brain_scopes", "brain_scopes_loader_read"): ("USING", "true"),
    ("brain_scopes", "brain_scopes_loader_insert"): ("WITH CHECK", "synthetic AND kind = 'workspace'"),
}
LOADER_0022 = {
    ("workspaces", "workspaces_loader_read"): ("USING", "synthetic AND kind = 'shop' AND NOT demonstration"),
    ("workspaces", "workspaces_loader_insert"): ("WITH CHECK", "synthetic AND kind = 'shop' AND NOT demonstration"),
    ("memberships", "memberships_loader_read"): ("USING", _NOT_DEMONSTRATION.format(table="memberships")),
    ("memberships", "memberships_loader_insert"): ("WITH CHECK", _NOT_DEMONSTRATION.format(table="memberships")),
    # A real scope stays readable (as before); a synthetic one only with its fixture shop.
    ("brain_scopes", "brain_scopes_loader_read"):
        ("USING", f"NOT synthetic OR {_NOT_DEMONSTRATION.format(table='brain_scopes')}"),
    ("brain_scopes", "brain_scopes_loader_insert"):
        ("WITH CHECK", f"synthetic AND kind = 'workspace' AND {_NOT_DEMONSTRATION.format(table='brain_scopes')}"),
}


def _synthetic_guard(demonstration: bool) -> str:
    """0011's ``workspaces_synthetic_immutable``, loaded from that revision's file; from 0022 it also keeps the marker."""
    path = Path(__file__).with_name("0011_knowledge.py")
    spec = importlib.util.spec_from_file_location("carvis_migration_0011", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    found = [body for body in module.FUNCTIONS if body.startswith(f"CREATE FUNCTION {S}.workspaces_synthetic_immutable()")]
    if len(found) != 1:
        raise ShopsMigrationError("0011's workspaces_synthetic_immutable is not the expected text; stop and review it.")
    body = found[0].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
    if not demonstration:
        return body
    old = "IF NEW.synthetic IS DISTINCT FROM OLD.synthetic OR NEW.id"
    if body.count(old) != 1:
        raise ShopsMigrationError("0011's workspaces_synthetic_immutable is not the expected text; stop and review it.")
    return body.replace(old, "IF NEW.synthetic IS DISTINCT FROM OLD.synthetic "
                             "OR NEW.demonstration IS DISTINCT FROM OLD.demonstration OR NEW.id", 1)


class ShopsMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().exec_driver_sql(sql)


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise ShopsMigrationError(f"forced failure at {step} (test hook)")


def _check_catalog(target: str, message: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise ShopsMigrationError(f"{message}: " + ", ".join(found))


def _me() -> str:
    """The current role as a quoted name (as 0017, 0019 and 0021: never ``GRANT ... TO CURRENT_USER``)."""
    return op.get_bind().execute(text("SELECT pg_catalog.quote_ident(current_user)")).scalar_one()


def _close(statement: str) -> None:
    """``statement`` contains ``{grantee}``; applied to PUBLIC and each existing issuer role."""
    issuers = [row[0] for row in op.get_bind().execute(
        text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]
    for grantee in ("PUBLIC", *issuers):
        _exec(statement.format(grantee=grantee))


@contextmanager
def _as_definer(role: str) -> Iterator[None]:
    """As 0019 and 0021: run as a definer owner with CREATE on the schema, both for this transaction only."""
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


def _operations() -> list[str]:
    values = operation_check_values(operation_check_definition(op.get_bind()))
    if values is None:
        raise ShopsMigrationError(f"{OPERATION_CHECK} is missing or not the expected list of operations; "
                                  "stop and review it before migrating.")
    return values


def _set_operations(values: list[str]) -> None:
    allowed = ", ".join(f"'{value}'" for value in values)
    _exec(f"ALTER TABLE {S}.idempotency_keys DROP CONSTRAINT {OPERATION_CHECK}")
    _exec(f"ALTER TABLE {S}.idempotency_keys ADD CONSTRAINT {OPERATION_CHECK} CHECK (operation IN ({allowed}))")


def _loader(policies: dict) -> None:
    for (table, name), (clause, condition) in policies.items():
        _exec(f"ALTER POLICY {name} ON {S}.{table} {clause} ({condition})")


def upgrade() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise ShopsMigrationError(f"Revision {down_revision} must be the current revision.")
    # Also refuses a function, trigger, grant, policy or the column's constraint of this revision that is already there,
    # except the table and the column, which the catalog does not name: checked here.
    _check_catalog(down_revision, f"The catalog is not that of {down_revision}; stop and review it before migrating")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
               "WHERE n.nspname = :s AND c.relname = 'invitations'", s=S) or _scalar(
            "SELECT count(*) FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname = :s AND t.typname = 'invitations'", s=S):
        raise ShopsMigrationError(f"{S}.invitations already exists; refusing to adopt it.")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
               "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = :s "
               "AND c.relname = 'workspaces' AND a.attname = 'demonstration' AND NOT a.attisdropped", s=S):
        raise ShopsMigrationError(f"{S}.workspaces.demonstration already exists; refusing to adopt it.")
    if OPERATION in _operations():
        raise ShopsMigrationError(f"{OPERATION_CHECK} already allows {OPERATION}; refusing to adopt it.")

    with as_owner(op.get_bind()):
        _exec(COLUMN)
        _exec(_synthetic_guard(demonstration=True))  # CREATE OR REPLACE keeps the owner and the ACL
        _maybe_fail("column")
        for statement in TABLE_DDL:
            _exec(statement)
        _exec("ALTER TABLE carvis.invitations ENABLE ROW LEVEL SECURITY")
        _exec("ALTER TABLE carvis.invitations FORCE ROW LEVEL SECURITY")
        _close(f"REVOKE ALL ON TABLE {S}.invitations FROM {{grantee}}")
        _close(f"REVOKE ALL ON TYPE {S}.invitations FROM {{grantee}}")  # a row type's NULL ACL grants PUBLIC USAGE
        _exec(GUARD)
        _close(f"REVOKE ALL ON FUNCTION {S}.invitations_guard() FROM {{grantee}}")
        _exec(TRIGGER)
        _set_operations([*_operations(), OPERATION])
        _maybe_fail("table")
        for (role, table), privileges in GRANTS.items():
            _exec(f"GRANT {privileges} ON {S}.{table} TO {role}")
        _exec(f"GRANT EXECUTE ON FUNCTION {S}.uuid_v7() TO {ACCOUNT_ROLE}")  # create_shop names the new shop
        for (table, name), rule in NEW_POLICIES.items():
            _exec(f"CREATE POLICY {name} ON {S}.{table} {rule}")
        _loader(LOADER_0022)
        _maybe_fail("policies")
    with _as_definer(ACCOUNT_ROLE):
        for signature, body in DEFINERS.items():
            _exec(body)
            _close(f"REVOKE ALL ON FUNCTION {S}.{signature} FROM {{grantee}}")
            _exec(f"GRANT EXECUTE ON FUNCTION {S}.{signature} TO {APP_ROLE}")
    _maybe_fail("functions")
    _check_catalog(revision, "Catalog check failed")


def downgrade() -> None:
    with as_owner(op.get_bind()):
        # Counted with forced RLS lifted for this transaction; the ALTER holds an ACCESS EXCLUSIVE lock to the end.
        for table in ("invitations", "workspaces", "idempotency_keys"):
            _exec(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
        found = (_scalar(f"SELECT count(*) FROM {S}.invitations")
                 + _scalar(f"SELECT count(*) FROM {S}.workspaces WHERE demonstration")
                 + _scalar(f"SELECT count(*) FROM {S}.idempotency_keys WHERE operation = '{OPERATION}'"))
        for table in ("invitations", "workspaces", "idempotency_keys"):
            _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
    if found:
        raise ShopsMigrationError("Invitations, demonstration shops or their Idempotency-Key rows exist; refusing to drop "
                                  "them (doc 08: no data-destroying DDL without a preflight and a verified backup).")
    remaining = _operations()
    if OPERATION not in remaining:
        raise ShopsMigrationError(f"{OPERATION_CHECK} does not allow {OPERATION}; stop and review it.")
    with _as_definer(ACCOUNT_ROLE):
        for signature in DEFINERS:
            _exec(f"DROP FUNCTION {S}.{signature}")
    _maybe_fail("downgrade_functions")
    with as_owner(op.get_bind()):
        _loader(LOADER_0015)
        for (table, name) in NEW_POLICIES:
            if table != "invitations":
                _exec(f"DROP POLICY {name} ON {S}.{table}")
        _exec(f"DROP TABLE {S}.invitations")  # its trigger, policies and grants go with it
        _exec(f"DROP FUNCTION {S}.invitations_guard()")
        _exec(f"REVOKE ALL ON FUNCTION {S}.uuid_v7() FROM {ACCOUNT_ROLE}")
        # Column privileges go with a REVOKE of the same privilege on the column; 0019's SELECT columns stay.
        for (role, table), privileges in GRANTS.items():
            if table != "invitations":
                _exec(f"REVOKE {privileges} ON {S}.{table} FROM {role}")
        _set_operations([value for value in remaining if value != OPERATION])
        _exec(_synthetic_guard(demonstration=False))
        _exec(f"ALTER TABLE {S}.workspaces DROP CONSTRAINT workspaces_demonstration_synthetic, DROP COLUMN demonstration")
    _maybe_fail("downgrade_table")
    _check_catalog(down_revision, "Catalog check failed")
