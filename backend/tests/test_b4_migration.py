# ci-shard: db-5
"""M2 B4: migration 0007 (conversations, calls, turns, webhook_events) on real PostgreSQL 16, at database level.

Each test names the design's test ID and invariant rows (B4 design note, sections 1 and 11). Statements run as
``carvis_app`` with a tenant context (``app.user_id``, ``app.workspace_ids``), as ``carvis_owner`` or as the superuser
only where a row says so (owner authority, disabled triggers in a rolled-back transaction). Same server requirements
as ``test_b1_migrations.py``; the helpers here are shared with ``test_b4_store.py`` and ``test_b4_concurrency.py``.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid

import psycopg
import pytest

from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2a_runtime_login import RUNTIME, runtime_login
from tests.test_b2b1_identity import as_role, ensure, violations
from tests.test_b3a_garage import garage_catalog

HEAD = "0007_conversations"
PREVIOUS = "0006_garage_api"
TABLES = ("conversations", "calls", "turns", "webhook_events")
TRIGGERS = ("conversations_admit", "conversations_guard", "conversations_end_calls", "calls_admit", "calls_guard",
            "turns_admit", "webhook_events_admit", "vehicles_end_conversations")
DERIVED = ("work_component", "work_operation", "work_spec_type", "pending_question", "grounded_turn_id",
           "visual_hypothesis")


# --- fixtures and helpers (shared by the B4 test modules) -----------------------------------------------

@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def login(scratch, head):
    url = scratch.login(RUNTIME)
    assert runtime_login(head, "grant", RUNTIME).returncode == 0
    return url


@pytest.fixture
def people(scratch, login):
    """Users a, b, c with personal workspaces; a shop workspace ``ws`` whose members are a and c (seeded as the
    admin: no runtime path creates a shared membership)."""
    ids = {who: str(ensure(login, f"user-{who}")[1][0]) for who in "abc"}
    out = dict(ids)
    for who in "abc":
        out["w" + who] = str(_sql(scratch.db_admin, "SELECT id FROM carvis.workspaces "
                                                    f"WHERE personal_owner_user_id = '{ids[who]}'", fetch=True)[0][0])
    shop = str(uuid.uuid4())
    # One statement string is one implicit transaction: from 0015 a shop must have an owner when it commits.
    _sql(scratch.db_admin, f"INSERT INTO carvis.workspaces (id, kind, name) VALUES ('{shop}', 'shop', 'Shop'); "
         f"INSERT INTO carvis.memberships VALUES ('{shop}', '{ids['a']}', 'owner'), ('{shop}', '{ids['c']}', 'member')")
    out["ws"] = shop
    return out


def ctx(p: dict, who: str) -> dict[str, str]:
    workspaces = [p["w" + who]] + ([p["ws"]] if who in "ac" else [])
    return {"app.user_id": p[who], "app.workspace_ids": "{" + ",".join(workspaces) + "}"}


def app(scratch, p, who, statements, fetch=True, role="carvis_app"):
    return as_role(scratch.db_admin, role, statements if isinstance(statements, list) else [statements],
                   ctx(p, who), fetch=fetch)


def admin(scratch, statement):
    return _sql(scratch.db_admin, statement, fetch=True)


def refused(exc_info) -> tuple[str, str | None]:
    return exc_info.value.sqlstate, exc_info.value.diag.constraint_name


def add_vehicle(scratch, p, who, workspace=None) -> str:
    return str(app(scratch, p, who, "INSERT INTO carvis.vehicles (workspace_id, year, make, model) VALUES "
                                    f"('{workspace or p['w' + who]}', 2019, 'Ford', 'F-150') RETURNING id")[0][0])


def add_snapshot(scratch, p, who, vehicle, version=1) -> str:
    return str(app(scratch, p, who, "INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) "
                                    f"VALUES ('{vehicle}', {version}) RETURNING id")[0][0])


def add_conversation(scratch, p, who, snapshot) -> str:
    return str(app(scratch, p, who, "INSERT INTO carvis.conversations (vehicle_snapshot_id) "
                                    f"VALUES ('{snapshot}') RETURNING id")[0][0])


def add_call(scratch, p, who, conversation) -> str:
    return str(app(scratch, p, who, f"INSERT INTO carvis.calls (conversation_id) VALUES ('{conversation}') "
                                    "RETURNING id")[0][0])


def add_turn(scratch, p, who, call, tool_call_id="tool-1") -> str:
    return str(app(scratch, p, who, "INSERT INTO carvis.turns (call_id, tool_call_id, outcome) "
                                    f"VALUES ('{call}', '{tool_call_id}', 'answered') RETURNING id")[0][0])


def add_event(scratch, p, who, call, event_key="event-1") -> str:
    return str(app(scratch, p, who, "INSERT INTO carvis.webhook_events (call_id, event_key, response) "
                                    f"VALUES ('{call}', '{event_key}', '{{\"status\": \"ok\"}}') RETURNING id")[0][0])


def chain(scratch, p, who="a", workspace=None) -> dict[str, str]:
    """A vehicle, its snapshot, a conversation on it and an open call, for ``who``."""
    v = add_vehicle(scratch, p, who, workspace)
    s = add_snapshot(scratch, p, who, v)
    c = add_conversation(scratch, p, who, s)
    return {"vehicle": v, "snapshot": s, "conversation": c, "call": add_call(scratch, p, who, c)}


def archive(scratch, p, who, vehicle):
    app(scratch, p, who, f"UPDATE carvis.vehicles SET archived_at = now() WHERE id = '{vehicle}'", fetch=False)


def patch(scratch, p, who, vehicle):
    app(scratch, p, who, f"UPDATE carvis.vehicles SET make = 'Changed' WHERE id = '{vehicle}'", fetch=False)


def owner_archive(scratch, vehicle):
    """Archive outside the runtime boundary (the owner, with forced RLS lifted on vehicles only) and with the archive
    cascade off, at every revision: up to 0009 it ended nothing here anyway, from 0010 (M2 B5a) it does not depend on
    who archives. Isolates the archived refusals of the admit triggers from the cascade's ending of conversations."""
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL ROLE carvis_owner")
        conn.execute("ALTER TABLE carvis.vehicles NO FORCE ROW LEVEL SECURITY")
        conn.execute("ALTER TABLE carvis.vehicles DISABLE TRIGGER vehicles_end_conversations")
        conn.execute(f"UPDATE carvis.vehicles SET archived_at = now() WHERE id = '{vehicle}'")
        conn.execute("ALTER TABLE carvis.vehicles ENABLE TRIGGER vehicles_end_conversations")
        conn.execute("ALTER TABLE carvis.vehicles FORCE ROW LEVEL SECURITY")


def end_conversation(scratch, p, who, conversation):
    app(scratch, p, who, "UPDATE carvis.conversations SET ended_at = now(), end_reason = 'user' "
                         f"WHERE id = '{conversation}'", fetch=False)


def conversation_row(scratch, conversation) -> dict:
    cursor_rows = admin(scratch, "SELECT to_jsonb(c) FROM carvis.conversations c "
                                 f"WHERE id = '{conversation}'")
    return cursor_rows[0][0]


def call_row(scratch, call) -> dict:
    return admin(scratch, f"SELECT to_jsonb(k) FROM carvis.calls k WHERE id = '{call}'")[0][0]


def count(scratch, table, where="true") -> int:
    return admin(scratch, f"SELECT count(*) FROM carvis.{table} WHERE {where}")[0][0]


def set_state(scratch, p, who, conversation, turn=None):
    """Every derived-state column populated, by the owner."""
    grounded = f"'{turn}'" if turn else "NULL"
    app(scratch, p, who, "UPDATE carvis.conversations SET work_component = 'brakes', work_operation = 'replace', "
                         "work_spec_type = 'torque', pending_question = 'What is the torque?', "
                         f"grounded_turn_id = {grounded}, visual_hypothesis = '{{\"part\": \"caliper\"}}' "
                         f"WHERE id = '{conversation}'", fetch=False)


def tenant_connection(scratch, p, who, isolation: str | None = None):
    conn = psycopg.connect(scratch.db_admin)
    if isolation:
        conn.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
    conn.execute("SET LOCAL ROLE carvis_app")
    for name, value in ctx(p, who).items():
        conn.execute("SELECT set_config(%s, %s, true)", (name, value))
    return conn


def driver(statement: str) -> str:
    """A store statement (SQLAlchemy ``:name`` binds) in psycopg form, so a test replays exactly the store's SQL."""
    return re.sub(r"(?<![:\w]):([a-z_]+)", r"%(\1)s", statement)


def wait_until_blocked(scratch, pid: int | None = None, timeout: float = 5.0) -> int:
    """Wait until ``pid`` (or any other backend of this database) waits on a lock; returns its pid. Polls
    ``pg_stat_activity`` with a timeout (never a fixed sleep as synchronization)."""
    deadline = time.monotonic() + timeout
    query = ("SELECT pid FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock' "
             + (f"AND pid = {pid}" if pid else "AND pid <> pg_backend_pid()"))
    while time.monotonic() < deadline:
        rows = admin(scratch, query)
        if rows:
            return rows[0][0]
        time.sleep(0.02)
    raise AssertionError("the second transaction never blocked")


def in_thread(fn):
    result: dict = {}

    def run():
        try:
            result["value"] = fn()
        except Exception as exc:  # noqa: BLE001 - surfaced to the test
            result["error"] = exc
    thread = threading.Thread(target=run)
    thread.start()
    return thread, result


def joined(thread, result, timeout: float = 15.0):
    thread.join(timeout)
    assert not thread.is_alive(), "the blocked transaction never finished"
    return result


# --- migration (T-MIG-1 … T-MIG-5; I-01, I-03, I-36, I-41, I-46) -----------------------------------------

def _trigger_rows(scratch):
    return admin(scratch, "SELECT c.relname, g.tgname, g.tgenabled FROM pg_trigger g JOIN pg_class c "
                          "ON c.oid = g.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
                          "WHERE n.nspname = 'carvis' AND NOT g.tgisinternal ORDER BY 1, 2")


