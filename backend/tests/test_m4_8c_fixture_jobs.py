# ci-shard: db-5
"""M4-8c on real PostgreSQL: migration 0023 (the loader's access to a fixture shop's job data), ``brain.entries jobs``
with ``brain/fixtures/simmotors-shop.jobs.json``, and ``GET /v1/workspaces/{id}/integrations``.

``prepared`` is one migrated database for the module: m (the manager of each fixture shop), t and y (its technicians),
o (owner of the real shop ``s1``, with a vehicle and a job), n (in no shop but the demonstration shop ``demo`` it owns),
the personal workspaces, and an operator's login that may become ``carvis_loader``. Each test that loads makes its own
fixture shop with ``workspace --new``, so loads do not meet. The migration round trip has its own database. Same server
requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import psycopg
import pytest

from brain.entries import fixture_id, main
from db.catalog import FIXTURE_GUARD, FIXTURE_POLICIES, FIXTURE_TRIGGERS
from tests.test_b1_migrations import _sql, admin_url, scratch, scratch_database  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, migrator, ok, run_alembic  # noqa: F401
from tests.test_b2a_runtime_login import runtime_login
from tests.test_b2b1_identity import ensure, violations
from tests.test_b2c_v1_api import assert_envelope
from tests.test_b2c_v1_postgres import RUNTIME, auth, run as run_app
from tests.test_b4_migration import admin
from tests.test_b5a_migration import bodies
from tests.test_b6_migration import schema
from tests.test_b7b_loader import OFF, URL, operator_login
from tests.test_m4_8a_work_orders import run

HEAD = "0023_fixture_jobs"
PREVIOUS = "0022_shops_invitations"
FIXTURE = Path(__file__).resolve().parents[1] / "brain" / "fixtures" / "simmotors-shop.jobs.json"
JOB_TABLES = ("vehicles", "vehicle_snapshots", "work_orders", "observations", "work_order_events")
LOADED = {"vehicles": 2, "vehicle_snapshots": 2, "work_orders": 6, "observations": 3, "work_order_events": 19}
WHO = "mtyon"
INTEGRATION_KEYS = {"id", "status", "simulated"}


# --- fixtures and helpers --------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def empty_database(admin_url):  # noqa: F811
    yield from scratch_database(admin_url)


@pytest.fixture(scope="module")
def prepared(empty_database):
    database = empty_database
    url = database.login(MIGRATOR, "CREATEROLE")
    _sql(database.admin, f"ALTER DATABASE {database.database} OWNER TO {MIGRATOR}")
    ok(run_alembic(url, "upgrade", HEAD))
    database.runtime = database.login(RUNTIME)
    assert runtime_login(url, "grant", RUNTIME).returncode == 0
    p = {who: str(ensure(database.runtime, f"user-{who}")[1][0]) for who in WHO}
    for who in WHO:
        p["p" + who] = str(admin(database, f"SELECT id FROM carvis.workspaces WHERE personal_owner_user_id = '{p[who]}'")[0][0])
    p["s1"] = str(uuid.uuid4())
    _sql(database.db_admin, "BEGIN", f"INSERT INTO carvis.workspaces (id, kind, name) VALUES ('{p['s1']}', 'shop', 'Real')",
         f"INSERT INTO carvis.memberships VALUES ('{p['s1']}', '{p['o']}', 'owner'), ('{p['s1']}', '{p['t']}', 'member')",
         "COMMIT")
    p["v1"] = run(database, p, "o", "INSERT INTO carvis.vehicles (workspace_id, year, make, model) VALUES "
                                    f"('{p['s1']}', 2019, 'Ford', 'F-150') RETURNING id")
    p["snap1"] = run(database, p, "o", f"INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) VALUES "
                                       f"('{p['v1']}', 1) RETURNING id")
    p["j1"] = run(database, p, "o", "INSERT INTO carvis.work_orders (workspace_id, vehicle_id, title, created_by) VALUES "
                                    f"('{p['s1']}', '{p['v1']}', 'Brakes', '{p['o']}') RETURNING id")
    p["demo"] = run(database, p, "n", "SELECT carvis.create_shop('Practice', true)")
    p["vd"] = run(database, p, "n", "INSERT INTO carvis.vehicles (workspace_id, year, make, model) VALUES "
                                    f"('{p['demo']}', 2021, 'SimMotors', 'Sim One') RETURNING id")
    database.loader = operator_login(database)
    database.world = p
    return database


@pytest.fixture
def world(prepared) -> dict:
    return dict(prepared.world)


@pytest.fixture
def loader(prepared, monkeypatch):
    """In this process ``main`` connects as the operator."""
    monkeypatch.setenv(URL, prepared.loader)
    return prepared


@pytest.fixture
def shop(loader, world, tmp_path) -> str:
    """A new fixture shop made by the loader: manager m (owner), technicians t and y (members), and its Brain scope."""
    path = tmp_path / "shop.json"
    assert main(["workspace", str(path), "--new", "--name", "SimMotors Shop", "--owner", world["m"],
                 "--member", world["t"], "--member", world["y"]]) == 0
    assert main(["workspace", str(path)]) == 0
    return json.loads(path.read_bytes())["workspace_id"]


def jobs(world, workspace, manager="m", technician="t", path=FIXTURE) -> int:
    return main(["jobs", str(path), "--workspace", workspace, "--manager", world[manager],
                 "--technician", world[technician]])


def stored(database, workspace) -> dict[str, set[str]]:
    return {table: {str(r[0]) for r in admin(database, f"SELECT to_jsonb(t) FROM carvis.{table} t "
                                                       f"WHERE workspace_id = '{workspace}'")} for table in JOB_TABLES}


def counts(database, workspace) -> dict[str, int]:
    return {table: len(rows) for table, rows in stored(database, workspace).items()}


def as_loader(database, statement, params=(), user=None, workspaces=()):
    """One statement as ``carvis_loader`` in a transaction that is rolled back: its rows."""
    with psycopg.connect(database.loader) as conn:
        conn.execute("SET LOCAL ROLE carvis_loader")
        if user is not None:
            conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                         (user, "{" + ",".join(workspaces) + "}"))
        cursor = conn.execute(statement, params)
        found = cursor.fetchall() if cursor.description else cursor.rowcount
        conn.rollback()
    return found


def loader_refused(database, statement, params=(), user=None, workspaces=()) -> tuple[str, str | None]:
    with pytest.raises(psycopg.Error) as info:
        as_loader(database, statement, params, user, workspaces)
    return info.value.sqlstate, info.value.diag.constraint_name or info.value.diag.message_primary


def edited(tmp_path, change) -> Path:
    value = json.loads(FIXTURE.read_bytes())
    change(value)
    path = tmp_path / "edited.jobs.json"
    path.write_text(json.dumps(value))
    return path


def calls(database, *requests):
    """``(who, method, path, headers)`` on one runtime."""
    async def steps(client, runtime, engine):
        return [await client.request(method, path, headers={**auth(f"user-{who}"), **headers}, json=body)
                for who, method, path, headers, body in requests]
    return run_app(database.runtime, steps)


def call(database, who, method, path, headers=None, body=None):
    return calls(database, (who, method, path, headers or {}, body))[0]


# --- migration 0023 and the catalog ----------------------------------------------------------------------------------

def test_round_trip_and_catalog(scratch, migrator):  # noqa: F811
    """0022 → 0023 → 0022 → 0023 as a login that is not a superuser: catalog clean each way, the same schema each way, no
    function changed and one added (the guard); the new policies are exactly FIXTURE_POLICIES, the new triggers exactly
    FIXTURE_TRIGGERS. A forced failure changes nothing."""
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    before, code = schema(scratch.db_admin), bodies(scratch)
    result = run_alembic(migrator, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT="policies")
    assert result.returncode != 0 and "forced failure at policies" in result.stderr
    assert schema(scratch.db_admin) == before
    ok(run_alembic(migrator, "upgrade", HEAD))
    after = schema(scratch.db_admin)
    assert violations(scratch.db_admin) == []
    added = bodies(scratch)
    assert set(added) - set(code) == {FIXTURE_GUARD}
    assert {k: v for k, v in added.items() if k in code} == code
    new = {(t, n) for t, n, *_ in after["policies"] if (t, n) not in {(r[0], r[1]) for r in before["policies"]}}
    assert new == set(FIXTURE_POLICIES)
    triggers = "SELECT c.relname, g.tgname FROM pg_trigger g JOIN pg_class c ON c.oid = g.tgrelid " \
               "WHERE NOT g.tgisinternal AND g.tgname = 'loader_fixture_only'"
    assert set(admin(scratch, triggers)) == {entry[:2] for entry in FIXTURE_TRIGGERS}
    ok(run_alembic(migrator, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and violations(scratch.db_admin) == []
    ok(run_alembic(migrator, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after and violations(scratch.db_admin) == []


def test_the_catalog_refuses_a_widened_loader_policy(prepared):
    """A loader policy that is not exactly 0023's is a violation (the catalog stays exact)."""
    assert violations(prepared.db_admin) == []
    _sql(prepared.db_admin, "BEGIN", "CREATE POLICY vehicles_loader_more ON carvis.vehicles FOR DELETE TO carvis_loader "
                                     "USING (true)", "GRANT DELETE ON carvis.work_orders TO carvis_loader",
         "ALTER TABLE carvis.work_orders DISABLE TRIGGER loader_fixture_only", "COMMIT")
    try:
        assert {"unexpected_policy:vehicles:vehicles_loader_more", "table_privileges:carvis_loader:work_orders",
                "fixture_trigger:work_orders:loader_fixture_only"} <= set(violations(prepared.db_admin))
    finally:
        _sql(prepared.db_admin, "BEGIN", "DROP POLICY vehicles_loader_more ON carvis.vehicles",
             "REVOKE DELETE ON carvis.work_orders FROM carvis_loader",
             "ALTER TABLE carvis.work_orders ENABLE TRIGGER loader_fixture_only", "COMMIT")
    assert violations(prepared.db_admin) == []


