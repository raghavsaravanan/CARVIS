# ci-shard: db-5
"""M2 B5b: migration 0012, ``carvis_resolver`` and ``resolve_call``, the resolver context, and ``POST /v1/conversations``.

Each test names the B5 design's test ID (design section 10.1). No code can bind a call before B5c, so bound calls are
seeded by the superuser with triggers off. Nothing here contacts a provider.
"""
from __future__ import annotations

import asyncio
import logging
import uuid

import psycopg
import pytest
from sqlalchemy import text

from api_v1.limits import MAX_USERS, PerMinute
from db.context import (APPROVED_STATEMENTS, RESOLVE_CALL, SET_APP_ROLE, ResolvedCall, ResolverContext, _session_with,
                        resolve_call, resolved_user, tenant_session)
from db.catalog import BEFORE_MODEL
from db.roles import RESOLVER_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, members_of, migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import as_role, violations
from tests.test_b2b2_context import captured, raw_state, sent, warm
from tests.test_b2b2_context import clean as clean_state
from tests.test_b2b2_context import run as run_engine
from tests.test_b2c_v1_postgres import run
from tests.test_b4_migration import (add_call, add_conversation, add_snapshot, add_vehicle, admin, archive,  # noqa: F401
                                     chain, conversation_row, ctx, login, patch, people, refused, tenant_connection,
                                     wait_until_blocked)
from tests.test_b5a_migration import bodies
from tests.test_b6_history import headers, without_request_id
from tests.test_b6_migration import schema
from tests.test_b6b_migration import drifts