def test_round_trip_and_catalog(scratch, migrator):
    """T-MIG-1 (I-01, I-03, I-36, I-41): 0006 → 0007 → 0006 → 0007, catalog clean and schema identical each way."""
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    before = garage_catalog(scratch.db_admin)
    ok(run_alembic(migrator, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    after = garage_catalog(scratch.db_admin)
    enabled = {name: state for _, name, state in _trigger_rows(scratch)}
    assert all(enabled[name] == "O" for name in TRIGGERS), enabled
    assert {r[0] for r in after["policies"]} >= set(TABLES)
    # B3 objects unchanged apart from the one AFTER trigger on vehicles (I-41).
    b3 = ("vehicles", "vehicle_snapshots")
    assert [r for r in after["triggers"] if r[0] in b3] == sorted(
        [r for r in before["triggers"] if r[0] in b3] + [("vehicles", "vehicles_end_conversations", 17, "O")])
    assert [r for r in after["routines"] if "vehicle" in r[0] and "end_conversations" not in r[0]] == \
        [r for r in before["routines"] if "vehicle" in r[0]]
    ok(run_alembic(migrator, "downgrade", PREVIOUS))
    assert violations(scratch.db_admin) == []
    assert garage_catalog(scratch.db_admin) == before
    ok(run_alembic(migrator, "upgrade", HEAD))
    assert garage_catalog(scratch.db_admin) == after


def _lone_row(scratch, table: str) -> None:
    """A single row in ``table`` alone, inserted by the superuser with triggers and foreign keys off
    (``session_replication_role = replica``), so each table's downgrade guard is exercised on its own."""
    values = {
        "conversations": "(gen_random_uuid(), gen_random_uuid(), gen_random_uuid())",
        "calls": "(gen_random_uuid(), gen_random_uuid(), 1, 'created')",
        "turns": "(gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 1, 't', 'answered')",
        "webhook_events": "(gen_random_uuid(), gen_random_uuid(), 'e', '{}')",
    }[table]
    columns = {
        "conversations": "(workspace_id, user_id, vehicle_snapshot_id)",
        "calls": "(workspace_id, conversation_id, generation, status)",
        "turns": "(workspace_id, conversation_id, vehicle_snapshot_id, call_id, seq, tool_call_id, outcome)",
        "webhook_events": "(workspace_id, call_id, event_key, response)",
    }[table]
    _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica",
         f"INSERT INTO carvis.{table} {columns} VALUES {values}", "COMMIT")


@pytest.mark.parametrize("table", TABLES)
def test_downgrade_refuses_with_a_row_in_each_table(scratch, head, table):
    """T-MIG-2 (I-36): a row in any one table refuses the downgrade, which changes nothing."""
    _lone_row(scratch, table)
    before = garage_catalog(scratch.db_admin)
    result = run_alembic(head, "downgrade", PREVIOUS)
    assert result.returncode != 0 and f"Conversation tables contain rows ({table})" in result.stderr
    assert garage_catalog(scratch.db_admin) == before


@pytest.mark.parametrize("step", ["tables", "triggers", "policies"])
def test_forced_failure_leaves_0006_intact(scratch, migrator, step):
    """T-MIG-3 (I-36)."""
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    before = garage_catalog(scratch.db_admin)
    result = run_alembic(migrator, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
    assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
    assert garage_catalog(scratch.db_admin) == before
    assert admin(scratch, "SELECT version_num FROM carvis_migrations.alembic_version") == [(PREVIOUS,)]


def test_forced_failure_in_downgrade_leaves_0007_intact(scratch, head):
    """T-MIG-3 (I-36), downgrade side."""
    before = garage_catalog(scratch.db_admin)
    result = run_alembic(head, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT="downgrade_drop")
    assert result.returncode != 0 and "forced failure at downgrade_drop" in result.stderr
    assert garage_catalog(scratch.db_admin) == before


def test_fail_hook_is_ignored_outside_local(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    ok(run_alembic(migrator, "upgrade", HEAD, CARVIS_ENV="production", CARVIS_TEST_FAIL_AT="tables"))


def test_every_revision_passes_the_head_catalog_from_base(scratch, migrator):
    """T-MIG-4 (I-36, I-46; Claude B-1): base → 0004 → 0005 → 0006 → 0007, each migration's own postconditions run
    with the head catalog and the check is empty at every revision."""
    for revision in ("0004_identity", "0005_garage", PREVIOUS, HEAD):
        ok(run_alembic(migrator, "upgrade", revision))
        assert violations(scratch.db_admin) == [], revision


def test_downgrades_to_0005_pass_their_postconditions(scratch, head):
    """T-MIG-5 (I-36, I-46): 0007 → 0006 → 0005, empty catalog check after each, then back to 0007."""
    for revision in (PREVIOUS, "0005_garage"):
        ok(run_alembic(head, "downgrade", revision))
        assert violations(scratch.db_admin) == [], revision
    ok(run_alembic(head, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []


@pytest.mark.parametrize("ddl,message", [
    ("CREATE TABLE carvis.turns (id int)", "carvis.turns already exists"),
    ("CREATE DOMAIN carvis.calls AS int", "A type named carvis.calls already exists"),
    ("CREATE FUNCTION carvis.calls_guard() RETURNS int LANGUAGE sql AS 'SELECT 1'", "carvis.calls_guard() already"),
])
def test_preflight_refuses_without_modification(scratch, migrator, ddl, message):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    _sql(scratch.db_admin, "SET ROLE carvis_owner", ddl, "RESET ROLE")
    before = garage_catalog(scratch.db_admin)
    result = run_alembic(migrator, "upgrade", HEAD)
    assert result.returncode != 0 and message in result.stderr
    assert garage_catalog(scratch.db_admin) == before


# --- privileges, RLS and the catalog (T-RLS-1, T-RLS-2, T-RLS-3; I-02, I-03, I-29, I-46) ----------------------

def test_exact_privileges_forced_rls_and_no_public_acl(scratch, migrator):
    """T-RLS-1 (I-02, I-03): with issuer roles present, the head catalog is clean; nothing PUBLIC or issuer, no
    TRUNCATE, DELETE or REFERENCES for any runtime role, and RLS is enabled and forced on the four tables."""
    _sql(scratch.admin, "CREATE ROLE anon NOLOGIN", "CREATE ROLE authenticated NOLOGIN",
         "CREATE ROLE service_role NOLOGIN")
    try:
        ok(run_alembic(migrator, "upgrade", HEAD))
        assert violations(scratch.db_admin) == []
        rows = admin(scratch, "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c "
                              "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'carvis' "
                              f"AND c.relname IN {TABLES} ORDER BY 1")
        assert rows == sorted((t, True, True) for t in TABLES)
        for role in ("carvis_app", "carvis_worker", "carvis_bootstrap", "carvis_provisioner", "anon",
                     "authenticated", "service_role"):
            for table in TABLES:
                for privilege in ("TRUNCATE", "DELETE", "REFERENCES", "TRIGGER"):
                    assert admin(scratch, f"SELECT has_table_privilege('{role}', 'carvis.{table}', "
                                          f"'{privilege}')") == [(False,)], (role, table, privilege)
            for routine in TRIGGERS:
                assert admin(scratch, f"SELECT has_function_privilege('{role}', 'carvis.{routine}()', "
                                      "'EXECUTE')") == [(False,)], (role, routine)
        for role in ("anon", "authenticated", "service_role", "carvis_bootstrap", "carvis_provisioner"):
            for table in TABLES:
                assert admin(scratch, f"SELECT has_table_privilege('{role}', 'carvis.{table}', 'SELECT')") == \
                    [(False,)]
                assert admin(scratch, f"SELECT has_type_privilege('{role}', 'carvis.{table}', 'USAGE')") == \
                    [(False,)]
    finally:
        for role in ("anon", "authenticated", "service_role"):
            _sql(scratch.db_admin, f"DROP OWNED BY {role}")
            _sql(scratch.admin, f"DROP ROLE IF EXISTS {role}")


def test_policies_are_exactly_workspace_scoped(scratch, head):
    """T-RLS-1 (I-02): each table's policies are exactly the tenant predicate for the listed roles and commands,
    including the INSERT and UPDATE WITH CHECK layers that the admit triggers and grants otherwise mask."""
    tenant = "(workspace_id = ANY ((NULLIF(current_setting('app.workspace_ids'::text, true), ''::text))::uuid[]))"
    expected = []
    for table in TABLES:
        expected += [(table, f"{table}_tenant_insert", "{carvis_app}", "INSERT", None, tenant),
                     (table, f"{table}_tenant_read", "{carvis_app,carvis_worker}", "SELECT", tenant, None)]
        if table in ("conversations", "calls"):
            expected.append((table, f"{table}_tenant_update", "{carvis_app}", "UPDATE", tenant, tenant))
    assert admin(scratch, "SELECT tablename, policyname, roles::text, cmd, qual, with_check FROM pg_policies "
                          f"WHERE schemaname = 'carvis' AND tablename IN {TABLES} ORDER BY 1, 2") == sorted(expected)


def test_unfiltered_updates_touch_only_the_callers_rows(scratch, people):
    """T-RLS-3 (I-02; S-3): an UPDATE without WHERE reads no column, so only the UPDATE policy bounds its targets;
    b's unfiltered updates reach none of a's rows (the guards would refuse them)."""
    a, b = chain(scratch, people, "a"), chain(scratch, people, "b")
    app(scratch, people, "b", "UPDATE carvis.conversations SET last_activity_at = now()", fetch=False)
    app(scratch, people, "b", "UPDATE carvis.calls SET status = 'ended', ended_at = now(), end_reason = 'app'",
        fetch=False)
    assert call_row(scratch, a["call"])["status"] == "created" and call_row(scratch, b["call"])["status"] == "ended"


def _recreate(trigger_ddl: str, table: str, name: str) -> list[str]:
    return ["SET ROLE carvis_owner", f"DROP TRIGGER {name} ON carvis.{table}", trigger_ddl, "RESET ROLE"]


@pytest.mark.parametrize("setup,code", [
    # A CONVERSATION_TRIGGERS entry changed to BEFORE, a wrong UPDATE OF column, a dropped WHEN, disabled, missing.
    (_recreate("CREATE TRIGGER conversations_end_calls BEFORE UPDATE OF ended_at ON carvis.conversations FOR EACH ROW "
               "WHEN (OLD.ended_at IS NULL AND NEW.ended_at IS NOT NULL) "
               "EXECUTE FUNCTION carvis.conversations_end_calls()", "conversations", "conversations_end_calls"),
     "conversation_trigger:conversations:conversations_end_calls"),
    (_recreate("CREATE TRIGGER conversations_end_calls AFTER UPDATE OF end_reason ON carvis.conversations FOR EACH "
               "ROW WHEN (OLD.ended_at IS NULL AND NEW.ended_at IS NOT NULL) "
               "EXECUTE FUNCTION carvis.conversations_end_calls()", "conversations", "conversations_end_calls"),
     "conversation_trigger:conversations:conversations_end_calls"),
    (_recreate("CREATE TRIGGER vehicles_end_conversations AFTER UPDATE OF archived_at ON carvis.vehicles FOR EACH ROW "
               "EXECUTE FUNCTION carvis.vehicles_end_conversations()", "vehicles", "vehicles_end_conversations"),
     "conversation_trigger:vehicles:vehicles_end_conversations"),
    (_recreate("CREATE TRIGGER calls_guard BEFORE UPDATE ON carvis.calls FOR EACH STATEMENT "
               "EXECUTE FUNCTION carvis.calls_guard()", "calls", "calls_guard"),
     "conversation_trigger:calls:calls_guard"),
    (_recreate("CREATE TRIGGER turns_admit BEFORE INSERT ON carvis.turns FOR EACH ROW "
               "EXECUTE FUNCTION carvis.webhook_events_admit()", "turns", "turns_admit"),
     "conversation_trigger:turns:turns_admit"),
    (["ALTER TABLE carvis.calls DISABLE TRIGGER calls_admit"], "conversation_trigger:calls:calls_admit"),
    (["ALTER TABLE carvis.conversations ENABLE REPLICA TRIGGER conversations_guard"],
     "conversation_trigger:conversations:conversations_guard"),
    (["SET ROLE carvis_owner", "DROP TRIGGER webhook_events_admit ON carvis.webhook_events", "RESET ROLE"],
     "conversation_trigger_missing:webhook_events:webhook_events_admit"),
    # Grants widened, forced RLS lifted.
    (["GRANT DELETE ON carvis.turns TO carvis_app"], "table_privileges:carvis_app:turns"),
    (["GRANT UPDATE (user_id) ON carvis.conversations TO carvis_app"], "table_privileges:carvis_app:conversations"),
    (["GRANT UPDATE (generation) ON carvis.calls TO carvis_app"], "table_privileges:carvis_app:calls"),
    (["GRANT UPDATE (response) ON carvis.webhook_events TO carvis_app"], "table_privileges:carvis_app:webhook_events"),
    (["GRANT INSERT (workspace_id) ON carvis.calls TO carvis_app"], "table_privileges:carvis_app:calls"),
    (["GRANT INSERT ON carvis.turns TO carvis_worker"], "table_privileges:carvis_worker:turns"),
    (["ALTER TABLE carvis.webhook_events NO FORCE ROW LEVEL SECURITY"], "rls_not_forced:webhook_events"),
])
def test_catalog_detects_conversation_drift(scratch, head, setup, code):
    """T-RLS-1 (I-03, I-46): each drift on a scratch copy is reported."""
    _sql(scratch.db_admin, *setup)
    assert code in violations(scratch.db_admin)


@pytest.mark.parametrize("table", ["conversations", "calls", "turns", "webhook_events", "vehicles"])
def test_catalog_detects_an_extra_trigger(scratch, head, table):
    """T-RLS-1 (I-46): an extra non-internal trigger on any of the five tables breaks the exact trigger set, which is
    what makes the trigger-depth admission (I-42) sound."""
    _sql(scratch.db_admin, "SET ROLE carvis_owner",
         "CREATE FUNCTION carvis.b4_extra() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN RETURN NULL; END$$",
         f"CREATE TRIGGER b4_extra AFTER INSERT ON carvis.{table} FOR EACH ROW EXECUTE FUNCTION carvis.b4_extra()",
         "REVOKE ALL ON FUNCTION carvis.b4_extra() FROM PUBLIC", "RESET ROLE")
    assert f"unexpected_trigger:{table}:b4_extra" in violations(scratch.db_admin)


def test_conversation_trigger_rule_is_conditional(scratch, migrator):
    """I-46: at 0006 the vehicles table exists without the conversation triggers and the head catalog is clean."""
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    assert violations(scratch.db_admin) == []


@pytest.mark.parametrize("role", ["carvis_app", "carvis_worker"])
def test_no_context_means_no_rows_and_inserts_fail(scratch, people, role):
    """T-RLS-2 (I-02)."""
    c = chain(scratch, people, "a")
    add_turn(scratch, people, "a", c["call"])
    add_event(scratch, people, "a", c["call"])
    for table in TABLES:
        assert as_role(scratch.db_admin, role, [f"SELECT * FROM carvis.{table}"], fetch=True) == []
    # Without a principal the admit trigger refuses first; with a principal but no workspaces, WITH CHECK refuses.
    with pytest.raises(psycopg.Error) as exc:
        as_role(scratch.db_admin, "carvis_app", [f"INSERT INTO carvis.conversations (vehicle_snapshot_id) "
                                                 f"VALUES ('{c['snapshot']}')"])
    assert refused(exc) == ("42501", "conversations_principal")
    with pytest.raises(psycopg.Error) as exc:
        as_role(scratch.db_admin, "carvis_app", [f"INSERT INTO carvis.calls (conversation_id) "
                                                 f"VALUES ('{c['conversation']}')"], {"app.user_id": people["a"]})
    assert refused(exc) == ("23503", "calls_conversation_visible")


def test_another_workspace_is_refused_like_a_missing_row(scratch, people):
    """T-RLS-3 (I-02, I-29; S-2, S-4, S-6): user b cannot read, lock, end, extend or derive from a's rows; every
    refusal is identical to a nonexistent ID."""
    c = chain(scratch, people, "a")
    add_turn(scratch, people, "a", c["call"])
    add_event(scratch, people, "a", c["call"])
    for table in TABLES:
        assert app(scratch, people, "b", f"SELECT id FROM carvis.{table}") == []
    assert app(scratch, people, "b", f"SELECT id FROM carvis.conversations WHERE id = '{c['conversation']}' "
                                     "FOR NO KEY UPDATE") == []
    assert app(scratch, people, "b", f"SELECT id FROM carvis.calls WHERE id = '{c['call']}' FOR SHARE") == []
    assert app(scratch, people, "b", "UPDATE carvis.conversations SET ended_at = now(), end_reason = 'user' "
                                     f"WHERE id = '{c['conversation']}' RETURNING id") == []
    assert app(scratch, people, "b", "UPDATE carvis.calls SET status = 'ended', ended_at = now(), end_reason = 'app' "
                                     f"WHERE id = '{c['call']}' RETURNING id") == []
    missing = str(uuid.uuid4())
    for statement, constraint in (
            ("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES ('{}')", "conversations_snapshot_visible"),
            ("INSERT INTO carvis.calls (conversation_id) VALUES ('{}')", "calls_conversation_visible"),
            ("INSERT INTO carvis.turns (call_id, tool_call_id, outcome) VALUES ('{}', 't', 'answered')",
             "turns_call_visible"),
            ("INSERT INTO carvis.webhook_events (call_id, event_key, response) VALUES ('{}', 'e', '{{}}')",
             "webhook_events_call_visible")):
        target = {"conversations_snapshot_visible": c["snapshot"], "calls_conversation_visible": c["conversation"]}.get(
            constraint, c["call"])
        outcomes = []
        for value in (target, missing):
            with pytest.raises(psycopg.Error) as exc:
                app(scratch, people, "b", statement.format(value), fetch=False)
            outcomes.append((refused(exc), str(exc.value).replace(value, "<id>")))
        assert outcomes[0] == outcomes[1] and outcomes[0][0] == ("23503", constraint)
    assert conversation_row(scratch, c["conversation"])["ended_at"] is None
    assert call_row(scratch, c["call"])["status"] == "created"


# --- conversations (T-CONV-1 … T-CONV-4, T-UQ-1, T-STATE-1; I-04 … I-09, I-19, I-23) --------------------------

def test_create_is_refused_for_invisible_archived_or_stale_snapshots(scratch, people):
    """T-CONV-1 (I-05)."""
    vb = add_vehicle(scratch, people, "b")
    sb = add_snapshot(scratch, people, "b", vb)
    with pytest.raises(psycopg.Error) as exc:
        add_conversation(scratch, people, "a", sb)
    assert refused(exc) == ("23503", "conversations_snapshot_visible")
    v = add_vehicle(scratch, people, "a")
    s = add_snapshot(scratch, people, "a", v)
    patch(scratch, people, "a", v)
    with pytest.raises(psycopg.Error) as exc:
        add_conversation(scratch, people, "a", s)
    assert refused(exc) == ("55000", "conversations_snapshot_current")
    s2 = add_snapshot(scratch, people, "a", v, version=2)
    archive(scratch, people, "a", v)
    with pytest.raises(psycopg.Error) as exc:
        add_conversation(scratch, people, "a", s2)
    assert refused(exc) == ("55000", "conversations_vehicle_not_archived")
    assert count(scratch, "conversations") == 0


@pytest.mark.parametrize("column,value", [("user_id", "'{b}'"), ("workspace_id", "'{wb}'"), ("ended_at", "now()"),
                                          ("end_reason", "'user'"), ("pending_question", "'x'"),
                                          ("work_component", "'brakes'"), ("state_version", "7"),
                                          ("id", "gen_random_uuid()"), ("created_at", "now()")])
def test_supplied_identity_or_state_is_refused_by_grant(scratch, people, column, value):
    """T-CONV-2 (I-07; S-12): carvis_app may supply only the snapshot."""
    s = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app(scratch, people, "a", f"INSERT INTO carvis.conversations (vehicle_snapshot_id, {column}) VALUES "
                                  f"('{s}', {value.format(**people)})", fetch=False)


def test_owner_supplied_values_are_overwritten_and_a_principal_is_required(scratch, people):
    """T-CONV-2 (I-07, I-19): even the owner (forced RLS lifted) gets derived identity, an open row and empty
    state; without app.user_id the insert is refused."""
    s = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL ROLE carvis_owner")
        for table in ("conversations", "vehicle_snapshots", "vehicles"):
            conn.execute(f"ALTER TABLE carvis.{table} NO FORCE ROW LEVEL SECURITY")
        with pytest.raises(psycopg.Error) as exc, conn.transaction():
            conn.execute("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s)", (s,))
        assert refused(exc) == ("42501", "conversations_principal")
        conn.execute("SELECT set_config('app.user_id', %s, true)", (people["a"],))
        row = conn.execute(
            "INSERT INTO carvis.conversations (id, workspace_id, user_id, vehicle_snapshot_id, ended_at, end_reason, "
            "pending_question, work_component, state_version, created_at) VALUES (gen_random_uuid(), %s, %s, %s, "
            "now(), 'user', 'forged', 'forged', 9, '2000-01-01') RETURNING to_jsonb(conversations)",
            (people["wb"], people["b"], s)).fetchone()[0]
        conn.rollback()
    assert (row["workspace_id"], row["user_id"]) == (people["wa"], people["a"])
    assert row["ended_at"] is None and row["end_reason"] is None and row["state_version"] == 0
    assert all(row[name] is None for name in DERIVED) and row["created_at"] >= "2026"


def test_create_ends_the_users_other_conversations_and_their_calls(scratch, people):
    """T-CONV-3 (I-08, I-09; O-6): across the user's workspaces, in the creating transaction; others untouched."""
    personal = chain(scratch, people, "a")
    other_user = chain(scratch, people, "c", workspace=people["ws"])
    shop_vehicle = add_vehicle(scratch, people, "a", people["ws"])
    shop_snapshot = add_snapshot(scratch, people, "a", shop_vehicle)
    created = add_conversation(scratch, people, "a", shop_snapshot)
    old = conversation_row(scratch, personal["conversation"])
    assert old["end_reason"] == "superseded" and old["ended_at"] is not None
    assert (call_row(scratch, personal["call"])["status"], call_row(scratch, personal["call"])["end_reason"]) == \
        ("ended", "conversation_ended")
    assert conversation_row(scratch, other_user["conversation"])["ended_at"] is None
    assert call_row(scratch, other_user["call"])["status"] == "created"
    assert conversation_row(scratch, created)["ended_at"] is None
    assert count(scratch, "conversations", f"user_id = '{people['a']}' AND ended_at IS NULL") == 1


def test_the_snapshot_binding_is_immutable(scratch, people):
    """T-CONV-4 (I-04): no grant on the column, and the guard refuses the owner."""
    c = chain(scratch, people, "a")
    other = add_snapshot(scratch, people, "a", c["vehicle"])
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app(scratch, people, "a", f"UPDATE carvis.conversations SET vehicle_snapshot_id = '{other}' "
                                  f"WHERE id = '{c['conversation']}'", fetch=False)
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL ROLE carvis_owner")
        conn.execute("ALTER TABLE carvis.conversations NO FORCE ROW LEVEL SECURITY")
        conn.execute("SELECT set_config('app.user_id', %s, true)", (people["a"],))
        for change in (f"vehicle_snapshot_id = '{other}'", f"user_id = '{people['b']}'",
                       f"workspace_id = '{people['ws']}'", "created_at = now() - interval '1 day'"):
            with pytest.raises(psycopg.Error) as exc, conn.transaction():
                conn.execute(f"UPDATE carvis.conversations SET {change} WHERE id = '{c['conversation']}'")
            assert refused(exc) == ("55000", "conversations_identity_immutable"), change
        conn.rollback()


def test_one_open_conversation_per_user_is_structural(scratch, people):
    """T-UQ-1 (I-08): with conversations_admit disabled (superuser DDL, rolled back), the partial unique index alone
    refuses a second open conversation for one user."""
    c = chain(scratch, people, "a")
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("ALTER TABLE carvis.conversations DISABLE TRIGGER conversations_admit")
        with pytest.raises(psycopg.errors.UniqueViolation) as exc:
            conn.execute("INSERT INTO carvis.conversations (workspace_id, user_id, vehicle_snapshot_id) VALUES "
                         "(%s, %s, %s)", (people["wa"], people["a"], c["snapshot"]))
        assert exc.value.diag.constraint_name == "conversations_one_open_per_user"
        conn.rollback()


def test_ending_clears_derived_state_and_a_new_conversation_starts_empty(scratch, people):
    """T-STATE-1 (I-23; O-8): state on C1; creating C2 clears C1's state and C2 starts with none."""
    c = chain(scratch, people, "a")
    turn = add_turn(scratch, people, "a", c["call"])
    set_state(scratch, people, "a", c["conversation"], turn)
    before = conversation_row(scratch, c["conversation"])
    assert before["pending_question"] == "What is the torque?" and before["state_version"] == 1
    s2 = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))
    c2 = add_conversation(scratch, people, "a", s2)
    after = conversation_row(scratch, c["conversation"])
    assert all(after[name] is None for name in DERIVED) and after["state_version"] == 2
    fresh = conversation_row(scratch, c2)
    assert all(fresh[name] is None for name in DERIVED) and fresh["state_version"] == 0


def test_grounded_turn_must_belong_to_the_conversation(scratch, people):
    """I-23, S-5: grounded_turn_id points into the same conversation and workspace (composite FK)."""
    c1 = chain(scratch, people, "a")
    t1 = add_turn(scratch, people, "a", c1["call"])
    c2 = chain(scratch, people, "a")  # supersedes c1
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        app(scratch, people, "a", f"UPDATE carvis.conversations SET grounded_turn_id = '{t1}' "
                                  f"WHERE id = '{c2['conversation']}'", fetch=False)


def test_an_end_reason_needs_an_end(scratch, people):
    """T-TERM-1 (I-19): the guard refuses an end reason on an open conversation before the CHECK would."""
    c = chain(scratch, people, "a")
    with pytest.raises(psycopg.Error) as exc:
        app(scratch, people, "a", f"UPDATE carvis.conversations SET end_reason = 'user' WHERE id = '{c['conversation']}'",
            fetch=False)
    assert refused(exc) == ("55000", "conversations_end_only")
    assert conversation_row(scratch, c["conversation"])["end_reason"] is None


def test_an_ended_conversation_is_terminal_for_every_role(scratch, people):
    """T-TERM-1 (I-19): as carvis_app and as the owner with forced RLS lifted."""
    c = chain(scratch, people, "a")
    end_conversation(scratch, people, "a", c["conversation"])
    changes = ("ended_at = NULL, end_reason = NULL", "pending_question = 'x'", "last_activity_at = now()",
               "end_reason = 'superseded'", "ended_at = now()")
    for change in changes:
        with pytest.raises(psycopg.Error) as exc:
            app(scratch, people, "a", f"UPDATE carvis.conversations SET {change} WHERE id = '{c['conversation']}'",
                fetch=False)
        assert refused(exc) == ("55000", "conversations_ended_is_terminal"), change
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL ROLE carvis_owner")
        conn.execute("ALTER TABLE carvis.conversations NO FORCE ROW LEVEL SECURITY")
        conn.execute("SELECT set_config('app.user_id', %s, true)", (people["a"],))
        for change in changes:
            with pytest.raises(psycopg.Error) as exc, conn.transaction():
                conn.execute(f"UPDATE carvis.conversations SET {change} WHERE id = '{c['conversation']}'")
            assert refused(exc) == ("55000", "conversations_ended_is_terminal"), change
        conn.rollback()


# --- calls (T-CALL-1 … T-CALL-3, T-UQ-2, T-TERM-2; I-10, I-20, I-21, I-22) ------------------------------------

@pytest.mark.parametrize("condition,constraint", [("ended", "calls_conversation_open"),
                                                  ("archived", "calls_vehicle_not_archived"),
                                                  ("stale", "calls_snapshot_current")])
def test_start_call_is_refused(scratch, people, condition, constraint):
    """T-CALL-1 (I-21): each refusal on its own (the archive is the owner's, which ends nothing, so only the vehicle
    condition holds)."""
    c = chain(scratch, people, "a")
    {"ended": lambda: end_conversation(scratch, people, "a", c["conversation"]),
     "archived": lambda: owner_archive(scratch, c["vehicle"]),
     "stale": lambda: patch(scratch, people, "a", c["vehicle"])}[condition]()
    with pytest.raises(psycopg.Error) as exc:
        add_call(scratch, people, "a", c["conversation"])
    assert refused(exc) == ("55000", constraint)
    assert count(scratch, "calls") == 1


def test_a_new_call_supersedes_the_open_one(scratch, people):
    """T-CALL-2 (I-22)."""
    c = chain(scratch, people, "a")
    second = add_call(scratch, people, "a", c["conversation"])
    first_row, second_row = call_row(scratch, c["call"]), call_row(scratch, second)
    assert (first_row["generation"], first_row["status"], first_row["end_reason"]) == (1, "ended", "superseded")
    assert (second_row["generation"], second_row["status"]) == (2, "created")
    assert count(scratch, "calls", "status IN ('created', 'bound', 'active')") == 1


def test_one_open_call_per_conversation_is_structural(scratch, people):
    """T-UQ-2 (I-22): with calls_admit disabled (rolled back), the partial unique index refuses a second open call."""
    c = chain(scratch, people, "a")
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("ALTER TABLE carvis.calls DISABLE TRIGGER calls_admit")
        with pytest.raises(psycopg.errors.UniqueViolation) as exc:
            conn.execute("INSERT INTO carvis.calls (workspace_id, conversation_id, generation, status) VALUES "
                         "(%s, %s, 2, 'active')", (people["wa"], c["conversation"]))
        assert exc.value.diag.constraint_name == "calls_one_open_per_conversation"
        conn.rollback()


def test_ending_a_conversation_ends_its_open_call(scratch, people):
    """T-CALL-3 (I-10)."""
    c = chain(scratch, people, "a")
    end_conversation(scratch, people, "a", c["conversation"])
    row = call_row(scratch, c["call"])
    assert (row["status"], row["end_reason"]) == ("ended", "conversation_ended") and row["ended_at"] is not None


def test_an_ended_call_is_terminal_and_generations_are_never_reused(scratch, people):
    """T-TERM-2 (I-20)."""
    c = chain(scratch, people, "a")
    app(scratch, people, "a", "UPDATE carvis.calls SET status = 'ended', ended_at = now(), end_reason = 'app' "
                              f"WHERE id = '{c['call']}'", fetch=False)
    for change in ("status = 'active', ended_at = NULL, end_reason = NULL", "end_reason = 'provider'",
                   "status = 'failed'"):
        with pytest.raises(psycopg.Error) as exc:
            app(scratch, people, "a", f"UPDATE carvis.calls SET {change} WHERE id = '{c['call']}'", fetch=False)
        assert refused(exc) == ("55000", "calls_ended_is_terminal"), change
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL ROLE carvis_owner")
        conn.execute("ALTER TABLE carvis.calls NO FORCE ROW LEVEL SECURITY")
        conn.execute("SELECT set_config('app.user_id', %s, true)", (people["a"],))
        with pytest.raises(psycopg.Error) as exc:
            conn.execute(f"UPDATE carvis.calls SET status = 'active', ended_at = NULL, end_reason = NULL "
                         f"WHERE id = '{c['call']}'")
        assert refused(exc) == ("55000", "calls_ended_is_terminal")
        conn.rollback()
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("ALTER TABLE carvis.calls DISABLE TRIGGER calls_admit")
        with pytest.raises(psycopg.errors.UniqueViolation) as exc:
            conn.execute("INSERT INTO carvis.calls (workspace_id, conversation_id, generation, status, ended_at, "
                         "end_reason) VALUES (%s, %s, 1, 'ended', now(), 'app')", (people["wa"], c["conversation"]))
        assert exc.value.diag.constraint_name == "calls_conversation_id_generation_key"
        conn.rollback()


def test_call_identity_is_immutable_and_only_ending_is_allowed(scratch, people):
    """I-20: identity, generation and the provider binding never change; only open → ended/failed."""
    c = chain(scratch, people, "a")
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL ROLE carvis_owner")
        conn.execute("ALTER TABLE carvis.calls NO FORCE ROW LEVEL SECURITY")
        conn.execute("SELECT set_config('app.user_id', %s, true)", (people["a"],))
        for change, constraint in (("generation = 5", "calls_identity_immutable"),
                                   ("vapi_call_id = 'call-1'", "calls_identity_immutable"),
                                   ("status = 'active'", "calls_end_only"),
                                   ("status = 'bound'", "calls_end_only")):
            with pytest.raises(psycopg.Error) as exc, conn.transaction():
                conn.execute(f"UPDATE carvis.calls SET {change} WHERE id = '{c['call']}'")
            assert refused(exc) == ("55000", constraint), change
        conn.rollback()


# --- turns and events (T-TURN-1 … T-TURN-4, T-WH-3, T-FK-1, T-FK-2; I-13 … I-18, I-28, I-40) -----------------

CONDITIONS = ("ended", "archived", "stale", "superseded")


def _make(condition, scratch, p, c):
    {"ended": lambda: end_conversation(scratch, p, "a", c["conversation"]),
     "archived": lambda: owner_archive(scratch, c["vehicle"]),
     "stale": lambda: patch(scratch, p, "a", c["vehicle"]),
     "superseded": lambda: add_call(scratch, p, "a", c["conversation"])}[condition]()


@pytest.mark.parametrize("condition,suffix", list(zip(CONDITIONS, ("conversation_open", "vehicle_not_archived",
                                                                   "snapshot_current", "call_current"))))
def test_turn_is_refused(scratch, people, condition, suffix):
    """T-TURN-1 … T-TURN-4 (I-13, I-14, I-15, I-16): each condition alone refuses with its own constraint."""
    c = chain(scratch, people, "a")
    _make(condition, scratch, people, c)
    with pytest.raises(psycopg.Error) as exc:
        add_turn(scratch, people, "a", c["call"])
    assert refused(exc) == ("55000", f"turns_{suffix}")
    assert count(scratch, "turns") == 0


@pytest.mark.parametrize("condition,suffix", list(zip(CONDITIONS, ("conversation_open", "vehicle_not_archived",
                                                                   "snapshot_current", "call_current"))))
def test_event_is_refused(scratch, people, condition, suffix):
    """T-WH-3 (I-28): the same rule for a webhook event."""
    c = chain(scratch, people, "a")
    _make(condition, scratch, people, c)
    with pytest.raises(psycopg.Error) as exc:
        add_event(scratch, people, "a", c["call"])
    assert refused(exc) == ("55000", f"webhook_events_{suffix}")
    assert count(scratch, "webhook_events") == 0


def _foreign(scratch, people, whose):
    """Another tenant's chain (b's, invisible to a) or a co-member's (c's, in the shop workspace a also belongs to)."""
    return chain(scratch, people, "b") if whose == "other_tenant" else chain(scratch, people, "c", workspace=people["ws"])


@pytest.mark.parametrize("whose", ["other_tenant", "co_member"])
def test_start_call_is_refused_for_an_invisible_or_foreign_conversation(scratch, people, whose):
    """T-CALL-1 (I-29, I-30): a's call on another tenant's conversation, or on a co-member's, is refused exactly like a
    missing conversation (23503 calls_conversation_visible), and nothing changes."""
    c = _foreign(scratch, people, whose)
    with pytest.raises(psycopg.Error) as exc:
        add_call(scratch, people, "a", c["conversation"])
    assert refused(exc) == ("23503", "calls_conversation_visible")
    assert count(scratch, "calls") == 1 and call_row(scratch, c["call"])["status"] == "created"


@pytest.mark.parametrize("whose", ["other_tenant", "co_member"])
def test_turn_is_refused_for_an_invisible_or_foreign_call(scratch, people, whose):
    """T-TURN-1 (I-29, I-30): the same for a turn (23503 turns_call_visible)."""
    c = _foreign(scratch, people, whose)
    with pytest.raises(psycopg.Error) as exc:
        add_turn(scratch, people, "a", c["call"])
    assert refused(exc) == ("23503", "turns_call_visible")
    assert count(scratch, "turns") == 0


@pytest.mark.parametrize("whose", ["other_tenant", "co_member"])
def test_event_is_refused_for_an_invisible_or_foreign_call(scratch, people, whose):
    """T-WH-3 (I-29, I-30): the same for a webhook event (23503 webhook_events_call_visible)."""
    c = _foreign(scratch, people, whose)
    with pytest.raises(psycopg.Error) as exc:
        add_event(scratch, people, "a", c["call"])
    assert refused(exc) == ("23503", "webhook_events_call_visible")
    assert count(scratch, "webhook_events") == 0


def test_turn_columns_are_derived_and_sequenced(scratch, people):
    """I-17, I-40: workspace, conversation and snapshot come from the call; seq is 1, 2, … per call."""
    c = chain(scratch, people, "a")
    add_turn(scratch, people, "a", c["call"], "t1")
    add_turn(scratch, people, "a", c["call"], "t2")
    rows = admin(scratch, "SELECT workspace_id::text, conversation_id::text, vehicle_snapshot_id::text, seq "
                          "FROM carvis.turns ORDER BY seq")
    assert rows == [(people["wa"], c["conversation"], c["snapshot"], 1), (people["wa"], c["conversation"],
                                                                         c["snapshot"], 2)]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app(scratch, people, "a", "INSERT INTO carvis.turns (call_id, tool_call_id, outcome, seq) VALUES "
                                  f"('{c['call']}', 't3', 'answered', 9)", fetch=False)
    with pytest.raises(psycopg.errors.UniqueViolation) as exc:
        add_turn(scratch, people, "a", c["call"], "t1")
    assert exc.value.diag.constraint_name == "turns_call_id_tool_call_id_key"


@pytest.mark.parametrize("table,trigger,columns,values", [
    ("turns", "turns_admit", "(workspace_id, conversation_id, vehicle_snapshot_id, call_id, seq, tool_call_id, outcome)",
     [("{ws}", "{conversation}", "{snapshot}", "{call}"), ("{wb}", "{conversation}", "{snapshot}", "{call}"),
      ("{wa}", "{conversation_b}", "{snapshot}", "{call}"), ("{wa}", "{conversation}", "{snapshot_b}", "{call}"),
      ("{wa}", "{conversation}", "{snapshot}", "{call_b}")]),
    ("calls", "calls_admit", "(workspace_id, conversation_id, generation, status)",
     [("{wb}", "{conversation}"), ("{wa}", "{conversation_b}")]),
    ("webhook_events", "webhook_events_admit", "(workspace_id, call_id, event_key, response)",
     [("{wb}", "{call}"), ("{wa}", "{call_b}")]),
    ("conversations", "conversations_admit", "(workspace_id, user_id, vehicle_snapshot_id)",
     [("{wb}", "{snapshot}"), ("{wa}", "{snapshot_b}")]),
])
def test_composite_links_reject_a_component_pointing_elsewhere(scratch, people, table, trigger, columns, values):
    """T-FK-1 (I-17, I-18; S-4): with the admit trigger disabled (rolled back), each link component pointing at
    another conversation, call, snapshot or workspace is a foreign-key violation (doc 03: 'tests insert a turn with
    each component pointing elsewhere')."""
    a, b = chain(scratch, people, "a"), chain(scratch, people, "b")
    ids = {**people, **a, "conversation_b": b["conversation"], "snapshot_b": b["snapshot"], "call_b": b["call"]}
    ids["ws"] = people["wa"]
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute(f"ALTER TABLE carvis.{table} DISABLE TRIGGER {trigger}")
        for seq, value in enumerate(values, start=10):
            filled = [v.format(**ids) for v in value]
            if table == "turns":
                row = (*filled, seq, f"t-{uuid.uuid4().hex[:6]}", "answered")
            elif table == "calls":
                row = (*filled, seq, "ended")
            elif table == "webhook_events":
                row = (*filled, f"e-{uuid.uuid4().hex[:6]}", "{}")
            else:
                row = (filled[0], people["c"], filled[1])  # c has no open conversation (one-open key not hit)
            placeholders = ", ".join(["%s"] * len(row))
            if table == "calls":
                statement = (f"INSERT INTO carvis.calls (workspace_id, conversation_id, generation, status, ended_at, "
                             f"end_reason) VALUES ({placeholders}, now(), 'app')")
            else:
                statement = f"INSERT INTO carvis.{table} {columns} VALUES ({placeholders})"
            if value == values[0] and table == "turns":
                # The control row: every component consistent is accepted (the trigger is off, the keys are not).
                with conn.transaction():
                    conn.execute(statement, row)
                continue
            with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
                conn.execute(statement, row)
        conn.rollback()


@pytest.mark.parametrize("table,column", [
    ("turns", "workspace_id"), ("turns", "conversation_id"), ("turns", "vehicle_snapshot_id"), ("turns", "call_id"),
    ("calls", "workspace_id"), ("calls", "conversation_id"), ("webhook_events", "workspace_id"),
    ("webhook_events", "call_id"), ("conversations", "workspace_id"), ("conversations", "vehicle_snapshot_id"),
    ("conversations", "user_id")])
def test_link_columns_are_not_null(scratch, head, table, column):
    """T-FK-2 (I-17, I-18; S-5): MATCH SIMPLE would skip a key with a NULL, so every link column is NOT NULL."""
    assert admin(scratch, "SELECT a.attnotnull FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
                          "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'carvis' "
                          f"AND c.relname = '{table}' AND a.attname = '{column}'") == [(True,)]


# --- owner rule and internal cascades (T-OWN-1 … T-OWN-3; I-30, I-42, I-43) -------------------------------------

def test_a_member_cannot_end_or_change_anothers_conversation(scratch, people):
    """T-OWN-1 (I-30, I-42): in a shared workspace, a's direct update of c's conversation is refused whatever the
    reason, including the cascade-only ones; c's own end works."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    for change in ("ended_at = now(), end_reason = 'vehicle_archived'", "ended_at = now(), end_reason = 'superseded'",
                   "ended_at = now(), end_reason = 'user'", "pending_question = 'x'", "work_component = 'brakes'",
                   "last_activity_at = now()", "visual_hypothesis = '{}'"):
        with pytest.raises(psycopg.Error) as exc:
            app(scratch, people, "a", f"UPDATE carvis.conversations SET {change} WHERE id = '{c['conversation']}'",
                fetch=False)
        assert refused(exc) == ("42501", "conversations_owner_only"), change
    assert conversation_row(scratch, c["conversation"])["ended_at"] is None
    end_conversation(scratch, people, "c", c["conversation"])
    assert conversation_row(scratch, c["conversation"])["end_reason"] == "user"


def test_a_member_cannot_end_anothers_call(scratch, people):
    """T-OWN-2 (I-30, I-43; S-24): direct updates of c's call by a are refused; c's own end works."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    for reason in ("conversation_ended", "superseded", "app", "provider"):
        with pytest.raises(psycopg.Error) as exc:
            app(scratch, people, "a", "UPDATE carvis.calls SET status = 'ended', ended_at = now(), "
                                      f"end_reason = '{reason}' WHERE id = '{c['call']}'", fetch=False)
        assert refused(exc) == ("42501", "calls_owner_only"), reason
    assert call_row(scratch, c["call"])["status"] == "created"
    app(scratch, people, "c", "UPDATE carvis.calls SET status = 'ended', ended_at = now(), end_reason = 'app' "
                              f"WHERE id = '{c['call']}'", fetch=False)
    assert call_row(scratch, c["call"])["end_reason"] == "app"


@pytest.fixture
def poke(scratch, head):
    """An owner-installed test trigger (scratch database only) that issues an UPDATE from inside a trigger, so the
    guards see pg_trigger_depth() > 1 for a statement chosen by the test."""
    _sql(scratch.db_admin,
         "CREATE TABLE public.b4_poke (statement text)",
         "CREATE FUNCTION public.b4_poke() RETURNS trigger LANGUAGE plpgsql AS "
         "$$BEGIN EXECUTE NEW.statement; RETURN NULL; END$$",
         "CREATE TRIGGER b4_poke AFTER INSERT ON public.b4_poke FOR EACH ROW EXECUTE FUNCTION public.b4_poke()",
         "GRANT INSERT ON public.b4_poke TO carvis_app")

    def run(p, who, statement):
        app(scratch, p, who, "INSERT INTO public.b4_poke VALUES (%s)" % _quote(statement), fetch=False)
    return run


def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def test_an_internal_cascade_cannot_be_imitated(scratch, people, poke):
    """T-OWN-3 (I-42): from inside a trigger (depth > 1) a non-owner end is still refused unless its cascade
    precondition holds; an end transition that also changes another column is refused (end-only)."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    with pytest.raises(psycopg.Error) as exc:
        poke(people, "a", "UPDATE carvis.conversations SET ended_at = now(), end_reason = 'vehicle_archived', "
                          f"pending_question = 'x' WHERE id = '{c['conversation']}'")
    assert refused(exc) == ("55000", "conversations_end_only")
    with pytest.raises(psycopg.Error) as exc:
        poke(people, "a", "UPDATE carvis.calls SET status = 'active' WHERE id = '" + c["call"] + "'")
    # From 0014 on (M2 B5c) this is a provider confirmation, and the owner is checked first. (B5a runs this test there.)
    confirms = admin(scratch, "SELECT 1 FROM information_schema.columns WHERE table_schema = 'carvis' "
                              "AND table_name = 'calls' AND column_name = 'live_until'")
    assert refused(exc) == (("42501", "calls_owner_only") if confirms else ("55000", "calls_end_only"))
    for statement, constraint in (
            (f"UPDATE carvis.conversations SET ended_at = now(), end_reason = 'vehicle_archived' "
             f"WHERE id = '{c['conversation']}'", "conversations_owner_only"),
            (f"UPDATE carvis.conversations SET ended_at = now(), end_reason = 'superseded' "
             f"WHERE id = '{c['conversation']}'", "conversations_owner_only"),
            (f"UPDATE carvis.calls SET status = 'ended', ended_at = now(), end_reason = 'conversation_ended' "
             f"WHERE id = '{c['call']}'", "calls_owner_only"),
            (f"UPDATE carvis.calls SET status = 'ended', ended_at = now(), end_reason = 'superseded' "
             f"WHERE id = '{c['call']}'", "calls_owner_only")):
        with pytest.raises(psycopg.Error) as exc:
            poke(people, "a", statement)
        assert refused(exc) == ("42501", constraint), statement
    assert conversation_row(scratch, c["conversation"])["ended_at"] is None
    assert call_row(scratch, c["call"])["status"] == "created"


FORGERIES = {
    "conversation_vehicle_archived": ("UPDATE carvis.conversations SET ended_at = now(), end_reason = "
                                      "'vehicle_archived' WHERE id = '{conversation}'", "conversations_owner_only"),
    "conversation_superseded": ("UPDATE carvis.conversations SET ended_at = now(), end_reason = 'superseded' "
                                "WHERE id = '{conversation}'", "conversations_owner_only"),
    "call_conversation_ended": ("UPDATE carvis.calls SET status = 'ended', ended_at = now(), end_reason = "
                                "'conversation_ended' WHERE id = '{call}'", "calls_owner_only"),
    "call_superseded": ("UPDATE carvis.calls SET status = 'ended', ended_at = now(), end_reason = 'superseded' "
                        "WHERE id = '{call}'", "calls_owner_only"),
}


@pytest.mark.parametrize("forgery", list(FORGERIES))
def test_a_caller_installed_temp_trigger_cannot_forge_a_cascade(scratch, people, forgery):
    """T-OWN-3 (I-42; pre-review PR-1): as carvis_app, member a creates a temporary table and a pg_temp trigger that
    ends co-member c's conversation or call at trigger depth 2; the guard refuses it (the cascade's precondition does
    not hold), and nothing changes."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    statement, constraint = FORGERIES[forgery]
    body = statement.format(**c).replace("'", "''")
    with tenant_connection(scratch, people, "a") as conn:
        conn.execute("CREATE TEMP TABLE b4_forge (x int)")
        conn.execute("CREATE FUNCTION pg_temp.b4_forge() RETURNS trigger LANGUAGE plpgsql AS "
                     f"'BEGIN {body}; RETURN NULL; END'")
        conn.execute("CREATE TRIGGER b4_forge AFTER INSERT ON pg_temp.b4_forge FOR EACH ROW "
                     "EXECUTE FUNCTION pg_temp.b4_forge()")
        with pytest.raises(psycopg.Error) as exc:
            conn.execute("INSERT INTO pg_temp.b4_forge VALUES (1)")
    assert refused(exc) == ("42501", constraint)
    assert conversation_row(scratch, c["conversation"])["ended_at"] is None
    assert call_row(scratch, c["call"])["status"] == "created"


@pytest.mark.parametrize("archive", ["owner", "unstamped"])
def test_a_member_cannot_end_a_conversation_left_open_by_an_out_of_band_archive(scratch, people, archive):
    """T-OWN-1, T-OWN-3 (I-30, I-42; Codex F1): c's vehicle archived out of band (outside the runtime, so the cascade
    ended nothing) leaves c's conversation open; a's direct end of it, or of its call, is refused whatever the
    reason, because the archive was not done by a's transaction. c's own end still works."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    if archive == "owner":
        owner_archive(scratch, c["vehicle"])
    else:
        with psycopg.connect(scratch.db_admin) as conn:
            conn.execute("SET LOCAL session_replication_role = replica")
            conn.execute("UPDATE carvis.vehicles SET archived_at = now() WHERE id = %s", (c["vehicle"],))
    for reason in ("vehicle_archived", "superseded", "user"):
        with pytest.raises(psycopg.Error) as exc:
            app(scratch, people, "a", f"UPDATE carvis.conversations SET ended_at = now(), end_reason = '{reason}' "
                                      f"WHERE id = '{c['conversation']}'", fetch=False)
        assert refused(exc) == ("42501", "conversations_owner_only"), reason
    with pytest.raises(psycopg.Error) as exc:
        app(scratch, people, "a", "UPDATE carvis.calls SET status = 'ended', ended_at = now(), "
                                  f"end_reason = 'conversation_ended' WHERE id = '{c['call']}'", fetch=False)
    assert refused(exc) == ("42501", "calls_owner_only")
    assert conversation_row(scratch, c["conversation"])["ended_at"] is None
    assert call_row(scratch, c["call"])["status"] == "created"
    end_conversation(scratch, people, "c", c["conversation"])
    assert call_row(scratch, c["call"])["end_reason"] == "conversation_ended"


@pytest.mark.parametrize("stamp", ["none", "stale"])
def test_a_member_cannot_end_a_stranded_open_call(scratch, people, stamp):
    """T-OWN-2, T-OWN-3 (I-30, I-43; Codex F1): c's conversation ended elsewhere with its call left open (set up with
    triggers off, a state the cascade never leaves); a's direct end of the call is refused for every status and
    reason, including the cascade's own, because the conversation was not ended by a's transaction."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("UPDATE carvis.conversations SET ended_at = now(), end_reason = 'user'"
                     + (", ended_xact = pg_current_xact_id()" if stamp == "stale" else "") + " WHERE id = %s",
                     (c["conversation"],))
    for status, reason in (("ended", "conversation_ended"), ("ended", "app"), ("ended", "superseded"),
                           ("failed", "conversation_ended")):
        with pytest.raises(psycopg.Error) as exc:
            app(scratch, people, "a", f"UPDATE carvis.calls SET status = '{status}', ended_at = now(), "
                                      f"end_reason = '{reason}' WHERE id = '{c['call']}'", fetch=False)
        assert refused(exc) == ("42501", "calls_owner_only"), (status, reason)
    assert call_row(scratch, c["call"])["status"] == "created"


