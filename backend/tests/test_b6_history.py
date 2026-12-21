# ci-shard: db-4
"""M2 B6a: evidence references through the store, and the history routes through the real ``/v1`` app, on PostgreSQL 16.

Turns are written through the real B4 store's ``release()`` (B4 harness), except where a test needs many rows or a
stepped transaction, which use the same statements on a tenant connection. Routes run through the real app (B2c/B3b
harness). Shared workspaces are seeded as the admin, as in B3a and B4. "Expired" text is an owner ``UPDATE`` (B8's
future job). Each test names the B6 design's test ID and invariant rows. Nothing here contacts a provider.
"""
from __future__ import annotations

import base64
import json
import logging
import struct
import uuid

import psycopg
import pytest

from api_v1 import history
from conversation_store import store as cs
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2c_v1_postgres import auth, run
from tests.test_b4_concurrency import RESPONSE, principal, run_store
from tests.test_b4_migration import (add_snapshot, add_vehicle, admin, app, chain, ctx, driver,  # noqa: F401
                                     login, people, tenant_connection)
from tests.test_b4_store import NoSql, U, fake_capture
from tests.test_b6_migration import DIGEST, made_up_citations, ref_in, tenant_only_policies, turn_in  # noqa: F401

HEAD = "0024_voice_sessions"  # history reads the delivery columns of 0024 (VC-4a)
ZERO = "00000000-0000-7000-8000-000000000000"


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    made_up_citations(scratch)
    return migrator


# --- helpers ------------------------------------------------------------------------------------------------------

def ev(evidence_id=None, version=1, digest=DIGEST) -> cs.EvidenceReference:
    return cs.EvidenceReference(evidence_id or uuid.uuid4(), version, digest)


def released(login, people, who, call, specs) -> list[str]:
    """Release one turn per spec (a dict of ``release`` keywords) on ``call`` through the store; the turn IDs."""
    user = principal(people, who)

    async def steps(store):
        cap = await store.capture(user, U(call))
        ids = []
        for index, spec in enumerate(specs):
            spec = {"outcome": "answered", "question_text": None, "answer_text": None, **spec}
            outcome = await store.release(user, cap, tool_call_id=spec.pop("tool", f"tool-{uuid.uuid4().hex[:8]}"),
                                          response=RESPONSE, **spec)
            assert isinstance(outcome, cs.Released) and not outcome.replayed, outcome
            ids.append(str(outcome.turn_id))
        return ids

    return run_store(login, steps)


def headers(who: str, workspace: str | None = None) -> dict[str, str]:
    return {**auth(f"user-{who}"), **({"X-Workspace-Id": workspace} if workspace else {})}


def get(login, *requests):
    """GET each ``(path, headers[, params])`` through the app; the responses in order."""
    async def steps(client, runtime, engine):
        out = []
        for request in requests:
            path, hdrs, params = (*request, None)[:3]
            out.append(await client.get(path, headers=hdrs, params=params))
        return out
    return run(login, steps)


def ok_json(response) -> dict:
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def without_request_id(response) -> tuple:
    body = response.json()
    body["error"].pop("request_id")
    return response.status_code, json.dumps(body, sort_keys=True)


def conversation_with_turns(scratch, login, people, who="a", workspace=None, specs=None):
    c = chain(scratch, people, who, workspace=workspace)
    turns = released(login, people, who, c["call"], specs or [
        {"question_text": "What is the caliper bolt torque?", "answer_text": "Reviewed value.",
         "evidence": (ev(), ev())},
        {"outcome": "refused", "refusal_reason": "no_evidence", "question_text": "And the rotor?"}])
    return c, turns


def owner_update(scratch, statement: str) -> None:
    _sql(scratch.db_admin, statement)


# --- the store (T-EV-2a, T-EV-3, T-EV-9; I-21, I-29) -------------------------------------------------------------

def test_release_records_references_in_citation_order_with_the_turn(scratch, login, people):
    """T-EV-2a, T-EV-3 (I-21, I-27): a release with three references commits them with the turn (inside the store's
    SAVEPOINT), ordinals 1..3 in the order given; a replay writes no new reference; a release without references is
    unchanged."""
    c = chain(scratch, people, "a")
    cited = [ev(version=v) for v in (3, 0, 7)]
    a = principal(people, "a")

    async def steps(store):
        cap = await store.capture(a, U(c["call"]))
        first = await store.release(a, cap, tool_call_id="tool-1", outcome="answered", response=RESPONSE,
                                    question_text="Q", answer_text="A", evidence=cited)
        replay = await store.release(a, cap, tool_call_id="tool-1", outcome="answered", response=RESPONSE,
                                     evidence=[ev()])
        plain = await store.release(a, cap, tool_call_id="tool-2", outcome="answered", response=RESPONSE)
        return first, replay, plain

    first, replay, plain = run_store(login, steps)
    assert isinstance(first, cs.Released) and replay.replayed and isinstance(plain, cs.Released)
    rows = admin(scratch, "SELECT turn_id, ordinal, evidence_id, state_version, digest FROM carvis.evidence_references "
                          "ORDER BY ordinal")
    assert rows == [(first.turn_id, i + 1, r.evidence_id, r.state_version, DIGEST) for i, r in enumerate(cited)]
    assert admin(scratch, "SELECT count(*) FROM carvis.turns") == [(2,)]


