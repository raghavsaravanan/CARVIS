# ci-shard: db-7
"""M2 B6b: feedback on an answer through the real ``/v1`` app, and at database level, on PostgreSQL 16.

Each test names the B6b design's test ID and invariant rows (design sections 1, 5 and 9). Stepped tests hold a request
between two of its own statements by wrapping the session's ``execute`` (:class:`Hold`), wait for another backend's lock
wait through ``pg_stat_activity`` only where the design says one occurs, and never sleep as synchronization. Shared
workspaces are seeded as the admin, as in B4 and B6a. Nothing here contacts a provider.
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid

import psycopg
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from api_v1 import feedback as fb
from api_v1 import history
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import as_role
from tests.test_b2c_v1_postgres import run
from tests.test_b4_migration import (add_turn, admin, app, archive, chain, ctx, driver, end_conversation,  # noqa: F401
                                     login, people, refused, tenant_connection, wait_until_blocked)
from tests.test_b6_history import headers, without_request_id
from tests.test_b6_migration import made_up_citations, tenant_only_policies

HEAD = "0017_feedback_comment"  # the feedback statements need the column of 0017 (M2 B8b)
KINDS = ("incorrect", "unhelpful", "missing")
FINGERPRINT = "a" * 64
TENANT = "workspace_id = ANY (nullif(current_setting('app.workspace_ids', true), '')::uuid[])"


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    made_up_citations(scratch)
    return migrator


# --- helpers ------------------------------------------------------------------------------------------------------

def path(turn: str) -> str:
    return f"/v1/turns/{turn}/feedback"


def keyed(who: str, key: str | None, workspace: str | None = None) -> dict[str, str]:
    return {**headers(who, workspace), **({"Idempotency-Key": key} if key else {})}


def post(client, turn, who="a", kind="incorrect", key=None, workspace=None):
    return client.post(path(turn), headers=keyed(who, key, workspace), json={"kind": kind})


def delete(client, turn, who="a", workspace=None):
    return client.delete(path(turn), headers=headers(who, workspace))


def call(login, steps, **options):
    """Run ``steps(client)`` against the app."""
    async def scenario(client, runtime, engine):
        return await steps(client)
    return run(login, scenario, **options)


def sequence(login, *requests):
    """Each ``(function, args, kwargs)`` of :func:`post` or :func:`delete`, one after another; the responses."""
    async def steps(client):
        return [await function(client, *args, **kwargs) for function, args, kwargs in requests]
    return call(login, steps)


def turns(scratch, people, who="a", count=1, workspace=None) -> tuple[dict, list[str]]:
    c = chain(scratch, people, who, workspace=workspace)
    return c, [add_turn(scratch, people, who, c["call"], f"tool-{n}") for n in range(count)]


def reports(scratch) -> list[tuple]:
    return admin(scratch, "SELECT turn_id::text, user_id::text, workspace_id::text, kind FROM carvis.feedback "
                          "ORDER BY created_at, id")


def slots(scratch) -> list[tuple]:
    return admin(scratch, "SELECT key, response ->> 'turn_id', response ->> 'id' FROM carvis.idempotency_keys "
                          "WHERE operation = 'create_feedback' ORDER BY key")


def code(response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


def tenant_shape(scratch, table: str) -> None:
    """Replace every policy on ``table`` with the tenant shape for ``carvis_app``, so a statement's own user and
    workspace filters are tested alone."""
    names = [r[0] for r in admin(scratch, f"SELECT polname FROM pg_policy WHERE polrelid = 'carvis.{table}'::regclass")]
    _sql(scratch.db_admin, *[f"DROP POLICY {name} ON carvis.{table}" for name in names],
         *[f"CREATE POLICY tenant_{c.lower()} ON carvis.{table} FOR {c} TO carvis_app USING ({TENANT})"
           for c in ("SELECT", "DELETE")])


class Hold:
    """Holds the first execution of ``statement`` (matched by its start) before or after it runs, until released."""

    def __init__(self, monkeypatch, statement: str, *, when: str):
        self.statement, self.when, self.used = statement, when, False
        self.reached, self.release = asyncio.Event(), asyncio.Event()
        original = AsyncSession.execute

        async def execute(session, clause, *args, **kwargs):
            mine = not self.used and str(getattr(clause, "text", "")).startswith(self.statement)
            if mine:
                self.used = True
                if self.when == "before":
                    await self._wait()
            result = await original(session, clause, *args, **kwargs)
            if mine and self.when == "after":
                await self._wait()
            return result

        monkeypatch.setattr(AsyncSession, "execute", execute)

    async def _wait(self) -> None:
        self.reached.set()
        await self.release.wait()


def stepped(login, steps):
    """Like :func:`call`, with room for held transactions and a generous deadline."""
    return call(login, lambda client: asyncio.wait_for(steps(client), 40), deadline=20.0, pool_size=4)


async def waiting(scratch) -> None:
    await asyncio.to_thread(wait_until_blocked, scratch)


async def unblocked(request):
    """The request's response, which must arrive while the other one is still held (it waits for no lock)."""
    return await asyncio.wait_for(request, 10)


