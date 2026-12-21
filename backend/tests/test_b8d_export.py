# ci-shard: db-2
"""M2 B8d: ``GET /v1/me/export`` through the real ``/v1`` app on PostgreSQL 16 (B8 design, section 8, test 20).

The schema is the newest one, so a column that a later migration adds to an exported table fails
``test_every_column_is_exported_or_left_out_for_a_reason`` until somebody decides about it. The order of the isolation level
and the context's first query is proved in ``test_b2b2_context.py``. Nothing here contacts a provider.
"""
from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import logging
import tempfile
import uuid
from datetime import datetime

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row
from sqlalchemy.ext.asyncio import AsyncSession

import main
from api_v1 import export
from api_v1.vehicles import ATTRIBUTES
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import ensure
from tests.test_b2c_v1_postgres import auth, run
from tests.test_b4_migration import (add_call, add_conversation, add_snapshot, add_vehicle, admin, app, archive,  # noqa: F401
                                     driver, login, set_state, tenant_connection)
from tests.test_b6_history import ev, released
from tests.test_b6_migration import made_up_citations

PATH = "/v1/me/export"

DELIVERY = ("delivery", "delivery_segment", "delivery_segments", "warning", "warning_noticed")
# Every column of the exported tables: the field that shows it, or why it is left out.
EXPORTED = {
    "users": {"id", "email", "display_name", "created_at"},
    "workspaces": {"id", "kind", "name", "created_at"},
    "memberships": {"role", "created_at"},  # created_at is member_since
    "vehicles": {"id", "workspace_id", "vin", "year", "make", "model", *ATTRIBUTES, "not_applicable", "source", "archived_at",
                 "version", "created_at", "updated_at"},
    "vehicle_snapshots": {"id", "workspace_id", "vehicle_id", "vehicle_version", "schema_version", "config", "config_hash",
                          "source", "confirmed_by", "confirmed_at"},  # confirmed_by is confirmed_by_you
    "conversations": {"id", "workspace_id", "vehicle_snapshot_id", "created_at", "last_activity_at", "ended_at", "end_reason",
                      "work_component", "work_operation", "work_spec_type", "pending_question", "grounded_turn_id",
                      "visual_hypothesis"},
    "calls": {"id", "conversation_id", "generation", "status", "vapi_call_id", "created_at", "ended_at", "end_reason",
              "bind_expires_at", "bound_at", "live_until"},
    "turns": {"id", "conversation_id", "call_id", "seq", "tool_call_id", "question_text", "answer_text", "outcome",
              "refusal_reason", "latency_ms", "created_at", "resolved_question",
              *DELIVERY},  # the delivery columns are the turn's delivery object (VC-4a)
    "evidence_references": {"ordinal", "evidence_id", "state_version"},
    "feedback": {"id", "kind", "comment", "created_at"},
}
CONTAINER = "the item it is inside, or linked to, shows it"
LEFT_OUT = {
    "users": {"auth_issuer": "sign-in identifier", "auth_subject": "sign-in identifier", "status": "always active here",
              "delete_after": "always empty while active", "updated_at": "no meaning for the person"},
    "workspaces": {"personal_owner_user_id": "the caller", "synthetic": "marks test workspaces",
                   "demonstration": "marks test workspaces (M4-8b)"},
    "memberships": {"workspace_id": CONTAINER, "user_id": "the caller"},
    "vehicles": {"archived_xact": "transaction number"},
    "vehicle_snapshots": {},
    "conversations": {"user_id": "the caller", "ended_xact": "transaction number", "state_version": "internal counter"},
    "calls": {"workspace_id": CONTAINER, "bind_nonce_hash": "secret"},
    "turns": {"workspace_id": CONTAINER, "vehicle_snapshot_id": CONTAINER, "created_xact": "transaction number"},
    "evidence_references": {"id": "internal", "workspace_id": CONTAINER, "conversation_id": CONTAINER, "turn_id": CONTAINER,
                            "digest": "check value of the source text", "created_at": "that of the turn"},
    "feedback": {"workspace_id": CONTAINER, "conversation_id": CONTAINER, "turn_id": CONTAINER, "user_id": "the caller"},
}


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", "head"))
    made_up_citations(scratch)
    return migrator


