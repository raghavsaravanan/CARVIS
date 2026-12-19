# ci-shard: db-1
"""M2 B3b: the garage API on real PostgreSQL 16, through the real app (B2c harness) and the 0006 schema.

Covers workspace selection (``X-Workspace-Id``), cross-tenant and wrong-workspace IDs on every route, VIN conflicts
(including concurrent ones), versioned edits and their races, archive, explicit restore and re-confirmation,
Idempotency-Key (replay, reuse, workspace scope, failed attempts, concurrency) and the decode route with a fake
decoder. Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest

from garage import vpic
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2a_runtime_login import RUNTIME, runtime_login
from tests.test_b2c_v1_postgres import add_shop, auth, run, user_id_of

HEAD = "0006_garage_api"
VIN = "1M8GDM9AXKP042788"
VIN2 = "1HGCM82633A004352"
VIN3 = "11111111111111111"


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def login(scratch, head):
    url = scratch.login(RUNTIME)
    assert runtime_login(head, "grant", RUNTIME).returncode == 0
    return url


def body(**overrides) -> dict:
    return {"year": 2019, "make": "Ford", "model": "F-150", **overrides}


def code_of(response) -> str | None:
    return (response.json().get("error") or {}).get("code") if response.headers.get("content-type", "").startswith(
        "application/json") else None


def call(login, steps):
    """Run ``steps(client, runtime)`` (an async function) against the app on ``login``."""
    async def scenario(client, runtime, engine):
        return await steps(client, runtime)
    return run(login, scenario)


# --- create, read, list, attributes ------------------------------------------------------------------

def test_create_get_list_with_explicit_attribute_states(scratch, login):
    async def steps(c, _):
        created = await c.post("/v1/vehicles", headers=auth("a"), json=body(vin=VIN, attributes={
            "trim": {"state": "known", "value": "XLT"}, "transmission": {"state": "not_applicable"},
            "production_date": {"state": "known", "value": "2019-03"}}))
        got = await c.get(f"/v1/vehicles/{created.json()['id']}", headers=auth("a"))
        page = await c.get("/v1/vehicles", headers=auth("a"))
        return created, got, page

    created, got, page = call(login, steps)
    assert created.status_code == 201, created.text
    v = created.json()
    assert v["vin"] == VIN and v["version"] == 1 and v["archived_at"] is None and v["source"] == "manual"
    assert v["attributes"]["trim"] == {"state": "known", "value": "XLT"}
    assert v["attributes"]["transmission"] == {"state": "not_applicable", "value": None}
    assert v["attributes"]["engine"] == {"state": "unknown", "value": None}
    assert set(v["attributes"]) == set(vpic.ATTRIBUTES)
    assert got.json() == v and [i["id"] for i in page.json()["items"]] == [v["id"]]
    personal = _sql(scratch.db_admin, "SELECT id::text FROM carvis.workspaces WHERE kind = 'personal'", fetch=True)
    assert v["workspace_id"] == personal[0][0]


@pytest.mark.parametrize("payload,code", [
    (body(vin="1M8GDM9AXKP04278"), "vin_invalid"),
    (body(vin="1M8GDM9A1KP042788"), "vin_invalid"),
    (body(source="vin_decode"), "validation_failed"),
    (body(attributes={"trim": {"state": "known"}}), "validation_failed"),
    (body(attributes={"trim": {"state": "unknown", "value": "x"}}), "validation_failed"),
    (body(attributes={"colour": {"state": "unknown"}}), "validation_failed"),
    (body(attributes={"production_date": {"state": "known", "value": "2019-13"}}), "validation_failed"),
    (body(year=1800), "validation_failed"),
    ({**body(), "workspace_id": str(uuid.uuid4())}, "validation_failed"),
])
def test_invalid_creates_are_refused(scratch, login, payload, code):
    async def steps(c, _):
        return await c.post("/v1/vehicles", headers=auth("a"), json=payload)
    response = call(login, steps)
    assert response.status_code == 422 and code_of(response) == code
    if code == "vin_invalid":
        assert response.json()["error"]["details"]["reason"] in ("length", "check_digit")
    assert _sql(scratch.db_admin, "SELECT count(*) FROM carvis.vehicles", fetch=True) == [(0,)]


# --- workspace selection and authorization (every route) ---------------------------------------------

ROUTES = (("GET", "/v1/vehicles/{id}", None), ("PATCH", "/v1/vehicles/{id}", {"version": 1, "make": "X"}),
          ("DELETE", "/v1/vehicles/{id}", None), ("POST", "/v1/vehicles/{id}/restore", {"version": 1}),
          ("POST", "/v1/vehicles/{id}/confirm", {"version": 1}))


def test_workspace_header_rules(scratch, login):
    async def steps(c, _):
        await c.get("/v1/me", headers=auth("a"))
        await c.get("/v1/me", headers=auth("b"))
        other = _sql(scratch.db_admin, f"SELECT id::text FROM carvis.workspaces WHERE personal_owner_user_id = "
                                       f"'{user_id_of(scratch, 'b')}'", fetch=True)[0][0]
        return [await c.get("/v1/vehicles", headers={**auth("a"), "X-Workspace-Id": value})
                for value in ("not-a-uuid", other, str(uuid.uuid4()), other.upper())] + [
            await c.get("/v1/vehicles", headers=[*auth("a").items(), ("X-Workspace-Id", other),
                                                  ("X-Workspace-Id", other)])]

    malformed, foreign, unknown, foreign_upper, doubled = call(login, steps)
    assert (malformed.status_code, code_of(malformed)) == (422, "validation_failed")
    assert foreign.status_code == unknown.status_code == foreign_upper.status_code == 404
    assert foreign.json()["error"]["message"] == unknown.json()["error"]["message"]
    assert doubled.status_code == 422


def test_ids_from_another_user_are_404_identically_to_missing_ids(scratch, login):
    async def steps(c, _):
        mine = (await c.post("/v1/vehicles", headers=auth("a"), json=body(vin=VIN))).json()
        results = []
        for method, path, payload in ROUTES:
            for target in (mine["id"], str(uuid.uuid4())):
                results.append(await c.request(method, path.format(id=target), headers=auth("b"), json=payload))
        return mine, results

    mine, results = call(login, steps)
    assert all(r.status_code == 404 and code_of(r) == "not_found" for r in results), [r.text for r in results]
    assert len({r.json()["error"]["message"] for r in results}) == 1
    row = _sql(scratch.db_admin, f"SELECT make, version, archived_at FROM carvis.vehicles WHERE id = '{mine['id']}'",
               fetch=True)
    assert row == [("Ford", 1, None)]
    assert _sql(scratch.db_admin, "SELECT count(*) FROM carvis.vehicle_snapshots", fetch=True) == [(0,)]


def test_a_caller_with_two_workspaces_reaches_a_vehicle_only_through_its_own(scratch, login):
    """Codex 9 / Claude B-3: the confirm trigger alone would accept any of the caller's workspaces."""
    async def steps(c, _):
        await c.get("/v1/me", headers=auth("a"))
        shop = add_shop(scratch, user_id_of(scratch, "a"), "Shop", "owner")
        in_shop = {**auth("a"), "X-Workspace-Id": shop}
        vehicle = (await c.post("/v1/vehicles", headers=in_shop, json=body(vin=VIN))).json()
        wrong = [await c.request(m, p.format(id=vehicle["id"]), headers=auth("a"), json=b) for m, p, b in ROUTES]
        listed = (await c.get("/v1/vehicles", headers=auth("a"))).json()["items"]
        right = await c.post(f"/v1/vehicles/{vehicle['id']}/confirm", headers=in_shop, json={"version": 1})
        return shop, vehicle, wrong, listed, right

    shop, vehicle, wrong, listed, right = call(login, steps)
    assert vehicle["workspace_id"] == shop
    assert [r.status_code for r in wrong] == [404] * len(ROUTES), [r.text for r in wrong]
    assert listed == []
    assert right.status_code == 201
    assert _sql(scratch.db_admin, "SELECT workspace_id::text FROM carvis.vehicle_snapshots", fetch=True) == [(shop,)]


