# ci-shard: db-6
"""M2 B4: the durable conversation store and the archive route on real PostgreSQL 16 (design sections 3, 5, 6, 11).

The store runs through its own store-owned transactions on the B2a request engine for a provisioned runtime login; the
archive and restore acceptance runs through the real ``/v1`` app (B2c harness). Each test names its design test ID and
invariant rows. Nothing here contacts a provider. Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import uuid

import psycopg
import pytest
from sqlalchemy import text

from conversation_store import store as cs
from db.context import ContextMissing, InactivePrincipal, ProvisionedUser
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator  # noqa: F401
from tests.test_b2c_v1_postgres import auth, run
from tests.test_b4_concurrency import RESPONSE, head, principal, run_store  # noqa: F401
from tests.test_b4_migration import (add_snapshot, add_turn, add_vehicle, call_row, chain, conversation_row,  # noqa: F401
                                     count, in_thread, joined, login, owner_archive, patch, people, set_state,
                                     wait_until_blocked)

VIN = "1M8GDM9AXKP042788"


def U(value) -> uuid.UUID:
    return uuid.UUID(str(value))


def release(store, user, cap, tool_call_id="tool-1", response=None, **extra):
    return store.release(user, cap, tool_call_id=tool_call_id, outcome="answered", response=response or RESPONSE,
                         question_text="What is the torque?", answer_text="Reviewed value.", **extra)


def fake_capture() -> cs.Capture:
    return cs.Capture(uuid.uuid4(), 1, uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), 1, {}, "0" * 64)


class NoSql:
    """A session factory that fails the test if a store method reaches SQL."""

    def __call__(self, *args, **kwargs):
        pytest.fail("the store reached SQL for input it must refuse first")


def store_without_sql() -> cs.DurableConversationStore:
    return cs.DurableConversationStore(NoSql())


def run_now(coroutine):
    return asyncio.run(coroutine)


# --- create, workspace and the principal (T-STORE-2, T-STORE-5; I-06, I-31) -------------------------------------

def test_create_uses_only_the_selected_workspace(scratch, login, people):
    """T-STORE-2 (I-06): a snapshot in another of the caller's workspaces, or a workspace the caller is not in, is
    not found; ``None`` selects the personal workspace."""
    shop_snapshot = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a", people["ws"]))
    personal_snapshot = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))
    a = principal(people, "a")

    async def steps(store):
        outcomes = []
        for workspace, snapshot in ((U(people["wa"]), shop_snapshot), (None, shop_snapshot),
                                    (U(people["wb"]), personal_snapshot), (uuid.uuid4(), personal_snapshot)):
            try:
                await store.create(a, workspace, U(snapshot))
                outcomes.append("created")
            except cs.ConversationRefused as refused:
                outcomes.append(refused.code)
        created = await store.create(a, U(people["ws"]), U(shop_snapshot))
        personal = await store.create(a, None, U(personal_snapshot))
        return outcomes, created, personal

    outcomes, created, personal = run_store(login, steps)
    assert outcomes == ["not_found"] * 4
    assert created.workspace_id == U(people["ws"]) and personal.workspace_id == U(people["wa"])
    assert personal.vehicle_confirmed and personal.state_version == 0


def test_no_store_method_takes_a_session_or_vehicle_fields(scratch, login, people):
    """T-STORE-5 (I-31): every method takes the verified principal first, never a session or vehicle fields; a
    non-active principal is refused before any SQL; a raw request transaction without context raises."""
    forbidden = {"session", "connection", "vehicle", "vin", "make", "model", "year", "config", "owner_name",
                 "user_id", "workspace_ids"}
    methods = [m for name, m in inspect.getmembers(cs.DurableConversationStore, inspect.iscoroutinefunction)
               if not name.startswith("_")]
    assert {m.__name__ for m in methods} == {"create", "get", "end", "start_call", "end_call", "capture", "release",
                                            "record_event", "update_state", "replay", "lease", "confirm_live",
                                            "read_back"}
    for method in methods:
        parameters = list(inspect.signature(method).parameters)
        assert parameters[:2] == ["self", "user"], method.__name__
        assert not forbidden & set(parameters), method.__name__
    suspended = ProvisionedUser(uuid.uuid4(), "suspended")
    with pytest.raises(InactivePrincipal):
        run_now(store_without_sql().create(suspended, None, uuid.uuid4()))
    with pytest.raises(InactivePrincipal):
        run_now(store_without_sql().get(suspended, uuid.uuid4()))
    with pytest.raises(TypeError):
        run_now(store_without_sql().get(object(), uuid.uuid4()))

    async def raw(store):
        async with store._factory() as session:
            async with session.begin():
                await session.execute(text("SELECT 1"))
    with pytest.raises(ContextMissing):
        run_store(login, raw)


# --- input classes (T-STORE-6, T-STORE-7; I-32, I-45) -------------------------------------------------------------

@pytest.mark.parametrize("field,value", [
    ("question_text", "a\x00b"), ("question_text", "\ud800"), ("question_text", "q" * 2001), ("question_text", ""),
    ("answer_text", "a" * 8001), ("answer_text", "\udfff"), ("tool_call_id", "t\x00"), ("tool_call_id", "t\nx"),
    ("tool_call_id", "t" * 129), ("tool_call_id", ""), ("outcome", "maybe"), ("refusal_reason", "No Evidence"),
    ("latency_ms", -1), ("latency_ms", True), ("latency_ms", 2 ** 31), ("response", [1]),
    ("response", {"x": float("nan")}), ("response", {"x": "\x00"}), ("response", {"x": "y" * 70000}),
    ("state", {"pending_question": "p" * 2001}), ("state", {"work_component": "Brakes"}),
    ("state", {"vehicle_snapshot_id": "x"}), ("state", {"visual_hypothesis": {"x": "y" * 5000}}),
])
def test_unstorable_release_input_is_refused_before_sql(field, value):
    """T-STORE-6 (I-32): NUL, lone surrogates, over-length and out-of-class values ⇒ invalid_input, before SQL."""
    arguments = {"tool_call_id": "tool-1", "outcome": "answered", "response": {"status": "ok"},
                 "question_text": "q", "answer_text": "a", field: value}
    user = ProvisionedUser(uuid.uuid4(), "active")
    assert run_now(store_without_sql().release(user, fake_capture(), **arguments)) == cs.Refused("invalid_input")


def test_answered_with_a_refusal_reason_and_other_methods_refuse_before_sql():
    """T-STORE-6 (I-32): the remaining entry points."""
    user = ProvisionedUser(uuid.uuid4(), "active")
    store = store_without_sql()
    assert run_now(store.release(user, fake_capture(), tool_call_id="t", outcome="answered", response={},
                                 refusal_reason="no_evidence")) == cs.Refused("invalid_input")
    assert run_now(store.record_event(user, fake_capture(), "e\x00", {})) == cs.Refused("invalid_input")
    for coroutine in (store.start_call(user, uuid.uuid4(), "q\x00"), store.start_call(user, uuid.uuid4(), "q" * 2001),
                      store.start_call(user, "not-a-uuid"), store.create(user, None, "snapshot"),
                      store.end_call(user, uuid.uuid4(), 1, "phone said so"), store.end_call(user, uuid.uuid4(), 0,
                                                                                            "app"),
                      store.update_state(user, fake_capture(), pending_question="\ud800"),
                      store.update_state(user, fake_capture(), vehicle_summary="Ford")):
        with pytest.raises(cs.ConversationRefused) as refused:
            run_now(coroutine)
        assert refused.value.code == "invalid_input"


@pytest.mark.parametrize("response", [
    *({key: "Ford F-150"} for key in sorted(cs.VEHICLE_KEYS)),
    {"status": "ok", "nested": {"details": [{"vehicle_summary": "2019 Ford F-150"}]}},
    {"status": "ok", "Memory": {"component": "brakes"}},
    {"status": "ok", "answer": json.dumps({"vin": VIN})},
    {"status": "ok", "items": ['["2019", "Ford"]']},
])
def test_stored_responses_never_carry_vehicle_text(response):
    """T-STORE-7 (I-45): a vehicle-bearing key at any depth, or JSON encoded in a string, ⇒ invalid_input."""
    user = ProvisionedUser(uuid.uuid4(), "active")
    store = store_without_sql()
    assert run_now(release(store, user, fake_capture(), response=response)) == cs.Refused("invalid_input")
    assert run_now(store.record_event(user, fake_capture(), "e", response)) == cs.Refused("invalid_input")


# --- another member's conversation (T-STORE-3, T-STATE-2; I-24, I-29, I-30, I-43) ---------------------------------

def test_another_members_conversation_is_invisible_and_unwritable(scratch, login, people):
    """T-STORE-3 (I-29, I-30, I-43): in a shared workspace, a cannot read c's conversation, capture or replay its
    call, or release, record, start, update, end or end-call on it; every refusal is not-found or False, with no
    database refusal raised and nothing changed. c's own end_call and end work."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    a, owner = principal(people, "a"), principal(people, "c")
    forged = cs.Capture(U(c["call"]), 1, U(c["conversation"]), U(people["ws"]), U(c["snapshot"]), U(c["vehicle"]), 1,
                        {}, "0" * 64)

    async def steps(store):
        await release(store, owner, forged, tool_call_id="own-1")
        seen = {
            "get": await store.get(a, U(c["conversation"])),
            "capture": await store.capture(a, U(c["call"])),
            "replay": await store.replay(a, U(c["call"]), "own-1"),
            "release": await release(store, a, forged, tool_call_id="a-1"),
            "record_event": await store.record_event(a, forged, "a-2", {"status": "ok"}),
            "update_state": await store.update_state(a, forged, pending_question="injected"),
            "end": await store.end(a, U(c["conversation"])),
            "end_call": await store.end_call(a, U(c["call"]), 1, "app"),
        }
        try:
            await store.start_call(a, U(c["conversation"]))
            seen["start_call"] = "started"
        except cs.ConversationRefused as refused:
            seen["start_call"] = refused.code
        return seen

    before = (conversation_row(scratch, c["conversation"]), call_row(scratch, c["call"]))
    seen = run_store(login, steps)
    assert seen == {"get": None, "capture": None, "replay": None, "release": cs.Refused("not_found"),
                    "record_event": cs.Refused("not_found"), "update_state": False, "end": False, "end_call": False,
                    "start_call": "not_found"}
    after = conversation_row(scratch, c["conversation"])
    assert after["ended_at"] is None and after["pending_question"] is None
    assert call_row(scratch, c["call"])["status"] == before[1]["status"] == "created"
    assert count(scratch, "turns") == 1 and count(scratch, "webhook_events") == 1

    async def own(store):
        return await store.end_call(owner, U(c["call"]), 1, "app"), await store.end(owner, U(c["conversation"]))
    assert run_store(login, own) == (True, True)