@pytest.fixture
def people(scratch, login):
    """As B4's, but the shop and its members are committed together: since 0015 a shop has an owner from the start."""
    out = {who: str(ensure(login, f"user-{who}")[1][0]) for who in "abc"}
    for who in "abc":
        out["w" + who] = str(admin(scratch, "SELECT id FROM carvis.workspaces "
                                            f"WHERE personal_owner_user_id = '{out[who]}'")[0][0])
    out["ws"] = str(uuid.uuid4())
    _sql(scratch.db_admin, "BEGIN", f"INSERT INTO carvis.workspaces (id, kind, name) VALUES ('{out['ws']}', 'shop', 'Shop')",
         f"INSERT INTO carvis.memberships VALUES ('{out['ws']}', '{out['a']}', 'owner'), "
         f"('{out['ws']}', '{out['c']}', 'member')", "COMMIT")
    return out


# --- helpers ------------------------------------------------------------------------------------------------------

def forced(scratch, *statements: str) -> None:
    """Values that no short path writes, set with the triggers off."""
    _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica", *statements, "COMMIT")


def own_work(scratch, login, people, who, snapshot) -> dict:
    """A conversation of ``who`` on ``snapshot`` with every column filled, two turns, evidence and a report."""
    mark = f"MARK-{who}"
    conversation = add_conversation(scratch, people, who, snapshot)
    call = add_call(scratch, people, who, conversation)
    first, second = released(login, people, who, call, [
        {"tool": f"{mark}-tool-{snapshot[-6:]}", "question_text": f"{mark} Frage?", "answer_text": f"{mark} Antwort “é”",
         "evidence": (ev(), ev(version=4))},
        {"outcome": "refused", "refusal_reason": "no_evidence", "question_text": f"{mark} again?"}])
    app(scratch, people, who, "INSERT INTO carvis.feedback (turn_id, kind, comment) "
                              f"VALUES ('{first}', 'incorrect', '{mark} Kommentar “é”')", fetch=False)
    set_state(scratch, people, who, conversation, first)
    forced(scratch,
           f"UPDATE carvis.turns SET latency_ms = 42, resolved_question = '{mark} resolved?', delivery = 'interrupted', "
           f"delivery_segment = 1, delivery_segments = 2, warning = 'partial', warning_noticed = true "
           f"WHERE id = '{first}'",  # VC-4a's columns
           f"UPDATE carvis.conversations SET pending_question = '{mark} pending?', "
           f"visual_hypothesis = '{{\"part\": \"{mark}\"}}' WHERE id = '{conversation}'",
           f"UPDATE carvis.calls SET status = 'active', vapi_call_id = '{mark}-{call[-12:]}', bound_at = now(), "
           f"bind_expires_at = now(), live_until = now() WHERE id = '{call}'")
    return {"conversation": conversation, "call": call, "turn": first, "turns": [first, second]}


@pytest.fixture
def world(scratch, login, people) -> dict:
    """``a``: work in the personal workspace and in the shop, on a snapshot that ``c`` confirmed. ``b`` (alone) and ``c``
    (in the same shop) have their own work. Every text of a person carries ``MARK-<who>``."""
    out = {}
    for who in "abc":
        _sql(scratch.db_admin, f"UPDATE carvis.users SET email = 'MARK-{who}@example.test', display_name = 'MARK-{who}' "
                               f"WHERE id = '{people[who]}'")
        vehicle = add_vehicle(scratch, people, who)
        forced(scratch, f"UPDATE carvis.vehicles SET vin = '1M8GDM9AXKP04278{ord(who) - 96}', model = 'MARK-{who}', "
                        "trim = 'Sport', not_applicable = '{engine}', "
                        "production_date = '2019-03' "
                        f"WHERE id = '{vehicle}'")
        snapshot = add_snapshot(scratch, people, who, vehicle)
        out[who] = {"vehicle": vehicle, "snapshot": snapshot, "personal": own_work(scratch, login, people, who, snapshot)}
    old = add_vehicle(scratch, people, "a")
    archive(scratch, people, "a", old)
    shop = [add_vehicle(scratch, people, "c", people["ws"]) for _ in range(3)]
    used = add_snapshot(scratch, people, "c", shop[0])
    confirmed = add_snapshot(scratch, people, "a", shop[1])
    strange = add_snapshot(scratch, people, "c", shop[2])
    out["c"]["shop"] = own_work(scratch, login, people, "c", used)
    out["a"]["shop"] = own_work(scratch, login, people, "a", used)  # ends a's personal conversation and its call
    out["snapshots"] = {out["a"]["snapshot"], used, confirmed}
    out["strange"], out["old"] = strange, old
    return out


