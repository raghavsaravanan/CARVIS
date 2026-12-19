# ci-shard: db-6
"""M2 B4: stepped two-connection races on real PostgreSQL 16 (design sections 4 and 11, T-CONC-*, T-TURN-5, T-WH-1).

Every lock in the admit triggers and in the store has a test here that fails without it (design section 4, "What each
lock is for"). Each stepped test asserts the intermediate wait (``pg_stat_activity`` shows the second transaction
waiting on a lock, polled with a timeout) and the final state. Where a store method is in the middle of a race, the
test replays that method's own statements (the module constants in ``conversation_store.store``) on a raw connection
so it can stop between statements; where the store method is the waiting side, the real method runs in a thread.
Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import asyncio
import uuid

import psycopg
import pytest

from conversation_store import store as cs
from db.context import ProvisionedUser
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b4_migration import (add_call, add_snapshot, add_vehicle, call_row, chain, conversation_row,  # noqa: F401
                                     count, ctx, driver, in_thread, joined, login, people, refused,
                                     tenant_connection, wait_until_blocked)

RESPONSE = {"status": "answered", "answer": "Torque the caliper bolts to the reviewed value.", "source_grounded": True}

HEADS = ("0014_call_bind",)  # the store's statements need the columns of 0014 (M2 B5c)


@pytest.fixture(params=HEADS)
def head(request, scratch, migrator):
    """The shipped schema. Until M2 B5c these tests ran at 0007 too, under B4's workspace-wide read policies (T-N8-8)."""
    ok(run_alembic(migrator, "upgrade", request.param))
    return migrator


def principal(p, who) -> ProvisionedUser:
    return ProvisionedUser(uuid.UUID(p[who]), "active")


def run_store(login_url: str, operation):
    """Run ``operation(store)`` on a fresh request-path engine for the runtime login (its own event loop)."""
    from db.context import create_request_session_factory
    from db.engine import create_async_app_engine
    from settings import normalize_database_url

    _, url = normalize_database_url(login_url)

    async def main():
        engine, resolver = create_async_app_engine(url, pool_size=2, max_overflow=0)
        try:
            return await operation(cs.DurableConversationStore(create_request_session_factory(engine)))
        finally:
            await engine.dispose()
            resolver.shutdown()

    return asyncio.run(main())


def capture(login, p, who, call):
    return run_store(login, lambda store: store.capture(principal(p, who), uuid.UUID(call)))


def release_params(p, who, call, tool_call_id="tool-1"):
    return {"call": call, "tool_call_id": tool_call_id, "question_text": "What is the torque?",
            "answer_text": "Reviewed value.", "outcome": "answered", "refusal_reason": None, "latency_ms": 10,
            "event_key": tool_call_id, "response": cs.json.dumps(RESPONSE), "u": p[who],
            "ws": [uuid.UUID(w) for w in ctx(p, who)["app.workspace_ids"].strip("{}").split(",")]}


def raw_release_inserts(conn, p, who, call, tool_call_id="tool-1"):
    """The release's two inserts (``cs.INSERT_TURN``, ``cs.INSERT_EVENT``), uncommitted."""
    params = release_params(p, who, call, tool_call_id)
    conn.execute(driver(cs.INSERT_TURN), params)
    conn.execute(driver(cs.INSERT_EVENT), params)
    return params


def raw_release_update(conn, conversation, params):
    """The release's conversation update (``cs.update_conversation``), then commit."""
    assert conn.execute(driver(cs.update_conversation(())), {**params, "conversation": conversation}).fetchone()
    conn.commit()


def switch(scratch, p, who, snapshot):
    """A switch: creating a conversation on another snapshot (ends the old conversation and its call)."""
    conn = tenant_connection(scratch, p, who)
    conn.execute("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s)", (snapshot,))
    return conn


def blocked_switch(scratch, p, who, snapshot):
    conn = tenant_connection(scratch, p, who)
    thread, result = in_thread(lambda: conn.execute(
        "INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s) RETURNING id", (snapshot,)).fetchone())
    wait_until_blocked(scratch, conn.info.backend_pid)
    return conn, thread, result


