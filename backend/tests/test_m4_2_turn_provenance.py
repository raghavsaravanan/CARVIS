# ci-shard: db-6
"""M4-2: the provenance of cited evidence on ``GET /v1/turns/{id}`` and the conversation detail, on real PostgreSQL.

Real PostgreSQL at the shipped revision, through the real app: a Stage S answer is asked through version 2 of ``/vapi-tool``
(B5d, the answer transaction of B7e), then read back. The rules (``docs/architecture/05-api-v1.md``, ``GET /v1/turns/{id}``):

- the provenance is that of exactly the recorded ``(evidence_id, state_version)`` and digest, never of a later version;
- after source removal (0018) the erased fields are null and the item is still there;
- a record of another workspace's scope never resolves, even one of another workspace of the same user;
- the source's words (section, table, conditions) are given only where its rights allow excerpts;
- ``status`` stays ``simulated`` (or ``unresolved``), never ``verified``.

A reference that no runtime path can write (another version, digest or scope) is made by changing the recorded row as the
administrator with ``session_replication_role = replica``, which skips its admit trigger and foreign keys.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import psycopg
import pytest

from brain.contracts import Evidence, serialize
from db.roles import PUBLISHER_ROLE, REVIEWER_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import ensure
from tests.test_b4_migration import login  # noqa: F401
from tests.test_b5c_call_bind import calling
from tests.test_b5d_tool_webhook import ask, evidence, on_a_call, server, tool  # noqa: F401
from tests.test_b6_history import headers
from tests.test_b7a2_decisions import PUBLISHER, REVIEWER, Brain
from tests.test_b7a_knowledge import DOCUMENT, FRAGMENT, REVISION, RIGHTS
from tests.test_b7d_scope import Shelf

HEAD = "0024_voice_sessions"  # history reads the delivery columns of 0024 (VC-4a)
QUESTION = "lug nut torque for installation"
CONDITIONS = ["With the vehicle on its wheels"]
TABLE = "Wheel fastener torque"
FIELDS = ("title", "publisher", "revision", "page", "section", "table", "conditions")


@pytest.fixture
def head(scratch, migrator):  # noqa: F811
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


def cited_text(shelf: Shelf, source: dict | None = None, value: int = 103, **subject) -> str:
    """A torque (a wheel nut's by default) with its own conditions and a table name, in the shelf's scope."""
    content = json.loads(shelf.text(value=value, source=source, **subject))
    content["body"]["conditions"] = CONDITIONS
    content["source"]["table"] = TABLE
    return serialize(Evidence.model_validate_json(json.dumps(content)))


@pytest.fixture
def world(scratch, login):  # noqa: F811
    urls = {}
    for name, role in ((REVIEWER, REVIEWER_ROLE), (PUBLISHER, PUBLISHER_ROLE)):
        urls[name] = scratch.login(name)
        _sql(scratch.admin, f"GRANT {role} TO {name} WITH INHERIT TRUE, SET FALSE")
    a = str(ensure(login, "user-a")[1][0])
    brain = Brain(scratch, urls, {"a": a})
    try:
        brain.wait(0)
        mine, other = Shelf(brain), Shelf(brain)  # two synthetic shops, both of user a
        record = str(mine.many([cited_text(mine)])[0])
        foreign = str(other.add(value=104))
        brain.apply(REVIEWER)
        with psycopg.connect(scratch.db_admin) as conn:
            conn.execute("SET LOCAL ROLE carvis_app")
            conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                         (a, "{%s}" % mine.shop))
            vehicle = conn.execute("INSERT INTO carvis.vehicles (workspace_id, year, make, model) VALUES (%s, 2021, "
                                   "'SimMotors', 'Sim One') RETURNING id", (mine.shop,)).fetchone()[0]
            snapshot = conn.execute("INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) VALUES (%s, 1) "
                                    "RETURNING id", (vehicle,)).fetchone()[0]
            conversation = str(conn.execute("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s) "
                                            "RETURNING id", (snapshot,)).fetchone()[0])
        yield SimpleNamespace(brain=brain, pin=brain.newest()[1], conversation=conversation, mine=mine, other=other,
                              record=record, foreign=foreign, admin=scratch.db_admin)
    finally:
        brain.close()


def answered(world, login, then=None):  # noqa: F811
    """Ask once under the pin; run ``then(turn_id)`` between the answer and the reads; the turn read and the detail's
    items."""
    async def scenario(phone, provider):
        await on_a_call(phone, world.conversation)
        phone.runtime.brain_pin = world.pin
        await ask(phone, tool("t1", query=QUESTION))
        h = headers("a", world.mine.shop)
        detail = (await phone.client.get(f"/v1/conversations/{world.conversation}", headers=h)).json()
        (turn_id,) = [t["id"] for t in detail["turns"]["items"]]
        if then is not None:
            then(turn_id)
        detail = (await phone.client.get(f"/v1/conversations/{world.conversation}", headers=h)).json()
        turn = await phone.client.get(f"/v1/turns/{turn_id}", headers=h)
        assert turn.status_code == 200, turn.text
        return turn.json(), detail["turns"]["items"][0]
    turn, item = calling(login, scenario)
    assert turn["evidence"] == item["evidence"]  # the detail and the turn read say the same
    assert turn["outcome"] == "answered" and len(turn["evidence"]) == 1, turn
    assert "verified" not in json.dumps([turn, item])
    return turn


def as_admin(world, statement: str, *params) -> None:
    with psycopg.connect(world.admin) as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(statement, params or None)


def recorded(world, turn_id) -> tuple:
    with psycopg.connect(world.admin) as conn:
        return conn.execute("SELECT evidence_id::text, state_version, digest FROM carvis.evidence_references "
                            "WHERE turn_id = %s", (turn_id,)).fetchone()


def unresolved(item) -> bool:
    return all(item[name] is None for name in FIELDS)


def test_a_simulated_answer_carries_the_provenance_of_its_record(world, login):  # noqa: F811
    with psycopg.connect(world.admin) as conn:
        title, publisher, label = conn.execute(
            "SELECT d.title, d.publisher, v.label FROM carvis.source_documents AS d JOIN carvis.document_revisions AS v "
            "ON v.document_id = d.id WHERE v.id = %s", (world.mine.source["revision_id"],)).fetchone()
        content = json.loads(conn.execute("SELECT content FROM carvis.evidence_records WHERE id = %s",
                                          (world.record,)).fetchone()[0])
    (item,) = answered(world, login)["evidence"]
    assert item["evidence_id"] == world.record and item["status"] == "simulated"
    assert (item["title"], item["publisher"], item["revision"]) == (title, publisher, label)
    assert (item["page"], item["section"], item["table"]) == (content["source"]["page"], "Wheels", TABLE)
    assert item["conditions"] == CONDITIONS
    assert "excerpt" not in item and content["source"]["excerpt"] not in json.dumps(item)


def test_the_recorded_version_resolves_and_never_another(world, login):  # noqa: F811
    brain, record = world.brain, world.record
    seen = {}

    def then(turn_id):
        evidence_id, version, digest = recorded(world, turn_id)
        assert (evidence_id, version) == (record, brain.state(record)[0])
        brain.apply(REVIEWER, brain.decide("withdraw", record))  # a later version of the record
        assert brain.state(record)[:2] == (version + 1, "withdrawn")
        seen.update(version=version, digest=digest, turn=turn_id)

    (item,) = answered(world, login, then)["evidence"]
    assert item["version"] == seen["version"] and item["title"] is not None and item["conditions"] == CONDITIONS



@pytest.mark.parametrize("change, value", [("state_version", 0), ("digest", "f" * 64)])
def test_another_version_or_digest_never_resolves(world, login, change, value):  # noqa: F811
    """A recorded version that has no decision is not resolved, though later versions exist; nor is another digest."""
    def then(turn_id):
        as_admin(world, f"UPDATE carvis.evidence_references SET {change} = %s WHERE turn_id = %s", value, turn_id)

    (item,) = answered(world, login, then)["evidence"]
    assert unresolved(item) and item["evidence_id"] == world.record and item["status"] == "simulated", item


def test_content_that_is_not_the_cited_bytes_gives_no_locator(world, login):  # noqa: F811
    """A record row whose content is not the cited digest's bytes (only an administrator could write one) gives no page,
    section, table or conditions: they are read only from the bytes that were cited."""
    other = cited_text(world.mine, value=106)

    def then(turn_id):
        as_admin(world, "UPDATE carvis.evidence_records SET content = %s WHERE id = %s", other, world.record)

    (item,) = answered(world, login, then)["evidence"]
    assert item["title"] is not None
    assert (item["page"], item["section"], item["table"], item["conditions"]) == (None, None, None, None), item


def test_a_removed_source_leaves_the_item_without_its_words(world, login):  # noqa: F811
    def then(turn_id):
        world.brain.apply(REVIEWER, {"decision": "end_rights", "document": world.mine.source["document"]})

    turn = answered(world, login, then)
    (item,) = turn["evidence"]
    assert turn["answer_text"] is None  # erased with the source (0018)
    assert item["evidence_id"] == world.record and item["status"] == "simulated"
    assert unresolved(item), item


def test_a_record_of_another_workspace_never_resolves(world, login):  # noqa: F811
    """The other shop is the same user's, so row security alone would show its record: the scope filter decides."""
    version = world.brain.state(world.foreign)[0]
    digest = world.brain.digest(world.foreign)

    def then(turn_id):
        as_admin(world, "UPDATE carvis.evidence_references SET evidence_id = %s, state_version = %s, digest = %s "
                        "WHERE turn_id = %s", world.foreign, version, digest, turn_id)

    (item,) = answered(world, login, then)["evidence"]
    assert item["evidence_id"] == world.foreign and item["version"] == version
    assert unresolved(item) and item["status"] == "simulated", item


def test_no_words_of_a_source_without_excerpt_rights(world, login):  # noqa: F811
    with psycopg.connect(world.admin) as conn:
        document = conn.execute(DOCUMENT, (world.mine.scope, True)).fetchone()[0]
        conn.execute(RIGHTS, (document, "synthetic", True, False))
        revision = conn.execute(REVISION, (document, "2", "b" * 64)).fetchone()[0]
        fragment = conn.execute(FRAGMENT, (revision, "y")).fetchone()[0]
    closed = {"document": str(document), "revision_id": str(revision), "fragment_ids": [str(fragment)]}
    # The protocol never verifies or publishes such a record ("the source does not allow storing and excerpts"), so its
    # decision is written as the administrator: only the reader's own rule is tested here.
    record = str(world.mine.many([cited_text(world.mine, source=closed, value=105, component="oil_drain_plug")], "pending")[0])
    version, digest = 1, world.brain.digest(record)
    as_admin(world, "INSERT INTO carvis.brain_decisions (record_id, version, update_number, decision, digest) "
                    "VALUES (%s, 1, %s, 'publish', %s)", record, world.brain.newest()[0], digest)

    def then(turn_id):
        as_admin(world, "UPDATE carvis.evidence_references SET evidence_id = %s, state_version = %s, digest = %s "
                        "WHERE turn_id = %s", record, version, digest, turn_id)

    (item,) = answered(world, login, then)["evidence"]
    assert (item["title"], item["publisher"], item["revision"]) == ("T", "P", "2") and item["page"] is not None
    assert (item["section"], item["table"], item["conditions"]) == (None, None, None), item