def rows_of(scratch, table: str, where: str) -> list[dict]:
    with psycopg.connect(scratch.db_admin, row_factory=dict_row) as conn:
        return conn.execute(f"SELECT * FROM carvis.{table} WHERE {where} ORDER BY 1").fetchall()


def shown(value):
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%SZ") if value.utcoffset().total_seconds() == 0 else export.utc_timestamp(value)
    return str(value) if isinstance(value, uuid.UUID) else value


def fetch(login, who="a", **options) -> httpx.Response:
    async def steps(client, runtime, engine):
        return await client.get(PATH, headers=auth(f"user-{who}"))
    return run(login, steps, **options)


def document(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


def without_time(response) -> dict:
    return {name: value for name, value in document(response).items() if name != "exported_at"}


class Before:
    """Runs ``action`` once, immediately before the export sends ``statement``."""

    def __init__(self, monkeypatch, statement: str, action):
        self.done = False
        original = AsyncSession.execute

        async def execute(session, query, *args, **kwargs):
            if not self.done and str(query) == statement:
                self.done = True
                result = action()
                if asyncio.iscoroutine(result):
                    await result
            return await original(session, query, *args, **kwargs)

        monkeypatch.setattr(AsyncSession, "execute", execute)


def refused_503(response) -> None:
    assert response.status_code == 503, response.text
    body = response.json()["error"]
    assert (body["code"], body["retryable"]) == ("service_unavailable", True)
    assert "content-encoding" not in response.headers


# --- complete and own ---------------------------------------------------------------------------------------------

def test_every_column_is_exported_or_left_out_for_a_reason(scratch, head):
    """The export of a later column must be decided here, and then in the document."""
    for table, exported in EXPORTED.items():
        columns = {r[0] for r in admin(scratch, "SELECT attname FROM pg_attribute WHERE attnum > 0 AND NOT attisdropped "
                                                f"AND attrelid = 'carvis.{table}'::regclass")}
        assert exported.isdisjoint(LEFT_OUT[table]) and columns == exported | set(LEFT_OUT[table]), table


def test_the_document_holds_exactly_the_callers_rows(scratch, login, people, world):
    """Each exported column of each of the caller's rows is in the document with its value, and no other row is."""
    response = fetch(login)
    assert response.headers["content-encoding"] == "gzip" and response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"] == "application/json"
    body = document(response)
    assert list(body) == ["exported_at", "profile", "workspaces", "vehicles", "snapshots", "conversations", "calls", "turns"]
    export.Export.model_validate(body)
    a = people["a"]
    mine = f"conversation_id IN (SELECT id FROM carvis.conversations WHERE user_id = '{a}')"
    owned = {
        "users": f"id = '{a}'", "memberships": f"user_id = '{a}'",
        "workspaces": f"id IN ('{people['wa']}', '{people['ws']}')", "vehicles": f"workspace_id = '{people['wa']}'",
        "vehicle_snapshots": "id IN (" + ", ".join(f"'{s}'" for s in world["snapshots"]) + ")",
        "conversations": f"user_id = '{a}'", "calls": mine, "turns": mine,
        "evidence_references": mine, "feedback": f"user_id = '{a}'"}
    expected = {table: [{name: shown(value) for name, value in row.items() if name in EXPORTED[table] or name in (
        "turn_id", "workspace_id")} for row in rows_of(scratch, table, where)] for table, where in owned.items()}
    for table, exported in EXPORTED.items():  # every column has a value somewhere, or the comparison proves nothing
        for name in exported - {*ATTRIBUTES}:
            assert any(row[name] is not None for row in expected[table]), (table, name)

    assert body["profile"] == expected["users"][0]
    member = {row["workspace_id"]: row for row in expected["memberships"]}
    assert body["workspaces"] == [{**{k: row[k] for k in EXPORTED["workspaces"]}, "role": member[row["id"]]["role"],
                                   "member_since": member[row["id"]]["created_at"]} for row in expected["workspaces"]]
    for row in expected["vehicles"]:
        missing = row.pop("not_applicable")
        row["attributes"] = {name: {"state": "known" if value else "not_applicable" if name in missing else "unknown",
                                    "value": value} for name in ATTRIBUTES for value in [row.pop(name)]}
    assert body["vehicles"] == expected["vehicles"]
    assert {v["id"] for v in body["vehicles"]} == {world["a"]["vehicle"], world["old"]}  # an archived one too
    for row in expected["vehicle_snapshots"]:
        row["confirmed_by_you"] = row.pop("confirmed_by") == a
    assert body["snapshots"] == expected["vehicle_snapshots"]
    assert sorted(s["confirmed_by_you"] for s in body["snapshots"]) == [False, True, True]
    assert [c.pop("simulated") for c in body["conversations"]] == [False, False]  # real workspaces (B7f)
    assert body["conversations"] == expected["conversations"] and len(body["conversations"]) == 2
    assert body["calls"] == [{k: v for k, v in row.items() if k != "workspace_id"} for row in expected["calls"]]
    assert len(body["turns"]) == len(expected["turns"]) == 4
    evidence = sorted(expected["evidence_references"], key=lambda e: e["ordinal"])
    for item, row in zip(body["turns"], expected["turns"]):
        row.pop("workspace_id")
        assert item.pop("text_available") is True and item.pop("simulated") is False
        assert item.pop("evidence") == [{"ordinal": e["ordinal"], "evidence_id": e["evidence_id"],
                                         "version": e["state_version"], "status": "unresolved"}
                                        for e in evidence if e["turn_id"] == row["id"]]
        recorded = {column: row.pop(column) for column in DELIVERY}
        assert item.pop("delivery") == (None if recorded["delivery"] is None and recorded["warning"] is None else {
            "playback": recorded["delivery"], "segment": recorded["delivery_segment"],
            "segments": recorded["delivery_segments"], "warning": recorded["warning"],
            "noticed": recorded["warning_noticed"]})
        report = next((f for f in expected["feedback"] if f["turn_id"] == row["id"]), None)
        assert item.pop("feedback") == (report and {k: report[k] for k in EXPORTED["feedback"]})
        assert item == row
    assert len(expected["evidence_references"]) == 4 and len(expected["feedback"]) == 2
    for who in "bc":
        assert f"MARK-{who}" not in response.text and people[who] not in response.text
    assert world["strange"] not in response.text


def test_a_new_user_gets_an_empty_document(scratch, login):
    body = document(fetch(login, "new"))
    assert len(body["workspaces"]) == 1
    assert [body[n] for n in ("vehicles", "snapshots", "conversations", "calls", "turns")] == [[]] * 5


def test_each_layer_alone_keeps_other_people_out(scratch, login, people, world):
    """Without row-level security (the superuser) every statement still returns the caller's rows only; and row-level
    security alone gives ``b`` none of ``a``'s rows, when the statement asks for ``a``."""
    body = document(fetch(login))
    every_turn = [r[0] for r in admin(scratch, "SELECT id FROM carvis.turns")]
    params = {"after": export.FIRST, "rows": 500, "ids": every_turn, "u": uuid.UUID(people["a"])}
    with psycopg.connect(scratch.db_admin) as conn:
        assert [str(r[0]) for r in conn.execute(driver(export.PROFILE), params)] == [people["a"]]
        for name, statement, _ in export.LISTS:
            assert [str(r[0]) for r in conn.execute(driver(statement), params)] == [i["id"] for i in body[name]], name
        cited = [(str(r[0]), r[1]) for r in conn.execute(driver(export.EVIDENCE), params)]
        assert cited == [(t["id"], e["ordinal"]) for t in body["turns"] for e in t["evidence"]]
        assert {str(r[0]) for r in conn.execute(driver(export.FEEDBACK), params)} == {
            t["id"] for t in body["turns"] if t["feedback"]}
    with tenant_connection(scratch, people, "b") as conn:
        for statement in (export.PROFILE, *(s for _, s, _ in export.LISTS), export.EVIDENCE, export.FEEDBACK):
            assert conn.execute(driver(statement), params).fetchall() == [], statement


def test_a_workspace_the_caller_has_left_is_not_shown(scratch, login, people, world):
    """As in history. Nobody can leave one today."""
    forced(scratch, f"DELETE FROM carvis.memberships WHERE workspace_id = '{people['ws']}' AND user_id = '{people['a']}'")
    response = fetch(login)
    assert [c["id"] for c in document(response)["conversations"]] == [world["a"]["personal"]["conversation"]]
    assert people["ws"] not in response.text


def test_a_workspace_header_is_ignored(scratch, login, people, world):
    async def steps(client, runtime, engine):
        return [await client.get(PATH, headers={**auth("user-a"), **extra})
                for extra in ({}, {"X-Workspace-Id": people["wb"]})]
    plain, forged = run(login, steps)
    assert without_time(plain) == without_time(forged)


# --- one moment ---------------------------------------------------------------------------------------------------

def test_the_document_shows_one_moment(scratch, login, people, world, monkeypatch):
    """A vehicle committed before the first statement of the export (but after the context's own query), and a new call, a
    deleted report and cleared text committed between two statements, change nothing in it."""
    before = without_time(fetch(login))
    mine = world["a"]["shop"]

    def meanwhile():
        add_call(scratch, people, "a", mine["conversation"])  # also ends the open call
        app(scratch, people, "a", f"DELETE FROM carvis.feedback WHERE turn_id = '{mine['turn']}'", fetch=False)
        _sql(scratch.db_admin, "UPDATE carvis.turns SET question_text = NULL, answer_text = NULL "
                               f"WHERE id = '{mine['turn']}'")

    early = Before(monkeypatch, export.PROFILE, lambda: add_vehicle(scratch, people, "a"))
    late = Before(monkeypatch, export.CALLS, meanwhile)
    during = without_time(fetch(login))
    assert early.done and late.done
    assert during == before
    after = without_time(fetch(login))
    assert len(after["vehicles"]) == len(before["vehicles"]) + 1 and len(after["calls"]) == len(before["calls"]) + 1
    (turn,) = [t for t in after["turns"] if t["id"] == mine["turn"]]
    assert turn["feedback"] is None and turn["text_available"] is False


# --- size, connection, limits and failures --------------------------------------------------------------------------

def test_a_very_large_history_arrives_complete(scratch, login, people, world):
    """10,000 turns of 8,000 random characters: more than 32 MB, even compressed."""
    mine = world["a"]["shop"]
    forced(scratch, f"""INSERT INTO carvis.turns (workspace_id, conversation_id, vehicle_snapshot_id, call_id, seq,
            tool_call_id, question_text, answer_text, outcome)
        SELECT t.workspace_id, t.conversation_id, t.vehicle_snapshot_id, t.call_id, 100 + n, 'large-' || n, 'Q' || n,
               (SELECT string_agg(md5(random()::text || n || p), '') FROM generate_series(1, 250) AS p), 'answered'
          FROM carvis.turns AS t, generate_series(1, 10000) AS n WHERE t.id = '{mine["turn"]}'""")
    response = fetch(login)
    body = document(response)
    assert int(response.headers["content-length"]) > 32 * 1024 * 1024
    expected = admin(scratch, "SELECT t.id::text, md5(t.answer_text) FROM carvis.turns t JOIN carvis.conversations c "
                              f"ON c.id = t.conversation_id WHERE c.user_id = '{people['a']}' ORDER BY t.id")
    assert len(expected) == 10_004
    assert [(t["id"], t["answer_text"] and hashlib.md5(t["answer_text"].encode()).hexdigest())
            for t in body["turns"]] == expected


def test_no_connection_is_held_while_the_answer_is_sent(scratch, login, people, world):
    async def steps(client, runtime, engine):
        held = []

        async def watched(scope, receive, send):
            async def noted(message):
                held.append((message["type"], engine.sync_engine.pool.checkedout(), runtime.export_running.locked()))
                await send(message)
            await main.app(scope, receive, noted)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=watched), base_url="http://carvis") as other:
            response = await other.get(PATH, headers=auth("user-a"))
        return response, held

    response, held = run(login, steps)
    assert document(response)["turns"]
    assert held[0] == ("http.response.start", 0, False) and len(held) >= 3
    assert {(count, locked) for _, count, locked in held} == {(0, False)}