def blocked(scratch, conn, statement, params=()):
    thread, result = in_thread(lambda: conn.execute(statement, params))
    wait_until_blocked(scratch, conn.info.backend_pid)
    return thread, result


@pytest.fixture
def world(scratch, people):
    """a's conversation C1 with an open call on vehicle V, and a second confirmed vehicle (snapshot S2) to switch to."""
    c = chain(scratch, people, "a")
    c["snapshot2"] = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))
    return c


def _end_call_params(p, who, call, generation=1):
    return {"call": call, "generation": generation, "reason": "app", "u": p[who],
            "ws": [uuid.UUID(w) for w in ctx(p, who)["app.workspace_ids"].strip("{}").split(",")]}


def _nothing_released(scratch):
    assert count(scratch, "turns") == 0 and count(scratch, "webhook_events") == 0


def _store_in_thread(scratch, login, operation):
    """The store method in a thread; returns once it waits on a lock."""
    thread, result = in_thread(lambda: run_store(login, operation))
    wait_until_blocked(scratch)
    return thread, result


def _release(p, who, cap, tool_call_id="tool-1"):
    return lambda store: store.release(principal(p, who), cap, tool_call_id=tool_call_id, outcome="answered",
                                       response=RESPONSE, question_text="What is the torque?",
                                       answer_text="Reviewed value.")


# --- release against switch, archive and edits (T-CONC-1, 2, 5, 9; I-12, I-13, I-15, I-26) -----------------------

def test_release_waits_for_a_switch_and_is_refused(scratch, login, people, world):
    """T-CONC-1, switch first (I-26): the release waits, then sees the ended conversation; nothing is released."""
    cap = capture(login, people, "a", world["call"])
    conn = switch(scratch, people, "a", world["snapshot2"])
    thread, result = _store_in_thread(scratch, login, _release(people, "a", cap))
    conn.commit()
    conn.close()
    assert joined(thread, result)["value"] == cs.Refused("conversation_ended")
    _nothing_released(scratch)
    assert run_store(login, lambda s: s.replay(principal(people, "a"), uuid.UUID(world["call"]), "tool-1")) is None


def test_switch_waits_for_a_release_then_ends_the_conversation(scratch, people, world):
    """T-CONC-1, release first; T-CONC-9 (section 4 lock order): the switch waits on the conversation (no deadlock),
    the answer commits first, then the switch ends C1 and its call."""
    rel = tenant_connection(scratch, people, "a")
    params = raw_release_inserts(rel, people, "a", world["call"])
    conn, thread, result = blocked_switch(scratch, people, "a", world["snapshot2"])
    raw_release_update(rel, world["conversation"], params)  # no 40P01: the release holds the conversation
    rel.close()
    assert "error" not in joined(thread, result)
    conn.commit()
    conn.close()
    assert count(scratch, "turns") == 1 and count(scratch, "webhook_events") == 1
    assert conversation_row(scratch, world["conversation"])["end_reason"] == "superseded"
    assert call_row(scratch, world["call"])["end_reason"] == "conversation_ended"


def test_release_waits_for_an_archive_and_is_refused(scratch, login, people, world):
    """T-CONC-2, archive first (I-12)."""
    cap = capture(login, people, "a", world["call"])
    conn = tenant_connection(scratch, people, "a")
    conn.execute("UPDATE carvis.vehicles SET archived_at = now() WHERE id = %s", (world["vehicle"],))
    thread, result = _store_in_thread(scratch, login, _release(people, "a", cap))
    conn.commit()
    conn.close()
    assert isinstance(joined(thread, result)["value"], cs.Refused)
    _nothing_released(scratch)


