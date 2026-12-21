# ci-shard: db-11
"""M2 B7f: the ``simulated`` label of Stage S, on the tool webhook and in ``/v1`` history and export.

Real PostgreSQL at the Brain's revision, through the real app (version 2 of ``/vapi-tool``, B5d; the answer transaction,
B7e). The label is the workspace's immutable ``synthetic`` marker (D-20); 07-brain asks for it "in spoken and displayed output
and durably in turns, history, evidence cards", and "never shown as verified".

- Every reply of the Brain, under the pin, without it (``brain_unavailable``), late (A6) and repeated, carries
  ``"simulated": true`` in the tool result; each turn, its conversation and the export say ``simulated: true``, and the
  answer's evidence has the status ``simulated``.
- A real workspace never does, even with the pin set: no ``simulated`` key in the tool result, ``simulated: false`` in
  ``/v1``, and evidence ``unresolved`` (``test_b6_history``, ``test_b8d_export``).
"""
from __future__ import annotations

import json

import psycopg
import pytest

from brain import answer
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import ensure
from tests.test_b4_migration import login  # noqa: F401
from tests.test_b5c_call_bind import calling
from tests.test_b5d_tool_webhook import ask, evidence, on_a_call, result, server, tool  # noqa: F401
from tests.test_b6_history import headers
from tests.test_b7e_stage_s import LABEL, spoken
from tests.test_b7f_adversarial import stage  # noqa: F401


@pytest.fixture
def head(scratch, migrator):  # noqa: F811
    """The shipped revision: the Brain's tables, and the feedback comment that history reads (M2 B8b)."""
    ok(run_alembic(migrator, "upgrade", "0024_voice_sessions"))  # history reads the delivery columns (VC-4a)
    return migrator


async def views(phone, conversation: str, workspace: str | None) -> tuple[dict, dict, list[dict], dict]:
    """The conversation as listed, its detail, each of its turns, and the caller's export."""
    h = headers("a", workspace)
    listed = (await phone.client.get("/v1/conversations", headers=h)).json()
    detail = (await phone.client.get(f"/v1/conversations/{conversation}", headers=h)).json()
    turns = [(await phone.client.get(f"/v1/turns/{t['id']}", headers=h)).json() for t in detail["turns"]["items"]]
    export = await phone.client.get("/v1/me/export", headers=headers("a"))
    assert export.status_code == 200, export.text
    item = next(c for c in listed["items"] if c["id"] == conversation)
    return item, detail, turns, export.json()


def test_every_reply_of_the_brain_is_labelled_simulated(stage, login, monkeypatch):  # noqa: F811
    brain, pin, conversation, _ = stage
    shop = str(brain.rows("SELECT workspace_id FROM carvis.conversations WHERE id = %s", conversation)[0][0])

    async def scenario(phone, provider):
        await on_a_call(phone, conversation)
        phone.runtime.brain_pin = pin
        first = await ask(phone, tool("t1", query="lug nut torque for installation"),
                          tool("t2", query="oil drain plug torque"), tool("t3", query="torque"))
        again = await ask(phone, tool("t1", query="lug nut torque for installation"))  # kept: the stored response
        phone.runtime.brain_pin = None
        unpinned = await ask(phone, tool("t4", query="lug nut torque for installation"))
        unpinned += await ask(phone, tool("t1", query="lug nut torque for installation"))  # a repeat, not kept
        phone.runtime.brain_pin = pin
        with monkeypatch.context() as m:
            m.setattr(answer.Clock, "fresh", lambda self: False)
            late = await ask(phone, tool("t5", query="lug nut torque for installation"))
        return [*first, *again, *unpinned, *late], await views(phone, conversation, shop)

    replies, (item, detail, turns, export) = calling(login, scenario)
    statuses = [spoken(e)[0] for e in replies]
    assert statuses[0] == statuses[3] == "answered" and statuses[4:6] == ["brain_unavailable"] * 2, statuses
    for entry in replies:
        assert result(entry)["simulated"] is True and spoken(entry)[1].startswith(LABEL), entry

    assert item["simulated"] is True and detail["simulated"] is True
    items = detail["turns"]["items"]
    assert len(items) == 5 and all(t["simulated"] is True for t in [*items, *turns])
    answered = [t for t in turns if t["outcome"] == "answered"]
    assert answered and all(t["evidence"] for t in answered)
    cited = [e for t in [*items, *turns] for e in t["evidence"]]
    assert cited and all(e["status"] == "simulated" for e in cited)
    rendered = json.dumps([item, detail, turns])
    assert "unresolved" not in rendered and "verified" not in rendered

    mine = [t for t in export["turns"] if t["conversation_id"] == conversation]
    assert len(mine) == 5 and all(t["simulated"] is True for t in mine)
    assert all(e["status"] == "simulated" for t in mine for e in t["evidence"]) and any(t["evidence"] for t in mine)
    assert next(c for c in export["conversations"] if c["id"] == conversation)["simulated"] is True


