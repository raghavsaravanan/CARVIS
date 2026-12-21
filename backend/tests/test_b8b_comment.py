# ci-shard: db-9
"""M2 B8b: the feedback comment through the real ``/v1`` app, and the four limits of the purge, on PostgreSQL 16.

Tests 17, 18 and 19 of the B8 design (section 8). Old rows are seeded by the superuser with triggers off, the only way to
give one an age. Nothing here contacts a provider.
"""
from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from api_v1.vehicles import _fingerprint
from db.roles import MAINTENANCE_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import as_role
from tests.test_b2b2_context import captured
from tests.test_b2c_v1_postgres import run
from tests.test_b4_migration import (admin, app, chain, login, people, refused,  # noqa: F401
                                     wait_until_blocked)
from tests.test_b6_history import headers
from tests.test_b6b_feedback import code, delete, keyed, path, reports, slots, turns

HEAD = "0024_voice_sessions"  # the app's reads need the delivery columns of 0024 (VC-4a)
PURGE_HEAD = "0017_feedback_comment"  # test 17 checks the maintenance role's reach as 0017 left it (0019 widens it)
PURGE = "SELECT carvis.purge_expired()"
EVENTS = "SELECT row_count FROM carvis.audit_events ORDER BY id"
WORDS = "Zebrafish torque looked wrong"


@pytest.fixture
def head(scratch, migrator, request):
    ok(run_alembic(migrator, "upgrade", PURGE_HEAD if "one_call" in request.fixturenames else HEAD))
    return migrator


def switched(login, steps, on=True):
    """Run ``steps(client)`` against the app with comments on or off."""
    async def scenario(client, runtime, engine):
        runtime.feedback_comments = on
        return await steps(client)
    return run(login, scenario)


async def post(client, turn, comment=None, key=None, kind="incorrect", who="a"):
    return await client.post(path(turn), headers=keyed(who, key), json={"kind": kind, "comment": comment})


# --- test 17: the four limits of the purge ----------------------------------------------------------------------------

# kind -> (its limit, how to insert :n rows that are :age old, what is still there to clear)
KINDS = {
    "turn": ("2112 hours", """
        INSERT INTO carvis.turns (id, workspace_id, conversation_id, call_id, vehicle_snapshot_id, seq, tool_call_id,
                                  question_text, outcome, created_at)
        SELECT gen_random_uuid(), k.workspace_id, k.conversation_id, k.id, c.vehicle_snapshot_id,
               n + (SELECT count(*) FROM carvis.turns), gen_random_uuid(), 'q', 'answered', {at}
        FROM carvis.calls k JOIN carvis.conversations c ON c.id = k.conversation_id, generate_series(1, {n}) n""",
             "carvis.turns WHERE question_text IS NOT NULL"),
    # Each report on its own turn without text: PostgreSQL checks the turn of a row that this transaction inserted
    # again when the purge updates it.
    "comment": ("2112 hours", """
        WITH t AS (
          INSERT INTO carvis.turns (id, workspace_id, conversation_id, call_id, vehicle_snapshot_id, seq, tool_call_id,
                                    outcome, created_at)
          SELECT gen_random_uuid(), k.workspace_id, k.conversation_id, k.id, c.vehicle_snapshot_id,
                 n + (SELECT count(*) FROM carvis.turns), gen_random_uuid(), 'answered', {at}
          FROM carvis.calls k JOIN carvis.conversations c ON c.id = k.conversation_id, generate_series(1, {n}) n
          RETURNING id, workspace_id, conversation_id, created_at)
        INSERT INTO carvis.feedback (workspace_id, conversation_id, turn_id, user_id, kind, comment, created_at)
        SELECT t.workspace_id, t.conversation_id, t.id, c.user_id, 'missing', 'words', t.created_at
        FROM t JOIN carvis.conversations c ON c.id = t.conversation_id""", "carvis.feedback WHERE comment IS NOT NULL"),
    "event": ("336 hours", """
        INSERT INTO carvis.webhook_events (workspace_id, call_id, event_key, response, received_at)
        SELECT k.workspace_id, k.id, gen_random_uuid(), '{{}}', {at} FROM carvis.calls k, generate_series(1, {n}) n""",
              "carvis.webhook_events"),
    "key": ("24 hours", """
        INSERT INTO carvis.idempotency_keys (workspace_id, user_id, operation, key, fingerprint, created_at)
        SELECT c.workspace_id, c.user_id, o.name, gen_random_uuid(), repeat('a', 64), {at}
        FROM carvis.conversations c, generate_series(1, {n}) n
        JOIN unnest(ARRAY['create_vehicle', 'confirm_vehicle', 'create_feedback', 'create_conversation'])
            WITH ORDINALITY AS o(name, i) ON o.i = 1 + n % 4""", "carvis.idempotency_keys"),
}


