"""The role that loads synthetic evidence, and the owner that every shop must have (M2 B7b-1).

Specification: the B7b-1 design note (section 4), ``docs/architecture/03-data-model.md`` and ``04-identity-tenancy-rls.md``.

1. **Role ``carvis_loader``,** for an operator's login that runs ``python -m brain.entries``. It reads every knowledge row,
   so that its checks see everything, and adds rows to synthetic sources only: each INSERT policy asks for a synthetic scope
   or a synthetic parent. It does not lean on ``source_documents_synthetic_only``, which the source removal package lifts.
   It may also create a synthetic shop with its scope and members. No UPDATE, no DELETE, no new vocabulary.
2. **Every shop has an owner.** ``shop_owner_presence`` runs at commit after a shop is inserted and after a membership is
   changed or deleted. Two transactions that each remove a different owner would not see each other, so the check takes a lock
   on the workspace first and counts afterwards, which works in READ COMMITTED only. It runs as the caller, under its row
   policies: what the caller cannot see counts as missing, so it refuses. Shops that exist already are not checked.
3. **Vocabulary** that the first fixture source needs: keys come only by a reviewed migration (doc 03).

The downgrade refuses nothing, because loaded rows belong to 0011. It removes the new keys only while no evidence record
exists (a record may use them, and 0011 refuses its own downgrade then). Test hook: forced failures are honored only when
``CARVIS_ENV`` is ``local``.

Revision ID: 0015_knowledge_loader
Revises: 0014_call_bind
Create Date: 2026-12-13
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from alembic import op
from sqlalchemy import text

from db.roles import ISSUER_ROLES, LOADER_ROLE, MARKER_0015, METADATA_SCHEMA, SCHEMA, as_owner

revision = "0015_knowledge_loader"
down_revision = "0014_call_bind"
branch_labels = None
depends_on = None

S = SCHEMA
FAIL_STEPS = ("role", "policies", "owner", "vocabulary", "downgrade_policies", "downgrade_role")
VOCABULARY = (("tool", "torque_wrench", "Torque wrench"), ("trim", "sim_sport", "Sim Sport (fictional)"))

READ_ALL = ("vocabulary", "source_documents", "source_rights", "document_revisions", "source_fragments",
            "evidence_records", "evidence_dependencies", "brain_scopes")
# table -> (the columns that the loader supplies, WITH CHECK). Everything else is a default or derived by a trigger.
_SCOPE = f"EXISTS (SELECT 1 FROM {S}.brain_scopes AS p WHERE p.id = scope_id AND p.synthetic)"
_DOCUMENT = f"EXISTS (SELECT 1 FROM {S}.source_documents AS p WHERE p.id = document_id AND p.synthetic)"
_WORKSPACE = f"EXISTS (SELECT 1 FROM {S}.workspaces AS p WHERE p.id = workspace_id AND p.synthetic)"
WRITES = {
    "source_documents": ("id, scope_id, synthetic, title, publisher, doc_type, provenance", _SCOPE),
    "source_rights": ("document_id, basis, reference, allow_store, allow_cloud_parse, allow_external_model, "
                      "allow_excerpt", _DOCUMENT),
    "document_revisions": ("id, document_id, label, sha256, media_type, page_count", _DOCUMENT),
    "source_fragments": ("id, revision_id, kind, page, section, locator, original_text, parser, parser_version",
                         f"EXISTS (SELECT 1 FROM {S}.document_revisions AS r JOIN {S}.source_documents AS p "
                         "ON p.id = r.document_id WHERE r.id = revision_id AND p.synthetic)"),
    "evidence_records": ("id, scope_id, content", _SCOPE),
    # Written by ``evidence_records_link``, as the loader; ``evidence_dependencies_admit`` accepts only entries of the record.
    "evidence_dependencies": ("record_id, ordinal, requires_id, role",
                              f"EXISTS (SELECT 1 FROM {S}.evidence_records AS p WHERE p.id = record_id AND p.synthetic)"),
    "brain_scopes": ("id, kind, workspace_id, synthetic", "synthetic AND kind = 'workspace'"),
    "workspaces": ("id, kind, name, synthetic", "synthetic AND kind = 'shop'"),
    "memberships": ("workspace_id, user_id, role", _WORKSPACE),
}
READS = {**dict.fromkeys(READ_ALL, "true"), "workspaces": "synthetic AND kind = 'shop'", "memberships": _WORKSPACE}

OWNER_PRESENCE = f"""CREATE FUNCTION {S}.shop_owner_presence() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE v_workspace uuid; v_kind text;
BEGIN
  IF TG_TABLE_NAME = 'workspaces' THEN v_workspace := NEW.id; ELSE v_workspace := OLD.workspace_id; END IF;
  SELECT w.kind INTO v_kind FROM {S}.workspaces AS w WHERE w.id = v_workspace;
  IF NOT FOUND THEN
    -- Deleted with its memberships. A caller under row security may only not see it, so it is refused.
    IF pg_catalog.row_security_active('{S}.workspaces') THEN
      RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'shop_owner_presence',
        MESSAGE = 'membership refused: workspace not visible';
    END IF;
    RETURN NULL;
  END IF;
  IF v_kind <> 'shop' THEN
    RETURN NULL;
  END IF;
  -- The count must see what another transaction committed while this one waited for the lock.
  IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
    RAISE EXCEPTION USING ERRCODE = '25000', CONSTRAINT = 'shop_owner_presence',
      MESSAGE = 'a change of shop owners requires READ COMMITTED';
  END IF;
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('carvis.shop_owner:' || v_workspace::text, 0));
  IF NOT EXISTS (SELECT 1 FROM {S}.memberships AS m WHERE m.workspace_id = v_workspace AND m.role = 'owner') THEN
    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'shop_owner_presence',
      MESSAGE = 'a shop must have an owner';
  END IF;
  RETURN NULL;