# --- POST (T-FB-1 … T-FB-8, T-FB-11; I-40 … I-44, I-46, I-48) -----------------------------------------------------

def test_each_category_is_accepted_whatever_the_state_of_the_answer(scratch, login, people):
    """T-FB-1 (I-40, I-48): each category ⇒ 201 and a row, on an ended conversation, an archived vehicle and a turn
    with expired text; an unknown category is 422 and, directly in SQL, 23514."""
    ended, t_ended = turns(scratch, people, count=3)
    end_conversation(scratch, people, "a", ended["conversation"])
    archived, t_archived = turns(scratch, people, count=3)
    archive(scratch, people, "a", archived["vehicle"])
    _, t_expired = turns(scratch, people, count=4)
    _sql(scratch.db_admin, "UPDATE carvis.turns SET question_text = NULL, answer_text = NULL")
    plan = [(turn, kind) for group in (t_ended, t_archived, t_expired) for turn, kind in zip(group, KINDS)]
    responses = sequence(login, *[(post, (turn,), {"kind": kind}) for turn, kind in plan])
    for (turn, kind), response in zip(plan, responses):
        assert response.status_code == 201, response.text
        body = response.json()
        assert set(body) == {"id", "turn_id", "kind", "created_at"}
        assert (body["turn_id"], body["kind"]) == (turn, kind)
        assert response.headers["cache-control"] == "no-store" and "idempotency-replayed" not in response.headers
    assert reports(scratch) == [(turn, people["a"], people["wa"], kind) for turn, kind in plan]

    last = t_expired[3]

    async def invalid(client):
        bodies = [{"kind": value} for value in ("other", "INCORRECT", "", None, 1, ["missing"])] + [{}, [], None]
        return [await client.post(path(last), headers=headers("a"), json=body) for body in bodies]

    assert {code(r) for r in call(login, invalid)} == {(422, "validation_failed")}
    with pytest.raises(psycopg.Error) as exc:
        app(scratch, people, "a", f"INSERT INTO carvis.feedback (turn_id, kind) VALUES ('{last}', 'other')", fetch=False)
    assert refused(exc) == ("23514", "feedback_kind_value")
    assert len(reports(scratch)) == len(plan)


def test_any_other_body_field_is_refused(scratch, login, people):
    """T-FB-2 (I-41, I-46): a note, or a vehicle, user, workspace or conversation identifier, is 422; nothing is
    stored, the key included."""
    c, (turn,) = turns(scratch, people)
    extras = {"note": "text", "vehicle_id": c["vehicle"], "user_id": people["a"],
              "workspace_id": people["wa"], "conversation_id": c["conversation"], "turn_id": turn}

    async def steps(client):
        return [await client.post(path(turn), headers=keyed("a", f"k-{name}"), json={"kind": "missing", name: value})
                for name, value in extras.items()]

    assert [code(r) for r in call(login, steps)] == [(422, "validation_failed")] * len(extras)
    assert reports(scratch) == [] and slots(scratch) == []


def test_another_users_unknown_and_malformed_turns_are_one_404(scratch, login, people):
    """T-FB-3 (I-42): for POST and DELETE, b's turn, an unknown ID and a malformed ID answer identically."""
    _, (theirs,) = turns(scratch, people, "b")
    targets = (theirs, str(uuid.uuid4()), "not-a-uuid")
    responses = sequence(login, (post, (theirs, "b"), {}), *[(post, (t,), {"key": "k"}) for t in targets],
                         *[(delete, (t,), {}) for t in targets])
    assert responses[0].status_code == 201
    shapes = {without_request_id(r) for r in responses[1:]}
    assert len(shapes) == 1 and next(iter(shapes))[0] == 404
    assert reports(scratch) == [(theirs, people["b"], people["wb"], "incorrect")] and slots(scratch) == []


def test_a_co_member_learns_nothing_from_the_unique_check(scratch, login, people):
    """T-FB-4 (I-42; S-5): in a shared workspace, a's POST on c's turn is 404 whether or not c reported it, and a's
    direct INSERT is refused by the admit trigger (23503), never by the unique check (23505)."""
    _, (reported, plain) = turns(scratch, people, "c", count=2, workspace=people["ws"])
    responses = sequence(login, (post, (reported, "c"), {"workspace": people["ws"]}),
                         *[(post, (t, "a"), {"workspace": people["ws"]}) for t in (reported, plain)])
    assert [r.status_code for r in responses] == [201, 404, 404]
    assert without_request_id(responses[1]) == without_request_id(responses[2])
    for visible in (0, 1):  # N-8 hides c's turn from a; then the trigger alone, with the reads of 0007 put back
        if visible:
            tenant_only_policies(scratch)
        assert app(scratch, people, "a", f"SELECT count(*) FROM carvis.turns WHERE id = '{reported}'") == [(visible,)]
        for turn in (reported, plain, str(uuid.uuid4())):
            with pytest.raises(psycopg.Error) as exc:
                app(scratch, people, "a", f"INSERT INTO carvis.feedback (turn_id, kind) VALUES ('{turn}', 'missing')",
                    fetch=False)
            assert refused(exc) == ("23503", "feedback_turn_visible")


