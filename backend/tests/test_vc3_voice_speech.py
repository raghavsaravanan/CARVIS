# ci-shard: db-10
"""VC-3 (ADR-0013 M6, M7; protocol 13 §5 "Repeats"): speech tickets through the real app on PostgreSQL.

- A6: the ticket hashes the spoken form of the recorded turn's text, read back through ``GET /v1/turns/{id}``.
- A8: the ticket verifies with the key the session start returned, and binds the caller, the conversation, the session, its
  generation, the turn and the utterance's key; another user's, a replayed and an altered ticket are refused.
- A9: the text shown, the turn and the ticket come from one reply and name one ``turn_id``.
- Repeat and continue (case 29): the same utterance again (its key) speaks the stored text only while the evaluation is
  unchanged; after the compiler's text changed, or the evidence was withdrawn, it is the new refusal or ``unverified``,
  with a ``refusal`` ticket bound to no turn, never the stored text.
- Reviewed phrases carry no ticket; without a signing key a session cannot start.
"""
from __future__ import annotations

import uuid

import pytest

from brain import compile as words
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b4_migration import login  # noqa: F401
from tests.test_b5d_tool_webhook import evidence, server  # noqa: F401
from tests.test_b6_history import headers
from tests.test_b7a2_decisions import REVIEWER
from tests.test_b7e_answer_path import close
from tests.test_m4_5_typed_question import TORQUE, conversation, world  # noqa: F401
from tests.test_vc2_voice_sessions import end, head, say, start, voice  # noqa: F401
from voice import spoken, tickets


def _key(started) -> bytes:
    body = started.json()["speech_key"]
    assert body["algorithm"] == "Ed25519" and len(body["key_id"]) == 16
    return tickets.unb64url(body["public_key"])


def _verify(reply: dict, public: bytes, user: str, ledger=None) -> dict:
    return tickets.verify(reply["speech"]["ticket"], public, user=uuid.UUID(user), ledger=ledger or tickets.NonceLedger())


def test_a6_a8_a9_one_reply_one_turn_one_ticket(world):
    c = conversation(world)

    async def scenario(client, runtime):
        started = await start(client, c["id"])
        session = started.json()["session_id"]
        answered = (await say(client, session, TORQUE, key="v1")).json()
        refused = (await say(client, session, "oil filter torque for installation", key="v2")).json()
        shop = headers("a") | {"X-Workspace-Id": world["shop"]}
        read = [(await client.get(f"/v1/turns/{r['turn']['id']}", headers=shop)).json() for r in (answered, refused)]
        hello = (await say(client, session, "hello", key="v3")).json()
        return started, answered, refused, read, hello

    started, answered, refused, read, hello = voice(world, scenario)
    public, session = _key(started), started.json()["session_id"]
    for reply, turn, status in ((answered, read[0], "answered"), (refused, read[1], "unsupported")):
        payload = _verify(reply, public, world["a"])
        # A9: what is shown, the turn record and the ticket are one turn.
        assert reply["turn"]["id"] == turn["id"] == payload["turn"] and reply["text"] == turn["answer_text"]
        # A6: the hash of the spoken form of the recorded text.
        said = spoken.spoken_form(turn["answer_text"])
        assert payload["spoken_sha256"] == tickets.sha256(said) == tickets.sha256(reply["speech"]["spoken_text"])
        assert payload["segments"] == [[s["kind"], s["values"], tickets.sha256(s["spoken"])]
                                       for s in reply["speech"]["segments"]]
        assert " ".join(s["spoken"] for s in reply["speech"]["segments"]) == said
        assert not any(ch.isdigit() for ch in said)
        # A8: bound to whose speech it is.
        assert (payload["kind"], payload["status"], payload["user"], payload["conversation"], payload["session"],
                payload["generation"]) == ("answer", status, world["a"], c["id"], session, started.json()["generation"])
        assert payload["utterance"] == tickets.utterance("v1" if status == "answered" else "v2")
        assert payload["exp"] - payload["iat"] <= tickets.LIFETIME_S
    assert "one hundred three newton meters" in answered["speech"]["spoken_text"]
    assert hello["speech"]["ticket"] is None and hello["text"] == hello["speech"]["spoken_text"]
    assert [s["kind"] for s in hello["speech"]["segments"]] == ["statement"]

    with pytest.raises(tickets.TicketRefused, match="other_user"):
        _verify(answered, public, world["b"])
    ledger = tickets.NonceLedger()
    _verify(answered, public, world["a"], ledger)
    with pytest.raises(tickets.TicketRefused, match="replayed"):
        _verify(answered, public, world["a"], ledger)
    body, signature = answered["speech"]["ticket"].split(".")
    altered = tickets.b64url(tickets.unb64url(body).replace(b'"answered"', b'"refused!"'))
    with pytest.raises(tickets.TicketRefused, match="forged"):
        tickets.verify(f"{altered}.{signature}", public, user=uuid.UUID(world["a"]), ledger=tickets.NonceLedger())


