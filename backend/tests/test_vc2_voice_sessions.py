# ci-shard: db-8
"""VC-2 (ADR-0013): the voice-session routes through the real app on PostgreSQL.

``POST /v1/conversations/{id}/voice-sessions``, ``POST /v1/voice-sessions/{id}/utterances`` and ``/end``: off by default
(404); a technical utterance is the typed-question transaction unchanged, on the session's own call; conversational
utterances get reviewed phrases and write no turn; one routing audit event per utterance, without text; row-level
security negatives (another tenant, another user of the same shop, an ended session, a stale generation); no technical
answer without a current confirmed snapshot. No Vapi client exists (``runtime.vapi`` stays unset) and the ``server``
fixture fails any legacy lookup.
"""
from __future__ import annotations

import logging
import uuid

import psycopg
import pytest

from api_v1 import questions
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import ensure
from tests.test_b2c_v1_postgres import run
from tests.test_b4_migration import login  # noqa: F401
from tests.test_b5d_tool_webhook import evidence, server  # noqa: F401
from tests.test_b6_history import headers
from tests.test_m4_5_typed_question import LABEL, TORQUE, as_a, conversation, turns, typed, world  # noqa: F401
from voice import audit, spoken, tickets

HEAD = "0024_voice_sessions"  # voice_sessions and the delivery columns of 0024 (VC-4a)


@pytest.fixture
def head(scratch, migrator):  # noqa: F811
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def events(monkeypatch):
    seen: list[audit.RoutingEvent] = []
    monkeypatch.setattr(audit, "SINK", seen.append)
    return seen


SPEECH_KEY = tickets.SpeechKey.generate()  # VC-3: the routes sign speech tickets


def voice(w, scenario, *, enabled=True, pin=True):
    async def steps(client, runtime, engine):
        runtime.voice_sessions = enabled
        runtime.speech_key = SPEECH_KEY
        runtime.brain_pin = w["pin"] if pin else None
        assert runtime.vapi is None
        return await scenario(client, runtime)
    return run(w["login"], steps)


async def start(client, conversation_id, who="a"):
    return await client.post(f"/v1/conversations/{conversation_id}/voice-sessions", headers=headers(who))


async def say(client, session_id, transcript, key="u1", who="a", **extra):
    hdrs = headers(who) | ({"Idempotency-Key": key} if key is not None else {})
    return await client.post(f"/v1/voice-sessions/{session_id}/utterances", headers=hdrs,
                             json={"transcript": transcript, **extra})


async def end(client, session_id, who="a"):
    return await client.post(f"/v1/voice-sessions/{session_id}/end", headers=headers(who))


def code(response) -> tuple[int, str]:
    body = response.json() if response.content else {}
    return response.status_code, body.get("error", {}).get("code") or body.get("kind", "")


def calls(w) -> list:
    return w["brain"].rows("SELECT id::text, generation, status, end_reason FROM carvis.calls ORDER BY generation")


def test_off_by_default_every_route_is_404(world):
    c = conversation(world)

    async def scenario(client, runtime):
        session = str(uuid.uuid4())
        return [await start(client, c["id"]), await say(client, session, TORQUE),
                await end(client, session), await start(client, "nope"),
                # Review of VC-2: off is 404 before the headers and the body are validated.
                await say(client, session, TORQUE, key="not a valid key!"),
                await say(client, session, "", key=None, vehicle_id="x"),
                await client.post(f"/v1/voice-sessions/{session}/utterances", headers=headers("a"),
                                  json=["not", "an", "object"])]

    responses = voice(world, scenario, enabled=False)
    assert [code(r) for r in responses] == [(404, "not_found")] * 7
    assert calls(world) == [] and turns(world) == []


