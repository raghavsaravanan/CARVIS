# ci-shard: db-11
"""M4-8a: the job routes (``/v1/workspaces/{id}/jobs``, ``/v1/jobs/*``, ``/v1/observations/*``, ``/v1/vehicles/{id}/jobs``)
on real PostgreSQL, through the real app with the fake issuer of ``test_b2c_v1_postgres.py`` (no network). The shops and
people are those of ``test_m4_8a_work_orders.py``: shop 1 (owner o, admin a, technicians t and u), shop 2 (owner x,
technician y). Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import uuid

import psycopg
import pytest

import api_v1.jobs as jobs
from api_v1.limits import PerMinute
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2c_v1_api import assert_envelope
from tests.test_b2c_v1_postgres import auth, run
from tests.test_b4_migration import admin, login  # noqa: F401
from tests.test_m4_8a_work_orders import due, head, job, observe, shops, snapshot, started, update, vehicle  # noqa: F401

JOB_KEYS = {"id", "workspace_id", "vehicle_id", "vehicle_snapshot_id", "title", "reference", "assignee_user_id",
            "status", "created_by", "created_at", "started_at", "completed_at", "completed_by", "completion_summary",
            "version", "simulated"}
OBSERVATION_KEYS = {"id", "work_order_id", "author_user_id", "text", "text_available", "created_at", "acknowledged_by",
                    "acknowledged_at", "simulated"}


def call(login, who, method, path, body=None, headers=None, limit=None):
    async def steps(client, runtime, engine):
        if limit is not None:
            runtime.job_limit = limit
        sent = {**auth(f"user-{who}"), **(headers or {})}
        return await client.request(method, path, json=body, headers=sent)
    return run(login, steps)


def calls(login, *requests, limit=None):
    """Several requests on one runtime: ``(who, method, path, body, headers)``."""
    async def steps(client, runtime, engine):
        if limit is not None:
            runtime.job_limit = limit
        answers = []
        for who, method, path, body, headers in requests:
            answers.append(await client.request(method, path, json=body, headers={**auth(f"user-{who}"), **headers}))
        return answers
    return run(login, steps)


def kinds(scratch, job_id) -> list[str]:
    return [r[0] for r in admin(scratch, f"SELECT kind FROM carvis.work_order_events WHERE work_order_id = '{job_id}' "
                                         "ORDER BY at, id")]


def actors(scratch, job_id) -> list[str]:
    return [str(r[0]) for r in admin(scratch, "SELECT actor_user_id FROM carvis.work_order_events "
                                              f"WHERE work_order_id = '{job_id}' ORDER BY at, id")]


# --- the journey -----------------------------------------------------------------------------------------------------

def test_a_technicians_job_from_draft_to_completion_and_its_events(scratch, login, shops):
    p = shops
    created = call(login, "t", "POST", f"/v1/workspaces/{p['s1']}/jobs",
                   {"vehicle_id": p["v1"], "title": "  Front brakes ", "reference": "RO-7", "assignee_user_id": p["u"]})
    assert created.status_code == 201, created.text
    body = created.json()
    assert set(body) == JOB_KEYS
    # Always the technician's own, whatever the body said.
    assert (body["assignee_user_id"], body["created_by"], body["status"], body["title"], body["version"]) == (
        p["t"], p["t"], "scheduled", "Front brakes", 1)
    assert body["simulated"] is False
    job_id = body["id"]
    assert [j["id"] for j in call(login, "t", "GET", f"/v1/workspaces/{p['s1']}/jobs").json()["items"]] == [job_id]
    assert call(login, "u", "GET", f"/v1/workspaces/{p['s1']}/jobs").json()["items"] == []
    assert [j["id"] for j in call(login, "a", "GET", f"/v1/workspaces/{p['s1']}/jobs").json()["items"]] == [job_id]
    snap = snapshot(scratch, p, "t", p["v1"])
    begun = call(login, "t", "POST", f"/v1/jobs/{job_id}/start", {"version": 1, "vehicle_snapshot_id": snap})
    assert begun.status_code == 200, begun.text
    assert (begun.json()["status"], begun.json()["vehicle_snapshot_id"], begun.json()["version"]) == ("in_progress", snap, 2)
    note = call(login, "t", "POST", f"/v1/jobs/{job_id}/observations", {"text": " Pads at 2 mm "})
    assert note.status_code == 201, note.text
    assert set(note.json()) == OBSERVATION_KEYS
    assert (note.json()["text"], note.json()["text_available"], note.json()["acknowledged_by"]) == ("Pads at 2 mm", True, None)
    seen = call(login, "o", "GET", f"/v1/jobs/{job_id}/observations")
    assert [o["id"] for o in seen.json()["items"]] == [note.json()["id"]]
    acked = call(login, "o", "POST", f"/v1/observations/{note.json()['id']}/acknowledge")
    assert acked.status_code == 200 and acked.json()["acknowledged_by"] == p["o"] and acked.json()["acknowledged_at"]
    again = call(login, "a", "POST", f"/v1/observations/{note.json()['id']}/acknowledge")
    assert again.status_code == 200 and again.json()["acknowledged_by"] == p["o"]  # once
    for unconfirmed in ({"version": 2}, {"version": 2, "confirmed": False}, {"version": 2, "confirmed": "true"}):
        assert_envelope(call(login, "t", "POST", f"/v1/jobs/{job_id}/complete", unconfirmed), 422, "validation_failed")
    done = call(login, "t", "POST", f"/v1/jobs/{job_id}/complete",
                {"version": 2, "confirmed": True, "summary": " Pads and rotors replaced "})
    assert done.status_code == 200, done.text
    assert (done.json()["status"], done.json()["completed_by"], done.json()["completion_summary"]) == (
        "completed", p["t"], "Pads and rotors replaced")
    history = call(login, "o", "GET", f"/v1/vehicles/{p['v1']}/jobs", headers={"X-Workspace-Id": p["s1"]})
    assert [j["id"] for j in history.json()["items"]] == [job_id]
    reopened = call(login, "o", "POST", f"/v1/jobs/{job_id}/reopen", {"version": 3})
    assert reopened.status_code == 200
    assert (reopened.json()["status"], reopened.json()["completion_summary"], reopened.json()["completed_by"],
            reopened.json()["version"]) == ("in_progress", None, None, 4)
    cancelled = call(login, "o", "PATCH", f"/v1/jobs/{job_id}", {"version": 4, "status": "cancelled"})
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    # One event for every change, by whoever made it; none for the repeated acknowledgment.
    assert kinds(scratch, job_id) == ["created", "started", "observation_sent", "observation_acknowledged", "completed",
                                      "reopened", "cancelled"]
    assert actors(scratch, job_id) == [p["t"], p["t"], p["t"], p["o"], p["t"], p["o"], p["o"]]


def test_a_manager_assigns_and_unassigns_and_events_follow(scratch, login, shops):
    p = shops
    made = call(login, "o", "POST", f"/v1/workspaces/{p['s1']}/jobs", {"vehicle_id": p["v1"], "title": "Oil"})
    assert made.status_code == 201 and made.json()["assignee_user_id"] is None
    job_id = made.json()["id"]
    given = call(login, "a", "PATCH", f"/v1/jobs/{job_id}", {"version": 1, "assignee_user_id": p["u"]})
    assert given.status_code == 200 and given.json()["assignee_user_id"] == p["u"] and given.json()["version"] == 2
    same = call(login, "a", "PATCH", f"/v1/jobs/{job_id}", {"version": 2, "assignee_user_id": p["u"]})
    assert same.json()["version"] == 2  # nothing changed: no new version, no event
    none = call(login, "o", "PATCH", f"/v1/jobs/{job_id}", {"version": 2, "assignee_user_id": None})
    assert none.status_code == 200 and none.json()["assignee_user_id"] is None
    assert kinds(scratch, job_id) == ["created", "assigned", "assigned"]


# --- the role table: each row's refusals -----------------------------------------------------------------------------

def test_reading_a_technician_sees_only_its_jobs_and_nobody_sees_another_shops(scratch, login, shops):
    p = shops
    mine, loose = job(scratch, p, "o", "t"), job(scratch, p, "o")
    for who in ("u", "x", "y"):
        for path in (f"/v1/jobs/{mine}", f"/v1/jobs/{mine}/observations"):
            assert_envelope(call(login, who, "GET", path), 404, "not_found")
    assert_envelope(call(login, "t", "GET", f"/v1/jobs/{loose}"), 404, "not_found")
    assert call(login, "t", "GET", f"/v1/jobs/{mine}").json()["id"] == mine
    assert call(login, "a", "GET", f"/v1/jobs/{loose}").json()["id"] == loose
    for who, workspace in (("x", p["s1"]), ("t", p["s2"]), ("t", p["pt"]), ("t", str(uuid.uuid4())), ("t", "nope")):
        assert_envelope(call(login, who, "GET", f"/v1/workspaces/{workspace}/jobs"), 404, "not_found")
        assert_envelope(call(login, who, "POST", f"/v1/workspaces/{workspace}/jobs",
                             {"vehicle_id": p["vp"], "title": "x"}), 404, "not_found")
    assert_envelope(call(login, "t", "GET", "/v1/jobs/not-a-uuid"), 404, "not_found")


def test_assign_and_cancel_are_refused_to_a_technician_but_its_own_draft(scratch, login, shops):
    p = shops
    given = job(scratch, p, "o", "t")
    assert_envelope(call(login, "t", "PATCH", f"/v1/jobs/{given}", {"version": 1, "assignee_user_id": p["u"]}), 403,
                    "forbidden")
    assert_envelope(call(login, "t", "PATCH", f"/v1/jobs/{given}", {"version": 1, "status": "cancelled"}), 403,
                    "forbidden")
    draft = job(scratch, p, "t", "t")
    assert call(login, "t", "PATCH", f"/v1/jobs/{draft}", {"version": 1, "status": "cancelled"}).json()["status"] == \
        "cancelled"
    begun = job(scratch, p, "t", "t")
    update(scratch, p, "t", begun, f"status = 'in_progress', vehicle_snapshot_id = '{snapshot(scratch, p, 't', p['v1'])}'")
    assert_envelope(call(login, "t", "PATCH", f"/v1/jobs/{begun}", {"version": 2, "status": "cancelled"}), 403,
                    "forbidden")
    for body in ({"version": 1}, {"version": 1, "status": "cancelled", "assignee_user_id": None},
                 {"version": 1, "status": "completed"}, {"version": 1, "status": None}, {"version": "1", "status": "cancelled"},
                 {"version": 1, "assignee_user_id": "nobody"}, {"version": 1, "title": "x"}):
        assert_envelope(call(login, "o", "PATCH", f"/v1/jobs/{given}", body), 422, "validation_failed")
    assert_envelope(call(login, "o", "PATCH", f"/v1/jobs/{given}", {"version": 1, "assignee_user_id": p["y"]}), 422,
                    "assignee_invalid")
    assert_envelope(call(login, "o", "PATCH", f"/v1/jobs/{draft}", {"version": 2, "assignee_user_id": p["u"]}), 409,
                    "job_state_conflict")


def test_start_is_the_assignees_with_a_current_snapshot_of_that_vehicle(scratch, login, shops):
    p = shops
    job_id = job(scratch, p, "o", "t")
    good = snapshot(scratch, p, "t", p["v1"])
    assert_envelope(call(login, "o", "POST", f"/v1/jobs/{job_id}/start", {"version": 1, "vehicle_snapshot_id": good}),
                    403, "forbidden")
    for foreign in (snapshot(scratch, p, "t", p["v1b"]), snapshot(scratch, p, "x", p["v2"]), str(uuid.uuid4())):
        assert_envelope(call(login, "t", "POST", f"/v1/jobs/{job_id}/start",
                             {"version": 1, "vehicle_snapshot_id": foreign}), 409, "snapshot_mismatch")
    _sql(scratch.db_admin, f"UPDATE carvis.vehicles SET model = 'F-250' WHERE id = '{p['v1']}'")
    assert_envelope(call(login, "t", "POST", f"/v1/jobs/{job_id}/start", {"version": 1, "vehicle_snapshot_id": good}),
                    409, "snapshot_stale")
    assert_envelope(call(login, "t", "POST", f"/v1/jobs/{job_id}/start", {"version": 7, "vehicle_snapshot_id": good}),
                    409, "job_version_conflict")
    fresh = snapshot(scratch, p, "t", p["v1"], version=2)
    assert call(login, "t", "POST", f"/v1/jobs/{job_id}/start", {"version": 1, "vehicle_snapshot_id": fresh}).status_code \
        == 200
    assert_envelope(call(login, "t", "POST", f"/v1/jobs/{job_id}/start", {"version": 2, "vehicle_snapshot_id": fresh}),
                    409, "job_state_conflict")
    assert kinds(scratch, job_id) == ["started"]  # refusals leave no event


def test_observations_complete_and_reopen_refusals(scratch, login, shops):
    p = shops
    scheduled = job(scratch, p, "o", "t")
    assert_envelope(call(login, "t", "POST", f"/v1/jobs/{scheduled}/observations", {"text": "x"}), 409,
                    "job_state_conflict")
    assert_envelope(call(login, "t", "POST", f"/v1/jobs/{scheduled}/complete", {"version": 1, "confirmed": True}), 409,
                    "job_state_conflict")
    begun = started(scratch, p, "t")
    assert_envelope(call(login, "o", "POST", f"/v1/jobs/{begun}/observations", {"text": "x"}), 403, "forbidden")
    for body in ({"text": ""}, {"text": "   "}, {"text": "x" * 501}, {"text": "a\x00b"}, {"text": "x", "turn_id": "y"},
                 {"text": "x", "conversation_id": "y"}):
        assert_envelope(call(login, "t", "POST", f"/v1/jobs/{begun}/observations", body), 422, "validation_failed")
    note = observe(scratch, p, "t", begun)
    assert_envelope(call(login, "t", "POST", f"/v1/observations/{note}/acknowledge"), 403, "forbidden")
    assert_envelope(call(login, "x", "POST", f"/v1/observations/{note}/acknowledge"), 404, "not_found")
    assert_envelope(call(login, "t", "POST", f"/v1/jobs/{begun}/complete", {"version": 1, "confirmed": True}), 409,
                    "job_version_conflict")
    assert_envelope(call(login, "t", "POST", f"/v1/jobs/{begun}/reopen", {"version": 2}), 409, "job_state_conflict")
    assert_envelope(call(login, "t", "POST", f"/v1/jobs/{begun}/complete",
                         {"version": 2, "confirmed": True, "summary": "x" * 1001}), 422, "validation_failed")
    assert call(login, "o", "POST", f"/v1/jobs/{begun}/complete", {"version": 2, "confirmed": True}).json()[
        "completed_by"] == p["o"]  # a manager completes another's job, as itself
    for body in ({"version": 3, "confirmed": True}, {"version": 3, "confirmed": True, "summary": "again"}):
        assert_envelope(call(login, "o", "POST", f"/v1/jobs/{begun}/complete", body), 409, "job_state_conflict")
    assert_envelope(call(login, "t", "POST", f"/v1/jobs/{begun}/reopen", {"version": 2}), 409, "job_version_conflict")


def test_create_refusals(scratch, login, shops):
    p = shops
    for vehicle_id in (p["v2"], p["vp"], str(uuid.uuid4())):
        assert_envelope(call(login, "o", "POST", f"/v1/workspaces/{p['s1']}/jobs", {"vehicle_id": vehicle_id, "title": "x"}),
                        404, "not_found")
    assert_envelope(call(login, "o", "POST", f"/v1/workspaces/{p['s1']}/jobs",
                         {"vehicle_id": p["v1"], "title": "x", "assignee_user_id": p["y"]}), 422, "assignee_invalid")
    for body in ({"vehicle_id": p["v1"], "title": ""}, {"vehicle_id": p["v1"], "title": "x" * 121},
                 {"vehicle_id": p["v1"], "title": "x", "reference": "r" * 41}, {"vehicle_id": p["v1"]},
                 {"vehicle_id": p["v1"], "title": "x", "workspace_id": p["s2"]},
                 {"vehicle_id": p["v1"], "title": "x", "created_by": p["o"]}, {"vehicle_id": "x", "title": "x"}):
        assert_envelope(call(login, "o", "POST", f"/v1/workspaces/{p['s1']}/jobs", body), 422, "validation_failed")
    _sql(scratch.db_admin, f"UPDATE carvis.vehicles SET archived_at = now() WHERE id = '{p['v1b']}'")
    assert_envelope(call(login, "t", "POST", f"/v1/workspaces/{p['s1']}/jobs", {"vehicle_id": p["v1b"], "title": "x"}),
                    409, "vehicle_archived")
    assert admin(scratch, "SELECT count(*) FROM carvis.work_orders") == [(0,)]


# --- keys, limits, purge, simulation, history ------------------------------------------------------------------------

def test_creates_replay_with_the_same_key_and_refuse_a_reused_one(scratch, login, shops):
    p = shops
    key = {"Idempotency-Key": "job-1"}
    path, body = f"/v1/workspaces/{p['s1']}/jobs", {"vehicle_id": p["v1"], "title": "Brakes"}
    first, second, other = calls(login, ("t", "POST", path, body, key), ("t", "POST", path, body, key),
                                 ("t", "POST", path, {**body, "title": "Other"}, key))
    assert first.status_code == second.status_code == 201 and first.json() == second.json()
    assert second.headers.get("idempotency-replayed") == "true"
    assert_envelope(other, 422, "idempotency_key_reused")
    assert admin(scratch, "SELECT count(*) FROM carvis.work_orders") == [(1,)]
    begun = started(scratch, p, "t")
    one, two = calls(login, ("t", "POST", f"/v1/jobs/{begun}/observations", {"text": "Leak"}, key),
                     ("t", "POST", f"/v1/jobs/{begun}/observations", {"text": "Leak"}, key))
    assert one.json() == two.json() and admin(scratch, "SELECT count(*) FROM carvis.observations") == [(1,)]
    assert kinds(scratch, begun) == ["observation_sent"]  # one, for the first request only


def test_job_writes_are_rate_limited_per_user(scratch, login, shops):
    p = shops
    job_id = job(scratch, p, "o", "t")
    first, second, read = calls(
        login, ("o", "PATCH", f"/v1/jobs/{job_id}", {"version": 1, "assignee_user_id": p["u"]}, {}),
        ("o", "PATCH", f"/v1/jobs/{job_id}", {"version": 2, "assignee_user_id": p["t"]}, {}),
        ("o", "GET", f"/v1/jobs/{job_id}", None, {}), limit=PerMinute(1))
    assert first.status_code == 200 and read.status_code == 200
    assert_envelope(second, 429, "rate_limited")


def test_purged_text_reads_as_unavailable_and_the_rows_stay(scratch, login, shops):
    p = shops
    begun = started(scratch, p, "t")
    note = observe(scratch, p, "t", begun, "Cracked hose")
    update(scratch, p, "t", begun, "status = 'completed', completion_summary = 'Hose replaced'")
    due(scratch, p["t"])
    _sql(scratch.db_admin, f"SET ROLE carvis_app; SELECT set_config('app.user_id', '{p['o']}', false); "
                           f"SELECT carvis.purge_account('{p['t']}')")
    item = call(login, "o", "GET", f"/v1/jobs/{begun}/observations").json()["items"][0]
    assert (item["id"], item["text"], item["text_available"], item["author_user_id"]) == (note, None, False, p["t"])
    read = call(login, "o", "GET", f"/v1/jobs/{begun}").json()
    assert (read["completion_summary"], read["assignee_user_id"], read["completed_by"]) == (None, None, p["t"])
    assert kinds(scratch, begun) == []  # the helpers wrote no events; the purge removed none either


def test_a_simulated_shops_jobs_read_as_simulated(scratch, login, shops):
    p = shops
    sim = str(uuid.uuid4())
    _sql(scratch.db_admin, "BEGIN", f"INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES ('{sim}', 'shop', "
                                    "'Sim', true)", f"INSERT INTO carvis.memberships VALUES ('{sim}', '{p['o']}', 'owner')",
         "COMMIT")
    car = str(admin(scratch, f"INSERT INTO carvis.vehicles (workspace_id, year, make, model) VALUES ('{sim}', 2020, "
                             "'simmotors', 'sim_one') RETURNING id")[0][0])
    made = call(login, "o", "POST", f"/v1/workspaces/{sim}/jobs", {"vehicle_id": car, "title": "Sim"})
    assert made.status_code == 201 and made.json()["simulated"] is True
    assert call(login, "o", "GET", f"/v1/workspaces/{sim}/jobs").json()["items"][0]["simulated"] is True
    real = call(login, "o", "POST", f"/v1/workspaces/{p['s1']}/jobs", {"vehicle_id": p["v1"], "title": "Real"})
    assert real.json()["simulated"] is False


def test_service_history_is_completed_jobs_the_caller_may_read(scratch, login, shops):
    p = shops
    mine, theirs, open_job = started(scratch, p, "t"), started(scratch, p, "u"), started(scratch, p, "t")
    for done in (mine, theirs):
        update(scratch, p, "o", done, "status = 'completed'")
    path, ws = f"/v1/vehicles/{p['v1']}/jobs", {"X-Workspace-Id": p["s1"]}
    assert [j["id"] for j in call(login, "t", "GET", path, headers=ws).json()["items"]] == [mine]
    assert {j["id"] for j in call(login, "o", "GET", path, headers=ws).json()["items"]} == {mine, theirs}
    assert open_job not in str(call(login, "o", "GET", path, headers=ws).json())
    assert_envelope(call(login, "x", "GET", path, headers={"X-Workspace-Id": p["s2"]}), 404, "not_found")
    assert_envelope(call(login, "t", "GET", path), 404, "not_found")  # the personal workspace has no such vehicle
    page = call(login, "o", "GET", path + "?limit=1", headers=ws).json()
    rest = call(login, "o", "GET", path + f"?limit=1&cursor={page['next_cursor']}", headers=ws).json()
    assert len(page["items"]) == len(rest["items"]) == 1 and rest["next_cursor"] is None


def test_a_manager_reaches_no_conversation_through_jobs(scratch, login, shops):
    """The job and observation answers carry no conversation, call or transcript field, and a manager's history of the
    shop does not show the technician's conversation."""
    p = shops
    begun = started(scratch, p, "t")
    snap = admin(scratch, f"SELECT vehicle_snapshot_id::text FROM carvis.work_orders WHERE id = '{begun}'")[0][0]
    talk = call(login, "t", "POST", "/v1/conversations", {"vehicle_snapshot_id": snap}, headers={"X-Workspace-Id": p["s1"]})
    assert talk.status_code == 201, talk.text
    observe(scratch, p, "t", begun)
    assert set(call(login, "o", "GET", f"/v1/jobs/{begun}").json()) == JOB_KEYS
    assert set(call(login, "o", "GET", f"/v1/jobs/{begun}/observations").json()["items"][0]) == OBSERVATION_KEYS
    assert call(login, "o", "GET", "/v1/conversations", headers={"X-Workspace-Id": p["s1"]}).json()["items"] == []
    assert_envelope(call(login, "o", "GET", f"/v1/conversations/{talk.json()['id']}",
                         headers={"X-Workspace-Id": p["s1"]}), 404, "not_found")