def seed(conn, kind: str, older_by: str, count: int = 1) -> None:
    """Rows of one kind that are ``older_by`` older than its limit, a millisecond apart."""
    limit, statement, _ = KINDS[kind]
    conn.execute("SET LOCAL session_replication_role = replica")
    conn.execute(statement.format(n=count, at=f"now() - interval '{limit}' - interval '{older_by}' "
                                              "- n * interval '1 millisecond'"))
    conn.execute("SET LOCAL session_replication_role = origin")


def seeded(scratch, kind: str, older_by: str = "1 hour", count: int = 1) -> None:
    with psycopg.connect(scratch.db_admin) as conn:
        seed(conn, kind, older_by, count)


def left(conn_or_scratch, kind: str) -> int:
    sql = f"SELECT count(*) FROM {KINDS[kind][2]}"
    if hasattr(conn_or_scratch, "execute"):
        return conn_or_scratch.execute(sql).fetchone()[0]
    return admin(conn_or_scratch, sql)[0][0]


def purge(scratch, *before: str) -> int:
    return as_role(scratch.db_admin, "carvis_app", [*before, PURGE], {}, fetch=True)[0][0]


def clock_change() -> str:
    """A time zone whose clock went forward 12 hours ago, so a day and 24 hours are not the same."""
    start, end = (datetime.now(timezone.utc) - timedelta(hours=12) + timedelta(days=d) for d in (0, 180))
    return f"AAA0BBB,J{min(start.timetuple().tm_yday, 365)}/{start.hour},J{min(end.timetuple().tm_yday, 365)}/{end.hour}"


@pytest.fixture
def one_call(scratch, head, login, people):
    return chain(scratch, people)


@pytest.mark.parametrize("zone", ["UTC", "clock change"])
def test_each_kind_goes_at_its_own_limit_and_not_a_second_earlier(scratch, one_call, zone):
    """Seeded and purged in one transaction, so that ``now()`` is the same for both."""
    with psycopg.connect(scratch.db_admin) as conn:
        if zone != "UTC":
            conn.execute(f"SET LOCAL timezone = '{clock_change()}'")
            assert conn.execute("SELECT now() - interval '1 day' <> now() - interval '24 hours'").fetchone()[0]
        for kind in KINDS:
            seed(conn, kind, "-1 second")
        conn.execute("SET LOCAL ROLE carvis_app")
        assert conn.execute(PURGE).fetchone()[0] == 0
        conn.execute("RESET ROLE")
        assert {kind: left(conn, kind) for kind in KINDS} == dict.fromkeys(KINDS, 1)
        for number, kind in enumerate(KINDS, 1):
            seed(conn, kind, "1 second")
            assert left(conn, kind) == 2
            conn.execute("SET LOCAL ROLE carvis_app")
            assert conn.execute(PURGE).fetchone()[0] == 1, kind
            conn.execute("RESET ROLE")
            assert left(conn, kind) == 1
        # A cleared turn and a cleared report stay, and are not counted again.
        assert conn.execute("SELECT (SELECT count(*) FROM carvis.turns WHERE question_text IS NULL "
                            "AND id NOT IN (SELECT turn_id FROM carvis.feedback)), "
                            "(SELECT count(*) FROM carvis.feedback WHERE kind = 'missing')").fetchone() == (1, 2)
        assert conn.execute(EVENTS).fetchall() == [(0,), (1,), (1,), (1,), (1,)]


def test_one_call_takes_at_most_1000_of_each_kind(scratch, one_call):
    for kind in KINDS:
        seeded(scratch, kind, count=1500)
    planner = [f"SET LOCAL enable_{name} = off" for name in ("hashjoin", "mergejoin", "hashagg", "material")]
    assert purge(scratch, *planner) == 4000
    assert {kind: left(scratch, kind) for kind in KINDS} == dict.fromkeys(KINDS, 500)
    assert [purge(scratch), purge(scratch)] == [2000, 0]
    assert admin(scratch, EVENTS) == [(4000,), (2000,), (0,)]