# --- VIN conflicts -----------------------------------------------------------------------------------

def test_duplicate_active_and_archived_vins(scratch, login):
    async def steps(c, _):
        first = (await c.post("/v1/vehicles", headers=auth("a"), json=body(vin=VIN))).json()
        duplicate = await c.post("/v1/vehicles", headers=auth("a"), json=body(vin=VIN.lower()))
        await c.delete(f"/v1/vehicles/{first['id']}", headers=auth("a"))
        archived = await c.post("/v1/vehicles", headers=auth("a"), json=body(vin=VIN))
        elsewhere = await c.post("/v1/vehicles", headers=auth("b"), json=body(vin=VIN))
        return first, duplicate, archived, elsewhere

    first, duplicate, archived, elsewhere = call(login, steps)
    assert (duplicate.status_code, code_of(duplicate)) == (409, "vehicle_vin_exists")
    assert duplicate.json()["error"]["details"] == {"vehicle_id": first["id"]}
    assert (archived.status_code, code_of(archived)) == (409, "vehicle_archived_vin")
    assert archived.json()["error"]["details"] == {"vehicle_id": first["id"]}
    assert elsewhere.status_code == 201  # another workspace: no conflict and no oracle


def test_concurrent_duplicate_vins_give_one_vehicle_and_one_409(scratch, login):
    """Codex 1 / Claude B-2: the classifying read runs after a savepoint rollback, never a 503."""
    async def steps(c, _):
        await c.get("/v1/me", headers=auth("a"))
        return await asyncio.gather(*[c.post("/v1/vehicles", headers=auth("a"), json=body(vin=VIN)) for _ in range(4)])

    responses = call(login, steps)
    assert sorted(r.status_code for r in responses) == [201, 409, 409, 409], [r.text for r in responses]
    assert {code_of(r) for r in responses if r.status_code == 409} == {"vehicle_vin_exists"}