def test_each_statement_alone_keeps_unreadable_jobs_out(scratch, login, shops):
    """Without row-level security (the superuser) the application's own filter still shows a technician only its jobs
    and nobody another shop's (defense in depth: each layer is tested on its own)."""
    p = shops
    mine, loose = started(scratch, p, "t"), job(scratch, p, "o")
    note = observe(scratch, p, "t", mine)
    with psycopg.connect(scratch.db_admin) as conn:
        def ids(statement, **params):
            return {str(r[0]) for r in conn.execute(_driver(statement), params)}
        for who, expected in (("t", {mine}), ("u", set()), ("x", set()), ("o", {mine, loose})):
            u = uuid.UUID(p[who])
            assert ids(jobs.LIST_JOBS.format(after=""), ws=uuid.UUID(p["s1"]), u=u, rows=10) == expected, who
            assert ids(jobs.GET_JOB, id=uuid.UUID(loose), u=u) == expected & {loose}, who
            assert ids(jobs.GET_JOB, id=uuid.UUID(mine), u=u) == expected & {mine}, who
            assert ids(jobs.LIST_OBSERVATIONS.format(after=""), job=uuid.UUID(mine), u=u, rows=10) == (
                {note} if mine in expected else set()), who
            assert ids(jobs.GET_OBSERVATION, id=uuid.UUID(note), u=u) == ({note} if mine in expected else set()), who
        update(scratch, p, "o", mine, "status = 'completed'")
        for who, expected in (("t", {mine}), ("u", set()), ("x", set())):
            assert ids(jobs.VEHICLE_JOBS.format(after=""), ws=uuid.UUID(p["s1"]), vehicle=uuid.UUID(p["v1"]),
                       u=uuid.UUID(p[who]), rows=10) == expected, who
        assert ids(jobs.SHOP, u=uuid.UUID(p["x"]), ws=uuid.UUID(p["s1"])) == set()


def _driver(statement: str) -> str:
    """``:name`` parameters as psycopg's ``%(name)s``."""
    import re
    return re.sub(r"(?<![:\w]):([a-z_]+)", r"%(\1)s", statement)
