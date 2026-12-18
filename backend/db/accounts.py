"""The purge of deleted accounts (M2 B8c; the B8 design note, sections 5.4 and 5.5).

It runs in the API process after each retention pass (:mod:`db.retention`): one at the start, then hourly. A **pass**:

1. ``carvis.forget_identities()``: a day after its purge, an account's issuer and subject are overwritten. Until then an old
   token (it lives an hour) still finds the emptied row and is refused as ``deleted`` instead of creating a new account.
2. For each account that is due (``carvis.account_due``, in ID order, once each): Vapi's record of each of its calls,
   then the identity provider's record of the user, then ``carvis.purge_account`` in one transaction. Our rows go **last**,
   because they hold the only IDs the providers know. A provider's "already gone" counts as done; anything else fails this
   account, which stays for the next pass, and the pass goes on with the next one.

The identity eraser holds the provider's admin key (``CARVIS_IDENTITY_ADMIN_KEY``) and sends it only to
``<issuer>/admin/users/<subject>``, with DELETE, for an account that ``account_due`` returned: a due account of the
configured issuer whose subject is a UUID. Without the key an account fails loudly and stays, except in ``local``, where the
step is skipped. Without a Vapi client an account that has a Vapi call fails likewise; before B5e no call has one.

Each database step is its own connection and transaction, as ``carvis_app``, bounded like a retention batch; no connection
is held while a provider is asked. Logs carry counts, stages and exception type names only, never an ID.

By hand: ``python -m db.accounts`` (``CARVIS_DATABASE_URL``, ``CARVIS_ENV``, and the issuer and key settings as the server
has them). It prints the counts and exits non-zero if an account failed.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
import uuid
from dataclasses import dataclass
from typing import Awaitable, Callable

import httpx

from db.engine import SharedResolver, libpq_conninfo
from db.readiness import open_connection
from db.retention import BATCH_SETTINGS, CONNECT_DEADLINE_SECONDS
from db.roles import APP_ROLE, SCHEMA
from log_config import log_event
from settings import DatabaseUrl

STEP_DEADLINE_SECONDS = 30.0
ERASE_DEADLINE_SECONDS = 10.0
PASS_DEADLINE_SECONDS = 1800.0
MAX_RESPONSE_BYTES = 64 * 1024
SHIPPED = ("SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
           f"WHERE n.nspname = '{SCHEMA}' AND p.proname = 'purge_account')")
FORGET = f"SELECT {SCHEMA}.forget_identities()"
NEXT_DUE = f"SELECT d.user_id, d.auth_issuer, d.auth_subject, d.vapi_call_ids FROM {SCHEMA}.account_due(%s) AS d"
PURGE = f"SELECT {SCHEMA}.purge_account(%s)"

logger = logging.getLogger("carvis.accounts")


class NotShipped(RuntimeError):
    """This database has no ``carvis.purge_account`` (it is older than 0018)."""


class EraseFailed(RuntimeError):
    """A provider's record is not known to be gone. ``stage`` names which."""

    def __init__(self, stage: str) -> None:
        super().__init__(stage)
        self.stage = stage


@dataclass(frozen=True)
class Due:
    user_id: uuid.UUID
    issuer: str
    subject: str
    vapi_call_ids: tuple[str, ...]


class IdentityEraser:
    """Deletes the identity provider's record of one user (Supabase Auth's admin API, ADR-0002). Done on a 2xx, or on a 404
    whose JSON body has ``error_code`` ``user_not_found``; a bare 404 is a wrong address, never proof. The answer's shape is
    an assumption until B10's live validation (gate G8). ``client`` is built with ``trust_env=False`` by its owner."""

    def __init__(self, client: httpx.AsyncClient, issuer: str, admin_url: str, key: str) -> None:
        from garage.vpic import quiet_http_loggers

        quiet_http_loggers()  # the URL holds the subject
        self._client, self._issuer, self._url = client, issuer, admin_url
        # A legacy service key is a JWT and goes in both headers; a newer secret key only in ``apikey`` [? until B10].
        self._headers = {"apikey": key, "Accept": "application/json"}
        if key.count(".") == 2:
            self._headers["Authorization"] = f"Bearer {key}"

    async def erase(self, issuer: str, subject: str) -> None:
        # Only an account of the configured issuer, and a subject that cannot change the path.
        try:
            canonical = str(uuid.UUID(subject))
        except ValueError:
            raise EraseFailed("identity_subject") from None
        if issuer != self._issuer or canonical != subject.lower():
            raise EraseFailed("identity_subject")
        try:
            response = await self._client.request("DELETE", self._url + canonical, headers=self._headers,
                                                  timeout=ERASE_DEADLINE_SECONDS, follow_redirects=False)
        except (httpx.HTTPError, OSError) as exc:
            raise EraseFailed("identity") from exc
        if 200 <= response.status_code < 300:
            return
        if response.status_code == 404 and _json_field(response, "error_code") == "user_not_found":
            return
        if response.status_code in (401, 403):
            log_event(logger, logging.ERROR, "identity_key_refused")
        raise EraseFailed("identity")


def _json_field(response: httpx.Response, name: str) -> object:
    if len(response.content) > MAX_RESPONSE_BYTES or "json" not in response.headers.get("content-type", ""):
        return None
    try:
        body = json.loads(response.content)
    except (ValueError, RecursionError):
        return None
    return body.get(name) if isinstance(body, dict) else None


