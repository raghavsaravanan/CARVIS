# ci-shard: db-9
"""M2 B7a-1: migration 0011 (knowledge tables, the synthetic partition, citations) and its catalog rules.

Each test names the group of the B7a-1 design that it proves (section 8). Catalog drift is applied by the superuser in a
transaction that is rolled back. Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import pytest

from db.catalog import BRAIN_CONSTRAINTS, BRAIN_FUNCTIONS, BRAIN_TABLES, EXACT_POLICIES, HISTORY_TRIGGERS, SYNTHETIC_TRIGGERS
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import violations
from tests.test_b4_migration import admin
from tests.test_b5a_migration import bodies
from tests.test_b6_migration import schema
from tests.test_b6b_migration import drifts

HEAD = "0011_knowledge"
PREVIOUS = "0010_transcript_isolation"
CITE = "carvis.evidence_references_admit()"
VERSIONS = Path(__file__).resolve().parents[1] / "migrations" / "versions"


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def previous(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    return migrator


def migration():
    spec = importlib.util.spec_from_file_location("knowledge_0011", VERSIONS / f"{HEAD}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- migration (T-MIG) -----------------------------------------------------------------------------------------------

def test_round_trip_and_catalog(scratch, previous):
    """0010 → 0011 → 0010 → 0011 as a login that is not a superuser: the same catalog each way; of the older objects
    only ``workspaces``, ``vehicles`` and ``evidence_references`` change, by additions and one function's new check."""
    before, code = schema(scratch.db_admin), bodies(scratch)
    ok(run_alembic(previous, "upgrade", HEAD))
    after, changed = schema(scratch.db_admin), bodies(scratch)
    assert violations(scratch.db_admin) == []
    for kind in ("triggers", "constraints", "policies", "routines", "indexes", "columns"):
        assert [row for row in before[kind] if row not in after[kind]] == [], kind
    assert {name for name in code if changed[name] != code[name]} == {CITE}
    new, module = changed[CITE], migration()
    assert set(changed) - set(code) == {f"carvis.{routine}" for routine in module.ROUTINES}
    assert {r[0] for r in after["columns"]} - {r[0] for r in before["columns"]} == set(module.TABLES) == set(BRAIN_TABLES)
    assert new.replace(module.CITATION_CHECK, "") == code[CITE] and new != code[CITE]
    added = {row[0].split(".")[-1]: row[1] for row in after["constraints"] if row not in before["constraints"]
             and row[0].split(".")[-1] not in BRAIN_TABLES}
    assert set(added) == {"workspaces", "evidence_references"}
    assert {row[0] for row in after["triggers"] if row not in before["triggers"]} == {
        *BRAIN_TABLES, "vehicles", "workspaces"}
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and bodies(scratch) == code and violations(scratch.db_admin) == []
    ok(run_alembic(previous, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after and bodies(scratch) == changed


def test_round_trip_as_a_superuser(scratch):
    ok(run_alembic(scratch.db_admin, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    ok(run_alembic(scratch.db_admin, "downgrade", "base"))
    assert admin(scratch, "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'carvis%'") == [(0,)]


def test_existing_workspaces_become_ordinary_ones(scratch, previous):
    workspace = str(uuid.uuid4())
    _sql(scratch.db_admin, f"INSERT INTO carvis.workspaces (id, kind, name) VALUES ('{workspace}', 'shop', 'S')")
    ok(run_alembic(previous, "upgrade", HEAD))
    assert admin(scratch, "SELECT id::text, synthetic FROM carvis.workspaces") == [(workspace, False)]
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert admin(scratch, "SELECT id::text FROM carvis.workspaces") == [(workspace,)]


def test_a_forced_failure_at_each_step_changes_nothing(scratch, previous):
    """Both directions; the hook is ignored outside ``local``."""
    before, code = schema(scratch.db_admin), bodies(scratch)
    steps = migration().FAIL_STEPS
    for step in (s for s in steps if not s.startswith("downgrade")):
        result = run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == before and bodies(scratch) == code, step
    ok(run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="production", CARVIS_TEST_FAIL_AT="tables"))
    after, code = schema(scratch.db_admin), bodies(scratch)
    for step in (s for s in steps if s.startswith("downgrade")):
        result = run_alembic(previous, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == after and bodies(scratch) == code, step


def test_the_upgrade_stops_at_anything_it_does_not_know(scratch, previous):
    """An existing table, type, function or column, a changed citation function and a stray citation refuse the upgrade,
    which changes nothing. The lists of names are complete (``test_round_trip_and_catalog``). The citation is found
    although row security is forced on its table, where a plain count by the owner sees none."""
    body = admin(scratch, f"SELECT pg_get_functiondef('{CITE}'::regprocedure)")[0][0]
    last = BRAIN_TABLES[-1]
    cases = [
        (f"CREATE TABLE carvis.{last} (id int)", f"DROP TABLE carvis.{last}", f"relation named carvis.{last}"),
        ("CREATE TYPE carvis.vocabulary AS ENUM ('a')", "DROP TYPE carvis.vocabulary", "type named carvis.vocabulary"),
        ("CREATE FUNCTION carvis.brain_scope_ids(text) RETURNS int LANGUAGE sql AS 'SELECT 1'",
         "DROP FUNCTION carvis.brain_scope_ids(text)", "function named carvis.brain_scope_ids"),
        ("ALTER TABLE carvis.workspaces ADD COLUMN synthetic boolean",
         "ALTER TABLE carvis.workspaces DROP COLUMN synthetic",
         "workspaces.synthetic already exists"),
        (body.replace("RETURN NEW;", "RETURN NEW; -- changed"), body, "is not the function of 0008"),
        ("BEGIN; SET LOCAL session_replication_role = replica; INSERT INTO carvis.evidence_references (workspace_id, "
         "conversation_id, turn_id, evidence_id, state_version, digest, ordinal) VALUES (gen_random_uuid(), "
         "gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 1, repeat('a', 64), 1); COMMIT",
         "BEGIN; SET LOCAL session_replication_role = replica; DELETE FROM carvis.evidence_references; COMMIT",
         "evidence_references contains rows"),
    ]
    for setup, undo, message in cases:
        _sql(scratch.db_admin, setup)
        before = schema(scratch.db_admin)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0 and message in result.stderr, (message, result.stderr[-600:])
        assert schema(scratch.db_admin) == before
        _sql(scratch.db_admin, undo)
    ok(run_alembic(previous, "upgrade", HEAD))


def test_the_downgrade_refuses_rows_and_synthetic_workspaces(scratch, head):
    """Each kind of row alone, inserted with triggers and keys off. The seeds do not stop it."""
    any_id = "gen_random_uuid()"
    rows = {
        "brain_scopes": f"(kind, workspace_id, synthetic) VALUES ('workspace', {any_id}, false)",
        "source_documents": "(scope_id, synthetic, title, publisher, doc_type, provenance) VALUES "
                            f"({any_id}, true, 'T', 'P', 'service_manual', 'x')",
        "source_rights": "(document_id, ordinal, basis, reference, allow_store, allow_cloud_parse, allow_external_model, "
                         f"allow_excerpt, created_at) VALUES ({any_id}, 1, 'synthetic', 'r', true, true, true, true, "
                         "now())",
        "document_revisions": "(document_id, label, sha256, media_type) VALUES "
                              f"({any_id}, '1', repeat('a', 64), 'text/plain')",
        "source_fragments": "(revision_id, kind, original_text, parser, parser_version) VALUES "
                            f"({any_id}, 'text', 'x', 'p', '1')",
        "vocabulary": "(kind, key, label) VALUES ('tool', 'hammer', 'Hammer')",
        "evidence_records": "(scope_id, content, synthetic, digest, kind, revision_id, component, make, model, "
                            f"year_from, year_to, created_at) VALUES ({any_id}, 'x', false, 'd', 'warning', {any_id}, "
                            "'c', 'm', 'n', 2020, 2020, now())",
        "evidence_dependencies": f"(record_id, ordinal, requires_id, role) VALUES ({any_id}, 1, {any_id}, 'value')"}
    assert set(rows) == set(BRAIN_TABLES)
    cases = [(f"carvis.{table}", values, f"{table} contains rows") for table, values in rows.items()]
    cases.append(("carvis.workspaces", "(id, kind, name, synthetic) VALUES (gen_random_uuid(), 'shop', 'S', true)",
                  "synthetic workspace exists"))
    off = "SET LOCAL session_replication_role = replica"
    for table, values, message in cases:
        seeds = {str(row) for row in admin(scratch, f"SELECT * FROM {table}")}
        _sql(scratch.db_admin, "BEGIN", off, f"INSERT INTO {table} {values}", "COMMIT")
        before = schema(scratch.db_admin)
        result = run_alembic(head, "downgrade", PREVIOUS)
        assert result.returncode != 0 and message in result.stderr, (message, result.stderr[-600:])
        assert schema(scratch.db_admin) == before
        _sql(scratch.db_admin, "BEGIN", off, f"DELETE FROM {table} WHERE ctid = (SELECT max(ctid) FROM {table})",
             "COMMIT")
        assert {str(row) for row in admin(scratch, f"SELECT * FROM {table}")} == seeds
    ok(run_alembic(head, "downgrade", PREVIOUS))


def test_the_seeds_are_the_reviewed_list(scratch, head):
    """T-KEY: the global scope, and 21 keys. One entry per fact: no key contains a place."""
    assert admin(scratch, "SELECT id::text, kind, workspace_id, synthetic FROM carvis.brain_scopes") == [
        ("00000000-0000-7000-8000-000000000001", "global", None, False)]
    seeded: dict[str, set[str]] = {}
    for kind, key in admin(scratch, "SELECT kind, key FROM carvis.vocabulary"):
        seeded.setdefault(kind, set()).add(key)
    assert seeded == {
        "component": {"camber_fastener", "engine_oil", "intake_manifold_fastener", "oil_drain_plug", "oil_filter",
                      "suspension_height", "wheel_fastener"},
        "operation": {"alignment", "general", "inspection", "installation", "oil_and_filter", "oil_only",
                      "overhaul_fill"},
        "property": {"dimension", "fluid_capacity", "tolerance", "torque"},
        "make": {"simmotors"}, "model": {"sim_one"}}


# --- the catalog (T-KEY, T-CAT-2) ------------------------------------------------------------------------------------

def test_every_drift_of_the_barrier_and_the_partition_is_reported(scratch, head):
    """Each pinned constraint dropped, NOT VALID or weaker; each trigger on the older tables missing, off or changed."""
    keys = {name: definition for (_, name), definition in BRAIN_CONSTRAINTS.items()}
    cases = []
    for (table, name), definition in BRAIN_CONSTRAINTS.items():
        drop, found = f"ALTER TABLE carvis.{table} DROP CONSTRAINT {name}", [f"brain_constraint:{table}:{name}"]
        cases += [([drop], found),
                  ([drop, f"ALTER TABLE carvis.{table} ADD CONSTRAINT {name} {definition} NOT VALID"], found)]
        weaker = "CHECK (true)" if definition.startswith("CHECK") else definition.replace("RESTRICT", "CASCADE")
        cases.append(([drop, f"ALTER TABLE carvis.{table} ADD CONSTRAINT {name} {weaker}"], found))
        cases.append(([drop, f"ALTER TABLE carvis.{table} ADD CONSTRAINT {name} {definition}"], []))
    assert len(keys) == 8
    for table, name, function, *_ in SYNTHETIC_TRIGGERS:
        drop = f"DROP TRIGGER {name} ON carvis.{table}"
        cases += [([drop], [f"synthetic_trigger_missing:{table}:{name}"]),
                  ([f"ALTER TABLE carvis.{table} DISABLE TRIGGER {name}"], [f"synthetic_trigger:{table}:{name}"]),
                  ([drop, f"CREATE TRIGGER {name} BEFORE INSERT ON carvis.{table} FOR EACH ROW EXECUTE FUNCTION "
                          f"carvis.{function}()"], [f"synthetic_trigger:{table}:{name}"])]
    cases.append((["CREATE TRIGGER extra BEFORE INSERT ON carvis.workspaces FOR EACH ROW EXECUTE FUNCTION "
                   "carvis.brain_immutable()"], ["unexpected_trigger:workspaces:extra"]))
    drifts(scratch, cases)


def test_every_drift_of_a_knowledge_table_is_reported(scratch, head):
    """Forced RLS by name, policies, triggers, privileges and the scope function's ACL."""
    function = "carvis.brain_scope_ids(pg_catalog.uuid)"
    cases = [([f"GRANT EXECUTE ON FUNCTION carvis.brain_scope_ids(uuid) TO {role}"], [f"routine_acl:{function}"])
             for role in ("carvis_worker", "carvis_provisioner")]
    cases.append((["REVOKE EXECUTE ON FUNCTION carvis.brain_scope_ids(uuid) FROM carvis_app"],
                  [f"routine_acl:{function}"]))
    cases.append((["GRANT SELECT (reference) ON carvis.source_rights TO carvis_app"],
                  ["table_privileges:carvis_app:source_rights"]))
    for table in BRAIN_TABLES:
        policy = f"{table}_read"
        assert (table, policy) in EXACT_POLICIES
        cases += [
            ([f"ALTER TABLE carvis.{table} NO FORCE ROW LEVEL SECURITY"], [f"rls_not_forced:{table}"]),
            ([f"ALTER TABLE carvis.{table} DISABLE ROW LEVEL SECURITY"], [f"rls_not_forced:{table}"]),
            ([f"GRANT INSERT ON carvis.{table} TO carvis_app"], [f"table_privileges:carvis_app:{table}"]),
            ([f"GRANT SELECT ON carvis.{table} TO carvis_worker"], [f"table_privileges:carvis_worker:{table}"]),
            ([f"GRANT SELECT ON carvis.{table} TO PUBLIC"], [f"public_or_issuer_relation:carvis.{table}"]),
            ([f"DROP POLICY {policy} ON carvis.{table}"], [f"policy_missing:{table}:{policy}"]),
            ([f"ALTER POLICY {policy} ON carvis.{table} USING (true)"], [f"policy:{table}:{policy}"]),
            ([f"CREATE POLICY extra ON carvis.{table} FOR SELECT TO carvis_app USING (true)"],
             [f"unexpected_policy:{table}:extra"])]
    for table, name, *_ in HISTORY_TRIGGERS:
        if table in BRAIN_TABLES:
            cases += [([f"DROP TRIGGER {name} ON carvis.{table}"], [f"history_trigger_missing:{table}:{name}"]),
                      ([f"ALTER TABLE carvis.{table} DISABLE TRIGGER {name}"], [f"history_trigger:{table}:{name}"])]
    drifts(scratch, cases)


def test_every_drift_of_a_knowledge_function_is_reported(scratch, head):
    """Every function that 0011 creates or replaces is pinned: its body, definer flag, volatility and settings."""
    assert {signature.split("(")[0] for signature in BRAIN_FUNCTIONS} == \
        {f"carvis.{routine.split('(')[0]}" for routine in (*migration().ROUTINES, CITE.removeprefix("carvis."))}
    cases = []
    for signature in BRAIN_FUNCTIONS:
        name, found = signature.replace("pg_catalog.", ""), [f"brain_function:{signature}"]
        body = admin(scratch, f"SELECT pg_get_functiondef('{name}'::regprocedure)")[0][0]
        changed = body.replace("$function$", "$function$ ", 1)
        assert changed != body
        cases += [([changed], found), ([f"ALTER FUNCTION {name} COST 7"], []),
                  ([f"ALTER FUNCTION {name} SET search_path = carvis"], found)]
    scope = "carvis.brain_scope_ids(pg_catalog.uuid)"
    cases += [(["ALTER FUNCTION carvis.brain_scope_ids(uuid) VOLATILE"], [f"brain_function:{scope}"]),
              (["ALTER FUNCTION carvis.brain_scope_ids(uuid) SECURITY DEFINER"],
               [f"brain_function:{scope}", f"definer_not_allowed:{scope}"])]
    drifts(scratch, cases)


def test_parts_of_the_revision_alone_are_reported(scratch, previous):
    """At 0010 nothing of 0011 is accepted early, and at 0011 no table may be missing."""
    trigger = "CREATE FUNCTION carvis.t() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END'"
    closed = ["REVOKE ALL ON FUNCTION carvis.t() FROM PUBLIC"]
    cases = [([trigger, *closed, f"CREATE TRIGGER {name} BEFORE INSERT ON carvis.{table} FOR EACH ROW EXECUTE FUNCTION "
               "carvis.t()"], [f"unexpected_trigger:{table}:{name}"]) for table, name, *_ in SYNTHETIC_TRIGGERS]
    drifts(scratch, cases)
    ok(run_alembic(previous, "upgrade", HEAD))
    drifts(scratch, [(["DROP TABLE carvis.evidence_dependencies"], ["brain_table_missing:evidence_dependencies"])])
