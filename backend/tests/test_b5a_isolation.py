# ci-shard: db-8
"""M2 B5a: who can read a transcript, and what the archive cascade can do, at revision 0010 on real PostgreSQL 16.

Each test names the B5 design's test ID (design sections 5 and 10.1). a and c are members of the shop workspace ``ws``;
b is in neither. Statements run as ``carvis_app`` or ``carvis_worker`` with a tenant context, and as ``carvis_cascade`` or
the superuser only where a row says so. The guards alone are in ``test_b5a_ownership.py``; the migration and the catalog
rules are in ``test_b5a_migration.py``; the routes run at this head in the B4, B6a and B6b suites.
"""
from __future__ import annotations

import uuid

import psycopg
import pytest

from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import as_role
from tests.test_b4_migration import (add_event, add_snapshot, add_vehicle, admin, app, call_row, chain,  # noqa: F401
                                     conversation_row, count, ctx, in_thread, joined, login, people, refused,
                                     set_state, tenant_connection, wait_until_blocked)
from tests.test_b6_migration import ref_in, turn_in

HEAD = "0010_transcript_isolation"
TABLES = ("conversations", "calls", "turns", "webhook_events")
TEXT = (("conversations", "pending_question"), ("conversations", "visual_hypothesis"), ("turns", "question_text"),
        ("turns", "answer_text"), ("webhook_events", "response"))
SECRET = "SECRET-MARKER"
ARCHIVE = "UPDATE carvis.vehicles SET archived_at = now() WHERE id = '{vehicle}'"


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


def transcript(scratch, p, who="c", workspace=None) -> dict[str, str]:
    """``who``'s open conversation with the marker in every text column, a turn with a reference, and an event."""
    c = chain(scratch, p, who, workspace or p["ws"])
    with tenant_connection(scratch, p, who) as conn:
        c["turn"] = turn_in(conn, c["call"], question=SECRET, answer=SECRET)
        ref_in(conn, c["turn"])
        conn.execute("INSERT INTO carvis.webhook_events (call_id, event_key, response) VALUES (%s, 'e', %s)",
                     (c["call"], '{"answer": "%s"}' % SECRET))
        conn.execute("UPDATE carvis.conversations SET pending_question = %s, visual_hypothesis = %s WHERE id = %s",
                     (SECRET, '{"part": "%s"}' % SECRET, c["conversation"]))
    return c


def counts(scratch, p, who, role="carvis_app") -> tuple:
    return tuple(app(scratch, p, who, f"SELECT count(id) FROM carvis.{table}", role=role)[0][0] for table in TABLES) + (
        app(scratch, p, who, "SELECT count(*) FROM carvis.evidence_references", role=role)[0][0],)


# --- reads (T-N8-1, T-N8-2, T-N8-3, T-N8-7) ------------------------------------------------------------------------

def test_only_the_owner_sees_a_conversation_and_what_hangs_off_it(scratch, people):
    """T-N8-1: with the real policies, c sees one row in each of the five tables; co-member a, b from another workspace,
    and c without a principal or without workspaces see none."""
    transcript(scratch, people)
    assert counts(scratch, people, "c") == (1, 1, 1, 1, 1)
    assert counts(scratch, people, "a") == counts(scratch, people, "b") == (0, 0, 0, 0, 0)
    context = ctx(people, "c")
    for name in context:
        for table in (*TABLES, "evidence_references"):
            assert as_role(scratch.db_admin, "carvis_app", [f"SELECT 1 FROM carvis.{table}"], {name: context[name]},
                           fetch=True) == [], (name, table)


@pytest.mark.parametrize("who,visible", [("c", True), ("a", False)])
def test_no_form_of_read_reaches_a_co_members_text(scratch, people, who, visible):
    """T-N8-2: by ID, by join, by aggregate and with a row lock. The owner is the control: each form does return rows."""
    c = transcript(scratch, people)
    for statement in (
            f"SELECT question_text FROM carvis.turns WHERE id = '{c['turn']}'",
            f"SELECT answer_text FROM carvis.turns WHERE conversation_id = '{c['conversation']}'",
            f"SELECT pending_question FROM carvis.conversations WHERE id = '{c['conversation']}'",
            "SELECT t.question_text FROM carvis.vehicles v JOIN carvis.vehicle_snapshots s ON s.vehicle_id = v.id "
            "JOIN carvis.conversations c ON c.vehicle_snapshot_id = s.id JOIN carvis.turns t ON t.conversation_id = c.id",
            "SELECT t.answer_text FROM carvis.evidence_references r JOIN carvis.turns t ON t.id = r.turn_id",
            f"SELECT response::text FROM carvis.webhook_events WHERE call_id = '{c['call']}'",
            "SELECT question_text FROM carvis.turns GROUP BY 1 HAVING max(answer_text) IS NOT NULL",
            f"SELECT pending_question FROM carvis.conversations WHERE id = '{c['conversation']}' FOR UPDATE"):
        rows = app(scratch, people, who, statement)
        assert bool(rows) is visible and (SECRET in str(rows)) is visible, statement


