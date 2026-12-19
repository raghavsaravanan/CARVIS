"""Complete removal of a source whose right has ended (M2 roadmap "Source removal"), and the end of
``source_documents_synthetic_only``.

Specification: the source removal design note, ``docs/architecture/13-evidence-protocol.md`` sections 6 and 7 (as this
package changes them) and ``03-data-model.md``.

1. **One trigger erases.** A document is erased in the statement that notes it in ``brain_ended_documents``: an
   ``end_rights`` decision or a ``recover`` that names it. Both have just withdrawn every record of it, pending ones too.
   ``brain_ended_documents_erase`` (``carvis_keeper``) refuses unless it can see every row it reads or changes, and unless
   every record of the document is withdrawn. It then clears the answers that cite a record of the document, keeps of each
   record only what finds it and what it blocks (``carvis-erased/1``), and sets the source's text to NULL. IDs, digests,
   derived columns, dependencies, decisions, citations and the rights row stay; nothing is deleted.
2. **Nothing else changes a Brain row.** ``brain_erase_guard`` admits an UPDATE of a document, revision, fragment or record
   only when its document has ended and the row stays the same but for its erased text. DELETE and TRUNCATE stay refused.
3. **Never stored again.** ``brain_source_admit`` refuses a document, revision, fragment or record of an ended document
   (also a document that a recovery lost), and a source row without its text.
4. **Real documents are no longer refused by a CHECK.** ``carvis_loader`` still adds to synthetic sources only (0015).

The downgrade refuses once a document is erased or a real one exists. Test hook: forced failures are honored only when
``CARVIS_ENV`` is ``local``.

Revision ID: 0018_source_removal
Revises: 0017_feedback_comment
Create Date: 2026-12-18
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from alembic import op
from sqlalchemy import text

from db.roles import ISSUER_ROLES, KEEPER_ROLE, METADATA_SCHEMA, OWNER_ROLE, SCHEMA, as_owner, as_role

revision = "0018_source_removal"
down_revision = "0017_feedback_comment"
branch_labels = None
depends_on = None

S = SCHEMA
FAIL_STEPS = ("columns", "policies", "functions", "triggers", "downgrade_triggers", "downgrade_columns")
# table -> the columns that hold a source's words; the NOT NULL ones of 0011 become NULL when erased.
ERASABLE = {"source_documents": ("title", "publisher", "provenance"), "document_revisions": ("label",),
            "source_fragments": ("original_text", "section", "locator"),
            "evidence_records": ("content", "procedure_key")}
NOT_NULL = {"source_documents": ("title", "publisher", "provenance"), "document_revisions": ("label",),
            "source_fragments": ("original_text",)}
SYNTHETIC_ONLY = "source_documents_synthetic_only"

ERASED = f"{S}.brain_erased(text)"
GUARD = f"{S}.brain_erase_guard()"
ADMIT = f"{S}.brain_source_admit()"
ERASE = f"{S}.brain_ended_documents_erase()"
ERASE_DOCUMENT = f"{S}.brain_erase(uuid)"
# What the erasure reads ('r') and changes ('w'): it must see every row of each, or it refuses.
SIGHT = (("source_documents", "r"), ("source_documents", "w"), ("document_revisions", "r"), ("document_revisions", "w"),
         ("source_fragments", "r"), ("source_fragments", "w"), ("evidence_records", "r"), ("evidence_records", "w"),
         ("brain_decisions", "r"), ("evidence_references", "r"), ("turns", "r"), ("turns", "w"))
_SIGHT_VALUES = ", ".join(f"('{table}', '{command}')" for table, command in SIGHT)


# A procedure's key is a slug of its heading (B7b-2), so it goes too. Its erased value still groups the steps of one procedure
# of one revision, and says nothing of the heading.
def _erased_key(key: str, content: str, revision: str) -> str:
    """The stored procedure_key of an erased record, from the expressions of its key, content and revision."""
    return (f"CASE WHEN ({key}) IS NULL OR ({content})::jsonb ->> 'schema' = 'carvis-erased/1' "
            f"THEN ({key}) ELSE 'erased:' || pg_catalog.left(pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to("
            f"({revision})::text || '/' || ({key}), 'UTF8')), 'hex'), 32) END")


def _refuse(name: str, message: str, code: str = "55000") -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', CONSTRAINT = '{name}', MESSAGE = '{message}';"


FUNCTIONS = {
    # Of a record's content, only what finds it and what it blocks: vocabulary keys, years and dates, IDs and roles. No body,
    # no excerpt, header, section, table or condition.
    ERASED: f"""CREATE FUNCTION {ERASED} RETURNS text