def test_two_a_minute_per_user_and_one_at_a_time(scratch, login, people, world, monkeypatch):
    async def steps(client, runtime, engine):
        busy = []

        async def meanwhile():
            busy.append(await client.get(PATH, headers=auth("user-b")))

        Before(monkeypatch, export.CALLS, meanwhile)
        mine = [await client.get(PATH, headers=auth("user-a")) for _ in range(3)]
        theirs = [await client.get(PATH, headers=auth("user-b")) for _ in range(2)]  # the busy answer did not count
        return busy, mine, theirs

    (busy,), mine, theirs = run(login, steps)
    refused_503(busy)
    assert int(busy.headers["retry-after"]) > 0
    assert [r.status_code for r in mine] == [200, 200, 429] and [r.status_code for r in theirs] == [200, 200]
    assert mine[2].json()["error"]["code"] == "rate_limited"


class FullDisk:
    """A temporary file on a disk that is full after ``room`` writes, or only when the last buffered data is written;
    closing it fails too."""

    def __init__(self, file, room: int):
        self.file, self.room = file, room

    def seek(self, position):
        raise OSError(errno.ENOSPC, "No space left on device")

    def write(self, data):
        if self.room == 0:
            raise OSError(errno.ENOSPC, "No space left on device")
        self.room -= 1
        return self.file.write(data)

    def close(self):
        self.file.close()
        raise OSError(errno.ENOSPC, "No space left on device")

    def __getattr__(self, name):
        return getattr(self.file, name)