def test_a_technical_utterance_is_the_typed_transaction_on_the_sessions_call(world, events, caplog):
    """The same turn as a typed question (key, question text, outcome, evidence), on the session's call; the text shown is
    the turn's own text and the spoken text its spoken form, with a ticket (VC-3); one audit event, and no transcript or
    answer text in any log line."""
    caplog.set_level(logging.DEBUG)
    c = conversation(world)

    async def scenario(client, runtime):
        typed_first = await typed(client, c["id"], key="t0")  # a typed call, which the session supersedes
        started = await start(client, c["id"])
        session = started.json()["session_id"]
        answered = await say(client, session, TORQUE, key="v1")
        again = await say(client, session, TORQUE, key="v1")  # a retry: the typed repeat, nothing added
        refused = await say(client, session, "oil filter torque for installation", key="v2")
        unclear = await say(client, session, "and the rear?", key="v3")  # unknown: the Brain clarifies
        return typed_first, started, answered, again, refused, unclear

    typed_first, started, answered, again, refused, unclear = voice(world, scenario)
    assert typed_first.status_code == 200 and started.status_code == 201
    body = started.json()
    assert body["generation"] == 2 and body["policy"] == {"follow_up_window_s": 10, "idle_timeout_s": 300}
    assert [row[2:] for row in calls(world)] == [("ended", "superseded"), ("created", None)]
    assert calls(world)[1][0] == body["session_id"]

    reply = answered.json()
    assert answered.status_code == 200 and reply["kind"] == "answer" and reply["status"] == "answered"
    assert reply["text"] == reply["turn"]["answer_text"] and isinstance(reply["speech"]["ticket"], str)
    assert reply["speech"]["spoken_text"] == spoken.spoken_form(reply["text"])
    assert reply["text"].startswith(LABEL) and "103 newton meters" in reply["text"]
    assert "one hundred three newton meters" in reply["speech"]["spoken_text"]
    assert reply["turn"]["question_text"] == TORQUE and reply["context_version"] == 0 and reply["control"] is None

    def unticketed(body):
        return {**body, "speech": {**body["speech"], "ticket": None}}
    assert unticketed(again.json()) == unticketed(reply)  # every reply gets its own single-use ticket
    assert (refused.json()["kind"], refused.json()["status"]) == ("answer", "unsupported")
    assert (unclear.json()["kind"], unclear.json()["status"]) == ("answer", "clarification")

    key = questions.tool_call_id
    assert [row[:3] for row in turns(world)] == [(key("t0"), "answered", None), (key("v1"), "answered", None),
                                                 (key("v2"), "refused", "unsupported"),
                                                 (key("v3"), "clarification", "clarification")]
    on_session = world["brain"].rows("SELECT count(*) FROM carvis.turns WHERE call_id = %s", body["session_id"])
    assert on_session == [(3,)]

    assert [(e.intent, e.route, e.outcome, e.schema_result, e.guard_result) for e in events] == [
        ("technical", "brain", "answered", "valid", "not_applicable"),
        ("technical", "brain", "answered", "valid", "not_applicable"),
        ("technical", "brain", "unsupported", "valid", "not_applicable"),
        ("unknown", "brain", "clarification", "valid", "not_applicable")]
    assert events[0].turn == uuid.UUID(reply["turn"]["id"]).hex[-8:]
    assert {(e.session, e.generation) for e in events} == {(uuid.UUID(c["id"]).hex[:8], 2)}  # the store's log prefix
    logged = "\n".join(f"{r.getMessage()} {getattr(r, 'carvis_fields', '')}" for r in caplog.records)
    for secret in (TORQUE, "newton", "oil filter", "and the rear"):
        assert secret not in logged


def test_conversational_utterances_get_reviewed_phrases_and_write_no_turn(world, events):
    c = conversation(world)

    async def scenario(client, runtime):
        session = (await start(client, c["id"])).json()["session_id"]
        out = {}
        for n, transcript in enumerate(("hey CARVIS", "thanks", "what car is this?", "stop", "say that again",
                                        "it's a 2019 F-150", "start the job")):
            out[transcript] = (await say(client, session, transcript, key=f"p{n}")).json()
        return out

    out = voice(world, scenario)
    assert {t: (r["kind"], r["control"]) for t, r in out.items()} == {
        "hey CARVIS": ("phrase", None), "thanks": ("phrase", None), "what car is this?": ("phrase", None),
        "stop": ("control", "stop"), "say that again": ("control", "repeat"),
        "it's a 2019 F-150": ("phrase", None), "start the job": ("phrase", None)}
    assert all(r["turn"] is None and r["status"] is None and r["speech"]["ticket"] is None for r in out.values())
    # "SimMotors Sim One": the record value fails the guard ("one"), so the reviewed fallback is spoken.
    assert out["what car is this?"]["speech"]["spoken_text"] == "It's the vehicle on screen."
    assert out["it's a 2019 F-150"]["speech"]["spoken_text"] == "To change the vehicle, choose it on screen."
    assert turns(world) == []
    assert [(e.intent, e.route, e.guard_result, e.fallback) for e in events] == [
        ("greeting", "phrase", "pass", False), ("thanks", "phrase", "pass", False),
        ("which_vehicle", "phrase", "number_word", True), ("control", "control", "pass", False),
        ("control", "control", "pass", False), ("vehicle_identify", "phrase", "pass", False),
        ("action", "phrase", "pass", False)]
    vehicle = world["brain"].rows("SELECT v.model FROM carvis.vehicles AS v JOIN carvis.vehicle_snapshots AS s "
                                  "ON s.vehicle_id = v.id JOIN carvis.conversations AS c ON c.vehicle_snapshot_id = s.id "
                                  "WHERE c.id = %s", c["id"])
    assert vehicle == [("Sim One",)]  # a vehicle description never changes the vehicle (D-19)