@pytest.mark.parametrize("savepoints", [0, 1, 2])
def test_an_archive_inside_savepoints_ends_a_co_members_conversation_and_call(scratch, people, savepoints):
    """T-ARC-2 (I-11, I-42): the cascade is admitted when the archive runs in a subtransaction, as the archive route's
    SAVEPOINT does (the vehicle row version is then written by a subtransaction of the current transaction)."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    with tenant_connection(scratch, people, "a") as conn:
        for level in range(savepoints):
            conn.execute(f"SAVEPOINT s{level}")
        conn.execute("UPDATE carvis.vehicles SET archived_at = now() WHERE id = %s", (c["vehicle"],))
        for level in reversed(range(savepoints)):
            conn.execute(f"RELEASE SAVEPOINT s{level}")
    assert conversation_row(scratch, c["conversation"])["end_reason"] == "vehicle_archived"
    assert call_row(scratch, c["call"])["end_reason"] == "conversation_ended"


def test_a_rolled_back_archive_savepoint_admits_nothing(scratch, people):
    """T-OWN-3 (I-42): after an out-of-band archive, a restores and re-archives inside a SAVEPOINT (the cascade ends
    c's conversation there) and rolls back to it; the vehicle row version is again the one committed elsewhere, so a's
    direct end of c's conversation in the same transaction is refused."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    owner_archive(scratch, c["vehicle"])
    with tenant_connection(scratch, people, "a") as conn:
        conn.execute("SAVEPOINT s")
        conn.execute("UPDATE carvis.vehicles SET archived_at = NULL WHERE id = %s", (c["vehicle"],))
        conn.execute("UPDATE carvis.vehicles SET archived_at = now() WHERE id = %s", (c["vehicle"],))
        assert conn.execute("SELECT ended_at IS NOT NULL FROM carvis.conversations WHERE id = %s",
                            (c["conversation"],)).fetchone() == (True,)
        conn.execute("ROLLBACK TO SAVEPOINT s")
        with pytest.raises(psycopg.Error) as exc:
            conn.execute("UPDATE carvis.conversations SET ended_at = now(), end_reason = 'vehicle_archived' "
                         "WHERE id = %s", (c["conversation"],))
    assert refused(exc) == ("42501", "conversations_owner_only")
    assert conversation_row(scratch, c["conversation"])["ended_at"] is None


def _member_after_setup(scratch, people, setup: str, params: tuple):
    """One transaction: the migrator writes ``setup`` with triggers off (so no cascade runs; the setup writes the stamp
    the guard would), then the statement under test runs as a with a's context in the same transaction."""
    conn = psycopg.connect(scratch.db_admin)
    conn.execute("SET LOCAL session_replication_role = replica")
    conn.execute(setup, params)
    conn.execute("SET LOCAL session_replication_role = origin")
    conn.execute("SET LOCAL ROLE carvis_app")
    for name, value in ctx(people, "a").items():
        conn.execute("SELECT set_config(%s, %s, true)", (name, value))
    return conn


@pytest.mark.parametrize("setup,reason,admitted", [
    ("archive", "vehicle_archived", True), ("archive", "superseded", False), ("archive", "user", False),
    ("edit", "vehicle_archived", False)])
def test_a_non_owner_conversation_end_needs_this_transactions_archive_and_the_cascade_reason(
        scratch, people, setup, reason, admitted):
    """T-OWN-3 (I-42): with c's vehicle archived by this very transaction (no cascade run), a's end of c's open
    conversation is admitted only with vehicle_archived; a vehicle merely edited in this transaction admits nothing."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    change = ("archived_at = now(), archived_xact = pg_current_xact_id()" if setup == "archive"
              else "make = 'Changed'")
    with _member_after_setup(scratch, people, f"UPDATE carvis.vehicles SET {change} WHERE id = %s",
                             (c["vehicle"],)) as conn:
        statement = ("UPDATE carvis.conversations SET ended_at = now(), end_reason = %s WHERE id = %s")
        if admitted:
            conn.execute(statement, (reason, c["conversation"]))
        else:
            with pytest.raises(psycopg.Error) as exc:
                conn.execute(statement, (reason, c["conversation"]))
            assert refused(exc) == ("42501", "conversations_owner_only")
    assert (conversation_row(scratch, c["conversation"])["end_reason"] == reason) is admitted


@pytest.mark.parametrize("setup,status,reason,admitted", [
    ("end", "ended", "conversation_ended", True), ("end", "ended", "app", False), ("end", "ended", "superseded", False),
    ("end", "failed", "conversation_ended", False), ("touch", "ended", "conversation_ended", False)])
def test_a_non_owner_call_end_needs_this_transactions_conversation_end_and_the_cascade_reason(
        scratch, people, setup, status, reason, admitted):
    """T-OWN-3 (I-42, I-43): with c's conversation ended by this very transaction (no cascade run, so its call is
    still open), a's end of the call is admitted only as status ended with conversation_ended; a conversation merely
    written (not ended) in this transaction admits nothing."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    change = ("ended_at = now(), end_reason = 'user', ended_xact = pg_current_xact_id()" if setup == "end"
              else "last_activity_at = now()")
    with _member_after_setup(scratch, people, f"UPDATE carvis.conversations SET {change} WHERE id = %s",
                             (c["conversation"],)) as conn:
        statement = "UPDATE carvis.calls SET status = %s, ended_at = now(), end_reason = %s WHERE id = %s"
        if admitted:
            conn.execute(statement, (status, reason, c["call"]))
        else:
            with pytest.raises(psycopg.Error) as exc:
                conn.execute(statement, (status, reason, c["call"]))
            assert refused(exc) == ("42501", "calls_owner_only")
    assert (call_row(scratch, c["call"])["status"] == status) is admitted


