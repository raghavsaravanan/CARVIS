# ci-shard: db-12
"""M4-8a on real PostgreSQL: migration 0021 (work orders, events, observations; ADR-0012) at database level.

Statements run as ``carvis_app`` (or ``carvis_maintenance``) with a user's context, as the API sets it, and commit. Two
shops and personal workspaces: shop 1 has an owner ``o``, an admin ``a`` and the technicians ``t`` and ``u``; shop 2 has an
owner ``x`` and a technician ``y``. Each test names the row of ADR-0012's role table, or the guarantee, that it checks.
Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import uuid

import psycopg
import pytest

from db.catalog import WORK_POLICIES
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import ensure, violations
from tests.test_b4_migration import admin, login  # noqa: F401
from tests.test_b5a_migration import bodies
from tests.test_b6_migration import schema
from tests.test_b6b_migration import drifts

HEAD = "0021_work_orders"
PREVIOUS = "0020_profile_name"
WHO = "oatuxy"
PURGE_0019 = "f483d4844b7fcd304175c47f00e8e222025324fdc592d7bcf2ca8dd7ce79e58a"


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def previous(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    return migrator


@pytest.fixture
def shops(scratch, login):
    """Users o, a, t, u (shop 1: owner, admin, member, member) and x, y (shop 2: owner, member), each with a personal
    workspace, and a vehicle in each shop and in t's personal workspace."""
    out = {who: str(ensure(login, f"user-{who}")[1][0]) for who in WHO}
    for who in WHO:
        out["p" + who] = str(admin(scratch, f"SELECT id FROM carvis.workspaces WHERE personal_owner_user_id = '{out[who]}'")[0][0])
    out["s1"], out["s2"] = str(uuid.uuid4()), str(uuid.uuid4())
    _sql(scratch.db_admin, "BEGIN",
         f"INSERT INTO carvis.workspaces (id, kind, name) VALUES ('{out['s1']}', 'shop', 'One'), ('{out['s2']}', 'shop', 'Two')",
         f"INSERT INTO carvis.memberships VALUES ('{out['s1']}', '{out['o']}', 'owner'), ('{out['s1']}', '{out['a']}', 'admin'), "
         f"('{out['s1']}', '{out['t']}', 'member'), ('{out['s1']}', '{out['u']}', 'member'), "
         f"('{out['s2']}', '{out['x']}', 'owner'), ('{out['s2']}', '{out['y']}', 'member')", "COMMIT")
    out["v1"] = vehicle(scratch, out, "o", out["s1"])
    out["v1b"] = vehicle(scratch, out, "o", out["s1"])
    out["v2"] = vehicle(scratch, out, "x", out["s2"])
    out["vp"] = vehicle(scratch, out, "t", out["pt"])
    return out


# --- helpers ---------------------------------------------------------------------------------------------------------

def settings(scratch, user: str, workspaces: list[str] | None = None) -> dict[str, str]:
    """The context the API sets: the user and the workspaces of its memberships."""
    if workspaces is None:
        workspaces = [str(r[0]) for r in admin(scratch, f"SELECT workspace_id FROM carvis.memberships WHERE user_id = '{user}'")]
    return {"app.user_id": user, "app.workspace_ids": "{" + ",".join(workspaces) + "}"}


def run(scratch, p, who, *statements, role="carvis_app", workspaces=None, rows=False):
    """One committed transaction as ``role`` with ``who``'s context: the last statement's rows, or its first value."""
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute(f"SET LOCAL ROLE {role}")
        for name, value in settings(scratch, p[who], workspaces).items():
            conn.execute("SELECT set_config(%s, %s, true)", (name, value))
        cursor = None
        for statement in statements:
            cursor = conn.execute(statement)
        found = cursor.fetchall() if cursor is not None and cursor.description else []
    if rows:
        return found
    return str(found[0][0]) if found and found[0][0] is not None else (found[0][0] if found else None)


def refused(fn, sqlstate: str, constraint: str | None = None):
    with pytest.raises(psycopg.Error) as info:
        fn()
    assert info.value.sqlstate == sqlstate, info.value
    if constraint is not None:
        assert info.value.diag.constraint_name == constraint, info.value
    return info.value


def vehicle(scratch, p, who, workspace) -> str:
    return run(scratch, p, who, "INSERT INTO carvis.vehicles (workspace_id, year, make, model) VALUES "
                                f"('{workspace}', 2019, 'Ford', 'F-150') RETURNING id")


def snapshot(scratch, p, who, vehicle_id, version=1) -> str:
    return run(scratch, p, who, "INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) "
                                f"VALUES ('{vehicle_id}', {version}) RETURNING id")