def test_a_failure_is_503_and_leaves_nothing(scratch, login, people, world, monkeypatch, tmp_path, caplog):
    """Never a part of a document. Nothing stays behind: no file, no connection, no lock; the next export succeeds."""
    original = tempfile.TemporaryFile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    def lose_connection():
        _sql(scratch.admin, "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'b1_runtime' "
                            f"AND datname = '{scratch.database}' AND state = 'idle in transaction'")

    for failure in ("disk", "disk at the end", "no file", "time", "database"):
        files = []

        def temporary():
            if failure == "no file":
                raise OSError(errno.ENOSPC, "No space left on device")
            files.append(original())
            return FullDisk(files[-1], 5 if failure == "disk" else 1000) if "disk" in failure else files[-1]

        async def steps(client, runtime, engine):
            with monkeypatch.context() as patch:
                patch.setattr(export.tempfile, "TemporaryFile", temporary)
                if failure == "time":
                    patch.setattr(export, "DEADLINE_SECONDS", 0.5)
                    Before(patch, export.TURNS, lambda: asyncio.sleep(30))
                if failure == "database":
                    Before(patch, export.TURNS, lose_connection)
                failed = await client.get(PATH, headers=auth("user-a"))
            state = (engine.sync_engine.pool.checkedout(), runtime.export_running.locked())
            return failed, state, await client.get(PATH, headers=auth("user-a"))

        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            failed, state, again = run(login, steps)
        refused_503(failed)
        assert state == (0, False) and all(file.closed for file in files) and list(tmp_path.iterdir()) == [], failure
        assert len(files) == (0 if failure == "no file" else 1)
        assert document(again)["turns"]
        records = [r for r in caplog.records if r.name.startswith("carvis")]
        refusals = [r.carvis_fields for r in records if r.getMessage() == "v1_request_refused"]
        assert [f["reason"] for f in refusals] == ["export_failed"], failure
        rendered = " ".join(f"{r.getMessage()} {r.__dict__}" for r in records)
        assert "account_export" in rendered and "MARK-" not in rendered and people["a"] not in rendered