def _stamps(scratch, vehicle, conversation=None):
    vehicle_stamp = admin(scratch, f"SELECT archived_xact FROM carvis.vehicles WHERE id = '{vehicle}'")[0][0]
    if conversation is None:
        return vehicle_stamp
    return vehicle_stamp, admin(scratch, f"SELECT ended_xact FROM carvis.conversations WHERE id = '{conversation}'")[0][0]


@pytest.mark.parametrize("table,column,where", [("vehicles", "archived_xact", "vehicle"),
                                                ("conversations", "ended_xact", "conversation")])
def test_the_stamps_are_not_writable_by_the_runtime(scratch, people, table, column, where):
    """Review r2 (b): carvis_app holds no privilege on either stamp column, so a member cannot forge one."""
    c = chain(scratch, people, "a")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app(scratch, people, "a", f"UPDATE carvis.{table} SET {column} = pg_current_xact_id() "
                                  f"WHERE id = '{c[where]}'", fetch=False)
    assert admin(scratch, "SELECT count(*) FROM information_schema.column_privileges WHERE table_schema = 'carvis' "
                          f"AND table_name = '{table}' AND column_name = '{column}' AND privilege_type IN "
                          "('INSERT', 'UPDATE') AND grantee IN ('carvis_app', 'carvis_worker', 'PUBLIC')") == [(0,)]