def test_direct_sql_cannot_supply_or_change_the_derived_columns(scratch, people):
    """T-FB-5 (I-42, I-43; S-7): naming ``user_id`` or another derived column, or any UPDATE, is denied; no principal is
    42501 ``feedback_principal``; MERGE and ``ON CONFLICT`` inserts pass the trigger (refused for b's turn, derived for
    a's); COPY FROM is refused."""
    _, (first, second, third) = turns(scratch, people, count=3)
    _, (theirs,) = turns(scratch, people, "b")
    for column, value in (("user_id", people["b"]), ("workspace_id", people["wb"]), ("id", str(uuid.uuid4()))):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app(scratch, people, "a", f"INSERT INTO carvis.feedback (turn_id, kind, {column}) VALUES "
                                      f"('{first}', 'missing', '{value}')", fetch=False)
    with pytest.raises(psycopg.Error) as exc:
        as_role(scratch.db_admin, "carvis_app", [f"INSERT INTO carvis.feedback (turn_id, kind) VALUES ('{first}', "
                                                 "'missing')"],
                {"app.workspace_ids": ctx(people, "a")["app.workspace_ids"]})
    assert refused(exc) == ("42501", "feedback_principal")
    merge = ("MERGE INTO carvis.feedback AS f USING (SELECT '{}'::uuid AS v) AS s ON false WHEN NOT MATCHED THEN "
             "INSERT (turn_id, kind) VALUES (s.v, 'missing')")
    on_conflict = ("INSERT INTO carvis.feedback (turn_id, kind) VALUES ('{}', 'missing') ON CONFLICT (turn_id) "
                   "DO NOTHING")
    for statement, mine in ((merge, first), (on_conflict, second)):
        with pytest.raises(psycopg.Error) as exc:
            app(scratch, people, "a", statement.format(theirs), fetch=False)
        assert refused(exc) == ("23503", "feedback_turn_visible")
        app(scratch, people, "a", statement.format(mine), fetch=False)
    assert reports(scratch) == [(t, people["a"], people["wa"], "missing") for t in (first, second)]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app(scratch, people, "a", "UPDATE carvis.feedback SET kind = 'incorrect'", fetch=False)
    with tenant_connection(scratch, people, "a") as conn:
        with pytest.raises(psycopg.errors.FeatureNotSupported, match="row-level security"):
            with conn.cursor().copy("COPY carvis.feedback (turn_id, kind) FROM STDIN") as copy:
                copy.write_row((third, "missing"))


def test_no_context_means_no_rows(scratch, login, people):
    """I-50: without a context neither runtime role sees a report, and a bare DELETE removes none."""
    _, (turn,) = turns(scratch, people)
    assert sequence(login, (post, (turn,), {}))[0].status_code == 201
    for role in ("carvis_app", "carvis_worker"):
        # From 0017 the worker may not read the comment, so not every column (M2 B8b).
        assert as_role(scratch.db_admin, role, ["SELECT id, turn_id, user_id, kind FROM carvis.feedback"],
                       fetch=True) == []
    as_role(scratch.db_admin, "carvis_app", ["DELETE FROM carvis.feedback"])
    assert len(reports(scratch)) == 1


def test_a_key_replays_refuses_reuse_and_is_scoped(scratch, login, people):
    """T-FB-6 (I-44): the same key and category replays the stored 201; another category, or another turn, is 422
    ``idempotency_key_reused``; the same key is free for another user and in the caller's other workspace."""
    _, (mine, other) = turns(scratch, people, count=2)
    _, (theirs,) = turns(scratch, people, "b")
    _, (shop,) = turns(scratch, people, workspace=people["ws"])
    first, replay, kind, turn, b, in_shop = sequence(
        login, (post, (mine,), {"key": "k"}), (post, (mine,), {"key": "k"}),
        (post, (mine,), {"key": "k", "kind": "missing"}), (post, (other,), {"key": "k"}),
        (post, (theirs, "b"), {"key": "k"}), (post, (shop,), {"key": "k", "workspace": people["ws"]}))
    assert first.status_code == replay.status_code == 201 and first.json() == replay.json()
    assert "idempotency-replayed" not in first.headers and replay.headers["idempotency-replayed"] == "true"
    assert code(kind) == code(turn) == (422, "idempotency_key_reused")
    assert b.status_code == in_shop.status_code == 201
    assert {r[0] for r in reports(scratch)} == {mine, theirs, shop} and len(slots(scratch)) == 3