def test_archive_waits_for_a_release_then_ends_the_conversation(scratch, people, world):
    """T-CONC-2, release first (I-11, I-12)."""
    rel = tenant_connection(scratch, people, "a")
    params = raw_release_inserts(rel, people, "a", world["call"])
    conn = tenant_connection(scratch, people, "a")
    thread, result = blocked(scratch, conn, "UPDATE carvis.vehicles SET archived_at = now() WHERE id = %s",
                             (world["vehicle"],))
    raw_release_update(rel, world["conversation"], params)
    rel.close()
    assert "error" not in joined(thread, result)
    conn.commit()
    conn.close()
    assert count(scratch, "turns") == 1
    assert conversation_row(scratch, world["conversation"])["end_reason"] == "vehicle_archived"
    assert call_row(scratch, world["call"])["status"] == "ended"


def test_release_waits_for_an_edit_and_is_refused(scratch, login, people, world):
    """T-CONC-5, edit first (I-15): the release waits on the vehicle, then sees the new version."""
    cap = capture(login, people, "a", world["call"])
    conn = tenant_connection(scratch, people, "a")
    conn.execute("UPDATE carvis.vehicles SET make = 'Changed' WHERE id = %s", (world["vehicle"],))
    thread, result = _store_in_thread(scratch, login, _release(people, "a", cap))
    conn.commit()
    conn.close()
    assert joined(thread, result)["value"] == cs.Refused("snapshot_stale")
    _nothing_released(scratch)


def test_edit_waits_for_a_release(scratch, people, world):
    """T-CONC-5, release first."""
    rel = tenant_connection(scratch, people, "a")
    params = raw_release_inserts(rel, people, "a", world["call"])
    conn = tenant_connection(scratch, people, "a")
    thread, result = blocked(scratch, conn, "UPDATE carvis.vehicles SET make = 'Changed' WHERE id = %s",
                             (world["vehicle"],))
    raw_release_update(rel, world["conversation"], params)
    rel.close()
    assert "error" not in joined(thread, result)
    conn.commit()
    conn.close()
    assert count(scratch, "turns") == 1


# --- creates (T-CONC-3, T-CONC-4; I-05, I-08, I-11) -------------------------------------------------------------

def test_create_waits_for_an_archive_and_is_refused(scratch, people):
    """T-CONC-3, archive first: never an open conversation on an archived vehicle."""
    v = add_vehicle(scratch, people, "a")
    s = add_snapshot(scratch, people, "a", v)
    conn = tenant_connection(scratch, people, "a")
    conn.execute("UPDATE carvis.vehicles SET archived_at = now() WHERE id = %s", (v,))
    creator = tenant_connection(scratch, people, "a")
    thread, result = blocked(scratch, creator, "INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s)",
                             (s,))
    conn.commit()
    conn.close()
    error = joined(thread, result).get("error")
    assert error is not None and (error.sqlstate, error.diag.constraint_name) == \
        ("55000", "conversations_vehicle_not_archived")
    creator.close()
    assert count(scratch, "conversations") == 0


def test_archive_waits_for_a_create_then_ends_it(scratch, people):
    """T-CONC-3, create first: the archive waits on the vehicle, then its cascade sees the committed conversation."""
    v = add_vehicle(scratch, people, "a")
    s = add_snapshot(scratch, people, "a", v)
    creator = tenant_connection(scratch, people, "a")
    created = str(creator.execute("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s) RETURNING id",
                                  (s,)).fetchone()[0])
    conn = tenant_connection(scratch, people, "a")
    thread, result = blocked(scratch, conn, "UPDATE carvis.vehicles SET archived_at = now() WHERE id = %s", (v,))
    creator.commit()
    creator.close()
    assert "error" not in joined(thread, result)
    conn.commit()
    conn.close()
    assert conversation_row(scratch, created)["end_reason"] == "vehicle_archived"
    assert count(scratch, "conversations", "ended_at IS NULL") == 0