# --- edits, archive, restore, confirm ------------------------------------------------------------------

def test_patch_merges_and_versions(scratch, login):
    async def steps(c, _):
        v = (await c.post("/v1/vehicles", headers=auth("a"), json=body(attributes={
            "trim": {"state": "known", "value": "XLT"}, "engine": {"state": "not_applicable"}}))).json()
        url = f"/v1/vehicles/{v['id']}"
        edited = await c.patch(url, headers=auth("a"), json={"version": 1, "make": "Lincoln", "attributes": {
            "engine": {"state": "known", "value": "3.5 L"}}})
        stale = await c.patch(url, headers=auth("a"), json={"version": 1, "make": "Mercury"})
        nulled = await c.patch(url, headers=auth("a"), json={"version": 2, "make": None})
        return edited, stale, nulled

    edited, stale, nulled = call(login, steps)
    e = edited.json()
    assert e["version"] == 2 and e["make"] == "Lincoln" and e["model"] == "F-150"
    assert e["attributes"]["trim"] == {"state": "known", "value": "XLT"}
    assert e["attributes"]["engine"] == {"state": "known", "value": "3.5 L"}
    assert (stale.status_code, code_of(stale)) == (409, "vehicle_version_conflict")
    assert (nulled.status_code, code_of(nulled)) == (422, "validation_failed")


def test_concurrent_patches_at_the_same_version_let_exactly_one_win(scratch, login):
    """Codex 3: the row lock and version recheck make the second a 409, never a silent overwrite."""
    async def steps(c, _):
        v = (await c.post("/v1/vehicles", headers=auth("a"), json=body())).json()
        url = f"/v1/vehicles/{v['id']}"
        return await asyncio.gather(*[c.patch(url, headers=auth("a"), json={"version": 1, "make": f"M{i}"})
                                      for i in range(4)])

    responses = call(login, steps)
    assert sorted(r.status_code for r in responses) == [200, 409, 409, 409], [r.text for r in responses]
    winner = next(r.json() for r in responses if r.status_code == 200)
    assert _sql(scratch.db_admin, "SELECT make, version FROM carvis.vehicles", fetch=True) == [(winner["make"], 2)]


def test_archive_is_idempotent_and_blocks_edits_and_confirmation(scratch, login):
    async def steps(c, _):
        v = (await c.post("/v1/vehicles", headers=auth("a"), json=body())).json()
        url = f"/v1/vehicles/{v['id']}"
        first, second = await c.delete(url, headers=auth("a")), await c.delete(url, headers=auth("a"))
        edit = await c.patch(url, headers=auth("a"), json={"version": 2, "make": "X"})
        confirm = await c.post(f"{url}/confirm", headers=auth("a"), json={"version": 2})
        listed = (await c.get("/v1/vehicles", headers=auth("a"))).json()["items"]
        all_ = (await c.get("/v1/vehicles?include_archived=true", headers=auth("a"))).json()["items"]
        return first, second, edit, confirm, listed, all_

    first, second, edit, confirm, listed, all_ = call(login, steps)
    assert first.status_code == second.status_code == 204
    assert (edit.status_code, code_of(edit)) == (409, "vehicle_archived")
    assert (confirm.status_code, code_of(confirm)) == (409, "vehicle_archived")
    assert listed == [] and len(all_) == 1 and all_[0]["archived_at"] is not None


def test_restore_keeps_identity_and_history_and_forces_a_fresh_confirmation(scratch, login):
    """Owner 2026-11-25: identity and historical snapshots preserved; no stale confirmation can be reused."""
    async def steps(c, _):
        v = (await c.post("/v1/vehicles", headers=auth("a"), json=body(vin=VIN))).json()
        url = f"/v1/vehicles/{v['id']}"
        old = (await c.post(f"{url}/confirm", headers=auth("a"), json={"version": 1})).json()
        not_archived = await c.post(f"{url}/restore", headers=auth("a"), json={"version": 1})
        await c.delete(url, headers=auth("a"))  # version 2
        wrong_version = await c.post(f"{url}/restore", headers=auth("a"), json={"version": 1})
        restored = await c.post(f"{url}/restore", headers=auth("a"), json={"version": 2})
        stale = await c.post(f"{url}/confirm", headers=auth("a"), json={"version": 1})
        fresh = await c.post(f"{url}/confirm", headers=auth("a"), json={"version": 3})
        return v, old, not_archived, wrong_version, restored, stale, fresh

    v, old, not_archived, wrong_version, restored, stale, fresh = call(login, steps)
    assert (not_archived.status_code, code_of(not_archived)) == (409, "vehicle_not_archived")
    assert (wrong_version.status_code, code_of(wrong_version)) == (409, "vehicle_version_conflict")
    r = restored.json()
    assert restored.status_code == 200 and r["id"] == v["id"] and r["vin"] == VIN
    assert r["archived_at"] is None and r["version"] == 3
    assert (stale.status_code, code_of(stale)) == (409, "vehicle_version_conflict")
    assert fresh.status_code == 201 and fresh.json()["vehicle_version"] == 3 and fresh.json()["id"] != old["id"]
    snapshots = _sql(scratch.db_admin, "SELECT id::text, vehicle_version FROM carvis.vehicle_snapshots "
                                       "ORDER BY vehicle_version", fetch=True)
    assert snapshots == [(old["id"], 1), (fresh.json()["id"], 3)]  # the historical snapshot is unchanged


