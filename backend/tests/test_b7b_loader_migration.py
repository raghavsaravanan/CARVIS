# ci-shard: db-3
"""M2 B7b-1: migration 0015 and its catalog rules (T-MIG of the design's section 6). Drift is applied by the superuser in a
transaction that is rolled back. Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import json
import uuid

import pytest

from brain.entries import load, main, new_id
from db.catalog import BEFORE_MODEL, LOADER_POLICIES, LOADER_TABLE_PRIVILEGES, OWNER_TRIGGERS
from db.roles import LOADER_ROLE, MARKER_0015
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, members_of, migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import violations
from tests.test_b4_migration import admin
from tests.test_b5a_migration import bodies
from tests.test_b6_migration import schema
from tests.test_b6b_migration import drifts
from tests.test_b7b_entries import entry_of
from tests.test_b7b_loader import HEAD, OFF, OPERATOR, URL, operator_login, stored

PREVIOUS = "0014_call_bind"


@pytest.fixture
def previous(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    return migrator


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


def others(scratch) -> list:
    """Every privilege in the schema that is not the owner's or the loader's."""
    return admin(scratch, f"""
        SELECT kind, name, a.grantee::regrole::text, a.privilege_type FROM (
            SELECT 'table', c.oid::regclass::text, c.relacl FROM pg_class c WHERE c.relnamespace = 'carvis'::regnamespace
            UNION ALL SELECT 'column', c.oid::regclass || '.' || t.attname, t.attacl FROM pg_attribute t
                JOIN pg_class c ON c.oid = t.attrelid WHERE c.relnamespace = 'carvis'::regnamespace
            UNION ALL SELECT 'routine', p.oid::regprocedure::text, p.proacl FROM pg_proc p
                WHERE p.pronamespace = 'carvis'::regnamespace) AS o(kind, name, acl), aclexplode(o.acl) a
        WHERE a.grantee::regrole::text NOT IN ('carvis_owner', '{LOADER_ROLE}') ORDER BY 1, 2, 3, 4""")


def vocabulary(scratch) -> set:
    return set(admin(scratch, "SELECT kind, key FROM carvis.vocabulary"))


def test_round_trip_and_catalog(scratch, previous):
    """0014 → 0015 → 0014 → 0015 as a login that is not a superuser: the same catalog each way; nobody but the loader gains
    anything, and no older function changes."""
    before, code, rights, keys = schema(scratch.db_admin), bodies(scratch), others(scratch), vocabulary(scratch)
    ok(run_alembic(previous, "upgrade", HEAD))
    after = schema(scratch.db_admin)
    assert violations(scratch.db_admin) == [] and others(scratch) == rights
    assert set(bodies(scratch)) - set(code) == {"carvis.shop_owner_presence()"}
    assert all(bodies(scratch)[name] == body for name, body in code.items())
    assert {(r[0], r[1]) for r in after["policies"] if r not in before["policies"]} == {
        key for key in LOADER_POLICIES if "_loader_" in key[1]}
    assert {(r[0], r[1]) for r in after["triggers"] if r not in before["triggers"]} == {
        (table, f"{table}_owner_presence") for table in OWNER_TRIGGERS}
    assert vocabulary(scratch) - keys == {("tool", "torque_wrench"), ("trim", "sim_sport")}
    assert members_of(scratch.db_admin, LOADER_ROLE) == [(MIGRATOR, "postgres", True, False, False)]
    assert admin(scratch, f"SELECT rolcanlogin, shobj_description(oid, 'pg_authid') FROM pg_roles WHERE rolname = "
                          f"'{LOADER_ROLE}'") == [(False, MARKER_0015)]
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and bodies(scratch) == code and violations(scratch.db_admin) == []
    assert vocabulary(scratch) == keys
    ok(run_alembic(previous, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after


def test_round_trip_as_a_superuser(scratch):
    ok(run_alembic(scratch.db_admin, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    ok(run_alembic(scratch.db_admin, "downgrade", "base"))
    assert admin(scratch, "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'carvis%'") == [(0,)]


def test_a_forced_failure_at_each_step_changes_nothing(scratch, previous):
    before, keys = schema(scratch.db_admin), vocabulary(scratch)
    for step in ("role", "policies", "owner", "vocabulary"):
        result = run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == before and vocabulary(scratch) == keys, step
        assert members_of(scratch.db_admin, LOADER_ROLE) == []
    ok(run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="production", CARVIS_TEST_FAIL_AT="role"))
    after, keys = schema(scratch.db_admin), vocabulary(scratch)
    for step in ("downgrade_policies", "downgrade_role"):
        result = run_alembic(previous, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == after and vocabulary(scratch) == keys, step
    assert violations(scratch.db_admin) == []


def test_the_upgrade_adopts_nothing(scratch, previous):
    key = "INSERT INTO carvis.vocabulary (kind, key, label) VALUES ('trim', 'sim_sport', 'Other')"
    for setup, undo, message in (
            ([f"CREATE ROLE {LOADER_ROLE} NOLOGIN"], [f"DROP ROLE {LOADER_ROLE}"], "already exists"),
            (["CREATE FUNCTION carvis.shop_owner_presence(int) RETURNS int LANGUAGE sql AS 'SELECT 1'",
              "REVOKE ALL ON FUNCTION carvis.shop_owner_presence(int) FROM PUBLIC"],
             ["DROP FUNCTION carvis.shop_owner_presence(int)"], f"role_missing:{LOADER_ROLE}"),
            ([key], ["BEGIN", OFF, "DELETE FROM carvis.vocabulary WHERE key = 'sim_sport'", "COMMIT"], "another trim sim_sport")):
        _sql(scratch.db_admin, *setup)
        before = schema(scratch.db_admin)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0 and message in result.stderr, result.stderr[-600:]
        assert schema(scratch.db_admin) == before
        _sql(scratch.db_admin, *undo)
    ok(run_alembic(previous, "upgrade", HEAD))


def test_existing_shops_and_loaded_rows_survive_both_ways(scratch, previous, monkeypatch, tmp_path):
    """The upgrade does not judge shops that are there. The downgrade refuses nothing, keeps every loaded row with the keys
    that it uses, and takes the operator's membership with the role; 0011 then refuses its own."""
    user = str(new_id())
    _sql(scratch.db_admin, f"INSERT INTO carvis.users (id, auth_issuer, auth_subject) VALUES ('{user}', 'i', 's')",
         "INSERT INTO carvis.workspaces (kind, name) VALUES ('shop', 'Old')")
    ok(run_alembic(previous, "upgrade", HEAD))
    monkeypatch.setenv(URL, operator_login(scratch))
    path = tmp_path / "w.json"
    assert main(["workspace", str(path), "--new", "--name", "S", "--owner", user]) == main(["workspace", str(path)]) == 0
    entry = entry_of(scope=uuid.UUID(json.loads(path.read_bytes())["scope_id"]))
    load(entry)
    rows = stored(scratch)
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert stored(scratch) == rows and violations(scratch.db_admin) == []
    result = run_alembic(previous, "downgrade", "0010_transcript_isolation")
    assert result.returncode != 0 and "contains rows" in result.stderr
    ok(run_alembic(previous, "upgrade", HEAD))
    assert stored(scratch) == rows and violations(scratch.db_admin) == []
    _sql(scratch.db_admin, f"GRANT {LOADER_ROLE} TO {OPERATOR} WITH INHERIT FALSE, SET TRUE")
    assert load(entry)[True] == 0