def test_concurrent_creates_by_one_user_leave_exactly_one_open(scratch, people):
    """T-CONC-4 (I-08; S-10): the second create waits on the user's advisory lock, then ends the first; no 23505."""
    s = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))
    first = tenant_connection(scratch, people, "a")
    one = str(first.execute("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s) RETURNING id",
                            (s,)).fetchone()[0])
    second = tenant_connection(scratch, people, "a")
    thread, result = in_thread(lambda: second.execute(
        "INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s) RETURNING id", (s,)).fetchone())
    pid = wait_until_blocked(scratch, second.info.backend_pid)
    assert _sql(scratch.db_admin, f"SELECT wait_event FROM pg_stat_activity WHERE pid = {pid}",
                fetch=True) == [("advisory",)]
    first.commit()
    first.close()
    outcome = joined(thread, result)
    assert "error" not in outcome, outcome
    second.commit()
    second.close()
    two = str(outcome["value"][0])
    assert conversation_row(scratch, one)["end_reason"] == "superseded"
    assert conversation_row(scratch, two)["ended_at"] is None
    assert count(scratch, "conversations", "ended_at IS NULL") == 1


# --- start_call races (T-CONC-7; I-10, I-21) --------------------------------------------------------------------

def _no_open_call_on_an_ended_conversation(scratch):
    assert count(scratch, "calls k", "k.status IN ('created', 'bound', 'active') AND EXISTS (SELECT 1 FROM "
                                     "carvis.conversations c WHERE c.id = k.conversation_id "
                                     "AND c.ended_at IS NOT NULL)") == 0


def test_start_call_waits_for_a_switch_and_is_refused(scratch, people, world):
    """T-CONC-7a: the switch holds C1 ended (uncommitted); start_call waits on the conversation, then is refused."""
    conn = switch(scratch, people, "a", world["snapshot2"])
    caller = tenant_connection(scratch, people, "a")
    thread, result = blocked(scratch, caller, "INSERT INTO carvis.calls (conversation_id) VALUES (%s)",
                             (world["conversation"],))
    conn.commit()
    conn.close()
    error = joined(thread, result).get("error")
    assert error is not None and (error.sqlstate, error.diag.constraint_name) == ("55000", "calls_conversation_open")
    caller.close()
    _no_open_call_on_an_ended_conversation(scratch)


def test_switch_waits_for_start_call_and_ends_the_new_call(scratch, people, world):
    """T-CONC-7a′: start_call holds the conversation; the switch waits on it and its cascade ends the new call."""
    caller = tenant_connection(scratch, people, "a")
    new_call = str(caller.execute("INSERT INTO carvis.calls (conversation_id) VALUES (%s) RETURNING id",
                                  (world["conversation"],)).fetchone()[0])
    conn, thread, result = blocked_switch(scratch, people, "a", world["snapshot2"])
    caller.commit()
    caller.close()
    assert "error" not in joined(thread, result)
    conn.commit()
    conn.close()
    assert call_row(scratch, new_call)["end_reason"] == "conversation_ended"
    _no_open_call_on_an_ended_conversation(scratch)


def test_start_call_waits_for_an_archive_and_is_refused(scratch, people, world):
    """T-CONC-7b, archive first."""
    conn = tenant_connection(scratch, people, "a")
    conn.execute("UPDATE carvis.vehicles SET archived_at = now() WHERE id = %s", (world["vehicle"],))
    caller = tenant_connection(scratch, people, "a")
    thread, result = blocked(scratch, caller, "INSERT INTO carvis.calls (conversation_id) VALUES (%s)",
                             (world["conversation"],))
    conn.commit()
    conn.close()
    assert joined(thread, result).get("error") is not None
    caller.close()
    _no_open_call_on_an_ended_conversation(scratch)


def test_archive_waits_for_start_call_and_ends_the_new_call(scratch, people, world):
    """T-CONC-7b′, start_call first."""
    caller = tenant_connection(scratch, people, "a")
    new_call = str(caller.execute("INSERT INTO carvis.calls (conversation_id) VALUES (%s) RETURNING id",
                                  (world["conversation"],)).fetchone()[0])
    conn = tenant_connection(scratch, people, "a")
    thread, result = blocked(scratch, conn, "UPDATE carvis.vehicles SET archived_at = now() WHERE id = %s",
                             (world["vehicle"],))
    caller.commit()
    caller.close()
    assert "error" not in joined(thread, result)
    conn.commit()
    conn.close()
    assert call_row(scratch, new_call)["status"] == "ended"
    _no_open_call_on_an_ended_conversation(scratch)