@pytest.mark.parametrize("end", ["commit", "rollback"])
@pytest.mark.parametrize("kind", KINDS)
def test_two_passes_with_the_same_batch_never_report_nothing_while_a_row_is_due(scratch, one_call, kind, end):
    seeded(scratch, kind, count=1500)
    first = psycopg.connect(scratch.db_admin)
    first.execute("SET LOCAL ROLE carvis_app")
    assert first.execute(PURGE).fetchone()[0] == 1000
    result: list[int] = []
    second = threading.Thread(target=lambda: result.append(purge(scratch)))
    second.start()
    wait_until_blocked(scratch)
    getattr(first, end)()
    first.close()
    second.join(20)
    assert result == ([500] if end == "commit" else [1000])
    while purge(scratch):
        pass
    assert left(scratch, kind) == 0


def test_two_passes_end_when_the_first_one_takes_everything(scratch, one_call):
    """The repeat also ends with 0: nothing is due any more."""
    for kind in ("event", "key"):
        seeded(scratch, kind)
        first = psycopg.connect(scratch.db_admin)
        first.execute("SET LOCAL ROLE carvis_app")
        assert first.execute(PURGE).fetchone()[0] == 1
        result: list[int] = []
        second = threading.Thread(target=lambda: result.append(purge(scratch, "SET LOCAL statement_timeout = '15s'")))
        second.start()
        wait_until_blocked(scratch)
        first.commit()
        first.close()
        second.join(20)
        assert result == [0], kind


@pytest.mark.parametrize("kind", ["comment", "event", "key"])
def test_a_locked_row_is_an_error_and_not_a_zero(scratch, one_call, kind):
    seeded(scratch, kind)
    table = KINDS[kind][2].split()[0]
    with psycopg.connect(scratch.db_admin) as holder:
        holder.execute(f"SELECT 1 FROM {table} FOR UPDATE")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            purge(scratch, "SET LOCAL lock_timeout = '200ms'")
    assert admin(scratch, EVENTS) == [] and purge(scratch) == 1


def test_the_maintenance_role_reaches_only_due_rows_and_no_text(scratch, one_call):
    for kind in KINDS:
        seeded(scratch, kind)
        seeded(scratch, kind, "-1 hour")

    def do(statement, fetch=False):
        return as_role(scratch.db_admin, MAINTENANCE_ROLE, [statement], {}, fetch=fetch)

    for statement in ("SELECT comment FROM carvis.feedback", "SELECT kind FROM carvis.feedback",
                      "SELECT 1 FROM carvis.feedback WHERE comment LIKE 'w%'", "DELETE FROM carvis.feedback",
                      "UPDATE carvis.feedback SET kind = 'missing'", "SELECT response FROM carvis.webhook_events",
                      "UPDATE carvis.webhook_events SET response = '{}'", "SELECT key FROM carvis.idempotency_keys",
                      "SELECT response FROM carvis.idempotency_keys", "UPDATE carvis.idempotency_keys SET response = NULL",
                      "UPDATE carvis.feedback SET comment = 'other'"):  # the last one by WITH CHECK
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            do(statement)
    for table in ("feedback", "webhook_events", "idempotency_keys"):
        assert do(f"SELECT count(*) FROM carvis.{table}", fetch=True) == [(1,)]
    do("UPDATE carvis.feedback SET comment = NULL")
    do("DELETE FROM carvis.webhook_events")
    do("DELETE FROM carvis.idempotency_keys")
    assert [left(scratch, kind) for kind in ("comment", "event", "key")] == [1, 1, 1]


# --- test 18: the comment has one copy --------------------------------------------------------------------------------

def everywhere(scratch, words: str) -> set[str]:
    """``table.column`` of every column in the schema that holds ``words`` anywhere."""
    columns = admin(scratch, "SELECT c.relname, a.attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
                             "WHERE c.relnamespace = 'carvis'::regnamespace AND c.relkind = 'r' AND a.attnum > 0 "
                             "AND NOT a.attisdropped")
    return {f"{table}.{column}" for table, column in columns if admin(
        scratch, f"SELECT count(*) FROM carvis.{table} WHERE strpos({column}::text, '{words}') > 0")[0][0]}


