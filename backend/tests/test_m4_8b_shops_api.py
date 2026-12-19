# ci-shard: db-9
"""M4-8b: ``POST /v1/workspaces``, ``GET/POST /v1/workspaces/{id}/invitations``, ``DELETE /v1/invitations/{id}`` and
``POST /v1/invitations/accept`` on real PostgreSQL, through the real app with the fake issuer of
``test_b2c_v1_postgres.py`` (no network). The people of ``test_m4_8b_shops.py``: shop 1 (owner o, admin a, technicians t
and u), shop 2 (owner x, technician y), n in no shop, f the owner of fixture shop fx. Same server requirements as
``test_b1_migrations.py``.
"""
from __future__ import annotations

import json
import logging
import secrets

from api_v1.limits import PerMinute
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2c_v1_api import assert_envelope
from tests.test_b2c_v1_postgres import auth, run
from tests.test_b4_migration import admin, login  # noqa: F401
from tests.test_m4_8a_work_orders import shops as _shops  # noqa: F401
from tests.test_m4_8b_shops import head, people  # noqa: F401

WORKSPACE_KEYS = {"id", "kind", "name", "role", "created_at", "simulated", "demonstration"}
INVITATION_KEYS = {"id", "workspace_id", "role", "status", "created_by", "created_at", "expires_at", "revoked_at",
                   "accepted_by", "accepted_at", "simulated"}


def unavailable(response, reason: str) -> None:
    """409 invitation_unavailable with its server-chosen reason (the envelope plus ``details``)."""
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "invitation_unavailable" and error["details"] == {"reason": reason}
    assert response.headers["cache-control"] == "no-store"


def calls(login, *requests, limit=None):
    """Several requests on one runtime: ``(who, method, path, body, headers)``."""
    async def steps(client, runtime, engine):
        if limit is not None:
            runtime.shop_limit = limit
        answers = []
        for who, method, path, body, headers in requests:
            answers.append(await client.request(method, path, json=body, headers={**auth(f"user-{who}"), **headers}))
        return answers
    return run(login, steps)


def call(login, who, method, path, body=None, headers=None, limit=None):
    return calls(login, (who, method, path, body, headers or {}), limit=limit)[0]


def invitation(login, who, workspace):
    made = call(login, who, "POST", f"/v1/workspaces/{workspace}/invitations")
    assert made.status_code == 201, made.text
    return made.json()


# --- POST /v1/workspaces -------------------------------------------------------------------------------------------

def test_creating_a_real_and_a_demonstration_shop(scratch, login, people):
    p = people
    real = call(login, "n", "POST", "/v1/workspaces", {"name": " Garage ", "simulated": False})
    demo = call(login, "n", "POST", "/v1/workspaces", {"name": "Practice", "simulated": True})
    assert real.status_code == demo.status_code == 201, (real.text, demo.text)
    assert set(real.json()) == WORKSPACE_KEYS
    assert (real.json()["name"], real.json()["role"], real.json()["simulated"], real.json()["demonstration"]) == (
        "Garage", "owner", False, False)
    assert (demo.json()["kind"], demo.json()["simulated"], demo.json()["demonstration"]) == ("shop", True, True)
    listed = {w["id"]: w for w in call(login, "n", "GET", "/v1/workspaces").json()["items"]}
    assert listed[demo.json()["id"]]["demonstration"] is True and listed[p["pn"]]["demonstration"] is False
    assert all(set(w) == WORKSPACE_KEYS for w in listed.values())
    for body in ({"name": "", "simulated": True}, {"name": "X"}, {"name": "X", "simulated": "true"},
                 {"name": "X", "simulated": True, "owner_user_id": p["o"]}):
        assert_envelope(call(login, "n", "POST", "/v1/workspaces", body), 422, "validation_failed")


def test_a_fourth_demonstration_shop_is_refused(scratch, login, people):
    answers = calls(login, *[("n", "POST", "/v1/workspaces", {"name": f"D{i}", "simulated": True}, {})
                             for i in range(4)])
    assert [a.status_code for a in answers[:3]] == [201] * 3
    assert_envelope(answers[3], 409, "demonstration_limit")


def test_creation_replays_with_the_same_key_and_is_rate_limited(scratch, login, people):
    p = people
    key = {"Idempotency-Key": "shop-1"}
    first, again, other = calls(login, ("n", "POST", "/v1/workspaces", {"name": "A", "simulated": True}, key),
                                ("n", "POST", "/v1/workspaces", {"name": "A", "simulated": True}, key),
                                ("n", "POST", "/v1/workspaces", {"name": "B", "simulated": True}, key))
    assert first.status_code == again.status_code == 201 and again.headers["Idempotency-Replayed"] == "true"
    assert again.json() == first.json()
    assert_envelope(other, 422, "idempotency_key_reused")
    assert admin(scratch, f"SELECT count(*) FROM carvis.memberships WHERE user_id = '{p['n']}'") == [(2,)]
    one, two = calls(login, ("n", "POST", "/v1/workspaces", {"name": "C", "simulated": False}, {}),
                     ("n", "POST", "/v1/workspaces", {"name": "D", "simulated": False}, {}), limit=PerMinute(1))
    assert one.status_code == 201
    assert_envelope(two, 429, "rate_limited")


# --- invitations: who may do what ----------------------------------------------------------------------------------

