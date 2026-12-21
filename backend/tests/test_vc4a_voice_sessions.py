# ci-shard: db-5
"""VC-4a (ADR-0013 §4 and M8; the owner's warning amendment of 2026-12-20): migration 0024 on real PostgreSQL.

``carvis.voice_sessions`` (keys and times only, owner-only, deleted at End, by the purge 23 hours after its last utterance
and with the account, never exported); ``turns.resolved_question`` (null until VC-4b) and the delivery columns (in history
and the export); routing audit events stored in ``carvis.audit_events`` without text, append-only; and the server's record
of a warning: generated → partial | played, partial → played | acknowledged, played → acknowledged, acknowledged final;
acknowledged only through ``acknowledge`` with ``via: tap``, never from playback. No Vapi client, provider or device: the
app's reports are posted as the app sends them (the iOS side is in ``VoiceSessionTests.swift``).
"""
from __future__ import annotations

import uuid

import psycopg
import pytest

from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import ensure, violations
from tests.test_b2c_v1_postgres import run
from tests.test_b4_migration import admin, login  # noqa: F401
from tests.test_b5a_migration import bodies
from tests.test_b5d_tool_webhook import evidence, server  # noqa: F401
from tests.test_b6_history import headers
from tests.test_b6_migration import schema
from tests.test_b7a2_decisions import PUBLISHER, REVIEWER, Brain
from tests.test_b7d_scope import Shelf
from tests.test_m4_5_typed_question import TORQUE, conversation, typed
from tests.test_vc2_voice_sessions import SPEECH_KEY, end, say, start
from api_v1 import voice_sessions as vs
from voice import audit
from db.roles import PUBLISHER_ROLE, REVIEWER_ROLE

HEAD = "0024_voice_sessions"
PREVIOUS = "0023_fixture_jobs"
WARNING = "Do not reuse a wheel nut"
THANKS = "much appreciated"
GUARD = "carvis.turns_warning_guard()"
VOICE_POLICIES = {("voice_sessions", p) for p in ("voice_sessions_owner_read", "voice_sessions_owner_insert",
                                                  "voice_sessions_owner_touch", "voice_sessions_owner_delete",
                                                  "voice_sessions_purge_read", "voice_sessions_purge_delete")} | {
    ("turns", "turns_owner_delivery"), ("audit_events", "audit_events_voice_insert")}


@pytest.fixture
def head(scratch, migrator):  # noqa: F811
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def world(scratch, head, login, server):  # noqa: F811
    """test_m4_5's world, but the published wheel nut torque carries a warning: its spoken answer has a warning segment."""
    urls = {}
    for name, role in ((REVIEWER, REVIEWER_ROLE), (PUBLISHER, PUBLISHER_ROLE)):
        urls[name] = scratch.login(name)
        _sql(scratch.admin, f"GRANT {role} TO {name} WITH INHERIT TRUE, SET FALSE")
    a, b = str(ensure(login, "user-a")[1][0]), str(ensure(login, "user-b")[1][0])
    brain = Brain(scratch, urls, {"a": a})
    try:
        brain.wait(0)
        shelf = Shelf(brain)
        shelf.add(body={"warnings": [WARNING]})
        brain.apply(REVIEWER)
        yield {"brain": brain, "a": a, "b": b, "shop": shelf.shop, "pin": brain.newest()[1], "scratch": scratch,
               "login": login}
    finally:
        brain.close()


def voice(w, scenario, *, enabled=True):
    async def steps(client, runtime, engine):
        runtime.voice_sessions = enabled
        runtime.speech_key = SPEECH_KEY
        runtime.brain_pin = w["pin"]
        assert runtime.vapi is None
        return await scenario(client, runtime)
    return run(w["login"], steps)


async def report(client, turn_id, who="a", **body):
    return await client.post(f"/v1/turns/{turn_id}/delivery", headers=headers(who), json=body)


def playback(delivery="interrupted", segment=1, segments=2, warning="partial") -> dict:
    return {"kind": "playback", "delivery": delivery, "segment": segment, "segments": segments, "warning": warning}


ACK = {"kind": "acknowledge", "via": "tap"}
NOTICE = {"kind": "notice"}


def code(response) -> tuple[int, str]:
    body = response.json() if response.content else {}
    return response.status_code, body.get("error", {}).get("code") or ""


def stored(w, turn_id) -> tuple:
    return tuple(w["brain"].rows("SELECT delivery, delivery_segment, delivery_segments, warning, warning_noticed, "
                                 f"resolved_question FROM carvis.turns WHERE id = '{turn_id}'")[0])