def test_planner_statistics_show_no_text(scratch, people):
    """T-N8-2: ``pg_stats`` holds sampled values. PostgreSQL leaves out every table whose row security applies to the
    reader, so nobody at runtime sees a sample, the conversation's user included. The superuser is the control."""
    for who in "cca":  # a repeated value becomes a most common one; only the last conversation of each user keeps its state
        transcript(scratch, people, who)
    _sql(scratch.db_admin, "ANALYZE")
    samples = ("SELECT tablename, attname FROM pg_stats WHERE schemaname = 'carvis' AND "
               f"concat(most_common_vals, histogram_bounds) LIKE '%{SECRET}%'")
    assert {row[0] for row in admin(scratch, samples)} == {"conversations", "turns", "webhook_events"}
    for who in "ac":
        for role in ("carvis_app", "carvis_worker"):
            assert app(scratch, people, who, f"SELECT 1 FROM pg_stats WHERE tablename = ANY('{{{','.join(TABLES)}}}')",
                       role=role) == [], (who, role)


def test_an_owner_who_left_the_workspace_reads_nothing_there(scratch, people):
    """T-N8-3: the owner rule adds to the workspace rule, it does not replace it."""
    transcript(scratch, people)
    left = {"app.user_id": people["c"], "app.workspace_ids": "{" + people["wc"] + "}"}
    for table in (*TABLES, "evidence_references"):
        assert as_role(scratch.db_admin, "carvis_app", [f"SELECT 1 FROM carvis.{table}"], left, fetch=True) == [], table