def test_confirm_returns_the_derived_snapshot(scratch, login):
    async def steps(c, _):
        v = (await c.post("/v1/vehicles", headers=auth("a"), json=body(
            vin=VIN, source="vin_decode", attributes={"trim": {"state": "known", "value": "XLT"}}))).json()
        return await c.post(f"/v1/vehicles/{v['id']}/confirm", headers=auth("a"), json={"version": 1})

    response = call(login, steps)
    s = response.json()
    assert response.status_code == 201 and s["vehicle_version"] == 1 and s["schema_version"] == 1
    assert s["source"] == "vin_decode" and len(s["config_hash"]) == 64
    assert s["config"]["attributes"]["trim"] == {"state": "known", "value": "XLT"} and s["config"]["vin"] == VIN


# --- Idempotency-Key ---------------------------------------------------------------------------------

def test_a_retry_differing_only_in_normalization_replays(scratch, login):
    """Codex r1 F1: the fingerprint covers the normalized values written, not the raw body."""
    async def steps(c, _):
        h = {**auth("a"), "Idempotency-Key": "norm-1"}
        first = await c.post("/v1/vehicles", headers=h, json=body(vin=VIN))
        again = await c.post("/v1/vehicles", headers=h, json=body(vin=f"  {VIN.lower()} ", attributes={}))
        return first, again

    first, again = call(login, steps)
    assert first.status_code == again.status_code == 201 and again.json() == first.json()
    assert again.headers.get("idempotency-replayed") == "true"


@pytest.mark.parametrize("vin", ["X" * 18, "1" * 40, "A" * 300, ""])
def test_every_overlong_or_empty_vin_is_vin_invalid(scratch, login, vin):
    """Codex r1 F3: no length limit before garage.vin, so every invalid VIN answers vin_invalid with its reason."""
    async def steps(c, runtime):
        runtime.decoder = FakeDecoder(PROPOSAL)
        v = (await c.post("/v1/vehicles", headers=auth("a"), json=body())).json()
        return [await c.post("/v1/vehicles", headers=auth("a"), json=body(vin=vin)),
                await c.patch(f"/v1/vehicles/{v['id']}", headers=auth("a"), json={"version": 1, "vin": vin}),
                await c.post("/v1/vehicles/decode", headers=auth("a"), json={"vin": vin})]

    for response in call(login, steps):
        assert (response.status_code, code_of(response)) == (422, "vin_invalid"), response.text
        assert response.json()["error"]["details"]["reason"] == "length"


@pytest.mark.parametrize("change", [
    {"attributes": {"trim": None}},
    {"attributes": {"trim": {"state": "unknown"}, "engine": None}},
    {"make": "Fo\u0000rd"},
    {"model": "F-\u0000150"},
    {"attributes": {"engine": {"state": "known", "value": "3.0\u0000 L"}}},
])
def test_null_attributes_and_nul_text_are_refused_on_create_and_patch(scratch, login, change):
    """Codex r3 F1 (a supplied attribute needs a state) and F2 (NUL is invalid input, never a 503)."""
    async def steps(c, _):
        v = (await c.post("/v1/vehicles", headers=auth("a"), json=body())).json()
        return (await c.post("/v1/vehicles", headers=auth("a"), json={**body(), **change}),
                await c.patch(f"/v1/vehicles/{v['id']}", headers=auth("a"), json={"version": 1, **change}))

    created, patched = call(login, steps)
    for response in (created, patched):
        assert (response.status_code, code_of(response)) == (422, "validation_failed"), response.text
    assert _sql(scratch.db_admin, "SELECT count(*), max(version) FROM carvis.vehicles", fetch=True) == [(1, 1)]


@pytest.mark.parametrize("change", [
    {"make": "F\ud800d"},
    {"model": "X\udfff"},
    {"attributes": {"engine": {"state": "known", "value": "3.0\ud800 L"}}},
    {"attributes": None},
    {"year": None},
])
def test_unstorable_text_and_explicit_nulls_are_refused_everywhere(scratch, login, change):
    """Round 5 (input class): lone surrogates and explicit nulls are 422 on create and PATCH, never 500 or a
    silent version bump."""
    import json as _json

    async def steps(c, _):
        v = (await c.post("/v1/vehicles", headers=auth("a"), json=body())).json()
        payload_create = _json.dumps({**body(), **change}).encode()  # surrogates need raw JSON escapes
        payload_patch = _json.dumps({"version": 1, **change}).encode()
        h = {**auth("a"), "Content-Type": "application/json"}
        return (await c.post("/v1/vehicles", headers=h, content=payload_create),
                await c.patch(f"/v1/vehicles/{v['id']}", headers=h, content=payload_patch))

    created, patched = call(login, steps)
    for response in (created, patched):
        assert (response.status_code, code_of(response)) == (422, "validation_failed"), response.text
    assert _sql(scratch.db_admin, "SELECT count(*), max(version) FROM carvis.vehicles", fetch=True) == [(1, 1)]