def test_a_second_report_is_409_and_stores_no_key(scratch, login, people):
    """T-FB-7 (I-44): a second POST, with another key or none, is 409 ``feedback_exists`` and leaves no key row."""
    _, (turn,) = turns(scratch, people)
    responses = sequence(login, (post, (turn,), {"key": "k1"}), (post, (turn,), {}), (post, (turn,), {"key": "k2"}))
    assert responses[0].status_code == 201
    assert [code(r) for r in responses[1:]] == [(409, "feedback_exists")] * 2
    assert responses[1].json()["error"]["retryable"] is False
    assert len(reports(scratch)) == 1 and [s[0] for s in slots(scratch)] == ["k1"]


@pytest.mark.parametrize("key,expected", [(None, (409, None)), ("k", (201, "true"))])
def test_concurrent_posts_have_one_effect(scratch, login, people, monkeypatch, key, expected):
    """T-FB-7, T-FB-8 (I-44; S-3; section 5, case H), stepped: while the first POST is uncommitted, the second waits;
    then it is 409 without a key, and a replay with the same one."""
    _, (turn,) = turns(scratch, people)

    async def steps(client):
        hold = Hold(monkeypatch, "INSERT INTO carvis.feedback", when="after")
        first = asyncio.create_task(post(client, turn, key=key))
        await hold.reached.wait()
        second = asyncio.create_task(post(client, turn, key=key))
        await waiting(scratch)
        hold.release.set()
        return await first, await second

    first, second = stepped(login, steps)
    assert first.status_code == 201
    assert (second.status_code, second.headers.get("idempotency-replayed")) == expected
    if key:
        assert second.json() == first.json()
    assert len(reports(scratch)) == 1


def test_an_unknown_database_refusal_is_503(scratch, login, people):
    """Design sections 4.1 and 7: only the two named constraints are mapped; any other refusal fails closed as a
    retryable 503 that stores nothing."""
    _, (turn,) = turns(scratch, people)
    _sql(scratch.db_admin, "ALTER TABLE carvis.feedback ADD CONSTRAINT feedback_unplanned CHECK (false) NOT VALID")
    (response,) = sequence(login, (post, (turn,), {"key": "k"}))
    assert code(response) == (503, "service_unavailable") and response.json()["error"]["retryable"] is True
    assert reports(scratch) == [] and slots(scratch) == []


# --- isolation, worker reads and effects (T-FB-9 … T-FB-11, T-FB-17, T-ISO-6; I-42, I-45, I-47, I-49, I-55, I-64) ---

def test_only_the_author_reads_a_report_and_the_worker_counts_them(scratch, login, people):
    """T-FB-9 (I-45, I-49): in the shared workspace a co-member's direct SELECT sees nothing, the author sees their own,
    and ``carvis_worker`` counts categories per workspace of its context."""
    _, (one, two) = turns(scratch, people, "c", count=2, workspace=people["ws"])
    _, (mine,) = turns(scratch, people, workspace=people["ws"])
    _, (theirs,) = turns(scratch, people, "b")
    shop = {"workspace": people["ws"]}
    responses = sequence(login, (post, (one, "c"), shop), (post, (two, "c"), {**shop, "kind": "missing"}),
                         (post, (mine,), {**shop, "kind": "missing"}), (post, (theirs, "b"), {}))
    assert [r.status_code for r in responses] == [201] * 4
    own = "SELECT turn_id::text FROM carvis.feedback ORDER BY 1"
    assert app(scratch, people, "a", own) == [(mine,)]
    assert app(scratch, people, "c", own) == sorted([(one,), (two,)])
    assert as_role(scratch.db_admin, "carvis_worker",
                   ["SELECT kind, count(*) FROM carvis.feedback GROUP BY 1 ORDER BY 1"],
                   {"app.workspace_ids": "{" + people["ws"] + "}"}, fetch=True) == [("incorrect", 1), ("missing", 2)]


def test_feedback_changes_no_other_table(scratch, login, people):
    """T-FB-10 (I-47): POST, a refused POST and DELETE change nothing but ``feedback`` and ``idempotency_keys``."""
    _, (turn,) = turns(scratch, people)
    tables = [r[0] for r in admin(scratch, "SELECT relname FROM pg_class WHERE relnamespace = 'carvis'::regnamespace "
                                           "AND relkind = 'r' AND relname NOT IN ('feedback', 'idempotency_keys') "
                                           "ORDER BY 1")]
    assert {"turns", "conversations", "evidence_references", "vehicles", "users"} <= set(tables)

    def contents():
        return {t: admin(scratch, f"SELECT xmin::text, to_jsonb(r)::text FROM carvis.{t} AS r ORDER BY 2")
                for t in tables}

    sequence(login, (delete, (turn,), {}))  # provisioning is settled before the snapshot
    before = contents()
    assert [r.status_code for r in sequence(login, (post, (turn,), {"key": "k"}), (post, (turn,), {}))] == [201, 409]
    assert contents() == before
    assert sequence(login, (delete, (turn,), {}))[0].status_code == 204
    assert contents() == before and reports(scratch) == [] and slots(scratch) == []


