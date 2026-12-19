# ci-shard: db-11
"""M2 B7a-2: migration 0016 and its catalog rules. Drift is applied by the superuser in a transaction that is rolled back.
Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import uuid

import psycopg
import pytest

from db.catalog import (BEFORE_MODEL, BRAIN_TABLES, DECISION_FUNCTIONS, DECISION_POLICIES, DECISION_TABLE_PRIVILEGES,
                        DECISION_TABLES)
from db.roles import DECISION_ROLES, KEEPER_ROLE, LOADER_ROLE, MARKER_0016, PUBLISHER_ROLE, REVIEWER_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, members_of, migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import violations
from tests.test_b4_migration import admin
from tests.test_b5a_migration import bodies
from tests.test_b6_migration import schema
from tests.test_b6b_migration import drifts
from tests.test_b7a2_decisions import HEAD, REVIEWER
from tests.test_b7a_knowledge import RIGHTS, add_source

PREVIOUS = "0015_knowledge_loader"
OPEN = ('{"schema": "carvis-update/1", "number": 1, "previous": "' + "0" * 64 + '", "kind": "open"}')


@pytest.fixture
def previous(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    return migrator


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


def others(scratch) -> list:
    """Every privilege on what 0015 had, that is not the owner's or a role's of 0016."""
    return admin(scratch, f"""
        SELECT kind, name, a.grantee::regrole::text, a.privilege_type FROM (
            SELECT 'table', c.oid::regclass::text, c.relacl FROM pg_class c WHERE c.relnamespace = 'carvis'::regnamespace
            UNION ALL SELECT 'column', c.oid::regclass || '.' || t.attname, t.attacl FROM pg_attribute t
                JOIN pg_class c ON c.oid = t.attrelid WHERE c.relnamespace = 'carvis'::regnamespace
            UNION ALL SELECT 'routine', p.oid::regprocedure::text, p.proacl FROM pg_proc p
                WHERE p.pronamespace = 'carvis'::regnamespace) AS o(kind, name, acl), aclexplode(o.acl) a
        WHERE a.grantee::regrole::text <> ALL (ARRAY['carvis_owner', '{"', '".join(DECISION_ROLES)}'])
          AND name !~ 'brain_(updates|decisions|ended_documents)' ORDER BY 1, 2, 3, 4""")


def a_source(scratch) -> dict:
    """A synthetic shop with its scope, and one document with its rights."""
    with psycopg.connect(scratch.db_admin) as conn:
        shop, user = uuid.uuid4(), uuid.uuid4()
        conn.execute("INSERT INTO carvis.users (id, auth_issuer, auth_subject) VALUES (%s, 'i', 's')", (user,))
        conn.execute("INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES (%s, 'shop', 'S', true)", (shop,))
        conn.execute("INSERT INTO carvis.memberships VALUES (%s, %s, 'owner')", (shop, user))
        scope = conn.execute("INSERT INTO carvis.brain_scopes (kind, workspace_id, synthetic) VALUES ('workspace', %s, true) "
                             "RETURNING id", (shop,)).fetchone()[0]
        return add_source(conn, scope, True)


def test_round_trip_and_catalog(scratch, previous):
    """0015 → 0016 → 0015 → 0016 as a login that is not a superuser: the same catalog each way; no older role gains
    anything on an older object, and no older function changes."""
    before, code, rights = schema(scratch.db_admin), bodies(scratch), others(scratch)
    ok(run_alembic(previous, "upgrade", HEAD))
    after = schema(scratch.db_admin)
    assert violations(scratch.db_admin) == [] and others(scratch) == rights
    assert {name.split("(")[0] for name in set(bodies(scratch)) - set(code)} == {
        name.split("(")[0] for name in DECISION_FUNCTIONS}
    assert all(bodies(scratch)[name] == body for name, body in code.items())
    assert {(r[0], r[1]) for r in after["policies"] if r not in before["policies"]} == set(DECISION_POLICIES)
    for role in DECISION_ROLES:
        assert members_of(scratch.db_admin, role) == [(MIGRATOR, "postgres", True, False, False)]
        assert admin(scratch, f"SELECT rolcanlogin, shobj_description(oid, 'pg_authid') FROM pg_roles WHERE rolname = "
                              f"'{role}'") == [(False, MARKER_0016)]
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and bodies(scratch) == code and violations(scratch.db_admin) == []
    assert others(scratch) == rights
    ok(run_alembic(previous, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after


def test_round_trip_as_a_superuser(scratch):
    ok(run_alembic(scratch.db_admin, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    ok(run_alembic(scratch.db_admin, "downgrade", "base"))
    assert admin(scratch, "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'carvis%'") == [(0,)]


def test_a_forced_failure_at_each_step_changes_nothing(scratch, previous):
    before = schema(scratch.db_admin)
    for step in ("roles", "tables", "policies", "functions", "triggers"):
        result = run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == before, step
        assert [members_of(scratch.db_admin, role) for role in DECISION_ROLES] == [[], [], []]
    ok(run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="production", CARVIS_TEST_FAIL_AT="roles"))
    after = schema(scratch.db_admin)
    for step in ("downgrade_functions", "downgrade_tables"):
        result = run_alembic(previous, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == after, step
    assert violations(scratch.db_admin) == []


def test_the_upgrade_adopts_nothing(scratch, previous):
    close = "REVOKE ALL ON FUNCTION carvis.brain_update_plan(int) FROM PUBLIC"
    cases = [([f"CREATE ROLE {role} NOLOGIN"], [f"DROP ROLE {role}"], "already exists") for role in DECISION_ROLES]
    cases += [(["CREATE FUNCTION carvis.brain_update_plan(int) RETURNS int LANGUAGE sql AS 'SELECT 1'", close],
               ["DROP FUNCTION carvis.brain_update_plan(int)"], "role_missing"),
              (["CREATE TABLE carvis.brain_updates (a int)"], ["DROP TABLE carvis.brain_updates"], "role_missing")]
    for setup, undo, message in cases:
        _sql(scratch.db_admin, *setup)
        before = schema(scratch.db_admin)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0 and message in result.stderr, result.stderr[-600:]
        assert schema(scratch.db_admin) == before
        _sql(scratch.db_admin, *undo)
    ok(run_alembic(previous, "upgrade", HEAD))


@pytest.mark.parametrize("rows", [0, 2])
def test_none_or_two_rights_rows_stop_the_upgrade(scratch, previous, rows):
    document = a_source(scratch)["document"]
    with psycopg.connect(scratch.db_admin) as conn:
        if rows:
            conn.execute(RIGHTS, (document, "synthetic", True, True))
        else:
            conn.execute("SET LOCAL session_replication_role = replica")
            conn.execute("DELETE FROM carvis.source_rights")
    before = schema(scratch.db_admin)
    result = run_alembic(previous, "upgrade", HEAD)
    assert result.returncode != 0 and "exactly one rights row" in result.stderr
    assert schema(scratch.db_admin) == before
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("DELETE FROM carvis.source_rights WHERE ordinal = 2")
    if not rows:
        with psycopg.connect(scratch.db_admin) as conn:
            conn.execute(RIGHTS, (document, "synthetic", True, True))
    ok(run_alembic(previous, "upgrade", HEAD))


def test_the_downgrade_keeps_a_history(scratch, head):
    """Loaded evidence alone does not stop it; one update does, and nothing changes then."""
    a_source(scratch)
    ok(run_alembic(head, "downgrade", PREVIOUS))
    ok(run_alembic(head, "upgrade", HEAD))
    url = scratch.login(REVIEWER)
    _sql(head, f"GRANT {REVIEWER_ROLE} TO {REVIEWER} WITH INHERIT TRUE, SET FALSE")
    assert violations(scratch.db_admin) == []  # an operator's membership is no drift
    _sql(url, f"INSERT INTO carvis.brain_updates (content) VALUES ('{OPEN}')")
    before = schema(scratch.db_admin)
    result = run_alembic(head, "downgrade", PREVIOUS)
    assert result.returncode != 0 and "brain_updates contains rows" in result.stderr
    assert schema(scratch.db_admin) == before
    assert admin(scratch, "SELECT kind, login FROM carvis.brain_updates") == [("open", REVIEWER)]


def test_the_roles_before_their_time_are_reported(scratch, migrator):
    for revision in (*BEFORE_MODEL, "0009_feedback"):
        ok(run_alembic(migrator, "upgrade", revision))
        drifts(scratch, [([f"CREATE ROLE {role} NOLOGIN"], [f"unexpected_role:{role}"]) for role in DECISION_ROLES])


def test_every_drift_is_reported(scratch, head):
    """The roles, their grants and policies, the tables with their constraints and triggers, and the functions."""
    cases = [([], [])]
    for role in DECISION_ROLES:
        cases += [
            ([f"ALTER ROLE {role} BYPASSRLS"], [f"role_attribute:{role}:rolbypassrls"]),
            ([f"ALTER ROLE {role} LOGIN"], [f"role_attribute:{role}:rolcanlogin"]),
            ([f"GRANT {LOADER_ROLE} TO {role}"], [f"role_member_of_another:{role}"]),
            ([f"GRANT SELECT (id) ON carvis.users TO {role}"],
             [f"table_privileges:{role}:users", f"unexpected_access:{role}:carvis.users"]),
            ([f"CREATE POLICY t ON carvis.users FOR SELECT TO {role} USING (true)"],
             [f"unexpected_access:{role}:carvis.users", "unexpected_policy:users:t"])]  # exact since M2 B8c
    cases += [([f"GRANT {KEEPER_ROLE} TO {LOADER_ROLE}"],
               [f"definer_owner_member:{KEEPER_ROLE}:{LOADER_ROLE}", f"definer_owner_members:{KEEPER_ROLE}",
                f"role_member_of_another:{LOADER_ROLE}"])]
    for signature in DECISION_FUNCTIONS:
        sql = signature.replace("pg_catalog.text", "text")
        definition = admin(scratch, f"SELECT pg_get_functiondef('{sql}'::regprocedure)")[0][0]
        changed = definition.replace("\nBEGIN\n", "\nBEGIN\n  -- changed\n", 1)
        assert changed != definition
        cases += [([changed], [f"decision_function:{signature}"]),
                  ([f"ALTER FUNCTION {sql} STABLE"], [f"decision_function:{signature}"]),
                  ([f"ALTER FUNCTION {sql} SECURITY INVOKER"],
                   [f"decision_function:{signature}", f"definer_not_definer:{signature}"]),
                  ([f"GRANT EXECUTE ON FUNCTION {sql} TO carvis_app"], [f"definer_acl:{signature}"]),
                  ([f"ALTER FUNCTION {sql} OWNER TO carvis_owner"],
                   [f"definer_acl:{signature}", f"definer_owner:{signature}"])]
    for table, change in (
            ("brain_updates", "DROP CONSTRAINT brain_updates_previous_key"),
            ("brain_updates", "ALTER COLUMN login DROP NOT NULL"),
            ("brain_decisions", "DROP CONSTRAINT brain_decisions_record_fk"),
            ("brain_decisions", "DROP CONSTRAINT brain_decisions_reason"),
            ("brain_decisions", "ALTER COLUMN state DROP EXPRESSION"),
            ("brain_ended_documents", "DROP CONSTRAINT brain_ended_documents_update_number_fkey"),
            ("source_documents", "DROP CONSTRAINT source_documents_rights")):
        cases.append(([f"ALTER TABLE carvis.{table} {change}"], [f"decision_table:{table}"]))
    cases.append((["ALTER TABLE carvis.source_rights DROP CONSTRAINT source_rights_one_row CASCADE"],
                  ["decision_table:source_documents", "decision_table:source_rights"]))
    for table in DECISION_TABLES:
        cases += [([f"ALTER TABLE carvis.{table} NO FORCE ROW LEVEL SECURITY"], [f"rls_not_forced:{table}"]),
                  ([f"DROP TRIGGER {table}_immutable ON carvis.{table}"],
                   [f"history_trigger_missing:{table}:{table}_immutable"]),
                  ([f"ALTER TABLE carvis.{table} DISABLE TRIGGER {table}_no_truncate"],
                   [f"history_trigger:{table}:{table}_no_truncate"]),
                  ([f"GRANT INSERT ON carvis.{table} TO {LOADER_ROLE}"],
                   [f"table_privileges:{LOADER_ROLE}:{table}", f"unexpected_access:{LOADER_ROLE}:carvis.{table}"])]
    cases += [([f"ALTER TABLE carvis.brain_updates DISABLE TRIGGER {name}"], [f"history_trigger:brain_updates:{name}"])
              for name in ("brain_updates_admit", "brain_updates_record")]
    cases += [(["ALTER TABLE carvis.evidence_records DISABLE TRIGGER evidence_records_complete"],
               ["history_trigger:evidence_records:evidence_records_complete"]),
              (["DROP TRIGGER evidence_records_complete ON carvis.evidence_records"],
               ["history_trigger_missing:evidence_records:evidence_records_complete"])]
    tables = [*BRAIN_TABLES, *DECISION_TABLES]
    for role in (REVIEWER_ROLE, PUBLISHER_ROLE):  # one case for all tables: the check must name each of them
        held = [f"table_privileges:{role}:{table}" for table in tables]
        cases += [([f"{change} ON carvis.{table} {to} {role}" for table in tables], held) for change, to in (
            ("GRANT DELETE", "TO"), ("GRANT UPDATE", "TO"), ("REVOKE SELECT", "FROM"))]
    kept = [table for role, table in DECISION_TABLE_PRIVILEGES if role == KEEPER_ROLE]
    cases += [([f"GRANT DELETE ON carvis.{table} TO {KEEPER_ROLE}" for table in kept],
               [f"table_privileges:{KEEPER_ROLE}:{table}" for table in kept]),
              (["GRANT SELECT ON carvis.brain_updates TO carvis_app"], ["table_privileges:carvis_app:brain_updates"]),
              ([f"DROP POLICY {name} ON carvis.{table}" for table, name in DECISION_POLICIES],
               [f"policy_missing:{table}:{name}" for table, name in DECISION_POLICIES]),
              ([f"ALTER POLICY {name} ON carvis.{table} {'WITH CHECK' if verb == 'INSERT' else 'USING'} (1 = 1)"
                for (table, name), (verb, *_) in DECISION_POLICIES.items()],
               [f"policy:{table}:{name}" for table, name in DECISION_POLICIES]),
              ([f"CREATE POLICY extra ON carvis.{table} FOR SELECT TO carvis_app USING (true)" for table in DECISION_TABLES],
               [f"unexpected_policy:{table}:extra" for table in DECISION_TABLES])]
    drifts(scratch, cases)