@pytest.mark.parametrize("evidence", [
    [cs.EvidenceReference("not-a-uuid", 1, DIGEST)],
    [ev(version=-1)], [ev(version=2_147_483_648)], [ev(version=True)], [ev(version=1.0)],
    [ev(digest="A" * 64)], [ev(digest="a" * 63)], [ev(digest="a" * 65)], [ev(digest=None)],
    [ev() for _ in range(33)],
    "not-a-sequence", [{"evidence_id": str(uuid.uuid4()), "state_version": 1, "digest": DIGEST}],
])
def test_invalid_references_are_refused_before_sql(evidence):
    """T-EV-9 (I-29): every invalid reference input is ``invalid_input`` before any SQL (the store never reaches the
    database)."""
    store = cs.DurableConversationStore(NoSql())
    outcome = asyncio_run(store.release(principal({"a": str(uuid.uuid4())}, "a"), fake_capture(), tool_call_id="t",
                                        outcome="answered", response=RESPONSE, evidence=evidence))
    assert outcome == cs.Refused("invalid_input")


def test_a_duplicate_evidence_id_is_refused_before_sql():
    """T-EV-9 (I-29): the same evidence ID twice in one answer is invalid input."""
    same = uuid.uuid4()
    store = cs.DurableConversationStore(NoSql())
    outcome = asyncio_run(store.release(principal({"a": str(uuid.uuid4())}, "a"), fake_capture(), tool_call_id="t",
                                        outcome="answered", response=RESPONSE,
                                        evidence=[ev(same, 1), ev(same, 2)]))
    assert outcome == cs.Refused("invalid_input")


def asyncio_run(coroutine):
    import asyncio
    return asyncio.run(coroutine)


def test_a_refused_reference_rolls_back_the_turn_event_and_state(scratch, login, people, monkeypatch):
    """T-EV-3 (I-21, I-29): with the store's digest check bypassed, the database CHECK refuses a reference; the release
    is ``invalid_input`` and the turn, its event, its state change and every reference are absent."""
    c = chain(scratch, people, "a")
    monkeypatch.setattr(cs, "_DIGEST", __import__("re").compile(r".{64}"))
    a = principal(people, "a")

    async def steps(store):
        cap = await store.capture(a, U(c["call"]))
        return await store.release(a, cap, tool_call_id="tool-1", outcome="answered", response=RESPONSE,
                                   state={"work_component": "brakes"}, evidence=[ev(), ev(digest="Z" * 64)])

    assert run_store(login, steps) == cs.Refused("invalid_input")
    for table in ("turns", "webhook_events", "evidence_references"):
        assert admin(scratch, f"SELECT count(*) FROM carvis.{table}") == [(0,)], table
    assert admin(scratch, f"SELECT work_component FROM carvis.conversations WHERE id = '{c['conversation']}'") == \
        [(None,)]


# --- history content (T-HIST-1 … T-HIST-3, T-HIST-8, T-TEXT; I-01, I-04, I-07, I-11) -----------------------------

def test_list_and_detail_show_metadata_outcome_reason_and_text(scratch, login, people):
    """T-HIST-1 (I-01): the list and detail show metadata, outcomes, the refusal reason and the text."""
    c, (t1, t2) = conversation_with_turns(scratch, login, people)
    listed, detail = get(login, ("/v1/conversations", headers("a")),
                         (f"/v1/conversations/{c['conversation']}", headers("a")))
    item = ok_json(listed)["items"][0]
    assert item["id"] == c["conversation"] and item["status"] == "open" and item["end_reason"] is None
    assert item["turn_count"] == 2 and item["preview"] == "What is the caliper bolt torque?"
    body = ok_json(detail)
    assert body["id"] == c["conversation"] and body["turns"]["next_cursor"] is None
    first, second = body["turns"]["items"]
    assert (first["id"], first["outcome"], first["refusal_reason"], first["question_text"], first["answer_text"],
            first["text_available"]) == (t1, "answered", None, "What is the caliper bolt torque?", "Reviewed value.",
                                         True)
    assert (second["id"], second["outcome"], second["refusal_reason"], second["question_text"],
            second["answer_text"]) == (t2, "refused", "no_evidence", "And the rotor?", None)
    assert [e["ordinal"] for e in first["evidence"]] == [1, 2] and second["evidence"] == []


def test_the_snapshot_of_every_turn_is_the_conversations(scratch, login, people):
    """T-HIST-3 (I-04; S-19): the list vehicle equals the snapshot's configuration; the detail's ``vehicle`` equals
    ``GET /v1/turns/{id}``'s ``vehicle`` for every turn of the page."""
    c, turns = conversation_with_turns(scratch, login, people)
    config = admin(scratch, f"SELECT config FROM carvis.vehicle_snapshots WHERE id = '{c['snapshot']}'")[0][0]
    responses = get(login, ("/v1/conversations", headers("a")),
                    (f"/v1/conversations/{c['conversation']}", headers("a")),
                    *[(f"/v1/turns/{t}", headers("a")) for t in turns])
    listed, detail, *turn_views = [ok_json(r) for r in responses]
    assert listed["items"][0]["vehicle"] == {"vehicle_id": c["vehicle"], "snapshot_id": c["snapshot"],
                                             "year": config["year"], "make": config["make"],
                                             "model": config["model"]}
    assert detail["vehicle"]["id"] == c["snapshot"] and detail["vehicle"]["config"] == config
    assert len(turn_views) == len(detail["turns"]["items"]) == 2
    for view, item in zip(turn_views, detail["turns"]["items"]):
        assert view["vehicle"] == detail["vehicle"]
        assert {k: v for k, v in view.items() if k != "vehicle"} == item