@pytest.mark.parametrize("route,payload", [("confirm", {"version": 2147483648}), ("restore", {"version": 2147483648}),
                                          ("patch", {"version": 2147483648, "make": "X"})])
def test_versions_beyond_the_database_integer_range_are_422(scratch, login, route, payload):
    """Round 5 (input class): never a database 503 for an out-of-range version."""
    async def steps(c, _):
        v = (await c.post("/v1/vehicles", headers=auth("a"), json=body())).json()
        url = f"/v1/vehicles/{v['id']}"
        if route == "patch":
            return await c.patch(url, headers=auth("a"), json=payload)
        return await c.post(f"{url}/{route}", headers=auth("a"), json=payload)

    response = call(login, steps)
    assert (response.status_code, code_of(response)) == (422, "validation_failed"), response.text


def test_request_schemas_advertise_null_only_where_it_is_accepted():
    """Round 5 (input class): the published schema matches the validators; only a VIN may be null (null clears it)."""
    import json as _json

    import main as _main
    spec = _main.app.openapi()["components"]["schemas"]
    # The only fields whose validators accept null, each with a defined meaning: a VIN null means "no VIN" (create)
    # or "clear the VIN" (PATCH); a decode model_year null means "not given".
    accepts_null = {("VehicleCreate", "vin"), ("VehiclePatch", "vin"), ("DecodeRequest", "model_year")}
    for name in ("AttributesIn", "VehicleCreate", "VehiclePatch", "VersionBody", "DecodeRequest"):
        for field, schema in spec[name]["properties"].items():
            nullable = any(option.get("type") == "null" for option in schema.get("anyOf", []))
            assert nullable == ((name, field) in accepts_null), (name, field, _json.dumps(schema))
    assert spec["VersionBody"]["properties"]["version"]["maximum"] == 2147483647


@pytest.mark.parametrize("change", [{}, {"attributes": {}}, {"make": "Ford"},
                                    {"attributes": {"trim": {"state": "unknown"}}}])
def test_a_patch_that_changes_nothing_keeps_the_version(scratch, login, change):
    """Round 6 (input class): an accepted no-op PATCH writes nothing, so another client's version stays current."""
    async def steps(c, _):
        v = (await c.post("/v1/vehicles", headers=auth("a"), json=body())).json()
        patched = await c.patch(f"/v1/vehicles/{v['id']}", headers=auth("a"), json={"version": 1, **change})
        confirmed = await c.post(f"/v1/vehicles/{v['id']}/confirm", headers=auth("a"), json={"version": 1})
        return patched, confirmed

    patched, confirmed = call(login, steps)
    assert patched.status_code == 200 and patched.json()["version"] == 1, patched.text
    assert confirmed.status_code == 201, confirmed.text
    assert _sql(scratch.db_admin, "SELECT version FROM carvis.vehicles", fetch=True) == [(1,)]


def test_an_exhausted_version_counter_is_422_not_a_database_error(scratch, login):
    """Round 6 (input class): a vehicle at the integer maximum cannot be written again; every write route answers
    422, never a database-caused 503 (the state is unreachable in practice: 2^31 - 1 writes)."""
    top = 2147483647

    async def create(c, _):
        return (await c.post("/v1/vehicles", headers=auth("a"), json=body())).json()["id"]

    vid = call(login, create)
    _sql(scratch.db_admin, "SET session_replication_role = replica",  # bypass the guard to reach the edge state
         f"UPDATE carvis.vehicles SET version = {top}")

    async def writes(c, _):
        url = f"/v1/vehicles/{vid}"
        return (await c.patch(url, headers=auth("a"), json={"version": top, "make": "Ram"}),
                await c.delete(url, headers=auth("a")))

    patched, archived = call(login, writes)
    _sql(scratch.db_admin, "SET session_replication_role = replica",
         "UPDATE carvis.vehicles SET archived_at = now()")

    async def restore(c, _):
        return await c.post(f"/v1/vehicles/{vid}/restore", headers=auth("a"), json={"version": top})

    restored = call(login, restore)
    for response in (patched, archived, restored):
        assert (response.status_code, code_of(response)) == (422, "validation_failed"), response.text