def test_the_device_intent_is_untrusted(world, events):
    """An invalid device output falls back to a clarification; a low-confidence one goes to the Brain; a device intent never
    reaches the Brain with anything but the transcript."""
    c = conversation(world)
    greeting = {"version": 1, "intent": "greeting", "confidence": 0.95}

    async def scenario(client, runtime):
        session = (await start(client, c["id"])).json()["session_id"]
        return [await say(client, session, TORQUE, key="d1", device_intent={**greeting, "text": "torque is 100"}),
                await say(client, session, TORQUE, key="d2", device_intent=["technical"]),
                await say(client, session, TORQUE, key="d3", device_intent={**greeting, "confidence": 0.3}),
                await say(client, session, "hello", key="d4", device_intent=greeting)]

    rejected, malformed, low, accepted = voice(world, scenario)
    assert [r.json()["kind"] for r in (rejected, malformed, low, accepted)] == ["clarification", "clarification",
                                                                                "answer", "phrase"]
    assert rejected.json()["speech"]["spoken_text"] in ("Sorry, say that again?", "Could you say that again?")
    assert low.json()["status"] == "answered" and low.json()["turn"]["question_text"] == TORQUE
    assert [(e.model, e.schema_result, e.route, e.fallback) for e in events] == [
        ("device", "unknown_field", "clarify", True), ("device", "not_object", "clarify", True),
        ("device", "valid", "brain", False), ("device", "valid", "phrase", False)]


def test_row_level_security_and_session_state(world):
    """Another tenant and another user of the same shop get 404 on every route; an ended session, a superseded (stale)
    generation, an ended conversation and a changed vehicle are 409; a call offered to Vapi is never a session."""
    c_user = str(ensure(world["login"], "user-c")[1][0])
    _sql(world["scratch"].db_admin, f"INSERT INTO carvis.memberships VALUES ('{world['shop']}', '{c_user}', 'member')")
    c = conversation(world)

    async def scenario(client, runtime):
        out = {}
        first = (await start(client, c["id"])).json()["session_id"]
        out["other tenant start"] = await start(client, c["id"], who="b")
        out["same shop start"] = await start(client, c["id"], who="c")
        for who, label in (("b", "other tenant"), ("c", "same shop")):
            out[f"{label} say"] = await say(client, first, TORQUE, who=who)
            out[f"{label} end"] = await end(client, first, who=who)
        out["unknown"] = await say(client, str(uuid.uuid4()), TORQUE)
        out["malformed"] = await say(client, "nope", TORQUE)
        out["no key"] = await say(client, first, TORQUE, key=None)
        out["extra field"] = await say(client, first, TORQUE, vehicle_id=str(uuid.uuid4()))
        out["blank"] = await say(client, first, " \n")
        second = (await start(client, c["id"])).json()["session_id"]  # supersedes the first
        out["stale generation"] = await say(client, first, TORQUE, key="s1")
        out["stale end"] = await end(client, first)
        out["live"] = await say(client, second, TORQUE, key="s2")
        out["end"] = await end(client, second)
        out["end again"] = await end(client, second)
        out["ended session"] = await say(client, second, TORQUE, key="s3")
        return out

    out = voice(world, scenario)
    assert {k: code(v) for k, v in out.items()} == {
        "other tenant start": (404, "not_found"), "same shop start": (404, "not_found"),
        "other tenant say": (404, "not_found"), "other tenant end": (404, "not_found"),
        "same shop say": (404, "not_found"), "same shop end": (404, "not_found"),
        "unknown": (404, "not_found"), "malformed": (404, "not_found"), "no key": (422, "validation_failed"),
        "extra field": (422, "validation_failed"), "blank": (422, "validation_failed"),
        "stale generation": (409, "stale_generation"), "stale end": (204, ""), "live": (200, "answer"),
        "end": (204, ""), "end again": (204, ""), "ended session": (409, "stale_generation")}
    assert [row[1] for row in turns(world)] == ["answered"]
    assert [row[2:] for row in calls(world)] == [("ended", "superseded"), ("ended", "app")]