def test_state_is_written_only_for_the_current_call(scratch, login, people):
    """T-STATE-2 (I-24, I-30): update_state from a superseded call, or by another member, writes nothing."""
    c = chain(scratch, people, "a", workspace=people["ws"])
    a, member = principal(people, "a"), principal(people, "c")

    async def steps(store):
        old = await store.capture(a, U(c["call"]))
        written = await store.update_state(a, old, work_component="brakes", pending_question="Torque?")
        by_member = await store.update_state(member, old, work_component="engine")
        await store.start_call(a, U(c["conversation"]))
        stale = await store.update_state(a, old, work_component="engine")
        return written, by_member, stale, await store.get(a, U(c["conversation"]))

    written, by_member, stale, conversation = run_store(login, steps)
    assert (written, by_member, stale) == (True, False, False)
    assert (conversation.work_component, conversation.pending_question, conversation.state_version) == \
        ("brakes", "Torque?", 1)


# --- capture and release (T-STORE-4, T-REL-1, T-REL-2, T-WH-1, T-WH-2; I-12, I-25, I-26, I-28, I-39) ----------------

def test_capture_reads_only_the_snapshot_and_a_later_edit_refuses_the_release(scratch, login, people):
    """T-STORE-4 (I-25)."""
    c = chain(scratch, people, "a")
    a = principal(people, "a")
    cap = run_store(login, lambda store: store.capture(a, U(c["call"])))
    config = _sql(scratch.db_admin, f"SELECT config, config_hash FROM carvis.vehicle_snapshots "
                                    f"WHERE id = '{c['snapshot']}'", fetch=True)[0]
    assert (cap.config, cap.config_hash, cap.generation, cap.vehicle_version) == (config[0], config[1], 1, 1)
    patch(scratch, people, "a", c["vehicle"])
    assert cap.config["make"] == "Ford"  # the capture is the snapshot's, not the edited vehicle's
    assert run_store(login, lambda store: release(store, a, cap)) == cs.Refused("snapshot_stale")
    assert run_store(login, lambda store: store.capture(a, U(c["call"]))) is None
    assert count(scratch, "turns") == 0


