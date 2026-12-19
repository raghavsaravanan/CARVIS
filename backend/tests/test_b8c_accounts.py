# ci-shard: db-7
"""M2 B8c on PostgreSQL 16: deletion, restore, a shop's owners, the loader's trigger and the purge (B8 design, section 8:
tests 2, 3, 6, 7, 10, 11, 12a, 13, 14). Statements run as ``carvis_app`` with a's, b's or c's context and commit, as the
API does; the loader runs as ``carvis_loader``. Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import json
import random
import threading
import time
import uuid

import psycopg
import pytest

from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import ensure
from tests.test_b4_migration import (add_snapshot, add_vehicle, admin, chain, ctx, in_thread, joined,  # noqa: F401
                                     login, wait_until_blocked)
from tests.test_b8d_export import forced, head, own_work, people, world  # noqa: F401

SHOP_NEEDS_OWNER, DELETION_STARTED = "CV001", "CV002"
VIOLATIONS = """SELECT w.id FROM carvis.workspaces AS w WHERE w.kind = 'shop'
  AND EXISTS (SELECT 1 FROM carvis.memberships m JOIN carvis.users u ON u.id = m.user_id
              WHERE m.workspace_id = w.id AND u.status = 'active')
  AND NOT EXISTS (SELECT 1 FROM carvis.memberships m JOIN carvis.users u ON u.id = m.user_id
                  WHERE m.workspace_id = w.id AND m.role = 'owner' AND u.status = 'active')"""


# --- helpers ------------------------------------------------------------------------------------------------------

def settings(scratch, user: str) -> dict[str, str]:
    """The context the API sets: the user, and the workspaces of its memberships at the start of the transaction."""
    ids = [str(r[0]) for r in admin(scratch, f"SELECT workspace_id FROM carvis.memberships WHERE user_id = '{user}'")]
    return {"app.user_id": user, "app.workspace_ids": "{" + ",".join(ids) + "}"}


def as_app(scratch, user: str, *statements: str, role: str = "carvis_app"):
    """One committed transaction as ``role`` with ``user``'s context; the last statement's first column."""
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute(f"SET LOCAL ROLE {role}")
        for name, value in settings(scratch, user).items():
            conn.execute("SELECT set_config(%s, %s, true)", (name, value))
        cursor = None
        for statement in statements:
            cursor = conn.execute(statement)
        row = cursor.fetchone() if cursor is not None and cursor.description else None
        return row[0] if row else None


def request(scratch, user):
    return as_app(scratch, user, "SELECT carvis.request_account_deletion()")


def restore(scratch, user):
    return as_app(scratch, user, "SELECT carvis.restore_account()")


def name(scratch, user, workspace, target):
    return as_app(scratch, user, f"SELECT carvis.name_shop_owner('{workspace}', '{target}')")


def state(scratch, user) -> tuple:
    return admin(scratch, f"SELECT status, delete_after IS NOT NULL FROM carvis.users WHERE id = '{user}'")[0]


def role(scratch, workspace, user):
    rows = admin(scratch, f"SELECT role FROM carvis.memberships WHERE workspace_id = '{workspace}' AND user_id = '{user}'")
    return rows[0][0] if rows else None


def refused(fn, code):
    with pytest.raises(psycopg.Error) as info:
        fn()
    assert info.value.sqlstate == code, info.value
    return info.value


def due(scratch, user, hours=2.0):
    _sql(scratch.db_admin, f"UPDATE carvis.users SET status = 'deleting', "
                           f"delete_after = now() - interval '{hours} hours' WHERE id = '{user}'")


def purge(scratch, user) -> bool:
    return as_app(scratch, user, f"SELECT carvis.purge_account('{user}')")


def loader(scratch, *statements: str):
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL ROLE carvis_loader")
        for statement in statements:
            conn.execute(statement)


def synthetic_shop(scratch, owner: str, *members: str) -> str:
    shop = str(uuid.uuid4())
    loader(scratch, f"INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES ('{shop}', 'shop', 'Sim', true)",
           f"INSERT INTO carvis.memberships VALUES ('{shop}', '{owner}', 'owner')",
           *(f"INSERT INTO carvis.memberships VALUES ('{shop}', '{m}', 'member')" for m in members))
    return shop


def no_violation(scratch):
    assert admin(scratch, VIOLATIONS) == []


# --- request and restore (tests 10, 11, 14, 16 at the database) -------------------------------------------------------

def test_request_sets_a_date_that_does_not_move(scratch, people):
    """Test 11: a request answers a date 720 hours ahead; a second one, also at the same moment, the same date."""
    first = request(scratch, people["b"])
    assert state(scratch, people["b"]) == ("deleting", True)
    assert abs((admin(scratch, "SELECT now()")[0][0] - first).total_seconds() + 720 * 3600) < 60
    assert request(scratch, people["b"]) == first
    results = [in_thread(lambda: request(scratch, people["b"])) for _ in range(2)]
    assert {joined(*r)["value"] for r in results} == {first}


def test_the_only_owner_of_a_used_shop_must_name_another(scratch, people):
    """Rule 1 and test 14: refused with the shop's ID; after a names c, the request succeeds and both stay owners,
    through a committed transaction as carvis_app (0015's deferred owner check accepts it)."""
    error = refused(lambda: request(scratch, people["a"]), SHOP_NEEDS_OWNER)
    assert error.diag.message_detail == people["ws"]
    assert state(scratch, people["a"]) == ("active", False)
    assert name(scratch, people["c"], people["ws"], people["a"]) == "forbidden"  # c is no owner
    assert name(scratch, people["a"], people["ws"], people["c"]) == "named"
    assert name(scratch, people["a"], people["ws"], people["c"]) == "named"  # already an owner: the same answer
    assert role(scratch, people["ws"], people["c"]) == "owner" and role(scratch, people["ws"], people["a"]) == "owner"
    request(scratch, people["a"])
    assert state(scratch, people["a"]) == ("deleting", True)
    no_violation(scratch)


def test_naming_answers_not_found_for_everybody_but_an_active_member(scratch, people):
    assert name(scratch, people["a"], people["ws"], people["b"]) == "not_found"  # no member
    assert name(scratch, people["a"], people["wa"], people["a"]) == "not_found"  # personal workspace
    assert name(scratch, people["a"], people["wb"], people["b"]) == "not_found"  # not a's
    assert name(scratch, people["a"], str(uuid.uuid4()), people["c"]) == "not_found"
    request(scratch, people["c"])  # c is no owner: allowed
    assert name(scratch, people["a"], people["ws"], people["c"]) == "not_found"  # being deleted
    assert role(scratch, people["ws"], people["c"]) == "member"


def test_a_member_and_a_lone_owner_may_leave(scratch, people):
    request(scratch, people["c"])
    request(scratch, people["a"])  # no other active member is left
    assert state(scratch, people["a"])[0] == state(scratch, people["c"])[0] == "deleting"
    no_violation(scratch)


def test_restore_until_the_date_and_rule_3(scratch, people):
    """Rule 3 with the owner's condition 7: c comes back to a shop with no active owner and becomes its owner; a, who
    comes back later, stays an owner; nobody becomes owner where another active owner exists."""
    request(scratch, people["c"])
    request(scratch, people["a"])
    assert restore(scratch, people["c"]) is True
    assert state(scratch, people["c"]) == ("active", False)
    assert role(scratch, people["ws"], people["c"]) == "owner"
    assert restore(scratch, people["a"]) is True and role(scratch, people["ws"], people["a"]) == "owner"
    assert restore(scratch, people["a"]) is False  # already active
    no_violation(scratch)


def test_a_returning_member_does_not_become_owner_beside_an_active_owner(scratch, people):
    request(scratch, people["c"])
    assert restore(scratch, people["c"]) is True
    assert role(scratch, people["ws"], people["c"]) == "member"


def test_restore_ends_at_the_date(scratch, people):
    """Test 10: one second before the date restore succeeds; one second after it is refused and nothing changes."""
    request(scratch, people["b"])
    _sql(scratch.db_admin, f"UPDATE carvis.users SET delete_after = clock_timestamp() + interval '2 seconds' "
                           f"WHERE id = '{people['b']}'")
    assert restore(scratch, people["b"]) is True
    request(scratch, people["b"])
    _sql(scratch.db_admin, f"UPDATE carvis.users SET delete_after = clock_timestamp() - interval '1 second' "
                           f"WHERE id = '{people['b']}'")
    refused(lambda: restore(scratch, people["b"]), DELETION_STARTED)
    assert state(scratch, people["b"]) == ("deleting", True)


def test_no_function_works_without_a_user(scratch, people):
    for statement in ("SELECT carvis.request_account_deletion()", "SELECT carvis.restore_account()",
                      f"SELECT carvis.name_shop_owner('{people['ws']}', '{people['c']}')",
                      f"SELECT * FROM carvis.shop_members('{people['ws']}', NULL, 10)"):
        with psycopg.connect(scratch.db_admin) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SET LOCAL ROLE carvis_app")
            conn.execute(statement)
    with psycopg.connect(scratch.db_admin) as conn, pytest.raises(psycopg.errors.InvalidTransactionState):
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        conn.execute("SET LOCAL ROLE carvis_app")
        conn.execute("SELECT set_config('app.user_id', %s, true)", (people["b"],))
        conn.execute("SELECT carvis.request_account_deletion()")


def test_members_are_shown_to_owners_only(scratch, people):
    rows = lambda who: as_app(scratch, people[who], "SELECT json_agg(s ORDER BY s.user_id) FROM "  # noqa: E731
                              f"carvis.shop_members('{people['ws']}', NULL, 10) AS s")
    assert rows("c") is None
    listed = rows("a")
    assert {(m["user_id"], m["role"]) for m in listed} == {(people["a"], "owner"), (people["c"], "member")}
    request(scratch, people["c"])
    assert [m["user_id"] for m in rows("a")] == [people["a"]]


# --- the loader's trigger (test 13, its half) -----------------------------------------------------------------------

def test_the_loader_adds_members_only_under_an_active_owner(scratch, people):
    shop = synthetic_shop(scratch, people["a"], people["b"])
    assert role(scratch, shop, people["b"]) == "member"
    request(scratch, people["c"])
    with pytest.raises(psycopg.errors.CheckViolation, match="not active"):
        loader(scratch, f"INSERT INTO carvis.memberships VALUES ('{shop}', '{people['c']}', 'member')")
    restore(scratch, people["c"])
    other = synthetic_shop(scratch, people["c"])
    as_app(scratch, people["c"], "SELECT carvis.request_account_deletion()")  # c alone in it
    with pytest.raises(psycopg.errors.CheckViolation, match="no active owner"):
        loader(scratch, f"INSERT INTO carvis.memberships VALUES ('{other}', '{people['b']}', 'member')")
    loader(scratch, f"INSERT INTO carvis.memberships VALUES ('{other}', '{people['b']}', 'owner')")  # added as owner
    with pytest.raises(psycopg.errors.CheckViolation, match="no active owner"):  # a member before any owner
        shop = str(uuid.uuid4())
        loader(scratch, f"INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES ('{shop}', 'shop', 'S', true)",
               f"INSERT INTO carvis.memberships VALUES ('{shop}', '{people['b']}', 'member')",
               f"INSERT INTO carvis.memberships VALUES ('{shop}', '{people['a']}', 'owner')")
    no_violation(scratch)


def test_the_loaders_entry_point_puts_owners_first(scratch, people):
    """``brain.entries.create_workspace`` inserts owners before members, whatever the order of the file."""
    from brain.entries import Workspace, create_workspace

    shop, scope = (admin(scratch, "SELECT carvis.uuid_v7()")[0][0] for _ in range(2))
    file = Workspace.model_validate_json(json.dumps({
        "schema": "carvis-workspace/1", "workspace_id": str(shop), "scope_id": str(scope), "name": "Sim Shop",
        "members": [{"user_id": people["b"], "role": "member"}, {"user_id": people["a"], "role": "owner"}]}))
    import brain.entries as entries

    original = entries._loading

    from contextlib import contextmanager

    @contextmanager
    def loading(_):
        with psycopg.connect(scratch.db_admin) as conn:
            conn.execute("SET LOCAL ROLE carvis_loader")
            yield conn

    entries._loading = loading
    try:
        create_workspace(file)
    finally:
        entries._loading = original
    assert role(scratch, str(shop), people["b"]) == "member" and role(scratch, str(shop), people["a"]) == "owner"


# --- concurrency (test 13) --------------------------------------------------------------------------------------------

def held(scratch, user: str, *statements: str):
    """An open transaction as carvis_app with ``user``'s context, after ``statements``; the caller commits it."""
    conn = psycopg.connect(scratch.db_admin)
    conn.execute("SET LOCAL ROLE carvis_app")
    for key, value in settings(scratch, user).items():
        conn.execute("SELECT set_config(%s, %s, true)", (key, value))
    for statement in statements:
        conn.execute(statement)
    return conn


def test_loader_last_waits_for_the_request_and_is_refused(scratch, people):
    shop = synthetic_shop(scratch, people["b"])  # b, the only owner, no member yet
    conn = held(scratch, people["b"], "SELECT carvis.request_account_deletion()")
    thread, result = in_thread(lambda: loader(
        scratch, f"INSERT INTO carvis.memberships VALUES ('{shop}', '{people['c']}', 'member')"))
    wait_until_blocked(scratch)
    conn.commit()
    conn.close()
    assert isinstance(joined(thread, result).get("error"), psycopg.errors.CheckViolation)
    no_violation(scratch)


def test_request_last_waits_for_the_loader_and_is_refused(scratch, people):
    shop = synthetic_shop(scratch, people["b"])
    conn = psycopg.connect(scratch.db_admin)
    conn.execute("SET LOCAL ROLE carvis_loader")
    conn.execute(f"INSERT INTO carvis.memberships VALUES ('{shop}', '{people['c']}', 'member')")
    thread, result = in_thread(lambda: request(scratch, people["b"]))
    wait_until_blocked(scratch)
    conn.commit()
    conn.close()
    error = joined(thread, result).get("error")
    assert error is not None and error.sqlstate == SHOP_NEEDS_OWNER and error.diag.message_detail == shop
    no_violation(scratch)


def test_the_loader_adding_the_requester_to_a_new_shop_waits_and_is_refused(scratch, people):
    """The request holds b's account lock; the loader makes b the owner of a new shop with a member. Its trigger waits for
    the same lock, then finds b being deleted. (The shop is new: no shop lock of the request can cover it.)"""
    conn = held(scratch, people["b"], "SELECT carvis.request_account_deletion()")
    thread, result = in_thread(lambda: synthetic_shop(scratch, people["b"], people["c"]))
    wait_until_blocked(scratch)
    conn.commit()
    conn.close()
    assert isinstance(joined(thread, result).get("error"), psycopg.errors.CheckViolation)
    no_violation(scratch)


def test_a_request_waits_for_the_loader_adding_its_user_to_a_new_shop(scratch, people):
    """The loader's open transaction made b the owner of a new shop with a member; b's request waits for b's account
    lock, reads b's shops again and refuses."""
    shop = str(uuid.uuid4())
    conn = psycopg.connect(scratch.db_admin)
    conn.execute("SET LOCAL ROLE carvis_loader")
    for statement in (f"INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES ('{shop}', 'shop', 'Sim', true)",
                      f"INSERT INTO carvis.memberships VALUES ('{shop}', '{people['b']}', 'owner')",
                      f"INSERT INTO carvis.memberships VALUES ('{shop}', '{people['c']}', 'member')"):
        conn.execute(statement)
    thread, result = in_thread(lambda: request(scratch, people["b"]))
    wait_until_blocked(scratch)
    conn.commit()
    conn.close()
    error = joined(thread, result).get("error")
    assert error is not None and error.sqlstate == SHOP_NEEDS_OWNER and error.diag.message_detail == shop
    no_violation(scratch)


def test_a_shop_committed_after_the_context_was_set_is_read_again(scratch, people):
    """The request's session has its context before the loader commits a new shop of b with a member; the request reads
    b's shops again after the account lock, sees it and refuses."""
    conn = held(scratch, people["b"])  # context computed without the new shop
    shop = synthetic_shop(scratch, people["b"], people["c"])
    with pytest.raises(psycopg.Error) as info:
        conn.execute("SELECT carvis.request_account_deletion()")
    conn.close()
    assert info.value.sqlstate == SHOP_NEEDS_OWNER and info.value.diag.message_detail == shop
    no_violation(scratch)


def test_naming_waits_for_the_callers_own_request(scratch, people):
    """The caller's request commits while it names an owner: checked again under the shop lock, refused."""
    as_app(scratch, people["a"], f"SELECT carvis.name_shop_owner('{people['ws']}', '{people['c']}')")
    conn = held(scratch, people["a"], "SELECT carvis.request_account_deletion()")
    thread, result = in_thread(lambda: name(scratch, people["a"], people["ws"], people["c"]))
    wait_until_blocked(scratch)
    conn.commit()
    conn.close()
    assert joined(thread, result)["value"] == "forbidden"


def test_random_sequences_keep_an_active_owner(scratch, login, people):
    """Request, restore, naming and loader inserts (a new shop, a new member) by four users in two shops, from two
    connections at once; a third reads the committed state all the time and never sees a shop with an active member and
    no active owner."""
    users = [people["a"], people["b"], people["c"], str(ensure(login, "user-d")[1][0])]
    shops = [people["ws"], synthetic_shop(scratch, people["b"], people["c"])]
    stop, seen, errors = threading.Event(), [], []

    def check():
        while not stop.is_set():
            found = admin(scratch, VIOLATIONS)
            if found:
                seen.append(found)
            time.sleep(0.005)

    def worker(seed):
        rng = random.Random(seed)
        for _ in range(60):
            user, other, shop = rng.choice(users), rng.choice(users), rng.choice(shops)
            action = rng.randrange(5)
            try:
                if action == 0:
                    request(scratch, user)
                elif action == 1:
                    restore(scratch, user)
                elif action == 2:
                    name(scratch, user, shop, other)
                elif action == 3:
                    loader(scratch, f"INSERT INTO carvis.memberships VALUES ('{shops[1]}', '{other}', "
                                    f"'{rng.choice(['owner', 'member'])}') ON CONFLICT DO NOTHING")
                else:
                    shops.append(synthetic_shop(scratch, user, other) if user != other else synthetic_shop(scratch, user))
            except psycopg.Error as error:
                if error.sqlstate not in (SHOP_NEEDS_OWNER, DELETION_STARTED, "23514", "40P01", "42501"):
                    errors.append(error)

    checker = threading.Thread(target=check)
    checker.start()
    workers = [threading.Thread(target=worker, args=(seed,)) for seed in (11, 29)]
    for thread in workers:
        thread.start()
    for thread in workers:
        thread.join(120)
    stop.set()
    checker.join()
    assert not errors, errors[:3]
    assert not seen, seen[:3]
    no_violation(scratch)


# --- the purge (tests 2, 3, 6, 7, 12a) ---------------------------------------------------------------------------------

TABLES = ("users", "workspaces", "memberships", "vehicles", "vehicle_snapshots", "conversations", "calls", "turns",
          "webhook_events", "evidence_references", "feedback", "idempotency_keys", "audit_events")


def every_row(scratch) -> dict[str, set[str]]:
    return {table: {json.dumps(r[0], sort_keys=True) for r in admin(scratch, f"SELECT to_jsonb(t) FROM carvis.{table} t")}
            for table in TABLES}


def all_text(scratch) -> str:
    """Every row of every table of the schema, as text."""
    tables = [r[0] for r in admin(scratch, "SELECT relname FROM pg_class WHERE relnamespace = 'carvis'::regnamespace "
                                           "AND relkind = 'r'")]
    return "\n".join(str(r[0]) for table in tables for r in admin(scratch, f"SELECT t::text FROM carvis.{table} t"))


@pytest.fixture
def left(scratch, login, people, world):
    """a's work in a shop of b's, which a then left (the membership removed as the admin; no runtime path can)."""
    shop = str(uuid.uuid4())
    _sql(scratch.db_admin, "BEGIN", f"INSERT INTO carvis.workspaces (id, kind, name) VALUES ('{shop}', 'shop', 'Left')",
         f"INSERT INTO carvis.memberships VALUES ('{shop}', '{people['b']}', 'owner'), ('{shop}', '{people['a']}', 'member')",
         "COMMIT")
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL ROLE carvis_app")
        conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                     (people["b"], "{" + shop + "}"))
        vehicle = conn.execute(f"INSERT INTO carvis.vehicles (workspace_id, year, make, model) VALUES ('{shop}', 2019, "
                               "'Ford', 'F-150') RETURNING id").fetchone()[0]
        snapshot = conn.execute("INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) "
                                f"VALUES ('{vehicle}', 1) RETURNING id").fetchone()[0]
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL ROLE carvis_app")
        conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                     (people["a"], "{" + ",".join((shop, people["wa"], people["ws"])) + "}"))
        conn.execute("UPDATE carvis.conversations SET ended_at = now(), end_reason = 'user' "  # one open per user
                     f"WHERE user_id = '{people['a']}' AND ended_at IS NULL")
        conversation = conn.execute("INSERT INTO carvis.conversations (vehicle_snapshot_id) "
                                    f"VALUES ('{snapshot}') RETURNING id").fetchone()[0]
        call = conn.execute(f"INSERT INTO carvis.calls (conversation_id) VALUES ('{conversation}') RETURNING id").fetchone()[0]
        turn = conn.execute("INSERT INTO carvis.turns (call_id, tool_call_id, question_text, outcome) "
                            f"VALUES ('{call}', 'left-1', 'MARK-a left?', 'answered') RETURNING id").fetchone()[0]
        conn.execute(f"INSERT INTO carvis.feedback (turn_id, kind, comment) VALUES ('{turn}', 'missing', 'MARK-a left')")
    _sql(scratch.db_admin, f"DELETE FROM carvis.memberships WHERE workspace_id = '{shop}' AND user_id = '{people['a']}'")
    return {"shop": shop, "conversation": str(conversation), "turn": str(turn)}