@pytest.mark.parametrize("attribute", [
    {"engine": {"state": "known"}},
    {"engine": {"state": "known", "value": None}},
    {"engine": {"state": "unknown", "value": "3.0 L"}},
    {"engine": {"state": "not_applicable", "value": ""}},
    {"engine": {"state": "guessed"}},
    {"production_date": {"state": "known", "value": "\uff12\uff10\uff11\uff19-03"}},  # full-width digits
    {"production_date": {"state": "known", "value": "2019-3"}},
])
def test_attribute_items_outside_the_published_schema_are_refused_before_the_database(scratch, login, attribute):
    """Round 6 (input class): the item schema and the validator agree; nothing they refuse reaches a CHECK."""
    async def steps(c, _):
        return await c.post("/v1/vehicles", headers=auth("a"), json=body(attributes=attribute))

    response = call(login, steps)
    assert (response.status_code, code_of(response)) == (422, "validation_failed"), response.text
    assert _sql(scratch.db_admin, "SELECT count(*) FROM carvis.vehicles", fetch=True) == [(0,)]


@pytest.mark.parametrize("route,payload", [
    ("create", {"year": "2019", "make": "F", "model": "M"}),
    ("create", {"year": 2019.0, "make": "F", "model": "M"}),
    ("create", {"year": 2019, "make": "F", "model": "M", "attributes": {"trim": {"state": "known", "value": 5}}}),
    ("patch", {"version": "1", "make": "X"}),
    ("patch", {"version": True, "make": "X"}),
    ("confirm", {"version": 1.0}),
    ("decode", {"vin": "1FTFW1E50KFA00000", "model_year": "2019"}),
])
def test_json_types_are_not_coerced(scratch, login, route, payload):
    """Round 6 (input class): the validator accepts exactly the schema's JSON types (C-2)."""
    async def steps(c, _):
        if route == "create":
            return await c.post("/v1/vehicles", headers=auth("a"), json=payload)
        if route == "decode":
            return await c.post("/v1/vehicles/decode", headers=auth("a"), json=payload)
        v = (await c.post("/v1/vehicles", headers=auth("a"), json=body())).json()
        url = f"/v1/vehicles/{v['id']}"
        if route == "patch":
            return await c.patch(url, headers=auth("a"), json=payload)
        return await c.post(f"{url}/confirm", headers=auth("a"), json=payload)

    response = call(login, steps)
    assert (response.status_code, code_of(response)) == (422, "validation_failed"), response.text
    assert _sql(scratch.db_admin, "SELECT count(*), max(version) FROM carvis.vehicles", fetch=True)[0][1] in (None, 1)


@pytest.mark.parametrize("query", ["include_archived=yes", "include_archived=1", "include_archived=on",
                                   "include_archived=True", "limit=5.0", "limit=%2B5", "limit=%205", "limit=5_0",
                                   "limit=05x", "limit=5&limit=6", "include_archived=true&include_archived=false"])
def test_list_query_parameters_are_accepted_only_in_their_published_form(scratch, login, query):
    """Round 7 (input class): a query value outside its published representation is 422, never reinterpreted."""
    async def steps(c, _):
        return await c.get(f"/v1/vehicles?{query}", headers=auth("a"))

    response = call(login, steps)
    assert (response.status_code, code_of(response)) == (422, "validation_failed"), response.text


@pytest.mark.parametrize("query", ["include_archived=true", "include_archived=false", "limit=5", "limit=05"])
def test_list_query_parameters_in_their_published_form_still_work(scratch, login, query):
    async def steps(c, _):
        return await c.get(f"/v1/vehicles?{query}", headers=auth("a"))

    assert call(login, steps).status_code == 200


def test_the_published_contract_states_every_accepted_input():
    """Round 6 (input class): headers the routes read, the attribute union, the production-date pattern and the
    vin_decode rule are all in OpenAPI, with the patterns the handlers enforce."""
    import re as _re

    import main as _main
    from api_v1 import vehicles as module

    spec = _main.app.openapi()
    schemas = spec["components"]["schemas"]
    for path, operations in spec["paths"].items():
        if not path.startswith("/v1/vehicles"):
            continue
        for method, operation in operations.items():
            headers = {p["name"]: p for p in operation.get("parameters", []) if p["in"] == "header"}
            expected = set() if path == "/v1/vehicles/decode" else {"X-Workspace-Id"}
            if operation["operationId"] in ("create_vehicle", "confirm_vehicle"):
                expected.add("Idempotency-Key")
            assert set(headers) == expected, (method, path, sorted(headers))
            assert all(not h.get("required") for h in headers.values())
    workspace = _re.compile(module.WORKSPACE_HEADER_PATTERN)
    key = _re.compile(module.KEY_HEADER_PATTERN)
    sample = "0f8fad5b-d9cb-469f-a165-70867728950e"
    assert workspace.fullmatch(sample) and workspace.fullmatch(sample.upper()) and not workspace.fullmatch(sample[:-1])
    for good in ("a", "A.b_c:d-1", "x" * 128, '"quoted"'):
        assert key.fullmatch(good)
    for bad in ("", "x" * 129, "a b", '"open', 'tail"', '""'):
        assert not key.fullmatch(bad)
    assert schemas["KnownAttribute"]["required"] == ["state", "value"]
    assert set(schemas["AttributeWithoutValue"]["properties"]) == {"state"}
    assert schemas["AttributeWithoutValue"]["additionalProperties"] is False
    date = schemas["KnownProductionDate"]["properties"]["value"]["pattern"]
    assert _re.fullmatch(date, "2019-03") and not _re.fullmatch(date, "\uff12\uff10\uff11\uff19-03")
    for name, field in (("VehicleCreate", "make"), ("VehicleCreate", "model"), ("KnownAttribute", "value")):
        nul = schemas[name]["properties"][field]["pattern"]
        assert nul == "^[^\\u0000]*$", (name, field, nul)  # ECMA-262 form; equivalent Python check below
        assert _re.fullmatch(nul.replace("\\u0000", "\\x00"), "Ford") and not _re.fullmatch(
            nul.replace("\\u0000", "\\x00"), "Fo\x00rd")
    patch_make = schemas["VehiclePatch"]["properties"]["make"]
    assert patch_make["pattern"] == "^[^\\u0000]*$"
    rule = schemas["VehicleCreate"]
    assert rule["if"]["properties"]["source"] == {"const": "vin_decode"} and rule["then"]["required"] == ["vin"]