def test_a_commit_failure_releases_nothing(scratch, login, people):
    """T-REL-1 (I-12, I-26; Codex F2): a test-only deferred constraint rejects the turn at commit; release raises,
    returns no Released, and nothing is stored or replayable."""
    c = chain(scratch, people, "a")
    a = principal(people, "a")
    cap = run_store(login, lambda store: store.capture(a, U(c["call"])))
    _sql(scratch.db_admin,
         "CREATE FUNCTION public.b4_reject() RETURNS trigger LANGUAGE plpgsql AS "
         "$$BEGIN RAISE EXCEPTION 'rejected at commit'; END$$",
         "CREATE CONSTRAINT TRIGGER b4_reject AFTER INSERT ON carvis.turns DEFERRABLE INITIALLY DEFERRED "
         "FOR EACH ROW EXECUTE FUNCTION public.b4_reject()")
    with pytest.raises(Exception) as exc:
        run_store(login, lambda store: release(store, a, cap))
    assert not isinstance(exc.value, AssertionError)
    assert count(scratch, "turns") == 0 and count(scratch, "webhook_events") == 0
    _sql(scratch.db_admin, "DROP TRIGGER b4_reject ON carvis.turns")
    assert run_store(login, lambda store: store.replay(a, U(c["call"]), "tool-1")) is None