def leave_alone(scratch, people):
    """a names c an owner of the shop, then requests the deletion; the date is moved into the past."""
    name(scratch, people["a"], people["ws"], people["c"])
    request(scratch, people["a"])
    due(scratch, people["a"])


def test_nothing_of_the_user_is_left_and_nobody_else_loses_anything(scratch, people, world, left):
    """Tests 2 and 3: after the purge no column of any table holds a's marker or e-mail; every row that remains is
    unchanged, except a's emptied user row; c's conversation on the shop snapshot that a confirmed is untouched."""
    leave_alone(scratch, people)
    # Idempotency keys of a (also in the shop a has left) and of c, each with its marker.
    for who, workspace in (("a", people["wa"]), ("a", people["ws"]), ("a", left["shop"]), ("c", people["ws"])):
        _sql(scratch.db_admin, "INSERT INTO carvis.idempotency_keys (workspace_id, user_id, operation, key, fingerprint) "
                               f"VALUES ('{workspace}', '{people[who]}', 'create_feedback', 'MARK-{who}-{workspace[-6:]}', "
                               "repeat('a', 64))")
    before = every_row(scratch)
    assert "MARK-a" in all_text(scratch)
    assert [t for t in TABLES if not before[t]] in ([], ["audit_events"])  # a row in every table the purge touches
    assert purge(scratch, people["a"]) is True
    text = all_text(scratch)
    assert "MARK-a" not in text and "MARK-a@example.test" not in text
    after = every_row(scratch)
    for table in TABLES:
        changed = after[table] - before[table]
        if table == "users":
            (row,) = [json.loads(r) for r in changed]
            assert (row["id"], row["status"], row["email"], row["display_name"], row["delete_after"]) == (
                people["a"], "deleted", None, None, None)
        else:
            assert not changed, table
    assert admin(scratch, f"SELECT count(*) FROM carvis.vehicle_snapshots WHERE confirmed_by = '{people['a']}' "
                          f"AND workspace_id = '{people['ws']}'") == [(1,)]
    assert admin(scratch, f"SELECT count(*) FROM carvis.conversations WHERE user_id = '{people['c']}'")[0][0] == 2
    assert admin(scratch, f"SELECT count(*) FROM carvis.memberships WHERE user_id = '{people['a']}'") == [(2,)]
    assert admin(scratch, f"SELECT count(*) FROM carvis.workspaces WHERE personal_owner_user_id = '{people['a']}'") == [(1,)]
    assert admin(scratch, f"SELECT count(*) FROM carvis.feedback WHERE turn_id = '{left['turn']}'") == [(0,)]
    assert purge(scratch, people["a"]) is False  # no longer due