def test_the_loader_before_its_time_is_reported(scratch, migrator):
    for revision in (*BEFORE_MODEL, "0009_feedback"):
        ok(run_alembic(migrator, "upgrade", revision))
        drifts(scratch, [([f"CREATE ROLE {LOADER_ROLE} NOLOGIN"], [f"unexpected_role:{LOADER_ROLE}"])])
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    function = ["CREATE FUNCTION carvis.t() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NULL; END'",
                "REVOKE ALL ON FUNCTION carvis.t() FROM PUBLIC"]
    drifts(scratch, [([*function, f"CREATE TRIGGER {table}_owner_presence AFTER INSERT ON carvis.{table} FOR EACH ROW "
                                  "EXECUTE FUNCTION carvis.t()"], [f"unexpected_trigger:{table}:{table}_owner_presence"])
                     for table in OWNER_TRIGGERS])


def test_every_drift_is_reported(scratch, head):
    """The role, its grants and policies, the two triggers and their function."""
    presence = "carvis.shop_owner_presence()"
    definition = admin(scratch, f"SELECT pg_get_functiondef('{presence}'::regprocedure)")[0][0]
    assert definition.count("= 'owner'") == 1
    cases = [
        ([], []),
        ([f"ALTER ROLE {LOADER_ROLE} BYPASSRLS"], [f"role_attribute:{LOADER_ROLE}:rolbypassrls"]),
        ([f"ALTER ROLE {LOADER_ROLE} LOGIN"], [f"role_attribute:{LOADER_ROLE}:rolcanlogin"]),
        ([f"GRANT carvis_app TO {LOADER_ROLE}"], [f"role_member_of_another:{LOADER_ROLE}"]),
        ([f"GRANT CREATE ON SCHEMA carvis TO {LOADER_ROLE}"],
         [f"role_create:{LOADER_ROLE}:carvis", f"schema_privileges:{LOADER_ROLE}"]),
        (["CREATE TABLE public.t (a int)", f"ALTER TABLE public.t OWNER TO {LOADER_ROLE}"],
         [f"role_owns:{LOADER_ROLE}:pg_class"]),
        ([f"GRANT SELECT (id) ON carvis.users TO {LOADER_ROLE}"],
         [f"table_privileges:{LOADER_ROLE}:users", f"unexpected_access:{LOADER_ROLE}:carvis.users"]),
        ([f"CREATE POLICY t ON carvis.users FOR SELECT TO {LOADER_ROLE} USING (true)"],
         [f"unexpected_access:{LOADER_ROLE}:carvis.users", "unexpected_policy:users:t"]),  # exact since M2 B8c
        ([f"GRANT INSERT ON carvis.vocabulary TO {LOADER_ROLE}"], [f"table_privileges:{LOADER_ROLE}:vocabulary"]),
        (["GRANT INSERT ON carvis.evidence_records TO carvis_worker"], ["table_privileges:carvis_worker:evidence_records"]),
        (["GRANT EXECUTE ON FUNCTION carvis.brain_text_allowed(uuid) TO carvis_app"],
         ["routine_acl:carvis.brain_text_allowed(pg_catalog.uuid)"]),
        ([definition.replace("= 'owner'", "<> 'x'")], [f"owner_function:{presence}"]),
        ([f"ALTER FUNCTION {presence} STABLE"], [f"owner_function:{presence}"]),
        ([f"ALTER FUNCTION {presence} SECURITY DEFINER"], [f"definer_not_allowed:{presence}", f"owner_function:{presence}"]),
    ]
    for table, trigger in OWNER_TRIGGERS.items():
        name, found = f"{table}_owner_presence", [f"owner_trigger:{table}"]
        drop = f"DROP TRIGGER {name} ON carvis.{table}"
        cases += [([drop], found), ([f"ALTER TABLE carvis.{table} DISABLE TRIGGER {name}"], found),
                  ([drop, trigger], []), ([drop, trigger.replace("INITIALLY DEFERRED", "INITIALLY IMMEDIATE")], found),
                  ([drop, trigger.replace("'shop'", "'x'").replace("DELETE OR ", "")], found)]
    # One case for all tables: the check must name each of them.
    tables = [table for _, table in LOADER_TABLE_PRIVILEGES]
    held = [f"table_privileges:{LOADER_ROLE}:{table}" for table in tables]
    cases += [([f"{change} ON carvis.{table} {to} {LOADER_ROLE}" for table in tables], held) for change, to in (
        ("GRANT DELETE", "TO"), ("GRANT UPDATE", "TO"), ("REVOKE SELECT", "FROM"))]
    cases += [([f"DROP POLICY {name} ON carvis.{table}" for table, name in LOADER_POLICIES],
               [f"policy_missing:{table}:{name}" for table, name in LOADER_POLICIES]),
              ([f"ALTER POLICY {name} ON carvis.{table} {'WITH CHECK' if verb == 'INSERT' else 'USING'} (1 = 1)"
                for (table, name), (verb, *_) in LOADER_POLICIES.items()],
               [f"policy:{table}:{name}" for table, name in LOADER_POLICIES]),
              ([f"CREATE POLICY extra ON carvis.{table} FOR SELECT TO carvis_app USING (true)" for table in OWNER_TRIGGERS],
               [f"unexpected_policy:{table}:extra" for table in OWNER_TRIGGERS])]
    drifts(scratch, cases)