def test_a_backend_terminated_at_commit_releases_nothing(scratch, login, people):
    """T-REL-1, second variant: the release waits at commit (a deferred trigger waits on an advisory lock the test
    holds) and its backend is terminated: release raises, nothing is stored."""
    c = chain(scratch, people, "a")
    a = principal(people, "a")
    cap = run_store(login, lambda store: store.capture(a, U(c["call"])))
    _sql(scratch.db_admin,
         "CREATE FUNCTION public.b4_hold() RETURNS trigger LANGUAGE plpgsql AS "
         "$$BEGIN PERFORM pg_advisory_xact_lock(4242); RETURN NULL; END$$",
         "CREATE CONSTRAINT TRIGGER b4_hold AFTER INSERT ON carvis.turns DEFERRABLE INITIALLY DEFERRED "
         "FOR EACH ROW EXECUTE FUNCTION public.b4_hold()")
    with psycopg.connect(scratch.db_admin, autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(4242)")
        thread, result = in_thread(lambda: run_store(login, lambda store: release(store, a, cap)))
        pid = wait_until_blocked(scratch)
        holder.execute("SELECT pg_terminate_backend(%s)", (pid,))
        outcome = joined(thread, result)
        holder.execute("SELECT pg_advisory_unlock(4242)")
    assert "error" in outcome and "value" not in outcome
    assert count(scratch, "turns") == 0 and count(scratch, "webhook_events") == 0


def test_release_returns_only_after_commit(scratch, login, people):
    """T-REL-2 (I-26): as soon as release has returned, another connection sees the turn and the event."""
    c = chain(scratch, people, "a")
    a = principal(people, "a")

    async def steps(store):
        cap = await store.capture(a, U(c["call"]))
        released = await release(store, a, cap)
        seen = _sql(scratch.db_admin, "SELECT (SELECT count(*) FROM carvis.turns), "
                                      "(SELECT count(*) FROM carvis.webhook_events)", fetch=True)[0]
        return released, seen

    released, seen = run_store(login, steps)
    assert isinstance(released, cs.Released) and released.response == RESPONSE and not released.replayed
    assert seen == (1, 1)
    row = _sql(scratch.db_admin, "SELECT t.question_text, t.answer_text, t.outcome, t.seq, e.event_key, e.response "
                                 "FROM carvis.turns t JOIN carvis.webhook_events e ON e.call_id = t.call_id",
               fetch=True)[0]
    assert row == ("What is the torque?", "Reviewed value.", "answered", 1, "tool-1", RESPONSE)


def test_a_sequential_duplicate_replays_the_stored_response(scratch, login, people):
    """T-WH-1 (I-28, I-39), sequential: identical response, one turn, one event; replay returns it."""
    c = chain(scratch, people, "a")
    a = principal(people, "a")

    async def steps(store):
        cap = await store.capture(a, U(c["call"]))
        first = await release(store, a, cap)
        second = await release(store, a, cap, response={"status": "different"})
        event = await store.record_event(a, cap, "tool-1", {"status": "other"})
        return first, second, event, await store.replay(a, U(c["call"]), "tool-1")

    first, second, event, replayed = run_store(login, steps)
    assert first.response == second.response == event.response == replayed == RESPONSE
    assert second.replayed and event.replayed and not first.replayed
    assert count(scratch, "turns") == 1 and count(scratch, "webhook_events") == 1


@pytest.mark.parametrize("change", ["switch", "archive", "owner_archive", "edit", "new_call"])
def test_replay_answers_only_while_the_call_is_current(scratch, login, people, change):
    """T-WH-2 (I-28): after a switch, an archive (also one outside the runtime that ends nothing), an edit or a
    superseding call, replay returns None."""
    c = chain(scratch, people, "a")
    a = principal(people, "a")
    other = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))

    async def steps(store):
        cap = await store.capture(a, U(c["call"]))
        await release(store, a, cap)
        before = await store.replay(a, U(c["call"]), "tool-1")
        if change == "switch":
            await store.create(a, None, U(other))
        elif change == "archive":
            _sql(scratch.db_admin, f"UPDATE carvis.vehicles SET archived_at = now() WHERE id = '{c['vehicle']}'")
        elif change == "owner_archive":
            owner_archive(scratch, c["vehicle"])
        elif change == "edit":
            patch(scratch, people, "a", c["vehicle"])
        else:
            await store.start_call(a, U(c["conversation"]))
        return before, await store.replay(a, U(c["call"]), "tool-1")

    before, after = run_store(login, steps)
    assert before == RESPONSE and after is None