def test_a_turn_in_the_callers_other_workspace_is_404(scratch, login, people):
    """T-FB-11 (I-42): a's own shop turn under a's personal workspace is 404 for POST and DELETE; nothing is stored or
    removed."""
    _, (turn, plain) = turns(scratch, people, count=2, workspace=people["ws"])
    responses = sequence(login, (post, (turn,), {"key": "k", "workspace": people["ws"]}),
                         (post, (plain,), {"key": "k2"}), (delete, (turn,), {}))
    assert [r.status_code for r in responses] == [201, 404, 404]
    assert [r[0] for r in reports(scratch)] == [turn] and [s[0] for s in slots(scratch)] == ["k"]


def test_a_revoked_member_cannot_delete_their_report(scratch, login, people):
    """T-FB-17 (I-64, O-13): after c's shop membership ends, DELETE is 404 and the report stays."""
    _, (turn,) = turns(scratch, people, "c", workspace=people["ws"])
    shop = {"workspace": people["ws"]}
    assert sequence(login, (post, (turn, "c"), shop))[0].status_code == 201
    _sql(scratch.db_admin, f"DELETE FROM carvis.memberships WHERE user_id = '{people['c']}' "
                           f"AND workspace_id = '{people['ws']}'")
    assert [r.status_code for r in sequence(login, (delete, (turn, "c"), shop), (delete, (turn, "c"), {}))] == [404, 404]
    assert len(reports(scratch)) == 1


def test_history_shows_the_callers_report(scratch, login, people):
    """T-FB-15 (I-55): after a POST, the conversation detail and the turn view show ``{id, kind, comment, created_at}``
    on that turn and null on the others; after DELETE, null."""
    c, (first, second) = turns(scratch, people, count=2)

    async def steps(client):
        async def views():
            detail = (await client.get(f"/v1/conversations/{c['conversation']}", headers=headers("a"))).json()
            single = [(await client.get(f"/v1/turns/{t}", headers=headers("a"))).json() for t in (first, second)]
            assert [t["id"] for t in detail["turns"]["items"]] == [first, second]
            shown = [t["feedback"] for t in detail["turns"]["items"]]
            assert shown == [t["feedback"] for t in single]
            return shown
        before = await views()
        created = (await post(client, second, kind="unhelpful")).json()
        during = await views()
        await delete(client, second)
        return before, created, during, await views()

    before, created, during, after = call(login, steps)
    assert before == after == [None, None]
    assert during == [None, {**{k: created[k] for k in ("id", "kind", "created_at")}, "comment": None}]


def _statement(conn, statement, **params):
    return conn.execute(driver(statement), params).fetchall()


def test_the_history_statement_filters_by_user_and_workspace(scratch, login, people):
    """T-ISO-6 (I-55), statement level: with the ``feedback`` policies replaced by the tenant shape, a's history
    statement returns nothing for c's turn, nor for a's own turn under another ``:ws``."""
    _, (theirs,) = turns(scratch, people, "c", workspace=people["ws"])
    _, (mine,) = turns(scratch, people, workspace=people["ws"])
    shop = {"workspace": people["ws"]}
    sequence(login, (post, (theirs, "c"), shop), (post, (mine,), shop))
    tenant_shape(scratch, "feedback")
    ids = [uuid.UUID(theirs), uuid.UUID(mine)]
    with tenant_connection(scratch, people, "a") as conn:
        assert len(conn.execute("SELECT 1 FROM carvis.feedback").fetchall()) == 2  # the policies no longer help
        assert [str(r[0]) for r in _statement(conn, history.FEEDBACK, ids=ids, u=people["a"], ws=people["ws"])] == [mine]
        assert _statement(conn, history.FEEDBACK, ids=ids, u=people["a"], ws=people["wa"]) == []


# --- DELETE (T-FB-12, T-FB-13; I-45, I-54, I-58) --------------------------------------------------------------------