def test_response_keys_are_exactly_the_published_ones(scratch, login, people):
    """T-HIST-8 (I-11, I-13): payload and schema key sets are exactly the published fields; no derived state,
    pending question, call or tool-call ID, webhook response, latency, digest or stamp."""
    from tests.test_b2c_v1_api import v1_openapi

    c, turns = conversation_with_turns(scratch, login, people)
    app(scratch, people, "a", "UPDATE carvis.conversations SET work_component = 'brakes', "
                              f"pending_question = 'Pending?' WHERE id = '{c['conversation']}'", fetch=False)
    listed, detail, turn = [ok_json(r) for r in get(login, ("/v1/conversations", headers("a")),
                                                    (f"/v1/conversations/{c['conversation']}", headers("a")),
                                                    (f"/v1/turns/{turns[0]}", headers("a")))]
    summary = {"id", "status", "end_reason", "created_at", "last_activity_at", "ended_at", "vehicle", "turn_count",
               "preview", "simulated"}
    turn_keys = {"id", "conversation_id", "created_at", "outcome", "refusal_reason", "question_text", "answer_text",
                 "text_available", "evidence", "feedback", "simulated", "resolved_question", "delivery"}  # VC-4a
    assert set(listed) == {"items", "next_cursor"} and set(listed["items"][0]) == summary
    assert set(listed["items"][0]["vehicle"]) == {"vehicle_id", "snapshot_id", "year", "make", "model"}
    assert set(detail) == {"id", "status", "end_reason", "created_at", "last_activity_at", "ended_at", "vehicle",
                           "turns", "simulated"}
    # A real workspace (B7f): never labelled simulated.
    assert listed["items"][0]["simulated"] is False and detail["simulated"] is False and turn["simulated"] is False
    assert all(item["simulated"] is False for item in detail["turns"]["items"])
    assert set(detail["turns"]) == {"items", "next_cursor"} and set(detail["turns"]["items"][0]) == turn_keys
    assert set(turn) == turn_keys | {"vehicle"}
    provenance = {"title", "publisher", "revision", "page", "section", "table", "conditions"}  # M4-2, additive
    assert set(turn["evidence"][0]) == {"ordinal", "evidence_id", "version", "status"} | provenance
    schemas = v1_openapi()["components"]["schemas"]
    assert set(schemas["ConversationSummary"]["properties"]) == summary
    assert set(schemas["Turn"]["properties"]) == turn_keys
    assert set(schemas["TurnDetail"]["properties"]) == turn_keys | {"vehicle"}
    assert set(schemas["CitedEvidence"]["properties"]) == {"ordinal", "evidence_id", "version", "status"} | provenance
    rendered = json.dumps([listed, detail, turn])
    for absent in ("work_component", "brakes", "pending_question", "Pending?", "tool_call_id", "call_id",
                   "latency_ms", "state_version", "digest", DIGEST, "created_xact", "response"):
        assert absent not in rendered, absent


@pytest.mark.parametrize("case,question,answer,expire,available,preview", [
    ("text", "Q1 text?", "A1 text.", False, True, "Q1 text?"),
    ("never_written", None, None, False, False, None),
    ("expired", "Q1 text?", "A1 text.", True, False, None),
    ("answer_only", None, "A1 text.", False, True, None),
])
def test_text_present_absent_or_expired(scratch, login, people, case, question, answer, expire, available, preview):
    """T-TEXT-1…4 (I-07): the same turn with text, without text, with text nulled afterwards (B8's job, simulated by
    the owner), and with an answer but no question: the same metadata, ``text_available`` and the preview follow."""
    c = chain(scratch, people, "a")
    (turn,) = released(login, people, "a", c["call"], [{"question_text": question, "answer_text": answer,
                                                        "evidence": (ev(),)}])
    if expire:
        owner_update(scratch, f"UPDATE carvis.turns SET question_text = NULL, answer_text = NULL WHERE id = '{turn}'")
    listed, view = [ok_json(r) for r in get(login, ("/v1/conversations", headers("a")),
                                            (f"/v1/turns/{turn}", headers("a")))]
    assert view["text_available"] is available and listed["items"][0]["preview"] == preview
    assert view["question_text"] == (None if expire else question)
    assert view["answer_text"] == (None if expire else answer)
    assert (view["outcome"], len(view["evidence"]), listed["items"][0]["turn_count"]) == ("answered", 1, 1)


def test_preview_is_bounded_to_120_characters(scratch, login, people):
    """I-07, section 4: the preview is the first 120 characters of the first question still held: a first turn
    without a question (answer only) is skipped."""
    c = chain(scratch, people, "a")
    released(login, people, "a", c["call"], [{"answer_text": "answer only"}, {"question_text": "é" * 200},
                                             {"question_text": "later"}])
    (listed,) = [ok_json(r) for r in get(login, ("/v1/conversations", headers("a")))]
    assert listed["items"][0]["preview"] == "é" * 120


# --- history never reads the live vehicle (T-HIST-4; I-05) --------------------------------------------------------

def _views(login, conversation, turns, who="a"):
    return [ok_json(r) for r in get(login, ("/v1/conversations", headers(who)),
                                    (f"/v1/conversations/{conversation}", headers(who)),
                                    *[(f"/v1/turns/{t}", headers(who)) for t in turns])]


def test_an_ended_conversation_is_byte_identical_after_patch_archive_and_restore(scratch, login, people):
    """T-HIST-4a (I-05, I-26): a conversation ended by its user, then its vehicle PATCHed, archived and restored:
    the list item, the detail and the turn views are byte-identical."""
    c, turns = conversation_with_turns(scratch, login, people)
    app(scratch, people, "a", "UPDATE carvis.conversations SET ended_at = now(), end_reason = 'user' "
                              f"WHERE id = '{c['conversation']}'", fetch=False)
    before = _views(login, c["conversation"], turns)

    async def steps(client, runtime, engine):
        url = f"/v1/vehicles/{c['vehicle']}"
        patched = await client.patch(url, headers=headers("a"), json={"version": 1, "make": "Changed",
                                                                       "model": "Other"})
        archived = await client.delete(url, headers=headers("a"))
        restored = await client.post(f"{url}/restore", headers=headers("a"), json={"version": 3})
        return patched.status_code, archived.status_code, restored.status_code

    assert run(login, steps) == (200, 204, 200)
    assert _views(login, c["conversation"], turns) == before