HEAD = "0012_conversation_start"
PREVIOUS = "0011_knowledge"
FUNCTION = "carvis.resolve_call(text)"
OPERATIONS = "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'idempotency_keys_operation'"
URL = "/v1/conversations"


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def previous(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    return migrator


# --- migration (T-MIG-1 … T-MIG-3) ------------------------------------------------------------------------------------

def test_round_trip_and_catalog(scratch, previous):
    """T-MIG-1: 0011 → 0012 → 0011 → 0012 as a login that is not a superuser: the same catalog each way, and only the
    operation, the role's two policies and grants, and the one function are new."""
    before, code, operations = schema(scratch.db_admin), bodies(scratch), admin(scratch, OPERATIONS)
    ok(run_alembic(previous, "upgrade", HEAD))
    after = schema(scratch.db_admin)
    assert violations(scratch.db_admin) == []
    assert after["triggers"] == before["triggers"] and after["indexes"] == before["indexes"]
    assert [r for r in before["policies"] if r not in after["policies"]] == []
    assert {(r[0], r[1]) for r in after["policies"] if r not in before["policies"]} == {
        ("calls", "calls_resolver_read"), ("conversations", "conversations_resolver_read")}
    assert [r[:3] for r in after["routines"] if r not in before["routines"]] == [(FUNCTION, RESOLVER_ROLE, True)]
    assert admin(scratch, OPERATIONS)[0][0] == operations[0][0].replace("'::text])", "'::text, 'create_conversation'::text])")
    assert members_of(scratch.db_admin, RESOLVER_ROLE) == [(MIGRATOR, "postgres", True, False, False)]
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and bodies(scratch) == code and admin(scratch, OPERATIONS) == operations
    assert violations(scratch.db_admin) == [] and members_of(scratch.db_admin, RESOLVER_ROLE) == []
    ok(run_alembic(previous, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after


def test_round_trip_as_a_superuser(scratch):
    """T-MIG-1: the superuser path, which needs no temporary membership, down to base."""
    ok(run_alembic(scratch.db_admin, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    ok(run_alembic(scratch.db_admin, "downgrade", "base"))
    assert admin(scratch, "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'carvis%'") == [(0,)]


def test_the_downgrade_removes_only_its_own_operation(scratch, previous):
    """T-MIG-1: operations that another migration appended before or after this one stay, in order."""
    def append(value):
        listed = admin(scratch, OPERATIONS)[0][0].replace("'::text])", f"'::text, '{value}'::text])")
        _sql(scratch.db_admin, "ALTER TABLE carvis.idempotency_keys DROP CONSTRAINT idempotency_keys_operation",
             f"ALTER TABLE carvis.idempotency_keys ADD CONSTRAINT idempotency_keys_operation {listed}")
        return listed

    append("earlier_one")
    ok(run_alembic(previous, "upgrade", HEAD))
    both = append("later_one")
    assert both.index("earlier_one") < both.index("create_conversation") < both.index("later_one")
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert admin(scratch, OPERATIONS)[0][0] == both.replace(" 'create_conversation'::text,", "")


def test_a_forced_failure_at_each_step_changes_nothing(scratch, previous):
    """T-MIG-2, both directions; the hook is ignored outside ``local``."""
    before = schema(scratch.db_admin)
    for step in ("role", "operations", "policies", "temporary_grant", "function"):
        result = run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == before and members_of(scratch.db_admin, RESOLVER_ROLE) == [], step
    ok(run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="production", CARVIS_TEST_FAIL_AT="role"))
    after = schema(scratch.db_admin)
    for step in ("downgrade_operations", "temporary_grant", "downgrade_function"):
        result = run_alembic(previous, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == after, step


def test_the_upgrade_adopts_nothing(scratch, previous):
    """T-MIG-1, preflight: an existing role, function of any signature, operation or policy refuses the upgrade."""
    listed = admin(scratch, OPERATIONS)[0][0]
    drop = "ALTER TABLE carvis.idempotency_keys DROP CONSTRAINT idempotency_keys_operation"
    add = "ALTER TABLE carvis.idempotency_keys ADD CONSTRAINT idempotency_keys_operation "
    for setup, undo, message in (
            ([f"CREATE ROLE {RESOLVER_ROLE} NOLOGIN"], [f"DROP ROLE {RESOLVER_ROLE}"], "already exists"),
            (["CREATE FUNCTION carvis.resolve_call(integer) RETURNS integer LANGUAGE sql AS 'SELECT 1'",
              "REVOKE ALL ON FUNCTION carvis.resolve_call(integer) FROM PUBLIC"],
             ["DROP FUNCTION carvis.resolve_call(integer)"], f"role_missing:{RESOLVER_ROLE}"),
            ([drop, add + listed.replace("'::text])", "'::text, 'create_conversation'::text])")], [drop, add + listed],
             "already allows create_conversation"),
            (["CREATE POLICY calls_resolver_read ON carvis.calls FOR SELECT TO carvis_app USING (false)"],
             ["DROP POLICY calls_resolver_read ON carvis.calls"], "unexpected_policy:calls:calls_resolver_read")):
        _sql(scratch.db_admin, *setup)
        before = schema(scratch.db_admin)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0 and message in result.stderr, result.stderr[-600:]
        assert schema(scratch.db_admin) == before
        _sql(scratch.db_admin, *undo)
    ok(run_alembic(previous, "upgrade", HEAD))


def test_the_downgrade_refuses_while_a_key_exists(scratch, head, login, people):
    """T-MIG-3: one stored ``create_conversation`` key refuses it; nothing changes."""
    v = add_vehicle(scratch, people, "a")
    assert start(login, add_snapshot(scratch, people, "a", v), key="k").status_code == 201
    before = schema(scratch.db_admin)
    result = run_alembic(head, "downgrade", PREVIOUS)
    assert result.returncode != 0 and "idempotency_keys contains create_conversation rows" in result.stderr
    assert schema(scratch.db_admin) == before
    _sql(scratch.db_admin, "DELETE FROM carvis.idempotency_keys")
    ok(run_alembic(head, "downgrade", PREVIOUS))
    assert admin(scratch, "SELECT count(*) FROM carvis.conversations") == [(1,)]


def test_the_resolver_before_its_time_is_reported(scratch, migrator):
    """T-CAT-1: 0001, 0002 and 0009 know no resolver, so a later database does not pass as one of them."""
    for revision in (*BEFORE_MODEL, "0009_feedback"):
        ok(run_alembic(migrator, "upgrade", revision))
        drifts(scratch, [([], []), (["CREATE ROLE carvis_resolver NOLOGIN"], ["unexpected_role:carvis_resolver"])])


def test_every_drift_of_the_resolver_is_reported(scratch, head):
    """T-CAT-2: the role, the function's owner, mode, path and ACL, the column grants, the policies, the operation."""
    table, calls = "table_privileges:carvis_resolver:calls", "calls_resolver_read ON carvis.calls"
    changed = ["policy:calls:calls_resolver_read"]
    listed = admin(scratch, OPERATIONS)[0][0].replace(", 'create_conversation'::text", "")
    drifts(scratch, [
        ([], []),
        ([f"DROP FUNCTION {FUNCTION}"], ["definer_missing:carvis.resolve_call(pg_catalog.text)"]),
        ([f"ALTER FUNCTION {FUNCTION} SECURITY INVOKER"], ["definer_not_definer:carvis.resolve_call(pg_catalog.text)"]),
        ([f"ALTER FUNCTION {FUNCTION} SET search_path = carvis, pg_temp"],
         ["definer_search_path:carvis.resolve_call(pg_catalog.text)"]),
        ([f"GRANT EXECUTE ON FUNCTION {FUNCTION} TO PUBLIC"],
         ["definer_acl:carvis.resolve_call(pg_catalog.text)",
          "public_or_issuer_routine:carvis.resolve_call(pg_catalog.text)"]),
        ([f"GRANT EXECUTE ON FUNCTION {FUNCTION} TO carvis_worker"],
         ["definer_acl:carvis.resolve_call(pg_catalog.text)"]),
        (["CREATE FUNCTION carvis.resolve_call(integer) RETURNS integer LANGUAGE sql SECURITY DEFINER "
          "SET search_path = pg_catalog, pg_temp AS 'SELECT 1'",
          "REVOKE ALL ON FUNCTION carvis.resolve_call(integer) FROM PUBLIC"],
         ["definer_not_allowed:carvis.resolve_call(pg_catalog.int4)"]),
        (["ALTER ROLE carvis_resolver BYPASSRLS"], ["role_attribute:carvis_resolver:rolbypassrls"]),
        (["ALTER ROLE carvis_resolver LOGIN"], ["role_attribute:carvis_resolver:rolcanlogin"]),
        (["GRANT carvis_app TO carvis_resolver"], ["role_member_of_another:carvis_resolver"]),
        (["GRANT carvis_resolver TO carvis_app"],
         ["definer_owner_member:carvis_resolver:carvis_app", "definer_owner_members:carvis_resolver",
          "role_member_of_another:carvis_app"]),
        (["GRANT SELECT (status) ON carvis.calls TO carvis_resolver"], [table]),
        (["REVOKE SELECT (generation) ON carvis.calls FROM carvis_resolver"], [table]),
        (["GRANT SELECT (pending_question) ON carvis.conversations TO carvis_resolver"],
         ["table_privileges:carvis_resolver:conversations"]),
        (["GRANT SELECT (id) ON carvis.turns TO carvis_resolver"],
         ["table_privileges:carvis_resolver:turns", "unexpected_access:carvis_resolver:carvis.turns"]),
        (["CREATE POLICY extra ON carvis.users FOR SELECT TO carvis_resolver USING (true)"],
         ["unexpected_access:carvis_resolver:carvis.users", "unexpected_policy:users:extra"]),  # exact since M2 B8c
        (["GRANT CREATE ON SCHEMA carvis TO carvis_resolver"],
         ["role_create:carvis_resolver:carvis", "schema_privileges:carvis_resolver"]),
        ([f"DROP POLICY {calls}"], ["policy_missing:calls:calls_resolver_read"]),
        ([f"ALTER POLICY {calls} USING (vapi_call_id IS NOT NULL)"], changed),
        ([f"ALTER POLICY {calls} TO carvis_resolver, carvis_app"], changed),
        (["ALTER POLICY conversations_resolver_read ON carvis.conversations USING (true)"],
         ["policy:conversations:conversations_resolver_read"]),
        (["CREATE POLICY extra ON carvis.conversations FOR SELECT TO carvis_resolver USING (true)"],
         ["unexpected_policy:conversations:extra"]),
        (["ALTER TABLE carvis.idempotency_keys DROP CONSTRAINT idempotency_keys_operation",
          f"ALTER TABLE carvis.idempotency_keys ADD CONSTRAINT idempotency_keys_operation {listed}"],
         ["operation_check:idempotency_keys_operation"]),
        # The role alone, without the function and without any grant: still not a clean catalog.
        ([f"DROP FUNCTION {FUNCTION}", "DROP OWNED BY carvis_resolver"],
         ["definer_missing:carvis.resolve_call(pg_catalog.text)", "policy_missing:calls:calls_resolver_read",
          "policy_missing:conversations:conversations_resolver_read", "schema_privileges:carvis_resolver", table,
          "table_privileges:carvis_resolver:conversations"]),
    ])


# --- resolve_call (T-RES-1, 2, 4) -------------------------------------------------------------------------------------

def bind(scratch, call: str, vapi: str, status: str = "bound") -> str:
    """What B5c's bind will write, as the superuser with triggers off."""
    _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica",
         f"UPDATE carvis.calls SET vapi_call_id = '{vapi}', status = '{status}' WHERE id = '{call}'", "COMMIT")
    return vapi


def resolve(scratch, value, role="carvis_app", settings=None):
    return as_role(scratch.db_admin, role, [f"SELECT * FROM carvis.resolve_call({value})"], settings or {}, fetch=True)


@pytest.mark.parametrize("status", ["bound", "active"])
def test_an_open_bound_call_resolves_to_its_own_row(scratch, head, login, people, status):
    """T-RES-1: exactly the call's IDs, its user and its generation, also with another tenant's call beside it."""
    mine, theirs = chain(scratch, people, "a"), chain(scratch, people, "b")
    bind(scratch, mine["call"], "vapi-a", status)
    bind(scratch, theirs["call"], "vapi-b", status)
    assert [[str(v) for v in row] for row in resolve(scratch, "'vapi-a'")] == [
        [mine["call"], people["wa"], people["a"], "1"]]


def test_everything_else_is_the_same_empty_result(scratch, head, login, people):
    """T-RES-1: unknown, unbound, ended, superseded, an ended conversation, and input that is not an exact ID."""
    c = chain(scratch, people, "a")
    bind(scratch, c["call"], "vapi-1")
    for value in ("'vapi-2'", "NULL", "''", "'vapi-_'", "'vapi-%'", "'VAPI-1'", "' vapi-1'", "'vapi-1 '"):
        assert resolve(scratch, value) == [], value
    long = bind(scratch, c["call"], "v" * 128)
    assert len(resolve(scratch, f"'{long}'")) == 1 and resolve(scratch, f"'{long}v'") == []
    bind(scratch, c["call"], "vapi-1")
    second = add_call(scratch, people, "a", c["conversation"])  # supersedes the first
    assert resolve(scratch, "'vapi-1'") == []
    assert resolve(scratch, f"'{second}'") == []  # open, not bound: its own ID is no Vapi ID
    bind(scratch, second, "vapi-3", "created")
    assert resolve(scratch, "'vapi-3'") == []  # an ID without the bound status, which no code writes
    bind(scratch, second, "vapi-3")
    assert len(resolve(scratch, "'vapi-3'")) == 1
    _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica",
         f"UPDATE carvis.conversations SET ended_at = now(), end_reason = 'user' WHERE id = '{c['conversation']}'", "COMMIT")
    assert resolve(scratch, "'vapi-3'") == []  # the conversation alone has ended


def test_an_over_long_stored_id_is_never_resolved(scratch, head, login, people):
    """T-RES-1: the length bound is the function's own, whatever the column holds."""
    c = chain(scratch, people, "a")
    _sql(scratch.db_admin, "ALTER TABLE carvis.calls DROP CONSTRAINT IF EXISTS calls_vapi_call_id_value")
    bind(scratch, c["call"], "v" * 129)
    assert resolve(scratch, "repeat('v', 129)") == []


def test_nobody_resolves_inside_a_tenant_context(scratch, head, login, people):
    """T-RES-4 (I-41): with the ID of another tenant's call, and of one's own, known: nothing while a user, a workspace
    or both are set; an empty string is not set."""
    for who in "ab":
        bind(scratch, chain(scratch, people, who)["call"], f"vapi-{who}")
    both = ctx(people, "a")
    for settings in (both, {"app.user_id": people["a"]}, {"app.workspace_ids": both["app.workspace_ids"]},
                     {"app.workspace_ids": "{}"}, {"app.user_id": "not-a-user"}):
        for who in "ab":
            assert resolve(scratch, f"'vapi-{who}'", settings=settings) == [], settings
    assert len(resolve(scratch, "'vapi-b'", settings={"app.user_id": "", "app.workspace_ids": ""})) == 1


def test_only_the_app_role_resolves_and_the_resolver_reads_nothing_else(scratch, head, login, people):
    """T-RES-2: EXECUTE is ``carvis_app``'s alone; the resolver role reads its eight columns of open rows and no more;
    nobody may become it."""
    c = chain(scratch, people, "a")
    bind(scratch, c["call"], "vapi-a")
    other = chain(scratch, people, "b")  # open, not bound
    for role in ("carvis_worker", "carvis_bootstrap", "carvis_provisioner", "carvis_cascade", "carvis_owner"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            resolve(scratch, "'vapi-a'", role=role)

    def read(statement):
        return as_role(scratch.db_admin, RESOLVER_ROLE, [statement], {}, fetch=True)

    assert [str(r[0]) for r in read("SELECT id FROM carvis.calls")] == [c["call"]]
    assert {str(r[0]) for r in read("SELECT id FROM carvis.conversations")} == {c["conversation"], other["conversation"]}
    columns = {(t, name) for t, name in admin(scratch, "SELECT c.relname, a.attname FROM pg_attribute a JOIN pg_class c "
                                              "ON c.oid = a.attrelid WHERE c.relnamespace = 'carvis'::regnamespace AND "
                                              "c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped")}
    allowed = {("calls", n) for n in ("id", "workspace_id", "conversation_id", "generation", "vapi_call_id")} | {
        ("conversations", n) for n in ("id", "workspace_id", "user_id")}
    readable = {tuple(r) for r in admin(
        scratch, "SELECT c.relname, a.attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
                 "WHERE c.relnamespace = 'carvis'::regnamespace AND c.relkind = 'r' AND a.attnum > 0 "
                 f"AND has_column_privilege('{RESOLVER_ROLE}', c.oid, a.attnum, 'SELECT')")}
    assert readable == allowed < columns
    for statement in ("UPDATE carvis.calls SET status = 'ended'", "DELETE FROM carvis.calls",
                      "SELECT pending_question FROM carvis.conversations", "SELECT status FROM carvis.calls"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            read(statement)
    with psycopg.connect(login) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(f"SET ROLE {RESOLVER_ROLE}")


# --- the resolver context (T-RES-3) -----------------------------------------------------------------------------------

def test_the_resolver_context_sends_only_its_statement_and_leaves_nothing(scratch, head, login, people):
    """T-RES-3: one connection, so anything left behind would be seen by the next user of it. Malformed IDs reach no
    database."""
    c = chain(scratch, people, "a")
    bind(scratch, c["call"], "vapi-a")

    async def scenario(engine, factory):
        await warm(engine)
        with captured() as statements:
            found = await resolve_call(factory, "vapi-a")
        assert found == ResolvedCall(uuid.UUID(c["call"]), uuid.UUID(people["wa"]), uuid.UUID(people["a"]), 1)
        assert sent(statements) == [SET_APP_ROLE, RESOLVE_CALL] and set(sent(statements)) < set(APPROVED_STATEMENTS)
        assert clean_state(await raw_state(engine))
        with captured() as statements:
            for value in ("", "v" * 129, "a\x00b", "a b", "é", "a%", None, 7):
                assert await resolve_call(factory, value) is None, value
        assert sent(statements) == []
        assert await resolve_call(factory, "unknown") is None
        async with _session_with(factory, ResolverContext()) as session:  # no tenant table shows a row without a user
            for table in ("users", "workspaces", "memberships", "vehicles", "conversations", "calls", "turns"):
                assert (await session.execute(text(f"SELECT count(*) FROM carvis.{table}"))).scalar() == 0, table

    run_engine(login, scenario)


def test_the_resolved_user_must_be_active_and_still_a_member(scratch, head, login, people):
    """T-RES-3 (I-14): the tenant comes from the row alone; a user who is not active and a removed member are refused."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    bind(scratch, c["call"], "vapi-c")

    async def scenario(engine, factory):
        call = await resolve_call(factory, "vapi-c")
        user = await resolved_user(factory, call)
        assert (str(user.user_id), user.status) == (people["c"], "active")
        async with tenant_session(factory, user) as session:
            rows = (await session.execute(text("SELECT id FROM carvis.calls"))).all()
            assert [str(r[0]) for r in rows] == [c["call"]]
        for status, expected in (("deleting", None), ("deleted", None), ("active", user)):
            _sql(scratch.db_admin, f"UPDATE carvis.users SET status = '{status}' WHERE id = '{people['c']}'")
            assert await resolved_user(factory, call) == expected
        _sql(scratch.db_admin, f"DELETE FROM carvis.memberships WHERE user_id = '{people['c']}' "
                               f"AND workspace_id = '{people['ws']}'")
        assert await resolved_user(factory, call) is None
        assert clean_state(await raw_state(engine))
        with pytest.raises(TypeError):
            await resolved_user(factory, uuid.UUID(people["c"]))

    run_engine(login, scenario)


# --- POST /v1/conversations (T-CONV-1, T-CONV-2) ----------------------------------------------------------------------

def posts(login, *requests, **options):
    """Each ``(who, snapshot, key, workspace)``, one after another; the responses."""
    async def scenario(client, runtime, engine):
        return [await client.post(URL, json={"vehicle_snapshot_id": snapshot},
                                  headers={**headers(who, workspace), **({"Idempotency-Key": key} if key else {})})
                for who, snapshot, key, workspace in requests]
    return run(login, scenario, **options)


def start(login, snapshot, who="a", key=None, workspace=None):
    return posts(login, (who, snapshot, key, workspace))[0]


def open_ones(scratch) -> set[str]:
    return {r[0] for r in admin(scratch, "SELECT id::text FROM carvis.conversations WHERE ended_at IS NULL")}


def error(response) -> tuple[int, str, bool]:
    body = response.json()["error"]
    return response.status_code, body["code"], body["retryable"]


def test_a_conversation_starts_from_a_confirmed_snapshot(scratch, head, login, people):
    """T-CONV-1 (I-10): 201 in the list's own shape, identical to what GET then lists; the caller's other conversations
    and calls end, in every workspace, and nobody else's."""
    old, theirs = chain(scratch, people, "a", workspace=people["ws"]), chain(scratch, people, "c", workspace=people["ws"])
    v = add_vehicle(scratch, people, "a")
    s = add_snapshot(scratch, people, "a", v)

    async def scenario(client, runtime, engine):
        created = await client.post(URL, json={"vehicle_snapshot_id": s.upper()}, headers=headers("a"))
        return created, await client.get(URL, headers=headers("a"))

    created, listed = run(login, scenario)
    assert created.status_code == 201 and created.headers["cache-control"] == "no-store"
    body = created.json()
    assert listed.json()["items"] == [body]
    assert (body["status"], body["turn_count"], body["preview"], body["end_reason"], body["ended_at"]) == (
        "open", 0, None, None, None)
    assert body["vehicle"] == {"vehicle_id": v, "snapshot_id": s, "year": 2019, "make": "Ford", "model": "F-150"}
    assert open_ones(scratch) == {body["id"], theirs["conversation"]}
    assert conversation_row(scratch, old["conversation"])["end_reason"] == "superseded"
    assert dict(admin(scratch, "SELECT id::text, status FROM carvis.calls")) == {
        old["call"]: "ended", theirs["call"]: "created"}


def test_the_body_names_a_snapshot_and_nothing_else(scratch, head, login, people):
    """T-CONV-1: a malformed ID, a missing one, or any other field is 422 and changes nothing."""
    c = chain(scratch, people, "a")
    bodies_ = [{}, [], None, {"vehicle_snapshot_id": None}, {"vehicle_snapshot_id": 1}, {"vehicle_snapshot_id": "x"},
               {"vehicle_snapshot_id": c["snapshot"].replace("-", "")}, {"vehicle_snapshot_id": f"{{{c['snapshot']}}}"},
               {"vehicle_snapshot_id": c["snapshot"] + "\n"}] + [
        {"vehicle_snapshot_id": c["snapshot"], extra: value} for extra, value in (
            ("question", "torque?"), ("user_id", people["b"]), ("workspace_id", people["wb"]), ("vehicle_id", c["vehicle"]))]

    async def scenario(client, runtime, engine):
        return [await client.post(URL, json=body, headers={**headers("a"), "Idempotency-Key": f"k{n}"})
                for n, body in enumerate(bodies_)]

    assert {error(r) for r in run(login, scenario)} == {(422, "validation_failed", False)}
    assert open_ones(scratch) == {c["conversation"]}
    assert admin(scratch, "SELECT count(*) FROM carvis.idempotency_keys") == [(0,)]


def test_a_snapshot_outside_the_selected_workspace_is_one_404(scratch, head, login, people):
    """T-CONV-1 (I-10): unknown, another tenant's, and one's own in another of one's workspaces, in both directions."""
    mine, theirs = (add_snapshot(scratch, people, w, add_vehicle(scratch, people, w)) for w in "ab")
    shared = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a", people["ws"]))
    kept = chain(scratch, people, "a")["conversation"]
    responses = posts(login, ("a", str(uuid.uuid4()), "k1", None), ("a", theirs, "k2", None), ("a", shared, "k3", None),
                      ("a", mine, "k4", people["ws"]), ("b", shared, "k5", None))
    assert {without_request_id(r) for r in responses} == {without_request_id(responses[0])}
    assert error(responses[0]) == (404, "not_found", False)
    assert kept in open_ones(scratch) and admin(scratch, "SELECT count(*) FROM carvis.idempotency_keys") == [(0,)]
    assert start(login, shared, workspace=people["ws"]).status_code == 201


def test_a_changed_or_archived_vehicle_is_refused(scratch, head, login, people):
    """T-CONV-1 (I-10): an edit since the snapshot is ``snapshot_stale``, an archived vehicle ``vehicle_archived``; the
    open conversation and its call stay; a new snapshot works."""
    kept = chain(scratch, people, "a")
    v = add_vehicle(scratch, people, "a")
    s = add_snapshot(scratch, people, "a", v)
    patch(scratch, people, "a", v)
    assert error(start(login, s, key="k")) == (409, "snapshot_stale", False)
    gone = add_vehicle(scratch, people, "a")
    gone_snapshot = add_snapshot(scratch, people, "a", gone)
    archive(scratch, people, "a", gone)
    assert error(start(login, gone_snapshot, key="k")) == (409, "vehicle_archived", False)
    assert open_ones(scratch) == {kept["conversation"]}
    assert admin(scratch, "SELECT count(*) FROM carvis.idempotency_keys") == [(0,)]
    assert start(login, add_snapshot(scratch, people, "a", v, 2), key="k").status_code == 201


def test_a_replayed_key_ends_nothing(scratch, head, login, people):
    """T-CONV-2 (I-11): the same key returns the stored 201 after another conversation has started, writes nothing and
    ends nothing; another body, or the same key of another user or workspace, is its own request."""
    s1, s2 = (add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a")) for _ in range(2))
    first, second, replay, reused = posts(login, ("a", s1, "k", None), ("a", s2, "k2", None), ("a", s1.upper(), "k", None),
                                          ("a", s2, "k", None))
    assert [r.status_code for r in (first, second, replay)] == [201] * 3
    assert replay.json() == first.json() and replay.headers["idempotency-replayed"] == "true"
    assert error(reused) == (422, "idempotency_key_reused", False)
    assert open_ones(scratch) == {second.json()["id"]}
    assert admin(scratch, "SELECT count(*) FROM carvis.conversations") == [(2,)]
    shared = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a", people["ws"]))
    others = posts(login, ("c", shared, "k", people["ws"]), ("a", shared, "k", people["ws"]))
    assert [r.status_code for r in others] == [201] * 2
    assert "idempotency-replayed" not in others[0].headers and "idempotency-replayed" not in others[1].headers


def test_a_failure_after_the_insert_leaves_nothing(scratch, head, login, people, monkeypatch):
    """T-CONV-2 (I-11): the conversation, what it ended and the key commit together or not at all."""
    from api_v1.vehicles import Idempotency

    kept = chain(scratch, people, "a")
    s = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))

    async def broken(self, status, body):
        raise RuntimeError("after the insert")

    with monkeypatch.context() as patched:
        patched.setattr(Idempotency, "complete", broken)
        assert error(start(login, s, key="k")) == (500, "server_error", False)
    assert open_ones(scratch) == {kept["conversation"]}
    assert admin(scratch, "SELECT status FROM carvis.calls") == [("created",)]
    assert admin(scratch, "SELECT count(*) FROM carvis.idempotency_keys") == [(0,)]
    assert start(login, s, key="k").status_code == 201


def test_two_starts_at_once_leave_one_open(scratch, head, login, people):
    """T-CONV-1, race: the second waits for the first and ends what it started; with one shared key there is one
    conversation and one replay."""
    s = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))

    async def scenario(client, runtime, engine):
        async def one(key):
            return await client.post(URL, json={"vehicle_snapshot_id": s}, headers={**headers("a"), "Idempotency-Key": key})
        conn = await asyncio.to_thread(tenant_connection, scratch, people, "a")
        try:  # a third create, not committed yet: both requests wait for it
            await asyncio.to_thread(conn.execute, "INSERT INTO carvis.conversations (vehicle_snapshot_id) "
                                                  f"VALUES ('{s}')")
            waiting = [asyncio.create_task(one(key)) for key in ("k1", "k2")]
            await asyncio.to_thread(wait_until_blocked, scratch)
            await asyncio.to_thread(conn.commit)
        finally:
            await asyncio.to_thread(conn.close)
        different = await asyncio.gather(*waiting)
        return different, await asyncio.gather(one("k3"), one("k3"))

    different, same = run(login, scenario, deadline=20.0, pool_size=4)
    assert [r.status_code for r in (*different, *same)] == [201] * 4
    assert different[0].json()["id"] != different[1].json()["id"] and same[0].json() == same[1].json()
    assert sorted("idempotency-replayed" in r.headers for r in same) == [False, True]
    assert open_ones(scratch) == {same[0].json()["id"]}
    assert admin(scratch, "SELECT count(*) FROM carvis.conversations") == [(4,)]


def test_an_open_conversation_in_a_workspace_the_user_left_is_a_conflict(scratch, head, login, people):
    """T-CONV-1: that conversation is invisible to the user, so it cannot be ended: 409, not retryable, nothing stored."""
    chain(scratch, people, "c", workspace=people["ws"])
    _sql(scratch.db_admin, f"DELETE FROM carvis.memberships WHERE user_id = '{people['c']}' "
                           f"AND workspace_id = '{people['ws']}'")
    s = add_snapshot(scratch, people, "b", add_vehicle(scratch, people, "b"))
    v = as_role(scratch.db_admin, "carvis_app", [
        f"INSERT INTO carvis.vehicles (workspace_id, year, make, model) VALUES ('{people['wc']}', 2019, 'Ford', 'F-150') "
        "RETURNING id"], {"app.user_id": people["c"], "app.workspace_ids": f"{{{people['wc']}}}"}, fetch=True)[0][0]
    own = as_role(scratch.db_admin, "carvis_app", [
        f"INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) VALUES ('{v}', 1) RETURNING id"],
        {"app.user_id": people["c"], "app.workspace_ids": f"{{{people['wc']}}}"}, fetch=True)[0][0]
    assert error(start(login, str(own), who="c", key="k")) == (409, "conversation_conflict", False)
    assert admin(scratch, "SELECT count(*) FROM carvis.idempotency_keys") == [(0,)]
    assert start(login, s, who="b").status_code == 201  # nobody else is affected


def test_the_limit_is_per_user(scratch, head, login, people):
    """Design 6.6: the 21st request in a minute is 429 and starts nothing; another user is not affected."""
    sa, sb = (add_snapshot(scratch, people, w, add_vehicle(scratch, people, w)) for w in "ab")
    responses = posts(login, *[("a", str(uuid.uuid4()), None, None)] * 20, ("a", sa, None, None), ("b", sb, None, None))
    assert {r.status_code for r in responses[:20]} == {404}
    assert error(responses[20]) == (429, "rate_limited", True) and responses[21].status_code == 201
    assert len(open_ones(scratch)) == 1


def test_a_retry_gets_its_first_response_whatever_the_limit(scratch, head, login, people):
    """I-11: the stored 201 comes back although the minute is used up; a new key is refused and not kept."""
    s = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))
    responses = posts(login, ("a", s, "first", None), *[("a", str(uuid.uuid4()), None, None)] * 19,
                      ("a", s, "first", None), ("a", s, "second", None))
    assert responses[0].status_code == 201 and {r.status_code for r in responses[1:20]} == {404}
    assert (responses[20].status_code, responses[20].json()) == (201, responses[0].json())
    assert error(responses[21]) == (429, "rate_limited", True)
    assert admin(scratch, "SELECT count(*) FROM carvis.idempotency_keys") == [(1,)]