END $fn$"""
OWNER_TRIGGERS = {
    "workspaces": f"""CREATE CONSTRAINT TRIGGER workspaces_owner_presence AFTER INSERT ON {S}.workspaces
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind = 'shop') EXECUTE FUNCTION {S}.shop_owner_presence()""",
    "memberships": f"""CREATE CONSTRAINT TRIGGER memberships_owner_presence AFTER UPDATE OR DELETE ON {S}.memberships
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION {S}.shop_owner_presence()""",
}


class LoaderMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().exec_driver_sql(sql)


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise LoaderMigrationError(f"forced failure at {step} (test hook)")


def _check_catalog(target: str, message: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise LoaderMigrationError(f"{message}: " + ", ".join(found))


@contextmanager
def _unforced(table: str) -> Iterator[None]:
    """Forced row security lifted for the owner. The ALTER holds an ACCESS EXCLUSIVE lock to the end."""
    _exec(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
    yield
    _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")


def upgrade() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise LoaderMigrationError(f"Revision {down_revision} must be the current revision.")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_roles WHERE rolname = :r", r=LOADER_ROLE):
        raise LoaderMigrationError(f"Role {LOADER_ROLE} already exists; refusing to adopt it.")
    # Also refuses a function, trigger or policy of this revision that is already there.
    _check_catalog(down_revision, f"The catalog is not that of {down_revision}; stop and review it before migrating")

    # As 0003: a login-level createrole_self_grant must not add a SET or INHERIT membership.
    _exec("SET LOCAL createrole_self_grant = ''")
    _exec(f"CREATE ROLE {LOADER_ROLE} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS")
    _exec(f"COMMENT ON ROLE {LOADER_ROLE} IS '{MARKER_0015}'")
    _maybe_fail("role")

    with as_owner(op.get_bind()):
        _exec(f"GRANT USAGE ON SCHEMA {S} TO {LOADER_ROLE}")
        _exec(f"GRANT EXECUTE ON FUNCTION {S}.brain_text_allowed(uuid) TO {LOADER_ROLE}")  # called by the admit triggers
        for table, condition in READS.items():
            _exec(f"GRANT SELECT ON {S}.{table} TO {LOADER_ROLE}")
            _exec(f"CREATE POLICY {table}_loader_read ON {S}.{table} FOR SELECT TO {LOADER_ROLE} USING ({condition})")
        for table, (columns, condition) in WRITES.items():
            _exec(f"GRANT INSERT ({columns}) ON {S}.{table} TO {LOADER_ROLE}")
            _exec(f"CREATE POLICY {table}_loader_insert ON {S}.{table} FOR INSERT TO {LOADER_ROLE} "
                  f"WITH CHECK ({condition})")
        _maybe_fail("policies")
        _exec(OWNER_PRESENCE)
        issuers = [row[0] for row in op.get_bind().execute(text(
            "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]
        for grantee in ("PUBLIC", *issuers):
            _exec(f"REVOKE ALL ON FUNCTION {S}.shop_owner_presence() FROM {grantee}")
        for statement in OWNER_TRIGGERS.values():
            _exec(statement)
        _maybe_fail("owner")
        with _unforced("vocabulary"):
            for kind, key, label in VOCABULARY:
                # There already only if a downgrade kept it; with another label it is somebody else's key.
                _exec(f"INSERT INTO {S}.vocabulary (kind, key, label) VALUES ('{kind}', '{key}', '{label}') "
                      "ON CONFLICT DO NOTHING")
                if _scalar(f"SELECT label FROM {S}.vocabulary WHERE kind = :k AND key = :n", k=kind, n=key) != label:
                    raise LoaderMigrationError(f"The vocabulary has another {kind} {key}; stop and review it.")
        _maybe_fail("vocabulary")
    _check_catalog(revision, "Catalog check failed")


def downgrade() -> None:
    with as_owner(op.get_bind()):
        for table in OWNER_TRIGGERS:
            _exec(f"DROP TRIGGER {table}_owner_presence ON {S}.{table}")
        _exec(f"DROP FUNCTION {S}.shop_owner_presence()")
        for table in WRITES:
            _exec(f"DROP POLICY {table}_loader_insert ON {S}.{table}")
        for table in READS:
            _exec(f"DROP POLICY {table}_loader_read ON {S}.{table}")
            _exec(f"REVOKE ALL ON {S}.{table} FROM {LOADER_ROLE}")  # the column privileges too
        _exec(f"REVOKE ALL ON FUNCTION {S}.brain_text_allowed(uuid) FROM {LOADER_ROLE}")
        _exec(f"REVOKE USAGE ON SCHEMA {S} FROM {LOADER_ROLE}")
        _maybe_fail("downgrade_policies")
        with _unforced("evidence_records"):
            unused = not _scalar(f"SELECT count(*) FROM {S}.evidence_records")
        if unused:
            with _unforced("vocabulary"):
                _exec(f"ALTER TABLE {S}.vocabulary DISABLE TRIGGER vocabulary_immutable")
                for kind, key, _ in VOCABULARY:
                    _exec(f"DELETE FROM {S}.vocabulary WHERE kind = '{kind}' AND key = '{key}'")
                _exec(f"ALTER TABLE {S}.vocabulary ENABLE TRIGGER vocabulary_immutable")
    _exec(f"DROP ROLE {LOADER_ROLE}")  # with the memberships of operators' logins in it
    _maybe_fail("downgrade_role")
    _check_catalog(down_revision, "Catalog check failed")