def test_a_real_workspace_is_never_labelled_even_with_the_pin(stage, scratch, login):  # noqa: F811
    brain, pin, synthetic, _ = stage
    a = str(ensure(login, "user-a")[1][0])
    with psycopg.connect(scratch.db_admin) as conn:
        personal = str(conn.execute("SELECT id FROM carvis.workspaces WHERE personal_owner_user_id = %s",
                                    (a,)).fetchone()[0])
        shop = str(conn.execute("SELECT workspace_id FROM carvis.conversations WHERE id = %s",
                                (synthetic,)).fetchone()[0])
        conn.execute("SET LOCAL ROLE carvis_app")
        conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                     (a, "{%s,%s}" % (personal, shop)))
        # One open conversation per user: the synthetic one ends first, by its owner.
        conn.execute("UPDATE carvis.conversations SET ended_at = now(), end_reason = 'user' WHERE id = %s", (synthetic,))
        vehicle = conn.execute("INSERT INTO carvis.vehicles (workspace_id, year, make, model) VALUES (%s, 2031, "
                               "'Zorvane', 'Quell Nine') RETURNING id", (personal,)).fetchone()[0]
        snapshot = conn.execute("INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) VALUES (%s, 1) "
                                "RETURNING id", (vehicle,)).fetchone()[0]
        conversation = str(conn.execute("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s) "
                                        "RETURNING id", (snapshot,)).fetchone()[0])

    async def scenario(phone, provider):
        await on_a_call(phone, conversation)
        phone.runtime.brain_pin = pin  # the switch is on; the workspace is real
        # The server refuses a real workspace (brain_unavailable); the transport stand-in of test_b5d_tool_webhook's
        # ``server`` fixture answers here instead, so the labels of a real workspace's answered turns are still checked.
        replies = await ask(phone, tool("r1", query="lug nut torque for installation"), tool("r2", query="torque"))
        return replies, await views(phone, conversation, None)

    replies, (item, detail, turns, export) = calling(login, scenario)
    for entry in replies:
        assert "simulated" not in result(entry), entry
        assert not (spoken(entry)[1] or "").startswith(LABEL), entry
    assert len(detail["turns"]["items"]) == 2
    assert item["simulated"] is False and detail["simulated"] is False
    assert all(t["simulated"] is False for t in [*detail["turns"]["items"], *turns])
    assert all(e["status"] == "unresolved" for t in turns for e in t["evidence"])
    mine = [t for t in export["turns"] if t["conversation_id"] == conversation]
    assert len(mine) == 2 and all(t["simulated"] is False for t in mine)
    assert next(c for c in export["conversations"] if c["id"] == conversation)["simulated"] is False


def test_an_unreadable_marker_fails_rather_than_reads_real():
    """No default: a marker that could not be read never becomes ``unresolved`` evidence (fail closed)."""
    from api_v1.history import evidence_status

    assert evidence_status(True) == "simulated" and evidence_status(False) == "unresolved"
    with pytest.raises(RuntimeError):
        evidence_status(None)