# --- the jobs command --------------------------------------------------------------------------------------------------

def test_the_fixture_loads_once_and_lost_rows_come_back_with_the_same_ids(loader, world, shop, capsys):
    assert jobs(world, shop) == 0
    assert capsys.readouterr().out == f"rows added: {sum(LOADED.values())}, already there: 0\n"
    assert counts(loader, shop) == LOADED
    whole = stored(loader, shop)
    assert jobs(world, shop) == 0
    assert capsys.readouterr().out == f"rows added: 0, already there: {sum(LOADED.values())}\n"
    assert stored(loader, shop) == whole
    # What the loader wrote: IDs from the shop and the names, the people given, the snapshot of each vehicle.
    job = fixture_id(uuid.UUID(shop), "job", "front-brake-pads")
    assert admin(loader, f"SELECT w.status, w.assignee_user_id::text, w.created_by::text, w.completed_by::text, "
                         f"s.vehicle_id = w.vehicle_id, s.confirmed_by::text FROM carvis.work_orders w JOIN "
                         f"carvis.vehicle_snapshots s ON s.id = w.vehicle_snapshot_id WHERE w.id = '{job}'") == [
        ("completed", world["t"], world["m"], world["t"], True, world["m"])]
    assert admin(loader, f"SELECT kind, actor_user_id::text FROM carvis.work_order_events WHERE work_order_id = '{job}' "
                         "ORDER BY at") == [("created", world["m"]), ("started", world["t"]),
                                            ("observation_sent", world["t"]), ("observation_acknowledged", world["m"]),
                                            ("completed", world["t"])]
    oil = fixture_id(uuid.UUID(shop), "job", "oil-service")
    wheel = fixture_id(uuid.UUID(shop), "observation", "wheel-nuts-loose")
    _sql(loader.db_admin, "BEGIN", OFF,
         f"DELETE FROM carvis.work_order_events WHERE work_order_id = '{oil}' OR observation_id = '{wheel}'",
         f"DELETE FROM carvis.work_orders WHERE id = '{oil}'", f"DELETE FROM carvis.observations WHERE id = '{wheel}'",
         "COMMIT")
    assert jobs(world, shop) == 0
    assert capsys.readouterr().out == f"rows added: 6, already there: {sum(LOADED.values()) - 6}\n"
    assert stored(loader, shop) == whole