class Database:
    """The purge's three statements, each in its own connection and transaction, as ``carvis_app``."""

    def __init__(self, conninfo: str, resolver: SharedResolver) -> None:
        self._conninfo, self._resolver = conninfo, resolver

    async def _run(self, statement: str, params: tuple = (), fetch: str = "one"):
        opened: list = []

        async def step():
            loop = asyncio.get_running_loop()
            connection = await open_connection(self._conninfo, self._resolver,
                                               loop.time() + CONNECT_DEADLINE_SECONDS, reserve_seconds=0.0)
            opened.append(connection)
            for setting in BATCH_SETTINGS:
                await connection.execute(setting)
            if not (await (await connection.execute(SHIPPED)).fetchone())[0]:
                raise NotShipped()
            await connection.execute(f"SET LOCAL ROLE {APP_ROLE}")
            cursor = await connection.execute(statement, params)
            row = await cursor.fetchone()
            await connection.commit()
            return row

        task = asyncio.ensure_future(step())
        try:
            done, _ = await asyncio.wait({task}, timeout=STEP_DEADLINE_SECONDS)
            if not done:
                raise TimeoutError()
            return task.result()
        finally:
            # As db.retention: the socket is closed without waiting; PostgreSQL rolls back what was not committed.
            for connection in opened:
                connection.pgconn.finish()
            if not task.done():
                task.cancel()
                task.add_done_callback(lambda t: t.cancelled() or t.exception())

    async def forget(self) -> int:
        return (await self._run(FORGET))[0]

    async def next_due(self, after: uuid.UUID | None) -> Due | None:
        row = await self._run(NEXT_DUE, (after,))
        if row is None:
            return None
        return Due(row[0], row[1], row[2], tuple(row[3] or ()))

    async def purge(self, user: uuid.UUID) -> bool:
        return bool((await self._run(PURGE, (user,)))[0])


@dataclass
class Outcome:
    forgotten: int = 0
    purged: int = 0
    failed: int = 0


async def run_pass(database, identity: IdentityEraser | None, vapi, *, local: bool,
                   clock: Callable[[], float] = time.monotonic, deadline_seconds: float = PASS_DEADLINE_SECONDS) -> Outcome:
    """One pass. Raises only when the database fails before the first account (then nothing was purged); a failed account
    is counted and skipped. ``vapi`` is a :class:`vapi.client.VapiClient` or None."""
    from db.context import VAPI_CALL_ID

    outcome = Outcome(forgotten=await database.forget())
    started, after = clock(), None
    while clock() - started < deadline_seconds and (due := await database.next_due(after)) is not None:
        after = due.user_id
        try:
            for call in due.vapi_call_ids:
                if vapi is None or not VAPI_CALL_ID.fullmatch(call) or not await vapi.delete_call(call):
                    raise EraseFailed("vapi")
            if identity is not None:
                await identity.erase(due.issuer, due.subject)
            elif not local:
                raise EraseFailed("identity_unconfigured")
            if await database.purge(due.user_id):
                outcome.purged += 1
        except EraseFailed as failure:
            outcome.failed += 1
            log_event(logger, logging.ERROR, "account_purge_failed", stage=failure.stage)
        except Exception as error:  # noqa: BLE001 - this account stays for the next pass; the others go on
            outcome.failed += 1
            log_event(logger, logging.ERROR, "account_purge_failed", stage="purge", error=type(error).__name__)
    return outcome


class Accounts:
    """The account passes of one server process, run after each retention pass."""

    def __init__(self, url: DatabaseUrl, identity: IdentityEraser | None, vapi: Callable[[], object | None],
                 local: bool) -> None:
        self._conninfo, self._resolver = libpq_conninfo(url), SharedResolver(threads=1)
        self._identity, self._vapi, self._local = identity, vapi, local

    async def run_once(self) -> bool:
        """One logged pass. Never raises; False means that it did not complete or an account failed."""
        started = time.monotonic()

        def logged(level: int, outcome: str, **fields) -> None:
            log_event(logger, level, "account_purge", outcome=outcome,
                      elapsed_ms=round((time.monotonic() - started) * 1000), **fields)

        try:
            result = await run_pass(Database(self._conninfo, self._resolver), self._identity, self._vapi(),
                                    local=self._local)
        except NotShipped:
            logged(logging.WARNING, "not_shipped")
            return False
        except Exception as error:  # noqa: BLE001 - the next pass is an hour later
            logged(logging.ERROR, "failed", error=type(error).__name__)
            return False
        logged(logging.ERROR if result.failed else logging.INFO, "failed" if result.failed else "complete",
               rows=result.purged)
        return not result.failed

    def close(self) -> None:
        self._resolver.shutdown()


async def _command(url: DatabaseUrl, settings) -> Outcome:
    from webhook_auth import LOCAL

    conninfo, resolver = libpq_conninfo(url), SharedResolver(threads=1)
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        eraser = settings.identity_eraser
        identity = (IdentityEraser(client, settings.auth.issuer, eraser.admin_url, eraser.key)
                    if eraser is not None else None)
        try:
            return await run_pass(Database(conninfo, resolver), identity, None, local=settings.environment == LOCAL)
        finally:
            resolver.shutdown()


def main() -> int:
    from settings import load_settings

    try:
        settings = load_settings()
    except Exception as error:  # noqa: BLE001 - configuration errors name settings and rules only
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 2
    if not settings.database_ready_to_probe:
        print("CARVIS_DATABASE_URL is not a supported PostgreSQL URL.", file=sys.stderr)
        return 2
    try:
        outcome = asyncio.run(_command(settings.database_url, settings))
    except NotShipped:
        print("This database has no carvis.purge_account(); migrate it to 0018_account_deletion first.", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001 - the type name only: a message can carry connection details
        print(f"The account purge failed: {type(error).__name__}", file=sys.stderr)
        return 1
    print(f"identities forgotten: {outcome.forgotten}, accounts purged: {outcome.purged}, failed: {outcome.failed}")
    return 1 if outcome.failed else 0


if __name__ == "__main__":
    sys.exit(main())
