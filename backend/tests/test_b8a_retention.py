# ci-shard: db-12
"""M2 B8a: migration 0013, ``audit_events``, ``carvis_maintenance`` and the retention purge, on real PostgreSQL 16.

Each test names the B5 design's test ID (design section 10.1). No code stores turn text before B5d, so turns are seeded
by the superuser with triggers off, which is also the only way to give one an age.
"""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import uuid

import psycopg
import pytest

import db.retention as retention
from db.catalog import BEFORE_MODEL
from db.retention import NotShipped, Retention, purge_batch, run_pass
from db.roles import MAINTENANCE_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, members_of, migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import as_role, violations
from tests.test_b4_migration import (admin, app, chain, login,  # noqa: F401
                                     people, refused, tenant_connection, wait_until_blocked)
from tests.test_b5a_migration import bodies
from tests.test_b6_migration import schema
from tests.test_b6b_migration import drifts
from tests.test_deployment_config import REQUIRED, boot, set_env  # noqa: F401

HEAD = "0013_retention"
PREVIOUS = "0012_conversation_start"
FUNCTION = "carvis.purge_expired()"
DUE = "created_at < now() - interval '2112 hours' AND num_nonnulls(question_text, answer_text) > 0"
EVENTS = "SELECT row_count FROM carvis.audit_events WHERE action = 'retention_purge' ORDER BY id"


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", "0014_call_bind"))
    return migrator