def test_a_real_a_demonstration_and_a_personal_workspace_are_refused(loader, world, capsys):
    before = {w: counts(loader, world[w]) for w in ("s1", "demo", "po")}
    for workspace, manager in (("s1", "o"), ("demo", "n"), ("po", "o")):
        assert jobs(world, world[workspace], manager=manager) == 1
        err = capsys.readouterr().err
        assert err == f"refused: workspace {world[workspace]}: not a fixture shop (synthetic, not a demonstration shop)\n"
    assert {w: counts(loader, world[w]) for w in before} == before


def test_the_people_must_be_the_shops_manager_and_technician(loader, world, shop, capsys):
    for manager, technician, message in (("t", "y", f"--manager {world['t']}: not an owner or admin of the shop"),
                                         ("o", "t", f"--manager {world['o']}: not an owner or admin of the shop"),
                                         ("m", "o", f"--technician {world['o']}: not a member of the shop"),
                                         ("m", "n", f"--technician {world['n']}: not a member of the shop")):
        assert jobs(world, shop, manager, technician) == 1
        assert capsys.readouterr().err == f"refused: {message}\n"
    assert jobs(world, shop, "m", "m") == 2
    assert "two people" in capsys.readouterr().err
    assert counts(loader, shop) == dict.fromkeys(JOB_TABLES, 0)


