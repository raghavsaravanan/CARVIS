"""Knowledge and evidence schema, and the synthetic partition of Stage S (M2 B7a-1, decision D-20).

Specification: the B7a-1 design note, ``docs/architecture/03-data-model.md`` and ``07-brain.md``, ADR-0006 and ADR-0010.
Nothing here is served, and nothing states whether evidence is reviewed or published: that is B7a-2's, after the owner
has accepted the evidence protocol (D-13).

1. **Scopes.** A scope is global or one workspace. Documents and evidence records carry it; every other row belongs to
   the scope of its parent, and its read policy is "my parent is visible".
2. **No real source yet.** ``source_documents_synthetic_only`` refuses every real document, its title included, until a
   source can be removed completely everywhere (the source removal package lifts it). Everything else of a source needs
   a document in its own scope, so real scopes stay empty.
3. **Evidence is immutable text.** ``evidence_records.content`` is what a reviewer approves; its digest and every
   queried column are derived from it by ``evidence_records_admit``, and its dependencies by ``evidence_records_link``.
   Requirements must exist already and be in the same scope, so there are no cycles. Brain rows are never updated,
   deleted or truncated, by any role.
4. **Synthetic never meets real (D-20).** A workspace is synthetic for ever or never. A synthetic scope belongs to a
   synthetic workspace, synthetic evidence has the reserved make, a synthetic workspace holds only fictional vehicles,
   and ``brain_scope_ids`` gives a synthetic workspace its own scope only.
5. **Citations.** ``evidence_references`` gets its foreign key, and its admit trigger one more check: the record is in a
   scope that the turn's workspace may use. Foreign keys ignore row security, so the trigger decides first.

``carvis_app`` may only read; no runtime role can write a Brain row. Downgrade refuses (fails closed) while any Brain
row other than the seeds, or any synthetic workspace, exists. Test hook: forced failures are honored only when
``CARVIS_ENV`` is ``local``.

Revision ID: 0011_knowledge
Revises: 0010_transcript_isolation
Create Date: 2026-12-13
"""

from __future__ import annotations

import os

from alembic import op
from sqlalchemy import text

from db.roles import ISSUER_ROLES, METADATA_SCHEMA, SCHEMA, as_owner

revision = "0011_knowledge"
down_revision = "0010_transcript_isolation"
branch_labels = None
depends_on = None

S = SCHEMA
# In dependency order: a table is created after, and dropped before, the ones above it.
TABLES = ("brain_scopes", "source_documents", "source_rights", "document_revisions", "source_fragments", "vocabulary",
          "evidence_records", "evidence_dependencies")
ROUTINES = ("workspaces_synthetic_immutable()", "vehicles_synthetic_identity()", "brain_immutable()",
            "brain_text_allowed(uuid)", "source_fragments_admit()", "source_rights_admit()", "evidence_records_admit()",
            "evidence_records_link()", "evidence_dependencies_admit()", "brain_scope_ids(uuid)")
GLOBAL_SCOPE = "00000000-0000-7000-8000-000000000001"
# The keys the existing extractor emits, with the axle moved out of the suspension height, and the fictional vehicle.
VOCABULARY = {
    "component": (("camber_fastener", "Camber fastener"), ("engine_oil", "Engine oil"),
                  ("intake_manifold_fastener", "Intake manifold fastener"), ("oil_drain_plug", "Oil drain plug"),
                  ("oil_filter", "Oil filter"), ("suspension_height", "Suspension height"),
                  ("wheel_fastener", "Wheel fastener")),
    "operation": (("alignment", "Alignment"), ("general", "General"), ("inspection", "Inspection"),
                  ("installation", "Installation"), ("oil_and_filter", "Oil and filter change"),
                  ("oil_only", "Oil change without filter"), ("overhaul_fill", "Fill after overhaul")),
    "property": (("dimension", "Dimension"), ("fluid_capacity", "Fluid capacity"), ("tolerance", "Tolerance"),
                 ("torque", "Torque")),
    "make": (("simmotors", "SimMotors (fictional)"),),
    "model": (("sim_one", "Sim One (fictional)"),),
}
FAIL_STEPS = ("tables", "functions", "seeds", "policies", "citations", "downgrade_citations", "downgrade_drop")


class KnowledgeMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().exec_driver_sql(sql)


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise KnowledgeMigrationError(f"forced failure at {step} (test hook)")


