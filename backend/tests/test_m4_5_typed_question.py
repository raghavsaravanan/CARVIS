# ci-shard: db-12
"""M4-5: a typed question, ``POST /v1/conversations/{id}/questions``, through the real app on PostgreSQL.

The question goes into the Brain's answer transaction without the version 2 Vapi ingress (``runtime.vapi`` stays unset):
the same pin, gate, refusals and A6 freshness as a spoken question (``test_b7e_stage_s.py``), snapshot-bound, rate-limited,
and never answered by the legacy lookup (the ``server`` fixture fails any use of it).
"""
from __future__ import annotations

import asyncio
import uuid

import psycopg
import pytest

from api_v1 import questions
from api_v1.limits import PerMinute
from brain import answer
from db.roles import PUBLISHER_ROLE, REVIEWER_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import ensure
from tests.test_b2c_v1_postgres import run
from tests.test_b4_migration import login  # noqa: F401
from tests.test_b5c_call_bind import calling, moved
from tests.test_b5d_tool_webhook import ask, evidence, on_a_call, server, tool  # noqa: F401
from tests.test_b6_history import headers
from tests.test_b7a2_decisions import PUBLISHER, REVIEWER, Brain
from tests.test_b7d_scope import Shelf

HEAD = "0024_voice_sessions"  # the answer reads the delivery columns of 0024 (VC-4a)
LABEL = "Simulated data. "
TORQUE = "lug nut torque for installation"


@pytest.fixture
def head(scratch, migrator):  # noqa: F811
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def world(scratch, head, login, server):  # noqa: F811
    """User ``a`` in a synthetic shop with one published wheel nut torque for the SimMotors Sim One, and a personal
    workspace; user ``b`` in neither shop."""
    urls = {}
    for name, role in ((REVIEWER, REVIEWER_ROLE), (PUBLISHER, PUBLISHER_ROLE)):
        urls[name] = scratch.login(name)
        _sql(scratch.admin, f"GRANT {role} TO {name} WITH INHERIT TRUE, SET FALSE")
    a, b = str(ensure(login, "user-a")[1][0]), str(ensure(login, "user-b")[1][0])
    brain = Brain(scratch, urls, {"a": a})
    try:
        brain.wait(0)
        shelf = Shelf(brain)
        shelf.add()
        brain.apply(REVIEWER)
        personal = str(brain.rows("SELECT id FROM carvis.workspaces WHERE personal_owner_user_id = %s", a)[0][0])
        yield {"brain": brain, "a": a, "b": b, "shop": shelf.shop, "personal": personal, "pin": brain.newest()[1],
               "scratch": scratch, "login": login}
    finally:
        brain.close()


def conversation(w, workspace=None) -> dict:
    """``a``'s new conversation about a confirmed Sim One in ``workspace`` (the synthetic shop by default)."""
    with psycopg.connect(w["scratch"].db_admin) as conn:
        conn.execute("SET LOCAL ROLE carvis_app")
        conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                     (w["a"], "{%s}" % (workspace or w["shop"])))
        vehicle = conn.execute("INSERT INTO carvis.vehicles (workspace_id, year, make, model) VALUES (%s, 2021, "
                               "'SimMotors', 'Sim One') RETURNING id", (workspace or w["shop"],)).fetchone()[0]
        snapshot = conn.execute("INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) VALUES (%s, 1) "
                                "RETURNING id", (vehicle,)).fetchone()[0]
        conversation_ = conn.execute("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s) RETURNING id",
                                     (snapshot,)).fetchone()[0]
    return {"id": str(conversation_), "vehicle": str(vehicle)}


def as_a(w, statement, *params) -> None:
    """``statement`` as the app role for ``a`` in the synthetic shop."""
    with psycopg.connect(w["scratch"].db_admin) as conn:
        conn.execute("SET LOCAL ROLE carvis_app")
        conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                     (w["a"], "{%s}" % w["shop"]))
        assert conn.execute(statement, params).rowcount == 1


async def typed(client, conversation_id, text=TORQUE, key="k1", who="a", **extra):
    hdrs = headers(who) | ({"Idempotency-Key": key} if key is not None else {})
    return await client.post(f"/v1/conversations/{conversation_id}/questions", headers=hdrs, json={"text": text, **extra})


def with_pin(w, scenario):
    async def steps(client, runtime, engine):
        runtime.brain_pin = w["pin"]
        assert runtime.vapi is None  # no Vapi ingress: Stage S without live voice
        return await scenario(client, runtime)
    return run(w["login"], steps)


def turns(w) -> list:
    return w["brain"].rows("SELECT t.tool_call_id, t.outcome, t.refusal_reason, t.question_text, k.status, "
                           "k.bind_nonce_hash IS NULL FROM carvis.turns AS t JOIN carvis.calls AS k ON k.id = t.call_id "
                           "ORDER BY t.created_at")