def test_record_event_and_state_commit_together(scratch, login, people):
    """Section 3 (record_event): the event and its state change commit in one transaction."""
    c = chain(scratch, people, "a")
    a = principal(people, "a")

    async def steps(store):
        cap = await store.capture(a, U(c["call"]))
        recorded = await store.record_event(a, cap, "set-work-1", {"status": "ok"},
                                            {"work_component": "brakes", "work_operation": "replace"})
        return recorded, await store.get(a, U(c["conversation"]))

    recorded, conversation = run_store(login, steps)
    assert recorded == cs.Released({"status": "ok"})
    assert (conversation.work_component, conversation.work_operation, conversation.state_version) == \
        ("brakes", "replace", 1)
    assert count(scratch, "webhook_events") == 1 and count(scratch, "turns") == 0


# --- acceptance (T-ACC-1; I-09, I-26) ---------------------------------------------------------------------------

def test_a_switch_between_request_and_release_releases_nothing(scratch, login, people):
    """T-ACC-1 (roadmap acceptance): capture on C1, a switch to C2 commits, the release is refused with nothing
    stored and nothing replayable. Reverse order: the release commits, then the switch ends C1 and its call."""
    c = chain(scratch, people, "a")
    other = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))
    third = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))
    a = principal(people, "a")

    async def switch_first(store):
        cap = await store.capture(a, U(c["call"]))
        c2 = await store.create(a, None, U(other))
        return await release(store, a, cap), await store.replay(a, U(c["call"]), "tool-1"), c2

    refused, replayed, c2 = run_store(login, switch_first)
    assert refused == cs.Refused("conversation_ended") and replayed is None
    assert count(scratch, "turns") == 0 and count(scratch, "webhook_events") == 0

    async def release_first(store):
        call = await store.start_call(a, c2.id)
        cap = await store.capture(a, call.id)
        released = await release(store, a, cap)
        await store.create(a, None, U(third))
        return released, call

    released, call = run_store(login, release_first)
    assert isinstance(released, cs.Released)
    assert conversation_row(scratch, str(c2.id))["end_reason"] == "superseded"
    assert call_row(scratch, str(call.id))["end_reason"] == "conversation_ended"
    assert count(scratch, "turns") == 1


# --- restart durability (T-RST-1 … T-RST-3; I-08, I-37) --------------------------------------------------------

def test_state_survives_a_restart(scratch, login, people):
    """T-RST-1 (I-37): written through one engine, read through a new engine and store."""
    c = chain(scratch, people, "a")
    a = principal(people, "a")

    async def write(store):
        call = await store.start_call(a, U(c["conversation"]), "What is the torque?")
        cap = await store.capture(a, call.id)
        released = await release(store, a, cap)
        await store.update_state(a, cap, work_component="brakes", grounded_turn_id=released.turn_id,
                                 visual_hypothesis={"part": "caliper"})
        return call

    call = run_store(login, write)

    async def read(store):
        return (await store.get(a, U(c["conversation"])), await store.capture(a, call.id),
                await store.replay(a, call.id, "tool-1"))

    conversation, cap, replayed = run_store(login, read)
    assert (conversation.pending_question, conversation.work_component, conversation.visual_hypothesis) == \
        ("What is the torque?", "brakes", {"part": "caliper"})
    assert conversation.grounded_turn_id is not None and cap.generation == 2 and replayed == RESPONSE
    assert count(scratch, "turns") == 1


def test_a_capture_from_before_a_restart_releases_only_while_current(scratch, login, people):
    """T-RST-2 (I-26, I-37)."""
    c = chain(scratch, people, "a")
    a = principal(people, "a")
    first = run_store(login, lambda store: store.capture(a, U(c["call"])))
    assert isinstance(run_store(login, lambda store: release(store, a, first)), cs.Released)
    second = run_store(login, lambda store: store.capture(a, U(c["call"])))
    run_store(login, lambda store: store.start_call(a, U(c["conversation"])))
    assert run_store(login, lambda store: release(store, a, second, tool_call_id="tool-2")) == \
        cs.Refused("call_not_current")


def test_a_create_interrupted_after_ending_the_others_changes_nothing(scratch, login, people):
    """T-RST-3 (I-08, I-37): the backend is terminated inside create, after the admit trigger has ended the user's
    open conversation (the insert's foreign-key check waits on a snapshot row the test locks): the old conversation
    and its call are still open, and there is no new row."""
    c = chain(scratch, people, "a")
    other = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))
    a = principal(people, "a")
    with psycopg.connect(scratch.db_admin) as holder:
        holder.execute("SELECT id FROM carvis.vehicle_snapshots WHERE id = %s FOR UPDATE", (other,))
        thread, result = in_thread(lambda: run_store(login, lambda store: store.create(a, None, U(other))))
        pid = wait_until_blocked(scratch)
        # The create is past its BEFORE trigger: in its own transaction the old conversation is already ended.
        holder.execute("SELECT pg_terminate_backend(%s)", (pid,))
        outcome = joined(thread, result)
        holder.rollback()
    assert "error" in outcome
    assert conversation_row(scratch, c["conversation"])["ended_at"] is None
    assert call_row(scratch, c["call"])["status"] == "created"
    assert count(scratch, "conversations") == 1


