# ci-shard: db-6
"""M4-2b: ``PATCH /v1/me`` (the caller's display name) and migration 0020 on PostgreSQL 16 and 17. The routes run through the
real app with the fake issuer of ``test_b2c_v1_postgres.py`` (no network); the database rules run as ``carvis_app`` with a
user's context. Drift is applied by the superuser in a transaction that is rolled back. Same server requirements as
``test_b1_migrations.py``.
"""
from __future__ import annotations

import uuid

import psycopg
import pytest

from db.catalog import PROFILE_POLICIES
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import violations
from tests.test_b2c_v1_api import assert_envelope
from tests.test_b2c_v1_postgres import auth, run
from tests.test_b4_migration import admin, app, login  # noqa: F401
from tests.test_b5a_migration import bodies
from tests.test_b6_migration import schema
from tests.test_b6b_migration import drifts
from tests.test_b8d_export import people  # noqa: F401

HEAD = "0020_profile_name"
PREVIOUS = "0019_account_deletion"
SET_NAME = "UPDATE carvis.users SET display_name = 'Mallory', updated_at = now() WHERE id = '{id}' RETURNING id"


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def previous(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    return migrator


def patch(login, who, body=None, *, content=None, headers=None):
    async def steps(client, runtime, engine):
        sent = auth(f"user-{who}") if headers is None else headers
        if content is not None:
            return await client.patch("/v1/me", content=content, headers={**sent, "Content-Type": "application/json"})
        return await client.patch("/v1/me", json=body, headers=sent)
    return run(login, steps)


def get_me(login, who):
    async def steps(client, runtime, engine):
        return await client.get("/v1/me", headers=auth(f"user-{who}"))
    return run(login, steps)


def name_of(scratch, user) -> list:
    return admin(scratch, f"SELECT display_name FROM carvis.users WHERE id = '{user}'")


# --- the route ------------------------------------------------------------------------------------------------------

def test_sets_trims_and_clears_the_name_and_answers_as_get(scratch, login, people):
    before = admin(scratch, f"SELECT updated_at FROM carvis.users WHERE id = '{people['a']}'")[0][0]
    answer = patch(login, "a", {"display_name": "  Ann Example \n"})
    assert answer.status_code == 200, answer.text
    assert answer.json() == get_me(login, "a").json()
    assert answer.json()["display_name"] == "Ann Example" and answer.json()["id"] == people["a"]
    assert set(answer.json()) == {"id", "email", "display_name", "created_at", "features"}
    assert answer.headers["cache-control"] == "no-store"
    assert name_of(scratch, people["a"]) == [("Ann Example",)]
    assert admin(scratch, f"SELECT updated_at > '{before.isoformat()}' FROM carvis.users WHERE id = '{people['a']}'") == [
        (True,)]
    again = patch(login, "a", {"display_name": "Ann Example"})  # idempotent: the same answer
    assert again.status_code == 200 and again.json() == answer.json()
    cleared = patch(login, "a", {"display_name": None})
    assert cleared.status_code == 200 and cleared.json()["display_name"] is None
    assert name_of(scratch, people["a"]) == [(None,)]
    assert name_of(scratch, people["b"]) == [(None,)]  # nobody else's row moved


def test_length_bounds_count_after_trimming(scratch, login, people):
    longest = "é" * 80
    assert patch(login, "a", {"display_name": f"  {longest}  "}).json()["display_name"] == longest
    assert patch(login, "a", {"display_name": "x"}).json()["display_name"] == "x"
    for value in ("", "   ", "\t\n", "y" * 81, "a\x00b"):
        assert_envelope(patch(login, "a", {"display_name": value}), 422, "validation_failed")
    assert name_of(scratch, people["a"]) == [("x",)]


@pytest.mark.parametrize("body", [
    {}, {"display_name": "Ann", "email": "x@example.test"}, {"display_name": "Ann", "user_id": "x"},
    {"display_name": 5}, {"display_name": True}, {"display_name": ["Ann"]}, {"display_name": {"v": "Ann"}},
    ["Ann"], "Ann", None])
def test_extra_fields_missing_fields_and_wrong_types_are_422(scratch, login, people, body):
    assert_envelope(patch(login, "a", body), 422, "validation_failed")
    assert name_of(scratch, people["a"]) == [(None,)]


def test_a_body_that_is_not_json_is_422(scratch, login, people):
    assert_envelope(patch(login, "a", content=b"{display_name: Ann}"), 422, "validation_failed")


def test_without_credentials_is_401(scratch, login, people):
    assert_envelope(patch(login, "a", {"display_name": "Ann"}, headers={}), 401, "unauthorized")
    assert_envelope(patch(login, "a", {"display_name": "Ann"}, headers={"Authorization": "Bearer a.b.c"}), 401,
                    "unauthorized")
    assert name_of(scratch, people["a"]) == [(None,)]


def test_the_user_is_the_caller_whatever_the_body_or_headers_say(scratch, login, people):
    async def steps(client, runtime, engine):
        return await client.patch(f"/v1/me?user_id={people['b']}", json={"display_name": "Ann"},
                                  headers={**auth("user-a"), "X-Workspace-Id": people["wb"]})
    assert run(login, steps).status_code == 200
    assert (name_of(scratch, people["a"]), name_of(scratch, people["b"])) == ([("Ann",)], [(None,)])


def test_an_account_being_deleted_is_401_and_keeps_its_name(scratch, login, people):
    assert patch(login, "b", {"display_name": "Bea"}).status_code == 200

    async def delete(client, runtime, engine):
        return await client.delete("/v1/me", headers=auth("user-b"))
    assert run(login, delete).status_code == 200
    assert_envelope(patch(login, "b", {"display_name": "Other"}), 401, "unauthorized")
    assert_envelope(patch(login, "b", {"display_name": None}), 401, "unauthorized")
    assert name_of(scratch, people["b"]) == [("Bea",)]



def test_an_account_that_stops_being_active_mid_request_is_401(scratch, login, people, monkeypatch):
    """The caller was admitted, then a deletion began before the update ran: no row may change, and the answer is 401,
    never 200 with the old name (review M4-2b, finding 1)."""
    import contextlib

    import api_v1.routes as routes
    assert patch(login, "b", {"display_name": "Bea"}).status_code == 200
    original = routes.tenant

    @contextlib.asynccontextmanager
    async def deletion_begins_first(request, caller):
        admin(scratch, "UPDATE carvis.users SET status = 'deleting', delete_after = now() + interval '30 days' "
                       f"WHERE id = '{people['b']}' RETURNING id")
        async with original(request, caller) as session:
            yield session

    monkeypatch.setattr(routes, "tenant", deletion_begins_first)
    assert_envelope(patch(login, "b", {"display_name": "Other"}), 401, "unauthorized")
    assert name_of(scratch, people["b"]) == [("Bea",)]

# --- the database: grant and policy ----------------------------------------------------------------------------------

def test_carvis_app_changes_only_its_own_active_row(scratch, login, people):
    """The second layer, without the route: a's context cannot reach b's row, nor its own once it is not active."""
    assert app(scratch, people, "a", SET_NAME.format(id=people["b"])) == []
    assert app(scratch, people, "a", SET_NAME.format(id=people["a"])) == [(uuid.UUID(people["a"]),)]
    assert (name_of(scratch, people["a"]), name_of(scratch, people["b"])) == ([("Mallory",)], [(None,)])
    # A row update that moves the name onto another ID is refused by the column grant (id is not updatable).
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app(scratch, people, "a", f"UPDATE carvis.users SET id = '{people['b']}' WHERE id = '{people['a']}'", fetch=False)
    _sql(scratch.db_admin, "UPDATE carvis.users SET status = 'deleting', delete_after = now() + interval '30 days' "
                           f"WHERE id = '{people['c']}'")
    assert app(scratch, people, "c", SET_NAME.format(id=people["c"])) == []
    assert name_of(scratch, people["c"]) == [(None,)]


def test_an_update_that_reads_nothing_still_reaches_only_the_own_row(scratch, login, people):
    """Without WHERE or RETURNING PostgreSQL applies no SELECT policy, so only users_self_update stands between a's context
    and every other row (the mutation check of M4-2b: drop its user condition and this fails)."""
    app(scratch, people, "a", "UPDATE carvis.users SET display_name = 'Blind'", fetch=False)
    named = "SELECT id::text FROM carvis.users WHERE display_name = 'Blind' ORDER BY 1"
    assert admin(scratch, named) == [(people["a"],)]
    _sql(scratch.db_admin, "UPDATE carvis.users SET status = 'deleting', delete_after = now() + interval '30 days' "
                           f"WHERE id = '{people['c']}'")
    app(scratch, people, "c", "UPDATE carvis.users SET display_name = 'Blind'", fetch=False)
    assert admin(scratch, named) == [(people["a"],)]


@pytest.mark.parametrize("column", ["email", "status", "auth_subject", "auth_issuer", "created_at"])
def test_carvis_app_may_update_no_other_column(scratch, login, people, column):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app(scratch, people, "a", f"UPDATE carvis.users SET {column} = {column} WHERE id = '{people['a']}'", fetch=False)


@pytest.mark.parametrize("role", ["carvis_worker", "carvis_provisioner", "carvis_resolver"])
def test_other_runtime_roles_may_not_update_the_name(scratch, login, people, role):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app(scratch, people, "a", SET_NAME.format(id=people["a"]), role=role)


# --- migration 0020 and the catalog ----------------------------------------------------------------------------------

def test_round_trip_and_catalog(scratch, previous):
    """0019 → 0020 → 0019 → 0020 as a login that is not a superuser: one new policy and one new column grant each way."""
    before, code = schema(scratch.db_admin), bodies(scratch)
    ok(run_alembic(previous, "upgrade", HEAD))
    after = schema(scratch.db_admin)
    assert violations(scratch.db_admin) == [] and bodies(scratch) == code
    assert {(r[0], r[1]) for r in after["policies"] if r not in before["policies"]} == set(PROFILE_POLICIES)
    changed = {(r[0], r[1]) for r in after["columns"] if r not in before["columns"]}
    assert changed == {("users", "display_name"), ("users", "updated_at")}
    assert admin(scratch, "SELECT attname, attacl::text FROM pg_attribute WHERE attrelid = 'carvis.users'::regclass "
                          "AND attname IN ('display_name', 'updated_at') ORDER BY 1") == [
        ("display_name", "{carvis_account=r/carvis_owner,carvis_maintenance=w/carvis_owner,carvis_app=w/carvis_owner}"),
        ("updated_at", "{carvis_account=w/carvis_owner,carvis_maintenance=rw/carvis_owner,carvis_app=w/carvis_owner}")]
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and violations(scratch.db_admin) == []
    ok(run_alembic(previous, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after


def test_round_trip_as_a_superuser(scratch):
    ok(run_alembic(scratch.db_admin, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    ok(run_alembic(scratch.db_admin, "downgrade", PREVIOUS))
    assert violations(scratch.db_admin) == []


def test_names_survive_both_ways(scratch, previous, login, people):
    _sql(scratch.db_admin, f"UPDATE carvis.users SET display_name = 'Kept' WHERE id = '{people['a']}'")
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert name_of(scratch, people["a"]) == [("Kept",)]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # before 0020 the app may not write it
        app(scratch, people, "a", SET_NAME.format(id=people["a"]))
    ok(run_alembic(previous, "upgrade", HEAD))
    assert name_of(scratch, people["a"]) == [("Kept",)]


def test_a_forced_failure_changes_nothing(scratch, previous):
    before = schema(scratch.db_admin)
    result = run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT="grant")
    assert result.returncode != 0 and "forced failure at grant" in result.stderr
    assert schema(scratch.db_admin) == before
    ok(run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="production", CARVIS_TEST_FAIL_AT="grant"))
    after = schema(scratch.db_admin)
    result = run_alembic(previous, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT="downgrade_grant")
    assert result.returncode != 0 and "forced failure at downgrade_grant" in result.stderr
    assert schema(scratch.db_admin) == after and violations(scratch.db_admin) == []


def test_the_upgrade_adopts_nothing(scratch, previous):
    for setup, undo, message in (
            ("GRANT UPDATE (display_name) ON carvis.users TO carvis_app",
             "REVOKE UPDATE (display_name) ON carvis.users FROM carvis_app", "table_privileges:carvis_app:users"),
            ("CREATE POLICY users_self_update ON carvis.users FOR UPDATE TO carvis_app USING (true)",
             "DROP POLICY users_self_update ON carvis.users", "unexpected_policy:users:users_self_update")):
        _sql(scratch.db_admin, setup)
        before = schema(scratch.db_admin)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0 and message in result.stderr, result.stderr[-600:]
        assert schema(scratch.db_admin) == before
        _sql(scratch.db_admin, undo)
    ok(run_alembic(previous, "upgrade", HEAD))


def test_every_drift_is_reported(scratch, head):
    on_users = ["table_privileges:carvis_app:users"]
    policy = ["policy:users:users_self_update"]
    me = "(NULLIF(current_setting('app.user_id', true), '')::uuid)"
    drifts(scratch, [
        ([], []),
        (["GRANT UPDATE (email) ON carvis.users TO carvis_app"], on_users),
        (["GRANT UPDATE (status) ON carvis.users TO carvis_app"], on_users),
        (["GRANT UPDATE ON carvis.users TO carvis_app"], on_users),
        (["REVOKE UPDATE (updated_at) ON carvis.users FROM carvis_app"], on_users),
        (["REVOKE UPDATE (display_name, updated_at) ON carvis.users FROM carvis_app"], on_users),
        (["GRANT UPDATE (display_name) ON carvis.users TO carvis_worker"], ["table_privileges:carvis_worker:users"]),
        (["DROP POLICY users_self_update ON carvis.users"], ["policy_missing:users:users_self_update"]),
        ([f"ALTER POLICY users_self_update ON carvis.users USING (status = 'active') WITH CHECK (id = {me})"], policy),
        ([f"ALTER POLICY users_self_update ON carvis.users USING (id = {me}) WITH CHECK (id = {me})"], policy),
        ([f"ALTER POLICY users_self_update ON carvis.users WITH CHECK (true)"], policy),
        (["ALTER POLICY users_self_update ON carvis.users TO carvis_app, carvis_worker"], policy),
        (["CREATE POLICY extra ON carvis.users FOR UPDATE TO carvis_app USING (true)"],
         ["unexpected_policy:users:extra"]),
    ])


def test_before_0020_the_profile_rules_are_unexpected(scratch, previous):
    drifts(scratch, [
        ([], []),
        (["GRANT UPDATE (display_name, updated_at) ON carvis.users TO carvis_app"], ["table_privileges:carvis_app:users"]),
    ])