@pytest.mark.parametrize("change, rule", [
    (lambda v: v["jobs"][0].update(vehicle="sim-three"), "a job names an unknown vehicle"),
    (lambda v: v["jobs"][1].update(name="front-brake-pads"), "a name is used twice"),
    (lambda v: v["jobs"][0].update(started_at="2026-09-14T07:00:00Z"), "the times are out of order or in the future"),
    (lambda v: v["jobs"][1].update(completed_at="2099-01-01T00:00:00Z"), "the times are out of order or in the future"),
    (lambda v: v["jobs"][5].update(started_at="2026-12-18T16:00:00Z"), "started_at does not fit the status"),
    (lambda v: v["jobs"][3].update(completion_summary="Done"), "only a completed job has a summary"),
    (lambda v: v["jobs"][0]["observations"][0].update(created_at="2026-09-14T12:00:00Z"),
     "an observation's times are out of order or in the future"),
    (lambda v: v["vehicles"][0].update(make="Ford"), "vehicles.0.make: literal_error"),
    (lambda v: v["vehicles"][0].update(vin="1HGCM82633A004352"), "vehicles.0: extra_forbidden"),
    (lambda v: v["jobs"][0].update(assignee_user_id="x"), "jobs.0: extra_forbidden"),
])
def test_a_file_that_breaks_a_rule_adds_nothing(loader, world, shop, tmp_path, capsys, change, rule):
    assert jobs(world, shop, path=edited(tmp_path, change)) == 1
    assert rule in capsys.readouterr().err
    assert counts(loader, shop) == dict.fromkeys(JOB_TABLES, 0)


def test_a_refusal_by_the_database_keeps_nothing_of_the_file(loader, world, shop, capsys):
    """Partial input is refused atomically: a later row that the database refuses takes the earlier ones with it."""
    # The technician is no active member: the first job is refused after the vehicles and their snapshots were added.
    _sql(loader.db_admin, f"UPDATE carvis.users SET status = 'deleting', delete_after = now() + interval '1 day' "
                          f"WHERE id = '{world['t']}'")
    try:
        assert jobs(world, shop) == 1
        assert "work_orders_assignee_active" in capsys.readouterr().err
        assert counts(loader, shop) == dict.fromkeys(JOB_TABLES, 0)
    finally:
        _sql(loader.db_admin, f"UPDATE carvis.users SET status = 'active', delete_after = NULL WHERE id = '{world['t']}'")
    # A stored row that differs refuses the whole file: the lost event does not come back.
    assert jobs(world, shop) == 0
    whole, observation = stored(loader, shop), fixture_id(uuid.UUID(shop), "observation", "terminal-corrosion")
    _sql(loader.db_admin, "BEGIN", OFF, f"UPDATE carvis.observations SET text = 'Changed' WHERE id = '{observation}'",
         f"DELETE FROM carvis.work_order_events WHERE kind = 'created' AND workspace_id = '{shop}'", "COMMIT")
    capsys.readouterr()
    assert jobs(world, shop) == 1
    assert f"refused: observations {observation}: the stored row differs" in capsys.readouterr().err
    assert counts(loader, shop)["work_order_events"] == LOADED["work_order_events"] - 6
    assert stored(loader, shop) != whole


