# ci-shard: db-11
"""M2 B8c without a database: the two provider erasers, the hourly account pass with a fake database, the identity key's
setting and the retention hook (B8 design, section 5.4 and section 8: tests 6 and 8). No network: every provider is an
``httpx.MockTransport``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid

import httpx
import pytest

from db import accounts
from db.accounts import Due, EraseFailed, IdentityEraser, run_pass
from db.retention import Retention
from settings import AuthSettings, IdentityConfigurationError, load_identity_eraser
from vapi.client import VapiClient

ISSUER = "https://project.example.test/auth/v1"
ADMIN = ISSUER + "/admin/users/"
SUBJECT = "6c7d1f9e-1a2b-4c3d-8e9f-0a1b2c3d4e5f"
KEY = "sb_secret_TEST-not-a-real-key"
JWT_KEY = "aaa.bbb.ccc"
NOT_FOUND = {"code": 404, "error_code": "user_not_found", "msg": "User not found"}


def answer(status: int, body=None, content_type="application/json"):
    content = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    return httpx.Response(status, content=content, headers={"content-type": content_type} if body is not None else {})


def provider(*answers):
    """A transport that answers in order and records each request."""
    seen, queue = [], list(answers)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply
    return httpx.MockTransport(handler), seen


def erase(reply, issuer=ISSUER, subject=SUBJECT, key=KEY):
    transport, seen = provider(reply)

    async def go():
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            await IdentityEraser(client, ISSUER, ADMIN, key).erase(issuer, subject)
    asyncio.run(go())
    return seen


def delete_call(reply, call="vapi-call-1"):
    transport, seen = provider(reply)

    async def go():
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            return await VapiClient(client, "vapi-private-test", "assistant-1").delete_call(call)
    return asyncio.run(go()), seen


# --- the identity eraser ---------------------------------------------------------------------------------------------

def test_the_identity_eraser_sends_one_delete_to_the_users_own_address():
    seen = erase(answer(200, {}))
    assert [(r.method, str(r.url)) for r in seen] == [("DELETE", ADMIN + SUBJECT)]
    assert seen[0].headers["apikey"] == KEY and "authorization" not in seen[0].headers
    assert erase(answer(200, {}), key=JWT_KEY)[0].headers["authorization"] == f"Bearer {JWT_KEY}"
    assert erase(answer(204))  # no body


def test_only_the_providers_own_not_found_counts_as_gone():
    erase(answer(404, NOT_FOUND))
    for reply in (answer(404), answer(404, {"error_code": "not_found"}), answer(404, NOT_FOUND, "text/html"),
                  answer(404, b"{not json"), answer(404, b"[]"), answer(500, NOT_FOUND), answer(401, {}),
                  answer(403, {}), answer(302, {}), answer(429, {}), httpx.ConnectError("down"),
                  httpx.ReadTimeout("slow")):
        with pytest.raises(EraseFailed) as info:
            erase(reply)
        assert info.value.stage == "identity", reply


def test_another_issuer_or_a_subject_that_is_not_a_uuid_is_never_sent():
    for issuer, subject in (("https://other.example.test/auth/v1", SUBJECT), (ISSUER, "../../settings"),
                            (ISSUER, SUBJECT + "/factors"), (ISSUER, "{" + SUBJECT + "}"), (ISSUER, "deleted")):
        transport, seen = provider()

        async def go():
            async with httpx.AsyncClient(transport=transport) as client:
                await IdentityEraser(client, ISSUER, ADMIN, KEY).erase(issuer, subject)
        with pytest.raises(EraseFailed) as info:
            asyncio.run(go())
        assert info.value.stage == "identity_subject" and seen == []


def test_a_refused_key_is_logged_without_the_key(caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(EraseFailed):
        erase(answer(401, {}))
    assert "identity_key_refused" in caplog.text and KEY not in caplog.text and SUBJECT not in caplog.text


# --- the Vapi eraser -----------------------------------------------------------------------------------------------

def test_vapi_deletes_a_call_and_only_its_own_not_found_counts():
    done, seen = delete_call(answer(200, {"id": "vapi-call-1"}))
    assert done and [(r.method, str(r.url)) for r in seen] == [("DELETE", "https://api.vapi.ai/call/vapi-call-1")]
    assert seen[0].headers["authorization"] == "Bearer vapi-private-test"
    assert delete_call(answer(404, {"statusCode": 404, "message": "Not Found"}))[0]
    for reply in (answer(404), answer(404, {"statusCode": 500}), answer(404, {"statusCode": 404}, "text/plain"),
                  answer(500, {}), answer(401, {}), answer(302, {}), httpx.ConnectError("down")):
        assert delete_call(reply)[0] is False, reply


# --- the pass --------------------------------------------------------------------------------------------------------

class FakeDatabase:
    def __init__(self, *due: Due, fail_purge=()):
        self.due, self.purged, self.fail_purge, self.forgot = list(due), [], set(fail_purge), 0

    async def forget(self):
        self.forgot += 1
        return 3

    async def next_due(self, after):
        later = [d for d in self.due if after is None or d.user_id > after]
        return min(later, key=lambda d: d.user_id) if later else None

    async def purge(self, user):
        if user in self.fail_purge:
            raise RuntimeError("the purge failed")
        self.purged.append(user)
        self.due = [d for d in self.due if d.user_id != user]
        return True


class FakeVapi:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    async def delete_call(self, call):
        self.asked.append(call)
        return self.answers.get(call, True)


class FakeIdentity:
    def __init__(self, failing=()):
        self.failing, self.asked = set(failing), []

    async def erase(self, issuer, subject):
        self.asked.append(subject)
        if subject in self.failing:
            raise EraseFailed("identity")


def person(n, *calls):
    return Due(uuid.UUID(int=n), ISSUER, str(uuid.UUID(int=1000 + n)), tuple(calls))


def go(database, identity, vapi, local=False, **options):
    return asyncio.run(run_pass(database, identity, vapi, local=local, **options))


def test_the_providers_go_first_and_our_rows_last():
    a, b = person(1, "call-1", "call-2"), person(2)
    database, identity, vapi = FakeDatabase(a, b), FakeIdentity(), FakeVapi({})
    outcome = go(database, identity, vapi)
    assert (outcome.forgotten, outcome.purged, outcome.failed) == (3, 2, 0)
    assert vapi.asked == ["call-1", "call-2"] and identity.asked == [a.subject, b.subject]
    assert database.purged == [a.user_id, b.user_id]


def stages(caplog) -> list[str]:
    return [r.carvis_fields["stage"] for r in caplog.records if r.getMessage() == "account_purge_failed"]


def test_no_provider_no_purge_and_the_pass_goes_on(caplog):
    """Test 8: a missing eraser, a refusal, a bad call ID: the account stays, the next one goes, outcome failed."""
    caplog.set_level(logging.INFO)
    cases = [
        (FakeIdentity(), FakeVapi({"call-1": False}), "vapi"),
        (FakeIdentity(failing={str(uuid.UUID(int=1001))}), FakeVapi({}), "identity"),
        (None, FakeVapi({}), "identity_unconfigured"),
    ]
    for identity, vapi, stage in cases:
        a, b = person(1, "call-1"), person(2)
        database = FakeDatabase(a, b)
        outcome = go(database, identity, vapi)
        if stage == "identity_unconfigured":
            assert (outcome.purged, outcome.failed, database.purged) == (0, 2, [])
        else:
            assert (outcome.purged, outcome.failed, database.purged) == (1, 1, [b.user_id]), stage
        assert stages(caplog)[-1] == stage
    # No Vapi client, and a call ID that cannot be one: never sent, never purged.
    for vapi, call in ((None, "call-1"), (FakeVapi({}), "../x")):
        database = FakeDatabase(person(1, call))
        assert go(database, FakeIdentity(), vapi).failed == 1 and database.purged == []
        assert vapi is None or vapi.asked == []


def test_local_skips_a_missing_identity_eraser_only():
    database = FakeDatabase(person(1))
    assert go(database, None, None, local=True).purged == 1
    database = FakeDatabase(person(1, "call-1"))
    assert go(database, None, None, local=True).failed == 1 and database.purged == []


def test_a_failed_purge_is_counted_and_the_pass_goes_on():
    a, b = person(1), person(2)
    database = FakeDatabase(a, b, fail_purge={a.user_id})
    outcome = go(database, FakeIdentity(), FakeVapi({}))
    assert (outcome.purged, outcome.failed, database.purged) == (1, 1, [b.user_id])


def test_a_crash_after_any_step_repeats_the_same_end():
    """Test 6 without a database: a crash after the providers leaves the rows; the next pass repeats both steps, the
    providers answer 'gone', and the end is the same as without the crash."""
    a = person(1, "call-1")
    database, identity, vapi = FakeDatabase(a, fail_purge={a.user_id}), FakeIdentity(), FakeVapi({})
    assert go(database, identity, vapi).failed == 1
    database.fail_purge.clear()
    assert go(database, identity, vapi).purged == 1
    assert vapi.asked == ["call-1", "call-1"] and identity.asked == [a.subject, a.subject] and database.due == []


def test_the_pass_stops_at_its_deadline():
    ticks = iter([0.0, 0.0, 10.0, 10.0])
    database = FakeDatabase(person(1), person(2))
    outcome = go(database, FakeIdentity(), FakeVapi({}), clock=lambda: next(ticks), deadline_seconds=5.0)
    assert outcome.purged == 1 and len(database.due) == 1


def test_the_command_logs_one_outcome_and_never_raises(monkeypatch, caplog):
    caplog.set_level(logging.INFO)

    async def broken(*args, **kwargs):
        raise OSError("connection refused to secret-host")
    monkeypatch.setattr(accounts, "run_pass", broken)
    runner = accounts.Accounts.__new__(accounts.Accounts)
    runner._conninfo, runner._resolver, runner._identity, runner._vapi, runner._local = "", None, None, lambda: None, False
    assert asyncio.run(runner.run_once()) is False
    [record] = [r for r in caplog.records if r.getMessage() == "account_purge"]
    assert (record.levelno, record.carvis_fields["outcome"], record.carvis_fields["error"]) == (
        logging.ERROR, "failed", "OSError")
    assert "secret-host" not in caplog.text


def test_the_account_pass_runs_after_every_retention_pass(monkeypatch):
    order = []

    async def retention_pass(self):
        order.append("retention")
        return False  # a failed text purge does not stop the account purge

    async def account_pass():
        order.append("accounts")

    async def sleep(_):
        if len(order) >= 4:
            raise asyncio.CancelledError
    monkeypatch.setattr(Retention, "run_once", retention_pass)
    runner = Retention.__new__(Retention)
    runner._after, runner._sleep, runner._interval = account_pass, sleep, 0
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(runner._loop())
    assert order == ["retention", "accounts", "retention", "accounts"]


# --- the key's setting -------------------------------------------------------------------------------------------

AUTH = AuthSettings("configured", ISSUER, "authenticated", ISSUER + "/.well-known/jwks.json")


def test_the_admin_address_is_derived_from_the_issuer():
    eraser = load_identity_eraser("production", AUTH, {"CARVIS_IDENTITY_ADMIN_KEY": KEY})
    assert eraser.admin_url == ADMIN and KEY not in repr(eraser)
    assert load_identity_eraser("production", AUTH, {}) is None
    assert load_identity_eraser("production", AUTH, {"CARVIS_IDENTITY_ADMIN_KEY": "  "}) is None


@pytest.mark.parametrize("auth, key", [
    (AuthSettings("unconfigured"), KEY),
    (AUTH, "two words"),
    (AUTH, "x" * 4097),
    (AUTH, "key\tvalue"),
    (AuthSettings("configured", "http://project.example.test/auth/v1", "a", "j"), KEY),
    (AuthSettings("configured", "https://user:pw@project.example.test/auth/v1", "a", "j"), KEY),
    (AuthSettings("configured", "https://project.example.test/auth/v1?x=1", "a", "j"), KEY),
])
def test_an_unusable_key_setting_refuses_the_boot_outside_local(auth, key):
    with pytest.raises(IdentityConfigurationError) as info:
        load_identity_eraser("production", auth, {"CARVIS_IDENTITY_ADMIN_KEY": key})
    assert key.strip() not in str(info.value) or len(key.strip()) < 4
    assert load_identity_eraser("local", auth, {"CARVIS_IDENTITY_ADMIN_KEY": key}) is None or auth.issuer.startswith("http://")
