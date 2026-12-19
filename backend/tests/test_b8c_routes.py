# ci-shard: db-10
"""M2 B8c through the real app on PostgreSQL 16: the account routes and a shop's owner routes (B8 design, section 3 and
section 8: tests 9, 10, 12, 16). Same server requirements as ``test_b1_migrations.py``; the identity provider is the
fake issuer of ``test_b2c_v1_postgres.py``, so no network is used.
"""
from __future__ import annotations

import re
import uuid


import main
from api_v1.auth import account_caller, current_caller
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from api_v1.account import account_router
from tests.test_b2c_v1_api import assert_envelope, flat_routes
from tests.test_b2c_v1_postgres import auth, run
from tests.test_b4_migration import add_call, add_conversation, add_snapshot, add_vehicle, admin, login  # noqa: F401
from tests.test_b8c_accounts import due, purge
from tests.test_b8d_export import head, people  # noqa: F401

ACCOUNT_ROUTES = {("DELETE", "/v1/me"), ("GET", "/v1/me/deletion"), ("POST", "/v1/me/restore")}


def calls_of(dependant):
    for dependency in dependant.dependencies:
        yield dependency.call
        yield from calls_of(dependency)


def routes() -> dict[tuple[str, str], object]:
    """Every /v1 route and method, with the caller dependency it has: exactly one of the two."""
    out = {}
    for route in flat_routes(main.app.routes):
        if not getattr(route, "path", "").startswith("/v1"):
            continue
        calls = set(calls_of(route.dependant))
        callers = calls & {current_caller, account_caller}
        assert len(callers) == 1, (route.path, callers)
        caller = callers.pop()
        for method in route.methods - {"HEAD"}:
            out[(method, route.path)] = caller
    return out


def send(login, who, *requests, subject=None):
    """``requests``: (method, path); every answer, in order, from one runtime (one rate limit)."""
    async def steps(client, runtime, engine):
        return [await client.request(method, path, headers=auth(subject or f"user-{who}")) for method, path in requests]
    return run(login, steps)


def one(login, who, method, path, **options):
    return send(login, who, (method, path), **options)[0]


def open_conversation(scratch, people, who) -> tuple[str, str]:
    vehicle = add_vehicle(scratch, people, who)
    snapshot = add_snapshot(scratch, people, who, vehicle)
    conversation = add_conversation(scratch, people, who, snapshot)
    return conversation, add_call(scratch, people, who, conversation)


def users(scratch) -> int:
    return admin(scratch, "SELECT count(*) FROM carvis.users")[0][0]


# --- test 9: the grace ------------------------------------------------------------------------------------------------

def test_the_account_router_itself_names_its_caller():
    assert [d.dependency for d in account_router.dependencies] == [account_caller]


def test_every_route_but_three_refuses_an_account_in_its_grace(scratch, login, people):
    table = routes()
    assert {key for key, caller in table.items() if caller is account_caller} == ACCOUNT_ROUTES
    answer = one(login, "b", "DELETE", "/v1/me")
    assert answer.status_code == 200 and answer.json()["status"] == "deleting", answer.text
    refused = [(method, re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path))
               for (method, path), caller in sorted(table.items()) if caller is current_caller]
    assert ("GET", "/v1/me") in refused and len(refused) > 10
    for (method, path), response in zip(refused, send(login, "b", *refused)):
        assert_envelope(response, 401, "unauthorized")
    for response in send(login, "b", ("GET", "/v1/me/deletion"), ("DELETE", "/v1/me")):
        assert response.status_code == 200 and response.json()["status"] == "deleting"
    # Mutation: let the first router admit "deleting", and GET /v1/me answers 200 here.


def test_the_request_ends_the_open_conversation_and_its_call(scratch, login, people):
    conversation, call = open_conversation(scratch, people, "b")
    answer = one(login, "b", "DELETE", "/v1/me")
    assert answer.status_code == 200, answer.text
    assert admin(scratch, f"SELECT ended_at IS NOT NULL, end_reason FROM carvis.conversations "
                          f"WHERE id = '{conversation}'") == [(True, "user")]
    assert admin(scratch, f"SELECT status FROM carvis.calls WHERE id = '{call}'") == [("ended",)]