@pytest.mark.parametrize("key", ["old", None])
def test_delete_removes_the_report_and_its_key_row(scratch, login, people, key):
    """T-FB-12a (I-54, I-58): for a report sent with or without a key, DELETE is 204 and removes the report and any key
    row; again is 204; a new POST with a new key, the old key or none is a new report, not a replay."""
    _, (turn, other) = turns(scratch, people, count=2)
    assert sequence(login, (post, (turn,), {"key": key}), (post, (other,), {"key": "other"}))[0].status_code == 201
    assert slots(scratch)[0][1] in (turn, other) and turn == str(uuid.UUID(turn))  # canonical lowercase text
    seen = {reports(scratch)[0][0], *(s[2] for s in slots(scratch))}
    for again in ({"key": "new", "kind": "missing"}, {"key": "old", "kind": "unhelpful"}, {}):
        # The ID in the path may be upper case; the stored text is canonical either way.
        deleted, repeated, created = sequence(login, (delete, (turn.upper(),), {}), (delete, (turn,), {}),
                                              (post, (turn,), again))
        assert (deleted.status_code, deleted.content, repeated.status_code) == (204, b"", 204)
        assert created.status_code == 201 and "idempotency-replayed" not in created.headers
        assert created.json()["id"] not in seen
        seen.add(created.json()["id"])
        assert [s[0] for s in slots(scratch)] == sorted(["other", *([again["key"]] if "key" in again else [])])
    assert {r[0] for r in reports(scratch)} == {turn, other}


def test_a_co_member_cannot_delete_a_report(scratch, login, people):
    """T-FB-12b (I-42, I-45; S-6): a's DELETE on c's reported turn is 404, and a's direct bare DELETE (no WHERE or
    RETURNING, so no SELECT policy can hide a wider DELETE policy) removes nothing."""
    _, (turn,) = turns(scratch, people, "c", workspace=people["ws"])
    shop = {"workspace": people["ws"]}
    assert [r.status_code for r in sequence(login, (post, (turn, "c"), shop), (delete, (turn, "a"), shop))] == [201, 404]
    app(scratch, people, "a", "DELETE FROM carvis.feedback", fetch=False)
    tenant_only_policies(scratch)  # without N-8 the route's own owner filter alone answers 404
    assert [r.status_code for r in sequence(login, (delete, (turn, "a"), shop))] == [404]
    assert [r[0] for r in reports(scratch)] == [turn]


def test_the_row_statement_filters_by_user_and_workspace(scratch, login, people):
    """T-FB-12c (I-45), statement level: with the ``feedback`` policies replaced by the tenant shape, the row statement
    run by a removes neither c's report nor a's own under another ``:ws``; with the right ``:ws`` it removes a's."""
    _, (theirs,) = turns(scratch, people, "c", workspace=people["ws"])
    _, (mine,) = turns(scratch, people, workspace=people["ws"])
    shop = {"workspace": people["ws"]}
    sequence(login, (post, (theirs, "c"), shop), (post, (mine,), shop))
    tenant_shape(scratch, "feedback")
    with tenant_connection(scratch, people, "a") as conn:
        for turn, workspace, expected in ((theirs, "ws", 0), (mine, "wa", 0), (mine, "ws", 1)):
            assert len(_statement(conn, fb.DELETE_FEEDBACK, turn=uuid.UUID(turn), ws=people[workspace],
                                  u=people["a"])) == expected, (turn == mine, workspace)
    assert [r[0] for r in reports(scratch)] == [theirs]


def seed_slot(scratch, workspace, user, operation, key, turn) -> None:
    _sql(scratch.db_admin, "INSERT INTO carvis.idempotency_keys (workspace_id, user_id, operation, key, fingerprint, "
                           f"status_code, response) VALUES ('{workspace}', '{user}', '{operation}', '{key}', "
                           f"'{FINGERPRINT}', 201, '{json.dumps({'turn_id': turn})}')")


def remaining(scratch) -> set[str]:
    return {r[0] for r in admin(scratch, "SELECT key FROM carvis.idempotency_keys")}


def test_the_key_row_policy_reaches_only_the_callers_feedback_rows(scratch, people):
    """T-FB-13a (I-58; S-4, S-6): under the real policies, a's bare ``DELETE FROM carvis.idempotency_keys`` removes a's
    ``create_feedback`` row, but neither a's ``create_vehicle`` row nor co-member c's ``create_feedback`` row."""
    turn = str(uuid.uuid4())
    seed_slot(scratch, people["ws"], people["a"], "create_feedback", "mine", turn)
    seed_slot(scratch, people["ws"], people["a"], "create_vehicle", "garage", turn)
    seed_slot(scratch, people["ws"], people["c"], "create_feedback", "theirs", turn)
    app(scratch, people, "a", "DELETE FROM carvis.idempotency_keys", fetch=False)
    assert remaining(scratch) == {"garage", "theirs"}


