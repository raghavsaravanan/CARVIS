# ci-shard: db-4
"""M2 B7e: Stage S through version 2 of ``/vapi-tool`` (B5d), on real PostgreSQL 16 at revision 0016.

A question in a synthetic workspace is answered by the Brain's answer transaction; every text, refusals too, is spoken as it
is and begins with "Simulated data." The harness is B5d's (``test_b5d_tool_webhook.py``), at the Brain's revision.
"""
from __future__ import annotations

import psycopg
import pytest

from brain import answer
from db.roles import PUBLISHER_ROLE, REVIEWER_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import ensure
from tests.test_b4_migration import login  # noqa: F401
from tests.test_b5c_call_bind import calling
from tests.test_b5d_tool_webhook import ask, evidence, on_a_call, result, server, tool  # noqa: F401
from tests.test_b7a2_decisions import HEAD, PUBLISHER, REVIEWER, Brain
from tests.test_b7d_scope import Shelf

LABEL = "Simulated data. "


@pytest.fixture
def head(scratch, migrator):  # noqa: F811
    """The Brain's revision, instead of B5c's."""
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def people(scratch, login):  # noqa: F811
    """User ``a`` with a personal workspace. Since 0015 a shop gets its owner in the transaction that creates it."""
    return {"a": str(ensure(login, "user-a")[1][0])}


def spoken(entry) -> tuple[str, str | None]:
    return result(entry)["status"], (entry.get("message") or {}).get("content")


def test_stage_s_through_the_webhook(scratch, login, people, monkeypatch):  # noqa: F811
    urls = {}
    for name, role in ((REVIEWER, REVIEWER_ROLE), (PUBLISHER, PUBLISHER_ROLE)):
        urls[name] = scratch.login(name)
        _sql(scratch.admin, f"GRANT {role} TO {name} WITH INHERIT TRUE, SET FALSE")
    brain = Brain(scratch, urls, {"a": people["a"]})
    try:
        brain.wait(0)
        shelf = Shelf(brain)
        shelf.add()
        brain.apply(REVIEWER)
        pin = brain.newest()[1]
        with psycopg.connect(scratch.db_admin) as conn:
            conn.execute("SET LOCAL ROLE carvis_app")
            conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                         (people["a"], "{%s}" % shelf.shop))
            vehicle = conn.execute("INSERT INTO carvis.vehicles (workspace_id, year, make, model) VALUES (%s, 2021, 'SimMotors', "
                                   "'Sim One') RETURNING id", (shelf.shop,)).fetchone()[0]
            snapshot = conn.execute("INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) VALUES (%s, 1) "
                                    "RETURNING id", (vehicle,)).fetchone()[0]
            conversation = conn.execute("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s) RETURNING id",
                                        (snapshot,)).fetchone()[0]

        async def scenario(phone, provider):
            await on_a_call(phone, conversation)
            phone.runtime.brain_pin = pin
            first = await ask(phone, tool("t1", query="lug nut torque for installation"),
                              tool("t2", query="oil filter torque for installation"), tool("t3", query="caliper torque"))
            again = await ask(phone, tool("t1", query="lug nut torque for installation"))
            phone.runtime.brain_pin = None
            unpinned = await ask(phone, tool("t4", query="lug nut torque for installation"))
            phone.runtime.brain_pin = pin
            monkeypatch.setattr(answer.Clock, "fresh", lambda self: False)
            late = await ask(phone, tool("t5", query="lug nut torque for installation"))
            return first, again, unpinned, late

        first, again, unpinned, late = calling(login, scenario)
        assert [spoken(e)[0] for e in first] == ["answered", "unsupported", "clarification"]
        assert all(spoken(e)[1].startswith(LABEL) for e in [*first, *again, *unpinned, *late])
        assert "103 newton meters" in spoken(first[0])[1] and result(first[0])["source_grounded"] is True
        assert spoken(again[0]) == spoken(first[0])  # evaluated again, and the same
        assert spoken(unpinned[0])[0] == spoken(late[0])[0] == "brain_unavailable"
        assert brain.rows("SELECT tool_call_id, outcome, refusal_reason FROM carvis.turns ORDER BY created_at") == [
            ("t1", "answered", None), ("t2", "refused", "unsupported"), ("t3", "clarification", "clarification"),
            ("t4", "refused", "brain_unavailable"), ("t5", "answered", None)]  # t5 was recorded, and not sent (A6)
    finally:
        brain.close()
