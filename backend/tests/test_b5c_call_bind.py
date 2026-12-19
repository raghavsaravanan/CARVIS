# ci-shard: db-10
"""M2 B5c: migration 0014, start, bind and end of a call, the Vapi client, and what "current call" means.

Each test names the B5 design's test ID (design section 10.1). Vapi is an in-memory transport everywhere (D-9): nothing
here shows what the live service returns. Time passes by moving a call's times as the superuser with triggers off.
"""
from __future__ import annotations

import asyncio
import gzip
import itertools
import json
import logging
import threading
import tracemalloc
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import psycopg
import pytest

from api_v1 import calls
from api_v1.auth import BINDS_PER_MINUTE, BINDS_PER_SECOND
from api_v1.limits import PerSecond
from conversation_store import store as cs
from db.catalog import BINDING_COLUMNS, BINDING_CONSTRAINTS
from settings import IngressConfigurationError, load_settings
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import as_role, violations
from tests.test_b2c_v1_postgres import run
from tests.test_b4_concurrency import capture, principal, release_params, run_store
from tests.test_b4_migration import (add_call, add_conversation, add_event, add_snapshot, add_turn,  # noqa: F401
                                     add_vehicle, admin, app, archive, chain, ctx, driver, login, patch, people, refused,
                                     tenant_connection, wait_until_blocked)
from tests.test_b5a_migration import bodies
from tests.test_b6_history import headers, without_request_id
from tests.test_b6_migration import schema
from tests.test_b6b_migration import drifts
from vapi import client as vapi
from vapi.client import ENDED, LIVE, UNCLEAR, VapiClient, classify, nonce_digest