def test_archiving_an_open_conversations_vehicle_changes_only_its_status(scratch, login, people):
    """T-HIST-4b (I-05): an open conversation whose vehicle is archived: the vehicle, the snapshot and every turn field
    are identical; only ``status``, ``end_reason`` (``vehicle_archived``) and ``ended_at`` change."""
    c, turns = conversation_with_turns(scratch, login, people)
    before = _views(login, c["conversation"], turns)
    assert get(login, (f"/v1/vehicles/{c['vehicle']}", headers("a")))[0].status_code == 200

    async def steps(client, runtime, engine):
        return (await client.delete(f"/v1/vehicles/{c['vehicle']}", headers=headers("a"))).status_code

    assert run(login, steps) == 204
    after = _views(login, c["conversation"], turns)
    changed = {"status", "end_reason", "ended_at"}
    for old, new in ((before[0]["items"][0], after[0]["items"][0]), (before[1], after[1])):
        assert {k: v for k, v in old.items() if k not in changed} == {k: v for k, v in new.items()
                                                                      if k not in changed}
        assert (old["status"], new["status"], new["end_reason"]) == ("open", "ended", "vehicle_archived")
        assert old["ended_at"] is None and new["ended_at"] is not None
    assert after[2:] == before[2:]


def test_history_survives_a_new_engine_and_app(scratch, login, people):
    """T-HIST-5 (I-06): a disposed engine and a fresh app (a restart) serve identical history."""
    c, turns = conversation_with_turns(scratch, login, people)
    assert _views(login, c["conversation"], turns) == _views(login, c["conversation"], turns)


# --- evidence (T-EV-6, T-EV-7, T-EV-8; I-25 … I-28) ---------------------------------------------------------------

def test_nothing_is_ever_presented_as_verified(scratch, login, people):
    """T-EV-6 (I-25, I-28): with references present, no response contains ``verified``; the published status enum is
    exactly ``["unresolved", "simulated"]`` (B7f), and a real workspace's evidence is only ever ``unresolved``."""
    from tests.test_b2c_v1_api import v1_openapi

    c, turns = conversation_with_turns(scratch, login, people)
    rendered = json.dumps(_views(login, c["conversation"], turns))
    assert "verified" not in rendered and rendered.count('"status": "unresolved"') == 2 * 2
    assert '"status": "simulated"' not in rendered and '"simulated": true' not in rendered
    status = v1_openapi()["components"]["schemas"]["EvidenceItem"]["properties"]["status"]
    assert status["enum"] == ["unresolved", "simulated"] and "verified" not in json.dumps(status)


def test_history_shows_the_recorded_versions_in_citation_order(scratch, login, people):
    """T-EV-7 (I-26; CAR-033/037 revision validity): the turn shows the recorded ``(evidence_id, version)`` pairs in
    citation order (IDs chosen out of ID order); a later answer citing the same evidence at a higher version, a PATCH
    and archive of the vehicle, and expired text change none of them."""
    c = chain(scratch, people, "a")
    ids = [uuid.UUID(f"{n:08x}-0000-4000-8000-000000000000") for n in (3, 1, 2)]
    (turn,) = released(login, people, "a", c["call"], [{"question_text": "Q", "evidence": [
        ev(ids[0], 5), ev(ids[1], 0), ev(ids[2], 9)]}])

    def recorded():
        view = ok_json(get(login, (f"/v1/turns/{turn}", headers("a")))[0])
        detail = ok_json(get(login, (f"/v1/conversations/{c['conversation']}", headers("a")))[0])
        assert detail["turns"]["items"][0]["evidence"] == view["evidence"]
        return [(e["ordinal"], e["evidence_id"], e["version"]) for e in view["evidence"]]

    expected = [(1, str(ids[0]), 5), (2, str(ids[1]), 0), (3, str(ids[2]), 9)]
    assert recorded() == expected
    released(login, people, "a", c["call"], [{"question_text": "Again", "evidence": [ev(ids[0], 6)]}])
    app(scratch, people, "a", f"UPDATE carvis.vehicles SET make = 'Changed' WHERE id = '{c['vehicle']}'", fetch=False)
    app(scratch, people, "a", f"UPDATE carvis.vehicles SET archived_at = now() WHERE id = '{c['vehicle']}'",
        fetch=False)
    owner_update(scratch, f"UPDATE carvis.turns SET question_text = NULL WHERE id = '{turn}'")
    assert recorded() == expected


def test_a_turn_and_its_references_become_visible_together(scratch, login, people):
    """T-EV-8 (I-27; S-7), stepped: a release holds its transaction open after inserting the turn and its references
    (the store's own statements); the turn is 404 from the app until commit, then shows every reference."""
    c = chain(scratch, people, "a")
    conn = tenant_connection(scratch, people, "a")
    try:
        turn = str(conn.execute(driver(cs.INSERT_TURN), {
            "call": c["call"], "tool_call_id": "tool-1", "question_text": "Q", "answer_text": "A",
            "outcome": "answered", "refusal_reason": None, "latency_ms": None}).fetchone()[0])
        for _ in range(3):
            conn.execute(driver(cs.INSERT_EVIDENCE), {"turn": turn, "evidence_id": uuid.uuid4(), "state_version": 1,
                                                      "digest": DIGEST})
        pending = get(login, (f"/v1/turns/{turn}", headers("a")),
                      (f"/v1/conversations/{c['conversation']}", headers("a")))
        conn.commit()
    finally:
        conn.close()
    assert pending[0].status_code == 404 and ok_json(pending[1])["turns"]["items"] == []
    view, detail = [ok_json(r) for r in get(login, (f"/v1/turns/{turn}", headers("a")),
                                            (f"/v1/conversations/{c['conversation']}", headers("a")))]
    assert [e["ordinal"] for e in view["evidence"]] == [1, 2, 3]
    assert detail["turns"]["items"][0]["evidence"] == view["evidence"]


