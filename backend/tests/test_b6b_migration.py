# ci-shard: db-7
"""M2 B6b: migration 0009 (feedback, the key-row DELETE, the operation CHECK) and the catalog rules, on PostgreSQL 16.

Each test names the B6b design's test ID and invariant rows (design sections 1, 2 and 9). Catalog drift is applied by the
superuser in a transaction that is rolled back, so one scratch database serves every drift. Same server requirements as
``test_b1_migrations.py``.
"""
from __future__ import annotations

import pytest

from db.catalog import EXACT_POLICIES, OPERATION_CHECK
from tests.test_b1_migrations import _sql, _url, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import violations
from tests.test_b4_migration import admin
from tests.test_b6_migration import schema

HEAD = "0009_feedback"
PREVIOUS = "0008_history"
KEYS = "carvis.idempotency_keys"
WS = "workspace_id = ANY (nullif(current_setting('app.workspace_ids', true), '')::uuid[])"
OWN = f"{WS} AND user_id = nullif(current_setting('app.user_id', true), '')::uuid"


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def previous(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    return migrator


def operations(scratch) -> str:
    return admin(scratch, f"SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = '{OPERATION_CHECK}'")[0][0]


def canonical(*values: str) -> str:
    return "CHECK ((operation = ANY (ARRAY[" + ", ".join(f"'{v}'::text" for v in values) + "])))"


def set_check(expression: str) -> list[str]:
    return [f"ALTER TABLE {KEYS} DROP CONSTRAINT {OPERATION_CHECK}",
            f"ALTER TABLE {KEYS} ADD CONSTRAINT {OPERATION_CHECK} {expression}"]


BASE = ("create_vehicle", "confirm_vehicle")


# --- migration (T-MIG-6 … T-MIG-9; I-50, I-62) ----------------------------------------------------------------

def test_round_trip_and_catalog(scratch, previous):
    """T-MIG-6 (I-50; S-8), T-CAT-1: 0008 → 0009 → 0008 → 0009: identical schema and a clean catalog each time; only
    feedback, the key-row DELETE and the operation CHECK change."""
    before = schema(scratch.db_admin)
    assert violations(scratch.db_admin) == []
    ok(run_alembic(previous, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    after = schema(scratch.db_admin)
    assert [r for r in after["triggers"] if r not in before["triggers"]] == [("feedback", "feedback_admit", 7, "O")]
    assert [r[0] for r in after["routines"] if r not in before["routines"]] == ["carvis.feedback_admit()"]
    assert {(r[0], r[1]) for r in after["policies"] if r not in before["policies"]} == {
        ("idempotency_keys", "idempotency_keys_own_feedback_delete"), ("feedback", "feedback_own_read"),
        ("feedback", "feedback_own_insert"), ("feedback", "feedback_own_delete"),
        ("feedback", "feedback_tenant_read")}
    assert [r for r in before["policies"] if r not in after["policies"]] == []
    assert {r[1] for r in after["constraints"] if r not in before["constraints"]} == {
        OPERATION_CHECK, "feedback_pkey", "feedback_kind_value", "feedback_one_per_turn", "feedback_turn_fk",
        "feedback_user_id_fkey"}
    assert [r[1] for r in before["constraints"] if r not in after["constraints"]] == [OPERATION_CHECK]
    assert {r[1] for r in after["indexes"]} - {r[1] for r in before["indexes"]} == {
        "feedback_pkey", "feedback_one_per_turn", "feedback_workspace_created_idx"}
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert violations(scratch.db_admin) == []
    assert schema(scratch.db_admin) == before
    ok(run_alembic(previous, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after


def test_the_catalog_is_clean_at_every_revision(scratch, migrator):
    """T-CAT-1 (I-50): 0006 to 0009, and back to 0005, each with the head catalog: the feedback rules are conditional
    on their tables."""
    for revision in ("0006_garage_api", "0007_conversations", PREVIOUS, HEAD):
        ok(run_alembic(migrator, "upgrade", revision))
        assert violations(scratch.db_admin) == [], revision
    ok(run_alembic(migrator, "downgrade", "0005_garage"))
    assert violations(scratch.db_admin) == []


@pytest.mark.parametrize("statement,message", [
    ("INSERT INTO carvis.feedback (workspace_id, conversation_id, turn_id, user_id, kind) VALUES (gen_random_uuid(), "
     "gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 'missing')", "feedback contains rows"),
    (f"INSERT INTO {KEYS} (workspace_id, user_id, operation, key, fingerprint) VALUES (gen_random_uuid(), "
     f"gen_random_uuid(), 'create_feedback', 'k', '{'a' * 64}')", "idempotency_keys contains create_feedback rows"),
])
def test_downgrade_refuses_with_a_report_or_a_key_row(scratch, head, statement, message):
    """T-MIG-7 (I-50): one ``feedback`` row alone, and one ``create_feedback`` key row alone (each inserted with
    triggers and foreign keys off), refuse the downgrade, which changes nothing."""
    _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica", statement, "COMMIT")
    before = schema(scratch.db_admin)
    result = run_alembic(head, "downgrade", PREVIOUS)
    assert result.returncode != 0 and message in result.stderr
    assert schema(scratch.db_admin) == before


def test_downgrade_keeps_other_operations_key_rows(scratch, head):
    """T-MIG-7 (I-50): a garage key row does not stop the downgrade, and survives it."""
    _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica",
         f"INSERT INTO {KEYS} (workspace_id, user_id, operation, key, fingerprint) VALUES (gen_random_uuid(), "
         f"gen_random_uuid(), 'create_vehicle', 'k', '{'a' * 64}')", "COMMIT")
    ok(run_alembic(head, "downgrade", PREVIOUS))
    assert admin(scratch, f"SELECT operation, key FROM {KEYS}") == [("create_vehicle", "k")]


def test_a_forced_failure_at_each_step_leaves_0008_intact(scratch, previous):
    """T-MIG-8 (I-50), upgrade side."""
    before = schema(scratch.db_admin)
    for step in ("tables", "triggers", "policies", "operations"):
        result = run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == before, step
        assert admin(scratch, "SELECT version_num FROM carvis_migrations.alembic_version") == [(PREVIOUS,)]
    ok(run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="production", CARVIS_TEST_FAIL_AT="tables"))


def test_a_forced_failure_in_the_downgrade_leaves_0009_intact(scratch, head):
    """T-MIG-8 (I-50), downgrade side."""
    before = schema(scratch.db_admin)
    result = run_alembic(head, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT="downgrade_drop")
    assert result.returncode != 0 and "forced failure at downgrade_drop" in result.stderr
    assert schema(scratch.db_admin) == before


def test_an_operation_added_before_0009_survives_upgrade_and_downgrade(scratch, previous):
    """T-MIG-9a (I-62): the CHECK is appended to, and only ``create_feedback`` is removed again."""
    _sql(scratch.db_admin, *set_check("CHECK (operation IN ('create_vehicle', 'start_call', 'confirm_vehicle'))"))
    ok(run_alembic(previous, "upgrade", HEAD))
    assert operations(scratch) == canonical("create_vehicle", "start_call", "confirm_vehicle", "create_feedback")
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert operations(scratch) == canonical("create_vehicle", "start_call", "confirm_vehicle")


def test_the_upgrade_stops_at_an_unexpected_check(scratch, previous):
    """T-MIG-9b (I-62; S-1): a CHECK that is absent, not the canonical list, not validated, without B3b's operations,
    or already allowing ``create_feedback`` stops the upgrade, which changes nothing."""
    ours = "operation IN ('create_vehicle', 'confirm_vehicle')"
    for setup, message in (
            (set_check(f"CHECK ({ours})")[:1], "missing or not the expected list"),
            (set_check(f"CHECK ({ours} OR length(key) > 99)"), "missing or not the expected list"),
            (set_check(f"CHECK ({ours}) NOT VALID"), "missing or not the expected list"),
            (set_check("CHECK (operation IN ('create_vehicle', 'confirm_vehicle', 'It''s odd'))"),
             "missing or not the expected list"),
            (set_check("CHECK (operation IN ('create_vehicle', 'start_call'))"), "lacks confirm_vehicle"),
            (set_check("CHECK (operation IN ('create_vehicle', 'confirm_vehicle', 'create_feedback'))"),
             "already allows create_feedback")):
        _sql(scratch.db_admin, *setup)
        before = schema(scratch.db_admin)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0 and message in result.stderr, (setup, result.stderr[-400:])
        assert schema(scratch.db_admin) == before
        # Back to the shipped CHECK for the next case.
        _sql(scratch.db_admin, f"ALTER TABLE {KEYS} DROP CONSTRAINT IF EXISTS {OPERATION_CHECK}",
             set_check(f"CHECK ({ours})")[1])


@pytest.mark.parametrize("expression,message", [
    ("CHECK (operation IN ('create_vehicle', 'confirm_vehicle'))", "does not allow create_feedback"),
    ("CHECK (operation IN ('create_vehicle', 'confirm_vehicle', 'create_feedback') OR false IS NULL)",
     "missing or not the expected list"),
])
def test_the_downgrade_stops_at_an_unexpected_check(scratch, head, expression, message):
    """T-MIG-9b (I-62), downgrade side."""
    _sql(scratch.db_admin, *set_check(expression))
    before = schema(scratch.db_admin)
    result = run_alembic(head, "downgrade", PREVIOUS)
    assert result.returncode != 0 and message in result.stderr
    assert schema(scratch.db_admin) == before


def test_preflight_refuses_without_modification(scratch, previous):
    """I-50: the preflight never adopts an existing object."""
    for ddl, undo, message in (
            ("CREATE TABLE carvis.feedback (id int)", "DROP TABLE carvis.feedback", "carvis.feedback already exists"),
            ("CREATE DOMAIN carvis.feedback AS int", "DROP DOMAIN carvis.feedback",
             "A type named carvis.feedback already exists"),
            ("CREATE FUNCTION carvis.feedback_admit() RETURNS int LANGUAGE sql AS 'SELECT 1'",
             "DROP FUNCTION carvis.feedback_admit()", "carvis.feedback_admit() already exists")):
        _sql(scratch.db_admin, "SET ROLE carvis_owner", ddl, "RESET ROLE")
        before = schema(scratch.db_admin)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0 and message in result.stderr
        assert schema(scratch.db_admin) == before
        _sql(scratch.db_admin, "SET ROLE carvis_owner", undo, "RESET ROLE")


# --- privileges and RLS (T-RLS-4; I-46, I-50) -------------------------------------------------------------------

def test_exact_columns_privileges_and_forced_rls(scratch, migrator):
    """T-RLS-4 (I-46, I-50): the only free-form column type is ``kind``'s, bounded by its CHECK; RLS is enabled and
    forced; ``carvis_app`` holds SELECT, DELETE and INSERT on two columns; nobody may UPDATE; with issuer roles present
    and a hosted-platform default ACL, neither PUBLIC nor an issuer role holds anything; only ``carvis_app`` may DELETE
    a key row."""
    issuers = ("anon", "authenticated", "service_role")
    _sql(scratch.admin, *[f"CREATE ROLE {role} NOLOGIN" for role in issuers])
    default_acl = ("ALTER DEFAULT PRIVILEGES FOR ROLE carvis_owner IN SCHEMA carvis {} SELECT, UPDATE, DELETE ON TABLES "
                   "{} anon, authenticated, service_role")
    try:
        ok(run_alembic(migrator, "upgrade", PREVIOUS))
        _sql(scratch.db_admin, default_acl.format("GRANT", "TO"))
        ok(run_alembic(migrator, "upgrade", HEAD))
        _sql(scratch.db_admin, default_acl.format("REVOKE", "FROM"))
        assert violations(scratch.db_admin) == []
        assert admin(scratch, "SELECT attname, format_type(atttypid, atttypmod), attnotnull FROM pg_attribute "
                              "WHERE attrelid = 'carvis.feedback'::regclass AND attnum > 0 ORDER BY attnum") == [
            ("id", "uuid", True), ("workspace_id", "uuid", True), ("conversation_id", "uuid", True),
            ("turn_id", "uuid", True), ("user_id", "uuid", True), ("kind", "text", True),
            ("created_at", "timestamp with time zone", True)]
        assert admin(scratch, "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                              "WHERE oid = 'carvis.feedback'::regclass") == [(True, True)]
        held = {role: {p for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
                       if admin(scratch, f"SELECT has_table_privilege('{role}', 'carvis.feedback', '{p}')")[0][0]}
                for role in ("carvis_app", "carvis_worker", "carvis_bootstrap", "carvis_provisioner", *issuers)}
        assert held == {"carvis_app": {"SELECT", "DELETE"}, "carvis_worker": {"SELECT"},
                        **{role: set() for role in ("carvis_bootstrap", "carvis_provisioner", *issuers)}}
        assert admin(scratch, "SELECT attname FROM pg_attribute WHERE attrelid = 'carvis.feedback'::regclass AND "
                              "attnum > 0 AND has_column_privilege('carvis_app', attrelid, attnum, 'INSERT') "
                              "ORDER BY 1") == [("kind",), ("turn_id",)]
        assert admin(scratch, "SELECT rolname FROM pg_roles WHERE NOT rolsuper AND rolname ~ '^(carvis|anon|auth|serv)' "
                              f"AND has_table_privilege(oid, '{KEYS}', 'DELETE') ORDER BY 1") == [
            ("carvis_app",), ("carvis_owner",)]
        for role in issuers:
            assert admin(scratch, f"SELECT has_type_privilege('{role}', 'carvis.feedback', 'USAGE'), "
                                  f"has_function_privilege('{role}', 'carvis.feedback_admit()', 'EXECUTE')") == \
                [(False, False)]
    finally:
        for role in issuers:
            _sql(scratch.db_admin, f"DROP OWNED BY {role}")
            _sql(scratch.admin, f"DROP ROLE IF EXISTS {role}")


# --- catalog rules (T-CAT-1, T-CAT-2; I-50, I-66) ----------------------------------------------------------------

def drifts(scratch, cases, search_path: str | None = None) -> None:
    """For each ``(statements, codes)``: apply the statements as the superuser in one transaction, require exactly
    ``codes`` from the catalog check, and roll back."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    from db.catalog import violations as check

    engine = create_engine(_url(scratch.db_admin).replace("postgresql://", "postgresql+psycopg://", 1),
                           poolclass=NullPool)
    try:
        with engine.connect() as connection:
            for statements, codes in cases:
                if search_path:
                    connection.exec_driver_sql(f"SET LOCAL search_path = {search_path}")
                path = connection.exec_driver_sql("SHOW search_path").scalar()
                for statement in statements:
                    connection.exec_driver_sql(statement)
                assert check(connection, migration_login=MIGRATOR) == sorted(codes), statements
                assert connection.exec_driver_sql("SHOW search_path").scalar() == path  # the caller's, restored
                connection.rollback()
    finally:
        engine.dispose()


def _recreated(table: str, name: str, command: str, role: str, using: str | None, check: str | None,
               kind: str = "PERMISSIVE") -> list[str]:
    return [f"DROP POLICY {name} ON carvis.{table}",
            f"CREATE POLICY {name} ON carvis.{table} AS {kind} FOR {command} TO {role}"
            + (f" USING ({using})" if using else "") + (f" WITH CHECK ({check})" if check else "")]


def test_every_policy_drift_is_reported(scratch, head):
    """T-CAT-1 (I-50, I-58; S-4): on both tables, an extra DELETE, ``FOR ALL`` or restrictive policy, and each listed
    policy dropped or changed in its roles (``PUBLIC`` included), command, permissiveness, USING or WITH CHECK."""
    cases = [([], [])]
    for table in ("idempotency_keys", "feedback"):
        for extra in ("FOR DELETE TO carvis_app USING (true)", "FOR ALL TO carvis_app USING (true)",
                      "AS RESTRICTIVE FOR SELECT TO carvis_app USING (true)"):
            cases.append(([f"CREATE POLICY extra ON carvis.{table} {extra}"], [f"unexpected_policy:{table}:extra"]))
    for (table, name), (command, _, roles, using, check) in EXACT_POLICIES.items():
        if table not in ("idempotency_keys", "feedback"):
            continue  # tested with the package that made them exact
        changed, on = [f"policy:{table}:{name}"], f"{name} ON carvis.{table}"
        other = "carvis_app" if roles == ("carvis_worker",) else "carvis_worker"
        cases += [([f"DROP POLICY {on}"], [f"policy_missing:{table}:{name}"]),
                  ([f"ALTER POLICY {on} TO {other}"], changed),
                  ([f"ALTER POLICY {on} TO carvis_app, carvis_worker"], changed),
                  ([f"ALTER POLICY {on} TO PUBLIC"], changed),
                  (_recreated(table, name, "ALL", roles[0], using, check), changed),
                  (_recreated(table, name, command, roles[0], using, check, "RESTRICTIVE"), changed)]
        if using is not None:
            # Widened to the tenant; the policy that is the tenant shape already is opened completely.
            cases.append(([f"ALTER POLICY {on} USING ({'true' if name == 'feedback_tenant_read' else WS})"], changed))
        if check is not None:
            cases.append(([f"ALTER POLICY {on} WITH CHECK ({WS})"], changed))
    # Same permissive command, one condition fewer: the slot DELETE without its operation.
    cases.append(([f"ALTER POLICY idempotency_keys_own_feedback_delete ON {KEYS} USING ({OWN})"],
                  ["policy:idempotency_keys:idempotency_keys_own_feedback_delete"]))
    drifts(scratch, cases)


def test_a_policy_calling_a_lookalike_function_is_reported_under_any_search_path(scratch, head):
    """T-CAT-1 (I-50): expressions are compared with only ``pg_catalog`` on the path. A policy calling another schema's
    ``current_setting`` is reported even when that schema comes first on the caller's path (where PostgreSQL would
    render it unqualified, like the built-in); the shipped policies stay clean there."""
    lookalike = ["CREATE SCHEMA evil",
                 "CREATE FUNCTION evil.current_setting(text, boolean) RETURNS text LANGUAGE sql AS "
                 "$$SELECT pg_catalog.current_setting($1, $2)$$"]
    evil = WS.replace("current_setting(", "evil.current_setting(")
    drifts(scratch, [(lookalike, []),
                     ([*lookalike, f"ALTER POLICY feedback_tenant_read ON carvis.feedback USING ({evil})"],
                      ["policy:feedback:feedback_tenant_read"])], search_path="evil, pg_catalog")


def test_privilege_trigger_and_rls_drift_is_reported(scratch, head):
    """T-CAT-1, T-RLS-4 (I-47, I-50): grants, the admit trigger and forced RLS on ``feedback``, and the key-row DELETE,
    are exact."""
    recreate = ["DROP TRIGGER feedback_admit ON carvis.feedback",
                "CREATE TRIGGER feedback_admit AFTER INSERT ON carvis.feedback FOR EACH ROW "
                "EXECUTE FUNCTION carvis.feedback_admit()"]
    drifts(scratch, [
        (["GRANT UPDATE ON carvis.feedback TO carvis_app"], ["table_privileges:carvis_app:feedback"]),
        (["GRANT INSERT (user_id) ON carvis.feedback TO carvis_app"], ["table_privileges:carvis_app:feedback"]),
        (["GRANT DELETE ON carvis.feedback TO carvis_worker"], ["table_privileges:carvis_worker:feedback"]),
        ([f"REVOKE DELETE ON {KEYS} FROM carvis_app"], ["table_privileges:carvis_app:idempotency_keys"]),
        ([f"GRANT DELETE ON {KEYS} TO carvis_worker"], ["table_privileges:carvis_worker:idempotency_keys"]),
        (["ALTER TABLE carvis.feedback NO FORCE ROW LEVEL SECURITY"], ["rls_not_forced:feedback"]),
        (["ALTER TABLE carvis.feedback DISABLE TRIGGER feedback_admit"],
         ["history_trigger:feedback:feedback_admit"]),
        (recreate, ["history_trigger:feedback:feedback_admit"]),
        (recreate[:1], ["history_trigger_missing:feedback:feedback_admit"]),
        (["CREATE TRIGGER extra AFTER INSERT ON carvis.feedback FOR EACH ROW "
          "EXECUTE FUNCTION carvis.feedback_admit()"], ["unexpected_trigger:feedback:extra"]),
    ])


def test_the_key_row_delete_is_a_violation_before_feedback_exists(scratch, previous):
    """T-CAT-1 (design section 2.5): at 0008 the DELETE grant and the DELETE policy are both violations."""
    drifts(scratch, [
        ([f"GRANT DELETE ON {KEYS} TO carvis_app"], ["table_privileges:carvis_app:idempotency_keys"]),
        ([f"CREATE POLICY idempotency_keys_own_feedback_delete ON {KEYS} FOR DELETE TO carvis_app "
          f"USING ({OWN} AND operation = 'create_feedback')"],
         ["unexpected_policy:idempotency_keys:idempotency_keys_own_feedback_delete"])])


def test_the_operation_check_must_keep_create_feedback(scratch, head):
    """T-CAT-2 (I-66): re-adding the CHECK without ``create_feedback``, dropping it, leaving it ``NOT VALID`` or
    changing its shape is reported; adding another operation is not."""
    listed = "operation IN ('create_vehicle', 'confirm_vehicle', 'create_feedback')"
    reported = [f"operation_check:{OPERATION_CHECK}"]
    drifts(scratch, [
        (set_check("CHECK (operation IN ('create_vehicle', 'confirm_vehicle', 'start_call'))"), reported),
        (set_check(f"CHECK ({listed})")[:1], reported),
        (set_check(f"CHECK ({listed}) NOT VALID"), reported),
        (set_check(f"CHECK ({listed} OR length(key) > 99)"), reported),
        (set_check("CHECK (operation IN ('create_vehicle', 'confirm_vehicle', 'create_feedback', 'start_call'))"), []),
    ])