def _revoke_public_and_issuers(what: str) -> None:
    issuers = [r[0] for r in op.get_bind().execute(
        text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]
    for grantee in ("PUBLIC", *issuers):
        _exec(f"REVOKE ALL ON {what} FROM {grantee}")


def _lock_tables() -> None:
    """The existing tables this revision changes, locked first. No single order fits every request (0010), so under
    traffic this can deadlock; PostgreSQL then rolls one side back completely."""
    with as_owner(op.get_bind()):
        _exec(f"LOCK TABLE {S}.workspaces, {S}.vehicles, {S}.evidence_references IN ACCESS EXCLUSIVE MODE")


def _count(table: str, where: str = "true") -> int:
    """Rows counted as carvis_owner with forced RLS lifted for this transaction (the table stays locked to its end)."""
    with as_owner(op.get_bind()):
        _exec(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
        count = _scalar(f"SELECT count(*) FROM {S}.{table} WHERE {where}")
        _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
    return count


# --- Workspaces and vehicles (D-20) ------------------------------------------------------------------

EXISTING = [
    r"""ALTER TABLE carvis.workspaces ADD COLUMN synthetic boolean NOT NULL DEFAULT false""",
    r"""ALTER TABLE carvis.workspaces ADD CONSTRAINT workspaces_synthetic_shop
  CHECK (NOT synthetic OR kind = 'shop')""",
    r"""ALTER TABLE carvis.workspaces ADD CONSTRAINT workspaces_id_synthetic_key UNIQUE (id, synthetic)""",
]

# --- Tables ---------------------------------------------------------------------------------------

TABLE_DDL = [
    r"""CREATE TABLE carvis.brain_scopes (
  id uuid PRIMARY KEY DEFAULT carvis.uuid_v7(),
  kind text NOT NULL CONSTRAINT brain_scopes_kind_value CHECK (kind IN ('global', 'workspace')),
  workspace_id uuid NULL CONSTRAINT brain_scopes_workspace_key UNIQUE,
  synthetic boolean NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT brain_scopes_shape CHECK (CASE kind
    WHEN 'global' THEN workspace_id IS NULL AND NOT synthetic AND id = '00000000-0000-7000-8000-000000000001'
    ELSE workspace_id IS NOT NULL END),
  CONSTRAINT brain_scopes_id_synthetic_key UNIQUE (id, synthetic),
  CONSTRAINT brain_scopes_workspace_fk FOREIGN KEY (workspace_id, synthetic)
    REFERENCES carvis.workspaces (id, synthetic) ON DELETE RESTRICT
)""",
    r"""CREATE TABLE carvis.source_documents (
  id uuid PRIMARY KEY DEFAULT carvis.uuid_v7(),
  scope_id uuid NOT NULL,
  synthetic boolean NOT NULL,
  title text NOT NULL CONSTRAINT source_documents_title_value CHECK (char_length(title) BETWEEN 1 AND 300),
  publisher text NOT NULL CONSTRAINT source_documents_publisher_value CHECK (char_length(publisher) BETWEEN 1 AND 200),
  doc_type text NOT NULL CONSTRAINT source_documents_type_value
    CHECK (doc_type IN ('service_manual', 'specification_table')),
  provenance text NOT NULL CONSTRAINT source_documents_provenance_value
    CHECK (char_length(provenance) BETWEEN 1 AND 1000),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT source_documents_scope_fk FOREIGN KEY (scope_id, synthetic)
    REFERENCES carvis.brain_scopes (id, synthetic) ON DELETE RESTRICT,
  -- Lifted only by the source removal package: until a source can be removed completely, no real one is accepted, not
  -- even its title.
  CONSTRAINT source_documents_synthetic_only CHECK (synthetic)
)""",
    r"""CREATE TABLE carvis.source_rights (
  document_id uuid NOT NULL REFERENCES carvis.source_documents (id) ON DELETE RESTRICT,
  ordinal integer NOT NULL,
  basis text NOT NULL CONSTRAINT source_rights_basis_value
    CHECK (basis IN ('owned', 'licensed', 'permission', 'public_domain', 'synthetic')),
  reference text NOT NULL CONSTRAINT source_rights_reference_value CHECK (char_length(reference) BETWEEN 1 AND 300),
  allow_store boolean NOT NULL,
  allow_cloud_parse boolean NOT NULL,
  allow_external_model boolean NOT NULL,
  allow_excerpt boolean NOT NULL,
  created_at timestamptz NOT NULL,
  PRIMARY KEY (document_id, ordinal)
)""",
    r"""CREATE TABLE carvis.document_revisions (
  id uuid PRIMARY KEY DEFAULT carvis.uuid_v7(),
  document_id uuid NOT NULL REFERENCES carvis.source_documents (id) ON DELETE RESTRICT,
  label text NOT NULL CONSTRAINT document_revisions_label_value CHECK (char_length(label) BETWEEN 1 AND 100),
  sha256 text NOT NULL CONSTRAINT document_revisions_sha256_value CHECK (sha256 ~ '^[0123456789abcdef]{64}$'),
  media_type text NOT NULL CONSTRAINT document_revisions_media_value CHECK (char_length(media_type) BETWEEN 1 AND 100),
  page_count integer NULL CONSTRAINT document_revisions_pages_value CHECK (page_count BETWEEN 1 AND 100000),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT document_revisions_content_key UNIQUE (document_id, sha256),
  CONSTRAINT document_revisions_label_key UNIQUE (document_id, label)
)""",
    r"""CREATE TABLE carvis.source_fragments (
  id uuid PRIMARY KEY DEFAULT carvis.uuid_v7(),
  revision_id uuid NOT NULL REFERENCES carvis.document_revisions (id) ON DELETE RESTRICT,
  kind text NOT NULL CONSTRAINT source_fragments_kind_value
    CHECK (kind IN ('text', 'table', 'row', 'warning', 'figure')),
  page integer NULL CONSTRAINT source_fragments_page_value CHECK (page BETWEEN 1 AND 100000),
  section text NULL CONSTRAINT source_fragments_section_value CHECK (char_length(section) BETWEEN 1 AND 300),
  locator text NULL CONSTRAINT source_fragments_locator_value CHECK (char_length(locator) BETWEEN 1 AND 300),
  original_text text NOT NULL CONSTRAINT source_fragments_text_value
    CHECK (char_length(original_text) BETWEEN 1 AND 20000),
  parser text NOT NULL CONSTRAINT source_fragments_parser_value CHECK (char_length(parser) BETWEEN 1 AND 100),
  parser_version text NOT NULL CONSTRAINT source_fragments_parser_version_value
    CHECK (char_length(parser_version) BETWEEN 1 AND 100),
  created_at timestamptz NOT NULL DEFAULT now()
)""",
    r"""CREATE INDEX source_fragments_revision_idx ON carvis.source_fragments (revision_id)""",
    r"""CREATE TABLE carvis.vocabulary (
  kind text NOT NULL CONSTRAINT vocabulary_kind_value CHECK (kind IN ('component', 'tool', 'operation', 'property',
    'make', 'model', 'trim', 'engine', 'transmission', 'drivetrain', 'wheel_size', 'market', 'production_plant')),
  key text NOT NULL CONSTRAINT vocabulary_key_value
    CHECK (char_length(key) <= 100 AND
      key ~ '^[abcdefghijklmnopqrstuvwxyz0123456789]+([_.-][abcdefghijklmnopqrstuvwxyz0123456789]+)*$'),
  label text NOT NULL CONSTRAINT vocabulary_label_value CHECK (char_length(label) BETWEEN 1 AND 200),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (kind, key),
  -- A place is one of the four position axes, never part of a key; otherwise one fact would have two subjects.
  CONSTRAINT vocabulary_no_position CHECK (kind NOT IN ('component', 'operation', 'property') OR NOT
    string_to_array(translate(key, '.-', '__'), '_')
      && ARRAY['front', 'rear', 'left', 'right', 'upper', 'lower', 'inner', 'outer'])
)""",
    r"""CREATE TABLE carvis.evidence_records (
  id uuid PRIMARY KEY DEFAULT carvis.uuid_v7(),
  scope_id uuid NOT NULL,
  content text NOT NULL,
  -- Everything below is derived from scope_id and content by evidence_records_admit; supplied values are overwritten.
  synthetic boolean NOT NULL,
  digest text NOT NULL,
  kind text NOT NULL CONSTRAINT evidence_records_kind_value
    CHECK (kind IN ('specification', 'procedure', 'procedure_step', 'warning')),
  revision_id uuid NOT NULL REFERENCES carvis.document_revisions (id) ON DELETE RESTRICT,
  component text NULL, operation text NULL, property text NULL,
  axle text NULL CONSTRAINT evidence_records_axle_value CHECK (axle IN ('front', 'rear')),
  side text NULL CONSTRAINT evidence_records_side_value CHECK (side IN ('left', 'right')),
  level text NULL CONSTRAINT evidence_records_level_value CHECK (level IN ('upper', 'lower')),
  depth text NULL CONSTRAINT evidence_records_depth_value CHECK (depth IN ('inner', 'outer')),
  make text NOT NULL, model text NOT NULL, year_from smallint NOT NULL, year_to smallint NOT NULL,
  procedure_key text NULL CONSTRAINT evidence_records_procedure_key_value
    CHECK (char_length(procedure_key) BETWEEN 1 AND 100),
  created_at timestamptz NOT NULL,
  CONSTRAINT evidence_records_scope_fk FOREIGN KEY (scope_id, synthetic)
    REFERENCES carvis.brain_scopes (id, synthetic) ON DELETE RESTRICT,
  CONSTRAINT evidence_records_content_key UNIQUE (scope_id, digest),
  CONSTRAINT evidence_records_id_digest_key UNIQUE (id, digest),
  CONSTRAINT evidence_records_years CHECK (year_from BETWEEN 1900 AND 2100 AND year_to BETWEEN year_from AND 2100),
  CONSTRAINT evidence_records_subject CHECK (CASE kind
    WHEN 'specification' THEN num_nulls(component, operation, property) = 0
    WHEN 'procedure' THEN num_nulls(component, operation) = 0 AND property IS NULL
    WHEN 'warning' THEN component IS NOT NULL AND property IS NULL
    ELSE num_nonnulls(component, operation, property, axle, side, level, depth) = 0 END),
  -- Which procedure of its source revision a procedure or a step is part of.
  CONSTRAINT evidence_records_procedure CHECK ((kind IN ('procedure', 'procedure_step')) = (procedure_key IS NOT NULL)),
  -- The reserved make marks fictional evidence in both directions.
  CONSTRAINT evidence_records_synthetic_make CHECK (synthetic = (make = 'simmotors'))
)""",
    r"""CREATE INDEX evidence_records_subject_idx
  ON carvis.evidence_records (scope_id, component, operation, property)""",
    r"""CREATE TABLE carvis.evidence_dependencies (
  record_id uuid NOT NULL REFERENCES carvis.evidence_records (id) ON DELETE RESTRICT,
  ordinal integer NOT NULL,
  requires_id uuid NOT NULL REFERENCES carvis.evidence_records (id) ON DELETE RESTRICT,
  role text NOT NULL CONSTRAINT evidence_dependencies_role_value
    CHECK (role IN ('step', 'value', 'prerequisite', 'warning')),
  PRIMARY KEY (record_id, ordinal),
  CONSTRAINT evidence_dependencies_once UNIQUE (record_id, requires_id, role)
)""",
    r"""CREATE INDEX evidence_dependencies_requires_idx ON carvis.evidence_dependencies (requires_id)""",
]

# --- Functions and triggers -----------------------------------------------------------------------

FUNCTIONS = [
    r"""CREATE FUNCTION carvis.workspaces_synthetic_immutable() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  IF NEW.synthetic IS DISTINCT FROM OLD.synthetic OR NEW.id IS DISTINCT FROM OLD.id THEN
    RAISE EXCEPTION USING ERRCODE = '55000', CONSTRAINT = 'workspaces_synthetic_immutable',
      MESSAGE = 'a workspace cannot become synthetic or stop being synthetic';
  END IF;
  RETURN NEW;
END $fn$""",
    r"""CREATE TRIGGER workspaces_synthetic_immutable BEFORE UPDATE ON carvis.workspaces
  FOR EACH ROW EXECUTE FUNCTION carvis.workspaces_synthetic_immutable()""",
    # A synthetic workspace holds only fictional vehicles: no VIN, and the reserved make. A real car cannot be entered there.
    r"""CREATE FUNCTION carvis.vehicles_synthetic_identity() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  -- An invisible workspace is left to the row policy and the foreign key, which refuse it.
  IF (SELECT w.synthetic FROM carvis.workspaces AS w WHERE w.id = NEW.workspace_id)
     AND (NEW.vin IS NOT NULL OR pg_catalog.lower(NEW.make) <> 'simmotors') THEN
    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'vehicles_synthetic_identity',
      MESSAGE = 'vehicle refused: a synthetic workspace accepts only fictional vehicles without a VIN';
  END IF;
  RETURN NEW;
END $fn$""",
    r"""CREATE TRIGGER vehicles_synthetic_identity BEFORE INSERT OR UPDATE ON carvis.vehicles
  FOR EACH ROW EXECUTE FUNCTION carvis.vehicles_synthetic_identity()""",
    r"""CREATE FUNCTION carvis.brain_immutable() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  RAISE EXCEPTION USING ERRCODE = '55000', CONSTRAINT = 'brain_immutable', MESSAGE = 'Brain rows are immutable';
END $fn$""",
    # Text of a source may be stored only when its latest rights allow it. Once given, that right does not end in this
    # revision (source_rights_admit), so no text can outlive it.
    r"""CREATE FUNCTION carvis.brain_text_allowed(p_document uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
  SELECT COALESCE((SELECT r.allow_store FROM carvis.source_rights AS r WHERE r.document_id = p_document
                   ORDER BY r.ordinal DESC LIMIT 1), false)
$fn$""",
    r"""CREATE FUNCTION carvis.source_fragments_admit() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  IF NOT carvis.brain_text_allowed(
       (SELECT v.document_id FROM carvis.document_revisions AS v WHERE v.id = NEW.revision_id)) THEN
    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'source_fragments_storage_right',
      MESSAGE = 'fragment refused: the source may not be stored';
  END IF;
  RETURN NEW;
END $fn$""",
    r"""CREATE TRIGGER source_fragments_admit BEFORE INSERT ON carvis.source_fragments
  FOR EACH ROW EXECUTE FUNCTION carvis.source_fragments_admit()""",
    r"""CREATE FUNCTION carvis.source_rights_admit() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE v_synthetic boolean;
BEGIN
  SELECT d.synthetic INTO v_synthetic FROM carvis.source_documents AS d WHERE d.id = NEW.document_id;
  IF NOT FOUND OR (NEW.basis = 'synthetic') <> v_synthetic THEN
    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'source_rights_basis_partition',
      MESSAGE = 'rights refused: the synthetic basis is for synthetic documents only';
  END IF;
  -- Ending storage means removing the text everywhere, which the source removal package brings.
  IF NOT NEW.allow_store AND carvis.brain_text_allowed(NEW.document_id) THEN
    RAISE EXCEPTION USING ERRCODE = '55000', CONSTRAINT = 'source_rights_storage_kept',
      MESSAGE = 'rights refused: this revision cannot remove a stored source';
  END IF;
  NEW.ordinal := COALESCE((SELECT pg_catalog.max(r.ordinal) FROM carvis.source_rights AS r
                           WHERE r.document_id = NEW.document_id), 0) + 1;
  NEW.created_at := pg_catalog.now();
  RETURN NEW;
END $fn$""",
    r"""CREATE TRIGGER source_rights_admit BEFORE INSERT ON carvis.source_rights
  FOR EACH ROW EXECUTE FUNCTION carvis.source_rights_admit()""",
    r"""CREATE FUNCTION carvis.evidence_records_admit() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  c jsonb; subject jsonb; fits jsonb; item jsonb; pair record; target record;
  roles text[];
BEGIN
  IF pg_catalog.octet_length(NEW.content) > 32768
     OR NOT COALESCE(NEW.content IS JSON OBJECT WITH UNIQUE KEYS, false) THEN
    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'evidence_records_content_form',
      MESSAGE = 'evidence refused: content is not one JSON object with unique keys of at most 32 KB';
  END IF;
  c := NEW.content::jsonb;
  IF c ->> 'schema' IS DISTINCT FROM 'carvis-evidence/1'
     OR pg_catalog.jsonb_typeof(c -> 'requires') IS DISTINCT FROM 'array'
     OR pg_catalog.jsonb_typeof(c -> 'body') IS DISTINCT FROM 'object'
     OR pg_catalog.jsonb_typeof(c -> 'unresolved') IS DISTINCT FROM 'array'
     OR pg_catalog.jsonb_array_length(c -> 'requires') > 64 THEN
    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'evidence_records_content_schema',
      MESSAGE = 'evidence refused: content does not follow carvis-evidence/1';
  END IF;
  subject := COALESCE(NULLIF(c -> 'subject', 'null'), '{}');
  fits := COALESCE(NULLIF(c -> 'applicability', 'null'), '{}');

  NEW.synthetic := (SELECT s.synthetic FROM carvis.brain_scopes AS s WHERE s.id = NEW.scope_id);
  NEW.digest := pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(NEW.content, 'UTF8')), 'hex');
  NEW.kind := c ->> 'kind';
  NEW.revision_id := (c #>> '{source,revision_id}')::uuid;
  NEW.component := subject ->> 'component';
  NEW.operation := subject ->> 'operation';
  NEW.property := subject ->> 'property';
  NEW.axle := subject ->> 'axle';
  NEW.side := subject ->> 'side';
  NEW.level := subject ->> 'level';
  NEW.depth := subject ->> 'depth';
  NEW.make := fits ->> 'make';
  NEW.model := fits ->> 'model';
  NEW.year_from := (fits ->> 'year_from')::smallint;
  NEW.year_to := (fits ->> 'year_to')::smallint;
  NEW.procedure_key := CASE WHEN NEW.kind IN ('procedure', 'procedure_step') THEN c #>> '{body,procedure_key}' END;
  NEW.created_at := pg_catalog.now();

  -- Every key is in the vocabulary under its kind.
  FOR pair IN
    SELECT k.kind, subject ->> k.kind AS key
      FROM pg_catalog.unnest(ARRAY['component', 'operation', 'property']) AS k(kind)
    UNION ALL
    SELECT k.kind, fits ->> k.kind
      FROM pg_catalog.unnest(ARRAY['make', 'model', 'trim', 'engine', 'transmission', 'drivetrain', 'wheel_size',
                                   'market', 'production_plant']) AS k(kind)
    UNION ALL
    SELECT 'tool', t.key
      FROM pg_catalog.jsonb_array_elements_text(COALESCE(NULLIF(c #> '{body,tools}', 'null'), '[]')) AS t(key)
  LOOP
    IF (pair.key IS NOT NULL OR pair.kind = 'tool') AND NOT EXISTS (
         SELECT 1 FROM carvis.vocabulary AS v WHERE v.kind = pair.kind AND v.key = pair.key) THEN
      RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'evidence_records_vocabulary',
        MESSAGE = 'evidence refused: a key is not in the vocabulary';
    END IF;
  END LOOP;
  -- The source is in the record's own scope, and every fragment is of that revision.
  IF NEW.revision_id IS NOT NULL THEN
    IF NOT EXISTS (SELECT 1 FROM carvis.document_revisions AS r
                   JOIN carvis.source_documents AS d ON d.id = r.document_id
                   WHERE r.id = NEW.revision_id AND d.scope_id = NEW.scope_id)
       OR pg_catalog.jsonb_typeof(c #> '{source,fragment_ids}') IS DISTINCT FROM 'array'
       OR pg_catalog.jsonb_array_length(c #> '{source,fragment_ids}') NOT BETWEEN 1 AND 16
       OR EXISTS (SELECT 1 FROM pg_catalog.jsonb_array_elements_text(c #> '{source,fragment_ids}') AS f(id)
                  WHERE NOT EXISTS (SELECT 1 FROM carvis.source_fragments AS x
                                    WHERE x.id = f.id::uuid AND x.revision_id = NEW.revision_id)) THEN
      RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'evidence_records_source_scope',
        MESSAGE = 'evidence refused: the source is not in this scope';
    END IF;
    IF NOT carvis.brain_text_allowed(
         (SELECT v.document_id FROM carvis.document_revisions AS v WHERE v.id = NEW.revision_id)) THEN
      RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'evidence_records_storage_right',
        MESSAGE = 'evidence refused: the source may not be stored';
    END IF;
  END IF;

  -- Every requirement exists already (so there are no cycles), is in the same scope, and has the kind its role needs.
  roles := CASE NEW.kind WHEN 'procedure' THEN ARRAY['step', 'value', 'prerequisite', 'warning']
                         WHEN 'procedure_step' THEN ARRAY['value', 'warning']
                         WHEN 'warning' THEN ARRAY['value'] ELSE ARRAY[]::text[] END;
  FOR item IN SELECT e.value FROM pg_catalog.jsonb_array_elements(c -> 'requires') AS e LOOP
    SELECT r.kind, r.scope_id, r.revision_id, r.procedure_key INTO target FROM carvis.evidence_records AS r
      WHERE r.id = (item ->> 'evidence_id')::uuid;
    IF NOT FOUND OR target.scope_id <> NEW.scope_id OR NOT COALESCE(item ->> 'role' = ANY (roles), false)
       OR NOT (CASE item ->> 'role' WHEN 'step' THEN target.kind = 'procedure_step'
                                    WHEN 'value' THEN target.kind = 'specification'
                                    WHEN 'warning' THEN target.kind = 'warning'
                                    ELSE target.kind IN ('specification', 'procedure') END) THEN
      RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'evidence_records_requires',
        MESSAGE = 'evidence refused: a required record is missing, in another scope or of the wrong kind';
    END IF;
    -- A step belongs to one procedure of one revision. Steps of two procedures can never be combined.
    IF item ->> 'role' = 'step'
       AND (target.revision_id, target.procedure_key) IS DISTINCT FROM (NEW.revision_id, NEW.procedure_key) THEN
      RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'evidence_records_one_procedure',
        MESSAGE = 'evidence refused: a step is of another procedure or another revision';
    END IF;
  END LOOP;
  RETURN NEW;
END $fn$""",
    r"""CREATE TRIGGER evidence_records_admit BEFORE INSERT ON carvis.evidence_records
  FOR EACH ROW EXECUTE FUNCTION carvis.evidence_records_admit()""",
    r"""CREATE FUNCTION carvis.evidence_records_link() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  INSERT INTO carvis.evidence_dependencies (record_id, ordinal, requires_id, role)
    SELECT NEW.id, e.n, (e.value ->> 'evidence_id')::uuid, e.value ->> 'role'
    FROM pg_catalog.jsonb_array_elements(NEW.content::jsonb -> 'requires') WITH ORDINALITY AS e(value, n);
  RETURN NULL;
END $fn$""",
    r"""CREATE TRIGGER evidence_records_link AFTER INSERT ON carvis.evidence_records
  FOR EACH ROW EXECUTE FUNCTION carvis.evidence_records_link()""",
    r"""CREATE FUNCTION carvis.evidence_dependencies_admit() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  IF NOT EXISTS (
      SELECT 1 FROM carvis.evidence_records AS r WHERE r.id = NEW.record_id AND NEW.ordinal >= 1
        AND (r.content::jsonb #>> ARRAY['requires', (NEW.ordinal - 1)::text, 'evidence_id'])::uuid = NEW.requires_id
        AND r.content::jsonb #>> ARRAY['requires', (NEW.ordinal - 1)::text, 'role'] = NEW.role) THEN
    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'evidence_dependencies_derived',
      MESSAGE = 'dependency refused: it is not an entry of its record';
  END IF;
  RETURN NEW;
END $fn$""",
    r"""CREATE TRIGGER evidence_dependencies_admit BEFORE INSERT ON carvis.evidence_dependencies
  FOR EACH ROW EXECUTE FUNCTION carvis.evidence_dependencies_admit()""",
    # Scope of a conversation's workspace. Runs as the caller, so a workspace that is not theirs gives nothing.
    r"""CREATE FUNCTION carvis.brain_scope_ids(p_workspace uuid) RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
  SELECT s.id FROM carvis.workspaces AS w
    JOIN carvis.brain_scopes AS s ON s.workspace_id = w.id OR (s.kind = 'global' AND NOT w.synthetic)
    WHERE w.id = p_workspace
$fn$""",
]

# --- Policies and grants --------------------------------------------------------------------------

# A child is visible exactly when its parent is: each subquery runs under the parent's own policy.
POLICIES = [
    r"""CREATE POLICY brain_scopes_read ON carvis.brain_scopes FOR SELECT TO carvis_app USING (
  nullif(current_setting('app.user_id', true), '') IS NOT NULL
  AND (kind = 'global' OR workspace_id = ANY (nullif(current_setting('app.workspace_ids', true), '')::uuid[])))""",
    r"""CREATE POLICY source_documents_read ON carvis.source_documents FOR SELECT TO carvis_app
  USING (EXISTS (SELECT 1 FROM carvis.brain_scopes AS p WHERE p.id = scope_id))""",
    r"""CREATE POLICY source_rights_read ON carvis.source_rights FOR SELECT TO carvis_app
  USING (EXISTS (SELECT 1 FROM carvis.source_documents AS p WHERE p.id = document_id))""",
    r"""CREATE POLICY document_revisions_read ON carvis.document_revisions FOR SELECT TO carvis_app
  USING (EXISTS (SELECT 1 FROM carvis.source_documents AS p WHERE p.id = document_id))""",
    r"""CREATE POLICY source_fragments_read ON carvis.source_fragments FOR SELECT TO carvis_app
  USING (EXISTS (SELECT 1 FROM carvis.document_revisions AS p WHERE p.id = revision_id))""",
    r"""CREATE POLICY vocabulary_read ON carvis.vocabulary FOR SELECT TO carvis_app
  USING (nullif(current_setting('app.user_id', true), '') IS NOT NULL)""",
    r"""CREATE POLICY evidence_records_read ON carvis.evidence_records FOR SELECT TO carvis_app
  USING (EXISTS (SELECT 1 FROM carvis.brain_scopes AS p WHERE p.id = scope_id))""",
    r"""CREATE POLICY evidence_dependencies_read ON carvis.evidence_dependencies FOR SELECT TO carvis_app
  USING (EXISTS (SELECT 1 FROM carvis.evidence_records AS p WHERE p.id = record_id))""",
]

GRANTS = [
    r"""GRANT SELECT ON carvis.brain_scopes, carvis.source_documents, carvis.document_revisions,
  carvis.source_fragments, carvis.vocabulary, carvis.evidence_records, carvis.evidence_dependencies TO carvis_app""",
    # Not ``reference``, which can name a contract or a person.
    r"""GRANT SELECT (document_id, ordinal, basis, allow_store, allow_cloud_parse, allow_external_model, allow_excerpt,
  created_at) ON carvis.source_rights TO carvis_app""",
    r"""GRANT EXECUTE ON FUNCTION carvis.brain_scope_ids(uuid) TO carvis_app""",
]

# --- Citations ------------------------------------------------------------------------------------

CITATION_ANCHOR = "  NEW.id := carvis.uuid_v7();\n"
CITATION_CHECK = """\
  -- 0011: the record is one this conversation's workspace may use. One refusal for an unknown record, another
  -- digest, another shop's record and the other partition, before the foreign key, which ignores row security.
  IF NOT EXISTS (SELECT 1 FROM carvis.evidence_records AS r WHERE r.id = NEW.evidence_id AND r.digest = NEW.digest
                 AND r.scope_id IN (SELECT carvis.brain_scope_ids(v_turn.workspace_id))) THEN
    RAISE EXCEPTION USING ERRCODE = '23503', CONSTRAINT = 'evidence_references_evidence_visible',
      MESSAGE = 'reference refused: evidence not found';
  END IF;
"""
CITATION_KEY = "evidence_references_evidence_fk"


def _citation_function_0008() -> str:
    """0008's ``evidence_references_admit``, which this revision extends and its downgrade restores."""
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("history_0008", Path(__file__).with_name("0008_history.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.EVIDENCE_REFERENCES_ADMIT.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


def _with_citation_check(function: str) -> str:
    if function.count(CITATION_ANCHOR) != 1:
        raise KnowledgeMigrationError("evidence_references_admit() of 0008 does not have the expected shape.")
    return function.replace(CITATION_ANCHOR, CITATION_CHECK + CITATION_ANCHOR)


# --- Upgrade --------------------------------------------------------------------------------------

def _names(catalog: str, schema_column: str, name_column: str, names: list[str]) -> list[str]:
    # Catalog joins, not to_regclass: that needs USAGE on the schema, which the migration login lacks.
    return [r[0] for r in op.get_bind().execute(text(
        f"SELECT o.{name_column} FROM pg_catalog.{catalog} o "
        f"JOIN pg_catalog.pg_namespace n ON n.oid = o.{schema_column} "
        f"WHERE n.nspname = :s AND o.{name_column} = ANY(:names) ORDER BY 1"), {"s": S, "names": names})]


def _preflight(citation_function: str) -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise KnowledgeMigrationError(f"Revision {down_revision} must be the current revision.")
    routines = [routine.split("(")[0] for routine in ROUTINES]
    for kind, existing in (("relation", _names("pg_class", "relnamespace", "relname", list(TABLES))),
                           ("type", _names("pg_type", "typnamespace", "typname", list(TABLES))),
                           ("function", _names("pg_proc", "pronamespace", "proname", routines))):
        if existing:
            raise KnowledgeMigrationError(f"A {kind} named {S}.{existing[0]} already exists; refusing to adopt it.")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
               "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = :s "
               "AND c.relname = 'workspaces' AND a.attname = 'synthetic' AND NOT a.attisdropped", s=S):
        raise KnowledgeMigrationError(f"{S}.workspaces.synthetic already exists; refusing to adopt it.")
    if _scalar("SELECT p.prosrc FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
               "WHERE n.nspname = :s AND p.proname = 'evidence_references_admit' AND p.pronargs = 0",
               s=S) != citation_function.split("$fn$")[1]:
        raise KnowledgeMigrationError(f"{S}.evidence_references_admit() is not the function of 0008; refusing to "
                                      "replace it.")
    if _count("evidence_references"):
        raise KnowledgeMigrationError("evidence_references contains rows, which no release of this version writes; "
                                      "stop and review them before migrating.")


def upgrade() -> None:
    citation_function = _citation_function_0008()
    _lock_tables()
    _preflight(citation_function)
    with as_owner(op.get_bind()):
        for statement in EXISTING + TABLE_DDL:
            _exec(statement)
        _maybe_fail("tables")
        for statement in FUNCTIONS:
            _exec(statement)
        for table in TABLES:
            _exec(f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {S}.{table} FOR EACH ROW "
                  f"EXECUTE FUNCTION {S}.brain_immutable()")
            _exec(f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {S}.{table} FOR EACH STATEMENT "
                  f"EXECUTE FUNCTION {S}.brain_immutable()")
        for routine in ROUTINES:
            _revoke_public_and_issuers(f"FUNCTION {S}.{routine}")
        _maybe_fail("functions")
        # Before row security is forced on the owner.
        _exec(f"INSERT INTO {S}.brain_scopes (id, kind, synthetic) VALUES ('{GLOBAL_SCOPE}', 'global', false)")
        for kind, entries in VOCABULARY.items():
            for key, label in entries:
                _exec(f"INSERT INTO {S}.vocabulary (kind, key, label) VALUES ('{kind}', '{key}', '{label}')")
        _maybe_fail("seeds")
        for table in TABLES:
            _exec(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
            _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
            _revoke_public_and_issuers(f"TABLE {S}.{table}")
            # A table's row type has a NULL ACL, which grants PUBLIC USAGE.
            _revoke_public_and_issuers(f"TYPE {S}.{table}")
        for statement in POLICIES + GRANTS:
            _exec(statement)
        _maybe_fail("policies")
        _exec(_with_citation_check(citation_function))
        _exec(f"ALTER TABLE {S}.evidence_references ADD CONSTRAINT {CITATION_KEY} FOREIGN KEY (evidence_id, digest) "
              f"REFERENCES {S}.evidence_records (id, digest) ON DELETE RESTRICT")
        _maybe_fail("citations")
    _check_catalog(revision)


def _check_catalog(target: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise KnowledgeMigrationError("Catalog check failed: " + ", ".join(found))


# --- Downgrade ------------------------------------------------------------------------------------

def downgrade() -> None:
    _lock_tables()
    seeded = ", ".join(f"('{kind}', '{key}')" for kind, entries in VOCABULARY.items() for key, _ in entries)
    for table in TABLES:
        seeds = {"brain_scopes": f"id <> '{GLOBAL_SCOPE}'", "vocabulary": f"(kind, key) NOT IN ({seeded})"}
        if _count(table, seeds.get(table, "true")):
            raise KnowledgeMigrationError(f"{table} contains rows; refusing to drop them (doc 08: no data-destroying "
                                          "DDL without a preflight and a verified backup).")
    if _count("workspaces", "synthetic"):
        raise KnowledgeMigrationError("A synthetic workspace exists; without its marker it would become a real one.")
    with as_owner(op.get_bind()):
        _exec(f"ALTER TABLE {S}.evidence_references DROP CONSTRAINT {CITATION_KEY}")
        _exec(_citation_function_0008())
        _maybe_fail("downgrade_citations")
        _exec(f"DROP TRIGGER vehicles_synthetic_identity ON {S}.vehicles")
        _exec(f"DROP TRIGGER workspaces_synthetic_immutable ON {S}.workspaces")
        # A policy on one table reads the one above it, and brain_scope_ids reads brain_scopes.
        for table in reversed(TABLES):
            _exec(f"DROP TABLE {S}.{table}")
        for routine in reversed(ROUTINES):
            _exec(f"DROP FUNCTION {S}.{routine}")
        _exec(f"ALTER TABLE {S}.workspaces DROP CONSTRAINT workspaces_id_synthetic_key, "
              "DROP CONSTRAINT workspaces_synthetic_shop, DROP COLUMN synthetic")
        _maybe_fail("downgrade_drop")
    _check_catalog(down_revision)