# --- what the application shows -----------------------------------------------------------------------------------------

def test_the_manager_sees_every_job_and_the_technician_its_own(loader, world, shop):
    assert jobs(world, shop) == 0
    ws = uuid.UUID(shop)
    one, two = (str(fixture_id(ws, "vehicle", name)) for name in ("sim-one", "sim-two"))
    header = {"X-Workspace-Id": shop}
    made = call(loader, "m", "POST", f"/v1/workspaces/{shop}/jobs", body={"vehicle_id": two, "title": "Unassigned"})
    assert made.status_code == 201, made.text
    manager, technician, other, history_m, history_t, history_y, history_two = calls(
        loader, ("m", "GET", f"/v1/workspaces/{shop}/jobs", {}, None), ("t", "GET", f"/v1/workspaces/{shop}/jobs", {}, None),
        ("y", "GET", f"/v1/workspaces/{shop}/jobs", {}, None), ("m", "GET", f"/v1/vehicles/{one}/jobs", header, None),
        ("t", "GET", f"/v1/vehicles/{one}/jobs", header, None), ("y", "GET", f"/v1/vehicles/{one}/jobs", header, None),
        ("m", "GET", f"/v1/vehicles/{two}/jobs", header, None))
    assert len(manager.json()["items"]) == 7 and all(j["simulated"] for j in manager.json()["items"])
    assert {j["id"] for j in technician.json()["items"]} == {str(fixture_id(ws, "job", j)) for j in (
        "front-brake-pads", "oil-service", "battery-check", "wiper-blades", "front-wheel-refit", "tyre-rotation")}
    assert other.json()["items"] == []
    completed = {str(fixture_id(ws, "job", j)) for j in ("front-brake-pads", "oil-service")}
    assert {j["id"] for j in history_m.json()["items"]} == completed == {j["id"] for j in history_t.json()["items"]}
    assert all(j["status"] == "completed" and j["completion_summary"] for j in history_m.json()["items"])
    assert history_y.json()["items"] == []
    assert [j["id"] for j in history_two.json()["items"]] == [str(fixture_id(ws, "job", "battery-check"))]
    # The loaded open job is the technician's to finish, and its observation is the manager's to acknowledge.
    wheel = str(fixture_id(ws, "job", "front-wheel-refit"))
    observations = call(loader, "m", "GET", f"/v1/jobs/{wheel}/observations").json()["items"]
    assert [o["acknowledged_by"] for o in observations] == [None]
    acknowledged = call(loader, "m", "POST", f"/v1/observations/{observations[0]['id']}/acknowledge")
    finished = call(loader, "t", "POST", f"/v1/jobs/{wheel}/complete", body={"version": 1, "confirmed": True})
    assert acknowledged.status_code == 200 and finished.json()["status"] == "completed", finished.text


# --- the database keeps the loader inside fixture shops -------------------------------------------------------------------

def test_the_loader_reads_only_fixture_shops(loader, world, shop):
    assert jobs(world, shop) == 0
    for table in JOB_TABLES:
        seen = {str(r[0]) for r in as_loader(loader, f"SELECT workspace_id FROM carvis.{table}")}
        fixtures = {str(r[0]) for r in admin(loader, "SELECT id FROM carvis.workspaces WHERE synthetic AND NOT demonstration")}
        assert shop in seen and seen <= fixtures, table
        assert not seen & {world["s1"], world["demo"], world["po"]}