def test_no_technical_answer_without_a_current_confirmed_snapshot(world, events):
    """An edited vehicle (the snapshot is stale), an archived one and an ended conversation answer nothing; a Vapi call
    (bind nonce) is not a session."""
    edited, archived, ended = conversation(world), conversation(world), None

    async def scenario(client, runtime):
        nonlocal ended
        out = {}
        session = (await start(client, archived["id"])).json()["session_id"]
        as_a(world, "UPDATE carvis.vehicles SET archived_at = now() WHERE id = %s", archived["vehicle"])
        out["archived"] = await say(client, session, TORQUE, key="a1")
        c = conversation(world)
        session = (await start(client, c["id"])).json()["session_id"]
        as_a(world, "UPDATE carvis.vehicles SET model = 'Sim Two' WHERE id = %s", c["vehicle"])
        out["edited"] = await say(client, session, TORQUE, key="e1")
        out["edited greeting"] = await say(client, session, "hello", key="e2")
        out["start on edited"] = await start(client, c["id"])
        out["start on ended"] = await start(client, edited["id"])  # ended when later conversations began
        c = conversation(world)
        as_a(world, "INSERT INTO carvis.calls (conversation_id, bind_nonce_hash) VALUES (%s, %s)", c["id"], "0" * 64)
        vapi = world["brain"].rows("SELECT id::text FROM carvis.calls WHERE bind_nonce_hash IS NOT NULL")[0][0]
        out["vapi call"] = await say(client, vapi, TORQUE, key="x1")
        out["vapi end"] = await end(client, vapi)
        return out

    out = voice(world, scenario)
    assert {k: code(v) for k, v in out.items()} == {
        "archived": (409, "conversation_ended"), "edited": (409, "snapshot_stale"),
        "edited greeting": (409, "snapshot_stale"), "start on edited": (409, "snapshot_stale"),
        "start on ended": (409, "conversation_ended"), "vapi call": (404, "not_found"), "vapi end": (404, "not_found")}
    assert turns(world) == []
    # Review of VC-2: a refusal from the session's state is audited like one from the typed transaction; a call that is
    # not the caller's session is refused before routing and leaves no event.
    assert [(e.intent, e.route, e.outcome) for e in events] == [
        ("technical", "brain", "conversation_ended"), ("technical", "brain", "snapshot_stale"),
        ("greeting", "phrase", "snapshot_stale")]


def test_the_typed_paths_rules_hold_for_a_voice_turn(world, events):
    """No pin: brain_unavailable (B7f stays off). A workspace that is not synthetic: 409 answers_unavailable and nothing
    written, while conversational phrases still work. Rate limits apply."""
    from api_v1.limits import PerMinute

    personal = conversation(world, world["personal"])

    async def scenario(client, runtime):
        out = {}
        session = (await start(client, personal["id"])).json()["session_id"]
        out["not synthetic"] = await say(client, session, TORQUE, key="n1")
        out["not synthetic greeting"] = await say(client, session, "hello", key="n2")
        with psycopg.connect(world["scratch"].db_admin) as conn:  # one open conversation per user, across workspaces
            conn.execute("SET LOCAL ROLE carvis_app")
            conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                         (world["a"], "{%s}" % world["personal"]))
            conn.execute("UPDATE carvis.conversations SET ended_at = now(), end_reason = 'user' WHERE id = %s",
                         (personal["id"],))
        c = conversation(world)
        session = (await start(client, c["id"])).json()["session_id"]
        runtime.brain_pin = None
        out["no pin"] = await say(client, session, TORQUE, key="n3")
        runtime.utterance_limit = PerMinute(0)
        out["limited"] = await say(client, session, "hello", key="n4")
        return out

    out = voice(world, scenario)
    assert code(out["not synthetic"]) == (409, "answers_unavailable")
    assert code(out["not synthetic greeting"]) == (200, "phrase")
    assert out["no pin"].json()["status"] == "brain_unavailable"
    assert out["no pin"].json()["speech"]["spoken_text"].startswith(LABEL)
    assert code(out["limited"]) == (429, "rate_limited")
    assert [row[1:3] for row in turns(world)] == [("refused", "brain_unavailable")]
    assert [(e.route, e.outcome) for e in events] == [("brain", "answers_unavailable"), ("phrase", "rendered"),
                                                      ("brain", "brain_unavailable")]


def test_a_body_that_is_not_json_is_422_before_anything_else(world):
    """FastAPI parses the body before any dependency runs, on every /v1 route; the off-means-404 rule starts after it."""
    async def scenario(client, runtime):
        return await client.post(f"/v1/voice-sessions/{uuid.uuid4()}/utterances",
                                 headers=headers("a") | {"Content-Type": "application/json"}, content=b"{not json")

    assert code(voice(world, scenario, enabled=False)) == (422, "validation_failed")