def test_the_guards_never_take_a_stamp_from_the_caller(scratch, people):
    """Review r2 (b): even a role that can write the columns (the superuser here, with the guards on) cannot set a
    stamp: vehicles_guard keeps OLD's on a plain update, conversations_guard keeps OLD's on a state update and writes
    its own on an end."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("UPDATE carvis.vehicles SET make = 'Forged', archived_xact = '12345'::xid8 WHERE id = %s",
                     (c["vehicle"],))
        for name, value in ctx(people, "c").items():
            conn.execute("SELECT set_config(%s, %s, true)", (name, value))
        conn.execute("UPDATE carvis.conversations SET pending_question = 'x', ended_xact = '12345'::xid8 "
                     "WHERE id = %s", (c["conversation"],))
    assert _stamps(scratch, c["vehicle"], c["conversation"]) == (None, None)
    with psycopg.connect(scratch.db_admin) as conn:
        for name, value in ctx(people, "c").items():
            conn.execute("SELECT set_config(%s, %s, true)", (name, value))
        own = conn.execute("SELECT pg_current_xact_id()::text").fetchone()[0]
        conn.execute("UPDATE carvis.conversations SET ended_at = now(), end_reason = 'user', "
                     "ended_xact = '12345'::xid8 WHERE id = %s", (c["conversation"],))
    assert str(_stamps(scratch, c["vehicle"], c["conversation"])[1]) == own


def test_archive_stamps_and_restore_clears(scratch, people):
    """Review r2 (e): archiving stamps the archiving transaction's top-level ID (inside a SAVEPOINT too); restoring
    clears it, so a later transaction cannot use an old archive."""
    c = chain(scratch, people, "a")
    with tenant_connection(scratch, people, "a") as conn:
        own = conn.execute("SELECT pg_current_xact_id()::text").fetchone()[0]
        conn.execute("SAVEPOINT s")
        conn.execute("UPDATE carvis.vehicles SET archived_at = now() WHERE id = %s", (c["vehicle"],))
        conn.execute("RELEASE SAVEPOINT s")
    assert str(_stamps(scratch, c["vehicle"])) == own
    app(scratch, people, "a", f"UPDATE carvis.vehicles SET archived_at = NULL WHERE id = '{c['vehicle']}'",
        fetch=False)
    assert _stamps(scratch, c["vehicle"]) is None


def test_no_principal_cannot_update_a_conversation_or_call(scratch, people):
    """Class sweep P9, P20: carvis_app with workspaces but no app.user_id (raw SQL) is refused as not the owner."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    workspaces = ctx(people, "a")["app.workspace_ids"]
    for statement, constraint in (
            (f"UPDATE carvis.conversations SET pending_question = 'x' WHERE id = '{c['conversation']}'",
             "conversations_owner_only"),
            (f"UPDATE carvis.conversations SET ended_at = now(), end_reason = 'user' WHERE id = '{c['conversation']}'",
             "conversations_owner_only"),
            (f"UPDATE carvis.calls SET status = 'ended', ended_at = now(), end_reason = 'app' "
             f"WHERE id = '{c['call']}'", "calls_owner_only")):
        with psycopg.connect(scratch.db_admin) as conn:
            conn.execute("SET LOCAL ROLE carvis_app")
            conn.execute("SELECT set_config('app.workspace_ids', %s, true)", (workspaces,))
            with pytest.raises(psycopg.Error) as exc:
                conn.execute(statement)
        assert refused(exc) == ("42501", constraint), statement
    row = conversation_row(scratch, c["conversation"])
    assert row["pending_question"] is None and row["ended_at"] is None
    assert call_row(scratch, c["call"])["status"] == "created"