def test_the_loader_adds_nothing_outside_a_fixture_shop(loader, world, shop):
    assert jobs(world, shop) == 0
    p, m = world, world["m"]
    vehicle = ("INSERT INTO carvis.vehicles (id, workspace_id, year, make, model) VALUES (gen_random_uuid(), %s, 2021, "
               "'SimMotors', 'Sim Three')")
    for workspace in (p["s1"], p["demo"], p["po"]):
        assert loader_refused(loader, vehicle, (workspace,))[0] == "42501"
    for target in (p["v1"], p["vd"]):
        assert loader_refused(loader, "INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) VALUES (%s, 1)",
                              (target,), user=p["o"], workspaces=[p["s1"]]) == GUARDED
    job = ("INSERT INTO carvis.work_orders (id, workspace_id, vehicle_id, title, created_by) VALUES "
           "(gen_random_uuid(), %s, %s, 'X', %s)")
    for workspace, target in ((p["s1"], p["v1"]), (p["demo"], p["vd"])):
        assert loader_refused(loader, job, (workspace, target, m))[0] == "42501"
    observation = ("INSERT INTO carvis.observations (id, workspace_id, work_order_id, author_user_id, text) VALUES "
                   "(gen_random_uuid(), %s, %s, %s, 'X')")
    assert loader_refused(loader, observation, (p["s1"], p["j1"], m))[0] == "42501"
    event = ("INSERT INTO carvis.work_order_events (id, workspace_id, work_order_id, kind, actor_user_id) VALUES "
             "(gen_random_uuid(), %s, %s, 'created', %s)")
    assert loader_refused(loader, event, (p["s1"], p["j1"], m))[0] == "42501"
    # In the fixture shop the same statements pass: the refusals above are the shop's, not the statement's.
    ws = uuid.UUID(shop)
    assert as_loader(loader, vehicle, (shop,)) == 1
    assert as_loader(loader, job, (shop, fixture_id(ws, "vehicle", "sim-two"), m), user=m, workspaces=[shop]) == 1
    assert as_loader(loader, event, (shop, fixture_id(ws, "job", "tyre-rotation"), m)) == 1
    assert as_loader(loader, observation, (shop, fixture_id(ws, "job", "front-wheel-refit"), world["t"])) == 1
    # No update, delete or truncate anywhere: the vehicle lock policy admits no new row.
    assert loader_refused(loader, "UPDATE carvis.vehicles SET version = version WHERE workspace_id = %s", (shop,))[0] == "42501"
    assert as_loader(loader, "UPDATE carvis.vehicles SET version = version WHERE workspace_id = %s", (p["s1"],)) == 0
    for table in JOB_TABLES:
        assert loader_refused(loader, f"DELETE FROM carvis.{table}")[0] == "42501"
        assert loader_refused(loader, f"UPDATE carvis.{table} SET workspace_id = workspace_id")[0] == "42501"


GUARDED = ("42501", "loader_fixture_only")