def test_start_call_waits_for_an_edit_and_is_refused(scratch, people, world):
    """T-CONC-7c: an edit holds the vehicle; start_call waits on it, then is refused as stale."""
    conn = tenant_connection(scratch, people, "a")
    conn.execute("UPDATE carvis.vehicles SET make = 'Changed' WHERE id = %s", (world["vehicle"],))
    caller = tenant_connection(scratch, people, "a")
    thread, result = blocked(scratch, caller, "INSERT INTO carvis.calls (conversation_id) VALUES (%s)",
                             (world["conversation"],))
    conn.commit()
    conn.close()
    error = joined(thread, result).get("error")
    assert error is not None and (error.sqlstate, error.diag.constraint_name) == ("55000", "calls_snapshot_current")
    caller.close()
    assert count(scratch, "calls") == 1


# --- end_call against release (T-CONC-8, T-TURN-5; I-16, I-40) --------------------------------------------------

def test_release_waits_for_end_call_and_is_refused(scratch, login, people, world):
    """T-CONC-8a: end_call holds the call; the release waits on the call lock in turns_admit, then is refused."""
    cap = capture(login, people, "a", world["call"])
    conn = tenant_connection(scratch, people, "a")
    assert conn.execute(driver(cs.END_CALL), _end_call_params(people, "a", world["call"])).fetchone()
    thread, result = _store_in_thread(scratch, login, _release(people, "a", cap))
    conn.commit()
    conn.close()
    assert joined(thread, result)["value"] == cs.Refused("call_not_current")
    _nothing_released(scratch)


def test_end_call_waits_for_a_release(scratch, people, world):
    """T-CONC-8b: the release holds the call after its insert; end_call waits, then ends the call."""
    rel = tenant_connection(scratch, people, "a")
    params = raw_release_inserts(rel, people, "a", world["call"])
    conn = tenant_connection(scratch, people, "a")
    thread, result = blocked(scratch, conn, driver(cs.END_CALL), _end_call_params(people, "a", world["call"]))
    raw_release_update(rel, world["conversation"], params)
    rel.close()
    assert joined(thread, result)["value"].fetchone() is not None
    conn.commit()
    conn.close()
    assert count(scratch, "turns") == 1 and call_row(scratch, world["call"])["end_reason"] == "app"


def test_concurrent_releases_get_distinct_sequence_numbers(scratch, people, world):
    """T-TURN-5 (I-40; S-19, S-21): the second release waits, then takes seq 2."""
    first = tenant_connection(scratch, people, "a")
    params = raw_release_inserts(first, people, "a", world["call"], "tool-1")
    second = tenant_connection(scratch, people, "a")
    second_params = release_params(people, "a", world["call"], "tool-2")
    thread, result = blocked(scratch, second, driver(cs.INSERT_TURN), second_params)
    raw_release_update(first, world["conversation"], params)
    first.close()
    assert "error" not in joined(thread, result)
    second.commit()
    second.close()
    assert _sql(scratch.db_admin, "SELECT tool_call_id, seq FROM carvis.turns ORDER BY seq", fetch=True) == \
        [("tool-1", 1), ("tool-2", 2)]


# --- the isolation requirement (T-CONC-6; I-35, S-8) ------------------------------------------------------------