def sessions(w) -> list:
    return w["brain"].rows("SELECT id::text, user_id::text FROM carvis.voice_sessions ORDER BY created_at")


async def answered(client, conversation_id, key="v1"):
    """A new session and one spoken answer with a warning: (session ID, the reply's body)."""
    session = (await start(client, conversation_id)).json()["session_id"]
    reply = (await say(client, session, TORQUE, key=key)).json()
    return session, reply


# --- migration 0024 and the catalog ----------------------------------------------------------------------------------

def test_vc4a_migration_up_down_up_and_catalog(scratch, migrator):  # noqa: F811
    """0023 → 0024 → 0023 → 0024 as a login that is not a superuser: catalog clean each way, the same schema each way; one
    function added (the warning guard), purge_expired and audit_events_admit replaced and restored; the new policies are
    exactly 0024's. A forced failure at each step changes nothing."""
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    before, code_before = schema(scratch.db_admin), bodies(scratch)
    for step in ("turns", "sessions", "audit", "function"):
        result = run_alembic(migrator, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr, step
        assert schema(scratch.db_admin) == before, step
    ok(run_alembic(migrator, "upgrade", HEAD))
    after, code_after = schema(scratch.db_admin), bodies(scratch)
    assert violations(scratch.db_admin) == []
    assert set(code_after) - set(code_before) == {GUARD}
    assert {k for k in code_before if code_after[k] != code_before[k]} == {"carvis.purge_expired()",
                                                                           "carvis.audit_events_admit()"}
    new = {(t, n) for t, n, *_ in after["policies"] if (t, n) not in {(r[0], r[1]) for r in before["policies"]}}
    assert new == VOICE_POLICIES
    ok(run_alembic(migrator, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and bodies(scratch) == code_before
    assert violations(scratch.db_admin) == []
    ok(run_alembic(migrator, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after and violations(scratch.db_admin) == []


def test_vc4a_the_downgrade_refuses_to_drop_recorded_state(scratch, migrator):  # noqa: F811
    """A stored routing event or a recorded warning would be lost: the downgrade refuses and nothing changes."""
    ok(run_alembic(migrator, "upgrade", HEAD))
    event = ("INSERT INTO carvis.audit_events (id, created_at, action, workspace_id, actor_user_id, target_id, intent, route, model, "
             "model_version, schema_result, grounding_result, guard_result, fallback, inherited_slots, "
             "confidence_bucket, outcome, elapsed_ms) VALUES (gen_random_uuid(), now(), 'voice_routing', gen_random_uuid(), "
             "gen_random_uuid(), "
             "gen_random_uuid(), 'spec_lookup', 'brain', 'fixture', 'v1', 'ok', 'unchecked', 'not_applicable', false, "
             "'{}', 'high', 'answered', 3)")
    _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica", event, "COMMIT")  # past the admit
    before = schema(scratch.db_admin)
    result = run_alembic(migrator, "downgrade", PREVIOUS)
    assert result.returncode != 0 and schema(scratch.db_admin) == before


def test_vc4a_the_catalog_refuses_a_widened_voice_grant(scratch, head):
    """Anything more than 0024 allows is a violation (the catalog stays exact)."""
    _sql(scratch.db_admin, "GRANT UPDATE (answer_text) ON carvis.turns TO carvis_app",
         "ALTER TABLE carvis.turns DISABLE TRIGGER turns_warning_guard")
    try:
        found = set(violations(scratch.db_admin))
        assert "table_privileges:carvis_app:turns" in found and any("turns_warning_guard" in v for v in found), found
    finally:
        _sql(scratch.db_admin, "REVOKE UPDATE (answer_text) ON carvis.turns FROM carvis_app",
             "ALTER TABLE carvis.turns ENABLE TRIGGER turns_warning_guard")
    assert violations(scratch.db_admin) == []


# --- voice_sessions: owner-only, deleted at End, by the purge and with the account -------------------------------------

def test_vc4a_voice_sessions_owner_only_rls(world):
    """The row is the caller's alone: another user (another tenant, or the same shop) reads, touches and deletes nothing,
    and cannot add a row on someone else's call; a session row needs a voice call (no bind nonce, no Vapi ID)."""
    c_user = str(ensure(world["login"], "user-c")[1][0])
    _sql(world["scratch"].db_admin, f"INSERT INTO carvis.memberships VALUES ('{world['shop']}', '{c_user}', 'member')")
    c = conversation(world)

    async def scenario(client, runtime):
        return (await start(client, c["id"])).json()["session_id"]

    session = voice(world, scenario)
    assert sessions(world) == [(session, world["a"])]

    def as_user(user, statement):
        with psycopg.connect(world["scratch"].db_admin) as conn:
            conn.execute("SET LOCAL ROLE carvis_app")
            conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                         (user, "{%s}" % world["shop"]))
            cursor = conn.execute(statement)
            return cursor.fetchall() if cursor.description else cursor.rowcount

    for other in (c_user, world["b"]):
        assert as_user(other, "SELECT id FROM carvis.voice_sessions") == []
        assert as_user(other, f"UPDATE carvis.voice_sessions SET last_activity_at = now() WHERE id = '{session}'") == 0
        assert as_user(other, f"DELETE FROM carvis.voice_sessions WHERE id = '{session}'") == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_user(other, "INSERT INTO carvis.voice_sessions (id, workspace_id, user_id, conversation_id) VALUES "
                           f"('{session}', '{world['shop']}', '{other}', '{c['id']}')")
    assert as_user(world["a"], "SELECT id::text FROM carvis.voice_sessions") == [(session,)]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # only last_activity_at may change
        as_user(world["a"], f"UPDATE carvis.voice_sessions SET user_id = '{c_user}' WHERE id = '{session}'")
    assert sessions(world) == [(session, world["a"])]


def test_vc4a_session_row_deleted_at_end_and_by_a_new_session(world):
    c = conversation(world)

    async def scenario(client, runtime):
        first = (await start(client, c["id"])).json()["session_id"]
        rows = [sessions(world)]
        second = (await start(client, c["id"])).json()["session_id"]  # supersedes the first, and its row goes
        rows.append(sessions(world))
        stale = await say(client, first, TORQUE, key="s1")
        assert (await end(client, second)).status_code == 204
        rows.append(sessions(world))
        ended = await say(client, second, TORQUE, key="s2")
        return first, second, rows, stale, ended

    first, second, rows, stale, ended = voice(world, scenario)
    assert rows == [[(first, world["a"])], [(second, world["a"])], []]
    assert code(stale) == code(ended) == (409, "stale_generation")


def test_vc4a_session_context_purged_within_24_hours(world):
    """The hourly purge deletes a row 23 hours after its last utterance (so within 24 hours), not before; an utterance
    moves the time on; a purged session takes no further utterance."""
    c = conversation(world)

    async def scenario(client, runtime):
        return (await start(client, c["id"])).json()["session_id"]

    session = voice(world, scenario)
    purge = "SET LOCAL ROLE carvis_app", "SELECT carvis.purge_expired()"

    def aged(hours):
        _sql(world["scratch"].db_admin, f"UPDATE carvis.voice_sessions SET last_activity_at = now() - interval "
                                        f"'{hours} hours'")
    aged(22.9)
    _sql(world["scratch"].db_admin, "BEGIN", *purge, "COMMIT")
    assert len(sessions(world)) == 1

    async def touch(client, runtime):
        return await say(client, session, TORQUE, key="t1")
    assert voice(world, touch).status_code == 200
    assert world["brain"].rows("SELECT last_activity_at > now() - interval '1 minute' FROM carvis.voice_sessions") == [
        (True,)]
    aged(23.1)
    _sql(world["scratch"].db_admin, "BEGIN", *purge, "COMMIT")
    assert sessions(world) == []

    async def after(client, runtime):
        return await say(client, session, TORQUE, key="t2")
    assert code(voice(world, after)) == (409, "stale_generation")


def test_vc4a_session_context_deleted_with_the_account(world):
    c = conversation(world)

    async def scenario(client, runtime):
        return (await start(client, c["id"])).json()["session_id"]

    voice(world, scenario)
    assert len(sessions(world)) == 1
    a, admin_url_ = world["a"], world["scratch"].db_admin
    # The sole owner of a used shop is refused; hand the shop to b first, as an owner would.
    _sql(admin_url_, f"INSERT INTO carvis.memberships VALUES ('{world['shop']}', '{world['b']}', 'owner') "
                     "ON CONFLICT DO NOTHING",
         f"UPDATE carvis.users SET status = 'deleting', delete_after = now() - interval '2 hours' WHERE id = '{a}'")
    with psycopg.connect(admin_url_) as conn:
        conn.execute("SET LOCAL ROLE carvis_app")
        ids = [str(r[0]) for r in conn.execute("SELECT workspace_id FROM carvis.memberships WHERE user_id = %s", (a,))]
        conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                     (a, "{" + ",".join(ids) + "}"))
        assert conn.execute("SELECT carvis.purge_account(%s)", (a,)).fetchone()[0] is True
    assert sessions(world) == []


# --- the routing audit, stored --------------------------------------------------------------------------------------

def test_vc4a_routing_audit_rows_without_text_and_append_only(world):
    """One stored event per utterance on a session the caller owns, with enums and keys only: no transcript, no answer,
    no phrase text in any column. The app inserts only voice_routing rows for its own call and turn, and can neither
    change nor delete one."""
    c = conversation(world)

    async def scenario(client, runtime):
        session, reply = await answered(client, c["id"])
        phrase = await say(client, session, THANKS, key="v2")
        return session, reply, phrase

    session, reply, phrase = voice(world, scenario)
    assert phrase.status_code == 200
    rows = admin(world["scratch"], "SELECT a.* FROM carvis.audit_events AS a WHERE a.action = 'voice_routing' "
                                   "ORDER BY a.created_at, a.id")
    assert len(rows) == 2
    columns = [r[0] for r in admin(world["scratch"], "SELECT attname FROM pg_attribute WHERE attnum > 0 AND NOT "
                                                    "attisdropped AND attrelid = 'carvis.audit_events'::regclass "
                                                    "ORDER BY attnum")]
    events = [dict(zip(columns, row)) for row in rows]
    assert [(str(e["target_id"]), str(e["actor_user_id"]), str(e["workspace_id"])) for e in events] == [
        (session, world["a"], world["shop"])] * 2
    assert str(events[0]["turn_id"]) == reply["turn"]["id"] and events[0]["outcome"] == "answered"
    assert events[1]["turn_id"] is None and events[1]["phrase"] is not None
    text = " ".join(str(v) for e in events for v in e.values()).lower()
    for said in (TORQUE, THANKS, WARNING, reply["text"], phrase.json()["text"]):
        assert said.lower() not in text, said

    def as_a(statement):
        with psycopg.connect(world["scratch"].db_admin) as conn:
            conn.execute("SET LOCAL ROLE carvis_app")
            conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                         (world["a"], "{%s}" % world["shop"]))
            return conn.execute(statement).rowcount

    for statement in ("UPDATE carvis.audit_events SET outcome = 'x' WHERE action = 'voice_routing'",
                      "DELETE FROM carvis.audit_events WHERE action = 'voice_routing'"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_a(statement)
    insert = ("INSERT INTO carvis.audit_events (action, workspace_id, target_id, turn_id, intent, route, model, "
              "model_version, schema_result, grounding_result, guard_result, fallback, inherited_slots, "
              "confidence_bucket, outcome, elapsed_ms) VALUES ('voice_routing', '{ws}', '{target}', {turn}, "
              "'spec_lookup', 'brain', 'fixture', 'v1', 'ok', 'unchecked', 'not_applicable', false, '{{}}', 'high', "
              "'{outcome}', 1)")
    stranger = uuid.uuid4()
    for target, turn, outcome in ((stranger, "NULL", "answered"),  # not a call of hers
                                  (session, f"'{stranger}'", "answered"),  # not a turn of that call
                                  (session, "NULL", "Lug nut torque")):  # text is not a code
        with pytest.raises(psycopg.Error):
            as_a(insert.format(ws=world["shop"], target=target, turn=turn, outcome=outcome))
    assert as_a(insert.format(ws=world["shop"], target=session, turn="NULL", outcome="rendered")) == 1


# --- warning persistence: the app's reports --------------------------------------------------------------------------

def test_vc4a_warning_interrupted_is_stored_partial(world):
    """The answer's warning is generated on its turn; a barge-in before the warning ends stores partial at segment k of n,
    in history; End adds no speech and leaves it partial; a new session (the app restarted) gets it back as
    unresolved, for that turn's vehicle snapshot."""
    c = conversation(world)

    async def scenario(client, runtime):
        session, reply = await answered(client, c["id"])
        kinds = [s["kind"] for s in reply["speech"]["segments"]]
        n = len(kinds)
        k = kinds.index("warning") + 1
        reported = await report(client, reply["turn"]["id"], **playback(segment=k, segments=n))
        ended = await end(client, session)
        restarted = await start(client, c["id"])
        page = await client.get(f"/v1/conversations/{c['id']}", headers=headers("a", world["shop"]))
        return reply, k, n, reported, ended, restarted, page

    reply, k, n, reported, ended, restarted, page = voice(world, scenario)
    assert "warning" in [s["kind"] for s in reply["speech"]["segments"]]
    assert reply["turn"]["delivery"] == {"playback": None, "segment": None, "segments": None, "warning": "generated",
                                         "noticed": False}
    assert reply["turn"]["resolved_question"] is None
    turn = reply["turn"]["id"]
    assert reported.status_code == 200 and reported.json()["delivery"] == {
        "playback": "interrupted", "segment": k, "segments": n, "warning": "partial", "noticed": False}
    assert ended.status_code == 204 and not ended.content  # End: no speech of any kind
    assert stored(world, turn) == ("interrupted", k, n, "partial", False, None)
    unresolved = restarted.json()["unresolved_warnings"]
    snapshot = world["brain"].rows(f"SELECT vehicle_snapshot_id::text FROM carvis.turns WHERE id = '{turn}'")[0][0]
    assert unresolved == [{"turn_id": turn, "state": "partial", "vehicle_id": c["vehicle"], "vehicle_snapshot_id": snapshot,
                           "segment": k, "noticed": False}]
    (item,) = page.json()["turns"]["items"]
    assert item["delivery"]["warning"] == "partial" and item["delivery"]["playback"] == "interrupted"


def test_vc4a_warning_background_noise_reread_then_stopped_stays_partial(world):
    """A duck over the warning rereads it from its start (VC-3), and the reread is stopped too: still partial; the
    notice heard in full is recorded once, and a new interruption owes it again."""
    c = conversation(world)

    async def scenario(client, runtime):
        _, reply = await answered(client, c["id"])
        turn = reply["turn"]["id"]
        n = len(reply["speech"]["segments"])
        out = [await report(client, turn, **playback(segment=1, segments=n))]  # ducked, stopped
        out.append(await report(client, turn, **playback(segment=1, segments=n)))  # reread, stopped again
        out.append(await report(client, turn, **NOTICE))
        out.append(await report(client, turn, **NOTICE))  # a retry changes nothing
        out.append(await report(client, turn, **playback(segment=1, segments=n)))  # interrupted again
        return turn, n, out

    turn, n, out = voice(world, scenario)
    assert [r.status_code for r in out] == [200] * 5
    assert [r.json()["delivery"]["warning"] for r in out] == ["partial"] * 5
    assert [r.json()["delivery"]["noticed"] for r in out] == [False, False, True, True, False]
    assert stored(world, turn) == ("interrupted", 1, n, "partial", False, None)


def test_vc4a_warning_played_to_the_end_is_not_acknowledged(world):
    """Played to the end: played, and nothing about playback ever acknowledges (the schema has no such value)."""
    c = conversation(world)

    async def scenario(client, runtime):
        _, reply = await answered(client, c["id"])
        turn = reply["turn"]["id"]
        n = len(reply["speech"]["segments"])
        played = await report(client, turn, **playback("complete", n, n, "played"))
        tries = [await report(client, turn, **playback("complete", n, n, "acknowledged")),
                 await report(client, turn, **{**playback("complete", n, n, "played"), "acknowledged": True}),
                 await report(client, turn, kind="acknowledge"),
                 await report(client, turn, kind="acknowledge", via="playback"),
                 await report(client, turn, **playback("complete", 1, n + 1, "played")) if n > 1 else None]
        return turn, n, played, [t for t in tries if t is not None]

    turn, n, played, tries = voice(world, scenario)
    assert played.json()["delivery"] == {"playback": "complete", "segment": n, "segments": n, "warning": "played",
                                         "noticed": False}
    assert {code(t) for t in tries} == {(422, "validation_failed")}
    assert stored(world, turn) == ("complete", n, n, "played", False, None)


def test_vc4a_warning_only_an_explicit_acknowledgement_acknowledges(world):
    """partial → acknowledged and played → acknowledged only through acknowledge (via tap); acknowledged is final."""
    c = conversation(world)

    async def scenario(client, runtime):
        _, first = await answered(client, c["id"], key="v1")
        session = (await start(client, c["id"])).json()["session_id"]
        second = (await say(client, session, TORQUE, key="v2")).json()
        n = len(first["speech"]["segments"])
        a, b = first["turn"]["id"], second["turn"]["id"]
        out = {"partial": await report(client, a, **playback(segment=1, segments=n)),
               "ack partial": await report(client, a, **ACK),
               "played": await report(client, b, **playback("complete", n, n, "played")),
               "ack played": await report(client, b, **ACK),
               "ack again": await report(client, b, **ACK),
               "replay acknowledged": await report(client, b, **playback("complete", n, n, "played")),
               "interrupt acknowledged": await report(client, a, **playback(segment=1, segments=n))}
        return a, b, out

    a, b, out = voice(world, scenario)
    assert {k: (v.status_code, v.json().get("delivery", {}).get("warning")) for k, v in out.items()} == {
        "partial": (200, "partial"), "ack partial": (200, "acknowledged"), "played": (200, "played"),
        "ack played": (200, "acknowledged"), "ack again": (200, "acknowledged"),
        "replay acknowledged": (409, None), "interrupt acknowledged": (409, None)}
    assert code(out["replay acknowledged"]) == (409, "warning_transition")
    assert stored(world, a)[3] == stored(world, b)[3] == "acknowledged"


def test_vc4a_warning_illegal_transitions_are_refused(world):
    """played → partial, a notice while played, anything after acknowledged but the tap, a warning on a typed turn,
    which has none recorded: 409, by the route and by the database's guard alike."""
    c = conversation(world)

    async def scenario(client, runtime):
        _, warned = await answered(client, c["id"], key="v1")
        plain = (await typed(client, c["id"], text="lug nut torque for installation", key="t9")).json()
        n = len(warned["speech"]["segments"])
        turn = warned["turn"]["id"]
        out = {}
        await report(client, turn, **playback("complete", n, n, "played"))
        out["played to partial"] = await report(client, turn, **playback(segment=1, segments=n))
        out["notice played"] = await report(client, turn, **NOTICE)
        out["no warning"] = await report(client, plain["turn"]["id"], **playback(segment=1, segments=n))
        return turn, plain, out

    turn, plain, out = voice(world, scenario)
    assert {k: code(v) for k, v in out.items()} == dict.fromkeys(out, (409, "warning_transition"))
    assert stored(world, turn)[3] == "played"
    with psycopg.connect(world["scratch"].db_admin) as conn:  # the guard, below the route
        for state in ("partial", "generated", None):
            with pytest.raises(psycopg.errors.CheckViolation) as info:
                conn.execute(f"UPDATE carvis.turns SET warning = %s WHERE id = '{turn}'", (state,))
            assert info.value.diag.constraint_name == "turns_warning_transition"
            conn.rollback()


def test_vc4a_warning_another_users_turn_is_404(world):
    """Another user's turn, an unknown and a malformed ID: one 404, and nothing changes; off, the route is 404 too."""
    c = conversation(world)

    async def scenario(client, runtime):
        _, reply = await answered(client, c["id"])
        turn = reply["turn"]["id"]
        n = len(reply["speech"]["segments"])
        return turn, [await report(client, turn, who="b", **playback(segment=1, segments=n)),
                      await report(client, turn, who="b", **ACK),
                      await report(client, str(uuid.uuid4()), **ACK), await report(client, "nope", **ACK)]

    turn, out = voice(world, scenario)
    assert [code(r) for r in out] == [(404, "not_found")] * 4
    assert stored(world, turn)[3] == "generated"

    async def off(client, runtime):
        return await report(client, turn, **ACK)
    assert code(voice(world, off, enabled=False)) == (404, "not_found")
    assert stored(world, turn)[3] == "generated"

    with psycopg.connect(world["scratch"].db_admin) as conn:  # row-level security, below the route
        conn.execute("SET LOCAL ROLE carvis_app")
        conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                     (world["b"], "{%s}" % world["shop"]))
        assert conn.execute(f"UPDATE carvis.turns SET warning = 'played' WHERE id = '{turn}'").rowcount == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(f"UPDATE carvis.turns SET answer_text = 'x' WHERE id = '{turn}'")


def test_vc4a_resumption_returns_only_the_callers_unresolved_warnings(world):
    """After a restart, session start lists the caller's partial warnings with their vehicle snapshot (the app gives the
    notice for that vehicle only); played, acknowledged and other users' warnings are not listed."""
    first = conversation(world)

    async def scenario(client, runtime):
        _, one = await answered(client, first["id"], key="v1")
        n = len(one["speech"]["segments"])
        await report(client, one["turn"]["id"], **playback(segment=1, segments=n))
        second = conversation(world)  # another vehicle; it ends the first conversation
        _, two = await answered(client, second["id"], key="v2")
        await report(client, two["turn"]["id"], **playback("complete", n, n, "played"))
        mine = (await start(client, second["id"])).json()["unresolved_warnings"]
        await report(client, one["turn"]["id"], **ACK)
        after = (await start(client, second["id"])).json()["unresolved_warnings"]
        return one, mine, after

    one, mine, after = voice(world, scenario)
    snapshots = dict(world["brain"].rows("SELECT id::text, vehicle_snapshot_id::text FROM carvis.turns"))
    assert [(w["turn_id"], w["vehicle_snapshot_id"]) for w in mine] == [(one["turn"]["id"], snapshots[one["turn"]["id"]])]
    assert after == []


def test_vc4a_warning_a_tap_from_generated_acknowledges(world):
    """A warning shown on screen may be acknowledged before any readout reached it, by the tap only; playback still
    cannot say acknowledged, and nothing moves it on afterwards."""
    c = conversation(world)

    async def scenario(client, runtime):
        _, reply = await answered(client, c["id"])
        turn = reply["turn"]["id"]
        n = len(reply["speech"]["segments"])
        out = [await report(client, turn, **playback("complete", n, n, "acknowledged")),
               await report(client, turn, **ACK),
               await report(client, turn, **playback(segment=1, segments=n))]
        return turn, out

    turn, out = voice(world, scenario)
    assert [code(r) for r in out] == [(422, "validation_failed"), (200, ""), (409, "warning_transition")]
    assert out[1].json()["delivery"]["warning"] == "acknowledged"
    assert stored(world, turn)[3] == "acknowledged"


def lost(world, how, monkeypatch):
    """A warning answered, then its interruption report lost (``how``), the session not ended (the app was killed);
    after a restart, session start lists it as unresolved."""
    c = conversation(world)

    async def scenario(client, runtime):
        _, reply = await answered(client, c["id"])
        turn = reply["turn"]["id"]
        n = len(reply["speech"]["segments"])
        if how == "429":
            class Refuse:
                def admit(self, user):
                    return False
            kept, runtime.utterance_limit = runtime.utterance_limit, Refuse()
            assert code(await report(client, turn, **playback(segment=1, segments=n))) == (429, "rate_limited")
            runtime.utterance_limit = kept
        elif how == "5xx":
            monkeypatch.setattr(vs, "REPORT", "SELECT 1 / 0")
            try:
                failed = await report(client, turn, **playback(segment=1, segments=n))
                assert failed.status_code >= 500
            except Exception:  # noqa: BLE001  (the test client re-raises what the app did not answer)
                pass
            monkeypatch.undo()
        restarted = await start(client, c["id"])  # the app restarted: a new session, the old one never ended
        return turn, restarted.json()["unresolved_warnings"]

    turn, unresolved = voice(world, scenario)
    assert stored(world, turn)[3] == "generated"
    vehicle = world["brain"].rows(f"SELECT s.vehicle_id::text, s.id::text FROM carvis.turns t JOIN "
                                  f"carvis.vehicle_snapshots s ON s.id = t.vehicle_snapshot_id WHERE t.id = '{turn}'")[0]
    assert vehicle[0] == c["vehicle"]
    assert unresolved == [{"turn_id": turn, "state": "generated", "vehicle_id": vehicle[0],
                           "vehicle_snapshot_id": vehicle[1], "segment": None, "noticed": False}]


@pytest.mark.parametrize("how", ["app killed", "429", "5xx"])
def test_vc4a_warning_a_lost_report_still_gives_the_notice_after_a_restart(world, how, monkeypatch):
    lost(world, how, monkeypatch)


def test_vc4a_warning_generated_on_a_live_session_is_not_unresolved_and_a_notice_is_recorded(world):
    """While its session is live a generated warning is being read: not listed. Once that session is over it is, and
    the notice heard in full is recorded for it, so a later restart does not repeat it."""
    c = conversation(world)

    async def scenario(client, runtime):
        session, reply = await answered(client, c["id"])
        turn = reply["turn"]["id"]
        await end(client, session)
        listed = (await start(client, c["id"])).json()["unresolved_warnings"]
        noticed = await report(client, turn, **NOTICE)
        again = (await start(client, c["id"])).json()["unresolved_warnings"]
        return turn, listed, noticed, again

    turn, listed, noticed, again = voice(world, scenario)
    assert [(w["turn_id"], w["state"], w["noticed"]) for w in listed] == [(turn, "generated", False)]
    assert noticed.json()["delivery"] == {"playback": None, "segment": None, "segments": None, "warning": "generated",
                                          "noticed": True}
    assert [(w["turn_id"], w["noticed"]) for w in again] == [(turn, True)]


def test_vc4a_warning_marked_generated_before_the_audit_row(world, monkeypatch):
    """The audit row fails after the answer: the turn's warning is already generated (nothing lost silently)."""
    c = conversation(world)

    async def broken(*args, **kwargs):
        raise RuntimeError("audit store down")

    async def scenario(client, runtime):
        session = (await start(client, c["id"])).json()["session_id"]
        monkeypatch.setattr(audit, "store", broken)
        try:
            response = await say(client, session, TORQUE, key="v1")
            assert response.status_code >= 500
        except RuntimeError:
            pass

    voice(world, scenario)
    assert world["brain"].rows("SELECT warning FROM carvis.turns") == [("generated",)]


def test_vc4a_the_90_day_purge_clears_the_resolved_question(world):
    c = conversation(world)

    async def scenario(client, runtime):
        _, reply = await answered(client, c["id"])
        return reply["turn"]["id"]

    turn = voice(world, scenario)
    admin_url_ = world["scratch"].db_admin
    _sql(admin_url_, "BEGIN", "SET LOCAL session_replication_role = replica",
         f"UPDATE carvis.turns SET resolved_question = 'Wheel nut torque, installation' WHERE id = '{turn}'", "COMMIT")
    _sql(admin_url_, "BEGIN", "SET LOCAL ROLE carvis_app", "SELECT carvis.purge_expired()", "COMMIT")
    assert stored(world, turn)[5] == "Wheel nut torque, installation"  # not yet due
    _sql(admin_url_, "BEGIN", "SET LOCAL session_replication_role = replica",
         f"UPDATE carvis.turns SET created_at = now() - interval '2113 hours' WHERE id = '{turn}'", "COMMIT")
    _sql(admin_url_, "BEGIN", "SET LOCAL ROLE carvis_app", "SELECT carvis.purge_expired()", "COMMIT")
    assert world["brain"].rows(f"SELECT resolved_question, question_text, answer_text FROM carvis.turns "
                               f"WHERE id = '{turn}'") == [(None, None, None)]


@pytest.mark.parametrize("column", ["warning = 'generated'", "delivery = 'complete', delivery_segment = 1, "
                                                             "delivery_segments = 1", "resolved_question = 'Q'"])
def test_vc4a_the_downgrade_refuses_while_a_turn_holds_state(world, head, column):
    """No voice_routing row at all: a turn's warning, delivery or resolved question alone stops the downgrade."""
    c = conversation(world)

    async def scenario(client, runtime):
        return (await typed(client, c["id"], key="t1")).json()["turn"]["id"]

    turn = voice(world, scenario)
    _sql(world["scratch"].db_admin, "BEGIN", "SET LOCAL session_replication_role = replica",
         f"UPDATE carvis.turns SET {column} WHERE id = '{turn}'", "COMMIT")
    assert admin(world["scratch"], "SELECT count(*) FROM carvis.audit_events WHERE action = 'voice_routing'") == [(0,)]
    before = schema(world["scratch"].db_admin)
    result = run_alembic(head, "downgrade", PREVIOUS)
    assert result.returncode != 0 and "resolved question, a delivery or a warning" in result.stderr
    assert schema(world["scratch"].db_admin) == before


# --- export ----------------------------------------------------------------------------------------------------------

def test_vc4a_export_carries_resolved_question_and_delivery_not_voice_sessions(world):
    c = conversation(world)

    async def scenario(client, runtime):
        _, reply = await answered(client, c["id"])
        n = len(reply["speech"]["segments"])
        await report(client, reply["turn"]["id"], **playback(segment=1, segments=n))
        exported = await client.get("/v1/me/export", headers=headers("a"))
        return reply, n, exported

    reply, n, exported = voice(world, scenario)
    assert len(sessions(world)) == 1  # a live session, yet not in the document
    body = exported.json()
    assert "voice_sessions" not in body and "voice_sessions" not in exported.text
    (turn,) = body["turns"]
    assert turn["id"] == reply["turn"]["id"] and turn["resolved_question"] is None
    assert turn["delivery"] == {"playback": "interrupted", "segment": 1, "segments": n, "warning": "partial",
                                "noticed": False}