def test_a_null_call_status_is_refused_as_end_only(scratch, people):
    """Class sweep P19: status set to NULL by the owner is refused by the guard (55000 calls_end_only), not left to
    the NOT NULL constraint."""
    c = chain(scratch, people, "a")
    with pytest.raises(psycopg.Error) as exc:
        app(scratch, people, "a", f"UPDATE carvis.calls SET status = NULL WHERE id = '{c['call']}'", fetch=False)
    assert refused(exc) == ("55000", "calls_end_only")


def test_a_direct_non_owner_end_never_waits_on_the_vehicle(scratch, people):
    """Claude N-3 (section 4 lock order): with c's vehicle held by an uncommitted edit, a's direct end of c's
    conversation is refused at once; it never waits on the vehicle while holding the conversation."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    holder = tenant_connection(scratch, people, "c")
    holder.execute("UPDATE carvis.vehicles SET make = 'Changed' WHERE id = %s", (c["vehicle"],))
    with tenant_connection(scratch, people, "a") as conn:
        conn.execute("SET LOCAL lock_timeout = '2s'")
        with pytest.raises(psycopg.Error) as exc:
            conn.execute("UPDATE carvis.conversations SET ended_at = now(), end_reason = 'vehicle_archived' "
                         "WHERE id = %s", (c["conversation"],))
    assert refused(exc) == ("42501", "conversations_owner_only")
    holder.rollback()
    holder.close()


# --- isolation negatives (T-ISO-1 … T-ISO-5; I-47) and indexes (T-IDX-1; I-34) --------------------------------

def _all_rows(scratch, p):
    a = chain(scratch, p, "a")
    c = chain(scratch, p, "c", workspace=p["ws"])
    b = chain(scratch, p, "b")
    for who, ch in (("a", a), ("b", b), ("c", c)):
        add_turn(scratch, p, who, ch["call"])
        add_event(scratch, p, who, ch["call"])
    return a, b, c


@pytest.mark.parametrize("role", ["carvis_app", "carvis_worker"])
def test_unfiltered_queries_return_only_the_callers_rows(scratch, people, role):
    """T-ISO-1 (doc 04 Validation 6): without a workspace filter each caller sees only its workspaces' rows."""
    a, b, c = _all_rows(scratch, people)
    for table in TABLES:
        seen = {who: {str(r[0]) for r in app(scratch, people, who, f"SELECT workspace_id FROM carvis.{table}",
                                             role=role)} for who in "abc"}
        assert seen == {"a": {people["wa"], people["ws"]}, "b": {people["wb"]}, "c": {people["ws"]}}, table