def test_a_user_who_is_not_due_is_not_purged(scratch, people):
    chain(scratch, people, "b")
    request(scratch, people["b"])
    assert purge(scratch, people["b"]) is False
    due(scratch, people["b"], hours=0.9)
    assert purge(scratch, people["b"]) is False
    due(scratch, people["b"], hours=1.1)
    assert purge(scratch, people["b"]) is True
    assert purge(scratch, people["a"]) is False  # active


def test_two_servers_purge_once(scratch, people):
    """Test 7: two purges at once; one returns true, the other waits for its row lock and returns false."""
    chain(scratch, people, "b")
    request(scratch, people["b"])
    due(scratch, people["b"])
    conn = held(scratch, people["b"], f"SELECT carvis.purge_account('{people['b']}')")
    thread, result = in_thread(lambda: purge(scratch, people["b"]))
    wait_until_blocked(scratch)
    conn.commit()
    conn.close()
    assert joined(thread, result) == {"value": False}
    assert state(scratch, people["b"]) == ("deleted", False)


def test_a_failure_inside_the_purge_changes_nothing(scratch, people):
    """Test 6, inside step 4: a lock held on one of b's rows makes the purge time out; everything stays, and the next
    run purges."""
    rows = chain(scratch, people, "b")
    request(scratch, people["b"])
    due(scratch, people["b"])
    before = every_row(scratch)
    with psycopg.connect(scratch.db_admin) as blocker:
        blocker.execute(f"SELECT 1 FROM carvis.vehicles WHERE id = '{rows['vehicle']}' FOR UPDATE")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            as_app(scratch, people["b"], "SET LOCAL lock_timeout = '200ms'",
                   f"SELECT carvis.purge_account('{people['b']}')")
    assert every_row(scratch) == before
    assert purge(scratch, people["b"]) is True