def test_a_nul_in_a_vin_is_vin_invalid(scratch, login):
    async def steps(c, _):
        return await c.post("/v1/vehicles", headers=auth("a"), json=body(vin="1M8GDM9AXKP04278\u0000"))
    response = call(login, steps)
    assert (response.status_code, code_of(response)) == (422, "vin_invalid")


def test_a_decoded_vehicle_keeps_its_vin(scratch, login):
    """Claude r1 B-1: PATCH cannot clear the VIN of a vin_decode vehicle (provenance of later snapshots)."""
    async def steps(c, _):
        v = (await c.post("/v1/vehicles", headers=auth("a"), json=body(vin=VIN, source="vin_decode"))).json()
        cleared = await c.patch(f"/v1/vehicles/{v['id']}", headers=auth("a"), json={"version": 1, "vin": None})
        changed = await c.patch(f"/v1/vehicles/{v['id']}", headers=auth("a"), json={"version": 1, "vin": VIN2})
        return cleared, changed

    cleared, changed = call(login, steps)
    assert (cleared.status_code, code_of(cleared)) == (422, "validation_failed")
    assert changed.status_code == 200 and changed.json()["vin"] == VIN2


def test_create_replays_and_refuses_a_reused_key(scratch, login):
    async def steps(c, _):
        h = {**auth("a"), "Idempotency-Key": '"8e2b-key:1"'}
        first = await c.post("/v1/vehicles", headers=h, json=body(vin=VIN))
        again = await c.post("/v1/vehicles", headers={**auth("a"), "Idempotency-Key": "8e2b-key:1"},
                             json=body(vin=VIN))
        reused = await c.post("/v1/vehicles", headers=h, json=body(vin=VIN2))
        return first, again, reused

    first, again, reused = call(login, steps)
    assert first.status_code == again.status_code == 201
    assert again.json() == first.json() and again.headers.get("idempotency-replayed") == "true"
    assert "idempotency-replayed" not in first.headers
    assert (reused.status_code, code_of(reused)) == (422, "idempotency_key_reused")
    assert _sql(scratch.db_admin, "SELECT count(*) FROM carvis.vehicles", fetch=True) == [(1,)]


@pytest.mark.parametrize("key", ["", "a b", "x" * 129, '"a\\"b"', "k;param=1", "é"])
def test_malformed_keys_are_refused(scratch, login, key):
    async def steps(c, _):
        headers = [*((k.encode(), v.encode()) for k, v in auth("a").items()),
                   (b"Idempotency-Key", key.encode("utf-8"))]  # raw bytes: httpx would refuse non-ASCII text
        return await c.post("/v1/vehicles", headers=headers, json=body())
    response = call(login, steps)
    assert (response.status_code, code_of(response)) == (422, "validation_failed")


def test_keys_are_scoped_per_workspace_and_user(scratch, login):
    async def steps(c, _):
        await c.get("/v1/me", headers=auth("a"))
        shop = add_shop(scratch, user_id_of(scratch, "a"), "Shop", "owner")
        k = {"Idempotency-Key": "same-key"}
        personal = await c.post("/v1/vehicles", headers={**auth("a"), **k}, json=body(vin=VIN))
        in_shop = await c.post("/v1/vehicles", headers={**auth("a"), **k, "X-Workspace-Id": shop}, json=body(vin=VIN))
        other_user = await c.post("/v1/vehicles", headers={**auth("b"), **k}, json=body(vin=VIN))
        return personal, in_shop, other_user

    responses = call(login, steps)
    assert [r.status_code for r in responses] == [201, 201, 201]
    assert len({r.json()["id"] for r in responses}) == 3
    assert not any(r.headers.get("idempotency-replayed") for r in responses)


