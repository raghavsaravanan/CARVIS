# ci-shard: db-3
"""M4-8b on real PostgreSQL: migration 0022 (shop creation, demonstration shops, invitations; ADR-0012) at database level.

Statements run as ``carvis_app`` (or ``carvis_loader``, ``carvis_maintenance``) with a user's context, as the API sets
it, and commit. The people of ``test_m4_8a_work_orders.py`` (shop 1: owner o, admin a, technicians t and u; shop 2: owner
x, technician y), plus n, who is in no shop, and f, the owner of a fixture shop that the superuser seeds as the loader
would. Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import hashlib
import secrets
import threading
import time
import uuid

import psycopg
import pytest

from db.catalog import SHOP_POLICIES
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import ensure, violations
from tests.test_b4_migration import admin, login  # noqa: F401
from tests.test_b5a_migration import bodies
from tests.test_b6_migration import schema
from tests.test_b6b_migration import drifts
from tests.test_m4_8a_work_orders import refused, run, shops as _shops, vehicle  # noqa: F401

HEAD = "0022_shops_invitations"
PREVIOUS = "0021_work_orders"


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def previous(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    return migrator


@pytest.fixture
def people(scratch, login, head, _shops):
    """The M4-8a people, n (no shop) and f with a fixture shop ``fx`` (synthetic, not a demonstration)."""
    p = dict(_shops)
    for who in "nf":
        p[who] = str(ensure(login, f"user-{who}")[1][0])
        p["p" + who] = str(admin(scratch, f"SELECT id FROM carvis.workspaces WHERE personal_owner_user_id = '{p[who]}'")[0][0])
    p["fx"] = str(uuid.uuid4())
    _sql(scratch.db_admin, "BEGIN",
         f"INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES ('{p['fx']}', 'shop', 'Fixture', true)",
         f"INSERT INTO carvis.memberships VALUES ('{p['fx']}', '{p['f']}', 'owner')", "COMMIT")
    return p


# --- helpers ---------------------------------------------------------------------------------------------------------

def create_shop(scratch, p, who, simulated=True, name="Demo") -> str:
    return run(scratch, p, who, f"SELECT carvis.create_shop('{name}', {str(simulated).lower()})")


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def invite(scratch, p, who, workspace, token=None, created_by=None) -> tuple[str, str]:
    """An invitation created as ``who`` (with ``created_by``); returns (id, token)."""
    token = token or secrets.token_urlsafe(32)
    invitation = run(scratch, p, who, "INSERT INTO carvis.invitations (workspace_id, token_hash, created_by) VALUES "
                                      f"('{workspace}', '{token_hash(token)}', '{p[created_by or who]}') RETURNING id")
    return invitation, token


def accept(scratch, p, who, token) -> str:
    return run(scratch, p, who, f"SELECT carvis.accept_invitation('{token}')")


def members(scratch, workspace) -> dict[str, str]:
    return {str(u): r for u, r in admin(scratch, f"SELECT user_id, role FROM carvis.memberships WHERE workspace_id = '{workspace}'")}


def workspaces_of(scratch, user) -> set[str]:
    return {str(r[0]) for r in admin(scratch, f"SELECT workspace_id FROM carvis.memberships WHERE user_id = '{user}'")}


def sqlstate_of(fn) -> tuple[str, str | None]:
    with pytest.raises(psycopg.Error) as info:
        fn()
    return info.value.sqlstate, info.value.diag.message_primary


def concurrently(scratch, *jobs, lock_sql: str):
    """Run each ``(who, p, statement)`` in its own thread while ``lock_sql`` holds a lock that they all wait for; release
    it once all are waiting. Returns each thread's value or its SQLSTATE and message."""
    results: list = [None] * len(jobs)
    holder = psycopg.connect(scratch.db_admin)
    holder.execute(lock_sql)

    def work(index, p, who, statement):
        try:
            results[index] = ("ok", run(scratch, p, who, statement))
        except psycopg.Error as error:
            results[index] = (error.sqlstate, error.diag.message_primary)

    threads = [threading.Thread(target=work, args=(i, p, who, statement)) for i, (p, who, statement) in enumerate(jobs)]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + 20
    while admin(scratch, "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                         "AND datname = current_database()")[0][0] < len(jobs):
        assert time.monotonic() < deadline, "the transactions never waited for the lock"
        time.sleep(0.05)
    holder.rollback()
    holder.close()
    for thread in threads:
        thread.join(30)
    return results


# --- migration 0022 and the catalog ----------------------------------------------------------------------------------

def test_round_trip_and_catalog(scratch, previous):
    """0021 → 0022 → 0021 → 0022 as a login that is not a superuser: catalog clean each way, the same schema each way;
    only workspaces_synthetic_immutable changes among the older functions; the two definers are carvis_account's,
    executable by carvis_app only."""
    before, code = schema(scratch.db_admin), bodies(scratch)
    ok(run_alembic(previous, "upgrade", HEAD))
    after = schema(scratch.db_admin)
    assert violations(scratch.db_admin) == []
    assert {k for k in bodies(scratch) if k not in code} == {
        "carvis.invitations_guard()", "carvis.create_shop(text,boolean)", "carvis.accept_invitation(text)"}
    assert {k for k in code if bodies(scratch)[k] != code[k]} == {"carvis.workspaces_synthetic_immutable()"}
    new = {(t, n) for t, n, *_ in after["policies"] if (t, n) not in {(r[0], r[1]) for r in before["policies"]}}
    assert new == {key for key in SHOP_POLICIES if "loader" not in key[1]}
    for signature in ("carvis.create_shop(text,boolean)", "carvis.accept_invitation(text)"):
        assert admin(scratch, "SELECT p.proacl::text, pg_get_userbyid(p.proowner), p.prosecdef, p.proconfig::text "
                              f"FROM pg_proc p WHERE p.oid = '{signature}'::regprocedure") == [
            ("{carvis_account=X/carvis_account,carvis_app=X/carvis_account}", "carvis_account", True,
             '{"search_path=pg_catalog, pg_temp"}')]
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and bodies(scratch) == code and violations(scratch.db_admin) == []
    ok(run_alembic(previous, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after and violations(scratch.db_admin) == []


def test_round_trip_as_a_superuser(scratch):
    ok(run_alembic(scratch.db_admin, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    ok(run_alembic(scratch.db_admin, "downgrade", PREVIOUS))
    assert violations(scratch.db_admin) == []


def test_the_downgrade_refuses_while_an_invitation_or_a_demonstration_shop_exists(scratch, people):
    p = people
    shop = create_shop(scratch, p, "n")
    for undo in (None, f"DELETE FROM carvis.memberships WHERE workspace_id = '{shop}'; "
                       f"DELETE FROM carvis.workspaces WHERE id = '{shop}'"):
        if undo:  # the demonstration shop alone, then the invitation alone
            invite(scratch, p, "o", p["s1"])
            _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica", undo, "COMMIT")
        result = run_alembic(scratch.db_admin, "downgrade", PREVIOUS)
        assert result.returncode != 0 and "Invitations, demonstration shops" in result.stderr
        assert admin(scratch, "SELECT version_num FROM carvis_migrations.alembic_version") == [(HEAD,)]


def test_a_forced_failure_changes_nothing(scratch, previous):
    before = schema(scratch.db_admin)
    for step in ("column", "policies", "functions"):
        result = run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == before
    ok(run_alembic(previous, "upgrade", HEAD))
    after = schema(scratch.db_admin)
    result = run_alembic(previous, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT="downgrade_table")
    assert result.returncode != 0 and schema(scratch.db_admin) == after and violations(scratch.db_admin) == []


def test_the_upgrade_adopts_nothing(scratch, previous):
    for setup, undo in (("CREATE TABLE carvis.invitations (id int)", "DROP TABLE carvis.invitations"),
                        ("ALTER TABLE carvis.workspaces ADD COLUMN demonstration boolean",
                         "ALTER TABLE carvis.workspaces DROP COLUMN demonstration")):
        _sql(scratch.db_admin, setup)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0, result.stdout
        assert admin(scratch, "SELECT version_num FROM carvis_migrations.alembic_version") == [(PREVIOUS,)]
        _sql(scratch.db_admin, undo)


def test_every_drift_is_reported(scratch, head):
    """The catalog check covers the new functions, grants, policies, trigger, table and marker."""
    drifts(scratch, [
        ([], []),
        (["GRANT SELECT (token_hash) ON carvis.invitations TO carvis_app"], ["table_privileges:carvis_app:invitations"]),
        (["GRANT UPDATE (accepted_by) ON carvis.invitations TO carvis_app"], ["table_privileges:carvis_app:invitations"]),
        (["GRANT INSERT (expires_at) ON carvis.invitations TO carvis_app"], ["table_privileges:carvis_app:invitations"]),
        (["GRANT DELETE ON carvis.invitations TO carvis_app"], ["table_privileges:carvis_app:invitations"]),
        (["GRANT UPDATE (revoked_at) ON carvis.invitations TO carvis_account"],
         ["table_privileges:carvis_account:invitations"]),
        (["GRANT INSERT (personal_owner_user_id) ON carvis.workspaces TO carvis_account"],
         ["table_privileges:carvis_account:workspaces"]),
        (["GRANT SELECT ON carvis.invitations TO carvis_worker"], ["table_privileges:carvis_worker:invitations"]),
        (["GRANT INSERT (demonstration) ON carvis.workspaces TO carvis_loader"],
         ["table_privileges:carvis_loader:workspaces"]),
        (["DROP POLICY invitations_manager_read ON carvis.invitations"],
         ["policy_missing:invitations:invitations_manager_read"]),
        (["ALTER POLICY invitations_account_read ON carvis.invitations USING (true)"],
         ["policy:invitations:invitations_account_read"]),
        (["ALTER POLICY memberships_account_join ON carvis.memberships WITH CHECK (true)"],
         ["policy:memberships:memberships_account_join"]),
        (["ALTER POLICY workspaces_loader_read ON carvis.workspaces USING (synthetic AND kind = 'shop')"],
         ["policy:workspaces:workspaces_loader_read"]),
        (["ALTER POLICY brain_scopes_loader_insert ON carvis.brain_scopes WITH CHECK (synthetic AND kind = 'workspace')"],
         ["policy:brain_scopes:brain_scopes_loader_insert"]),
        (["CREATE POLICY extra ON carvis.invitations FOR SELECT TO carvis_app USING (true)"],
         ["unexpected_policy:invitations:extra"]),
        (["ALTER TABLE carvis.invitations DISABLE TRIGGER invitations_guard"],
         ["shop_trigger:invitations:invitations_guard"]),
        (["DROP TRIGGER invitations_guard ON carvis.invitations"],
         ["shop_trigger_missing:invitations:invitations_guard"]),
        (["ALTER TABLE carvis.invitations DROP CONSTRAINT invitations_lifetime"], ["shop_table:invitations"]),
        (["ALTER TABLE carvis.invitations NO FORCE ROW LEVEL SECURITY"], ["rls_not_forced:invitations"]),
        (["ALTER TABLE carvis.workspaces DROP CONSTRAINT workspaces_demonstration_synthetic"],
         ["shop_constraint:workspaces_demonstration_synthetic"]),
        (["CREATE OR REPLACE FUNCTION carvis.invitations_guard() RETURNS trigger LANGUAGE plpgsql "
          "SET search_path = pg_catalog, pg_temp AS $$ BEGIN RETURN NEW; END $$"],
         ["shop_function:carvis.invitations_guard()"]),
        (["CREATE OR REPLACE FUNCTION carvis.workspaces_synthetic_immutable() RETURNS trigger LANGUAGE plpgsql "
          "SET search_path = pg_catalog, pg_temp AS $$ BEGIN RETURN NEW; END $$"],
         ["brain_function:carvis.workspaces_synthetic_immutable()"]),
        (["GRANT EXECUTE ON FUNCTION carvis.accept_invitation(text) TO carvis_worker"],
         ["definer_acl:carvis.accept_invitation(pg_catalog.text)"]),
        (["ALTER FUNCTION carvis.create_shop(text, boolean) SECURITY INVOKER"],
         ["definer_not_definer:carvis.create_shop(pg_catalog.text,pg_catalog.bool)",
          "shop_function:carvis.create_shop(pg_catalog.text,pg_catalog.bool)"]),
        (["ALTER FUNCTION carvis.create_shop(text, boolean) RESET search_path"],
         ["definer_search_path:carvis.create_shop(pg_catalog.text,pg_catalog.bool)",
          "shop_function:carvis.create_shop(pg_catalog.text,pg_catalog.bool)"]),
        (["REVOKE EXECUTE ON FUNCTION carvis.uuid_v7() FROM carvis_account"], ["routine_acl:carvis.uuid_v7()"]),
        (["ALTER TABLE carvis.idempotency_keys DROP CONSTRAINT idempotency_keys_operation",
          "ALTER TABLE carvis.idempotency_keys ADD CONSTRAINT idempotency_keys_operation CHECK (operation IN "
          "('create_vehicle', 'confirm_vehicle', 'create_feedback', 'create_conversation', 'create_work_order', "
          "'create_observation'))"], ["operation_check:idempotency_keys_operation"]),
    ])


def test_before_0022_nothing_of_it_is_expected(scratch, previous):
    drifts(scratch, [
        ([], []),
        (["CREATE FUNCTION carvis.invitations_guard() RETURNS trigger LANGUAGE plpgsql "
          "SET search_path = pg_catalog, pg_temp AS $$ BEGIN RETURN NEW; END $$",
          "REVOKE ALL ON FUNCTION carvis.invitations_guard() FROM PUBLIC"],
         ["shop_function_unexpected:carvis.invitations_guard()"]),
    ])


# --- create_shop -----------------------------------------------------------------------------------------------------

def test_create_shop_commits_with_the_caller_as_owner_and_no_brain_scope(scratch, people):
    """On PostgreSQL 17 with the deferred shop_owner_presence: a real shop and a demonstration shop, each with the caller
    as its only member and owner; a demonstration shop is synthetic, and neither has a Brain scope."""
    p = people
    assert admin(scratch, "SELECT current_setting('server_version_num')::int / 10000")[0][0] >= 17
    real, demo = create_shop(scratch, p, "n", simulated=False, name="Real"), create_shop(scratch, p, "n")
    assert members(scratch, real) == members(scratch, demo) == {p["n"]: "owner"}
    assert admin(scratch, f"SELECT id::text, kind, synthetic, demonstration FROM carvis.workspaces "
                          f"WHERE id IN ('{real}', '{demo}') ORDER BY name") == [
        (demo, "shop", True, True), (real, "shop", False, False)]
    assert admin(scratch, f"SELECT count(*) FROM carvis.brain_scopes WHERE workspace_id IN ('{real}', '{demo}')") == [(0,)]
    # The caller is a technician elsewhere: still allowed (any active user).
    assert create_shop(scratch, p, "t")


def test_create_shop_refuses_without_a_user_or_an_active_account(scratch, people):
    p = people
    assert sqlstate_of(lambda: run(scratch, p, "n", "SELECT set_config('app.user_id', '', true)",
                                   "SELECT carvis.create_shop('X', true)")) == ("42501", "no user in the context")
    _sql(scratch.db_admin, f"UPDATE carvis.users SET status = 'deleting', delete_after = now() + interval '1 day' "
                           f"WHERE id = '{p['n']}'")
    assert sqlstate_of(lambda: create_shop(scratch, p, "n")) == ("42501", "the account is not active")
    for name in ("NULL", "'  '"):
        assert sqlstate_of(lambda: run(scratch, p, "o", f"SELECT carvis.create_shop({name}, true)"))[0] == "22023"


def test_three_owned_demonstration_shops_at_most(scratch, people):
    p = people
    for _ in range(3):
        create_shop(scratch, p, "n")
    assert sqlstate_of(lambda: create_shop(scratch, p, "n")) == ("CV005", "demonstration_limit")
    assert create_shop(scratch, p, "n", simulated=False)  # real shops are not counted, nor limited here
    assert create_shop(scratch, p, "o")  # another user's limit is its own


def test_a_member_of_a_demonstration_shop_is_not_its_owner_for_the_limit(scratch, people):
    p = people
    for _ in range(3):
        _, token = invite(scratch, p, "o", create_shop(scratch, p, "o"))
        accept(scratch, p, "n", token)
    assert create_shop(scratch, p, "n")


def test_the_limit_holds_under_concurrent_creates(scratch, people):
    """Four creates at once, all waiting on the caller's account lock: exactly three commit."""
    p = people
    key = f"hashtextextended('carvis.account:' || '{p['n']}', 0)"
    results = concurrently(scratch, *[(p, "n", "SELECT carvis.create_shop('Demo', true)")] * 4,
                           lock_sql=f"SELECT pg_advisory_xact_lock({key})")
    assert sorted(r[0] for r in results) == ["CV005", "ok", "ok", "ok"], results
    assert admin(scratch, "SELECT count(*) FROM carvis.memberships m JOIN carvis.workspaces w ON w.id = m.workspace_id "
                          f"WHERE m.user_id = '{p['n']}' AND w.demonstration") == [(3,)]


def test_the_marker_is_set_only_by_create_shop_and_never_changes(scratch, people):
    p = people
    demo = create_shop(scratch, p, "n")
    for assignment in ("demonstration = false", "synthetic = false"):
        with pytest.raises(psycopg.Error) as info:
            _sql(scratch.db_admin, f"UPDATE carvis.workspaces SET {assignment} WHERE id = '{demo}'")
        assert info.value.sqlstate == "55000" and info.value.diag.constraint_name == "workspaces_synthetic_immutable"
    with pytest.raises(psycopg.Error) as info:
        _sql(scratch.db_admin, f"UPDATE carvis.workspaces SET demonstration = true WHERE id = '{p['fx']}'")
    assert info.value.diag.constraint_name == "workspaces_synthetic_immutable"
    with pytest.raises(psycopg.Error) as info:
        _sql(scratch.db_admin, "INSERT INTO carvis.workspaces (kind, name, demonstration) VALUES ('shop', 'X', true)")
    assert info.value.diag.constraint_name == "workspaces_demonstration_synthetic"
    # No runtime role inserts a workspace with the marker but through create_shop.
    for role, who in (("carvis_app", "n"), ("carvis_loader", "f")):
        assert sqlstate_of(lambda: run(scratch, p, who, "INSERT INTO carvis.workspaces (kind, name, synthetic, "
                                                         "demonstration) VALUES ('shop', 'X', true, true)", role=role))[0] \
            == "42501"


def test_carvis_account_inserts_only_a_new_shops_owner(scratch, people):
    """The definer owner's INSERT policies, without the function: a shop must be in the context and real or a
    demonstration shop; an owner only into a shop without members, the caller only."""
    p = people
    shop = str(uuid.uuid4())
    ctx = [p["pn"], shop]
    insert = f"INSERT INTO carvis.workspaces (id, kind, name, synthetic, demonstration) VALUES ('{shop}', 'shop', 'X', "
    for values in ("true, false)", "false, true)"):
        assert sqlstate_of(lambda: run(scratch, p, "n", insert + values, role="carvis_account", workspaces=ctx))[0] \
            == "42501"
    assert sqlstate_of(lambda: run(scratch, p, "n", insert + "false, false)", role="carvis_account",
                                   workspaces=[p["pn"]]))[0] == "42501"
    # An owner of a shop that has members already, or another user, is refused.
    for user, workspace in ((p["n"], p["s1"]), (p["o"], shop)):
        assert sqlstate_of(lambda: run(scratch, p, "n", "INSERT INTO carvis.memberships (workspace_id, user_id, role) "
                                                        f"VALUES ('{workspace}', '{user}', 'owner')",
                                       role="carvis_account", workspaces=[p["pn"], workspace]))[0] == "42501"
    # An owner into a shop outside the context, whose members the policy then cannot see.
    assert sqlstate_of(lambda: run(scratch, p, "n", "INSERT INTO carvis.memberships (workspace_id, user_id, role) "
                                                    f"VALUES ('{p['s1']}', '{p['n']}', 'owner')",
                                   role="carvis_account", workspaces=[p["pn"]]))[0] == "42501"
    # A member without an accepted invitation.
    assert sqlstate_of(lambda: run(scratch, p, "n", "INSERT INTO carvis.memberships (workspace_id, user_id, role) "
                                                    f"VALUES ('{p['s1']}', '{p['n']}', 'member')",
                                   role="carvis_account", workspaces=[p["pn"], p["s1"]]))[0] == "42501"


# --- invitations: who may do what ------------------------------------------------------------------------------------

def test_a_manager_invites_a_technician_or_another_shop_cannot(scratch, people):
    p = people
    for who in "oa":
        assert invite(scratch, p, who, p["s1"])[0]
    assert sqlstate_of(lambda: invite(scratch, p, "t", p["s1"]))[0] == "42501"
    # Without RETURNING (which the read policy alone would refuse), the insert policy itself refuses a technician.
    assert sqlstate_of(lambda: run(scratch, p, "t", "INSERT INTO carvis.invitations (workspace_id, token_hash, created_by) "
                                                    f"VALUES ('{p['s1']}', '{token_hash('t')}', '{p['t']}')"))[0] == "42501"
    assert sqlstate_of(lambda: invite(scratch, p, "x", p["s1"]))[0] == "42501"
    assert sqlstate_of(lambda: invite(scratch, p, "o", p["s1"], created_by="a"))[0] == "42501"
    # Read: managers of the shop only.
    assert len(run(scratch, p, "o", "SELECT id FROM carvis.invitations", rows=True)) == 2
    assert run(scratch, p, "t", "SELECT id FROM carvis.invitations", rows=True) == []
    assert run(scratch, p, "x", "SELECT id FROM carvis.invitations", rows=True) == []
    assert run(scratch, p, "o", "SELECT id FROM carvis.invitations", workspaces=[p["po"]], rows=True) == []


def test_the_personal_workspace_and_fixture_shops_refuse_invitations(scratch, people):
    p = people
    with pytest.raises(psycopg.Error) as info:
        invite(scratch, p, "n", p["pn"])
    assert info.value.diag.constraint_name == "invitations_shop_only"
    with pytest.raises(psycopg.Error) as info:
        invite(scratch, p, "f", p["fx"])
    assert info.value.diag.constraint_name == "invitations_not_fixture"
    assert invite(scratch, p, "n", create_shop(scratch, p, "n"))[0]  # a demonstration shop takes them


def test_the_token_hash_is_stored_never_the_token_and_the_app_cannot_read_it(scratch, people):
    p = people
    invitation, token = invite(scratch, p, "o", p["s1"])
    stored = admin(scratch, f"SELECT token_hash, role, expires_at - created_at FROM carvis.invitations WHERE id = '{invitation}'")
    assert stored[0][0] == token_hash(token) and stored[0][1] == "member" and str(stored[0][2]) == "7 days, 0:00:00"
    assert sqlstate_of(lambda: run(scratch, p, "o", "SELECT token_hash FROM carvis.invitations"))[0] == "42501"
    assert sqlstate_of(lambda: run(scratch, p, "o", "SELECT * FROM carvis.invitations"))[0] == "42501"
    with pytest.raises(psycopg.Error) as info:
        run(scratch, p, "o", "INSERT INTO carvis.invitations (workspace_id, token_hash, created_by) "
                             f"VALUES ('{p['s1']}', '{token}', '{p['o']}')")
    assert info.value.diag.constraint_name == "invitations_token_hash_value"
    assert sqlstate_of(lambda: run(scratch, p, "o", "INSERT INTO carvis.invitations (workspace_id, token_hash, "
                                                    f"created_by, role) VALUES ('{p['s1']}', '{token_hash('x')}', "
                                                    f"'{p['o']}', 'owner')"))[0] == "42501"


def test_revoke_is_a_managers_once_and_its_time_is_the_servers(scratch, people):
    p = people
    invitation, _ = invite(scratch, p, "o", p["s1"])
    revoke = f"UPDATE carvis.invitations SET revoked_at = '2000-01-01' WHERE id = '{invitation}' RETURNING id"
    assert run(scratch, p, "t", revoke) is None and run(scratch, p, "x", revoke) is None
    # Without a WHERE or RETURNING no read policy applies: the revoke policy itself keeps a technician out.
    run(scratch, p, "t", "UPDATE carvis.invitations SET revoked_at = now()")
    assert admin(scratch, f"SELECT revoked_at FROM carvis.invitations WHERE id = '{invitation}'") == [(None,)]
    assert run(scratch, p, "a", revoke) == invitation
    assert admin(scratch, f"SELECT revoked_at > now() - interval '1 minute' FROM carvis.invitations "
                          f"WHERE id = '{invitation}'") == [(True,)]
    assert run(scratch, p, "o", revoke) is None  # once
    with pytest.raises(psycopg.Error) as info:  # under the policy too, the guard refuses a closed one
        _sql(scratch.db_admin, f"UPDATE carvis.invitations SET revoked_at = NULL WHERE id = '{invitation}'")
    assert info.value.diag.constraint_name == "invitations_closed"


# --- accept_invitation -----------------------------------------------------------------------------------------------

def test_a_demonstration_invitation_admits_only_to_its_own_shop(scratch, people):
    p = people
    demo = create_shop(scratch, p, "o")
    _, token = invite(scratch, p, "o", demo)
    assert accept(scratch, p, "n", token) == demo
    assert workspaces_of(scratch, p["n"]) == {p["pn"], demo}
    assert members(scratch, demo) == {p["o"]: "owner", p["n"]: "member"}
    # n reaches nothing of shop 1, whose owner made the demonstration shop.
    assert run(scratch, p, "n", f"SELECT id FROM carvis.workspaces WHERE id = '{p['s1']}'", rows=True) == []
    assert run(scratch, p, "n", f"SELECT id FROM carvis.vehicles WHERE workspace_id = '{p['s1']}'", rows=True) == []
    row = admin(scratch, f"SELECT accepted_by::text, accepted_at IS NOT NULL FROM carvis.invitations WHERE workspace_id = '{demo}'")
    assert row == [(p["n"], True)]


def test_no_simulated_record_reaches_a_real_workspace(scratch, people):
    """A demonstration shop holds only fictional vehicles, and its jobs cannot name a real shop's vehicle."""
    p = people
    demo = create_shop(scratch, p, "o")
    with pytest.raises(psycopg.Error) as info:
        vehicle(scratch, p, "o", demo)  # a Ford: a real make
    assert info.value.diag.constraint_name == "vehicles_synthetic_identity"
    fictional = run(scratch, p, "o", "INSERT INTO carvis.vehicles (workspace_id, year, make, model) VALUES "
                                     f"('{demo}', 2024, 'SimMotors', 'Sim One') RETURNING id")
    for workspace, car in ((demo, p["v1"]), (p["s1"], fictional)):
        with pytest.raises(psycopg.Error) as info:
            run(scratch, p, "o", "INSERT INTO carvis.work_orders (workspace_id, vehicle_id, title, created_by) VALUES "
                                 f"('{workspace}', '{car}', 'Brakes', '{p['o']}')")
        assert info.value.sqlstate in ("23503", "42501")
    # An invitation names one shop: its own; the membership it makes is in that shop.
    invite(scratch, p, "o", demo)
    assert sqlstate_of(lambda: run(scratch, p, "o", "UPDATE carvis.invitations SET workspace_id = "
                                                    f"'{p['s1']}' RETURNING id"))[0] == "42501"


def test_accept_refuses_unknown_revoked_used_expired_and_fixture_tokens(scratch, people):
    p = people
    assert sqlstate_of(lambda: accept(scratch, p, "n", secrets.token_urlsafe(32))) == ("CV003", "not_found")
    assert sqlstate_of(lambda: accept(scratch, p, "n", "")) == ("CV003", "not_found")
    revoked, revoked_token = invite(scratch, p, "o", p["s1"])
    run(scratch, p, "o", f"UPDATE carvis.invitations SET revoked_at = now() WHERE id = '{revoked}'")
    assert sqlstate_of(lambda: accept(scratch, p, "n", revoked_token)) == ("CV003", "revoked")
    _, used = invite(scratch, p, "o", p["s1"])
    accept(scratch, p, "y", used)
    assert sqlstate_of(lambda: accept(scratch, p, "n", used)) == ("CV003", "used")
    expired, expired_token = invite(scratch, p, "o", p["s1"])
    _sql(scratch.db_admin, f"UPDATE carvis.invitations SET created_at = now() - interval '169 hours', "
                           f"expires_at = now() - interval '1 hour' WHERE id = '{expired}'")
    assert sqlstate_of(lambda: accept(scratch, p, "n", expired_token)) == ("CV003", "expired")
    # A fixture shop's invitation cannot be created; planted past the guard, it is still refused.
    fixture_token = secrets.token_urlsafe(32)
    _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica",
         "INSERT INTO carvis.invitations (workspace_id, token_hash, created_by) "
         f"VALUES ('{p['fx']}', '{token_hash(fixture_token)}', '{p['f']}')", "COMMIT")
    assert sqlstate_of(lambda: accept(scratch, p, "n", fixture_token)) == ("CV003", "fixture_shop")
    assert workspaces_of(scratch, p["n"]) == {p["pn"]}


def test_accept_refuses_an_existing_member_and_needs_a_user(scratch, people):
    p = people
    _, token = invite(scratch, p, "o", p["s1"])
    for who in "oat":
        assert sqlstate_of(lambda: accept(scratch, p, who, token)) == ("CV004", "already_member")
    assert sqlstate_of(lambda: run(scratch, p, "n", "SELECT set_config('app.user_id', '', true)",
                                   f"SELECT carvis.accept_invitation('{token}')")) == ("42501", "no user in the context")
    assert admin(scratch, "SELECT count(*) FROM carvis.invitations WHERE accepted_by IS NOT NULL") == [(0,)]


def test_two_concurrent_accepts_of_one_token_admit_one_person(scratch, people):
    p = people
    invitation, token = invite(scratch, p, "o", p["s1"])
    results = concurrently(scratch, (p, "n", f"SELECT carvis.accept_invitation('{token}')"),
                           (p, "y", f"SELECT carvis.accept_invitation('{token}')"),
                           lock_sql=f"BEGIN; SELECT 1 FROM carvis.invitations WHERE id = '{invitation}' FOR UPDATE")
    assert sorted(r[0] for r in results) == ["CV003", "ok"] and ("CV003", "used") in results, results
    assert len([u for u, r in members(scratch, p["s1"]).items() if u in (p["n"], p["y"])]) == 1


def test_two_concurrent_accepts_of_two_tokens_by_one_person_admit_once(scratch, people):
    p = people
    tokens = [invite(scratch, p, "o", p["s1"])[1] for _ in range(2)]
    key = f"hashtextextended('carvis.account:' || '{p['n']}', 0)"
    results = concurrently(scratch, *[(p, "n", f"SELECT carvis.accept_invitation('{t}')") for t in tokens],
                           lock_sql=f"SELECT pg_advisory_xact_lock({key})")
    assert sorted(r[0] for r in results) == ["CV004", "ok"], results
    assert members(scratch, p["s1"])[p["n"]] == "member"


# --- the loader --------------------------------------------------------------------------------------------------------

def test_the_loader_can_no_longer_see_or_reach_a_demonstration_shop(scratch, people):
    p = people
    demo = create_shop(scratch, p, "n")
    seen = {str(r[0]) for r in run(scratch, p, "f", "SELECT id FROM carvis.workspaces", role="carvis_loader", rows=True)}
    assert p["fx"] in seen and demo not in seen
    assert run(scratch, p, "f", f"SELECT user_id FROM carvis.memberships WHERE workspace_id = '{demo}'",
               role="carvis_loader", rows=True) == []
    assert sqlstate_of(lambda: run(scratch, p, "f", "INSERT INTO carvis.memberships (workspace_id, user_id, role) "
                                                    f"VALUES ('{demo}', '{p['f']}', 'member')",
                                   role="carvis_loader"))[0] == "42501"
    for workspace in (demo, p["s1"]):
        assert sqlstate_of(lambda: run(scratch, p, "f", "INSERT INTO carvis.brain_scopes (id, kind, workspace_id, synthetic) "
                                                        f"VALUES ('{uuid.uuid4()}', 'workspace', '{workspace}', true)",
                                       role="carvis_loader"))[0] in ("42501", "23503")
    # A fixture shop still takes its members and its scope.
    run(scratch, p, "f", f"INSERT INTO carvis.memberships (workspace_id, user_id, role) VALUES ('{p['fx']}', '{p['n']}', "
                         "'member')", role="carvis_loader")
    run(scratch, p, "f", "INSERT INTO carvis.brain_scopes (id, kind, workspace_id, synthetic) VALUES "
                         f"('{uuid.uuid4()}', 'workspace', '{p['fx']}', true)", role="carvis_loader")
    assert admin(scratch, f"SELECT count(*) FROM carvis.brain_scopes WHERE workspace_id = '{p['fx']}'") == [(1,)]
    # A demonstration shop's scope, planted by the superuser, stays out of the loader's sight.
    _sql(scratch.db_admin, "INSERT INTO carvis.brain_scopes (kind, workspace_id, synthetic) "
                           f"VALUES ('workspace', '{demo}', true)")
    assert run(scratch, p, "f", f"SELECT id FROM carvis.brain_scopes WHERE workspace_id = '{demo}'",
               role="carvis_loader", rows=True) == []
    assert len(run(scratch, p, "f", "SELECT id FROM carvis.brain_scopes WHERE kind = 'global'",
                   role="carvis_loader", rows=True)) == 1


# --- account deletion and the purge ----------------------------------------------------------------------------------

def test_a_demonstration_shops_sole_owner_is_held_while_another_member_is_active(scratch, people):
    p = people
    demo = create_shop(scratch, p, "n")
    assert run(scratch, p, "n", "SELECT carvis.request_account_deletion() IS NOT NULL") == "True"
    run(scratch, p, "n", "SELECT carvis.restore_account()")
    _, token = invite(scratch, p, "n", demo)
    accept(scratch, p, "y", token)
    with pytest.raises(psycopg.Error) as info:
        run(scratch, p, "n", "SELECT carvis.request_account_deletion()")
    assert info.value.sqlstate == "CV001" and info.value.diag.message_detail == demo


def test_the_purge_keeps_invitations_pointing_to_the_emptied_row(scratch, people):
    """An invitation's creator and acceptor are pointers, as memberships are; a pending invitation of a shop left without
    an active owner admits nobody."""
    p = people
    demo = create_shop(scratch, p, "n")
    accepted, token = invite(scratch, p, "n", demo)
    accept(scratch, p, "y", token)
    pending, pending_token = invite(scratch, p, "n", demo)
    by_t, t_token = invite(scratch, p, "o", p["s1"])
    accept(scratch, p, "n", t_token)
    _sql(scratch.db_admin, f"UPDATE carvis.users SET status = 'deleting', delete_after = now() - interval '2 hours' "
                           f"WHERE id = '{p['n']}'")
    assert run(scratch, p, "o", f"SELECT carvis.purge_account('{p['n']}')") == "True"
    assert admin(scratch, f"SELECT id::text, created_by::text, accepted_by::text FROM carvis.invitations "
                          f"WHERE id IN ('{accepted}', '{pending}', '{by_t}') ORDER BY id") == sorted([
        (accepted, p["n"], p["y"]), (pending, p["n"], None), (by_t, p["o"], p["n"])])
    assert admin(scratch, f"SELECT status, email FROM carvis.users WHERE id = '{p['n']}'") == [("deleted", None)]
    assert admin(scratch, f"SELECT count(*) FROM carvis.workspaces WHERE id = '{demo}'") == [(1,)]  # the shop stays
    with pytest.raises(psycopg.Error) as info:
        accept(scratch, p, "u", pending_token)
    assert info.value.diag.constraint_name == "memberships_active_owner"


def test_carvis_account_reads_and_accepts_only_the_invitation_of_its_hash(scratch, people):
    """The definer owner's invitation policies and the guard, without the function: only the row whose hash is in
    ``app.invitation_hash``; accepted only by the caller; an expired one never."""
    p = people
    first, first_token = invite(scratch, p, "o", p["s1"])
    invite(scratch, p, "o", p["s1"])
    as_account = {"role": "carvis_account", "workspaces": [p["pn"], p["s1"]]}
    hash_of = f"SELECT set_config('app.invitation_hash', '{token_hash(first_token)}', true)"
    assert run(scratch, p, "n", hash_of, "SELECT id FROM carvis.invitations", rows=True, **as_account) == [
        (uuid.UUID(first),)]
    assert run(scratch, p, "n", "SELECT id FROM carvis.invitations", rows=True, **as_account) == []
    assert sqlstate_of(lambda: run(scratch, p, "n", hash_of, f"UPDATE carvis.invitations SET accepted_by = '{p['y']}'",
                                   **as_account))[0] == "42501"
    _sql(scratch.db_admin, f"UPDATE carvis.invitations SET created_at = now() - interval '169 hours', "
                           f"expires_at = now() - interval '1 hour' WHERE id = '{first}'")
    with pytest.raises(psycopg.Error) as info:
        run(scratch, p, "n", hash_of, f"UPDATE carvis.invitations SET accepted_by = '{p['n']}'", **as_account)
    assert info.value.diag.constraint_name == "invitations_expired"