@pytest.fixture
def previous(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    return migrator


def seed(scratch, ids: dict, hours: float, count: int = 1, question="'q'", answer="'a'") -> list[str]:
    """``count`` turns of the call in ``ids``, ``hours`` old, with the given texts."""
    prefix = uuid.uuid4().hex
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        return [str(r[0]) for r in conn.execute(f"""
            INSERT INTO carvis.turns (id, workspace_id, conversation_id, call_id, vehicle_snapshot_id, seq, tool_call_id,
                                      question_text, answer_text, outcome, created_at)
            SELECT gen_random_uuid(), k.workspace_id, k.conversation_id, k.id, c.vehicle_snapshot_id,
                   n + (SELECT count(*) FROM carvis.turns), '{prefix}-' || n, {question}, {answer}, 'answered',
                   now() - {hours} * interval '1 hour' - n * interval '1 millisecond'
            FROM carvis.calls k JOIN carvis.conversations c ON c.id = k.conversation_id, generate_series(1, {count}) n
            WHERE k.id = '{ids["call"]}' RETURNING id""").fetchall()]


def due(scratch) -> int:
    return admin(scratch, f"SELECT count(*) FROM carvis.turns WHERE {DUE}")[0][0]


def purge(scratch, settings=None) -> int:
    return as_role(scratch.db_admin, "carvis_app", [f"SELECT {FUNCTION}"], settings or {}, fetch=True)[0][0]


@pytest.fixture
def call(scratch, head, login, people):
    ids = chain(scratch, people)
    key = next(k for k in ids if ids[k] == str(admin(scratch, "SELECT id FROM carvis.calls")[0][0]))
    return {"call": ids[key]}


# --- migration (T-MIG-1 … T-MIG-3) ------------------------------------------------------------------------------------

def test_round_trip_and_catalog(scratch, previous):
    before, code = schema(scratch.db_admin), bodies(scratch)
    ok(run_alembic(previous, "upgrade", HEAD))
    after = schema(scratch.db_admin)
    assert violations(scratch.db_admin) == []
    assert [r[:3] for r in after["routines"] if r not in before["routines"] and r[2]] == [(FUNCTION, MAINTENANCE_ROLE, True)]
    assert {(r[0], r[1]) for r in after["policies"] if r not in before["policies"]} == {
        ("turns", "turns_purge_read"), ("turns", "turns_purge_clear"), ("audit_events", "audit_events_conflict_insert"),
        ("audit_events", "audit_events_purge_insert")}
    assert members_of(scratch.db_admin, MAINTENANCE_ROLE) == [(MIGRATOR, "postgres", True, False, False)]
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and bodies(scratch) == code and violations(scratch.db_admin) == []
    ok(run_alembic(previous, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after


def test_round_trip_as_a_superuser(scratch):
    ok(run_alembic(scratch.db_admin, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    ok(run_alembic(scratch.db_admin, "downgrade", "base"))
    assert admin(scratch, "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'carvis%'") == [(0,)]


def test_a_forced_failure_at_each_step_changes_nothing(scratch, previous):
    before = schema(scratch.db_admin)
    for step in ("role", "audit", "policies", "temporary_grant", "function"):
        result = run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == before and members_of(scratch.db_admin, MAINTENANCE_ROLE) == [], step
    ok(run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="production", CARVIS_TEST_FAIL_AT="role"))
    after = schema(scratch.db_admin)
    for step in ("temporary_grant", "downgrade_function", "downgrade_tables"):
        result = run_alembic(previous, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == after, step


def test_the_upgrade_adopts_nothing(scratch, previous):
    for setup, undo, message in (
            ([f"CREATE ROLE {MAINTENANCE_ROLE} NOLOGIN"], [f"DROP ROLE {MAINTENANCE_ROLE}"], "already exists"),
            (["CREATE FUNCTION carvis.purge_expired(integer) RETURNS integer LANGUAGE sql AS 'SELECT 1'",
              "REVOKE ALL ON FUNCTION carvis.purge_expired(integer) FROM PUBLIC"],
             ["DROP FUNCTION carvis.purge_expired(integer)"], f"role_missing:{MAINTENANCE_ROLE}"),
            (["CREATE TABLE carvis.audit_events (id uuid)"], ["DROP TABLE carvis.audit_events"],
             f"role_missing:{MAINTENANCE_ROLE}")):
        _sql(scratch.db_admin, *setup)
        before = schema(scratch.db_admin)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0 and message in result.stderr, result.stderr[-600:]
        assert schema(scratch.db_admin) == before
        _sql(scratch.db_admin, *undo)
    ok(run_alembic(previous, "upgrade", HEAD))


def test_the_downgrade_refuses_while_anything_must_be_kept(scratch, head, call):
    """T-MIG-3, T-AUD-1: text; one purge event of count 0; neither."""
    turn, = seed(scratch, call, 1)
    result = run_alembic(head, "downgrade", PREVIOUS)
    assert result.returncode != 0 and "turns with text" in result.stderr and "audit_events" not in result.stderr
    _sql(scratch.db_admin, f"DELETE FROM carvis.turns WHERE id = '{turn}'")
    seed(scratch, call, 1, question="NULL", answer="NULL")
    assert purge(scratch) == 0
    result = run_alembic(head, "downgrade", PREVIOUS)
    assert result.returncode != 0 and "Rows exist (audit_events)" in result.stderr
    assert violations(scratch.db_admin) == []
    _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica", "DELETE FROM carvis.audit_events", "COMMIT")
    ok(run_alembic(head, "downgrade", PREVIOUS))


# --- catalog (T-CAT-3) ------------------------------------------------------------------------------------------------

def test_the_maintenance_role_before_its_time_is_reported(scratch, migrator):
    """T-CAT-1: 0001, 0002 and 0009 know no such role, so a later database does not pass as one of them."""
    for revision in (*BEFORE_MODEL, "0009_feedback"):
        ok(run_alembic(migrator, "upgrade", revision))
        drifts(scratch, [([], []), ([f"CREATE ROLE {MAINTENANCE_ROLE} NOLOGIN"], [f"unexpected_role:{MAINTENANCE_ROLE}"])])


def test_every_drift_of_the_purge_and_the_audit_table_is_reported(scratch, head):
    routine = "carvis.purge_expired()"
    drifts(scratch, [
        ([], []),
        ([f"DROP FUNCTION {FUNCTION}"], [f"definer_missing:{routine}"]),
        ([f"ALTER FUNCTION {FUNCTION} SECURITY INVOKER"], [f"definer_not_definer:{routine}"]),
        ([f"ALTER FUNCTION {FUNCTION} SET search_path = carvis, pg_temp"], [f"definer_search_path:{routine}"]),
        ([f"GRANT EXECUTE ON FUNCTION {FUNCTION} TO PUBLIC"], [f"definer_acl:{routine}", f"public_or_issuer_routine:{routine}"]),
        ([f"GRANT EXECUTE ON FUNCTION {FUNCTION} TO carvis_worker"], [f"definer_acl:{routine}"]),
        ([f"ALTER ROLE {MAINTENANCE_ROLE} BYPASSRLS"], [f"role_attribute:{MAINTENANCE_ROLE}:rolbypassrls"]),
        ([f"GRANT SELECT (question_text) ON carvis.turns TO {MAINTENANCE_ROLE}"],
         [f"table_privileges:{MAINTENANCE_ROLE}:turns"]),
        ([f"GRANT UPDATE (outcome) ON carvis.turns TO {MAINTENANCE_ROLE}"], [f"table_privileges:{MAINTENANCE_ROLE}:turns"]),
        ([f"GRANT SELECT (id) ON carvis.audit_events TO {MAINTENANCE_ROLE}"],
         [f"table_privileges:{MAINTENANCE_ROLE}:audit_events"]),
        (["GRANT SELECT ON carvis.audit_events TO carvis_app"], ["table_privileges:carvis_app:audit_events"]),
        (["GRANT SELECT ON carvis.audit_events TO carvis_worker"], ["table_privileges:carvis_worker:audit_events"]),
        ([f"GRANT SELECT (id) ON carvis.calls TO {MAINTENANCE_ROLE}"],
         [f"table_privileges:{MAINTENANCE_ROLE}:calls", f"unexpected_access:{MAINTENANCE_ROLE}:carvis.calls"]),
        (["ALTER POLICY turns_purge_read ON carvis.turns USING (true)"], ["policy:turns:turns_purge_read"]),
        (["ALTER POLICY turns_purge_clear ON carvis.turns USING (created_at < now() - interval '2111 hours')"],
         ["policy:turns:turns_purge_clear"]),
        (["ALTER POLICY turns_purge_clear ON carvis.turns WITH CHECK (true)"], ["policy:turns:turns_purge_clear"]),
        ([f"CREATE POLICY extra ON carvis.turns FOR SELECT TO {MAINTENANCE_ROLE} USING (true)"],
         ["unexpected_policy:turns:extra"]),
        (["ALTER POLICY audit_events_conflict_insert ON carvis.audit_events WITH CHECK (true)"],
         ["policy:audit_events:audit_events_conflict_insert"]),
        (["CREATE POLICY extra ON carvis.audit_events FOR SELECT TO carvis_app USING (true)"],
         ["unexpected_policy:audit_events:extra"]),
        (["ALTER TABLE carvis.audit_events NO FORCE ROW LEVEL SECURITY"], ["rls_not_forced:audit_events"]),
        (["ALTER TABLE carvis.audit_events DISABLE TRIGGER audit_events_admit"],
         ["history_trigger:audit_events:audit_events_admit"]),
        (["DROP TRIGGER audit_events_immutable ON carvis.audit_events"],
         ["history_trigger_missing:audit_events:audit_events_immutable"]),
        (["DROP TRIGGER audit_events_no_truncate ON carvis.audit_events"],
         ["history_trigger_missing:audit_events:audit_events_no_truncate"]),
        (["DROP TABLE carvis.audit_events"], ["audit_events_missing"]),
        ([f"REVOKE EXECUTE ON FUNCTION carvis.uuid_v7() FROM {MAINTENANCE_ROLE}"], ["routine_acl:carvis.uuid_v7()"]),
    ])


# --- audit events (T-AUD-1) -------------------------------------------------------------------------------------------

def conflict(scratch, p, who, workspace, target, columns="", values=""):
    return app(scratch, p, who, f"INSERT INTO carvis.audit_events (workspace_id, action, target_id{columns}) VALUES "
                                f"('{workspace}', 'call_bind_conflict', '{target}'{values})", fetch=False)


def test_a_conflict_names_only_the_callers_own_call(scratch, head, login, people):
    """Another member's, another tenant's and an invented call are one refusal; the actor and the time are derived."""
    own, theirs, other = chain(scratch, people, "a", people["ws"]), chain(scratch, people, "c", people["ws"]), chain(
        scratch, people, "b")
    calls = {str(r[0]): str(r[1]) for r in admin(
        scratch, "SELECT c.user_id, k.id FROM carvis.calls k JOIN carvis.conversations c ON c.id = k.conversation_id")}
    assert own and theirs and other
    conflict(scratch, people, "a", people["ws"], calls[people["a"]], ", request_id", f", '{'0' * 32}'")
    row = admin(scratch, "SELECT workspace_id::text, actor_user_id::text, target_id::text, request_id, row_count, "
                         "created_at <= now() FROM carvis.audit_events")
    assert row == [(people["ws"], people["a"], calls[people["a"]], "0" * 32, None, True)]
    for workspace, target in ((people["ws"], calls[people["c"]]), (people["wb"], calls[people["b"]]),
                              (people["ws"], uuid.uuid4()), (people["wa"], calls[people["a"]])):
        with pytest.raises(psycopg.Error) as error:
            conflict(scratch, people, "a", workspace, target)
        assert refused(error) == ("23514", "audit_events_own_call")
    with pytest.raises(psycopg.Error) as error:
        conflict(scratch, people, "a", people["ws"], calls[people["a"]], ", request_id", ", 'not an id'")
    assert refused(error) == ("23514", "audit_events_request_id")
    # The trigger proves the user itself, without the policies of 0010 (which do not bind a superuser).
    for who, accepted in (("c", False), ("a", True)):
        statements = ("BEGIN", f"SET LOCAL app.user_id = '{people[who]}'", "INSERT INTO carvis.audit_events (workspace_id, action, "
                      f"target_id) VALUES ('{people['ws']}', 'call_bind_conflict', '{calls[people['a']]}')", "COMMIT")
        if accepted:
            _sql(scratch.db_admin, *statements)
            continue
        with pytest.raises(psycopg.Error) as error:
            _sql(scratch.db_admin, *statements)
        assert refused(error) == ("23514", "audit_events_own_call")
    for columns, values in ((", actor_user_id", f", '{people['c']}'"), (", created_at", ", now()"), (", row_count", ", 1")):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conflict(scratch, people, "a", people["ws"], calls[people["a"]], columns, values)


def test_each_action_has_exactly_its_shape(scratch, head):
    """As the superuser, for whom no policy or grant stands in front of the CHECK."""
    u = f"'{uuid.uuid4()}'"
    for columns, values, name in (
            ("action", "'retention_purge'", "audit_events_shape"), ("action, row_count", "'retention_purge', -1", "audit_events_shape"),
            ("action, row_count, workspace_id", f"'retention_purge', 1, {u}", "audit_events_shape"),
            ("action, row_count, target_id", f"'retention_purge', 1, {u}", "audit_events_shape"),
            ("action, row_count, request_id", f"'retention_purge', 1, '{'0' * 32}'", "audit_events_shape"),
            ("action, row_count", "'other', 1", "audit_events_action"),
            ("action, target_id", f"'call_bind_conflict', {u}", "audit_events_own_call")):
        with pytest.raises(psycopg.Error) as error:
            _sql(scratch.db_admin, f"INSERT INTO carvis.audit_events ({columns}) VALUES ({values})")
        assert refused(error) == ("23514", name) or error.value.diag.constraint_name in ("audit_events_action", "audit_events_shape")
    _sql(scratch.db_admin, "INSERT INTO carvis.audit_events (action, row_count) VALUES ('retention_purge', 0)")


def test_nobody_reads_or_changes_an_event(scratch, head, login, people, call):
    purge(scratch)
    for role in ("carvis_app", "carvis_worker", MAINTENANCE_ROLE):
        for statement in ("SELECT count(*) FROM carvis.audit_events", "UPDATE carvis.audit_events SET row_count = 9",
                          "DELETE FROM carvis.audit_events", "TRUNCATE carvis.audit_events"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                as_role(scratch.db_admin, role, [statement], {}, fetch=False)
    for statement in ("UPDATE carvis.audit_events SET row_count = 9", "DELETE FROM carvis.audit_events",
                      "TRUNCATE carvis.audit_events"):
        with pytest.raises(psycopg.Error) as error:
            _sql(scratch.db_admin, statement)
        assert refused(error) == ("55000", "audit_events_immutable")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app(scratch, people, "a", "INSERT INTO carvis.audit_events (action) VALUES ('retention_purge')", fetch=False)


# --- the purge (T-PUR-1) ----------------------------------------------------------------------------------------------

def test_only_text_older_than_88_days_goes_and_only_the_text(scratch, head, login, people, call):
    """Also without a tenant context, inside one, in another time zone, and for another tenant's turn."""
    _sql(scratch.db_admin, "ALTER DATABASE " + scratch.db_admin.rsplit("/", 1)[1].split("?")[0] + " SET timezone = 'Pacific/Apia'")
    chain(scratch, people, "b")
    other = str(admin(scratch, f"SELECT k.id FROM carvis.calls k WHERE k.id <> '{call['call']}'")[0][0])
    young, = seed(scratch, call, 2111.9)
    old = [seed(scratch, call, h)[0] for h in (2112.1, 2160, 9600)] + seed(scratch, {"call": other}, 2200)
    one = seed(scratch, call, 2300, answer="NULL")
    seed(scratch, call, 2300, question="NULL", answer="NULL")
    rest = "SELECT to_jsonb(t) - 'question_text' - 'answer_text' FROM carvis.turns t ORDER BY id"
    before = admin(scratch, rest)
    inside = {"app.user_id": people["a"], "app.workspace_ids": "{" + people["wa"] + "}"}
    assert purge(scratch, inside) == len(old) + len(one)
    assert purge(scratch) == 0
    assert admin(scratch, rest) == before
    kept = admin(scratch, "SELECT id::text FROM carvis.turns WHERE num_nonnulls(question_text, answer_text) > 0")
    assert kept == [(young,)]
    assert admin(scratch, EVENTS) == [(5,), (0,)]


def test_batches_of_1000_stay_committed_when_a_later_one_fails(scratch, head, call):
    seed(scratch, call, 2200, 2500)
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL ROLE carvis_app")
        for setting in ("hashjoin", "mergejoin", "hashagg", "material"):
            conn.execute(f"SET LOCAL enable_{setting} = off")
        assert conn.execute(f"SELECT {FUNCTION}").fetchone()[0] == 1000
    assert (purge(scratch), due(scratch)) == (1000, 500)
    with pytest.raises(psycopg.Error):
        as_role(scratch.db_admin, "carvis_app", [f"SELECT {FUNCTION}", "SELECT 1 / 0"], {})
    assert due(scratch) == 500
    assert [purge(scratch), purge(scratch)] == [500, 0]
    assert admin(scratch, EVENTS) == [(1000,), (1000,), (500,), (0,)]


@pytest.mark.parametrize("end", ["commit", "rollback"])
def test_a_second_pass_waits_and_never_reports_nothing_while_a_turn_is_due(scratch, head, call, end):
    seed(scratch, call, 2200, 1500)
    first = psycopg.connect(scratch.db_admin)
    first.execute("SET LOCAL ROLE carvis_app")
    assert first.execute(f"SELECT {FUNCTION}").fetchone()[0] == 1000
    result: list[int] = []
    second = threading.Thread(target=lambda: result.append(purge(scratch)))
    second.start()
    wait_until_blocked(scratch)
    getattr(first, end)()
    first.close()
    second.join(20)
    assert result == ([500] if end == "commit" else [1000])
    while purge(scratch):
        pass
    assert due(scratch) == 0


def test_a_locked_turn_is_an_error_and_not_a_zero(scratch, head, call):
    turn, = seed(scratch, call, 2200)
    with psycopg.connect(scratch.db_admin) as holder:
        holder.execute(f"SELECT 1 FROM carvis.turns WHERE id = '{turn}' FOR UPDATE")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            as_role(scratch.db_admin, "carvis_app", ["SET LOCAL lock_timeout = '200ms'", f"SELECT {FUNCTION}"], {})
        assert admin(scratch, EVENTS) == []
    assert (purge(scratch), due(scratch)) == (1, 0)


def test_feedback_on_a_due_turn_does_not_delay_the_purge(scratch, head, login, people, call):
    turn, = seed(scratch, call, 2200)
    with tenant_connection(scratch, people, "a") as open_insert:
        open_insert.execute(f"INSERT INTO carvis.feedback (turn_id, kind) VALUES ('{turn}', 'incorrect')")
        assert as_role(scratch.db_admin, "carvis_app", ["SET LOCAL lock_timeout = '1s'", f"SELECT {FUNCTION}"], {}, fetch=True)[0][0] == 1
    assert admin(scratch, "SELECT count(*) FROM carvis.feedback") == [(1,)]


def test_the_maintenance_role_can_do_nothing_else(scratch, head, login, people, call):
    young, old = seed(scratch, call, 2100)[0], seed(scratch, call, 2200)[0]

    def do(statement, fetch=True):
        return as_role(scratch.db_admin, MAINTENANCE_ROLE, [statement], {}, fetch=fetch)

    assert do("SELECT id::text FROM carvis.turns") == [(old,)]
    for statement in ("SELECT question_text FROM carvis.turns", "SELECT * FROM carvis.turns", "SELECT workspace_id FROM carvis.turns",
                      "SELECT id FROM carvis.turns WHERE answer_text LIKE 'a%'", "UPDATE carvis.turns SET outcome = 'refused'",
                      "DELETE FROM carvis.turns", "SELECT 1 FROM carvis.conversations", "SELECT 1 FROM carvis.users"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            do(statement, fetch=False)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # WITH CHECK: no new text
        do("UPDATE carvis.turns SET question_text = 'other'", fetch=False)
    do("UPDATE carvis.turns SET question_text = NULL, answer_text = NULL", fetch=False)
    assert admin(scratch, "SELECT id::text FROM carvis.turns WHERE question_text IS NOT NULL") == [(young,)]
    for role in ("carvis_worker", "carvis_bootstrap"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_role(scratch.db_admin, role, [f"SELECT {FUNCTION}"], {})


# --- who runs it (T-PUR-2) --------------------------------------------------------------------------------------------

def url_of(raw: str):
    from settings import normalize_database_url

    status, url = normalize_database_url(raw)
    assert status == "configured"
    return url


class Hours:
    """A fake clock: each ``sleep`` returns only when the test lets an hour pass."""

    def __init__(self) -> None:
        self.asked: list[float] = []
        self.sleeping, self.passed = asyncio.Event(), asyncio.Event()

    async def sleep(self, seconds: float) -> None:
        self.asked.append(seconds)
        self.sleeping.set()
        await self.passed.wait()
        self.passed.clear()

    async def pass_done(self) -> None:
        await asyncio.wait_for(self.sleeping.wait(), 60)
        self.sleeping.clear()


def outcomes(caplog) -> list[str]:
    return [r.carvis_fields["outcome"] for r in caplog.records if r.getMessage() == "retention_purge"]


def test_a_start_clears_a_backlog_and_every_hour_another_pass_runs(scratch, head, login, call, caplog):
    caplog.set_level(logging.INFO, logger="carvis.retention")
    seed(scratch, call, 2200, 2500)

    async def steps():
        hours = Hours()
        server = Retention(url_of(login), sleep=hours.sleep)
        server.start()
        await hours.pass_done()
        assert due(scratch) == 0
        seed(scratch, call, 2112.5)  # became due in between
        hours.passed.set()
        await hours.pass_done()
        assert due(scratch) == 0
        # A failed pass: logged without content, and the next hour's pass clears what is due, however old it is by then.
        turn, = seed(scratch, call, 2400, question="'secret words'")
        _sql(scratch.db_admin, "ALTER FUNCTION carvis.purge_expired() RENAME TO away",
             "CREATE FUNCTION carvis.purge_expired() RETURNS integer LANGUAGE sql AS 'SELECT 1 / 0'")
        hours.passed.set()
        await hours.pass_done()
        assert due(scratch) == 1
        _sql(scratch.db_admin, "DROP FUNCTION carvis.purge_expired()", "ALTER FUNCTION carvis.away() RENAME TO purge_expired")
        hours.passed.set()
        await hours.pass_done()
        assert due(scratch) == 0 and hours.asked == [3600.0] * 4
        await server.close()

    asyncio.run(steps())
    assert outcomes(caplog) == ["complete", "complete", "failed", "complete"]
    assert [r.carvis_fields.get("rows") for r in caplog.records if r.getMessage() == "retention_purge"] == [2500, 1, None, 1]
    failed = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(failed) == 1 and "error" in failed[0].carvis_fields
    assert "secret" not in caplog.text and login not in caplog.text


def test_a_database_without_the_function_and_one_that_is_down_are_only_logged(scratch, previous, caplog):
    caplog.set_level(logging.INFO, logger="carvis.retention")
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        down = f"postgresql://u:p@127.0.0.1:{unused.getsockname()[1]}/x"

    async def once(url):
        server = Retention(url_of(url))
        try:
            return await server.run_once()
        finally:
            await server.close()

    assert asyncio.run(once(scratch.db_admin)) is False and asyncio.run(once(down)) is False
    assert outcomes(caplog) == ["not_shipped", "failed"]


def test_a_hanging_connection_ends_at_the_deadline():
    """A server that accepts and never answers: the batch gives up by itself, whatever the driver does."""
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen()

        async def steps():
            resolver = retention.SharedResolver(threads=1)
            started = time.monotonic()
            with pytest.raises(TimeoutError):
                await purge_batch(f"postgresql://u:p@127.0.0.1:{silent.getsockname()[1]}/x", resolver, 0.5)
            resolver.shutdown()
            return time.monotonic() - started

        assert asyncio.run(steps()) < 2


def test_a_statement_that_hangs_ends_at_the_deadline_and_clears_nothing(scratch, head, login, call, monkeypatch):
    """The socket is closed when the batch ends, not whenever the driver or the garbage collector gets to it."""
    turn, = seed(scratch, call, 2200)
    opened, open_connection = [], retention.open_connection

    async def kept(*args, **kwargs):
        opened.append(await open_connection(*args, **kwargs))
        return opened[-1]

    monkeypatch.setattr(retention, "open_connection", kept)

    async def steps():
        resolver = retention.SharedResolver(threads=1)
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            await purge_batch(retention.libpq_conninfo(url_of(login)), resolver, 1.0)
        assert [c.closed for c in opened] == [True]
        resolver.shutdown()
        return time.monotonic() - started

    with psycopg.connect(scratch.db_admin) as holder:
        holder.execute(f"SELECT 1 FROM carvis.turns WHERE id = '{turn}' FOR UPDATE")
        assert asyncio.run(steps()) < 3
    assert admin(scratch, EVENTS) == [] and due(scratch) == 1


def test_postgresql_ends_a_batch_that_waits_for_a_lock(scratch, head, login, call):
    """The batch's own ``lock_timeout``, long before the process deadline."""
    turn, = seed(scratch, call, 2200)

    async def batch():
        resolver = retention.SharedResolver(threads=1)
        try:
            with pytest.raises(psycopg.errors.LockNotAvailable):
                await purge_batch(retention.libpq_conninfo(url_of(login)), resolver)
        finally:
            resolver.shutdown()

    with psycopg.connect(scratch.db_admin) as holder:
        holder.execute(f"SELECT 1 FROM carvis.turns WHERE id = '{turn}' FOR UPDATE")
        asyncio.run(batch())
    assert due(scratch) == 1


def test_a_pass_ends_with_the_first_failure():
    async def batch():
        value = results.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    results: list = [1000, 7, 0, 5]
    assert asyncio.run(run_pass(batch)) == 1007 and results == [5]
    results = [1000, NotShipped(), 3]
    with pytest.raises(NotShipped):
        asyncio.run(run_pass(batch))
    assert results == [3]


def test_the_command_needs_no_server(scratch, head, login, call):
    def command(url):
        env = {**os.environ, "CARVIS_DATABASE_URL": url}
        return subprocess.run([sys.executable, "-m", "db.retention"], capture_output=True, text=True, env=env,
                              cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    seed(scratch, call, 2200, 1200)
    done = command(login)
    assert (done.returncode, done.stdout) == (0, "rows cleared: 1200\n"), done.stderr
    _sql(scratch.db_admin, "ALTER FUNCTION carvis.purge_expired() RENAME TO away")
    missing = command(login)
    assert missing.returncode == 1 and "0013_retention" in missing.stderr
    assert command("not a url").returncode == 2
    failed = command(login.rsplit("/", 1)[0] + "/no_such_database")
    assert failed.returncode == 1 and "no_such_database" not in failed.stderr and "Traceback" not in failed.stderr


@pytest.mark.parametrize("database", ["ready", "locked", "down"])
def test_the_server_purges_at_its_start_and_never_waits_for_it(scratch, head, login, call, boot, monkeypatch, database):
    """The real lifespan. The legacy server starts and stops whatever the database does."""
    import main

    turn, = seed(scratch, call, 2200)
    set_env(monkeypatch, REQUIRED)
    monkeypatch.setenv("CARVIS_DATABASE_URL", login if database != "down" else "postgresql://u:p@127.0.0.1:1/x")

    async def serve():
        started = time.monotonic()
        async with main.lifespan(main.app):
            ready = time.monotonic() - started
            while database == "ready" and due(scratch):
                assert time.monotonic() - started < 30
                await asyncio.sleep(0.05)
        return ready

    with psycopg.connect(scratch.db_admin) as holder:
        if database == "locked":
            holder.execute("LOCK TABLE carvis.turns IN ACCESS EXCLUSIVE MODE")
        assert asyncio.run(serve()) < 5
    assert due(scratch) == (0 if database == "ready" else 1)