def test_no_trigger_answers_the_loader_about_a_real_or_demonstration_shop(loader, world, shop):
    """0023's guard runs before every other trigger: for a shop that is not a fixture shop, whoever the row names and
    whatever ``app.workspace_ids`` claims, the loader gets the same refusal. Without it, 0021's definer
    ``work_orders_assignee`` (which reads memberships through the forgeable context) answered 23514 for a non-member and
    let the policy answer 42501 for a member or the owner."""
    p = world
    _sql(loader.db_admin, f"INSERT INTO carvis.memberships VALUES ('{p['demo']}', '{p['t']}', 'member')")
    try:
        job = ("INSERT INTO carvis.work_orders (id, workspace_id, vehicle_id, title, assignee_user_id, status, created_by) "
               "VALUES (gen_random_uuid(), %s, %s, 'x', %s, 'scheduled', %s)")
        # (shop, its vehicle, its owner, a member, a non-member)
        for workspace, vehicle, owner, member, outsider in (("s1", "v1", "o", "t", "y"), ("demo", "vd", "n", "t", "y")):
            # The forged context of the reproduction (as the owner, or as an outsider); with the loader's own fixture
            # shop beside it; and no context.
            for actor, forged in ((owner, [p[workspace]]), (outsider, [p[workspace]]), (owner, [p[workspace], shop]),
                                  (None, ())):
                answers = {who: loader_refused(loader, job, (p[workspace], p[vehicle], p[who], p[owner]),
                                               user=p[actor] if actor else None, workspaces=forged)
                           for who in (owner, member, outsider)}
                assert set(answers.values()) == {GUARDED}, (workspace, actor, forged, answers)
            # Every other table the loader inserts into: the same answer for an existing row and for none.
            vehicle_row = ("INSERT INTO carvis.vehicles (id, workspace_id, year, make, model) VALUES "
                           "(gen_random_uuid(), %s, 2021, %s, 'X')")
            for make in ("SimMotors", "Ford"):
                assert loader_refused(loader, vehicle_row, (p[workspace], make), user=p[owner],
                                      workspaces=[p[workspace]]) == GUARDED
            for target in (p[vehicle], str(uuid.uuid4())):
                assert loader_refused(loader, "INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) VALUES "
                                              "(%s, 1)", (target,), user=p[owner], workspaces=[p[workspace]]) == GUARDED
        for job_id in (p["j1"], str(uuid.uuid4())):
            for statement in ("INSERT INTO carvis.observations (id, workspace_id, work_order_id, author_user_id, text) "
                              "VALUES (gen_random_uuid(), %s, %s, %s, 'X')",
                              "INSERT INTO carvis.work_order_events (id, workspace_id, work_order_id, kind, "
                              "actor_user_id) VALUES (gen_random_uuid(), %s, %s, 'created', %s)"):
                for author in ("o", "t", "y"):
                    assert loader_refused(loader, statement, (p["s1"], job_id, p[author]), user=p["o"],
                                          workspaces=[p["s1"]]) == GUARDED
        # In the fixture shop the guard lets the row through to 0021's own checks, which answer there as before.
        ws = uuid.UUID(shop)
        assert loader_refused(loader, job, (shop, fixture_id(ws, "vehicle", "sim-two"), p["o"], p["m"]), user=p["m"],
                              workspaces=[shop])[1] == "work_orders_assignee_active"
    finally:
        _sql(loader.db_admin, f"DELETE FROM carvis.memberships WHERE workspace_id = '{p['demo']}' AND user_id = '{p['t']}'")


def test_the_guard_leaves_every_other_role_alone(loader, world):
    """Not the loader: the application inserts into a real shop as before (the trigger returns the row untouched)."""
    p = world
    made = run(loader, p, "o", "INSERT INTO carvis.work_orders (workspace_id, vehicle_id, title, assignee_user_id, "
                               f"created_by) VALUES ('{p['s1']}', '{p['v1']}', 'Guarded', '{p['t']}', '{p['o']}') "
                               "RETURNING title")
    assert made == "Guarded"
    _sql(loader.db_admin, "DELETE FROM carvis.work_orders WHERE title = 'Guarded'")


def test_a_loaded_work_order_is_consistent(loader, world, shop):
    """What only the loader can supply (the snapshot and the times) its insert policy checks; 0021's guards still hold."""
    assert jobs(world, shop) == 0
    ws, m, t = uuid.UUID(shop), world["m"], world["t"]
    one, two = fixture_id(ws, "vehicle", "sim-one"), fixture_id(ws, "vehicle", "sim-two")
    snapshot_two = admin(loader, f"SELECT id FROM carvis.vehicle_snapshots WHERE vehicle_id = '{two}'")[0][0]
    statement = ("INSERT INTO carvis.work_orders (id, workspace_id, vehicle_id, vehicle_snapshot_id, title, "
                 "assignee_user_id, status, created_by, created_at, started_at, completed_at, completed_by) VALUES "
                 "(gen_random_uuid(), %s, %s, %s, 'X', %s, 'completed', %s, %s, %s, %s, %s)")

    def completed(vehicle, snapshot, created, started, done):
        return (shop, vehicle, snapshot, t, m, created, started, done, t)
    good = completed(two, snapshot_two, "2026-01-01T08:00Z", "2026-01-01T09:00Z", "2026-01-01T10:00Z")
    assert as_loader(loader, statement, good, user=m, workspaces=[shop]) == 1
    for params in (completed(one, snapshot_two, "2026-01-01T08:00Z", "2026-01-01T09:00Z", "2026-01-01T10:00Z"),
                   completed(two, snapshot_two, "2026-01-01T10:00Z", "2026-01-01T09:00Z", "2026-01-01T11:00Z"),
                   completed(two, snapshot_two, "2026-01-01T08:00Z", "2026-01-01T11:00Z", "2026-01-01T10:00Z"),
                   completed(two, snapshot_two, "2026-01-01T08:00Z", "2026-01-01T09:00Z", "2099-01-01T10:00Z")):
        assert loader_refused(loader, statement, params, user=m, workspaces=[shop])[0] == "42501", params
    # 0021: the shape constraint, the active assignee, an archived vehicle.
    assert loader_refused(loader, statement, (shop, two, None, t, m, "2026-01-01T08:00Z", None, "2026-01-01T10:00Z", t),
                          user=m, workspaces=[shop])[1] == "work_orders_shape"
    assert loader_refused(loader, statement, (*good[:3], world["o"], *good[4:]), user=m,
                          workspaces=[shop])[1] == "work_orders_assignee_active"
    _sql(loader.db_admin, f"UPDATE carvis.vehicles SET archived_at = now() WHERE id = '{two}'")
    assert loader_refused(loader, statement, good, user=m, workspaces=[shop])[1] == "work_orders_vehicle_active"