def test_the_worker_reads_rows_but_no_text(scratch, people):
    """T-N8-7: carvis_worker sees its workspaces' rows and references whoever owns them, no other workspace's, and may
    not name a text column, in a list, in ``*`` or in a condition."""
    transcript(scratch, people)
    assert counts(scratch, people, "a", role="carvis_worker") == (1, 1, 1, 1, 1)
    assert counts(scratch, people, "b", role="carvis_worker") == (0, 0, 0, 0, 0)
    assert len(app(scratch, people, "a", "SELECT t.outcome, r.ordinal FROM carvis.turns t JOIN "
                                         "carvis.evidence_references r ON r.turn_id = t.id", role="carvis_worker")) == 1
    for table, column in TEXT:
        for statement in (f"SELECT {column} FROM carvis.{table}", f"SELECT * FROM carvis.{table}",
                          f"SELECT id FROM carvis.{table} WHERE {column} IS NOT NULL",
                          f"SELECT to_jsonb(x) FROM carvis.{table} x"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                app(scratch, people, "a", statement, role="carvis_worker")


# --- writes by a member (T-N8-6, the owner-only side) --------------------------------------------------------------

def test_a_members_write_finds_no_row_and_the_guard_stops_an_unfiltered_one(scratch, people):
    """T-N8-6: a's UPDATE of c's conversation or call by ID changes 0 rows. Without WHERE and RETURNING no SELECT policy
    applies (PostgreSQL, CREATE POLICY), so the row is reached and the guard refuses."""
    c = transcript(scratch, people)
    before = conversation_row(scratch, c["conversation"]), call_row(scratch, c["call"])
    changes = {"conversations": "ended_at = now(), end_reason = 'vehicle_archived'",
               "calls": "status = 'ended', ended_at = now(), end_reason = 'conversation_ended'"}
    for (table, change), row, constraint in zip(changes.items(), (c["conversation"], c["call"]),
                                                ("conversations_owner_only", "calls_owner_only")):
        with tenant_connection(scratch, people, "a") as conn:
            assert conn.execute(f"UPDATE carvis.{table} SET {change} WHERE id = %s", (row,)).rowcount == 0
            with pytest.raises(psycopg.Error) as exc:
                conn.execute(f"UPDATE carvis.{table} SET {change}")
        assert refused(exc) == ("42501", constraint)
    assert (conversation_row(scratch, c["conversation"]), call_row(scratch, c["call"])) == before


# --- the archive cascade (T-N8-5) ------------------------------------------------------------------------------------

def ended(scratch, c) -> None:
    assert conversation_row(scratch, c["conversation"])["end_reason"] == "vehicle_archived"
    assert conversation_row(scratch, c["conversation"])["pending_question"] is None
    assert call_row(scratch, c["call"])["end_reason"] == "conversation_ended"


@pytest.mark.parametrize("savepoints", [0, 2])
def test_a_co_members_archive_ends_the_conversation_and_shows_nothing(scratch, people, savepoints):
    """T-N8-5: a archives the vehicle of c's open conversation, also inside savepoints: both c's conversation and call
    end, and a sees no row of c's in the same transaction or after it."""
    c = transcript(scratch, people)
    with tenant_connection(scratch, people, "a") as conn:
        for level in range(savepoints):
            conn.execute(f"SAVEPOINT s{level}")
        conn.execute(ARCHIVE.format(**c))
        for level in reversed(range(savepoints)):
            conn.execute(f"RELEASE SAVEPOINT s{level}")
        for table in TABLES:
            assert conn.execute(f"SELECT count(*) FROM carvis.{table}").fetchone() == (0,), table
    ended(scratch, c)
    assert counts(scratch, people, "a") == (0, 0, 0, 0, 0)


def test_the_cascade_reaches_only_the_archived_vehicle(scratch, people):
    """T-N8-5: another vehicle of the workspace, another workspace, and a's own open conversation stay open."""
    gone = transcript(scratch, people)
    mine = chain(scratch, people, "a", people["ws"])
    other = chain(scratch, people, "b")
    app(scratch, people, "a", ARCHIVE.format(**gone), fetch=False)
    ended(scratch, gone)
    for kept in (mine, other):
        assert conversation_row(scratch, kept["conversation"])["ended_at"] is None
        assert call_row(scratch, kept["call"])["status"] == "created"


def test_the_cascade_ends_every_members_conversation_on_the_vehicle(scratch, people):
    """T-N8-5: the archiving member's own conversation and a co-member's, on two versions' snapshots of one vehicle."""
    c = chain(scratch, people, "c", people["ws"])
    app(scratch, people, "a", f"UPDATE carvis.vehicles SET make = 'Changed' WHERE id = '{c['vehicle']}'", fetch=False)
    snapshot = add_snapshot(scratch, people, "a", c["vehicle"], version=2)
    app(scratch, people, "a", f"INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES ('{snapshot}')",
        fetch=False)
    app(scratch, people, "a", ARCHIVE.format(**c), fetch=False)
    assert admin(scratch, "SELECT DISTINCT end_reason, count(*) FROM carvis.conversations GROUP BY 1") == [
        ("vehicle_archived", 2)]


def test_an_archive_outside_the_runtime_also_ends_the_conversation(scratch, people):
    """Design section 5.2: the cascade no longer depends on who archives."""
    c = transcript(scratch, people)
    _sql(scratch.db_admin, ARCHIVE.format(**c))
    ended(scratch, c)


READER = "query_to_xml('SELECT id, pending_question, visual_hypothesis FROM carvis.conversations', true, false, '')"


@pytest.mark.parametrize("form", ["returning", "cte", "foreign_key"])
def test_no_expression_of_the_archiving_member_sees_the_conversation(scratch, people, form):
    """T-N8-5: a volatile reader in RETURNING, in a CTE, and in a CHECK on a's own temporary table that a foreign-key
    cascade evaluates inside the same statement, at trigger depth 1, between the stamp and the end."""
    c = transcript(scratch, people)
    archive = ARCHIVE.format(**c)
    statements = {
        "returning": [f"{archive} RETURNING {READER}::text"],
        "cte": [f"WITH x AS ({archive} RETURNING id) SELECT {READER}::text FROM x"],
        "foreign_key": [
            "CREATE TEMP TABLE parent (id int PRIMARY KEY)",
            # The CHECK fails, which fails the archive, if the reader returns any row.
            "CREATE TEMP TABLE child (id int REFERENCES parent ON UPDATE CASCADE, "
            f"CHECK (id < 2 OR position('<row' in {READER}::text) = 0))",
            "INSERT INTO parent VALUES (1)", "INSERT INTO child VALUES (1)",
            f"WITH y AS (UPDATE parent SET id = 2 RETURNING 1), x AS ({archive} RETURNING 1) "
            "SELECT (SELECT count(*) FROM y), (SELECT count(*) FROM x)"],
    }[form]
    seen = str(app(scratch, people, "a", statements))
    assert SECRET not in seen and c["conversation"] not in seen
    ended(scratch, c)


def test_a_members_own_trigger_sees_nothing_after_the_archive(scratch, people):
    """T-N8-5: a trigger a installs on its own temporary table runs as a, before and after the archive."""
    c = transcript(scratch, people)
    with tenant_connection(scratch, people, "a") as conn:
        conn.execute("CREATE TEMP TABLE mine (n bigint)")
        conn.execute("CREATE FUNCTION pg_temp.look() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN "
                     "NEW.n := (SELECT count(*) FROM carvis.conversations); RETURN NEW; END$$")
        conn.execute("CREATE TRIGGER look BEFORE INSERT ON mine FOR EACH ROW EXECUTE FUNCTION pg_temp.look()")
        conn.execute("INSERT INTO mine VALUES (NULL)")
        conn.execute(ARCHIVE.format(**c))
        conn.execute("INSERT INTO mine VALUES (NULL)")
        assert conn.execute("SELECT n FROM mine").fetchall() == [(0,), (0,)]
    ended(scratch, c)


@pytest.mark.parametrize("first", ["create", "release"])
def test_a_co_members_archive_waits_then_ends_what_was_committed(scratch, people, first):
    """T-N8-5, race: c's uncommitted conversation or turn holds the vehicle; a's archive waits, then its cascade sees the
    committed conversation, although a never does."""
    if first == "create":
        vehicle = add_vehicle(scratch, people, "c", people["ws"])
        snapshot = add_snapshot(scratch, people, "c", vehicle)
        held = "INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES ('%s')" % snapshot
    else:
        c = chain(scratch, people, "c", people["ws"])
        vehicle = c["vehicle"]
        held = f"INSERT INTO carvis.turns (call_id, tool_call_id, outcome) VALUES ('{c['call']}', 't', 'answered')"
    holder, waiter = tenant_connection(scratch, people, "c"), tenant_connection(scratch, people, "a")
    holder.execute(held)
    thread, result = in_thread(lambda: waiter.execute(ARCHIVE.format(vehicle=vehicle)))
    wait_until_blocked(scratch, waiter.info.backend_pid)
    holder.commit()
    holder.close()
    assert "error" not in joined(thread, result)
    waiter.commit()
    waiter.close()
    assert admin(scratch, "SELECT end_reason FROM carvis.conversations") == [("vehicle_archived",)]
    assert count(scratch, "calls", "ended_at IS NULL") == 0
    assert count(scratch, "turns") == (1 if first == "release" else 0)


# --- the cascade role by itself (T-N8-9) ----------------------------------------------------------------------------

def test_the_cascade_role_by_itself_sees_and_changes_nothing(scratch, people):
    """T-N8-9: with an open conversation, a vehicle archived by an earlier transaction, and any context set, the role
    sees 0 rows in its four tables, changes 0, and is denied every text column and the other tables."""
    transcript(scratch, people)
    old = add_vehicle(scratch, people, "a", people["ws"])
    add_snapshot(scratch, people, "a", old)
    app(scratch, people, "a", ARCHIVE.format(vehicle=old), fetch=False)
    context = ctx(people, "c")
    for table in ("vehicles", "vehicle_snapshots", "conversations", "calls"):
        assert as_role(scratch.db_admin, "carvis_cascade", [f"SELECT count(id) FROM carvis.{table}"], context,
                       fetch=True) == [(0,)], table
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL ROLE carvis_cascade")
        for change in ("carvis.conversations SET ended_at = now(), end_reason = 'vehicle_archived'",
                       "carvis.calls SET status = 'ended', ended_at = now(), end_reason = 'conversation_ended'"):
            assert conn.execute(f"UPDATE {change}").rowcount == 0
    for statement in (*(f"SELECT {column} FROM carvis.{table}" for table, column in TEXT),
                      *(f"SELECT 1 FROM carvis.{table}" for table in ("turns", "webhook_events", "evidence_references",
                                                                     "feedback", "users", "idempotency_keys")),
                      "UPDATE carvis.conversations SET pending_question = 'x'",
                      "UPDATE carvis.vehicles SET archived_at = now()", "DELETE FROM carvis.conversations",
                      "SELECT 1 FROM carvis_migrations.alembic_version"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_role(scratch.db_admin, "carvis_cascade", [statement], context)


def _as_cascade_after(scratch, people, setup: str):
    """One transaction: ``setup`` with triggers off (the stamp is written by hand, no cascade runs), then
    ``carvis_cascade`` with a's context."""
    conn = psycopg.connect(scratch.db_admin)
    conn.execute("SET LOCAL session_replication_role = replica")
    conn.execute(setup)
    conn.execute("SET LOCAL session_replication_role = origin")
    conn.execute("SET LOCAL ROLE carvis_cascade")
    for name, value in ctx(people, "a").items():
        conn.execute("SELECT set_config(%s, %s, true)", (name, value))
    return conn


@pytest.mark.parametrize("stamp,reached", [
    ("archived_at = now(), archived_xact = pg_current_xact_id()", True),
    ("archived_at = now(), archived_xact = NULL", False),  # archived, but not stamped by this transaction
    ("archived_at = now(), archived_xact = '3'::xid8", False),
    ("archived_at = now() - interval '1 s', archived_xact = pg_current_xact_id()", False),  # a restored stamp
    ("make = 'Changed'", False)])
def test_the_cascade_role_reaches_only_what_this_transaction_archived(scratch, people, stamp, reached):
    """T-N8-9: both the transaction stamp and the time must match. This is the cascade's positive case: with them the
    role ends c's conversation, and through conversations_end_calls its call; the guards allow it only that."""
    c = chain(scratch, people, "c", people["ws"])
    setup = f"UPDATE carvis.vehicles SET {stamp} WHERE id = '{c['vehicle']}'"
    end = "UPDATE carvis.conversations SET ended_at = now(), end_reason = '{}'"
    with _as_cascade_after(scratch, people, setup) as conn:
        if reached:
            for reason in ("superseded", "user"):
                with pytest.raises(psycopg.Error) as exc, conn.transaction():
                    conn.execute(end.format(reason))
                assert refused(exc) == ("42501", "conversations_owner_only")
            with pytest.raises(psycopg.Error) as exc, conn.transaction():
                conn.execute("UPDATE carvis.calls SET status = 'ended', ended_at = now(), "
                             "end_reason = 'conversation_ended'")  # the conversation has not ended yet
            assert refused(exc) == ("42501", "calls_owner_only")
        assert conn.execute(end.format("vehicle_archived")).rowcount == int(reached)
    assert (conversation_row(scratch, c["conversation"])["end_reason"] == "vehicle_archived") is reached
    assert (call_row(scratch, c["call"])["status"] == "ended") is reached


def test_a_member_cannot_do_the_cascades_write_after_archiving(scratch, people):
    """T-N8-6, T-N8-9: with the cascade off, a's own transaction archives c's vehicle; a's direct end of c's conversation,
    which the guard alone would admit, still finds no row."""
    c = chain(scratch, people, "c", people["ws"])
    _sql(scratch.db_admin, "ALTER TABLE carvis.vehicles DISABLE TRIGGER vehicles_end_conversations")
    with tenant_connection(scratch, people, "a") as conn:
        conn.execute(ARCHIVE.format(**c))
        assert conn.execute("UPDATE carvis.conversations SET ended_at = now(), end_reason = 'vehicle_archived' "
                            "WHERE id = %s", (c["conversation"],)).rowcount == 0
    assert conversation_row(scratch, c["conversation"])["ended_at"] is None


def test_no_runtime_role_can_run_attach_or_become_the_cascade(scratch, people, login):
    """T-N8-9: no role may execute the function, so none can attach it to a table of its own; none may switch to
    carvis_cascade."""
    for role in ("carvis_app", "carvis_worker", "carvis_bootstrap", "carvis_provisioner", "carvis_owner"):
        assert admin(scratch, f"SELECT has_function_privilege('{role}', 'carvis.vehicles_end_conversations()', "
                              f"'EXECUTE'), pg_has_role('{role}', 'carvis_cascade', 'MEMBER')") == [(False, False)], role
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app(scratch, people, "a", [
            "CREATE TEMP TABLE mine (id uuid, workspace_id uuid)",
            "CREATE TRIGGER mine AFTER INSERT ON mine FOR EACH ROW EXECUTE FUNCTION carvis.vehicles_end_conversations()"],
            fetch=False)
    with psycopg.connect(login) as conn:
        conn.execute("SET LOCAL ROLE carvis_app")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SET LOCAL ROLE carvis_cascade")