def test_worker_reads_only_its_context_and_cannot_write(scratch, people):
    """T-ISO-2 (Validation 7, worker part)."""
    a, b, _ = _all_rows(scratch, people)
    for table in TABLES:
        assert app(scratch, people, "b", f"SELECT id FROM carvis.{table} WHERE workspace_id = '{people['wa']}'",
                   role="carvis_worker") == []
    for statement in (f"INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES ('{b['snapshot']}')",
                      f"INSERT INTO carvis.calls (conversation_id) VALUES ('{b['conversation']}')",
                      f"INSERT INTO carvis.turns (call_id, tool_call_id, outcome) VALUES ('{b['call']}', 'x', 'error')",
                      f"INSERT INTO carvis.webhook_events (call_id, event_key, response) VALUES ('{b['call']}', 'x', "
                      "'{}')",
                      "UPDATE carvis.conversations SET pending_question = 'x'", "UPDATE carvis.calls SET status = 'ended'",
                      *(f"DELETE FROM carvis.{t}" for t in TABLES)):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app(scratch, people, "b", statement, fetch=False, role="carvis_worker")


@pytest.mark.parametrize("role", ["carvis_bootstrap", "carvis_provisioner"])
def test_bootstrap_and_provisioner_are_denied(scratch, people, role):
    """T-ISO-3 (Validation 13)."""
    for table in TABLES:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_role(scratch.db_admin, role, [f"SELECT 1 FROM carvis.{table}"])


