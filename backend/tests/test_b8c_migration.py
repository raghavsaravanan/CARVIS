# ci-shard: db-8
"""M2 B8c: migration 0019 and its catalog rules (test 21 of the B8 design), and what the roles of 0019 may do at all
(tests 4, 5 and 15). Drift is applied by the superuser in a transaction that is rolled back. Same server requirements as
``test_b1_migrations.py``.
"""
from __future__ import annotations

import psycopg
import pytest

from db.catalog import ACCOUNT_POLICIES
from db.roles import ACCOUNT_ROLE, MAINTENANCE_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, members_of, migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import violations
from tests.test_b4_migration import (add_snapshot, add_vehicle, admin, app, chain, ctx, login,  # noqa: F401
                                     people)
from tests.test_b5a_migration import bodies
from tests.test_b6_history import ev, released
from tests.test_b6_migration import made_up_citations, schema
from tests.test_b6b_migration import drifts

HEAD = "0019_account_deletion"
PREVIOUS = "0018_source_removal"
ACCOUNT_FUNCTIONS = {"carvis.request_account_deletion()", "carvis.restore_account()",
                     "carvis.name_shop_owner(uuid,uuid)", "carvis.shop_members(uuid,uuid,integer)"}
MAINTENANCE_FUNCTIONS = {"carvis.account_due(uuid)", "carvis.purge_account(uuid)", "carvis.forget_identities()"}
NEW_FUNCTIONS = ACCOUNT_FUNCTIONS | MAINTENANCE_FUNCTIONS | {"carvis.memberships_active_owner()"}