# --- logs (T-LOG-1; I-33) --------------------------------------------------------------------------------------

def test_store_logs_carry_no_text_vin_or_configuration(scratch, login, people, caplog):
    """T-LOG-1 (I-33): every store method, with distinctive text in every input; none of it reaches a log record."""
    v = add_vehicle(scratch, people, "a")
    _sql(scratch.db_admin, f"UPDATE carvis.vehicles SET vin = '{VIN}', model = 'MARKERMODEL' WHERE id = '{v}'")
    snapshot = add_snapshot(scratch, people, "a", v, version=2)
    a = principal(people, "a")
    markers = ("MARKER-QUESTION", "MARKER-ANSWER", "MARKER-TOOL", "MARKER-EVENT", "MARKER-PENDING", "MARKERMODEL",
               VIN, "MARKER-VISUAL")

    async def steps(store):
        conversation = await store.create(a, None, U(snapshot))
        call = await store.start_call(a, conversation.id, "MARKER-PENDING opening")
        cap = await store.capture(a, call.id)
        await store.release(a, cap, tool_call_id="MARKER-TOOL", outcome="refused", refusal_reason="no_evidence",
                            question_text="MARKER-QUESTION", answer_text="MARKER-ANSWER",
                            response={"status": "refused", "answer": "MARKER-ANSWER"})
        await store.record_event(a, cap, "MARKER-EVENT", {"status": "MARKER-EVENT"})
        await store.update_state(a, cap, pending_question="MARKER-PENDING", visual_hypothesis={"x": "MARKER-VISUAL"})
        await store.replay(a, call.id, "MARKER-TOOL")
        await store.get(a, conversation.id)
        await store.end_call(a, call.id, call.generation, "app")
        await store.end(a, conversation.id)

    with caplog.at_level(logging.DEBUG):
        run_store(login, steps)
    records = [r for r in caplog.records if r.name.startswith("carvis")]
    assert any(r.name == "carvis.conversation_store" for r in records)
    rendered = " ".join(f"{r.getMessage()} {r.__dict__}" for r in records)
    for marker in markers:
        assert marker not in rendered, marker


# --- the archive route (T-ARC-1 … T-ARC-3, T-ACC-2; I-11, I-23, I-27, I-42, I-44) ---------------------------------

def code_of(response):
    return response.json()["error"]["code"] if response.status_code >= 400 else None


def test_archiving_ends_open_conversations_and_calls(scratch, login, people):
    """T-ARC-1 (I-11): the DELETE route answers 204 as before and ends the vehicle's open conversation and call."""
    c = chain(scratch, people, "a")

    async def steps(client, runtime, engine):
        return await client.delete(f"/v1/vehicles/{c['vehicle']}", headers=auth("user-a"))

    response = run(login, steps)
    assert response.status_code == 204
    assert conversation_row(scratch, c["conversation"])["end_reason"] == "vehicle_archived"
    assert call_row(scratch, c["call"])["end_reason"] == "conversation_ended"


def test_a_shared_archive_ends_another_members_conversation_and_clears_its_state(scratch, login, people):
    """T-ARC-2 (I-11, I-23, I-42; Codex F1, Claude N-1): member a archives the shop vehicle on which member c has an
    open conversation with every derived column set and an open call: 204, c's conversation ended with its state
    cleared and state_version bumped, c's call ended, all in the archive transaction."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    turn = add_turn(scratch, people, "c", c["call"])
    set_state(scratch, people, "c", c["conversation"], turn)
    before = conversation_row(scratch, c["conversation"])
    assert all(before[k] is not None for k in ("work_component", "work_operation", "work_spec_type",
                                                "pending_question", "grounded_turn_id", "visual_hypothesis"))

    async def steps(client, runtime, engine):
        return await client.delete(f"/v1/vehicles/{c['vehicle']}",
                                   headers={**auth("user-a"), "X-Workspace-Id": people["ws"]})

    response = run(login, steps)
    assert response.status_code == 204, response.text
    after = conversation_row(scratch, c["conversation"])
    assert after["end_reason"] == "vehicle_archived" and after["state_version"] == before["state_version"] + 1
    assert all(after[k] is None for k in ("work_component", "work_operation", "work_spec_type", "pending_question",
                                          "grounded_turn_id", "visual_hypothesis"))
    assert call_row(scratch, c["call"])["end_reason"] == "conversation_ended"


def test_a_failure_after_the_cascade_rolls_the_whole_archive_back(scratch, login, people):
    """T-ARC-2, one transaction: a test-only deferred trigger fails the archive at commit; the vehicle, c's
    conversation (with its state) and its call are all unchanged."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    set_state(scratch, people, "c", c["conversation"])
    _sql(scratch.db_admin,
         "CREATE FUNCTION public.b4_reject() RETURNS trigger LANGUAGE plpgsql AS "
         "$$BEGIN RAISE EXCEPTION 'rejected at commit'; END$$",
         "CREATE CONSTRAINT TRIGGER b4_reject AFTER UPDATE ON carvis.calls DEFERRABLE INITIALLY DEFERRED "
         "FOR EACH ROW EXECUTE FUNCTION public.b4_reject()")
    before = conversation_row(scratch, c["conversation"]), call_row(scratch, c["call"])

    async def steps(client, runtime, engine):
        return await client.delete(f"/v1/vehicles/{c['vehicle']}",
                                   headers={**auth("user-a"), "X-Workspace-Id": people["ws"]})

    response = run(login, steps)
    assert response.status_code == 503 and code_of(response) == "service_unavailable"
    assert (conversation_row(scratch, c["conversation"]), call_row(scratch, c["call"])) == before
    assert _sql(scratch.db_admin, f"SELECT archived_at FROM carvis.vehicles WHERE id = '{c['vehicle']}'",
                fetch=True) == [(None,)]