def test_identities_are_forgotten_a_day_after_the_purge(scratch, people, login):
    """Test 12a: 24 hours minus a second, nothing; plus a second, issuer and subject are overwritten and no table holds
    them; an active, a due (not yet purged) and a freshly deleted user are unchanged."""
    request(scratch, people["b"])
    due(scratch, people["a"])
    assert purge(scratch, people["a"]) is True
    request(scratch, people["c"])
    due(scratch, people["c"])
    assert purge(scratch, people["c"]) is True  # fresh: deleted just now
    _sql(scratch.db_admin, f"UPDATE carvis.users SET updated_at = now() - interval '24 hours' + interval '1 second' "
                           f"WHERE id = '{people['a']}'")
    forget = lambda: as_app(scratch, people["a"], "SELECT carvis.forget_identities()")  # noqa: E731
    assert forget() == 0
    active = str(ensure(login, "user-d")[1][0])
    due(scratch, people["b"])  # due but not purged yet (a provider failed): the purge role sees it; it must keep its subject
    _sql(scratch.db_admin, f"UPDATE carvis.users SET updated_at = now() - interval '24 hours' - interval '1 second' "
                           f"WHERE id IN ('{people['a']}', '{people['b']}', '{active}')")  # only a is deleted
    others = admin(scratch, f"SELECT to_jsonb(u) FROM carvis.users u WHERE id <> '{people['a']}' ORDER BY id")
    assert forget() == 1 and forget() == 0
    assert admin(scratch, f"SELECT auth_issuer, auth_subject FROM carvis.users WHERE id = '{people['a']}'") == [
        ("deleted", people["a"])]
    assert "user-a" not in all_text(scratch).replace("user-a@", "")
    assert admin(scratch, f"SELECT to_jsonb(u) FROM carvis.users u WHERE id <> '{people['a']}' ORDER BY id") == others