# --- workspace, parameters and pagination (T-HIST-6, T-HIST-7, T-PAGE-1 … T-PAGE-4; I-08 … I-10) -----------------

def test_workspace_selection_on_every_route(scratch, login, people):
    """T-HIST-6 (I-09): malformed or repeated ``X-Workspace-Id`` is 422, a non-member workspace 404; the caller's
    own conversation in their shop workspace is 404 under the personal default and visible with the header."""
    c, turns = conversation_with_turns(scratch, login, people, workspace=people["ws"])
    paths = ("/v1/conversations", f"/v1/conversations/{c['conversation']}", f"/v1/turns/{turns[0]}")
    personal, shop = headers("a"), headers("a", people["ws"])
    responses = get(login, *[(p, personal) for p in paths], *[(p, shop) for p in paths],
                    *[(p, {**personal, "X-Workspace-Id": "not-a-uuid"}) for p in paths],
                    *[(p, headers("a", people["wb"])) for p in paths])
    assert ok_json(responses[0])["items"] == [] and [r.status_code for r in responses[1:3]] == [404, 404]
    assert [i["id"] for i in ok_json(responses[3])["items"]] == [c["conversation"]]
    assert [r.status_code for r in responses[4:6]] == [200, 200]
    assert [r.status_code for r in responses[6:9]] == [422] * 3
    assert [r.status_code for r in responses[9:12]] == [404] * 3

    async def repeated(client, runtime, engine):
        out = []
        for path in paths:
            out.append(await client.get(path, headers=[*auth("user-a").items(), ("X-Workspace-Id", people["wa"]),
                                                       ("X-Workspace-Id", people["ws"])]))
        return out
    assert [r.status_code for r in run(login, repeated)] == [422] * 3


def test_caller_supplied_identity_changes_nothing(scratch, login, people):
    """T-HIST-7 (I-10): user, workspace and vehicle identifiers in the query or a JSON body are ignored."""
    mine, _ = conversation_with_turns(scratch, login, people)
    theirs, their_turns = conversation_with_turns(scratch, login, people, who="b")
    forged = {"user_id": people["b"], "workspace_id": people["wb"], "vehicle_id": theirs["vehicle"]}
    paths = ("/v1/conversations", f"/v1/conversations/{mine['conversation']}", f"/v1/turns/{their_turns[0]}")

    async def steps(client, runtime, engine):
        out = []
        for path in paths:
            plain = await client.get(path, headers=headers("a"))
            query = await client.get(path, headers=headers("a"), params=forged)
            body = await client.request("GET", path, headers=headers("a"), json=forged)
            out.append((plain, query, body))
        return out

    for plain, query, body in run(login, steps):
        assert plain.status_code == query.status_code == body.status_code
        if plain.status_code == 200:
            assert plain.json() == query.json() == body.json()
    listed = run(login, steps)[0][1].json()
    assert [i["id"] for i in listed["items"]] == [mine["conversation"]]


@pytest.mark.parametrize("params,status", [
    ({}, 200), ({"limit": "1"}, 200), ({"limit": "100"}, 200), ({"limit": "0"}, 422), ({"limit": "101"}, 422),
    ({"limit": "+5"}, 422), ({"limit": "5.0"}, 422), ({"limit": " 5"}, 422), ({"limit": "1_0"}, 422),
    ([("limit", "5"), ("limit", "6")], 422),
])
def test_limit_and_repeated_parameters(scratch, login, people, params, status):
    """T-PAGE-1 (I-08): ``limit`` is plain digits 1–100 (default 25), each parameter at most once, on both paged
    routes."""
    c, _ = conversation_with_turns(scratch, login, people)
    responses = get(login, ("/v1/conversations", headers("a"), params),
                    (f"/v1/conversations/{c['conversation']}", headers("a"), params))
    assert [r.status_code for r in responses] == [status, status]


def test_a_repeated_cursor_is_refused_even_when_each_is_valid(scratch, login, people):
    """T-PAGE-1 (I-08): two individually valid cursors are 422 on both paged routes (each alone is 200)."""
    from api_v1.routes import encode_cursor

    c, _ = conversation_with_turns(scratch, login, people)
    lists = [encode_cursor(uuid.UUID("ffffffff-ffff-7fff-bfff-ffffffffffff")), encode_cursor(uuid.uuid4())]
    positions = [history.encode_position(1, 1), history.encode_position(1, 2)]
    path = f"/v1/conversations/{c['conversation']}"
    responses = get(login, ("/v1/conversations", headers("a"), [("cursor", v) for v in lists]),
                    (path, headers("a"), [("cursor", v) for v in positions]),
                    ("/v1/conversations", headers("a"), {"cursor": lists[0]}),
                    (path, headers("a"), {"cursor": positions[0]}))
    assert [r.status_code for r in responses] == [422, 422, 200, 200]


