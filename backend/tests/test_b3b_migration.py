# ci-shard: db-3
"""M2 B3b: migration 0006 on real PostgreSQL 16 (restore-only guard, idempotency_keys, catalog).

Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import uuid

import psycopg
import pytest

from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2a_runtime_login import RUNTIME, runtime_login
from tests.test_b2b1_identity import as_role, ensure, violations
from tests.test_b3a_garage import garage_catalog

HEAD = "0006_garage_api"
PREVIOUS = "0005_garage"


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def people(scratch, head):
    url = scratch.login(RUNTIME)
    assert runtime_login(head, "grant", RUNTIME).returncode == 0
    ids = {who: str(ensure(url, f"user-{who}")[1][0]) for who in "ab"}
    for who in "ab":
        ids["w" + who] = str(_sql(scratch.db_admin, "SELECT id FROM carvis.workspaces WHERE personal_owner_user_id = "
                                                    f"'{ids[who]}'", fetch=True)[0][0])
    return ids


def ctx(p, who):
    return {"app.user_id": p[who], "app.workspace_ids": "{" + p["w" + who] + "}"}


def vehicle(scratch, p, who="a") -> str:
    return str(as_role(scratch.db_admin, "carvis_app", [
        f"INSERT INTO carvis.vehicles (workspace_id, vin, year, make, model) VALUES ('{p['w' + who]}', "
        "'1M8GDM9AXKP042788', 2019, 'Ford', 'F-150') RETURNING id"], ctx(p, who), fetch=True)[0][0])


def app(scratch, p, who, statement, fetch=True):
    return as_role(scratch.db_admin, "carvis_app", [statement], ctx(p, who), fetch=fetch)


# --- migration ------------------------------------------------------------------------------------

def test_round_trip_and_catalog(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    before = garage_catalog(scratch.db_admin)
    ok(run_alembic(migrator, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    after = garage_catalog(scratch.db_admin)
    ok(run_alembic(migrator, "downgrade", PREVIOUS))
    assert garage_catalog(scratch.db_admin) == before  # the 0005 guard is back, the table is gone
    ok(run_alembic(migrator, "upgrade", HEAD))
    assert garage_catalog(scratch.db_admin) == after


@pytest.mark.parametrize("step", ["guard", "table"])
def test_forced_failure_rolls_back(scratch, migrator, step):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    before = garage_catalog(scratch.db_admin)
    result = run_alembic(migrator, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
    assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
    assert garage_catalog(scratch.db_admin) == before


def test_downgrade_refuses_while_idempotency_rows_exist(scratch, people, head):
    app(scratch, people, "a", f"INSERT INTO carvis.idempotency_keys (workspace_id, user_id, operation, key, "
                              f"fingerprint) VALUES ('{people['wa']}', '{people['a']}', 'create_vehicle', 'k', "
                              f"repeat('a', 64))", fetch=False)
    result = run_alembic(head, "downgrade", PREVIOUS)
    assert result.returncode != 0 and "idempotency_keys contains rows" in result.stderr


@pytest.mark.parametrize("setup,code", [
    (["GRANT DELETE ON carvis.idempotency_keys TO carvis_app"], "table_privileges:carvis_app:idempotency_keys"),
    (["GRANT UPDATE (fingerprint) ON carvis.idempotency_keys TO carvis_app"],
     "table_privileges:carvis_app:idempotency_keys"),
    (["GRANT SELECT ON carvis.idempotency_keys TO carvis_worker"], "table_privileges:carvis_worker:idempotency_keys"),
    (["ALTER TABLE carvis.idempotency_keys NO FORCE ROW LEVEL SECURITY"], "rls_not_forced:idempotency_keys"),
])
def test_catalog_detects_idempotency_table_drift(scratch, head, setup, code):
    _sql(scratch.db_admin, "SET ROLE carvis_owner", *setup, "RESET ROLE")
    assert code in violations(scratch.db_admin)


# --- restore-only guard ---------------------------------------------------------------------------

def test_restore_is_the_only_update_of_an_archived_vehicle(scratch, people):
    v = vehicle(scratch, people)
    app(scratch, people, "a", f"UPDATE carvis.vehicles SET archived_at = now() WHERE id = '{v}'", fetch=False)
    for change in ("make = 'X'", "archived_at = NULL, make = 'X'", "archived_at = NULL, trim = 'XLT'",
                   "archived_at = NULL, not_applicable = ARRAY['trim']::text[]", "archived_at = now()"):
        with pytest.raises(psycopg.Error) as exc:
            app(scratch, people, "a", f"UPDATE carvis.vehicles SET {change} WHERE id = '{v}'", fetch=False)
        assert exc.value.diag.constraint_name == "vehicles_archived_is_terminal", change
    restored = app(scratch, people, "a", f"UPDATE carvis.vehicles SET archived_at = NULL WHERE id = '{v}' "
                                         "RETURNING version, archived_at, make")
    assert restored == [(3, None, "Ford")]


def test_restore_guard_holds_for_the_owner(scratch, people):
    v = vehicle(scratch, people)
    app(scratch, people, "a", f"UPDATE carvis.vehicles SET archived_at = now() WHERE id = '{v}'", fetch=False)
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL ROLE carvis_owner")
        conn.execute("ALTER TABLE carvis.vehicles NO FORCE ROW LEVEL SECURITY")
        with pytest.raises(psycopg.Error) as exc:
            conn.execute(f"UPDATE carvis.vehicles SET archived_at = NULL, year = 2020 WHERE id = '{v}'")
        assert exc.value.diag.constraint_name == "vehicles_archived_is_terminal"
        conn.rollback()


def test_a_snapshot_from_before_archiving_is_stale_after_restore(scratch, people):
    v = vehicle(scratch, people)
    app(scratch, people, "a", f"INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) VALUES ('{v}', 1)",
        fetch=False)
    app(scratch, people, "a", f"UPDATE carvis.vehicles SET archived_at = now() WHERE id = '{v}'", fetch=False)
    app(scratch, people, "a", f"UPDATE carvis.vehicles SET archived_at = NULL WHERE id = '{v}'", fetch=False)
    with pytest.raises(psycopg.Error) as exc:
        app(scratch, people, "a", f"INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) "
                                  f"VALUES ('{v}', 1)", fetch=False)
    assert exc.value.diag.constraint_name == "vehicle_snapshots_current_version"


def test_a_vin_decode_vehicle_always_has_a_vin(scratch, people):
    """Claude r1 B-1, database layer: holds even if the API check were bypassed."""
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        app(scratch, people, "a", f"INSERT INTO carvis.vehicles (workspace_id, year, make, model, source) VALUES "
                                  f"('{people['wa']}', 2019, 'Ford', 'F-150', 'vin_decode')", fetch=False)
    assert exc.value.diag.constraint_name == "vehicles_vin_decode_has_vin"
    v = str(app(scratch, people, "a", f"INSERT INTO carvis.vehicles (workspace_id, vin, year, make, model, source) "
                                      f"VALUES ('{people['wa']}', '1M8GDM9AXKP042788', 2019, 'Ford', 'F-150', "
                                      "'vin_decode') RETURNING id")[0][0])
    with pytest.raises(psycopg.errors.CheckViolation):
        app(scratch, people, "a", f"UPDATE carvis.vehicles SET vin = NULL WHERE id = '{v}'", fetch=False)


# --- idempotency_keys isolation -------------------------------------------------------------------

def test_idempotency_rows_are_bound_to_user_and_workspace(scratch, people):
    insert = ("INSERT INTO carvis.idempotency_keys (workspace_id, user_id, operation, key, fingerprint) "
              "VALUES ('{ws}', '{u}', 'create_vehicle', 'k', repeat('a', 64))")
    app(scratch, people, "a", insert.format(ws=people["wa"], u=people["a"]), fetch=False)
    assert app(scratch, people, "b", "SELECT key FROM carvis.idempotency_keys") == []
    for ws, u in ((people["wa"], people["b"]), (people["wb"], people["a"])):
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"):
            app(scratch, people, "b", insert.format(ws=ws, u=u), fetch=False)
    assert app(scratch, people, "b", f"UPDATE carvis.idempotency_keys SET status_code = 201, "
                                     f"response = '{{}}' RETURNING 1") == []
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app(scratch, people, "a", "DELETE FROM carvis.idempotency_keys", fetch=False)


@pytest.mark.parametrize("role", ["carvis_worker", "carvis_bootstrap", "carvis_provisioner"])
def test_other_roles_are_denied_the_idempotency_table(scratch, people, role):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(scratch.db_admin, role, ["SELECT 1 FROM carvis.idempotency_keys"])