def test_a_failed_attempt_stores_nothing_and_a_corrected_retry_succeeds(scratch, login):
    async def steps(c, _):
        await c.post("/v1/vehicles", headers=auth("a"), json=body(vin=VIN))
        h = {**auth("a"), "Idempotency-Key": "retry-1"}
        failed = await c.post("/v1/vehicles", headers=h, json=body(vin=VIN))  # duplicate VIN, 409
        corrected = await c.post("/v1/vehicles", headers=h, json=body(vin=VIN2))
        return failed, corrected

    failed, corrected = call(login, steps)
    assert failed.status_code == 409 and corrected.status_code == 201
    assert _sql(scratch.db_admin, "SELECT count(*), max(fingerprint) IS NOT NULL FROM carvis.idempotency_keys",
                fetch=True) == [(1, True)]


def test_concurrent_requests_with_one_key_have_one_effect(scratch, login):
    async def steps(c, _):
        await c.get("/v1/me", headers=auth("a"))
        h = {**auth("a"), "Idempotency-Key": "burst"}
        return await asyncio.gather(*[c.post("/v1/vehicles", headers=h, json=body(vin=VIN)) for _ in range(4)])

    responses = call(login, steps)
    assert [r.status_code for r in responses] == [201] * 4, [r.text for r in responses]
    assert len({r.json()["id"] for r in responses}) == 1
    assert sum(1 for r in responses if r.headers.get("idempotency-replayed")) == 3
    assert _sql(scratch.db_admin, "SELECT count(*) FROM carvis.vehicles", fetch=True) == [(1,)]


def test_confirm_replays_one_snapshot(scratch, login):
    async def steps(c, _):
        v = (await c.post("/v1/vehicles", headers=auth("a"), json=body())).json()
        h = {**auth("a"), "Idempotency-Key": "confirm-1"}
        url = f"/v1/vehicles/{v['id']}/confirm"
        return await c.post(url, headers=h, json={"version": 1}), await c.post(url, headers=h, json={"version": 1})

    first, again = call(login, steps)
    assert first.status_code == again.status_code == 201 and again.json() == first.json()
    assert _sql(scratch.db_admin, "SELECT count(*) FROM carvis.vehicle_snapshots", fetch=True) == [(1,)]


def test_completed_idempotency_rows_cannot_be_rewritten(scratch, login):
    async def steps(c, _):
        await c.post("/v1/vehicles", headers={**auth("a"), "Idempotency-Key": "fixed"}, json=body())
    call(login, steps)
    a = user_id_of(scratch, "a")
    workspace = _sql(scratch.db_admin, f"SELECT workspace_id::text FROM carvis.idempotency_keys", fetch=True)[0][0]
    from tests.test_b2b1_identity import as_role
    rows = as_role(scratch.db_admin, "carvis_app", ["UPDATE carvis.idempotency_keys SET response = '{}' RETURNING 1"],
                   {"app.user_id": a, "app.workspace_ids": "{" + workspace + "}"}, fetch=True)
    assert rows == []


# --- decode ------------------------------------------------------------------------------------------

class FakeDecoder:
    def __init__(self, outcome):
        self.outcome, self.calls = outcome, []

    async def decode(self, vin, model_year, user):
        self.calls.append((vin, model_year))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


PROPOSAL = vpic.Proposal(VIN, 2019, "Ford", "F-150", {**{n: {"state": "unknown"} for n in vpic.ATTRIBUTES},
                                                      "trim": {"state": "known", "value": "XLT"}},
                         [{"code": "6", "message": "The VIN is incomplete."}])


@pytest.mark.parametrize("outcome,status,code,retryable", [
    (PROPOSAL, 200, None, None),
    (vpic.DecoderUnavailable("timeout"), 503, "decoder_unavailable", True),
    (vpic.RateLimited(), 429, "rate_limited", True),
    (None, 503, "decoder_unavailable", False),
])
def test_decode_route(scratch, login, outcome, status, code, retryable):
    fake = FakeDecoder(outcome) if outcome is not None else None

    async def steps(c, runtime):
        runtime.decoder = fake
        return (await c.post("/v1/vehicles/decode", headers=auth("a"), json={"vin": VIN.lower(), "model_year": 2019}),
                await c.post("/v1/vehicles/decode", headers=auth("a"), json={"vin": "1M8GDM9A1KP042788"}))

    response, invalid = call(login, steps)
    assert response.status_code == status, response.text
    if code is None:
        d = response.json()
        assert d["provisional"] is True and d["provider"] == "nhtsa_vpic" and d["vin"] == VIN
        assert d["proposal"]["attributes"]["trim"] == {"state": "known", "value": "XLT"}
    else:
        assert code_of(response) == code and response.json()["error"]["retryable"] is retryable
    assert (invalid.status_code, code_of(invalid)) == (422, "vin_invalid")
    if fake is not None:
        assert fake.calls == [(VIN, 2019)]  # the invalid VIN never reached the decoder
    assert _sql(scratch.db_admin, "SELECT count(*) FROM carvis.vehicles", fetch=True) == [(0,)]  # nothing persisted