def test_the_question_limit_is_the_stores():
    from conversation_store import store
    assert questions.MAX_QUESTION == store.MAX_QUESTION


def test_a_typed_question_is_answered_by_the_brain(world):
    """The answer transaction, recorded as a turn on a call that no provider knows; the reply is the turn's own text and
    the turn carries its simulated evidence with provenance."""
    c = conversation(world)

    async def scenario(client, runtime):
        first = await typed(client, c["id"])
        again = await typed(client, c["id"])  # the same key: a repeat, evaluated again, nothing added
        refused = await typed(client, c["id"], "oil filter torque for installation", key="k2")
        unclear = await typed(client, c["id"], "caliper torque", key="k3")
        detail = await client.get(f"/v1/conversations/{c['id']}", headers=headers("a", world["shop"]))
        return first, again, refused, unclear, detail

    first, again, refused, unclear, detail = with_pin(world, scenario)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["status"] == "answered" and body["simulated"] is True
    assert body["text"].startswith(LABEL) and "103 newton meters" in body["text"]
    turn = body["turn"]
    assert turn["answer_text"] == body["text"] and turn["question_text"] == TORQUE and turn["outcome"] == "answered"
    assert [e["status"] for e in turn["evidence"]] == ["simulated"] and turn["evidence"][0]["page"] is not None
    assert first.headers["cache-control"] == "no-store"
    assert again.status_code == 200 and again.json() == body
    assert (refused.json()["status"], unclear.json()["status"]) == ("unsupported", "clarification")
    assert refused.json()["text"].startswith(LABEL) and refused.json()["turn"]["outcome"] == "refused"
    key = questions.tool_call_id
    assert turns(world) == [(key("k1"), "answered", None, TORQUE, "created", True),
                            (key("k2"), "refused", "unsupported", "oil filter torque for installation", "created", True),
                            (key("k3"), "clarification", "clarification", "caliper torque", "created", True)]
    assert [t["id"] for t in detail.json()["turns"]["items"]][0] == turn["id"]  # the same turn in history
    assert world["brain"].rows("SELECT count(*) FROM carvis.calls")[0][0] == 1  # one call, reused


def test_the_same_switch_and_freshness_as_a_spoken_question(world, monkeypatch):
    """S0: no pin, brain_unavailable. A6: an answer not sent in time is 503 and stays recorded; the retry re-evaluates it."""
    c = conversation(world)

    async def scenario(client, runtime):
        runtime.brain_pin = None
        unpinned = await typed(client, c["id"], key="u1")
        runtime.brain_pin = world["pin"]
        monkeypatch.setattr(answer.Clock, "fresh", lambda self: False)
        late = await typed(client, c["id"], key="late")
        monkeypatch.undo()
        retried = await typed(client, c["id"], key="late")
        return unpinned, late, retried

    unpinned, late, retried = with_pin(world, scenario)
    assert unpinned.status_code == 200 and unpinned.json()["status"] == "brain_unavailable"
    assert unpinned.json()["text"].startswith(LABEL) and unpinned.json()["turn"]["outcome"] == "refused"
    assert late.status_code == 503 and late.json()["error"]["code"] == "service_unavailable"
    assert late.json()["error"]["retryable"] is True and "newton" not in late.text
    assert retried.status_code == 200 and retried.json()["status"] == "answered"
    assert [row[:2] for row in turns(world)] == [(questions.tool_call_id("u1"), "refused"),
                                                 (questions.tool_call_id("late"), "answered")]


def test_only_a_synthetic_workspace_is_answered(world):
    """No legacy or Qdrant fallback (the ``server`` fixture fails any legacy lookup), and nothing is written."""
    c = conversation(world, world["personal"])

    async def scenario(client, runtime):
        return await typed(client, c["id"])

    response = with_pin(world, scenario)
    assert (response.status_code, response.json()["error"]["code"]) == (409, "answers_unavailable")
    assert turns(world) == [] and world["brain"].rows("SELECT count(*) FROM carvis.calls")[0][0] == 0