def test_raw_login_is_denied(scratch, people, login):
    """T-ISO-3 (Validation 12): the runtime login without SET ROLE."""
    for statement in [*(f"SELECT 1 FROM carvis.{t}" for t in TABLES), "SELECT carvis.calls_guard()"]:
        with psycopg.connect(login) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(statement)


def test_merge_and_on_conflict_go_through_the_admit_triggers(scratch, people):
    """T-ISO-4 (S-15, S-20, S-22): MERGE inserts are admitted and refused like INSERT; ON CONFLICT DO NOTHING still
    ends the user's other conversations (the same effect as a create); a two-row insert leaves one open."""
    c = chain(scratch, people, "a")
    patch(scratch, people, "a", c["vehicle"])  # c's snapshot is now stale
    merges = {
        "conversations": (f"MERGE INTO carvis.conversations AS t USING (SELECT '{c['snapshot']}'::uuid AS v) AS s "
                          "ON false WHEN NOT MATCHED THEN INSERT (vehicle_snapshot_id) VALUES (s.v)",
                          "conversations_snapshot_current"),
        "calls": (f"MERGE INTO carvis.calls AS t USING (SELECT '{c['conversation']}'::uuid AS v) AS s ON false "
                  "WHEN NOT MATCHED THEN INSERT (conversation_id) VALUES (s.v)", "calls_snapshot_current"),
        "turns": (f"MERGE INTO carvis.turns AS t USING (SELECT '{c['call']}'::uuid AS v) AS s ON false "
                  "WHEN NOT MATCHED THEN INSERT (call_id, tool_call_id, outcome) VALUES (s.v, 'm', 'error')",
                  "turns_snapshot_current"),
        "webhook_events": (f"MERGE INTO carvis.webhook_events AS t USING (SELECT '{c['call']}'::uuid AS v) AS s "
                           "ON false WHEN NOT MATCHED THEN INSERT (call_id, event_key, response) "
                           "VALUES (s.v, 'm', '{}')", "webhook_events_snapshot_current"),
    }
    for table, (statement, constraint) in merges.items():
        with pytest.raises(psycopg.Error) as exc:
            app(scratch, people, "a", statement, fetch=False)
        assert refused(exc) == ("55000", constraint), table
    fresh = add_snapshot(scratch, people, "a", c["vehicle"], version=2)
    app(scratch, people, "a", merges["conversations"][0].replace(c["snapshot"], fresh), fetch=False)
    first = admin(scratch, f"SELECT id::text FROM carvis.conversations WHERE ended_at IS NULL")[0][0]
    app(scratch, people, "a", f"INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES ('{fresh}') "
                              "ON CONFLICT DO NOTHING", fetch=False)
    assert conversation_row(scratch, first)["end_reason"] == "superseded"
    app(scratch, people, "a", f"INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES ('{fresh}'), "
                              f"('{fresh}')", fetch=False)
    assert count(scratch, "conversations", "ended_at IS NULL") == 1


def test_copy_from_is_refused(scratch, people):
    """T-ISO-5 (S-15): COPY FROM is refused for a role subject to row-level security."""
    c = chain(scratch, people, "a")
    rows = {"conversations": ("(vehicle_snapshot_id)", (c["snapshot"],)),
            "calls": ("(conversation_id)", (c["conversation"],)),
            "turns": ("(call_id, tool_call_id, outcome)", (c["call"], "c", "error")),
            "webhook_events": ("(call_id, event_key, response)", (c["call"], "c", "{}"))}
    for table, (columns, row) in rows.items():
        with tenant_connection(scratch, people, "a") as conn:
            with pytest.raises(psycopg.errors.FeatureNotSupported, match="row-level security"):
                with conn.cursor().copy(f"COPY carvis.{table} {columns} FROM STDIN") as copy:
                    copy.write_row(row)


def test_conversation_and_turn_lists_use_workspace_leading_indexes(scratch, people):
    """T-IDX-1 (I-34; doc 04 Validation 9)."""
    c = chain(scratch, people, "a")
    add_turn(scratch, people, "a", c["call"])
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL enable_seqscan = off")
        conversations = " ".join(r[0] for r in conn.execute(
            f"EXPLAIN SELECT id FROM carvis.conversations WHERE workspace_id = '{people['wa']}' "
            f"AND user_id = '{people['a']}' ORDER BY last_activity_at DESC LIMIT 20").fetchall())
        turns = " ".join(r[0] for r in conn.execute(
            f"EXPLAIN SELECT id FROM carvis.turns WHERE workspace_id = '{people['wa']}' "
            f"AND conversation_id = '{c['conversation']}' ORDER BY created_at").fetchall())
    assert "conversations_workspace_user_activity_idx" in conversations
    assert "turns_workspace_conversation_idx" in turns


def test_stored_responses_and_state_have_database_bounds(scratch, people):
    """I-32, second layer: oversized or non-object JSON and bad codes are refused by CHECKs."""
    c = chain(scratch, people, "a")
    big = json.dumps({"x": "y" * 70000})
    for statement in (f"INSERT INTO carvis.webhook_events (call_id, event_key, response) VALUES ('{c['call']}', 'k', "
                      f"'{big}')",
                      f"INSERT INTO carvis.webhook_events (call_id, event_key, response) VALUES ('{c['call']}', 'k', "
                      "'[1]')",
                      f"INSERT INTO carvis.turns (call_id, tool_call_id, outcome) VALUES ('{c['call']}', "
                      "E'bad\\nkey', 'error')",
                      f"INSERT INTO carvis.turns (call_id, tool_call_id, outcome, refusal_reason) VALUES "
                      f"('{c['call']}', 'k', 'answered', 'no_evidence')",
                      f"UPDATE carvis.conversations SET work_component = 'Brakes' WHERE id = '{c['conversation']}'",
                      f"UPDATE carvis.conversations SET visual_hypothesis = '[]' WHERE id = '{c['conversation']}'"):
        with pytest.raises(psycopg.errors.CheckViolation):
            app(scratch, people, "a", statement, fetch=False)