# --- GET /v1/workspaces/{id}/integrations ------------------------------------------------------------------------------

def statuses(response) -> list[tuple[str, str, bool]]:
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"items"} and all(set(item) == INTEGRATION_KEYS for item in body["items"])
    assert response.headers["cache-control"] == "no-store"
    return [(item["id"], item["status"], item["simulated"]) for item in body["items"]]


REAL = [("nhtsa_vpic", "available", False), ("shop_system", "not_connected", False),
        ("motor", "licence_required", False), ("carvis_brain", "unavailable", False)]


def test_integrations_of_real_and_synthetic_workspaces(loader, world, shop):
    p = world
    # A fixture shop without a Brain scope (seeded as the loader would have, without one).
    bare = str(uuid.uuid4())
    _sql(loader.db_admin, "BEGIN", f"INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES ('{bare}', 'shop', "
                                   "'Bare', true)", f"INSERT INTO carvis.memberships VALUES ('{bare}', '{p['m']}', 'owner')",
         "COMMIT")
    # A real shop's own (real) Brain scope makes no Brain available: only Stage S is.
    real = str(uuid.uuid4())
    _sql(loader.db_admin, "BEGIN", f"INSERT INTO carvis.workspaces (id, kind, name) VALUES ('{real}', 'shop', 'Scoped')",
         f"INSERT INTO carvis.memberships VALUES ('{real}', '{p['o']}', 'owner')",
         f"INSERT INTO carvis.brain_scopes (kind, workspace_id, synthetic) VALUES ('workspace', '{real}', false)", "COMMIT")
    assert statuses(call(loader, "o", "GET", f"/v1/workspaces/{real}/integrations")) == REAL
    answers = calls(loader, *[(who, "GET", f"/v1/workspaces/{workspace}/integrations", {}, None) for who, workspace in (
        ("o", p["s1"]), ("t", p["s1"]), ("o", p["po"]), ("m", shop), ("t", shop), ("n", p["demo"]), ("m", bare))])
    real_owner, real_member, personal, fixture_manager, fixture_technician, demonstration, without_scope = answers
    assert statuses(real_owner) == statuses(real_member) == statuses(personal) == REAL
    brain = [("nhtsa_vpic", "available", False), ("shop_system", "not_connected", True),
             ("motor", "licence_required", False), ("carvis_brain", "synthetic", True)]
    assert statuses(fixture_manager) == statuses(fixture_technician) == brain
    no_brain = [*brain[:3], ("carvis_brain", "unavailable", False)]
    assert statuses(demonstration) == statuses(without_scope) == no_brain


def test_integrations_are_for_members_only(loader, world, shop):
    p = world
    for who, workspace in (("y", p["s1"]), ("o", shop), ("t", p["po"]), ("o", p["demo"]), ("o", "not-a-uuid"),
                           ("o", "00000000-0000-0000-0000-000000000000")):
        assert_envelope(call(loader, who, "GET", f"/v1/workspaces/{workspace}/integrations"), 404, "not_found")
    assert call(loader, "o", "GET", f"/v1/workspaces/{p['s1']}/integrations", headers={"Authorization": ""}
                ).status_code == 401