@pytest.mark.parametrize("setup,status,code", [
    # (a) A CHECK reached through the cascade is not a vehicle attribute error.
    (["ALTER TABLE carvis.conversations ADD CONSTRAINT conversations_test_no_end CHECK (ended_at IS NULL)"], 503,
     "service_unavailable"),
    # (b) A non-READ COMMITTED default isolation fails closed.
    (["ALTER DATABASE {db} SET default_transaction_isolation = 'repeatable read'"], 503, "service_unavailable"),
    # (c) The vehicle's own CHECKs keep the B3b mapping.
    (["ALTER TABLE carvis.vehicles ADD CONSTRAINT vehicles_test_no_archive CHECK (archived_at IS NULL)"], 422,
     "validation_failed"),
])
def test_archive_refusals_are_classified(scratch, login, people, setup, status, code):
    """T-ARC-3 (I-44): a cascade CHECK or the isolation refusal answers 503 with nothing changed; a vehicles_* CHECK
    still answers 422."""
    c = chain(scratch, people, "a")
    _sql(scratch.db_admin, *(s.format(db=scratch.database) for s in setup))

    async def steps(client, runtime, engine):
        return await client.delete(f"/v1/vehicles/{c['vehicle']}", headers=auth("user-a"))

    response = run(login, steps)
    assert (response.status_code, code_of(response)) == (status, code), response.text
    assert conversation_row(scratch, c["conversation"])["ended_at"] is None
    assert _sql(scratch.db_admin, f"SELECT archived_at FROM carvis.vehicles WHERE id = '{c['vehicle']}'",
                fetch=True) == [(None,)]


def test_write_error_maps_only_vehicle_checks_to_invalid_attributes():
    """T-ARC-3 (I-44), unit level: the classification is by constraint prefix."""
    from sqlalchemy.exc import DBAPIError

    from api_v1.vehicles import _write_error

    class Diag:
        def __init__(self, name):
            self.constraint_name = name

    class Orig(Exception):
        def __init__(self, state, name):
            super().__init__("x")
            self.sqlstate, self.diag = state, Diag(name)

    def error(state, name):
        return DBAPIError("statement", {}, Orig(state, name))

    assert _write_error(error("23514", "vehicles_year_range")).reason == "invalid_attributes"
    assert _write_error(error("23514", "vehicles_identity_immutable")).reason == "invalid_attributes"
    assert _write_error(error("23514", "vehicles_synthetic_identity")).reason == "invalid_attributes"  # M2 B7a-1
    for name in ("conversations_ended_has_no_state", "calls_ended_state", "conversations_test_no_end", None):
        assert _write_error(error("23514", name)) is None, name
    assert _write_error(error("55000", "vehicles_read_committed")) is None
    assert _write_error(error("42501", "conversations_owner_only")) is None
    assert _write_error(error("55000", "vehicles_archived_is_terminal")).reason == "vehicle_archived"