@pytest.fixture
def previous(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    return migrator


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


def acls(scratch) -> dict:
    return dict(admin(scratch, "SELECT p.oid::regprocedure::text, pg_get_userbyid(p.proowner) || ' ' || p.proacl::text "
                               "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'carvis'"))


def test_round_trip_and_catalog(scratch, previous):
    """0018 → 0019 → 0018 → 0019 as a login that is not a superuser: the same catalog each way, the new functions with
    their owners and ACLs, one changed function (the snapshot guard), and no grant left behind."""
    before, code, held = schema(scratch.db_admin), bodies(scratch), acls(scratch)
    ok(run_alembic(previous, "upgrade", HEAD))
    after = schema(scratch.db_admin)
    assert violations(scratch.db_admin) == []
    now = acls(scratch)
    assert set(now) - set(held) == NEW_FUNCTIONS
    assert {name: now[name] for name in held} == held
    assert {name for name, body in bodies(scratch).items() if name in code and code[name] != body} == {
        "carvis.vehicle_snapshots_immutable()"}
    for name in ACCOUNT_FUNCTIONS:
        assert now[name].split()[0] == ACCOUNT_ROLE and "carvis_app=X/carvis_account" in now[name]
    for name in MAINTENANCE_FUNCTIONS:
        assert now[name].split()[0] == MAINTENANCE_ROLE and "carvis_app=X/carvis_maintenance" in now[name]
    assert {(r[0], r[1]) for r in after["policies"] if r not in before["policies"]} == {
        key for key in ACCOUNT_POLICIES if key[1] not in ("users_self", "users_provision_read", "users_provision_insert")}
    assert members_of(scratch.db_admin, ACCOUNT_ROLE) == [(MIGRATOR, "postgres", True, False, False)]
    assert members_of(scratch.db_admin, MAINTENANCE_ROLE) == [(MIGRATOR, "postgres", True, False, False)]
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and bodies(scratch) == code and acls(scratch) == held
    assert violations(scratch.db_admin) == []
    assert admin(scratch, f"SELECT count(*) FROM pg_roles WHERE rolname = '{ACCOUNT_ROLE}'") == [(0,)]
    ok(run_alembic(previous, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after


def test_round_trip_as_a_superuser(scratch):
    ok(run_alembic(scratch.db_admin, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    ok(run_alembic(scratch.db_admin, "downgrade", "base"))
    assert admin(scratch, "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'carvis%'") == [(0,)]


def test_a_forced_failure_at_each_step_changes_nothing(scratch, previous):
    def state():
        return (schema(scratch.db_admin), bodies(scratch), members_of(scratch.db_admin, MAINTENANCE_ROLE),
                admin(scratch, f"SELECT count(*) FROM pg_roles WHERE rolname = '{ACCOUNT_ROLE}'"))

    before = state()
    for step in ("role", "column", "policies", "account_functions", "temporary_grant", "maintenance_functions"):
        result = run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr, step
        assert state() == before, step
    ok(run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="production", CARVIS_TEST_FAIL_AT="column"))
    after = state()
    for step in ("temporary_grant", "downgrade_functions", "downgrade_role"):
        result = run_alembic(previous, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr, step
        assert state() == after, step
    assert violations(scratch.db_admin) == []


def test_the_upgrade_adopts_nothing(scratch, previous):
    for setup, undo, message in (
            ("ALTER TABLE carvis.users ADD COLUMN delete_after timestamptz",
             "ALTER TABLE carvis.users DROP COLUMN delete_after", "account_constraint:users_delete_after_shape"),
            (f"CREATE ROLE {ACCOUNT_ROLE} NOLOGIN", f"DROP ROLE {ACCOUNT_ROLE}", f"Role {ACCOUNT_ROLE} already exists"),
            ("CREATE POLICY users_account_read ON carvis.users FOR SELECT TO carvis_worker USING (true)",
             "DROP POLICY users_account_read ON carvis.users", "unexpected_policy:users:users_account_read")):
        _sql(scratch.db_admin, setup)
        before = schema(scratch.db_admin)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0 and message in result.stderr, result.stderr[-600:]
        assert schema(scratch.db_admin) == before
        _sql(scratch.db_admin, undo)
    ok(run_alembic(previous, "upgrade", HEAD))


def test_a_user_who_is_not_active_stops_both_ways(scratch, login, migrator):
    from tests.test_b2b1_identity import ensure

    user = ensure(login, "user-x")[1][0]  # the login fixture provisions at the head
    ok(run_alembic(migrator, "downgrade", PREVIOUS))
    previous = migrator
    _sql(scratch.db_admin, f"UPDATE carvis.users SET status = 'deleting' WHERE id = '{user}'")
    result = run_alembic(previous, "upgrade", HEAD)
    assert result.returncode != 0 and "A user is not active" in result.stderr
    _sql(scratch.db_admin, f"UPDATE carvis.users SET status = 'active' WHERE id = '{user}'")
    ok(run_alembic(previous, "upgrade", HEAD))
    _sql(scratch.db_admin, f"UPDATE carvis.users SET status = 'deleted' WHERE id = '{user}'")
    result = run_alembic(previous, "downgrade", PREVIOUS)
    assert result.returncode != 0 and "Fix forward instead" in result.stderr
    assert violations(scratch.db_admin) == []
    _sql(scratch.db_admin, f"UPDATE carvis.users SET status = 'active' WHERE id = '{user}'")
    ok(run_alembic(previous, "downgrade", PREVIOUS))


def test_every_drift_is_reported(scratch, head):
    request = "carvis.request_account_deletion()"
    cases = [
        ([], []),
        (["ALTER TABLE carvis.users DROP CONSTRAINT users_delete_after_shape"],
         ["account_constraint:users_delete_after_shape"]),
        ([f"GRANT EXECUTE ON FUNCTION {request} TO carvis_worker"], [f"definer_acl:{request}"]),
        (["GRANT EXECUTE ON FUNCTION carvis.purge_account(uuid) TO carvis_worker"],
         ["definer_acl:carvis.purge_account(pg_catalog.uuid)"]),
        ([f"GRANT UPDATE (email) ON carvis.users TO {ACCOUNT_ROLE}"], [f"table_privileges:{ACCOUNT_ROLE}:users"]),
        ([f"GRANT INSERT ON carvis.memberships TO {ACCOUNT_ROLE}"], [f"table_privileges:{ACCOUNT_ROLE}:memberships"]),
        ([f"GRANT DELETE ON carvis.memberships TO {ACCOUNT_ROLE}"], [f"table_privileges:{ACCOUNT_ROLE}:memberships"]),
        ([f"GRANT SELECT ON carvis.conversations TO {ACCOUNT_ROLE}"],
         [f"table_privileges:{ACCOUNT_ROLE}:conversations", f"unexpected_access:{ACCOUNT_ROLE}:carvis.conversations"]),
        ([f"GRANT SELECT (question_text) ON carvis.turns TO {MAINTENANCE_ROLE}"],
         [f"table_privileges:{MAINTENANCE_ROLE}:turns"]),
        ([f"GRANT SELECT (email) ON carvis.users TO {MAINTENANCE_ROLE}"], [f"table_privileges:{MAINTENANCE_ROLE}:users"]),
        ([f"GRANT DELETE ON carvis.users TO {MAINTENANCE_ROLE}"], [f"table_privileges:{MAINTENANCE_ROLE}:users"]),
        ([f"GRANT DELETE ON carvis.workspaces TO {MAINTENANCE_ROLE}"],
         [f"table_privileges:{MAINTENANCE_ROLE}:workspaces"]),
        (["GRANT SELECT (email) ON carvis.users TO carvis_loader"], ["table_privileges:carvis_loader:users"]),
        (["ALTER TABLE carvis.memberships DISABLE TRIGGER memberships_active_owner"],
         ["account_trigger:memberships:memberships_active_owner"]),
        (["DROP TRIGGER memberships_active_owner ON carvis.memberships"],
         ["account_trigger:memberships:memberships_active_owner"]),
        (["CREATE OR REPLACE FUNCTION carvis.vehicle_snapshots_immutable() RETURNS trigger LANGUAGE plpgsql "
          "SET search_path = pg_catalog, pg_temp AS $$ BEGIN RETURN OLD; END $$"],
         ["account_function:carvis.vehicle_snapshots_immutable()"]),
        ([f"ALTER POLICY {name} ON carvis.{table} USING (true)" for table, name in ACCOUNT_POLICIES
          if ACCOUNT_POLICIES[table, name][0] != "INSERT"],
         [f"policy:{table}:{name}" for table, name in ACCOUNT_POLICIES if ACCOUNT_POLICIES[table, name][0] != "INSERT"]),
        (["ALTER POLICY memberships_account_promote ON carvis.memberships WITH CHECK (true)"],
         ["policy:memberships:memberships_account_promote"]),
        (["DROP POLICY users_account_purge_update ON carvis.users"], ["policy_missing:users:users_account_purge_update"]),
    ]
    cases += [([f"CREATE POLICY extra ON carvis.{table} FOR SELECT TO {role} USING (true)"],
               [f"unexpected_policy:{table}:extra"])
              for table, role in (("users", "carvis_worker"), ("memberships", ACCOUNT_ROLE), ("vehicles", MAINTENANCE_ROLE),
                                  ("vehicle_snapshots", MAINTENANCE_ROLE))]
    drifts(scratch, cases)


def migration():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "migrations" / "versions" / f"{HEAD}.py"
    spec = importlib.util.spec_from_file_location("account_0019", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_snapshot_guard_and_trigger_without_0019_are_drift(scratch, previous):
    """At 0018 the purge's exception in the snapshot guard, and the new trigger, are unexpected."""
    module = migration()
    drifts(scratch, [
        ([module.snapshot_guard(purge=True)], ["account_function:carvis.vehicle_snapshots_immutable()"]),
        ([module.ACTIVE_OWNER, module.ACTIVE_OWNER_TRIGGER, "REVOKE ALL ON FUNCTION carvis.memberships_active_owner() "
          "FROM PUBLIC"], ["unexpected_trigger:memberships:memberships_active_owner"]),
    ])


# --- What the roles may do at all (tests 4, 5, 15) ------------------------------------------------------------------

def as_role(scratch, role: str, settings: dict[str, str], *statements: str):
    """``statements`` in one transaction as ``role``; the last one's rows, or the error it raised."""
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute(f"SET LOCAL ROLE {role}")
        for name, value in settings.items():
            conn.execute("SELECT set_config(%s, %s, true)", (name, value))
        cursor = None
        for statement in statements:
            cursor = conn.execute(statement)
        return cursor.fetchall() if cursor is not None and cursor.description else cursor.rowcount


def due(scratch, user: str, hours: float = 2) -> None:
    _sql(scratch.db_admin, f"UPDATE carvis.users SET status = 'deleting', "
                           f"delete_after = now() - interval '{hours} hours' WHERE id = '{user}'")


TABLES = ("feedback", "evidence_references", "webhook_events", "turns", "calls", "conversations", "idempotency_keys",
          "vehicle_snapshots", "vehicles")


def everything(scratch) -> dict:
    return {table: admin(scratch, f"SELECT to_jsonb(t) FROM carvis.{table} AS t ORDER BY 1::text")
            for table in (*TABLES, "users", "workspaces", "memberships")}


def seeded(scratch, login, people, who) -> dict[str, str]:
    """A row of ``who`` in every table that the purge deletes from: chain, a turn with one citation (its release writes
    the webhook event), a report and an idempotency key."""
    rows = chain(scratch, people, who)
    (turn,) = released(login, people, who, rows["call"], [{"tool": "t", "question_text": "q", "answer_text": "a",
                                                           "evidence": (ev(),)}])
    app(scratch, people, who, f"INSERT INTO carvis.feedback (turn_id, kind) VALUES ('{turn}', 'incorrect')", fetch=False)
    _sql(scratch.db_admin, "INSERT INTO carvis.idempotency_keys (workspace_id, user_id, operation, key, fingerprint) "
                           f"VALUES ('{people['w' + who]}', '{people[who]}', 'create_feedback', 'key-{who}', repeat('a', 64))")
    return rows


def test_the_purge_role_deletes_only_due_accounts(scratch, head, login, people):
    """Test 4: as carvis_maintenance, a DELETE without WHERE on each table removes only a due user's rows; a user who is
    being deleted but not yet due, one an hour short, and an active user lose nothing. No user row can be deleted, and an
    UPDATE cannot empty an active user."""
    made_up_citations(scratch)
    rows = {who: seeded(scratch, login, people, who) for who in "abc"}
    _sql(scratch.db_admin, f"UPDATE carvis.users SET status = 'deleting', delete_after = now() + interval '1 day' "
                           f"WHERE id = '{people['b']}'")
    due(scratch, people["c"], hours=0.9)  # still within the hour after the date
    before = everything(scratch)
    for table in TABLES:
        assert as_role(scratch, MAINTENANCE_ROLE, {}, f"DELETE FROM carvis.{table}") == 0, table
    assert as_role(scratch, MAINTENANCE_ROLE, {}, "UPDATE carvis.users SET email = NULL, display_name = NULL, "
                                                  "status = 'deleted', delete_after = NULL") == 0
    assert everything(scratch) == before
    due(scratch, people["a"])
    gone = {}
    for table in TABLES:
        gone[table] = as_role(scratch, MAINTENANCE_ROLE, {}, f"DELETE FROM carvis.{table}")
    assert gone == dict.fromkeys(TABLES, 1), gone  # exactly a's one row in each
    after = everything(scratch)
    assert admin(scratch, f"SELECT count(*) FROM carvis.conversations WHERE user_id = '{people['a']}'") == [(0,)]
    for table in TABLES:
        assert set(map(str, after[table])) <= set(map(str, before[table]))
        assert len(before[table]) - len(after[table]) == gone[table]
    for who in "bc":
        assert admin(scratch, f"SELECT count(*) FROM carvis.conversations WHERE id = '{rows[who]['conversation']}'") == [(1,)]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(scratch, MAINTENANCE_ROLE, {}, "DELETE FROM carvis.users")


def test_snapshots_stay_immutable_for_everybody_else(scratch, head, people):
    """Test 5: UPDATE, DELETE and TRUNCATE of a snapshot are refused for every role but the purge's DELETE of a due
    user's personal snapshot: by grant for the runtime and operator roles, by the guard for the superuser; the purge may
    neither UPDATE nor TRUNCATE, and its policy shows it no shop snapshot."""
    vehicle = add_vehicle(scratch, people, "a")
    snapshot = add_snapshot(scratch, people, "a", vehicle)
    shop = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a", people["ws"]))
    statements = (f"UPDATE carvis.vehicle_snapshots SET source = source WHERE id = '{snapshot}'",
                  f"DELETE FROM carvis.vehicle_snapshots WHERE id = '{snapshot}'", "TRUNCATE carvis.vehicle_snapshots")
    for role in ("carvis_app", "carvis_worker", "carvis_loader", ACCOUNT_ROLE, "carvis_cascade"):
        for statement in statements:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                as_role(scratch, role, ctx(people, "a"), statement)
    for statement in (*statements[:2], "TRUNCATE carvis.vehicle_snapshots CASCADE"):
        with psycopg.connect(scratch.db_admin) as conn, pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
            conn.execute(statement)
    due(scratch, people["a"])
    for statement in (statements[0], statements[2]):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_role(scratch, MAINTENANCE_ROLE, {}, statement)
    assert as_role(scratch, MAINTENANCE_ROLE, {}, f"DELETE FROM carvis.vehicle_snapshots WHERE id = '{shop}'") == 0
    assert as_role(scratch, MAINTENANCE_ROLE, {}, f"DELETE FROM carvis.vehicle_snapshots WHERE id = '{snapshot}'") == 1


def test_the_account_role_can_only_raise_a_role(scratch, head, people):
    """Test 15: as carvis_account, with a's context: a role cannot fall, another shop's rows are invisible, and there is
    no INSERT or DELETE at all."""
    settings = ctx(people, "a")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # WITH CHECK (role = 'owner')
        as_role(scratch, ACCOUNT_ROLE, settings,
                f"UPDATE carvis.memberships SET role = 'member' WHERE workspace_id = '{people['ws']}'")
    assert as_role(scratch, ACCOUNT_ROLE, settings,
                   f"UPDATE carvis.memberships SET role = 'owner' WHERE workspace_id = '{people['wb']}'") == 0
    assert as_role(scratch, ACCOUNT_ROLE, settings,
                   f"UPDATE carvis.users SET status = 'deleting', delete_after = now() WHERE id = '{people['b']}'") == 0
    for statement in (f"DELETE FROM carvis.memberships WHERE workspace_id = '{people['ws']}'",
                      f"INSERT INTO carvis.memberships VALUES ('{people['ws']}', '{people['b']}', 'owner')",
                      f"UPDATE carvis.users SET email = 'x' WHERE id = '{people['a']}'",
                      "SELECT auth_subject FROM carvis.users"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_role(scratch, ACCOUNT_ROLE, settings, statement)
    seen = {str(r[0]) for r in as_role(scratch, ACCOUNT_ROLE, settings, "SELECT id FROM carvis.users")}
    assert seen == {people["a"], people["c"]}  # its own row and its shop's members