def test_the_key_row_statement_filters_by_all_four(scratch, people):
    """T-FB-13b (I-58), statement level: with the ``idempotency_keys`` policies replaced by the tenant shape, and rows
    that each differ from the real one in exactly one of operation, user, workspace and turn, only the real one is
    removed."""
    turn = str(uuid.uuid4())
    for key, workspace, user, operation, stored in (
            ("real", "ws", "a", "create_feedback", turn), ("operation", "ws", "a", "create_vehicle", turn),
            ("user", "ws", "c", "create_feedback", turn), ("workspace", "wa", "a", "create_feedback", turn),
            ("turn", "ws", "a", "create_feedback", str(uuid.uuid4()))):
        seed_slot(scratch, people[workspace], people[user], operation, key, stored)
    tenant_shape(scratch, "idempotency_keys")
    with tenant_connection(scratch, people, "a") as conn:
        assert len(conn.execute("SELECT 1 FROM carvis.idempotency_keys").fetchall()) == 5
        conn.execute(driver(fb.DELETE_KEY), {"ws": people["ws"], "u": people["a"], "turn": uuid.UUID(turn)})
    assert remaining(scratch) == {"operation", "user", "workspace", "turn"}


# --- concurrency (T-FB-14; I-58, I-65; design section 5) -------------------------------------------------------------

ROW, SLOT = "DELETE FROM carvis.feedback", "DELETE FROM carvis.idempotency_keys"


def test_case_c_a_post_between_deletes_two_statements_keeps_its_key(scratch, login, people, monkeypatch):
    """T-FB-14a (I-58, I-65; case C; S-2): DELETE finds no report; a keyed POST commits; DELETE resumes. The new report
    and its key row both stay, and the key replays."""
    _, (turn,) = turns(scratch, people)

    async def steps(client):
        hold = Hold(monkeypatch, ROW, when="after")
        deleting = asyncio.create_task(delete(client, turn))
        await hold.reached.wait()
        created = await unblocked(post(client, turn, key="K"))
        hold.release.set()
        return created, await deleting, await post(client, turn, key="K")

    created, deleted, replay = stepped(login, steps)
    assert (created.status_code, deleted.status_code, replay.status_code) == (201, 204, 201)
    assert len(reports(scratch)) == 1 and slots(scratch) == [("K", turn, created.json()["id"])]
    assert replay.headers["idempotency-replayed"] == "true" and replay.json() == created.json()


@pytest.mark.parametrize("key", ["new", "old"])
def test_case_a_a_post_waits_for_an_uncommitted_delete(scratch, login, people, monkeypatch, key):
    """T-FB-14b (I-65; case A; S-3): DELETE has removed the report and its key row but not committed; a POST with a new
    key, or the old one, waits and then creates a new report."""
    _, (turn,) = turns(scratch, people)

    async def steps(client):
        old = await post(client, turn, key="old")
        hold = Hold(monkeypatch, SLOT, when="after")
        deleting = asyncio.create_task(delete(client, turn))
        await hold.reached.wait()
        posting = asyncio.create_task(post(client, turn, key=key, kind="missing"))
        await waiting(scratch)
        hold.release.set()
        return old, await deleting, await posting

    old, deleted, created = stepped(login, steps)
    assert (old.status_code, deleted.status_code, created.status_code) == (201, 204, 201)
    assert "idempotency-replayed" not in created.headers and created.json()["id"] != old.json()["id"]
    assert [r[3] for r in reports(scratch)] == ["missing"] and slots(scratch) == [(key, turn, created.json()["id"])]


def test_case_b_delete_does_not_wait_for_an_uncommitted_post(scratch, login, people, monkeypatch):
    """T-FB-14c (I-65; case B): a POST has written its report and key row but not committed; DELETE answers 204 without
    waiting, and the POST keeps both."""
    _, (turn,) = turns(scratch, people)

    async def steps(client):
        hold = Hold(monkeypatch, "UPDATE carvis.idempotency_keys", when="after")
        posting = asyncio.create_task(post(client, turn, key="K"))
        await hold.reached.wait()
        deleted = await unblocked(delete(client, turn))
        assert not posting.done()
        hold.release.set()
        return deleted, await posting

    deleted, created = stepped(login, steps)
    assert (deleted.status_code, created.status_code) == (204, 201)
    assert len(reports(scratch)) == 1 and slots(scratch) == [("K", turn, created.json()["id"])]


def test_case_e_the_old_key_replays_until_its_row_is_removed(scratch, login, people, monkeypatch):
    """T-FB-14d (I-65; case E): DELETE has removed the report but not yet the key row; a POST with the old key replays
    without waiting; DELETE then removes both."""
    _, (turn,) = turns(scratch, people)

    async def steps(client):
        first = await post(client, turn, key="K")
        hold = Hold(monkeypatch, SLOT, when="before")
        deleting = asyncio.create_task(delete(client, turn))
        await hold.reached.wait()
        replay = await unblocked(post(client, turn, key="K"))
        hold.release.set()
        return first, replay, await deleting

    first, replay, deleted = stepped(login, steps)
    assert (first.status_code, replay.status_code, deleted.status_code) == (201, 201, 204)
    assert replay.headers["idempotency-replayed"] == "true" and replay.json() == first.json()
    assert reports(scratch) == [] and slots(scratch) == []