def test_authority_and_the_conversations_state(world):
    """Another user's, an unknown and a malformed conversation are one 404; an ended conversation and a vehicle that was
    archived or edited are 409; the key is required and bound to its question; the body is the question only."""
    def asked(c, **kwargs):
        async def scenario(client, runtime):
            return await typed(client, c["id"], **kwargs)
        response = with_pin(world, scenario)
        return response.status_code, response.json().get("error", {}).get("code") or response.json()["status"]

    ended = conversation(world)
    c = conversation(world)  # ends the first: one open conversation per user
    out = {"ended": asked(ended), "other": asked(c, who="b"), "unknown": asked({"id": str(uuid.uuid4())}),
           "malformed": asked({"id": "nope"}), "no key": asked(c, key=None), "blank": asked(c, text="  \n"),
           "long": asked(c, text="x" * 2001), "extra": asked(c, vehicle="x"), "nul": asked(c, text="torque\x00"),
           "first": asked(c, key="same"), "reused": asked(c, text="oil filter torque for installation", key="same")}
    archived = conversation(world)
    as_a(world, "UPDATE carvis.vehicles SET archived_at = now() WHERE id = %s", archived["vehicle"])
    out["archived"] = asked(archived)
    edited = conversation(world)
    as_a(world, "UPDATE carvis.vehicles SET model = 'Sim Two' WHERE id = %s", edited["vehicle"])
    out["edited"] = asked(edited)
    later = conversation(world)
    out["before the edit"] = asked(later, key="b1")  # starts a call, which stays current after the edit
    as_a(world, "UPDATE carvis.vehicles SET model = 'Sim Two' WHERE id = %s", later["vehicle"])
    out["after the edit"] = asked(later, key="b2")
    assert out == {"ended": (409, "conversation_ended"), "other": (404, "not_found"), "unknown": (404, "not_found"),
                   "malformed": (404, "not_found"), "no key": (422, "validation_failed"),
                   "blank": (422, "validation_failed"), "long": (422, "validation_failed"),
                   "extra": (422, "validation_failed"), "nul": (422, "validation_failed"), "first": (200, "answered"),
                   "reused": (422, "idempotency_key_reused"), "archived": (409, "conversation_ended"),
                   "edited": (409, "snapshot_stale"), "before the edit": (200, "answered"),
                   "after the edit": (409, "snapshot_stale")}
    assert [row[1] for row in turns(world)] == ["answered", "answered"]


def test_two_first_questions_at_once_start_one_call(world):
    c = conversation(world)

    async def scenario(client, runtime):
        return await asyncio.gather(typed(client, c["id"], key="x1"), typed(client, c["id"], key="x2"))

    responses = with_pin(world, scenario)
    assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
    assert world["brain"].rows("SELECT count(*) FROM carvis.calls")[0][0] == 1 and len(turns(world)) == 2


def test_rate_limited_per_user(world):
    c = conversation(world)

    async def scenario(client, runtime):
        runtime.question_limit = PerMinute(2)
        return [await typed(client, c["id"], key=f"r{i}") for i in range(3)]

    responses = with_pin(world, scenario)
    assert [r.status_code for r in responses] == [200, 200, 429]
    assert responses[2].json()["error"]["code"] == "rate_limited" and len(turns(world)) == 2


def test_a_voice_call_is_used_while_live_and_never_ended(world, login):  # noqa: F811
    """On a live voice call the question is that call's turn. A voice call that is not current (its lease lapsed) is 409
    ``call_in_progress`` and stays open: a typed question never supersedes it."""
    c = conversation(world)

    async def scenario(phone, provider):
        phone.runtime.brain_pin = world["pin"]
        call = await on_a_call(phone, c["id"])
        live = await typed(phone.client, c["id"], key="v1")
        moved(world["scratch"], call["call_id"], 120)  # the provider lease lapses
        lapsed = await typed(phone.client, c["id"], key="v2")
        spoken = await ask(phone, tool("t1", query=TORQUE))
        return call, live, lapsed, spoken

    call, live, lapsed, _ = calling(login, scenario)
    assert live.status_code == 200 and live.json()["status"] == "answered"
    assert (lapsed.status_code, lapsed.json()["error"]["code"]) == (409, "call_in_progress")
    rows = world["brain"].rows("SELECT k.id::text, k.status FROM carvis.calls AS k ORDER BY k.generation")
    assert rows[-1] == (call["call_id"], "active") and all(status != "created" for _, status in rows[-1:])
    assert world["brain"].rows("SELECT call_id::text FROM carvis.turns WHERE tool_call_id = %s",
                               questions.tool_call_id("v1")) == [(call["call_id"],)]


def test_a_key_is_one_question_of_the_conversation(world, login):  # noqa: F811
    """Review of M4-5: a retry after the typed call was superseded by a voice call must not record the question twice."""
    c = conversation(world)

    async def scenario(phone, provider):
        phone.runtime.brain_pin = world["pin"]
        first = await typed(phone.client, c["id"], key="k1")
        await phone.dial(c["id"], "vapi-1")  # supersedes the typed call
        retried = await typed(phone.client, c["id"], key="k1")
        other = await typed(phone.client, c["id"], "oil filter torque for installation", key="k1")
        fresh = await typed(phone.client, c["id"], key="k2")
        return first, retried, other, fresh

    first, retried, other, fresh = calling(login, scenario)
    assert first.status_code == 200 and fresh.status_code == 200
    assert (retried.status_code, retried.json()["error"]["code"]) == (409, "stale_generation")
    assert (other.status_code, other.json()["error"]["code"]) == (422, "idempotency_key_reused")
    assert [row[0] for row in turns(world)] == [questions.tool_call_id("k1"), questions.tool_call_id("k2")]