def test_malformed_cursors_are_refused(scratch, login, people):
    """T-PAGE-1 (I-08): a malformed list cursor and a malformed position cursor (wrong length, non-canonical, zero or
    out-of-range values, non-ASCII) are 422; the codec round-trips."""
    c, _ = conversation_with_turns(scratch, login, people)
    good = history.encode_position(1, 2)
    assert len(good) == 11 and history.decode_position(good) == (1, 2)

    def raw(generation, seq):
        return base64.urlsafe_b64encode(struct.pack(">II", generation, seq)).rstrip(b"=").decode()

    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    # The same 8 bytes with a padding bit set: decodes to (1, 2) but is not the canonical encoding.
    padded = good[:-1] + alphabet[alphabet.index(good[-1]) | 1]
    assert padded != good and base64.urlsafe_b64decode(padded + "=") == base64.urlsafe_b64decode(good + "=")
    positions = ["", "abc", good + "A", padded, raw(0, 1), raw(1, 0), raw(2 ** 31, 1), raw(1, 2 ** 31),
                 "é" * 11, "!" * 11, good.replace("A", "+")]
    lists = ["", "abc", "!" * 22, "A" * 21 + "="]
    responses = get(login, *[(f"/v1/conversations/{c['conversation']}", headers("a"), {"cursor": p})
                             for p in positions],
                    *[("/v1/conversations", headers("a"), {"cursor": p}) for p in lists])
    assert [r.status_code for r in responses] == [422] * (len(positions) + len(lists))


def test_cursor_walks_return_every_item_once_in_order(scratch, login, people):
    """T-PAGE-2 (I-08; S-14): 60 conversations newest first and 130 turns over 3 calls in asking order, walked by
    cursor with inserts between pages: every item once, in order."""
    v = add_vehicle(scratch, people, "a")
    s = add_snapshot(scratch, people, "a", v)
    app(scratch, people, "a", [f"INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES ('{s}')"] * 59,
        fetch=False)
    conversation = str(app(scratch, people, "a", f"INSERT INTO carvis.conversations (vehicle_snapshot_id) "
                                                 f"VALUES ('{s}') RETURNING id")[0][0])
    for generation, count in ((1, 50), (2, 50), (3, 30)):
        call = str(app(scratch, people, "a", f"INSERT INTO carvis.calls (conversation_id) VALUES ('{conversation}') "
                                             "RETURNING id")[0][0])
        app(scratch, people, "a", [f"INSERT INTO carvis.turns (call_id, tool_call_id, outcome) VALUES "
                                   f"('{call}', 'g{generation}-{n}', 'answered')" for n in range(count)], fetch=False)
    conversations = [str(r[0]) for r in admin(scratch, "SELECT id FROM carvis.conversations ORDER BY id DESC")]
    assert len(conversations) == 60

    def walk(path, size, insert):
        seen, cursor = [], None
        for _ in range(40):  # bounded: a cursor that never advances fails instead of looping
            body = ok_json(get(login, (path, headers("a"), {"limit": str(size),
                                                             **({"cursor": cursor} if cursor else {})}))[0])
            page = body["items"] if "items" in body else body["turns"]["items"]
            cursor = body["next_cursor"] if "items" in body else body["turns"]["next_cursor"]
            seen += [item["id"] for item in page]
            if cursor is None:
                return seen
            insert()
        pytest.fail("the cursor walk did not end")

    # Turns first (a later turn on the open call appears at the end of the walk) ...
    call = admin(scratch, "SELECT id FROM carvis.calls WHERE status = 'created'")[0][0]
    counter = iter(range(1000))
    walked = walk(f"/v1/conversations/{conversation}", 9, lambda: app(
        scratch, people, "a", f"INSERT INTO carvis.turns (call_id, tool_call_id, outcome) VALUES ('{call}', "
                              f"'late-{next(counter)}', 'answered')", fetch=False))
    expected = [str(r[0]) for r in admin(scratch, "SELECT t.id FROM carvis.turns t JOIN carvis.calls k "
                                                  "ON k.id = t.call_id ORDER BY k.generation, t.seq")]
    assert walked == expected and len(walked) > 130
    # ... then conversations, with a new conversation created between pages: it is newer than every cursor, so the
    # walk is exactly the list as it stood before the walk.
    created = []
    listed = walk("/v1/conversations", 7, lambda: created.append(app(
        scratch, people, "a", f"INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES ('{s}') RETURNING id")))
    assert listed == conversations
    assert len(created) == 8  # one between each of the 9 pages
    assert admin(scratch, "SELECT count(*) FROM carvis.conversations") == [(68,)]


