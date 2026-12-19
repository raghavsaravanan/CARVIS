# ci-shard: db-11
"""M4-2: ``GET /v1/coverage`` and the ``simulated`` marker of ``GET /v1/workspaces``, through the real app on PostgreSQL.

User a owns two synthetic shops and has a real personal workspace. The first shop holds one servable subject (a published
wheel nut torque) beside a pending, a rejected, a withdrawn and a quarantined subject, two published records that disagree on
one subject, a published subject beside a verified record of it, a published warning, and a published subject whose right has ended. The second shop holds one
published subject of its own. The personal workspace's scopes (its own and the global one) are empty.
"""
from __future__ import annotations

import psycopg
import pytest

from db.roles import PUBLISHER_ROLE, REVIEWER_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import ensure
from tests.test_b4_migration import login  # noqa: F401
from tests.test_b6_history import get, headers
from tests.test_b7a2_decisions import REVIEWER, PUBLISHER, Brain
from tests.test_b7a_knowledge import add_source
from tests.test_b7d_scope import Shelf

HEAD = "0022_shops_invitations"  # GET /v1/workspaces reads 0022's demonstration marker (M4-8b)
WHEEL = {"component": "wheel_fastener", "operation": "installation", "property": "torque", "axle": None, "side": None,
         "level": None, "depth": None}
SIM_ONE = {"make": "simmotors", "model": "sim_one", "year_from": 2020, "year_to": 2022, "trim": None, "engine": None,
           "transmission": None, "drivetrain": None, "wheel_size": None, "market": None, "production_from": None,
           "production_to": None, "production_plant": None}


@pytest.fixture
def head(scratch, migrator):  # noqa: F811
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def shops(scratch, login):  # noqa: F811
    urls = {}
    for name, role in ((REVIEWER, REVIEWER_ROLE), (PUBLISHER, PUBLISHER_ROLE)):
        urls[name] = scratch.login(name)
        _sql(scratch.admin, f"GRANT {role} TO {name} WITH INHERIT TRUE, SET FALSE")
    a = str(ensure(login, "user-a")[1][0])
    brain = Brain(scratch, urls, {"a": a})
    try:
        brain.wait(0)
        mine, other = Shelf(brain), Shelf(brain)
        mine.add()
        mine.add(state="pending", component="oil_drain_plug")
        mine.add(state="rejected", component="camber_fastener")
        mine.add(state="withdrawn", component="intake_manifold_fastener")
        mine.add(state="quarantined", component="oil_filter")
        mine.many([mine.text(value=50, component="engine_oil"), mine.text(value=60, component="engine_oil")])
        mine.add(operation="inspection")  # published, beside a verified record of the same subject
        mine.add(state="verified", value=120, operation="inspection")
        mine.add(kind="warning")  # servable, but a warning is not something a question asks for
        with psycopg.connect(brain.url) as conn:
            ended = add_source(conn, mine.scope, True, label="9", sha="c" * 64)
        mine.add(component="suspension_height", source=ended)
        brain.apply(REVIEWER, {"decision": "end_rights", "document": ended["document"]})
        other.add(component="oil_drain_plug")
        brain.apply(REVIEWER)
        personal = brain.rows("SELECT id FROM carvis.workspaces WHERE personal_owner_user_id = %s", a)[0][0]
        yield mine.shop, other.shop, str(personal)
    finally:
        brain.close()


def coverage(login, workspace=None, who="a"):  # noqa: F811
    (response,) = get(login, ("/v1/coverage", headers(who, workspace)))
    return response


def test_only_the_servable_subjects_of_the_selected_workspace(shops, login):  # noqa: F811
    mine, other, personal = shops
    found = coverage(login, mine)
    assert found.status_code == 200 and found.headers["cache-control"] == "no-store", found.text
    assert found.json() == {"items": [{"vehicle": SIM_ONE, "kind": "specification", "subject": WHEEL, "simulated": True}]}
    theirs = coverage(login, other).json()["items"]
    assert [(i["subject"]["component"], i["simulated"]) for i in theirs] == [("oil_drain_plug", True)]
    assert coverage(login, personal).json() == {"items": []}  # a real workspace: its scopes hold nothing; empty is valid
    assert coverage(login).json() == {"items": []}  # no header: the personal workspace


def test_the_workspace_comes_from_the_caller_only(shops, login):  # noqa: F811
    mine, _, _ = shops
    ensure(login, "user-b")
    assert coverage(login, mine, who="b").status_code == 404  # not b's workspace
    assert coverage(login, "not-a-uuid").status_code == 422
    (unauthenticated,) = get(login, ("/v1/coverage", {}))
    assert unauthenticated.status_code == 401
    (ignored,) = get(login, ("/v1/coverage", headers("b"), {"workspace_id": mine}))
    assert ignored.json() == {"items": []}


def test_workspaces_say_which_are_simulated(shops, login):  # noqa: F811
    mine, other, personal = shops
    (response,) = get(login, ("/v1/workspaces", headers("a")))
    assert response.status_code == 200, response.text
    assert {i["id"]: i["simulated"] for i in response.json()["items"]} == {mine: True, other: True, personal: False}