def test_case_29_repeat_and_continue_speak_the_stored_text_only_while_unchanged(world, monkeypatch):
    c = conversation(world)
    record = str(world["brain"].rows("SELECT id FROM carvis.evidence_records ORDER BY id LIMIT 1")[0][0])

    async def scenario(client, runtime):
        session = (await start(client, c["id"])).json()["session_id"]
        first = (await say(client, session, TORQUE, key="v1")).json()
        unchanged = (await say(client, session, TORQUE, key="v1")).json()  # "repeat" or "continue": the same utterance
        monkeypatch.setattr(words, "LABEL", "Simulated.")  # the compiler's text changed
        relabelled = (await say(client, session, TORQUE, key="v1")).json()
        monkeypatch.setattr(words, "LABEL", "Simulated data.")
        world["brain"].apply(REVIEWER, world["brain"].decide("withdraw", record))
        runtime.brain_pin = close(world["brain"])
        withdrawn = (await say(client, session, TORQUE, key="v1")).json()
        return first, unchanged, relabelled, withdrawn

    first, unchanged, relabelled, withdrawn = voice(world, scenario)
    for reply in (first, unchanged):
        assert reply["status"] == "answered" and reply["turn"]["id"] == first["turn"]["id"]
        assert reply["text"] == first["text"] and reply["speech"]["spoken_text"] == first["speech"]["spoken_text"]
    p1, p2 = (tickets.json.loads(tickets.unb64url(r["speech"]["ticket"].split(".")[0])) for r in (first, unchanged))
    assert p1["spoken_sha256"] == p2["spoken_sha256"] and p1["turn"] == p2["turn"] and p1["nonce"] != p2["nonce"]
    for reply, status in ((relabelled, "unverified"), (withdrawn, "unsupported")):
        assert reply["status"] == status and reply["turn"] is None and reply["text"] != first["text"]
        assert reply["text"].startswith("Simulated") and "newton" not in reply["text"]  # the label was changed, too
        payload = tickets.json.loads(tickets.unb64url(reply["speech"]["ticket"].split(".")[0]))
        assert (payload["kind"], payload["turn"], payload["status"]) == ("refusal", None, status)
        assert payload["spoken_sha256"] == tickets.sha256(spoken.spoken_form(reply["text"]))
        assert payload["spoken_sha256"] != p1["spoken_sha256"]
    turns = world["brain"].rows("SELECT t.tool_call_id FROM carvis.turns AS t")
    assert len(turns) == 1  # a repeat adds no turn


def test_without_a_signing_key_no_session_starts(world):
    c = conversation(world)

    async def scenario(client, runtime):
        runtime.speech_key = None
        return await start(client, c["id"]), await say(client, str(uuid.uuid4()), TORQUE, key="x")

    started, said = voice(world, scenario)
    assert [(r.status_code, r.json()["error"]["code"]) for r in (started, said)] == [(503, "service_unavailable")] * 2
    assert world["brain"].rows("SELECT count(*) FROM carvis.calls") == [(0,)]


def test_ending_the_session_makes_its_utterances_stale(world):
    """A13 on the server: after End, an utterance of that session gets no reply, so no ticket, at all."""
    c = conversation(world)

    async def scenario(client, runtime):
        session = (await start(client, c["id"])).json()["session_id"]
        await end(client, session)
        return await say(client, session, TORQUE, key="late")

    late = voice(world, scenario)
    assert (late.status_code, late.json()["error"]["code"]) == (409, "stale_generation")