def test_case_f_a_delete_inside_claim_is_a_retryable_503(scratch, login, people, monkeypatch):
    """T-FB-14e (I-65; case F): the POST's key INSERT met the old row, and DELETE commits before its SELECT: 503
    ``service_unavailable``, retryable, nothing stored; the retry creates a new report."""
    _, (turn,) = turns(scratch, people)

    async def steps(client):
        first = await post(client, turn, key="K")
        hold = Hold(monkeypatch, "INSERT INTO carvis.idempotency_keys", when="after")
        posting = asyncio.create_task(post(client, turn, key="K"))
        await hold.reached.wait()
        deleted = await unblocked(delete(client, turn))
        hold.release.set()
        refused_post = await posting
        stored = reports(scratch), slots(scratch)
        return first, deleted, refused_post, stored, await post(client, turn, key="K")

    first, deleted, refused_post, stored, retry = stepped(login, steps)
    assert (first.status_code, deleted.status_code) == (201, 204)
    assert code(refused_post) == (503, "service_unavailable") and refused_post.json()["error"]["retryable"] is True
    assert stored == ([], [])
    assert retry.status_code == 201 and "idempotency-replayed" not in retry.headers
    assert retry.json()["id"] != first.json()["id"]


def test_case_g_two_deletes_both_answer_204(scratch, login, people, monkeypatch, caplog):
    """T-FB-14f (I-54, I-65; case G): the second DELETE waits on the row, then finds nothing."""
    _, (turn,) = turns(scratch, people)

    async def steps(client):
        await post(client, turn, key="K")
        hold = Hold(monkeypatch, SLOT, when="after")
        first = asyncio.create_task(delete(client, turn))
        await hold.reached.wait()
        second = asyncio.create_task(delete(client, turn))
        await waiting(scratch)
        hold.release.set()
        return await first, await second

    with caplog.at_level(logging.INFO):
        assert [r.status_code for r in stepped(login, steps)] == [204, 204]
    assert reports(scratch) == [] and slots(scratch) == []
    outcomes = [r.carvis_fields["outcome"] for r in caplog.records if r.getMessage() == "feedback_delete"]
    assert sorted(outcomes) == ["absent", "deleted"]


# --- logs and contract (T-LOG-2, T-API-3; I-51) -----------------------------------------------------------------------

def test_logs_hold_only_the_event_outcome_code_and_time(scratch, login, people, caplog):
    """T-LOG-2 (I-51): POST, replay, refusals and DELETE log fixed events and outcomes; no turn, report, user or
    workspace ID and no key."""
    _, (turn,) = turns(scratch, people)
    with caplog.at_level(logging.DEBUG):
        responses = sequence(login, (post, (turn,), {"key": "MARKER-KEY"}), (post, (turn,), {"key": "MARKER-KEY"}),
                             (post, (turn,), {}), (post, (str(uuid.uuid4()),), {}), (delete, (turn,), {}),
                             (delete, (turn,), {}))
    assert [r.status_code for r in responses] == [201, 201, 409, 404, 204, 204]
    records = [r for r in caplog.records if r.name == "carvis.v1"]
    assert [(r.getMessage(), r.carvis_fields.get("outcome") or r.carvis_fields.get("reason")) for r in records] == [
        ("feedback_create", "incorrect"), ("feedback_create", "replayed"), ("v1_request_refused", "feedback_exists"),
        ("v1_request_refused", "turn_not_found"), ("feedback_delete", "deleted"), ("feedback_delete", "absent")]
    assert {name for r in records for name in r.carvis_fields} <= {"outcome", "elapsed_ms", "code", "reason"}
    rendered = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records if r.name.startswith("carvis"))
    for absent in ("MARKER-KEY", turn, responses[0].json()["id"], people["a"], people["wa"]):
        assert absent not in rendered


def test_the_published_contract_names_both_routes():
    """T-API-3: both operations need the caller and declare the workspace header, and only POST the key; the body has
    exactly two fields, only the category is required, and it refuses others."""
    from tests.test_b2c_v1_api import v1_openapi

    spec = v1_openapi()
    item = spec["paths"]["/v1/turns/{turn_id}/feedback"]
    assert set(item) == {"post", "delete"}
    named = {method: {p["name"] for p in op["parameters"] if p["in"] == "header"} for method, op in item.items()}
    assert named == {"post": {"X-Workspace-Id", "Idempotency-Key"}, "delete": {"X-Workspace-Id"}}
    assert all(op["security"] == [{"HTTPBearer": []}] for op in item.values())
    body = spec["components"]["schemas"]["FeedbackCreate"]
    assert set(body["properties"]) == {"kind", "comment"} and body["required"] == ["kind"] and body["additionalProperties"] is False
    assert body["properties"]["kind"]["enum"] == list(KINDS)