ISOLATION_CASES = {
    "conversations_admit": ("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%(snapshot2)s)",
                            "conversations_read_committed"),
    "calls_admit": ("INSERT INTO carvis.calls (conversation_id) VALUES (%(conversation)s)", "calls_read_committed"),
    "turns_admit": ("INSERT INTO carvis.turns (call_id, tool_call_id, outcome) VALUES (%(call)s, 'i', 'error')",
                    "turns_read_committed"),
    "webhook_events_admit": ("INSERT INTO carvis.webhook_events (call_id, event_key, response) "
                             "VALUES (%(call)s, 'i', '{}')", "webhook_events_read_committed"),
    # Reached through a direct owner end: the guard has no isolation check, so only conversations_end_calls refuses.
    "conversations_end_calls": ("UPDATE carvis.conversations SET ended_at = now(), end_reason = 'user' "
                                "WHERE id = %(conversation)s", "conversations_read_committed"),
    "vehicles_end_conversations": ("UPDATE carvis.vehicles SET archived_at = now() WHERE id = %(vehicle)s",
                                   "vehicles_read_committed"),
}


@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
@pytest.mark.parametrize("trigger", list(ISOLATION_CASES))
def test_every_admit_and_cascade_trigger_requires_read_committed(scratch, people, world, trigger, isolation):
    """T-CONC-6 (I-35): each of the six triggers refuses under any other isolation level."""
    statement, constraint = ISOLATION_CASES[trigger]
    with tenant_connection(scratch, people, "a", isolation=isolation) as conn:
        with pytest.raises(psycopg.Error) as exc:
            conn.execute(statement, world)
    assert refused(exc) == ("55000", constraint)
    assert conversation_row(scratch, world["conversation"])["ended_at"] is None
    _nothing_released(scratch)


# --- standalone events and state (T-CONC-10; I-24, I-28) --------------------------------------------------------

def _record(p, who, cap, state=None):
    return lambda store: store.record_event(principal(p, who), cap, "event-1", {"status": "ok"}, state)


def _update_state(p, who, cap):
    return lambda store: store.update_state(principal(p, who), cap, work_component="brakes")


def _holders(scratch, p, world):
    """The concurrent operations that end, edit or switch away from the captured call, each uncommitted."""
    def end_call():
        conn = tenant_connection(scratch, p, "a")
        assert conn.execute(driver(cs.END_CALL), _end_call_params(p, "a", world["call"])).fetchone()
        return conn

    def edit():
        conn = tenant_connection(scratch, p, "a")
        conn.execute("UPDATE carvis.vehicles SET make = 'Changed' WHERE id = %s", (world["vehicle"],))
        return conn
    return {"end_call": end_call, "edit": edit, "switch": lambda: switch(scratch, p, "a", world["snapshot2"])}


@pytest.mark.parametrize("holder,code", [("end_call", "call_not_current"), ("edit", "snapshot_stale"),
                                         ("switch", "conversation_ended")])
def test_record_event_waits_and_is_refused(scratch, login, people, world, holder, code):
    """T-CONC-10, the end, edit or switch first: record_event waits on webhook_events_admit's lock, then refuses."""
    cap = capture(login, people, "a", world["call"])
    conn = _holders(scratch, people, world)[holder]()
    thread, result = _store_in_thread(scratch, login, _record(people, "a", cap))
    conn.commit()
    conn.close()
    assert joined(thread, result)["value"] == cs.Refused(code)
    _nothing_released(scratch)


@pytest.mark.parametrize("holder", ["end_call", "edit", "switch"])
def test_update_state_waits_and_is_refused(scratch, login, people, world, holder):
    """T-CONC-10, the end, edit or switch first: update_state waits on its own lock, then writes nothing."""
    cap = capture(login, people, "a", world["call"])
    conn = _holders(scratch, people, world)[holder]()
    thread, result = _store_in_thread(scratch, login, _update_state(people, "a", cap))
    conn.commit()
    conn.close()
    assert joined(thread, result)["value"] is False
    assert conversation_row(scratch, world["conversation"])["work_component"] is None


def _event_params(p, world):
    return {"call": world["call"], "event_key": "event-1", "response": '{"status": "ok"}',
            "u": p["a"], "ws": [uuid.UUID(w) for w in ctx(p, "a")["app.workspace_ids"].strip("{}").split(",")],
            "conversation": world["conversation"], "work_component": "brakes"}