def job(scratch, p, who, assignee=None, workspace=None, vehicle_id=None, created_by=None) -> str:
    assignee_sql = f"'{p[assignee]}'" if assignee else "NULL"
    return run(scratch, p, who, "INSERT INTO carvis.work_orders (workspace_id, vehicle_id, title, assignee_user_id, "
                                f"created_by) VALUES ('{workspace or p['s1']}', '{vehicle_id or p['v1']}', 'Brakes', "
                                f"{assignee_sql}, '{p[created_by or who]}') RETURNING id")


def row(scratch, job_id: str) -> dict:
    with psycopg.connect(scratch.db_admin) as conn:
        cursor = conn.execute(f"SELECT * FROM carvis.work_orders WHERE id = '{job_id}'")
        return dict(zip([d.name for d in cursor.description], cursor.fetchone()))


def update(scratch, p, who, job_id, assignments, rows=False):
    return run(scratch, p, who, f"UPDATE carvis.work_orders SET {assignments} WHERE id = '{job_id}' RETURNING id",
               rows=rows)


def start(scratch, p, who, job_id, snapshot_id):
    return update(scratch, p, who, job_id, f"status = 'in_progress', vehicle_snapshot_id = '{snapshot_id}'")


def started(scratch, p, who="t", vehicle_id=None) -> str:
    """A job of ``who`` (created by the owner), in progress."""
    job_id = job(scratch, p, "o", assignee=who, vehicle_id=vehicle_id)
    assert start(scratch, p, who, job_id, snapshot(scratch, p, who, vehicle_id or p["v1"])) == job_id
    return job_id


def observe(scratch, p, who, job_id, text="Pads worn", author=None):
    return run(scratch, p, who, "INSERT INTO carvis.observations (workspace_id, work_order_id, author_user_id, text) "
                                f"VALUES ('{row(scratch, job_id)['workspace_id']}', '{job_id}', '{p[author or who]}', "
                                f"{'NULL' if text is None else repr(text)}) RETURNING id")


def visible(scratch, p, who, table="work_orders", workspaces=None) -> set[str]:
    return {str(r[0]) for r in run(scratch, p, who, f"SELECT id FROM carvis.{table}", workspaces=workspaces, rows=True)}


def due(scratch, user, hours=2.0):
    _sql(scratch.db_admin, f"UPDATE carvis.users SET status = 'deleting', delete_after = now() - interval '{hours} hours' "
                           f"WHERE id = '{user}'")


# --- migration 0021 and the catalog ----------------------------------------------------------------------------------