def test_the_date_is_thirty_days_and_does_not_move(scratch, login, people):
    first, again, state = send(login, "b", ("DELETE", "/v1/me"), ("DELETE", "/v1/me"), ("GET", "/v1/me/deletion"))
    assert first.json() == again.json() == state.json()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", first.json()["delete_after"])
    assert admin(scratch, f"SELECT delete_after - now() BETWEEN interval '29 days 23 hours' AND interval '30 days' "
                          f"FROM carvis.users WHERE id = '{people['b']}'") == [(True,)]
    assert first.headers["cache-control"] == "no-store"


# --- test 16: a refused request changes nothing ---------------------------------------------------------------------

def test_the_only_owner_of_a_used_shop_is_refused_and_nothing_ends(scratch, login, people):
    conversation, call = open_conversation(scratch, people, "a")
    refusal = one(login, "a", "DELETE", "/v1/me")
    assert refusal.status_code == 409, refusal.text
    body = refusal.json()["error"]
    assert (body["code"], body["retryable"], body["details"]) == ("shop_needs_owner", False, {"workspace_id": people["ws"]})
    assert admin(scratch, f"SELECT ended_at FROM carvis.conversations WHERE id = '{conversation}'") == [(None,)]
    assert admin(scratch, f"SELECT status FROM carvis.calls WHERE id = '{call}'") == [("created",)]
    assert admin(scratch, f"SELECT status FROM carvis.users WHERE id = '{people['a']}'") == [("active",)]
    # Naming c lets a leave.
    named = one(login, "a", "PUT", f"/v1/workspaces/{people['ws']}/owners/{people['c']}")
    assert named.status_code == 204, named.text
    assert one(login, "a", "DELETE", "/v1/me").status_code == 200


# --- test 10 through the routes -------------------------------------------------------------------------------------

def test_restore_until_the_date_then_409_and_401(scratch, login, people):
    assert one(login, "b", "POST", "/v1/me/restore").status_code == 204  # active: nothing to do
    deleting, restored, me = send(login, "b", ("DELETE", "/v1/me"), ("POST", "/v1/me/restore"), ("GET", "/v1/me"))
    assert (deleting.status_code, restored.status_code, me.status_code) == (200, 204, 200)
    assert one(login, "b", "GET", "/v1/me/deletion").json() == {"status": "active", "delete_after": None}

    assert one(login, "b", "DELETE", "/v1/me").status_code == 200
    _sql(scratch.db_admin, f"UPDATE carvis.users SET delete_after = now() - interval '1 second' WHERE id = '{people['b']}'")
    late, me, state = send(login, "b", ("POST", "/v1/me/restore"), ("GET", "/v1/me"), ("GET", "/v1/me/deletion"))
    assert_envelope(late, 409, "account_deletion_started", retryable=False)
    assert_envelope(me, 401, "unauthorized")
    assert state.status_code == 200 and state.json()["status"] == "deleting"


def test_a_deleted_account_is_401_everywhere(scratch, login, people):
    _sql(scratch.db_admin, f"UPDATE carvis.users SET status = 'deleted' WHERE id = '{people['b']}'")
    for response in send(login, "b", ("GET", "/v1/me/deletion"), ("POST", "/v1/me/restore"), ("DELETE", "/v1/me"),
                         ("GET", "/v1/me")):
        assert_envelope(response, 401, "unauthorized")


# --- test 12: signing in after the purge ----------------------------------------------------------------------------

def test_an_old_token_after_the_purge_is_401_and_a_new_subject_is_a_new_account(scratch, login, people):
    due(scratch, people["b"])
    assert purge(scratch, people["b"]) is True
    before = users(scratch)
    for response in send(login, "b", ("GET", "/v1/me"), ("GET", "/v1/me/deletion"), ("POST", "/v1/me/restore")):
        assert_envelope(response, 401, "unauthorized")
    assert users(scratch) == before
    fresh = one(login, "b", "GET", "/v1/me", subject="user-b-again")
    assert fresh.status_code == 200, fresh.text
    assert fresh.json()["id"] != people["b"] and users(scratch) == before + 1