def test_end_call_waits_for_a_standalone_event(scratch, people, world):
    """T-CONC-10, record_event first: its call lock makes end_call wait."""
    rec = tenant_connection(scratch, people, "a")
    rec.execute(driver(cs.INSERT_EVENT), _event_params(people, world))
    conn = tenant_connection(scratch, people, "a")
    thread, result = blocked(scratch, conn, driver(cs.END_CALL), _end_call_params(people, "a", world["call"]))
    rec.commit()
    rec.close()
    assert joined(thread, result)["value"].fetchone() is not None
    conn.commit()
    conn.close()


def test_edit_waits_for_a_standalone_event(scratch, people, world):
    """T-CONC-10, record_event first: its vehicle lock makes an edit wait."""
    rec = tenant_connection(scratch, people, "a")
    rec.execute(driver(cs.INSERT_EVENT), _event_params(people, world))
    conn = tenant_connection(scratch, people, "a")
    thread, result = blocked(scratch, conn, "UPDATE carvis.vehicles SET make = 'Changed' WHERE id = %s",
                             (world["vehicle"],))
    rec.commit()
    rec.close()
    assert "error" not in joined(thread, result)
    conn.commit()
    conn.close()


def test_switch_waits_for_an_event_with_state_without_deadlock(scratch, people, world):
    """T-CONC-10, record_event (with state) first: its conversation lock orders the switch after it, so the event's
    later state update cannot deadlock with the switch's cascade to the call."""
    rec = tenant_connection(scratch, people, "a")
    params = _event_params(people, world)
    rec.execute(driver(cs.INSERT_EVENT), params)
    conn, thread, result = blocked_switch(scratch, people, "a", world["snapshot2"])
    assert rec.execute(driver(cs.update_conversation(("work_component",))), params).fetchone()
    rec.commit()
    rec.close()
    assert "error" not in joined(thread, result)
    conn.commit()
    conn.close()
    assert count(scratch, "webhook_events") == 1
    assert conversation_row(scratch, world["conversation"])["end_reason"] == "superseded"


def _raw_state_locks(scratch, p, world):
    conn = tenant_connection(scratch, p, "a")
    params = {**_event_params(p, world), "vehicle": world["vehicle"], "wsid": p["wa"]}
    for statement in cs.STATE_LOCKS:
        assert conn.execute(driver(statement), params).fetchone() is not None
    return conn, params


def test_end_call_waits_for_update_state(scratch, people, world):
    """T-CONC-10, update_state first: its call lock makes end_call wait."""
    upd, params = _raw_state_locks(scratch, people, world)
    conn = tenant_connection(scratch, people, "a")
    thread, result = blocked(scratch, conn, driver(cs.END_CALL), _end_call_params(people, "a", world["call"]))
    assert upd.execute(driver(cs.update_conversation(("work_component",))), params).fetchone()
    upd.commit()
    upd.close()
    assert joined(thread, result)["value"].fetchone() is not None
    conn.commit()
    conn.close()


def test_edit_waits_for_update_state(scratch, people, world):
    """T-CONC-10, update_state first: its vehicle lock makes an edit wait."""
    upd, params = _raw_state_locks(scratch, people, world)
    conn = tenant_connection(scratch, people, "a")
    thread, result = blocked(scratch, conn, "UPDATE carvis.vehicles SET make = 'Changed' WHERE id = %s",
                             (world["vehicle"],))
    upd.commit()
    upd.close()
    assert "error" not in joined(thread, result)
    conn.commit()
    conn.close()


def test_switch_waits_for_update_state_without_deadlock(scratch, people, world):
    """T-CONC-10, update_state first: its conversation lock orders the switch after it (no deadlock)."""
    upd, params = _raw_state_locks(scratch, people, world)
    conn, thread, result = blocked_switch(scratch, people, "a", world["snapshot2"])
    assert upd.execute(driver(cs.update_conversation(("work_component",))), params).fetchone()
    upd.commit()
    upd.close()
    assert "error" not in joined(thread, result)
    conn.commit()
    conn.close()
    assert conversation_row(scratch, world["conversation"])["end_reason"] == "superseded"