def test_same_millisecond_ids_page_in_byte_order(scratch, login, people):
    """T-PAGE-3 (I-08; S-15): 250 conversations whose IDs share one millisecond: the cursor walk equals both
    ``ORDER BY id DESC`` and Python's UUID order (bytewise)."""
    v = add_vehicle(scratch, people, "a")
    s = add_snapshot(scratch, people, "a", v)
    millisecond = 0x0190_0000_0000
    ids = []
    for _ in range(250):
        rand = uuid.uuid4().int & ((1 << 80) - 1)
        value = (millisecond << 80) | rand
        value = (value & ~(0xF << 76)) | (0x7 << 76)            # version 7
        value = (value & ~(0x3 << 62)) | (0x2 << 62)            # RFC 4122 variant
        ids.append(uuid.UUID(int=value))
    values = ", ".join(f"('{i}', '{people['wa']}', '{people['a']}', '{s}', now(), 'user')" for i in ids)
    _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica",
         "INSERT INTO carvis.conversations (id, workspace_id, user_id, vehicle_snapshot_id, ended_at, end_reason) "
         f"VALUES {values}", "COMMIT")
    seen, cursor = [], None
    for _ in range(4):  # 250 rows in pages of 100: three pages; a cursor that never advances fails
        body = ok_json(get(login, ("/v1/conversations", headers("a"),
                                   {"limit": "100", **({"cursor": cursor} if cursor else {})}))[0])
        seen += [item["id"] for item in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    database = [str(r[0]) for r in admin(scratch, "SELECT id FROM carvis.conversations ORDER BY id DESC")]
    assert seen == database == [str(i) for i in sorted(ids, reverse=True)]


def test_turn_order_and_preview_follow_generation_and_seq_not_ids(scratch, login, people):
    """T-PAGE-4 (I-08; F-4, Claude r2 N-2): after release, the owner rewrites the turns' IDs (no row references them)
    to a permutation that is neither asking order nor its reverse (third < first < second), so neither ``ORDER BY id``
    nor ``ORDER BY id DESC`` matches; the detail order, the position cursor and the preview follow
    ``(generation, seq)``."""
    c = chain(scratch, people, "a")
    first, second = released(login, people, "a", c["call"], [{"question_text": "first"},
                                                              {"question_text": "second"}])
    call2 = str(app(scratch, people, "a", f"INSERT INTO carvis.calls (conversation_id) "
                                          f"VALUES ('{c['conversation']}') RETURNING id")[0][0])
    (third,) = released(login, people, "a", call2, [{"question_text": "third"}])
    new_first, new_second, new_third = ZERO[:-1] + "2", ZERO[:-1] + "3", ZERO[:-1] + "1"
    for old, new in ((first, new_first), (second, new_second), (third, new_third)):
        owner_update(scratch, f"UPDATE carvis.turns SET id = '{new}' WHERE id = '{old}'")
    first = new_first
    assert [str(r[0]) for r in admin(scratch, "SELECT id FROM carvis.turns ORDER BY id")] == \
        [new_third, first, new_second]
    listed, detail, paged = [ok_json(r) for r in get(
        login, ("/v1/conversations", headers("a")), (f"/v1/conversations/{c['conversation']}", headers("a")),
        (f"/v1/conversations/{c['conversation']}", headers("a"), {"limit": "1",
                                                                  "cursor": history.encode_position(1, 1)}))]
    assert [t["id"] for t in detail["turns"]["items"]] == [first, new_second, new_third]
    assert [t["question_text"] for t in detail["turns"]["items"]] == ["first", "second", "third"]
    assert listed["items"][0]["preview"] == "first"
    assert [t["id"] for t in paged["turns"]["items"]] == [new_second]
    assert paged["turns"]["next_cursor"] == history.encode_position(1, 2)


# --- isolation (T-ISO-1 … T-ISO-4, T-N8-1; I-02, I-03) -------------------------------------------------------------

def test_another_users_ids_are_404_like_unknown_and_malformed_ids(scratch, login, people):
    """T-ISO-1, T-HIST-2 (I-02, I-03): b's conversation and turn (another workspace) answer a with the same 404 as
    an unknown or malformed ID; a's list never shows b's conversations."""
    conversation_with_turns(scratch, login, people)
    theirs, their_turns = conversation_with_turns(scratch, login, people, who="b")
    unknown = str(uuid.uuid4())
    responses = get(login, *[(f"/v1/conversations/{i}", headers("a")) for i in (theirs["conversation"], unknown,
                                                                                 "not-a-uuid")],
                    *[(f"/v1/turns/{i}", headers("a")) for i in (their_turns[0], unknown, "not-a-uuid")],
                    ("/v1/conversations", headers("a")))
    shapes = {without_request_id(r) for r in responses[:6]}
    assert len(shapes) == 1 and next(iter(shapes))[0] == 404
    assert theirs["conversation"] not in json.dumps(ok_json(responses[6]))


def test_a_co_member_is_kept_out_by_the_application_filter_alone(scratch, login, people):
    """T-ISO-2 (I-02, I-03; section 2.4): in the shared workspace, after ``tenant_only_policies`` (which removes
    N-8's owner-only reads, M2 B5a), RLS lets co-member a read c's rows directly, yet a's history routes answer 404 for c's
    conversation and turn and a's list omits it."""
    c, turns = conversation_with_turns(scratch, login, people, who="c", workspace=people["ws"])
    tenant_only_policies(scratch)
    assert app(scratch, people, "a", f"SELECT count(*) FROM carvis.turns WHERE conversation_id = "
                                     f"'{c['conversation']}'") == [(2,)]
    assert app(scratch, people, "a", "SELECT count(*) FROM carvis.evidence_references") == [(2,)]
    shop = headers("a", people["ws"])
    listed, detail, turn = get(login, ("/v1/conversations", shop), (f"/v1/conversations/{c['conversation']}", shop),
                               (f"/v1/turns/{turns[0]}", shop))
    assert ok_json(listed)["items"] == []
    assert (detail.status_code, turn.status_code) == (404, 404)


def _workspaces(p, who) -> list[uuid.UUID]:
    return [uuid.UUID(w) for w in ctx(p, who)["app.workspace_ids"].strip("{}").split(",")]


def test_every_follow_up_statement_filters_by_owner_and_workspace(scratch, login, people):
    """T-ISO-3 (I-03; F-2), statement level, under ``tenant_only_policies``: the turn page and reference statements
    run by a with co-member c's conversation or turn IDs return nothing; run by a with a's own IDs from a's shop
    workspace while ``:ws`` is a's personal workspace, they return nothing; the gating statements likewise."""
    theirs, their_turns = conversation_with_turns(scratch, login, people, who="c", workspace=people["ws"])
    mine, my_turns = conversation_with_turns(scratch, login, people, who="a", workspace=people["ws"])
    tenant_only_policies(scratch)
    a, personal, shop = uuid.UUID(people["a"]), uuid.UUID(people["wa"]), uuid.UUID(people["ws"])
    with tenant_connection(scratch, people, "a") as conn:
        def rows(statement, **params):
            return conn.execute(driver(statement), params).fetchall()

        page = {"rows": 26, "generation": 0, "seq": 0}
        for conversation, turns, workspace in ((theirs["conversation"], their_turns, shop),
                                               (mine["conversation"], my_turns, personal)):
            ids = [uuid.UUID(t) for t in turns]
            assert rows(history.TURN_PAGE, id=conversation, ws=workspace, u=a, **page) == []
            assert rows(history.TURN_PAGE_AFTER, id=conversation, ws=workspace, u=a, **page) == []
            assert rows(history.REFERENCES, ids=ids, ws=workspace, u=a) == []
            assert rows(history.GET_CONVERSATION, id=conversation, ws=workspace, u=a) == []
            assert rows(history.GET_TURN, id=ids[0], ws=workspace, u=a) == []
            listed = rows(history.LIST_CONVERSATIONS, ws=workspace, u=a, rows=26)
            assert str(theirs["conversation"]) not in {str(r[0]) for r in listed}
        # a has no conversation in the personal workspace: the list there is empty (a's shop one is not in it).
        assert rows(history.LIST_CONVERSATIONS, ws=personal, u=a, rows=26) == []
        # Controls: each statement with a's own IDs in a's own selected workspace does return rows.
        ids = [uuid.UUID(t) for t in my_turns]
        assert len(rows(history.TURN_PAGE, id=mine["conversation"], ws=shop, u=a, **page)) == 2
        assert len(rows(history.TURN_PAGE_AFTER, id=mine["conversation"], ws=shop, u=a, **page)) == 2
        assert len(rows(history.REFERENCES, ids=ids, ws=shop, u=a)) == 2
        assert len(rows(history.GET_CONVERSATION, id=mine["conversation"], ws=shop, u=a)) == 1
        assert len(rows(history.GET_TURN, id=ids[0], ws=shop, u=a)) == 1
        assert [str(r[0]) for r in rows(history.LIST_CONVERSATIONS, ws=shop, u=a, rows=26)] == [mine["conversation"]]


def test_a_forged_cursor_only_bounds_the_callers_own_rows(scratch, login, people):
    """T-ISO-4 (I-03): a forged list cursor, and a list cursor encoding b's conversation ID, bound only a's own rows;
    a position cursor (which carries no conversation) pages only a's own conversation."""
    from api_v1.routes import encode_cursor

    mine, my_turns = conversation_with_turns(scratch, login, people)
    theirs, _ = conversation_with_turns(scratch, login, people, who="b")
    forged = encode_cursor(uuid.UUID("ffffffff-ffff-7fff-bfff-ffffffffffff"))
    listed, after_theirs, page = [ok_json(r) for r in get(
        login, ("/v1/conversations", headers("a"), {"cursor": forged}),
        ("/v1/conversations", headers("a"), {"cursor": encode_cursor(uuid.UUID(theirs["conversation"]))}),
        (f"/v1/conversations/{mine['conversation']}", headers("a"), {"cursor": history.encode_position(1, 1)}))]
    assert [i["id"] for i in listed["items"]] == [mine["conversation"]]
    assert [i["id"] for i in after_theirs["items"]] == [mine["conversation"]]  # b's ID is newer than a's
    assert [t["id"] for t in page["turns"]["items"]] == my_turns[1:]


def test_routes_answer_the_same_under_either_read_policy(scratch, login, people):
    """T-N8-1 and T-N8-4 (section 2.4), route part: each B6 route returns under the owner-only policies (M2 B5a) exactly
    what it returns under the workspace-wide ones before 0010, for the owner and for a co-member."""
    c, turns = conversation_with_turns(scratch, login, people, who="c", workspace=people["ws"])
    requests = [(p, headers(who, people["ws"])) for who in "ca"
                for p in ("/v1/conversations", f"/v1/conversations/{c['conversation']}", f"/v1/turns/{turns[0]}")]

    def shapes():
        return [(r.status_code, r.json() if r.status_code == 200 else without_request_id(r)) for r in
                get(login, *requests)]

    isolated = shapes()
    tenant_only_policies(scratch)
    assert shapes() == isolated
    assert [s for s, _ in isolated] == [200, 200, 200, 200, 404, 404]


# --- logs (T-LOG-1; I-35) -----------------------------------------------------------------------------------------

def test_logs_carry_no_text_digest_vin_or_configuration(scratch, login, people, caplog):
    """T-LOG-1 (I-35): release with references and every history route, with distinctive text in the question, answer
    and vehicle; none of it, nor the digest, reaches a log record."""
    vin = "1M8GDM9AXKP042788"
    digest = "d" * 64
    v = add_vehicle(scratch, people, "a")
    _sql(scratch.db_admin, f"UPDATE carvis.vehicles SET vin = '{vin}', model = 'MARKERMODEL' WHERE id = '{v}'")
    s = add_snapshot(scratch, people, "a", v, version=2)
    conversation = str(app(scratch, people, "a", f"INSERT INTO carvis.conversations (vehicle_snapshot_id) "
                                                 f"VALUES ('{s}') RETURNING id")[0][0])
    call = str(app(scratch, people, "a", f"INSERT INTO carvis.calls (conversation_id) VALUES ('{conversation}') "
                                         "RETURNING id")[0][0])
    markers = ("MARKER-QUESTION", "MARKER-ANSWER", "MARKERMODEL", vin, digest)
    with caplog.at_level(logging.DEBUG):
        (turn,) = released(login, people, "a", call, [{"question_text": "MARKER-QUESTION",
                                                       "answer_text": "MARKER-ANSWER",
                                                       "evidence": (ev(digest=digest),)}])
        responses = get(login, ("/v1/conversations", headers("a")), (f"/v1/conversations/{conversation}",
                                                                      headers("a")),
                        (f"/v1/turns/{turn}", headers("a")), (f"/v1/turns/{uuid.uuid4()}", headers("a")))
    assert [r.status_code for r in responses] == [200, 200, 200, 404]
    assert "MARKERMODEL" in responses[2].text  # the snapshot is returned to its owner, never logged
    records = [r for r in caplog.records if r.name.startswith("carvis")]
    assert any(r.getMessage() == "history_read" for r in records)
    rendered = " ".join(f"{r.getMessage()} {r.__dict__}" for r in records)
    for marker in markers:
        assert marker not in rendered, marker