LANGUAGE sql IMMUTABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
  SELECT CASE WHEN x.c ->> 'schema' = 'carvis-erased/1' THEN $1 ELSE pg_catalog.jsonb_build_object(
    'schema', 'carvis-erased/1', 'kind', x.c -> 'kind', 'subject', x.c -> 'subject',
    'applicability', x.c -> 'applicability', 'unresolved', x.c -> 'unresolved',
    'requires', COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
                                   'evidence_id', e.value -> 'evidence_id', 'role', e.value -> 'role') ORDER BY e.n)
                          FROM pg_catalog.jsonb_array_elements(x.c -> 'requires') WITH ORDINALITY AS e(value, n)), '[]'),
    'source', pg_catalog.jsonb_build_object('revision_id', x.c #> '{{source,revision_id}}',
                                            'fragment_ids', x.c #> '{{source,fragment_ids}}'))::text END
  FROM (SELECT $1::jsonb AS c) AS x
$fn$""",
    # Brain rows stay immutable; the one exception is the erasure of an ended document, exactly.
    GUARD: f"""CREATE FUNCTION {GUARD} RETURNS trigger
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE v_document uuid; v_columns text[]; v_new jsonb := pg_catalog.to_jsonb(NEW); v_old jsonb := pg_catalog.to_jsonb(OLD);
BEGIN
  IF TG_TABLE_NAME = 'source_documents' THEN
    v_document := OLD.id;
    v_columns := ARRAY['title', 'publisher', 'provenance'];
  ELSIF TG_TABLE_NAME = 'document_revisions' THEN
    v_document := OLD.document_id;
    v_columns := ARRAY['label'];
  ELSIF TG_TABLE_NAME = 'source_fragments' THEN
    SELECT v.document_id INTO v_document FROM {S}.document_revisions AS v WHERE v.id = OLD.revision_id;
    v_columns := ARRAY['original_text', 'section', 'locator'];
  ELSIF TG_TABLE_NAME = 'evidence_records' THEN
    SELECT v.document_id INTO v_document FROM {S}.document_revisions AS v WHERE v.id = OLD.revision_id;
    v_columns := ARRAY['content', 'procedure_key'];
  END IF;
  IF v_columns IS NULL OR v_document IS NULL
     OR NOT EXISTS (SELECT 1 FROM {S}.brain_ended_documents AS x WHERE x.document_id = v_document)
     OR (v_new - v_columns) IS DISTINCT FROM (v_old - v_columns)
     OR (CASE WHEN TG_TABLE_NAME = 'evidence_records'
              THEN v_new ->> 'content' IS DISTINCT FROM {S}.brain_erased(v_old ->> 'content')
                OR v_new ->> 'procedure_key' IS DISTINCT FROM {_erased_key("v_old ->> 'procedure_key'", "v_old ->> 'content'", "v_old ->> 'revision_id'")}
              ELSE EXISTS (SELECT 1 FROM pg_catalog.unnest(v_columns) AS k(name) WHERE v_new ->> k.name IS NOT NULL) END) THEN
    {_refuse("brain_immutable", "Brain rows are immutable; only the erasure of an ended document changes one")}
  END IF;
  RETURN NEW;
END $fn$""",
    # A row of an ended document is never stored again, and a source row comes with its text.
    ADMIT: f"""CREATE FUNCTION {ADMIT} RETURNS trigger
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE v_document uuid; v_missing boolean := false;
BEGIN
  IF TG_TABLE_NAME = 'source_documents' THEN
    v_document := NEW.id;
    v_missing := pg_catalog.num_nulls(NEW.title, NEW.publisher, NEW.provenance) > 0;
  ELSIF TG_TABLE_NAME = 'document_revisions' THEN
    v_document := NEW.document_id;
    v_missing := NEW.label IS NULL;
  ELSIF TG_TABLE_NAME = 'source_fragments' THEN
    SELECT v.document_id INTO v_document FROM {S}.document_revisions AS v WHERE v.id = NEW.revision_id;
    v_missing := NEW.original_text IS NULL;
  ELSIF TG_TABLE_NAME = 'evidence_records' THEN
    SELECT v.document_id INTO v_document FROM {S}.document_revisions AS v WHERE v.id = NEW.revision_id;
  END IF;
  IF v_missing THEN
    {_refuse("brain_source_text", "source refused: its text is missing", "23502")}
  END IF;
  IF EXISTS (SELECT 1 FROM {S}.brain_ended_documents AS x WHERE x.document_id = v_document) THEN
    {_refuse("brain_source_ended", "source refused: the right to this document has ended", "23514")}
  END IF;
  RETURN NEW;
END $fn$""",
    ERASE_DOCUMENT: f"""CREATE FUNCTION {ERASE_DOCUMENT} RETURNS void
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE v_me oid := (SELECT r.oid FROM pg_catalog.pg_roles AS r WHERE r.rolname = current_user); v_records uuid[];
  v_document uuid := $1;
BEGIN
  -- Every row of what it reads and changes, or nothing: a narrower policy would leave text behind without an error.
  IF EXISTS (
      SELECT 1 FROM (VALUES {_SIGHT_VALUES}) AS t(name, command)
      LEFT JOIN (pg_catalog.pg_class AS c JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace AND n.nspname = '{S}')
        ON c.relname = t.name
      WHERE c.oid IS NULL OR (c.relrowsecurity AND (
        NOT EXISTS (SELECT 1 FROM pg_catalog.pg_policy AS p WHERE p.polrelid = c.oid AND p.polpermissive
                      AND p.polcmd IN (t.command::"char", '*')
                      AND EXISTS (SELECT 1 FROM pg_catalog.unnest(p.polroles) AS g(o)
                                  WHERE g.o = 0 OR pg_catalog.pg_has_role(v_me, g.o, 'USAGE'))
                      AND pg_catalog.pg_get_expr(p.polqual, p.polrelid) = 'true')
        OR EXISTS (SELECT 1 FROM pg_catalog.pg_policy AS p WHERE p.polrelid = c.oid AND NOT p.polpermissive
                     AND p.polcmd IN (t.command::"char", '*')
                     AND EXISTS (SELECT 1 FROM pg_catalog.unnest(p.polroles) AS g(o)
                                 WHERE g.o = 0 OR pg_catalog.pg_has_role(v_me, g.o, 'MEMBER')))))) THEN
    {_refuse("brain_erase_sight", "erasure refused: it cannot see every row it must change")}
  END IF;
  v_records := ARRAY(SELECT r.id FROM {S}.evidence_records AS r JOIN {S}.document_revisions AS v ON v.id = r.revision_id
                     WHERE v.document_id = v_document);
  -- Withdraw first: every record of the document, pending ones too, is withdrawn by now.
  IF EXISTS (SELECT 1 FROM pg_catalog.unnest(v_records) AS r(id)
             WHERE COALESCE((SELECT b.state FROM {S}.brain_decisions AS b WHERE b.record_id = r.id
                             ORDER BY b.version DESC LIMIT 1), 'pending') <> 'withdrawn') THEN
    {_refuse("brain_erase_withdrawn", "erasure refused: a record of the document is not withdrawn")}
  END IF;
  UPDATE {S}.turns SET answer_text = NULL
    WHERE id IN (SELECT e.turn_id FROM {S}.evidence_references AS e WHERE e.evidence_id = ANY (v_records));
  UPDATE {S}.evidence_records AS r SET content = {S}.brain_erased(r.content), procedure_key = {_erased_key("r.procedure_key", "r.content", "r.revision_id")}
    WHERE r.id = ANY (v_records) AND r.content::jsonb ->> 'schema' <> 'carvis-erased/1';
  UPDATE {S}.source_fragments AS f SET original_text = NULL, section = NULL, locator = NULL
    FROM {S}.document_revisions AS v
    WHERE v.id = f.revision_id AND v.document_id = v_document
      AND pg_catalog.num_nonnulls(f.original_text, f.section, f.locator) > 0;
  UPDATE {S}.document_revisions SET label = NULL WHERE document_id = v_document AND label IS NOT NULL;
  UPDATE {S}.source_documents SET title = NULL, publisher = NULL, provenance = NULL
    WHERE id = v_document AND pg_catalog.num_nonnulls(title, publisher, provenance) > 0;
END $fn$""",
    ERASE: f"""CREATE FUNCTION {ERASE} RETURNS trigger
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  PERFORM {ERASE_DOCUMENT.replace("(uuid)", "(NEW.document_id)")};
  RETURN NULL;
END $fn$""",
}

TRIGGERS = (
    *(f"CREATE TRIGGER {table}_immutable BEFORE DELETE ON {S}.{table} FOR EACH ROW EXECUTE FUNCTION {S}.brain_immutable()"
      for table in ERASABLE),
    *(f"CREATE TRIGGER {table}_erase BEFORE UPDATE ON {S}.{table} FOR EACH ROW EXECUTE FUNCTION {GUARD}"
      for table in ERASABLE),
    # After the admit triggers of fragments and records (names in order): the record's revision is derived there.
    *(f"CREATE TRIGGER {table}_not_ended BEFORE INSERT ON {S}.{table} FOR EACH ROW EXECUTE FUNCTION {ADMIT}"
      for table in ERASABLE),
    f"CREATE TRIGGER brain_ended_documents_erase AFTER INSERT ON {S}.brain_ended_documents FOR EACH ROW "
    f"EXECUTE FUNCTION {ERASE}",
)
OLD_TRIGGERS = tuple(f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {S}.{table} FOR EACH ROW "
                     f"EXECUTE FUNCTION {S}.brain_immutable()" for table in ERASABLE)

# The keeper's new access. It reads every knowledge row already (0016), but not fragments.
GRANTS = {
    "source_documents": "UPDATE (title, publisher, provenance)",
    "document_revisions": "UPDATE (label)",
    "source_fragments": "SELECT, UPDATE (original_text, section, locator)",
    "evidence_references": "SELECT (turn_id, evidence_id)",
    "turns": "SELECT (id), UPDATE (answer_text)",
}
POLICIES = {
    **{(table, f"{table}_keeper_erase"): f"FOR UPDATE TO {KEEPER_ROLE} USING (true) WITH CHECK (true)"
       for table in ERASABLE},
    ("source_fragments", "source_fragments_keeper_read"): f"FOR SELECT TO {KEEPER_ROLE} USING (true)",
    ("evidence_references", "evidence_references_keeper_read"): f"FOR SELECT TO {KEEPER_ROLE} USING (true)",
    ("turns", "turns_keeper_read"): f"FOR SELECT TO {KEEPER_ROLE} USING (true)",
    ("turns", "turns_keeper_erase"): f"FOR UPDATE TO {KEEPER_ROLE} USING (true) WITH CHECK (answer_text IS NULL)",
}


class SourceRemovalMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().exec_driver_sql(sql)


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise SourceRemovalMigrationError(f"forced failure at {step} (test hook)")


def _check_catalog(target: str, message: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise SourceRemovalMigrationError(f"{message}: " + ", ".join(found))


def _close(what: str) -> None:
    """No PUBLIC and no issuer role on a new object."""
    issuers = [row[0] for row in op.get_bind().execute(
        text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]
    for grantee in ("PUBLIC", *issuers):
        _exec(f"REVOKE ALL ON {what} FROM {grantee}")


def _me() -> str:
    """The current role as a quoted name, read when used: Supabase's supautils crashes on the CURRENT_USER form (#62)."""
    return op.get_bind().execute(text("SELECT pg_catalog.quote_ident(current_user)")).scalar_one()


@contextmanager
def _as_keeper() -> Iterator[None]:
    """Run as ``carvis_keeper`` with CREATE on the schema, both for this transaction only (doc 04; as 0016)."""
    with as_owner(op.get_bind()):
        _exec(f"GRANT CREATE ON SCHEMA {S} TO {KEEPER_ROLE}")
    superuser = _scalar("SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = current_user")
    if not superuser:
        _exec(f"GRANT {KEEPER_ROLE} TO {_me()} WITH INHERIT FALSE, SET TRUE")
    with as_role(op.get_bind(), KEEPER_ROLE):
        yield
    # Revoked only after success; on failure the transaction rollback removes both grants too.
    if not superuser:
        me = _me()
        _exec(f"REVOKE {KEEPER_ROLE} FROM {me} GRANTED BY {me}")
    with as_owner(op.get_bind()):
        _exec(f"REVOKE CREATE ON SCHEMA {S} FROM {KEEPER_ROLE}")


def _count(table: str, where: str) -> int:
    """As the owner with forced row security lifted. The ALTER holds an ACCESS EXCLUSIVE lock to the end."""
    _exec(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
    count = _scalar(f"SELECT count(*) FROM {S}.{table} WHERE {where}")
    _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
    return count


# --- Upgrade --------------------------------------------------------------------------------------

def upgrade() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise SourceRemovalMigrationError(f"Revision {down_revision} must be the current revision.")
    # Also refuses a function, trigger or policy of this revision that is already there.
    _check_catalog(down_revision, f"The catalog is not that of {down_revision}; stop and review it before migrating")
    with as_owner(op.get_bind()):
        # Every Brain table first, in 0011's order, so that no load or decision runs between the steps.
        _exec(f"LOCK TABLE {S}.source_documents, {S}.document_revisions, {S}.source_fragments, {S}.evidence_records, "
              f"{S}.brain_ended_documents IN ACCESS EXCLUSIVE MODE")
        _exec(f"ALTER TABLE {S}.source_documents DROP CONSTRAINT {SYNTHETIC_ONLY}")
        for table, columns in NOT_NULL.items():
            _exec(f"ALTER TABLE {S}.{table} " + ", ".join(f"ALTER COLUMN {c} DROP NOT NULL" for c in columns))
        _maybe_fail("columns")
        for table, privileges in GRANTS.items():
            _exec(f"GRANT {privileges} ON {S}.{table} TO {KEEPER_ROLE}")
        for (table, name), rule in POLICIES.items():
            _exec(f"CREATE POLICY {name} ON {S}.{table} {rule}")
        _maybe_fail("policies")
    with _as_keeper():
        for signature, statement in FUNCTIONS.items():
            _exec(statement)
            _close(f"FUNCTION {signature}")
        _exec(f"GRANT EXECUTE ON FUNCTION {GUARD}, {ADMIT}, {ERASE} TO {OWNER_ROLE}")  # for CREATE TRIGGER only
    _maybe_fail("functions")
    with as_owner(op.get_bind()):
        for table in ERASABLE:
            _exec(f"DROP TRIGGER {table}_immutable ON {S}.{table}")
        for statement in TRIGGERS:
            _exec(statement)
    with _as_keeper():
        _exec(f"REVOKE EXECUTE ON FUNCTION {GUARD}, {ADMIT}, {ERASE} FROM {OWNER_ROLE}")
        # Documents whose right ended before this revision (synthetic ones; no real one could exist) lose their text now.
        _exec(f"SELECT {S}.brain_erase(x.document_id) FROM {S}.brain_ended_documents AS x ORDER BY x.document_id")
    _maybe_fail("triggers")
    _check_catalog(revision, "Catalog check failed")


# --- Downgrade ------------------------------------------------------------------------------------

def downgrade() -> None:
    with as_owner(op.get_bind()):
        if _count("source_documents", "title IS NULL OR NOT synthetic") or _count("brain_ended_documents", "true"):
            raise SourceRemovalMigrationError("A document has ended, is erased or is real; its text cannot come back and "
                                              "0017 would accept it again. Fix forward instead.")
        for table in ERASABLE:
            for name in (f"{table}_immutable", f"{table}_erase", f"{table}_not_ended"):
                _exec(f"DROP TRIGGER {name} ON {S}.{table}")
        _exec(f"DROP TRIGGER brain_ended_documents_erase ON {S}.brain_ended_documents")
        for statement in OLD_TRIGGERS:
            _exec(statement)
    with _as_keeper():
        for signature in (ERASE, ERASE_DOCUMENT, ADMIT, GUARD, ERASED):
            _exec(f"DROP FUNCTION {signature}")
    _maybe_fail("downgrade_triggers")
    with as_owner(op.get_bind()):
        for table, name in POLICIES:
            _exec(f"DROP POLICY {name} ON {S}.{table}")
        for table, privileges in GRANTS.items():
            _exec(f"REVOKE {privileges} ON {S}.{table} FROM {KEEPER_ROLE}")
        for table, columns in NOT_NULL.items():
            _exec(f"ALTER TABLE {S}.{table} " + ", ".join(f"ALTER COLUMN {c} SET NOT NULL" for c in columns))
        _exec(f"ALTER TABLE {S}.source_documents ADD CONSTRAINT {SYNTHETIC_ONLY} CHECK (synthetic)")
        _maybe_fail("downgrade_columns")
    _check_catalog(down_revision, "Catalog check failed")