def test_the_comment_is_stored_once_and_shown_to_its_author_only(scratch, head, login, people, caplog):
    c, (turn, plain) = turns(scratch, people, count=2)

    async def steps(client):
        created = await post(client, turn, WORDS, "k")
        again = await post(client, turn, "another text", "k")
        assert (await post(client, plain, None, "k2")).status_code == 201
        read = [(await client.get(f"/v1/turns/{t}", headers=headers("a"))).json()["feedback"] for t in (turn, plain)]
        detail = (await client.get(f"/v1/conversations/{c['conversation']}", headers=headers("a"))).json()
        others = await client.get(f"/v1/turns/{turn}", headers=headers("b"))
        return created, again, read, [t["feedback"] for t in detail["turns"]["items"]], others

    with caplog.at_level(logging.DEBUG):
        created, again, read, listed, others = switched(login, steps)
    assert created.status_code == again.status_code == 201
    assert set(created.json()) == {"id", "turn_id", "kind", "created_at"} and again.json() == created.json()
    assert again.headers["idempotency-replayed"] == "true"
    assert [r["comment"] for r in read] == [WORDS, None] and listed == read and others.status_code == 404
    assert everywhere(scratch, WORDS) == {"feedback.comment"} and everywhere(scratch, "another text") == set()
    assert WORDS not in caplog.text and "another text" not in caplog.text
    # The worker counts reports and reads no comment; a co-member's or another user's SELECT finds no row.
    shop = {"app.workspace_ids": "{" + people["wa"] + "}"}
    assert as_role(scratch.db_admin, "carvis_worker", ["SELECT count(kind) FROM carvis.feedback"], shop, fetch=True) == [(2,)]
    for columns in ("comment", "*"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_role(scratch.db_admin, "carvis_worker", [f"SELECT {columns} FROM carvis.feedback"], shop)
    assert app(scratch, people, "b", "SELECT comment FROM carvis.feedback") == []
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app(scratch, people, "a", "UPDATE carvis.feedback SET comment = 'edited'", fetch=False)


def test_the_stored_key_says_only_that_there_is_a_comment(scratch, head, login, people):
    """The fingerprint does not depend on the text, so it does not confirm a guess."""
    _, (turn,) = turns(scratch, people)

    async def steps(client):
        found = []
        for comment in (WORDS, "another text", None):
            assert (await post(client, turn, comment, "k")).status_code == 201
            found.append(admin(scratch, "SELECT fingerprint FROM carvis.idempotency_keys")[0][0])
            assert (await delete(client, turn)).status_code == 204
        assert (await post(client, turn, WORDS, "k")).status_code == 201
        return found, await post(client, turn, None, "k")

    (first, second, without), changed = switched(login, steps)
    assert first == second != without and code(changed) == (422, "idempotency_key_reused")
    # Without a comment it is the one of B6b, so a retry across the deployment finds its key.
    assert without == _fingerprint("create_feedback", uuid.UUID(people["wa"]), {"turn_id": turn}, {"kind": "incorrect"})


def test_errors_and_logs_never_repeat_the_comment(scratch, head, login, people, caplog):
    _, (turn, second) = turns(scratch, people, count=2)

    async def steps(client):
        answers = [await post(client, turn, WORDS), await post(client, turn, WORDS),
                   await post(client, str(uuid.uuid4()), WORDS), await post(client, second, WORDS * 20),
                   await client.post(path(second), headers=headers("a"), json={"kind": WORDS, "comment": WORDS})]
        _sql(scratch.db_admin, "ALTER TABLE carvis.feedback ADD CONSTRAINT unplanned CHECK (kind <> 'missing')")
        return [*answers, await post(client, second, WORDS, "k", kind="missing")]

    with caplog.at_level(logging.DEBUG):
        answers = switched(login, steps)
        answers.append(switched(login, lambda client: post(client, second, WORDS), on=False))
    assert [r.status_code for r in answers] == [201, 409, 404, 422, 422, 503, 422]
    assert not [r.text for r in answers if WORDS in r.text] and WORDS not in caplog.text
    assert everywhere(scratch, WORDS) == {"feedback.comment"} and len(reports(scratch)) == 1


def test_deleting_the_report_and_the_purge_remove_the_comment(scratch, head, login, people):
    """DELETE removes it at once. The purge keeps the report and its category, and the app then shows null."""
    _, (turn,) = turns(scratch, people)

    async def steps(client):
        await post(client, turn, WORDS, "k")
        assert (await delete(client, turn)).status_code == 204 and everywhere(scratch, WORDS) == set()
        await post(client, turn, WORDS, "k", kind="unhelpful")
        with psycopg.connect(scratch.db_admin) as conn:
            conn.execute("UPDATE carvis.feedback SET created_at = now() - interval '2113 hours'")
        assert purge(scratch) == 1
        return (await client.get(f"/v1/turns/{turn}", headers=headers("a"))).json()["feedback"]

    shown = switched(login, steps)
    assert (shown["kind"], shown["comment"]) == ("unhelpful", None) and everywhere(scratch, WORDS) == set()


# --- test 19: the switch, and what a comment may be -------------------------------------------------------------------

INVALID = ("", " ", " \n\t ", " ", "x" * 501, "a\x00b", 7, True, ["x"], {"text": "x"})


@pytest.mark.parametrize("on", [True, False])
def test_an_invalid_comment_is_422_whether_comments_are_on_or_off(scratch, head, login, people, on):
    _, (turn,) = turns(scratch, people)

    async def steps(client):
        answers = [await post(client, turn, comment, "k") for comment in INVALID]
        answers.append(await client.post(path(turn), headers={**keyed("a", "k"), "Content-Type": "application/json"},
                                         content=b'{"kind": "missing", "comment": "\\ud800"}'))
        return answers, (await client.get("/v1/me", headers=headers("a"))).json()

    answers, me = switched(login, steps, on)
    assert [code(r) for r in answers] == [(422, "validation_failed")] * (len(INVALID) + 1)
    assert reports(scratch) == [] and slots(scratch) == []
    assert me["features"] == {"feedback_comment": on}


def test_off_refuses_a_comment_before_the_key_and_takes_null(scratch, head, login, people):
    _, (turn,) = turns(scratch, people)

    async def steps(client):
        with captured() as statements:
            answer = await post(client, turn, WORDS, "k")
        assert statements and not [s for s in statements if "idempotency_keys" in s or "carvis.feedback" in s]
        assert reports(scratch) == [] and slots(scratch) == []
        return answer, await post(client, turn, None, "k")

    answer, without = switched(login, steps, on=False)
    assert code(answer) == (422, "feedback_comment_disabled") and answer.json()["error"]["retryable"] is False
    assert without.status_code == 201 and "idempotency-replayed" not in without.headers
    assert len(reports(scratch)) == 1


def test_500_characters_are_code_points_and_are_stored_as_sent(scratch, head, login, people):
    _, found = turns(scratch, people, count=3)
    comments = ["\U0001f527" * 500, " a ", "'; DROP TABLE carvis.feedback; --"]

    async def steps(client):
        assert [(await post(client, t, c)).status_code for t, c in zip(found, comments)] == [201] * 3
        return [(await client.get(f"/v1/turns/{t}", headers=headers("a"))).json()["feedback"]["comment"] for t in found]

    assert switched(login, steps) == comments


def test_the_database_has_the_same_limits(scratch, head, login, people):
    _, (turn,) = turns(scratch, people)
    for value in ("''", "E' \\n\\t'", "repeat('x', 501)"):
        with pytest.raises(psycopg.Error) as error:
            app(scratch, people, "a", f"INSERT INTO carvis.feedback (turn_id, kind, comment) VALUES ('{turn}', 'missing', "
                                      f"{value})", fetch=False)
        assert refused(error) == ("23514", "feedback_comment_value")
    # Should PostgreSQL refuse a comment that Python accepts, the answer is still 422.
    _sql(scratch.db_admin, "ALTER TABLE carvis.feedback DROP CONSTRAINT feedback_comment_value",
         "ALTER TABLE carvis.feedback ADD CONSTRAINT feedback_comment_value CHECK (comment <> 'odd')")
    assert code(switched(login, lambda client: post(client, turn, "odd", "k"))) == (422, "validation_failed")
    assert reports(scratch) == [] and slots(scratch) == []