def test_invitation_routes_are_for_the_shops_managers(scratch, login, people):
    p = people
    for who in "oa":
        assert invitation(login, who, p["s1"])["workspace_id"] == p["s1"]
    for method in ("GET", "POST"):
        assert_envelope(call(login, "t", method, f"/v1/workspaces/{p['s1']}/invitations"), 403, "forbidden")
        assert_envelope(call(login, "x", method, f"/v1/workspaces/{p['s1']}/invitations"), 404, "not_found")
        assert_envelope(call(login, "n", method, f"/v1/workspaces/{p['pn']}/invitations"), 404, "not_found")
        assert_envelope(call(login, "o", method, "/v1/workspaces/not-a-uuid/invitations"), 404, "not_found")
    assert_envelope(call(login, "f", "POST", f"/v1/workspaces/{p['fx']}/invitations"), 403, "forbidden")
    listed = call(login, "o", "GET", f"/v1/workspaces/{p['s1']}/invitations").json()["items"]
    assert len(listed) == 2 and all(set(i) == INVITATION_KEYS and i["status"] == "pending" for i in listed)
    assert call(login, "x", "GET", f"/v1/workspaces/{p['s2']}/invitations").json()["items"] == []


def test_the_token_is_returned_once_and_never_stored(scratch, login, people, caplog):
    p = people
    caplog.set_level(logging.DEBUG)
    made = invitation(login, "o", p["s1"])
    token = made["token"]
    assert set(made) == INVITATION_KEYS | {"token", "link"} and made["link"] == f"carvis://invite/{token}"
    assert len(token) == 43 and made["role"] == "member" and made["status"] == "pending"
    listed = call(login, "o", "GET", f"/v1/workspaces/{p['s1']}/invitations")
    assert token not in listed.text and "token" not in listed.json()["items"][0]
    dump = json.dumps([[str(c) for c in r] for r in admin(scratch, "SELECT * FROM carvis.invitations")])
    assert token not in dump
    assert admin(scratch, "SELECT count(*) FROM carvis.idempotency_keys WHERE response::text LIKE "
                          f"'%{token}%'") == [(0,)]
    joined = call(login, "n", "POST", "/v1/invitations/accept", {"token": token})
    assert joined.status_code == 200 and joined.json()["id"] == p["s1"] and joined.json()["role"] == "member"
    assert token not in caplog.text


def test_revoke_then_accept_is_refused_and_a_technician_cannot_revoke(scratch, login, people):
    p = people
    made = invitation(login, "o", p["s1"])
    assert_envelope(call(login, "t", "DELETE", f"/v1/invitations/{made['id']}"), 404, "not_found")
    assert_envelope(call(login, "x", "DELETE", f"/v1/invitations/{made['id']}"), 404, "not_found")
    revoked = call(login, "a", "DELETE", f"/v1/invitations/{made['id']}")
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked" and revoked.json()["revoked_at"]
    assert call(login, "o", "DELETE", f"/v1/invitations/{made['id']}").json() == revoked.json()
    refused = call(login, "n", "POST", "/v1/invitations/accept", {"token": made["token"]})
    unavailable(refused, "revoked")


def test_accept_refuses_used_unknown_expired_and_existing_members(scratch, login, people):
    p = people
    made = invitation(login, "o", p["s1"])
    assert call(login, "n", "POST", "/v1/invitations/accept", {"token": made["token"]}).status_code == 200
    used = call(login, "y", "POST", "/v1/invitations/accept", {"token": made["token"]})
    unavailable(used, "used")
    unavailable(call(login, "o", "DELETE", f"/v1/invitations/{made['id']}"), "used")
    assert_envelope(call(login, "y", "POST", "/v1/invitations/accept", {"token": secrets.token_urlsafe(32)}),
                    404, "not_found")
    assert_envelope(call(login, "y", "POST", "/v1/invitations/accept", {"token": "short"}), 422, "validation_failed")
    member = invitation(login, "o", p["s1"])
    assert_envelope(call(login, "t", "POST", "/v1/invitations/accept", {"token": member["token"]}), 409,
                    "already_member")
    expired = invitation(login, "o", p["s1"])
    _sql(scratch.db_admin, f"UPDATE carvis.invitations SET created_at = now() - interval '169 hours', "
                           f"expires_at = now() - interval '1 hour' WHERE id = '{expired['id']}'")
    late = call(login, "y", "POST", "/v1/invitations/accept", {"token": expired["token"]})
    unavailable(late, "expired")
    statuses = {i["id"]: i["status"] for i in call(login, "o", "GET", f"/v1/workspaces/{p['s1']}/invitations").json()["items"]}
    assert (statuses[made["id"]], statuses[member["id"]], statuses[expired["id"]]) == ("accepted", "pending", "expired")


def test_a_demonstration_shops_invitation_end_to_end(scratch, login, people):
    """Create a demonstration shop, invite, accept: the invited person is a member of that shop only."""
    p = people
    demo = call(login, "n", "POST", "/v1/workspaces", {"name": "Practice", "simulated": True}).json()
    made = invitation(login, "n", demo["id"])
    assert made["simulated"] is True
    joined = call(login, "y", "POST", "/v1/invitations/accept", {"token": made["token"]})
    assert joined.status_code == 200 and joined.json()["demonstration"] is True
    ids = {w["id"] for w in call(login, "y", "GET", "/v1/workspaces").json()["items"]}
    assert ids == {p["py"], p["s2"], demo["id"]}
    # The new member is a technician there: no invitations of its own.
    assert_envelope(call(login, "y", "POST", f"/v1/workspaces/{demo['id']}/invitations"), 403, "forbidden")


def test_invitation_writes_are_rate_limited(scratch, login, people):
    p = people
    first, second = calls(login, ("o", "POST", f"/v1/workspaces/{p['s1']}/invitations", None, {}),
                          ("o", "POST", f"/v1/workspaces/{p['s1']}/invitations", None, {}), limit=PerMinute(1))
    assert first.status_code == 201
    assert_envelope(second, 429, "rate_limited")