def test_round_trip_and_catalog(scratch, previous):
    """0020 → 0021 → 0020 → 0021 as a login that is not a superuser: catalog clean each way, the same schema each way,
    only purge_account's body changes among the older functions, and the downgrade restores 0019's."""
    before, code = schema(scratch.db_admin), bodies(scratch)
    ok(run_alembic(previous, "upgrade", HEAD))
    after = schema(scratch.db_admin)
    assert violations(scratch.db_admin) == []
    assert {k for k in bodies(scratch) if k not in code} == {
        "carvis.work_orders_guard()", "carvis.work_orders_assignee()", "carvis.observations_acknowledge()",
        "carvis.work_order_events_immutable()"}
    assert {k for k in code if bodies(scratch)[k] != code[k]} == {"carvis.purge_account(uuid)"}
    assert {(t, n) for t, n, *_ in after["policies"] if (t, n) not in {(r[0], r[1]) for r in before["policies"]}} == set(
        WORK_POLICIES)
    assert admin(scratch, "SELECT p.proacl::text, pg_get_userbyid(p.proowner), p.prosecdef FROM pg_proc p "
                          "WHERE p.oid = 'carvis.work_orders_assignee()'::regprocedure") == [
        ("{carvis_account=X/carvis_account}", "carvis_account", True)]
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and bodies(scratch) == code and violations(scratch.db_admin) == []
    ok(run_alembic(previous, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after and violations(scratch.db_admin) == []


def test_round_trip_as_a_superuser(scratch):
    ok(run_alembic(scratch.db_admin, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    ok(run_alembic(scratch.db_admin, "downgrade", PREVIOUS))
    assert violations(scratch.db_admin) == []


def test_the_downgrade_refuses_while_a_work_order_exists(scratch, shops, head):
    job(scratch, shops, "o")
    result = run_alembic(head, "downgrade", PREVIOUS)
    assert result.returncode != 0 and "Work orders or their Idempotency-Key rows exist" in result.stderr
    assert admin(scratch, "SELECT version_num FROM carvis_migrations.alembic_version") == [(HEAD,)]


def test_a_forced_failure_changes_nothing(scratch, previous):
    before = schema(scratch.db_admin)
    for step in ("policies", "purge"):
        result = run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == before
    ok(run_alembic(previous, "upgrade", HEAD))
    after = schema(scratch.db_admin)
    result = run_alembic(previous, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT="downgrade_tables")
    assert result.returncode != 0 and schema(scratch.db_admin) == after and violations(scratch.db_admin) == []


def test_the_upgrade_adopts_nothing(scratch, previous):
    for setup, undo in (("CREATE TABLE carvis.observations (id int)", "DROP TABLE carvis.observations"),
                        ("ALTER TABLE carvis.idempotency_keys DROP CONSTRAINT idempotency_keys_operation; "
                         "ALTER TABLE carvis.idempotency_keys ADD CONSTRAINT idempotency_keys_operation CHECK (operation IN "
                         "('create_vehicle', 'confirm_vehicle', 'create_feedback', 'create_conversation', "
                         "'create_work_order'))", None)):
        _sql(scratch.db_admin, setup)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0, result.stdout
        assert admin(scratch, "SELECT version_num FROM carvis_migrations.alembic_version") == [(PREVIOUS,)]
        if undo:
            _sql(scratch.db_admin, undo)


def test_every_drift_is_reported(scratch, head):
    me = "(NULLIF(current_setting('app.user_id', true), '')::uuid)"
    drifts(scratch, [
        ([], []),
        (["GRANT UPDATE (title) ON carvis.work_orders TO carvis_app"], ["table_privileges:carvis_app:work_orders"]),
        (["GRANT UPDATE (reference) ON carvis.work_orders TO carvis_app"], ["table_privileges:carvis_app:work_orders"]),
        (["GRANT INSERT (status) ON carvis.work_orders TO carvis_app"], ["table_privileges:carvis_app:work_orders"]),
        (["GRANT UPDATE (completed_by) ON carvis.work_orders TO carvis_app"], ["table_privileges:carvis_app:work_orders"]),
        (["GRANT DELETE ON carvis.work_orders TO carvis_app"], ["table_privileges:carvis_app:work_orders"]),
        (["GRANT UPDATE (text) ON carvis.observations TO carvis_app"], ["table_privileges:carvis_app:observations"]),
        (["GRANT SELECT ON carvis.work_order_events TO carvis_app"], ["table_privileges:carvis_app:work_order_events"]),
        (["GRANT UPDATE (kind) ON carvis.work_order_events TO carvis_app"],
         ["table_privileges:carvis_app:work_order_events"]),
        (["GRANT SELECT ON carvis.work_orders TO carvis_worker"], ["table_privileges:carvis_worker:work_orders"]),
        (["GRANT SELECT (completion_summary) ON carvis.work_orders TO carvis_maintenance"],
         ["table_privileges:carvis_maintenance:work_orders"]),
        (["GRANT SELECT (text) ON carvis.observations TO carvis_maintenance"],
         ["table_privileges:carvis_maintenance:observations"]),
        (["DROP POLICY work_orders_read ON carvis.work_orders"], ["policy_missing:work_orders:work_orders_read"]),
        ([f"ALTER POLICY work_orders_read ON carvis.work_orders USING (assignee_user_id = {me})"],
         ["policy:work_orders:work_orders_read"]),
        ([f"ALTER POLICY work_orders_assignee_update ON carvis.work_orders WITH CHECK (assignee_user_id = {me})"],
         ["policy:work_orders:work_orders_assignee_update"]),
        (["ALTER POLICY observations_account_purge_clear ON carvis.observations WITH CHECK (true)"],
         ["policy:observations:observations_account_purge_clear"]),
        (["CREATE POLICY extra ON carvis.work_orders FOR SELECT TO carvis_app USING (true)"],
         ["unexpected_policy:work_orders:extra"]),
        (["ALTER TABLE carvis.work_orders DISABLE TRIGGER work_orders_guard"], ["work_trigger:work_orders:work_orders_guard"]),
        (["DROP TRIGGER work_order_events_immutable ON carvis.work_order_events"],
         ["work_trigger_missing:work_order_events:work_order_events_immutable"]),
        (["CREATE TRIGGER extra BEFORE INSERT ON carvis.observations FOR EACH ROW EXECUTE FUNCTION "
          "carvis.observations_acknowledge()"], ["unexpected_trigger:observations:extra"]),
        (["ALTER TABLE carvis.work_orders DROP CONSTRAINT work_orders_shape"], ["work_table:work_orders"]),
        (["ALTER TABLE carvis.observations DROP CONSTRAINT observations_work_order_fk"], ["work_table:observations"]),
        (["ALTER TABLE carvis.work_orders NO FORCE ROW LEVEL SECURITY"], ["rls_not_forced:work_orders"]),
        (["CREATE OR REPLACE FUNCTION carvis.observations_acknowledge() RETURNS trigger LANGUAGE plpgsql "
          "SET search_path = pg_catalog, pg_temp AS $$ BEGIN RETURN NEW; END $$"],
         ["work_function:carvis.observations_acknowledge()"]),
        (["GRANT EXECUTE ON FUNCTION carvis.work_orders_assignee() TO carvis_app"],
         ["definer_acl:carvis.work_orders_assignee()"]),
        (["ALTER FUNCTION carvis.work_orders_assignee() SECURITY INVOKER"],
         ["definer_not_definer:carvis.work_orders_assignee()", "work_function:carvis.work_orders_assignee()"]),
    ])


def test_before_0021_nothing_of_it_is_expected(scratch, previous):
    drifts(scratch, [
        ([], []),
        (["CREATE FUNCTION carvis.work_orders_guard() RETURNS trigger LANGUAGE plpgsql "
          "SET search_path = pg_catalog, pg_temp AS $$ BEGIN RETURN NEW; END $$",
          "REVOKE ALL ON FUNCTION carvis.work_orders_guard() FROM PUBLIC"],
         ["work_function_unexpected:carvis.work_orders_guard()"]),
    ])


# --- the role table, row by row (ADR-0012, "Who may do what") --------------------------------------------------------

def test_read_a_technician_reads_only_its_assigned_jobs_a_manager_all_of_its_shop(scratch, shops):
    p = shops
    mine, other, nobody = job(scratch, p, "o", "t"), job(scratch, p, "o", "u"), job(scratch, p, "a")
    theirs = job(scratch, p, "x", "y", workspace=p["s2"], vehicle_id=p["v2"])
    assert visible(scratch, p, "t") == {mine}
    assert visible(scratch, p, "u") == {other}
    assert visible(scratch, p, "o") == visible(scratch, p, "a") == {mine, other, nobody}
    assert visible(scratch, p, "x") == {theirs} and visible(scratch, p, "y") == {theirs}
    # The tenant clause: a context without the shop shows nothing, even the caller's own assignment.
    assert visible(scratch, p, "t", workspaces=[p["pt"]]) == set()
    assert visible(scratch, p, "o", workspaces=[p["po"]]) == set()


def test_create_a_technician_only_for_itself_a_manager_for_anyone(scratch, shops):
    p = shops
    assert job(scratch, p, "t", "t")  # a confirmed draft of its own
    for assignee in ("u", None):
        refused(lambda: job(scratch, p, "t", assignee), "42501")
        # Without RETURNING the read policy is not applied: the insert policy alone refuses.
        refused(lambda: run(scratch, p, "t", "INSERT INTO carvis.work_orders (workspace_id, vehicle_id, title, "
                                             f"assignee_user_id, created_by) VALUES ('{p['s1']}', '{p['v1']}', 'x', "
                                             f"{repr(p[assignee]) if assignee else 'NULL'}, '{p['t']}')"), "42501")
    refused(lambda: job(scratch, p, "t", "t", created_by="o"), "42501")
    refused(lambda: job(scratch, p, "o", "t", created_by="t"), "42501")  # a manager inserts only as itself
    for assignee in ("t", "u", "a", None):
        assert job(scratch, p, "o", assignee) and job(scratch, p, "a", assignee)
    # Another shop: the caller is not its member, so not an assignee there either (the trigger runs first); and a
    # member whose context lacks the shop is refused by the tenant clause.
    refused(lambda: job(scratch, p, "t", "t", workspace=p["s2"], vehicle_id=p["v2"]), "23514", "work_orders_assignee_active")
    refused(lambda: job(scratch, p, "o", None, workspace=p["s2"], vehicle_id=p["v2"]), "42501")
    refused(lambda: run(scratch, p, "y", "INSERT INTO carvis.work_orders (workspace_id, vehicle_id, title, assignee_user_id, "
                                         f"created_by) VALUES ('{p['s2']}', '{p['v2']}', 'x', '{p['y']}', '{p['y']}')",
                        workspaces=[p["py"]]), "42501")
    # status, the times, completed_by and version are not the caller's to give.
    for column, value in (("status", "'scheduled'"), ("started_at", "now()"), ("completed_by", f"'{p['t']}'"),
                          ("version", "1"), ("id", f"'{uuid.uuid4()}'")):
        refused(lambda: run(scratch, p, "t", f"INSERT INTO carvis.work_orders (workspace_id, vehicle_id, title, "
                                             f"assignee_user_id, created_by, {column}) VALUES ('{p['s1']}', '{p['v1']}', "
                                             f"'x', '{p['t']}', '{p['t']}', {value})"), "42501")


def test_a_work_order_never_references_a_personal_workspace_or_another_vehicle(scratch, shops):
    p = shops
    refused(lambda: job(scratch, p, "t", "t", workspace=p["pt"], vehicle_id=p["vp"]), "23514", "work_orders_shop_only")
    # Not even the superuser, for whom no row policy applies.
    refused(lambda: _sql(scratch.db_admin, "INSERT INTO carvis.work_orders (workspace_id, vehicle_id, title, created_by) "
                                           f"VALUES ('{p['pt']}', '{p['vp']}', 'x', '{p['t']}')"),
            "23514", "work_orders_shop_only")
    # Another shop's vehicle, or a personal vehicle, in shop 1: the composite key.
    for other in (p["v2"], p["vp"]):
        refused(lambda: job(scratch, p, "o", "t", vehicle_id=other), "23503", "work_orders_vehicle_fk")
    # Another vehicle's snapshot, and another shop's.
    job_id = job(scratch, p, "o", "t")
    refused(lambda: start(scratch, p, "t", job_id, snapshot(scratch, p, "t", p["v1b"])), "23514",
            "work_orders_snapshot_vehicle")
    refused(lambda: start(scratch, p, "t", job_id, snapshot(scratch, p, "y", p["v2"])), "23514",
            "work_orders_snapshot_vehicle")
    refused(lambda: _sql(scratch.db_admin, f"UPDATE carvis.work_orders SET status = 'in_progress', vehicle_snapshot_id = "
                                           f"'{snapshot(scratch, p, 'x', p['v2'])}' WHERE id = '{job_id}'"),
            "23514", "work_orders_snapshot_vehicle")
    assert row(scratch, job_id)["status"] == "scheduled"


def test_an_archived_vehicle_takes_no_job_and_no_start(scratch, shops):
    p = shops
    job_id = job(scratch, p, "o", "t")
    snap = snapshot(scratch, p, "t", p["v1"])
    run(scratch, p, "o", f"UPDATE carvis.vehicles SET archived_at = now() WHERE id = '{p['v1']}' RETURNING id")
    refused(lambda: job(scratch, p, "o", "t"), "55000", "work_orders_vehicle_active")
    refused(lambda: start(scratch, p, "t", job_id, snap), "55000", "work_orders_vehicle_active")


def test_start_refuses_a_stale_snapshot(scratch, shops):
    p = shops
    job_id = job(scratch, p, "o", "t")
    old = snapshot(scratch, p, "t", p["v1"])
    run(scratch, p, "o", f"UPDATE carvis.vehicles SET model = 'F-250' WHERE id = '{p['v1']}' RETURNING id")
    refused(lambda: start(scratch, p, "t", job_id, old), "55000", "work_orders_snapshot_current")
    assert start(scratch, p, "t", job_id, snapshot(scratch, p, "t", p["v1"], version=2)) == job_id
    r = row(scratch, job_id)
    assert (r["status"], r["started_at"] is not None, r["version"]) == ("in_progress", True, 2)


def test_assign_and_cancel_are_a_managers_and_the_technician_keeps_its_assignment(scratch, shops):
    p = shops
    job_id = job(scratch, p, "o", "t")
    # The technician cannot move it away, drop it, or take an unassigned one.
    refused(lambda: update(scratch, p, "t", job_id, f"assignee_user_id = '{p['u']}'"), "42501")
    refused(lambda: update(scratch, p, "t", job_id, "assignee_user_id = NULL"), "42501")
    loose = job(scratch, p, "o")
    assert update(scratch, p, "t", loose, f"assignee_user_id = '{p['t']}'") is None  # not visible: no row
    # Column grants: nobody changes the title, the reference or the creator; nor the derived columns.
    for column in ("title = 'x'", "reference = 'RO-1'", f"created_by = '{p['t']}'", "version = 9",
                   f"completed_by = '{p['t']}'", "started_at = now()", f"workspace_id = '{p['s2']}'"):
        refused(lambda: update(scratch, p, "t", job_id, column), "42501")
        refused(lambda: update(scratch, p, "o", job_id, column), "42501")
    # A manager assigns, unassigns and cancels; another shop's owner reaches nothing.
    assert update(scratch, p, "a", job_id, f"assignee_user_id = '{p['u']}'") == job_id
    assert update(scratch, p, "o", job_id, "assignee_user_id = NULL") == job_id
    assert update(scratch, p, "x", job_id, "status = 'cancelled'") is None
    assert update(scratch, p, "o", job_id, "status = 'cancelled'") == job_id
    assert row(scratch, job_id)["version"] == 4


def test_a_technician_cancels_only_its_own_draft_while_scheduled(scratch, shops):
    p = shops
    draft = job(scratch, p, "t", "t")
    assert update(scratch, p, "t", draft, "status = 'cancelled'") == draft
    given = job(scratch, p, "o", "t")
    refused(lambda: update(scratch, p, "t", given, "status = 'cancelled'"), "42501")
    begun = job(scratch, p, "t", "t")
    start(scratch, p, "t", begun, snapshot(scratch, p, "t", p["v1"]))
    refused(lambda: update(scratch, p, "t", begun, "status = 'cancelled'"), "42501")
    # Reassigned by a manager to u, t's draft is u's to work on, not to cancel.
    other = job(scratch, p, "t", "t")
    update(scratch, p, "o", other, f"assignee_user_id = '{p['u']}'")
    refused(lambda: update(scratch, p, "u", other, "status = 'cancelled'"), "42501")


def test_the_assignee_is_an_active_member_of_the_shop(scratch, shops):
    p = shops
    job_id = job(scratch, p, "o", "t")
    for outsider in ("y", "x"):  # members of shop 2
        refused(lambda: update(scratch, p, "o", job_id, f"assignee_user_id = '{p[outsider]}'"), "23514",
                "work_orders_assignee_active")
        refused(lambda: job(scratch, p, "o", outsider), "23514", "work_orders_assignee_active")
    refused(lambda: update(scratch, p, "o", job_id, f"assignee_user_id = '{uuid.uuid4()}'"), "23514",
            "work_orders_assignee_active")
    _sql(scratch.db_admin, f"UPDATE carvis.users SET status = 'deleting', delete_after = now() + interval '30 days' "
                           f"WHERE id = '{p['u']}'")
    refused(lambda: update(scratch, p, "o", job_id, f"assignee_user_id = '{p['u']}'"), "23514",
            "work_orders_assignee_active")
    # A job already assigned to a deleting member stays assigned, and other changes go through.
    stays = job(scratch, p, "o", "t")
    _sql(scratch.db_admin, f"UPDATE carvis.users SET status = 'deleting', delete_after = now() + interval '30 days' "
                           f"WHERE id = '{p['t']}'")
    assert update(scratch, p, "o", stays, "status = 'cancelled'") == stays
    assert row(scratch, stays)["assignee_user_id"] == uuid.UUID(p["t"])


def test_status_follows_the_state_machine_and_version_counts_every_change(scratch, shops):
    p = shops
    job_id = job(scratch, p, "o", "t")
    refused(lambda: update(scratch, p, "o", job_id, "status = 'completed'"), "55000", "work_orders_transition")
    start(scratch, p, "t", job_id, snapshot(scratch, p, "t", p["v1"]))
    refused(lambda: update(scratch, p, "t", job_id, "status = 'scheduled'"), "55000", "work_orders_transition")
    # The snapshot is the start's alone.
    refused(lambda: update(scratch, p, "t", job_id, f"vehicle_snapshot_id = '{snapshot(scratch, p, 't', p['v1'])}'"),
            "55000", "work_orders_snapshot_fixed")
    assert update(scratch, p, "t", job_id, "status = 'completed', completion_summary = 'Pads replaced'") == job_id
    r = row(scratch, job_id)
    assert (r["status"], r["completed_by"], r["completion_summary"], r["version"]) == (
        "completed", uuid.UUID(p["t"]), "Pads replaced", 3)
    refused(lambda: update(scratch, p, "o", job_id, "completion_summary = 'Rewritten'"), "55000",
            "work_orders_summary_fixed")
    refused(lambda: update(scratch, p, "o", job_id, "status = 'cancelled'"), "55000", "work_orders_transition")
    # Reopen clears the completion; a manager completes it again, as itself.
    assert update(scratch, p, "o", job_id, "status = 'in_progress'") == job_id
    r = row(scratch, job_id)
    assert (r["completed_by"], r["completed_at"], r["completion_summary"], r["version"]) == (None, None, None, 4)
    assert update(scratch, p, "o", job_id, "status = 'completed'") == job_id
    assert row(scratch, job_id)["completed_by"] == uuid.UUID(p["o"])
    cancelled = job(scratch, p, "o", "t")
    update(scratch, p, "o", cancelled, "status = 'cancelled'")
    for after in ("scheduled", "in_progress", "completed"):  # cancelled is final
        refused(lambda: update(scratch, p, "o", cancelled, f"status = '{after}'"), "55000", "work_orders_transition")


# --- observations and events -----------------------------------------------------------------------------------------

def test_observations_are_sent_by_the_assignee_of_an_in_progress_job(scratch, shops):
    p = shops
    job_id = started(scratch, p, "t")
    assert observe(scratch, p, "t", job_id)
    for who in ("o", "a", "u", "x"):  # a manager on another's job, another technician, another shop
        refused(lambda: observe(scratch, p, who, job_id), "42501")
    refused(lambda: observe(scratch, p, "t", job_id, author="u"), "42501")
    refused(lambda: observe(scratch, p, "t", job_id, text=None), "42501")
    refused(lambda: run(scratch, p, "t", "INSERT INTO carvis.observations (workspace_id, work_order_id, author_user_id, "
                                         f"text, acknowledged_by) VALUES ('{p['s1']}', '{job_id}', '{p['t']}', 'x', "
                                         f"'{p['t']}')"), "42501")
    scheduled = job(scratch, p, "o", "t")
    refused(lambda: observe(scratch, p, "t", scheduled), "42501")
    # A manager on its own in-progress job.
    own = started(scratch, p, "o")
    assert observe(scratch, p, "o", own)
    # Done: no more observations.
    update(scratch, p, "t", job_id, "status = 'completed'")
    refused(lambda: observe(scratch, p, "t", job_id), "42501")


def test_observations_are_read_with_their_job_and_acknowledged_by_a_manager_once(scratch, shops):
    p = shops
    job_id = started(scratch, p, "t")
    note = observe(scratch, p, "t", job_id)
    assert visible(scratch, p, "t", "observations") == visible(scratch, p, "o", "observations") == {note}
    assert visible(scratch, p, "u", "observations") == visible(scratch, p, "x", "observations") == set()
    ack = f"UPDATE carvis.observations SET acknowledged_by = '{{by}}' WHERE id = '{note}' RETURNING acknowledged_at"
    assert run(scratch, p, "t", ack.format(by=p["t"])) is None  # visible, but not a manager: no row to change
    assert run(scratch, p, "x", ack.format(by=p["x"])) is None
    refused(lambda: run(scratch, p, "a", ack.format(by=p["o"])), "42501")  # only as itself
    refused(lambda: run(scratch, p, "a", f"UPDATE carvis.observations SET text = 'x' WHERE id = '{note}'"), "42501")
    refused(lambda: run(scratch, p, "a", f"UPDATE carvis.observations SET text = 'x', acknowledged_by = '{p['a']}' "
                                         f"WHERE id = '{note}'"), "42501")  # not with the acknowledgment either
    assert run(scratch, p, "a", ack.format(by=p["a"])) is not None  # the trigger sets the time
    assert run(scratch, p, "o", ack.format(by=p["o"])) is None  # once
    assert admin(scratch, f"SELECT acknowledged_by::text FROM carvis.observations WHERE id = '{note}'") == [(p["a"],)]


def test_events_are_append_only_free_text_free_and_the_callers_own(scratch, shops):
    p = shops
    job_id = job(scratch, p, "o", "t")
    insert = ("INSERT INTO carvis.work_order_events (workspace_id, work_order_id, kind, actor_user_id) "
              f"VALUES ('{p['s1']}', '{job_id}', 'created', '{{actor}}')")
    run(scratch, p, "o", insert.format(actor=p["o"]))
    run(scratch, p, "t", insert.format(actor=p["t"]))
    refused(lambda: run(scratch, p, "t", insert.format(actor=p["o"])), "42501")
    refused(lambda: run(scratch, p, "u", insert.format(actor=p["u"])), "42501")  # a job it cannot read
    refused(lambda: run(scratch, p, "o", "SELECT * FROM carvis.work_order_events"), "42501")
    refused(lambda: run(scratch, p, "o", f"INSERT INTO carvis.work_order_events (workspace_id, work_order_id, kind, "
                                         f"actor_user_id, at) VALUES ('{p['s1']}', '{job_id}', 'created', '{p['o']}', "
                                         "now())"), "42501")
    refused(lambda: run(scratch, p, "o", insert.format(actor=p["o"]).replace("'created'", "'observation_sent'")),
            "23514", "work_order_events_observation_shape")
    for statement in ("UPDATE carvis.work_order_events SET kind = 'started'", "DELETE FROM carvis.work_order_events",
                      "TRUNCATE carvis.work_order_events"):
        refused(lambda: _sql(scratch.db_admin, statement), "55000", "work_order_events_immutable")
    assert {c[0] for c in admin(scratch, "SELECT attname FROM pg_attribute WHERE attrelid = 'carvis.work_order_events'"
                                         "::regclass AND attnum > 0")} == {
        "id", "workspace_id", "work_order_id", "kind", "actor_user_id", "at", "observation_id"}


def test_an_events_observation_belongs_to_its_work_order(scratch, shops):
    p = shops
    one, two = started(scratch, p, "t"), started(scratch, p, "t")
    note = observe(scratch, p, "t", one)
    refused(lambda: run(scratch, p, "t", "INSERT INTO carvis.work_order_events (workspace_id, work_order_id, kind, "
                                         f"actor_user_id, observation_id) VALUES ('{p['s1']}', '{two}', "
                                         f"'observation_sent', '{p['t']}', '{note}')"),
            "23503", "work_order_events_observation_fk")


def test_other_runtime_roles_reach_nothing(scratch, shops):
    p = shops
    job(scratch, p, "o", "t")
    for role in ("carvis_worker", "carvis_resolver", "carvis_loader", "carvis_provisioner", "carvis_account"):
        for table in ("work_orders", "observations", "work_order_events"):
            refused(lambda: run(scratch, p, "o", f"SELECT 1 FROM carvis.{table}", role=role), "42501")


# --- the purge (ADR-0012, "Retention and deletion") ------------------------------------------------------------------

def test_the_purge_removes_text_and_assignments_and_keeps_rows_and_events(scratch, shops):
    p = shops
    done = started(scratch, p, "t")
    note = observe(scratch, p, "t", done, "Rotor scored")
    update(scratch, p, "t", done, "status = 'completed', completion_summary = 'Rotor replaced'")
    open_job = started(scratch, p, "t")
    kept_note = observe(scratch, p, "u", started(scratch, p, "u"), "Kept")
    by_manager = started(scratch, p, "o")
    update(scratch, p, "o", by_manager, "status = 'completed', completion_summary = 'Manager text'")
    run(scratch, p, "t", "INSERT INTO carvis.work_order_events (workspace_id, work_order_id, kind, actor_user_id) "
                         f"VALUES ('{p['s1']}', '{done}', 'completed', '{p['t']}')")
    due(scratch, p["t"])
    assert run(scratch, p, "o", f"SELECT carvis.purge_account('{p['t']}')") == "True"
    assert admin(scratch, f"SELECT text FROM carvis.observations WHERE id = '{note}'") == [(None,)]
    assert admin(scratch, f"SELECT text FROM carvis.observations WHERE id = '{kept_note}'") == [("Kept",)]
    r = row(scratch, done)
    assert (r["completion_summary"], r["completed_by"], r["assignee_user_id"], r["title"], r["status"]) == (
        None, uuid.UUID(p["t"]), None, "Brakes", "completed")
    assert row(scratch, open_job)["assignee_user_id"] is None
    assert row(scratch, by_manager)["completion_summary"] == "Manager text"
    assert admin(scratch, f"SELECT count(*) FROM carvis.work_order_events WHERE actor_user_id = '{p['t']}'") == [(1,)]
    assert admin(scratch, f"SELECT status, email FROM carvis.users WHERE id = '{p['t']}'") == [("deleted", None)]


def test_the_purges_policies_admit_only_due_rows_and_only_removal(scratch, shops):
    """As ``carvis_maintenance`` directly, without the function's own filters."""
    p = shops
    note_t, note_u = observe(scratch, p, "t", started(scratch, p, "t")), observe(scratch, p, "u", started(scratch, p, "u"))
    done_t, done_u = started(scratch, p, "t"), started(scratch, p, "u")
    update(scratch, p, "t", done_t, "status = 'completed', completion_summary = 'T'")
    update(scratch, p, "u", done_u, "status = 'completed', completion_summary = 'U'")
    handed = started(scratch, p, "t")  # completed by t, with its summary, then assigned to u
    update(scratch, p, "t", handed, "status = 'completed', completion_summary = 'S'")
    update(scratch, p, "o", handed, f"assignee_user_id = '{p['u']}'")
    due(scratch, p["t"])
    maintenance = {"role": "carvis_maintenance"}
    # It sees only the due user's rows (and, of work orders, unassigned ones), by their key columns.
    assert run(scratch, p, "o", "SELECT author_user_id FROM carvis.observations", rows=True, **maintenance) == [
        (uuid.UUID(p["t"]),)]
    assert sorted(str(r[1]) for r in run(scratch, p, "o", "SELECT completed_by, assignee_user_id FROM carvis.work_orders",
                                         rows=True, **maintenance)) == sorted([p["t"], p["t"], p["u"]])
    # Readable through its due completer, but its assignment moves to nobody else.
    refused(lambda: run(scratch, p, "o", f"UPDATE carvis.work_orders SET assignee_user_id = '{p['o']}' "
                                         f"WHERE id = '{handed}'", **maintenance), "42501")
    assert row(scratch, handed)["assignee_user_id"] == uuid.UUID(p["u"])
    refused(lambda: run(scratch, p, "o", "UPDATE carvis.observations SET text = 'x'", **maintenance), "42501")
    run(scratch, p, "o", "UPDATE carvis.observations SET text = NULL", **maintenance)
    assert admin(scratch, "SELECT id::text FROM carvis.observations WHERE text IS NULL") == [(note_t,)]
    assert admin(scratch, f"SELECT text FROM carvis.observations WHERE id = '{note_u}'") == [("Pads worn",)]
    run(scratch, p, "o", "UPDATE carvis.work_orders SET completion_summary = NULL", **maintenance)
    assert (row(scratch, done_t)["completion_summary"], row(scratch, done_u)["completion_summary"]) == (None, "U")
    run(scratch, p, "o", "UPDATE carvis.work_orders SET assignee_user_id = NULL", **maintenance)
    assigned = {str(r[0]) for r in admin(scratch, "SELECT assignee_user_id FROM carvis.work_orders "
                                                  "WHERE assignee_user_id IS NOT NULL")}
    assert assigned == {p["u"]}
    refused(lambda: run(scratch, p, "o", f"UPDATE carvis.work_orders SET assignee_user_id = '{p['u']}' "
                                         f"WHERE id = '{done_t}'", **maintenance), "42501")
    refused(lambda: run(scratch, p, "o", "SELECT completion_summary FROM carvis.work_orders", **maintenance), "42501")
    refused(lambda: run(scratch, p, "o", "SELECT text FROM carvis.observations", **maintenance), "42501")
    # Not yet due (the date is within the hour): nothing.
    _sql(scratch.db_admin, "UPDATE carvis.users SET status = 'deleting', delete_after = now() - interval '10 minutes' "
                           f"WHERE id = '{p['u']}'")
    run(scratch, p, "o", "UPDATE carvis.observations SET text = NULL", **maintenance)
    assert admin(scratch, f"SELECT text FROM carvis.observations WHERE id = '{note_u}'") == [("Pads worn",)]