def test_archive_then_restore_never_revives_a_conversation(scratch, login, people):
    """T-ACC-2 (B3b carry-forward; I-11, I-12, I-19, I-27), through /v1: confirm, conversation, call and capture;
    archive (conversation and call ended in that transaction, release refused); restore; a turn on the old
    conversation is refused and it stays ended; the old snapshot cannot start a conversation; a fresh confirmation
    can."""
    a = principal(people, "a")

    async def steps(client, runtime, engine):
        store = cs.DurableConversationStore(runtime.session_factory)
        h = auth("user-a")
        v = (await client.post("/v1/vehicles", headers=h, json={"year": 2019, "make": "Ford", "model": "F-150"})).json()
        url = f"/v1/vehicles/{v['id']}"
        old_snapshot = (await client.post(f"{url}/confirm", headers=h, json={"version": 1})).json()
        conversation = await store.create(a, None, U(old_snapshot["id"]))
        call = await store.start_call(a, conversation.id)
        cap = await store.capture(a, call.id)
        archived = await client.delete(url, headers=h)
        after_archive = await release(store, a, cap)
        restored = await client.post(f"{url}/restore", headers=h, json={"version": 2})
        after_restore = await release(store, a, cap, tool_call_id="tool-2")
        new_call = None
        try:
            new_call = await store.start_call(a, conversation.id)
        except cs.ConversationRefused as refused:
            new_call = refused.code
        try:
            await store.create(a, None, U(old_snapshot["id"]))
            old_snapshot_outcome = "created"
        except cs.ConversationRefused as refused:
            old_snapshot_outcome = refused.code
        fresh = (await client.post(f"{url}/confirm", headers=h, json={"version": 3})).json()
        fresh_conversation = await store.create(a, None, U(fresh["id"]))
        return (archived, after_archive, restored, after_restore, new_call, old_snapshot_outcome,
                await store.get(a, conversation.id), fresh_conversation, call)

    (archived, after_archive, restored, after_restore, new_call, old_snapshot_outcome, old, fresh,
     call) = run(login, steps)
    assert archived.status_code == 204 and restored.status_code == 200
    assert after_archive == cs.Refused("conversation_ended") and after_restore == cs.Refused("conversation_ended")
    assert new_call == "conversation_ended"
    assert old.ended_at is not None and old.end_reason == "vehicle_archived"
    assert call_row(scratch, str(call.id))["end_reason"] == "conversation_ended"
    assert old_snapshot_outcome == "snapshot_stale"
    assert fresh.ended_at is None
    assert count(scratch, "turns") == 0 and count(scratch, "webhook_events") == 0


def test_an_open_conversation_in_a_workspace_the_user_left_blocks_creates(scratch, login, people):
    """Section 4 residual (E-12): a conversation the user can no longer see cannot be ended by the next create, so the
    create fails closed with conversation_conflict (the partial unique key), and nothing changes."""
    c = chain(scratch, people, "a", workspace=people["ws"])
    _sql(scratch.db_admin, f"DELETE FROM carvis.memberships WHERE workspace_id = '{people['ws']}' "
                           f"AND user_id = '{people['a']}'")
    snapshot = add_snapshot(scratch, people, "a", add_vehicle(scratch, people, "a"))
    a = principal(people, "a")

    async def steps(store):
        try:
            await store.create(a, None, U(snapshot))
        except cs.ConversationRefused as refused:
            return refused.code
    assert run_store(login, steps) == "conversation_conflict"
    assert conversation_row(scratch, c["conversation"])["ended_at"] is None
    assert count(scratch, "conversations") == 1


def test_the_state_update_statement_never_targets_another_members_conversation(scratch, people):
    """T-STATE-2 (I-24, I-30), statement level: ``update_conversation`` run by a on c's conversation (shared workspace,
    visible under RLS) matches no row, so the store sees "not current" rather than the guard's refusal."""
    from tests.test_b4_migration import ctx, driver, tenant_connection
    c = chain(scratch, people, "c", workspace=people["ws"])
    with tenant_connection(scratch, people, "a") as conn:
        row = conn.execute(driver(cs.update_conversation(("work_component",))), {
            "conversation": c["conversation"], "call": c["call"], "u": people["a"], "work_component": "brakes",
            "ws": [uuid.UUID(w) for w in ctx(people, "a")["app.workspace_ids"].strip("{}").split(",")]}).fetchone()
    assert row is None
    assert conversation_row(scratch, c["conversation"])["work_component"] is None


def test_a_grounded_turn_of_another_conversation_is_invalid_input(scratch, login, people):
    """Claude r2 N-2: a grounded_turn_id that is not a turn of this conversation (the composite FK) is invalid input,
    not a database failure; the turn and event of that release are not stored."""
    other = chain(scratch, people, "a")
    other_turn = add_turn(scratch, people, "a", other["call"])
    c = chain(scratch, people, "a")
    a = principal(people, "a")

    async def steps(store):
        cap = await store.capture(a, U(c["call"]))
        released = await release(store, a, cap, state={"grounded_turn_id": U(other_turn)})
        try:
            await store.update_state(a, cap, grounded_turn_id=U(other_turn))
            updated = "written"
        except cs.ConversationRefused as refused:
            updated = refused.code
        return released, updated

    assert run_store(login, steps) == (cs.Refused("invalid_input"), "invalid_input")
    assert count(scratch, "turns") == 1 and count(scratch, "webhook_events") == 0