def test_the_log_holds_no_identifier(scratch, head, login, people, caplog):
    """I-32: created, replayed and refused requests log a fixed outcome and a time."""
    s = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))
    with caplog.at_level(logging.DEBUG):
        responses = posts(login, ("a", s, "marker-key", None), ("a", s, "marker-key", None),
                          ("a", str(uuid.uuid4()), None, None))
    assert [r.status_code for r in responses] == [201, 201, 404]
    messages = " ".join(str(record.__dict__) for record in caplog.records if record.name.startswith("carvis"))
    assert "conversation_create" in messages and "replayed" in messages
    for marker in (s, "marker-key", people["a"], people["wa"], responses[0].json()["id"], "F-150"):
        assert marker not in messages


def test_per_minute_window_and_memory():
    """The limiter alone, on a fake clock: a refused request does not count, the window slides, idle users go."""
    now = [0.0]
    limiter = PerMinute(2, clock=lambda: now[0])
    assert [limiter.admit("a") for _ in range(3)] == [True, True, False]
    now[0] = 59.9
    assert not limiter.admit("a") and not limiter.admit("a") and limiter.admit("b")
    now[0] = 60.0
    assert limiter.admit("a")
    for n in range(MAX_USERS):
        limiter.admit(n)
    assert len(limiter._times) > MAX_USERS
    now[0] = 121.0
    limiter.admit("a")
    assert set(limiter._times) == {"a"}