# --- a shop's members and owners ------------------------------------------------------------------------------------

def test_members_and_naming_are_for_owners_of_the_shop(scratch, login, people):
    ws, members = people["ws"], f"/v1/workspaces/{people['ws']}/members"
    listed = one(login, "a", "GET", members)
    assert listed.status_code == 200, listed.text
    assert listed.headers["cache-control"] == "no-store"
    body = listed.json()
    assert body["next_cursor"] is None
    assert [(m["user_id"], m["role"]) for m in body["items"]] == sorted(
        [(people["a"], "owner"), (people["c"], "member")])
    assert set(body["items"][0]) == {"user_id", "email", "display_name", "role"}

    assert_envelope(one(login, "c", "GET", members), 403, "forbidden")
    assert_envelope(one(login, "c", "PUT", f"/v1/workspaces/{ws}/owners/{people['c']}"), 403, "forbidden")
    for path in (f"/v1/workspaces/{people['wa']}/members", f"/v1/workspaces/{uuid.uuid4()}/members",
                 "/v1/workspaces/not-a-uuid/members", f"/v1/workspaces/{{{ws}}}/members"):
        assert_envelope(one(login, "a", "GET", path), 404, "not_found")
    assert_envelope(one(login, "b", "GET", members), 404, "not_found")
    for target in (people["b"], str(uuid.uuid4()), "nobody"):
        assert_envelope(one(login, "a", "PUT", f"/v1/workspaces/{ws}/owners/{target}"), 404, "not_found")

    first, again = send(login, "a", ("PUT", f"/v1/workspaces/{ws}/owners/{people['c']}"),
                        ("PUT", f"/v1/workspaces/{ws}/owners/{people['c']}"))
    assert (first.status_code, again.status_code) == (204, 204)
    assert admin(scratch, f"SELECT user_id::text, role FROM carvis.memberships WHERE workspace_id = '{ws}' "
                          "ORDER BY 1") == sorted([(people["a"], "owner"), (people["c"], "owner")])
    assert one(login, "c", "GET", members).status_code == 200
    assert one(login, "c", "GET", f"/v1/workspaces/{ws.upper()}/members").status_code == 200  # as the other routes


def test_members_come_in_pages(scratch, login, people):
    ws = people["ws"]
    first = one(login, "a", "GET", f"/v1/workspaces/{ws}/members?limit=1")
    page = first.json()
    assert len(page["items"]) == 1 and page["next_cursor"]
    second = one(login, "a", "GET", f"/v1/workspaces/{ws}/members?limit=1&cursor={page['next_cursor']}").json()
    assert len(second["items"]) == 1 and second["next_cursor"] is None
    assert page["items"][0]["user_id"] < second["items"][0]["user_id"]
    assert_envelope(one(login, "a", "GET", f"/v1/workspaces/{ws}/members?cursor=garbage"), 422, "validation_failed")


def test_a_member_in_their_grace_is_not_listed_and_cannot_be_named(scratch, login, people):
    ws = people["ws"]
    _sql(scratch.db_admin, f"UPDATE carvis.users SET status = 'deleting', delete_after = now() + interval '1 day' "
                           f"WHERE id = '{people['c']}'")
    items = one(login, "a", "GET", f"/v1/workspaces/{ws}/members").json()["items"]
    assert [m["user_id"] for m in items] == [people["a"]]
    assert_envelope(one(login, "a", "PUT", f"/v1/workspaces/{ws}/owners/{people['c']}"), 404, "not_found")


def test_ten_account_requests_a_minute_per_user(scratch, login, people):
    paths = [("GET", "/v1/me/deletion")] * 6 + [("GET", f"/v1/workspaces/{people['ws']}/members")] * 4
    answers = send(login, "a", *paths, ("POST", "/v1/me/restore"), ("GET", "/v1/me"))
    assert all(r.status_code == 200 for r in answers[:10])
    assert_envelope(answers[10], 429, "rate_limited", retryable=True)
    assert answers[11].status_code == 200  # the other routes keep their own limits