HEAD = "0014_call_bind"
PREVIOUS = "0013_retention"
ASSISTANT, KEY = "assistant-1", "private-key-marker"
EDITED = {"carvis.calls_admit()", "carvis.calls_guard()", "carvis.turns_admit()", "carvis.webhook_events_admit()"}


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def previous(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    return migrator


def forced(scratch, *statements):
    """As the superuser with triggers off: what no runtime path can do."""
    _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica", *statements, "COMMIT")


# --- migration (T-MIG-1 … T-MIG-3, T-CAT-3) ---------------------------------------------------------------------------

def test_round_trip_and_catalog(scratch, previous):
    """T-MIG-1: 0013 → 0014 → 0013 → 0014 as a login that is not a superuser: the same catalog and function bodies each
    way; only ``calls``, the resolver's policy on it and four functions change."""
    before, code = schema(scratch.db_admin), bodies(scratch)
    ok(run_alembic(previous, "upgrade", HEAD))
    after, changed = schema(scratch.db_admin), bodies(scratch)
    assert violations(scratch.db_admin) == []
    assert set(code) == set(changed) and {name for name in code if changed[name] != code[name]} == EDITED
    for kind in ("triggers", "routines", "indexes"):
        assert after[kind] == before[kind], kind
    assert {(r[0], r[1]) for r in after["policies"] if r not in before["policies"]} == {("calls", "calls_resolver_read")}
    assert {r[1] for r in after["columns"] if r not in before["columns"]} == {*BINDING_COLUMNS, "vapi_call_id"}
    assert len(after["constraints"]) == len(before["constraints"]) + len(BINDING_CONSTRAINTS)
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and bodies(scratch) == code and violations(scratch.db_admin) == []
    ok(run_alembic(previous, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after and bodies(scratch) == changed


def test_a_forced_failure_at_each_step_changes_nothing(scratch, previous):
    """T-MIG-2, both directions; the hook is ignored outside ``local``."""
    before, code = schema(scratch.db_admin), bodies(scratch)
    for step in ("columns", "functions", "policy"):
        result = run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == before and bodies(scratch) == code, step
    ok(run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="production", CARVIS_TEST_FAIL_AT="columns"))
    after, code = schema(scratch.db_admin), bodies(scratch)
    for step in ("downgrade_functions", "downgrade_columns"):
        result = run_alembic(previous, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == after and bodies(scratch) == code, step


def test_a_bound_call_stops_both_directions(scratch, previous):
    """T-MIG-3: before 0014 no code can bind, so a bound call is not understood; after it, its binding would be lost. The
    row is found although row security is forced. A waiting call stops neither."""
    call = "INSERT INTO carvis.calls (id, workspace_id, conversation_id, generation, status, vapi_call_id, ended_at, " \
           "end_reason{0}) SELECT gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 1, '{1}', {2}, e, " \
           "CASE WHEN e IS NOT NULL THEN 'app' END{3} FROM (SELECT CASE '{1}' WHEN 'ended' THEN now() END AS e) x"
    for status, value in (("ended", "'vapi-1'"), ("bound", "NULL"), ("active", "NULL")):
        forced(scratch, call.format("", status, value, ""))
        before = schema(scratch.db_admin)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0 and "A call is already bound" in result.stderr, status
        assert schema(scratch.db_admin) == before
        forced(scratch, "DELETE FROM carvis.calls")
    ok(run_alembic(previous, "upgrade", HEAD))
    forced(scratch, call.format(", bound_at", "ended", "'vapi-1'", ", now()"))
    before = schema(scratch.db_admin)
    result = run_alembic(previous, "downgrade", PREVIOUS)
    assert result.returncode != 0 and "A call has been bound" in result.stderr
    assert schema(scratch.db_admin) == before
    forced(scratch, "DELETE FROM carvis.calls", call.format("", "created", "NULL", ""))
    ok(run_alembic(previous, "downgrade", PREVIOUS))


def test_every_drift_of_the_binding_is_reported(scratch, head):
    """T-CAT-3: each column, constraint, grant and the resolver's hour."""
    cases = [([], [])]
    for name, definition in BINDING_CONSTRAINTS.items():
        drop, found = f"ALTER TABLE carvis.calls DROP CONSTRAINT {name}", [f"binding_constraint:{name}"]
        cases += [([drop], found), ([drop, f"ALTER TABLE carvis.calls ADD CONSTRAINT {name} CHECK (true)"], found),
                  ([drop, f"ALTER TABLE carvis.calls ADD CONSTRAINT {name} {definition} NOT VALID"], found),
                  ([drop, f"ALTER TABLE carvis.calls ADD CONSTRAINT {name} {definition}"], [])]
    grants = ["table_privileges:carvis_app:calls"]
    policy = "ALTER POLICY calls_resolver_read ON carvis.calls USING (status IN ('bound', 'active') AND " \
             "vapi_call_id IS NOT NULL{})"
    cases += [
        (["GRANT UPDATE (live_until) ON carvis.calls TO carvis_app"], grants),
        (["GRANT INSERT (bound_at) ON carvis.calls TO carvis_app"], grants),
        (["REVOKE UPDATE (vapi_call_id) ON carvis.calls FROM carvis_app"], grants),
        ([policy.format("")], ["policy:calls:calls_resolver_read"]),
        ([policy.format(" AND bound_at > clock_timestamp() - interval '2 hours'")], ["policy:calls:calls_resolver_read"]),
        (["ALTER TABLE carvis.calls DROP COLUMN live_until CASCADE"],
         ["binding_column_missing:live_until", "binding_constraint:calls_binding_shape"])]
    drifts(scratch, cases)


# --- the database's own rules (T-BIND-2, T-CUR-1) ---------------------------------------------------------------------

HASH = nonce_digest("nonce")
BIND = f"UPDATE carvis.calls SET status = 'bound', vapi_call_id = 'vapi-1', bind_nonce_hash = NULL{{}} WHERE id = '{{}}'"
CONFIRM = "UPDATE carvis.calls SET status = 'active' WHERE id = '{}'"


def waiting(scratch, p, who="a", workspace=None) -> dict:
    """``who``'s conversation with a call that waits for the nonce ``nonce``."""
    c = chain(scratch, p, who, workspace)
    c["call"] = str(app(scratch, p, who, "INSERT INTO carvis.calls (conversation_id, bind_nonce_hash) VALUES "
                                         f"('{c['conversation']}', '{HASH}') RETURNING id")[0][0])
    return c


def bound(scratch, p, who="a", active=True, workspace=None) -> dict:
    c = waiting(scratch, p, who, workspace)
    app(scratch, p, who, [BIND.format("", c["call"])] + ([CONFIRM.format(c["call"])] if active else []), fetch=False)
    return c


def moved(scratch, call, seconds):
    """``seconds`` pass for this call."""
    forced(scratch, "UPDATE carvis.calls SET " + ", ".join(
        f"{c} = {c} - interval '{seconds} seconds'" for c in ("bind_expires_at", "bound_at", "live_until"))
        + f" WHERE id = '{call}'")


def stored(scratch, call) -> tuple:
    return admin(scratch, "SELECT status, vapi_call_id, bind_nonce_hash, bound_at IS NOT NULL, live_until > now(), "
                          f"end_reason FROM carvis.calls WHERE id = '{call}'")[0]


def test_the_database_sets_the_times(scratch, head, login, people):
    """A caller supplies the hash alone. The nonce lives 60 s, the lease 60 s and never past the hour."""
    c = waiting(scratch, people)
    seconds = "SELECT extract(epoch FROM {} - clock_timestamp())::float FROM carvis.calls WHERE id = '" + c["call"] + "'"
    assert 50 < admin(scratch, seconds.format("bind_expires_at"))[0][0] <= 60
    app(scratch, people, "a", [BIND.format("", c["call"]), CONFIRM.format(c["call"])], fetch=False)
    assert 50 < admin(scratch, seconds.format("live_until"))[0][0] <= 60
    moved(scratch, c["call"], 3580)
    app(scratch, people, "a", CONFIRM.format(c["call"]), fetch=False)
    assert 0 < admin(scratch, seconds.format("live_until"))[0][0] <= 20
    moved(scratch, c["call"], 20)
    with pytest.raises(psycopg.Error) as exc:
        app(scratch, people, "a", CONFIRM.format(c["call"]), fetch=False)
    assert refused(exc) == ("55000", "calls_bind_once")
    with pytest.raises(psycopg.errors.CheckViolation):
        app(scratch, people, "a", "INSERT INTO carvis.calls (conversation_id, bind_nonce_hash) VALUES "
                                  f"('{c['conversation']}', 'nonce') RETURNING id")


def test_the_guard_refuses_every_other_change(scratch, head, login, people):
    """T-BIND-2, T-BIND-3: as the superuser, so that only the trigger can refuse."""
    def attempt(statement, who="a"):
        with psycopg.connect(scratch.db_admin) as conn:
            for name, value in (ctx(people, who) if who else {}).items():
                conn.execute("SELECT set_config(%s, %s, true)", (name, value))
            with pytest.raises(psycopg.Error) as exc:
                conn.execute(statement)
            conn.rollback()
        return refused(exc)

    once, owner = ("55000", "calls_bind_once"), ("42501", "calls_owner_only")
    c = waiting(scratch, people, "a", people["ws"])
    bind = BIND.format("", c["call"])
    assert [attempt(bind, who) for who in ("c", "b", None)] == [owner] * 3  # a co-member, a stranger, nobody
    changes = [BIND.format(f", {extra}", c["call"]) for extra in (
        "bound_at = now()", "live_until = now()", "bind_expires_at = now() + interval '1 day'", "generation = 9",
        "created_at = now() - interval '1 day'")]
    changes += [bind.replace(", bind_nonce_hash = NULL", ""), bind.replace(", vapi_call_id = 'vapi-1'", ""),
                bind.replace("'bound'", "'active'"), CONFIRM.format(c["call"])]
    assert {attempt(s) for s in changes} == {once}
    assert attempt(f"UPDATE carvis.calls SET vapi_call_id = 'vapi-1' WHERE id = '{c['call']}'")[0] == "55000"
    unhashed = add_call(scratch, people, "b", chain(scratch, people, "b")["conversation"])
    assert attempt(BIND.format("", unhashed), "b") == once
    moved(scratch, c["call"], 61)
    assert attempt(bind) == once
    c = bound(scratch, people, active=False)
    for status in ("bound", "active"):
        assert {attempt(s) for s in (
            BIND.format("", c["call"]).replace("vapi-1", "vapi-2"),
            f"UPDATE carvis.calls SET status = 'active', vapi_call_id = 'vapi-2' WHERE id = '{c['call']}'",
            f"UPDATE carvis.calls SET status = 'active', vapi_call_id = NULL WHERE id = '{c['call']}'",
            f"UPDATE carvis.calls SET status = 'active', bound_at = now() WHERE id = '{c['call']}'",
            f"UPDATE carvis.calls SET status = 'active', live_until = now() + interval '1 day' WHERE id = '{c['call']}'",
        )} == {once}, status
        assert attempt(f"UPDATE carvis.calls SET status = 'created' WHERE id = '{c['call']}'")[0] == "55000"
        app(scratch, people, "a", CONFIRM.format(c["call"]), fetch=False)
    forced(scratch, f"UPDATE carvis.conversations SET ended_at = now(), end_reason = 'user' WHERE id = '{c['conversation']}'")
    assert attempt(CONFIRM.format(c["call"])) == ("55000", "calls_conversation_open")


def test_an_end_removes_the_nonce_and_keeps_the_binding(scratch, head, login, people):
    """F3: the Vapi ID stays with its row for ever; a nonce never outlives its call."""
    first, second = waiting(scratch, people), bound(scratch, people, "b")
    for c, who in ((first, "a"), (second, "b")):
        add_call(scratch, people, who, c["conversation"])  # supersedes
    assert stored(scratch, first["call"]) == ("ended", None, None, False, None, "superseded")
    assert stored(scratch, second["call"])[:4] == ("ended", "vapi-1", None, True)
    with pytest.raises(psycopg.Error) as exc:
        app(scratch, people, "b", CONFIRM.format(second["call"]), fetch=False)
    assert refused(exc)[0] == "55000"


CALLS = {"created": True, "bound": False, "active": True, "active, lease over": False, "ended": False}


@pytest.mark.parametrize("call", CALLS)
def test_one_meaning_of_current_call(scratch, head, login, people, call):
    """T-CUR-1: every combination of the call, its conversation and its vehicle. ``CAPTURE``, ``REPLAY``, ``update_state``
    and the two admit triggers agree on each."""
    c = waiting(scratch, people) if call == "created" else bound(scratch, people, active=call != "bound")
    add = {"created": True, "active": True}.get(call)
    if not add:  # an earlier event for REPLAY, from when the call was current
        forced(scratch, "INSERT INTO carvis.webhook_events (workspace_id, call_id, event_key, response) SELECT workspace_id, "
                        f"id, 'event-1', '{{\"status\": \"ok\"}}' FROM carvis.calls WHERE id = '{c['call']}'")
    else:
        add_event(scratch, people, "a", c["call"])
    got = capture(login, people, "a", c["call"])
    if got is None:  # the store never gives a capture for it, so one from before
        state = f"UPDATE carvis.calls SET status = 'active', live_until = now() + interval '1 minute' WHERE id = '{c['call']}'"
        kept = admin(scratch, f"SELECT status, live_until FROM carvis.calls WHERE id = '{c['call']}'")[0]
        forced(scratch, state)
        got = capture(login, people, "a", c["call"])
        forced(scratch, f"UPDATE carvis.calls SET status = '{kept[0]}', live_until = "
                        + (f"'{kept[1]}'" if kept[1] else "NULL") + f" WHERE id = '{c['call']}'")
    if call == "active, lease over":
        moved(scratch, c["call"], 61)
    if call == "ended":
        forced(scratch, f"UPDATE carvis.calls SET status = 'ended', ended_at = now(), end_reason = 'app' WHERE id = '{c['call']}'")
    parts = {"conversation": (f"UPDATE carvis.conversations SET ended_at = {{0}}, end_reason = CASE WHEN {{0}} IS NULL THEN NULL ELSE 'user' END, "
                              f"work_component = NULL WHERE id = '{c['conversation']}'",
                              ("NULL::timestamptz", "now()")),
             "archived": (f"UPDATE carvis.vehicles SET archived_at = {{}} WHERE id = '{c['vehicle']}'", ("NULL", "now()")),
             "version": (f"UPDATE carvis.vehicles SET version = {{}} WHERE id = '{c['vehicle']}'", ("1", "2"))}
    params = release_params(people, "a", c["call"], "new")

    def admitted(statement) -> bool:
        with tenant_connection(scratch, people, "a") as conn:
            try:
                conn.execute(driver(statement), params)
                return True
            except psycopg.Error as exc:
                assert exc.sqlstate == "55000"
                return False
            finally:
                conn.rollback()

    for combination in itertools.product((0, 1), repeat=3):
        forced(scratch, *(statement.format(values[on]) for (statement, values), on in zip(parts.values(), combination)))
        expected = CALLS[call] and not any(combination)
        with tenant_connection(scratch, people, "a") as conn:
            replay = conn.execute(driver(cs.REPLAY), {**params, "event_key": "event-1"}).fetchone()
        updated = run_store(login, lambda store: store.update_state(
            principal(people, "a"), got, work_component="wheel"))
        seen = {"capture": capture(login, people, "a", c["call"]) is not None, "replay": replay is not None,
                "state": updated, "turn": admitted(cs.INSERT_TURN), "event": admitted(cs.INSERT_EVENT)}
        assert seen == dict.fromkeys(seen, expected), combination


def test_the_resolver_finds_a_bound_call_for_an_hour(scratch, head, login, people):
    """The hour after the bind, whatever the lease says: a bound call must be found by its end event."""
    c = bound(scratch, people, active=False)

    def found():
        return len(as_role(scratch.db_admin, "carvis_app", ["SELECT * FROM carvis.resolve_call('vapi-1')"], {}, fetch=True))

    assert found() == 1
    app(scratch, people, "a", CONFIRM.format(c["call"]), fetch=False)
    moved(scratch, c["call"], 3590)
    assert found() == 1
    moved(scratch, c["call"], 20)
    assert found() == 0


# --- Vapi's record (T-F2-1, T-F2-2) -----------------------------------------------------------------------------------

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
CALL = "01900000-0000-7000-8000-000000000001"


def vapi_record(call=CALL, nonce="nonce", vapi_id="vapi-1", **change) -> dict:
    record = {"id": vapi_id, "orgId": "org", "type": "webCall", "status": "in-progress", "assistantId": ASSISTANT,
              "createdAt": datetime.now(timezone.utc).isoformat(),
              "assistantOverrides": {"variableValues": {"carvis_call_id": call, "bind_nonce": nonce}}, **change}
    return {name: value for name, value in record.items() if value is not ...}


def classified(record, nonce_hash=HASH) -> str:
    return classify(record, vapi_call_id="vapi-1", assistant_id=ASSISTANT, call_id=CALL, nonce_hash=nonce_hash, now=NOW)


def at(seconds=0) -> str:
    return (NOW + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def test_the_accepted_record():
    """T-F2-1: the one shape, at each live status, at both profiles."""
    for status in ("queued", "ringing", "in-progress"):
        for change in ({}, {"startedAt": at(), "costs": [], "monitor": {}}):
            record = vapi_record(status=status, createdAt=at(-119), **change)
            assert classified(record) == classified(record, None) == LIVE
    assert classified(vapi_record(status="ended", createdAt=at())) == ENDED
    old = vapi_record(createdAt=at(-3500), nonce="used")  # a call that is bound already: neither age nor nonce is asked
    assert classified(old, None) == LIVE and classified(old) == UNCLEAR


OURS = {"carvis_call_id": CALL, "bind_nonce": "nonce"}


@pytest.mark.parametrize("change", [
    {"id": "vapi-2"}, {"id": ...}, {"assistantId": "other"}, {"assistantId": ...}, {"assistant": {"model": {}}},
    {"squadId": "s"}, {"workflowId": "w"}, {"phoneNumberId": "p"}, {"customer": {}}, {"anythingNew": None},
    {"status": ...}, {"status": "scheduled"}, {"status": "forwarding"}, {"status": None},
    {"assistantOverrides": ...}, {"assistantOverrides": {}}, {"assistantOverrides": []},
    *({"assistantOverrides": {"variableValues": OURS, name: value}} for name, value in (
        ("model", {}), ("voice", {}), ("tools", []), ("server", {}), ("firstMessage", "x"), ("anythingNew", None))),
    *({"assistantOverrides": {"variableValues": value}} for value in (
        None, [], {}, {"carvis_call_id": CALL}, {"bind_nonce": "nonce"}, {**OURS, "extra": "x"},
        {**OURS, "carvis_call_id": CALL.upper().replace("1", "2")})),
])
def test_every_other_record_is_unclear(change):
    """T-F2-2: one deviation at a time, also for a call that is already bound and also when it says that it has ended."""
    record = vapi_record(**{"createdAt": at(), **change})
    assert classified(record) == classified(record, None) == UNCLEAR
    if "status" not in change:
        assert classified({**record, "status": "ended"}) == UNCLEAR


@pytest.mark.parametrize("change", [
    {"nonce": "other"}, {"nonce": None}, {"nonce": ["nonce"]}, {"nonce": "\ud800"}, {"createdAt": at(-121)},
    {"createdAt": at(121)}, {"createdAt": ...}, {"createdAt": None}, {"createdAt": 1}, {"createdAt": "soon"},
    {"createdAt": "2026-12-13T12:00:00"}])
def test_a_first_bind_needs_the_nonce_and_a_new_call(change):
    """T-F2-2."""
    record = vapi_record(**{"createdAt": at(), **change})
    assert classified(record) == UNCLEAR and classified(record, None) == LIVE
    for other in (None, [], "x", 1):
        assert classified(other) == UNCLEAR


def checked(handler) -> str:
    async def main():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await VapiClient(http, KEY, ASSISTANT).check("vapi-1", CALL, HASH)
    return asyncio.run(main())


def test_the_request_is_one_get_with_the_key():
    seen = []

    def handler(request):
        seen.append((request.method, str(request.url), request.headers["authorization"], request.content))
        return httpx.Response(200, json=vapi_record())

    assert checked(handler) == LIVE
    assert seen == [("GET", "https://api.vapi.ai/call/vapi-1", f"Bearer {KEY}", b"")]


GOOD = json.dumps(vapi_record()).encode()


@pytest.mark.parametrize("response", [
    *(lambda s=s: httpx.Response(s, content=GOOD) for s in (201, 204, 400, 401, 403, 404, 429, 500, 503)),
    lambda: httpx.Response(302, headers={"location": "https://api.vapi.ai/call/other"}, content=GOOD),
    lambda: httpx.Response(200, content=b"{"), lambda: httpx.Response(200, content=b"\xff"),
    lambda: httpx.Response(200, content=b"[" * 100_000), lambda: httpx.Response(200, content=b""),
    lambda: httpx.Response(200, content=GOOD + b" " * vapi.MAX_RESPONSE_BYTES),
    lambda: httpx.Response(200, content=gzip.compress(GOOD + b" " * vapi.MAX_RESPONSE_BYTES),
                           headers={"content-encoding": "gzip"}),
    lambda: httpx.Response(200, content=gzip.compress(GOOD), headers={"content-encoding": "gzip"}),
    lambda: (_ for _ in ()).throw(httpx.ConnectError("no")), lambda: (_ for _ in ()).throw(httpx.ReadTimeout("slow"))])
def test_every_failure_of_the_provider_is_unclear(response, caplog):
    """T-F2-2, I-18. A redirect is not followed. Nothing of the answer, the key or the ID is logged."""
    requests = []

    def handler(request):
        requests.append(request)
        return response()

    with caplog.at_level(logging.DEBUG):
        assert checked(handler) == UNCLEAR
    assert len(requests) == 1
    messages = " ".join(str(r.__dict__) for r in caplog.records)
    assert "vapi_call_unreadable" in messages
    assert not any(marker in messages for marker in (KEY, "vapi-1", CALL, "nonce"))


def test_a_compressed_answer_is_never_expanded():
    """A few kilobytes that would become 16 MB are refused without the memory for them."""
    small = gzip.compress(GOOD + b" " * 16_000_000)

    def handler(request):
        return httpx.Response(200, stream=httpx.ByteStream(small), headers={"content-encoding": "gzip"})

    tracemalloc.start()
    try:
        assert checked(handler) == UNCLEAR
        assert tracemalloc.get_traced_memory()[1] < 2_000_000
    finally:
        tracemalloc.stop()


def test_a_slow_provider_ends_at_the_deadline(monkeypatch):
    """The wait for a free slot counts too."""
    monkeypatch.setattr(vapi, "DEADLINE", 0.2)
    monkeypatch.setattr(vapi, "MAX_CONCURRENT", 1)

    async def slow(request):
        await asyncio.sleep(5)

    async def main():
        async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as http:
            client = VapiClient(http, KEY, ASSISTANT)
            async with asyncio.timeout(1):
                return await asyncio.gather(*(client.check("vapi-1", CALL, HASH) for _ in range(3)))
    assert asyncio.run(main()) == [UNCLEAR] * 3


def test_a_client_for_the_live_service_cannot_be_built_in_a_test():
    """T-SET-1: the automatic fixture of ``conftest.py``."""
    with pytest.raises(pytest.fail.Exception, match="could reach the live service"):
        VapiClient(httpx.AsyncClient(), KEY, ASSISTANT)


# --- settings (T-SET-1) -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("environment", ["local", "staging", "production", None])
def test_no_server_starts_with_version_2(monkeypatch, environment):
    """I-34: in every environment, with everything else set, only ``legacy`` or nothing is accepted."""
    values = {"CARVIS_ENV": environment, "VAPI_WEBHOOK_SECRET": "s" * 40, "CARVIS_DEFAULT_SHOP_ID": "shop",
              "CARVIS_OPERATOR_SECRET": "o" * 40, "CARVIS_DATABASE_URL": "postgresql://u:p@db.example/x?sslmode=verify-full",
              "QDRANT_URL": "https://q.example", "QDRANT_API_KEY": "k", "CARVIS_V2_COLLECTION": "c",
              "VAPI_PRIVATE_KEY": "k", "VAPI_ASSISTANT_ID": "a"}
    for name, value in values.items():
        monkeypatch.delenv(name, raising=False) if value is None else monkeypatch.setenv(name, value)
    for value in ("v2", "V2", "2", "Legacy", "legacy,v2"):
        monkeypatch.setenv("CARVIS_VAPI_INGRESS", value)
        with pytest.raises(IngressConfigurationError):
            load_settings()
    for value in ("legacy", " legacy ", "", None):
        monkeypatch.delenv("CARVIS_VAPI_INGRESS") if value is None else monkeypatch.setenv("CARVIS_VAPI_INGRESS", value)
        try:
            load_settings()
        except IngressConfigurationError:
            pytest.fail(f"refused {value!r}")
        except Exception:  # noqa: BLE001 - another setting; not what this test is about
            pass


def test_legacy_mode_starts_and_binds_nothing(scratch, head, login, people):
    """T-SET-1: 503 for an owned, a foreign and an unknown ID, and nothing is written. An end still works."""
    c = waiting(scratch, people)

    async def scenario(client, runtime, engine):
        assert runtime.vapi is None
        starts = [await client.post(f"/v1/conversations/{i}/calls", headers=headers("a"))
                  for i in (c["conversation"], str(uuid.uuid4()))]
        binds = [await client.post(f"/v1/calls/{i}/bind", headers=headers("a"), json={
            "vapi_call_id": "vapi-1", "bind_nonce": "n" * 43}) for i in (c["call"], str(uuid.uuid4()))]
        return starts + binds, await client.post(f"/v1/calls/{c['call']}/end", headers=headers("a"))

    refusals, ended = run(login, scenario)
    assert {error(r) for r in refusals} == {(503, "service_unavailable", True)}
    assert ended.status_code == 204 and stored(scratch, c["call"])[0] == "ended"
    assert admin(scratch, "SELECT count(*) FROM carvis.calls") == [(2,)]


# --- the routes -------------------------------------------------------------------------------------------------------

def error(response) -> tuple[int, str, bool]:
    body = response.json()["error"]
    return response.status_code, body["code"], body["retryable"]


STALE, UNVERIFIED = (409, "stale_generation", False), (403, "bind_unverified", True)
CONFLICT, MISSING = (409, "bind_conflict", False), (404, "not_found", False)


class Provider:
    """Vapi in memory. ``before[n]`` runs while the nth request (from 1) is being answered."""

    def __init__(self):
        self.records: dict[str, dict] = {}
        self.before: dict[int, object] = {}
        self.requests = 0

    def started(self, call: dict, vapi_id="vapi-1", **change) -> str:
        """What the app does with a start's answer."""
        variables = call["vapi_variables"]
        self.records[vapi_id] = vapi_record(variables["carvis_call_id"], variables["bind_nonce"], vapi_id, **change)
        return vapi_id

    async def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        answer = self.records.get(request.url.path.rsplit("/", 1)[1])
        response = httpx.Response(404) if answer is None else httpx.Response(200, json=answer)
        if action := self.before.get(self.requests):
            await asyncio.to_thread(action)
        return response


class Phone:
    def __init__(self, client, provider, who="a"):
        self.client, self.provider, self.who = client, provider, who

    async def post(self, path, who=None, **json_):
        return await self.client.post(path, headers=headers(who or self.who), **({"json": json_} if json_ else {}))

    async def start(self, conversation, who=None):
        return await self.post(f"/v1/conversations/{conversation}/calls", who)

    async def dial(self, conversation, vapi_id="vapi-1", **change) -> dict:
        """Start a call here and at Vapi."""
        response = await self.start(conversation)
        assert response.status_code == 201, response.text
        self.provider.started(response.json(), vapi_id, **change)
        return response.json()

    async def bind(self, call, vapi_id="vapi-1", who=None, **change):
        return await self.post(f"/v1/calls/{call['call_id']}/bind", who, **{
            "vapi_call_id": vapi_id, "bind_nonce": call["bind_nonce"], **change})


def calling(login, scenario, who="a", **options):
    """Run ``scenario(phone, provider)`` with the version 2 ingress, as only a test can."""
    provider = Provider()

    async def steps(client, runtime, engine):
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider.handler)) as http:
            runtime.vapi = VapiClient(http, KEY, ASSISTANT)
            phone = Phone(client, provider, who)
            phone.runtime = runtime
            return await scenario(phone, provider)
    return run(login, steps, **options)


def events(scratch) -> list:
    return admin(scratch, "SELECT action, workspace_id::text, actor_user_id::text, target_id::text, row_count "
                          "FROM carvis.audit_events")


def test_a_call_is_started_bound_and_ended(scratch, head, login, people):
    """The way that works, and what is stored at each step. The nonce is stored only as a hash (T-BIND-4)."""
    c = chain(scratch, people)

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"])
        first = stored(scratch, call["call_id"])
        response = await phone.bind(call)
        bound_ = stored(scratch, call["call_id"])
        ends = [await phone.post(f"/v1/calls/{call['call_id']}/end") for _ in range(2)]
        return call, first, response, bound_, ends, provider.requests

    call, first, response, bound_, ends, requests = calling(login, scenario)
    assert set(call) == {"call_id", "generation", "bind_nonce", "bind_expires_at", "vapi_variables"}
    assert call["generation"] == 2 and len(call["bind_nonce"]) == 43 and call["bind_expires_at"].endswith("Z")
    assert call["vapi_variables"] == {"carvis_call_id": call["call_id"], "bind_nonce": call["bind_nonce"]}
    assert first == ("created", None, nonce_digest(call["bind_nonce"]), False, None, None)
    assert (response.status_code, response.json()) == (200, {"status": "bound"})
    assert response.headers["cache-control"] == "no-store"
    assert bound_ == ("active", "vapi-1", None, True, True, None) and requests == 2
    assert [r.status_code for r in ends] == [204, 204]
    assert stored(scratch, call["call_id"])[0] == "ended" and stored(scratch, call["call_id"])[5] == "app"
    assert stored(scratch, c["call"])[5] == "superseded" and events(scratch) == []


def test_start_refuses_what_is_not_an_open_conversation_of_the_caller(scratch, head, login, people):
    """Unknown, malformed, another tenant's and a co-member's: one 404. Ended, archived, edited: 409. Nothing is left."""
    mine = chain(scratch, people, workspace=people["ws"])
    patch(scratch, people, "a", mine["vehicle"])
    ended = chain(scratch, people, "b")
    archive(scratch, people, "b", ended["vehicle"])

    async def scenario(phone, provider):
        ids = (str(uuid.uuid4()), "x", ended["conversation"], mine["conversation"])
        missing = [await phone.start(i, "c") for i in ids]
        return missing, await phone.start(mine["conversation"]), await phone.start(ended["conversation"], "b")

    missing, stale, over = calling(login, scenario)
    assert {without_request_id(r) for r in missing} == {without_request_id(missing[0])} and error(missing[0]) == MISSING
    assert error(stale) == (409, "snapshot_stale", False) and error(over) == (409, "conversation_ended", False)
    assert admin(scratch, "SELECT count(*) FROM carvis.calls") == [(2,)]


def test_a_second_start_supersedes_the_first_nonce(scratch, head, login, people):
    """R-5: also two at once. An ``Idempotency-Key`` is ignored, because the nonce cannot be given out again."""
    c = chain(scratch, people)

    async def scenario(phone, provider):
        pair = [r.json() for r in await asyncio.gather(*(phone.client.post(
            f"/v1/conversations/{c['conversation']}/calls", headers={**headers("a"), "Idempotency-Key": "k"})
            for _ in range(2)))]
        old, new = sorted(pair, key=lambda call: call["generation"])
        provider.started(old, "vapi-old"), provider.started(new, "vapi-new")
        return old, new, await phone.bind(old, "vapi-old"), await phone.bind(new, "vapi-new")

    old, new, first, second = calling(login, scenario)
    assert old["bind_nonce"] != new["bind_nonce"] and (old["generation"], new["generation"]) == (2, 3)
    assert error(first) == STALE and second.status_code == 200
    assert admin(scratch, "SELECT count(*) FROM carvis.idempotency_keys") == [(0,)]


def test_only_the_owner_binds(scratch, head, login, people):
    """T-BIND-1 (I-15): a co-member, another tenant, an unknown and a malformed ID: one 404, and Vapi is not asked."""
    c = chain(scratch, people, "a", people["ws"])

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"])
        out = [await phone.bind(call, who=who) for who in "cb"]
        out += [await phone.bind({**call, "call_id": i}) for i in (str(uuid.uuid4()), "x")]
        ends = [await phone.post(f"/v1/calls/{call['call_id']}/end", who) for who in "cb"]
        return call, out + ends, provider.requests

    call, responses, requests = calling(login, scenario)
    assert {without_request_id(r) for r in responses} == {without_request_id(responses[0])}
    assert error(responses[0]) == MISSING and requests == 0
    assert stored(scratch, call["call_id"])[0] == "created" and events(scratch) == []


def test_the_body_is_two_strings_and_nothing_else(scratch, head, login, people):
    c = chain(scratch, people)

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"])
        bad = [{"vapi_call_id": v} for v in ("", "a/b", "a b", "v" * 129, "é", "../x", "vapi-1\n", 1, None)]
        bad += [{"bind_nonce": v} for v in ("", "n" * 42, "n" * 44, "n" * 42 + "=", 1, None)]
        bad += [{"generation": 1}, {"user_id": people["b"]}]
        phone.runtime.bind_limit.limit = phone.runtime.bind_total.limit = 1000
        return [await phone.bind(call, **body) for body in bad], provider.requests

    responses, requests = calling(login, scenario)
    assert {error(r) for r in responses} == {(422, "validation_failed", False)} and requests == 0


def test_a_wrong_expired_or_used_nonce_is_unverified(scratch, head, login, people):
    """T-BIND-1 (I-15): 403 without asking Vapi; a nonce of another call; a call that has none."""
    c, other = chain(scratch, people), chain(scratch, people, "b")

    async def scenario(phone, provider):
        unhashed = await phone.bind({"call_id": c["call"], "bind_nonce": "n" * 43})
        call, foreign = await phone.dial(c["conversation"]), (await phone.start(other["conversation"], "b")).json()
        wrong = [await phone.bind(call, bind_nonce=nonce) for nonce in ("n" * 43, foreign["bind_nonce"])]
        await asyncio.to_thread(moved, scratch, call["call_id"], 61)
        return [unhashed, *wrong, await phone.bind(call)], provider.requests

    responses, requests = calling(login, scenario)
    assert {error(r) for r in responses} == {UNVERIFIED} and requests == 0 and events(scratch) == []


def test_a_nonce_that_expires_while_vapi_is_asked(scratch, head, login, people):
    """T-BIND-1: the statement itself compares the time again."""
    c = chain(scratch, people)

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"])
        provider.before[1] = lambda: moved(scratch, call["call_id"], 61)
        return call, await phone.bind(call)

    call, response = calling(login, scenario)
    assert error(response) == UNVERIFIED and stored(scratch, call["call_id"])[0] == "created"


CHANGES = {
    "end": lambda s, p, c: app(s, p, "a", "UPDATE carvis.calls SET status = 'ended', end_reason = 'app' "
                                          f"WHERE id = '{c['call']}'", fetch=False),
    "supersede": lambda s, p, c: add_call(s, p, "a", c["conversation"]),
    "switch": lambda s, p, c: add_conversation(s, p, "a", add_snapshot(s, p, "a", add_vehicle(s, p, "a"))),
    "archive": lambda s, p, c: archive(s, p, "a", c["vehicle"]),
    "edit": lambda s, p, c: patch(s, p, "a", c["vehicle"])}


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("when", ["before", "during the first check", "during the second check"])
def test_a_call_that_is_over_is_never_bound(scratch, head, login, people, change, when):
    """T-BIND-1, T-RACE-1, T-RACE-3 (I-20; R-2, R-20, R-22): 409, never 200, and no event. Vapi still says "live"."""
    c = chain(scratch, people)

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"])
        apply = lambda: CHANGES[change](scratch, people, {**c, "call": call["call_id"]})  # noqa: E731
        if when == "before":
            await asyncio.to_thread(apply)
        else:
            provider.before[1 if "first" in when else 2] = apply
        return call, await phone.bind(call), provider.requests

    call, response, requests = calling(login, scenario)
    assert error(response) == STALE
    assert requests == {"before": 0, "during the first check": 1, "during the second check": 2}[when]
    expected = {"edit": "created" if requests < 2 else "bound"}.get(change, "ended")
    assert stored(scratch, call["call_id"])[0] == expected and events(scratch) == []


@pytest.mark.parametrize("change", CHANGES)
def test_the_bind_waits_for_a_change_and_the_change_for_a_bind(scratch, head, login, people, change):
    """T-RACE-1 (R-1, R-2, R-20), on two connections: the bind statement finds nothing after the change has committed; the
    change ends or outdates a call that was bound first."""
    def statements(conn, c):
        params = {"call": c["call"], "u": people["a"], "ws": [uuid.UUID(people["wa"])], "vapi_call_id": "vapi-1",
                  "nonce_hash": HASH, "vehicle": c["vehicle"], "wsid": people["wa"], "conversation": c["conversation"]}
        conn.execute(driver(cs.LOCK_VEHICLE), params)
        conn.execute(driver(cs.LOCK_CONVERSATION), params)
        return conn.execute(driver(cs.BIND_CALL), params).fetchone()

    from tests.test_b4_migration import in_thread, joined

    c = waiting(scratch, people)
    with tenant_connection(scratch, people, "a") as conn:  # the bind first
        assert statements(conn, c) is not None
        thread, result = in_thread(lambda: CHANGES[change](scratch, people, c))
        wait_until_blocked(scratch)
        conn.commit()
    joined(thread, result)
    assert stored(scratch, c["call"])[0] == ("bound" if change == "edit" else "ended")

    c = waiting(scratch, people)
    sql = {"end": f"UPDATE carvis.calls SET status = 'ended', end_reason = 'app' WHERE id = '{c['call']}'",
           "supersede": f"INSERT INTO carvis.calls (conversation_id) VALUES ('{c['conversation']}')",
           "switch": "INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES "
                     f"('{add_snapshot(scratch, people, 'a', add_vehicle(scratch, people, 'a'))}')",
           "archive": f"UPDATE carvis.vehicles SET archived_at = now() WHERE id = '{c['vehicle']}'",
           "edit": f"UPDATE carvis.vehicles SET make = 'Changed' WHERE id = '{c['vehicle']}'"}[change]
    with tenant_connection(scratch, people, "a") as first, tenant_connection(scratch, people, "a") as conn:
        first.execute(sql)
        thread, result = in_thread(lambda: statements(conn, c))
        wait_until_blocked(scratch, conn.info.backend_pid)
        first.commit()
        assert joined(thread, result) == {"value": None}


@pytest.mark.parametrize("held", ["edit", "conversation"])
@pytest.mark.parametrize("nth", [1, 2])
def test_both_steps_wait_for_a_change_that_is_not_committed(scratch, head, login, people, nth, held):
    """I-20, R-22: the bind (1) and the confirmation (2) lock the vehicle and then the conversation. An edit that is open
    when Vapi answers is waited for and then counts: never 200 for the vehicle of before."""
    from tests.test_b4_migration import in_thread, joined

    c, threads = chain(scratch, people), []
    sql = {"edit": f"UPDATE carvis.vehicles SET make = 'Changed' WHERE id = '{c['vehicle']}'",
           "conversation": f"SELECT 1 FROM carvis.conversations WHERE id = '{c['conversation']}' FOR UPDATE"}[held]

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"])

        def hold():
            ready = threading.Event()

            def change():
                with tenant_connection(scratch, people, "a") as conn:
                    conn.execute(sql)
                    ready.set()
                    try:
                        wait_until_blocked(scratch, timeout=1.5)
                    finally:
                        conn.commit()
            threads.append(in_thread(change))
            assert ready.wait(5)

        provider.before[nth] = hold
        return call, await phone.bind(call)

    call, response = calling(login, scenario)
    assert joined(*threads[0]) == {"value": None}  # it was waited for
    if held == "edit":
        assert error(response) == STALE
    else:
        assert response.status_code == 200
    expected = "active" if held == "conversation" else "created" if nth == 1 else "bound"
    assert stored(scratch, call["call_id"])[0] == expected


def test_one_vapi_call_belongs_to_one_row(scratch, head, login, people):
    """T-BIND-3 (I-17, I-43): a second row for the same Vapi call, and a second Vapi call for a bound row: 409 and one
    stored event each. The first binding is untouched."""
    mine, theirs = chain(scratch, people), chain(scratch, people, "b")

    async def scenario(phone, provider):
        first = await phone.dial(mine["conversation"])
        assert (await phone.bind(first)).status_code == 200
        second = (await phone.start(theirs["conversation"], "b")).json()
        provider.started(second)  # Vapi would have to say that the same call is b's: it cannot, but suppose it did
        taken = await phone.bind(second, who="b")
        another = await phone.bind(first, "vapi-2")
        return first, second, taken, another

    first, second, taken, another = calling(login, scenario)
    assert error(taken) == error(another) == CONFLICT
    assert sorted(events(scratch)) == sorted([
        ("call_bind_conflict", people["wb"], people["b"], second["call_id"], None),
        ("call_bind_conflict", people["wa"], people["a"], first["call_id"], None)])
    assert {r[0] for r in admin(scratch, "SELECT request_id FROM carvis.audit_events")} == {
        r.json()["error"]["request_id"] for r in (taken, another)}
    assert stored(scratch, first["call_id"])[:2] == ("active", "vapi-1")
    assert stored(scratch, second["call_id"])[:2] == ("created", None)


def test_two_users_bind_one_vapi_call_at_once(scratch, head, login, people):
    """R-3: one 200, one 409, one bound row, one event."""
    a, b = chain(scratch, people), chain(scratch, people, "b")

    async def scenario(phone, provider):
        first = (await phone.start(a["conversation"])).json()
        second = (await phone.start(b["conversation"], "b")).json()
        both = asyncio.Barrier(2)

        async def check(vapi_id, call, nonce_hash=None):
            if nonce_hash is not None:
                await both.wait()
            return LIVE
        phone.runtime.vapi.check = check
        return await asyncio.gather(phone.bind(first), phone.bind(second, who="b"))

    responses = calling(login, scenario, pool_size=4)
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert error(max(responses, key=lambda r: r.status_code)) == CONFLICT and len(events(scratch)) == 1
    assert admin(scratch, "SELECT count(*) FROM carvis.calls WHERE vapi_call_id = 'vapi-1'") == [(1,)]


@pytest.mark.parametrize("nth,state", [(1, "created"), (2, "bound")])
def test_a_stuck_lock_ends_at_the_total_deadline(scratch, head, login, people, monkeypatch, nth, state):
    """503, a consistent row, and the same bind succeeds afterwards."""
    monkeypatch.setattr(calls, "BIND_DEADLINE_SECONDS", 2.0)
    c, held = chain(scratch, people), []

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"])

        def lock():
            held.append(psycopg.connect(scratch.db_admin))
            held[0].execute(f"SELECT 1 FROM carvis.calls WHERE id = '{call['call_id']}' FOR UPDATE")
        provider.before[nth] = lock
        response = await phone.bind(call)
        held[0].close()
        return response, await asyncio.to_thread(stored, scratch, call["call_id"]), await phone.bind(call)

    response, row, again = calling(login, scenario)
    assert error(response) == (503, "service_unavailable", True) and row[0] == state and again.status_code == 200


@pytest.mark.parametrize("state", ["created", "bound", "active"])
def test_a_member_archives_the_vehicle_of_anothers_call(scratch, head, login, people, state):
    """The cascade ends the call in every state and removes the nonce, although the member is not the call's owner."""
    c = (waiting(scratch, people, workspace=people["ws"]) if state == "created"
         else bound(scratch, people, active=state == "active", workspace=people["ws"]))
    archive(scratch, people, "c", c["vehicle"])
    assert stored(scratch, c["call"])[0] == "ended"
    assert admin(scratch, f"SELECT bind_nonce_hash FROM carvis.calls WHERE id = '{c['call']}'") == [(None,)]


def test_a_conflict_that_cannot_be_recorded_is_unavailable(scratch, head, login, people):
    """T-BIND-3: the refusal is not given without its event."""
    c = chain(scratch, people)

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"])
        assert (await phone.bind(call)).status_code == 200
        await asyncio.to_thread(_sql, scratch.db_admin, "REVOKE INSERT (action) ON carvis.audit_events FROM carvis_app")
        return await phone.bind(call, "vapi-2")

    assert calling(login, scenario).status_code == 503
    assert events(scratch) == []


def test_a_repeated_bind_is_confirmed_again(scratch, head, login, people):
    """T-BIND-3, R-4: from ``active``; from ``bound`` after a crash before the second check; two at once; after the nonce
    has expired. From 61 minutes after the bind it is over."""
    c = chain(scratch, people)

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"])
        out = [*await asyncio.gather(*(phone.bind(call) for _ in range(2)))]
        await asyncio.to_thread(forced, scratch, "UPDATE carvis.calls SET status = 'bound', live_until = NULL "
                                                 f"WHERE id = '{call['call_id']}'")
        out.append(await phone.bind(call))
        state = [await asyncio.to_thread(stored, scratch, call["call_id"])]
        await asyncio.to_thread(moved, scratch, call["call_id"], 3500)
        provider.records["vapi-1"]["createdAt"] = "2020-01-01T00:00:00Z"
        out.append(await phone.bind(call))
        state.append(await asyncio.to_thread(stored, scratch, call["call_id"]))
        await asyncio.to_thread(moved, scratch, call["call_id"], 160)
        asked = provider.requests
        return out, state, await phone.bind(call), provider.requests - asked

    responses, state, late, asked = calling(login, scenario, pool_size=4)
    assert [r.status_code for r in responses] == [200] * 4 and state == [("active", "vapi-1", None, True, True, None)] * 2
    assert error(late) == STALE and asked == 0 and events(scratch) == []


def test_a_record_that_does_not_fit_binds_nothing(scratch, head, login, people):
    """I-16, I-18: another row's variables, a changed assistant, another nonce, an old call, no record. It can be tried
    again."""
    c = chain(scratch, people)

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"])
        good, out = provider.records["vapi-1"], []
        for record in (None, {**good, "assistant": {}}, {**good, "status": "ended"},
                       {**good, "assistantOverrides": {"variableValues": {"carvis_call_id": c["call"],
                                                                          "bind_nonce": call["bind_nonce"]}}},
                       {**good, "assistantOverrides": {"variableValues": {"carvis_call_id": call["call_id"],
                                                                          "bind_nonce": "another"}}},
                       {**good, "createdAt": "2026-01-01T00:00:00Z"}):
            provider.records = {"vapi-1": record} if record else {}
            out.append(await phone.bind(call))
            await asyncio.sleep(0.25)  # below the limit per second
        state = await asyncio.to_thread(stored, scratch, call["call_id"])
        provider.records = {"vapi-1": good}
        return out, state, await phone.bind(call)

    responses, state, again = calling(login, scenario)
    assert {error(r) for r in responses} == {UNVERIFIED} and state[0] == "created" and again.status_code == 200


@pytest.mark.parametrize("answer,status,expected", [("ended", "ended", STALE), ("gone", "bound", UNVERIFIED)])
def test_the_second_check_decides(scratch, head, login, people, answer, status, expected):
    """T-RACE-3 (I-37; R-7, R-8): the call ends at Vapi after the first answer, and nobody reports it. The bind commits,
    but the call is never usable: a capture in between and afterwards finds nothing. Unreachable: the same bind can be
    repeated and then succeeds."""
    c = chain(scratch, people)
    captured = []

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"])
        live = dict(provider.records["vapi-1"])

        def before_second():
            captured.append(capture(login, people, "a", call["call_id"]))

        def after_first():
            provider.records = {"vapi-1": {**live, "status": "ended"}} if answer == "ended" else {}

        provider.before.update({1: after_first, 2: before_second})
        response = await phone.bind(call)
        state = await asyncio.to_thread(stored, scratch, call["call_id"])
        captured.append(await asyncio.to_thread(capture, login, people, "a", call["call_id"]))
        provider.records = {"vapi-1": live}
        return response, state, await phone.bind(call)

    response, state, again = calling(login, scenario, pool_size=4)
    assert error(response) == expected and state[0] == status and captured == [None, None]
    if answer == "ended":
        assert state[5] == "provider" and error(again) == STALE
    else:
        assert again.status_code == 200
    assert events(scratch) == []


def test_the_limits(scratch, head, login, people):
    """Design 6.6: per user and minute, and for all users together per second; starts share the conversations' limit."""
    c = chain(scratch, people)

    async def scenario(phone, provider):
        call = {"call_id": str(uuid.uuid4()), "bind_nonce": "n" * 43}
        phone.runtime.bind_total.limit = 1000
        out = [await phone.bind(call) for _ in range(BINDS_PER_MINUTE + 1)]
        phone.runtime.bind_total.limit = 0
        out.append(await phone.bind(call, who="b"))
        phone.runtime.conversation_limit.limit = 1
        return out, [await phone.start(c["conversation"]) for _ in range(2)]

    binds, starts = calling(login, scenario)
    assert {error(r) for r in binds[:BINDS_PER_MINUTE]} == {MISSING}
    assert {error(r) for r in binds[BINDS_PER_MINUTE:]} == {(429, "rate_limited", True)}
    assert starts[0].status_code == 201 and error(starts[1]) == (429, "rate_limited", True)


def test_per_second_window():
    now = [0.0]
    limiter = PerSecond(BINDS_PER_SECOND, clock=lambda: now[0])
    assert [limiter.admit(None) for _ in range(BINDS_PER_SECOND + 1)] == [True] * BINDS_PER_SECOND + [False]
    now[0] = 1.0
    assert limiter.admit(None)


def test_no_connection_is_held_while_vapi_is_asked(scratch, head, login, people):
    """A slow provider must not use up the database pool: with one connection, another request is answered meanwhile."""
    c = chain(scratch, people)

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"])
        loop, seen = asyncio.get_running_loop(), []

        def meanwhile():
            seen.append(asyncio.run_coroutine_threadsafe(
                phone.client.get("/v1/conversations", headers=headers("a")), loop).result(4).status_code)

        provider.before.update({1: meanwhile, 2: meanwhile})
        return await phone.bind(call), seen

    response, seen = calling(login, scenario, pool_size=1)
    assert response.status_code == 200 and seen == [200, 200]


def test_nothing_secret_is_logged_or_stored(scratch, head, login, people, caplog):
    """T-BIND-4, T-LOG-1 (I-19, I-32): the nonce, its hash, both call IDs and the key, for every outcome."""
    c = chain(scratch, people)

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"], "vapi-marker")
        out = [await phone.bind(call, "vapi-unknown"), await phone.bind(call, "vapi-marker"),
               await phone.bind(call, "vapi-other"), await phone.post(f"/v1/calls/{call['call_id']}/end"),
               await phone.bind(call, "vapi-marker")]
        return call, out

    with caplog.at_level(logging.DEBUG):
        call, responses = calling(login, scenario)
    assert [r.status_code for r in responses] == [403, 200, 409, 204, 409]
    messages = " ".join(str(r.__dict__) for r in caplog.records)
    assert "call_start" in messages and "call_bind" in messages and "call_end" in messages
    nonce = call["bind_nonce"]
    secrets = (nonce, nonce_digest(nonce), "vapi-marker", "vapi-unknown", "vapi-other", KEY)
    own = " ".join(str(r.__dict__) for r in caplog.records if r.name.startswith(("carvis", "httpx", "httpcore")))
    assert not any(marker in own for marker in (*secrets, people["a"]))
    assert not any(nonce in r.text for r in responses)
    tables = [r[0] for r in admin(scratch, "SELECT relname FROM pg_class WHERE relnamespace = 'carvis'::regnamespace AND "
                                           "relkind = 'r'")]
    for table in tables:
        assert admin(scratch, f"SELECT count(*) FROM carvis.{table} t WHERE t::text LIKE '%{nonce}%'") == [(0,)], table