# --- duplicates (T-WH-1; I-28, I-39) ----------------------------------------------------------------------------

def test_a_concurrent_duplicate_waits_and_replays_the_stored_response(scratch, login, people, world):
    """T-WH-1, concurrent (section 5): the second release waits on the first's conversation lock, then returns the
    identical stored response; one turn, one event."""
    cap = capture(login, people, "a", world["call"])
    rel = tenant_connection(scratch, people, "a")
    params = raw_release_inserts(rel, people, "a", world["call"])
    thread, result = _store_in_thread(scratch, login, _release(people, "a", cap))
    raw_release_update(rel, world["conversation"], params)
    rel.close()
    outcome = joined(thread, result)["value"]
    assert isinstance(outcome, cs.Released) and outcome.replayed and outcome.response == RESPONSE
    assert count(scratch, "turns") == 1 and count(scratch, "webhook_events") == 1


# --- a turn on its own (turns_admit's locks, which the event's identical locks mask in the release path) ------------

def _lone_turn(conn, p, world, tool_call_id="lone-1"):
    return conn.execute(driver(cs.INSERT_TURN), release_params(p, "a", world["call"], tool_call_id))


@pytest.mark.parametrize("holder,constraint", [("edit", "turns_snapshot_current"), ("switch", "turns_conversation_open"),
                                               ("end_call", "turns_call_current")])
def test_a_lone_turn_waits_for_a_holder_and_is_refused(scratch, people, world, holder, constraint):
    """turns_admit's own vehicle, conversation and call locks (I-13, I-15, I-16): with the edit, switch or end_call
    uncommitted, a turn inserted on its own waits, then is refused."""
    conn = _holders(scratch, people, world)[holder]()
    turn = tenant_connection(scratch, people, "a")
    thread, result = in_thread(lambda: _lone_turn(turn, people, world))
    wait_until_blocked(scratch, turn.info.backend_pid)
    conn.commit()
    conn.close()
    error = joined(thread, result).get("error")
    assert error is not None and (error.sqlstate, error.diag.constraint_name) == ("55000", constraint)
    turn.close()
    assert count(scratch, "turns") == 0


@pytest.mark.parametrize("holder", ["edit", "switch", "end_call"])
def test_a_holder_waits_for_a_lone_turn(scratch, people, world, holder):
    """The reverse order: an uncommitted turn makes the edit, switch or end_call wait; the turn commits first."""
    turn = tenant_connection(scratch, people, "a")
    _lone_turn(turn, people, world)
    holders = {"edit": lambda c: c.execute("UPDATE carvis.vehicles SET make = 'Changed' WHERE id = %s",
                                           (world["vehicle"],)),
               "switch": lambda c: c.execute("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s)",
                                             (world["snapshot2"],)),
               "end_call": lambda c: c.execute(driver(cs.END_CALL), _end_call_params(people, "a", world["call"]))}
    conn = tenant_connection(scratch, people, "a")
    thread, result = in_thread(lambda: holders[holder](conn))
    wait_until_blocked(scratch, conn.info.backend_pid)
    turn.commit()
    turn.close()
    assert "error" not in joined(thread, result)
    conn.commit()
    conn.close()
    assert count(scratch, "turns") == 1


@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_a_first_conversation_requires_read_committed(scratch, people, isolation):
    """T-CONC-6 (I-35), conversations_admit on its own: with no open conversation to end, no cascade runs, so only the
    admit trigger's own check can refuse."""
    s = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))
    with tenant_connection(scratch, people, "a", isolation=isolation) as conn:
        with pytest.raises(psycopg.Error) as exc:
            conn.execute("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s)", (s,))
    assert refused(exc) == ("55000", "conversations_read_committed")
    assert count(scratch, "conversations") == 0
