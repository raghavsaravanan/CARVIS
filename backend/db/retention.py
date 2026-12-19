"""The retention purge (M2 B8a; D-4: turn text is gone before it is 90 days old). Since 0017 (B8b) it also clears feedback
comments at 88 days and deletes webhook results after 14 days and Idempotency-Key rows after 24 hours.

The API process runs it: one pass at the start, then one every hour, whether or not the last one succeeded. There is no
worker, scheduler or job table, and V1 has one API instance (D-7). A second one would do no harm.

A **pass** calls ``carvis.purge_expired()`` until it returns 0. Each call is one batch in its own connection and
transaction, so a later failure never undoes it. A batch is bounded by PostgreSQL's timeouts and by
``BATCH_DEADLINE_SECONDS``; the pass is not, so a backlog of any size goes in one. A failed batch ends the pass.

Each batch writes one ``retention_purge`` audit event with its count. So a complete pass always writes one with 0, and
"no 0 for three hours" is what the alert looks for (B10). Logs carry counts and exception type names only.

By hand, without a server: ``python -m db.retention`` (needs ``CARVIS_DATABASE_URL``, and ``CARVIS_ENV`` as the server
has it: unset means production, which requires verified TLS, :mod:`db.conninfo`). It prints the number of rows cleared,
and fails with a non-zero exit code if a batch fails or the database has no ``purge_expired()``.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from typing import Awaitable, Callable

from db.engine import SharedResolver, libpq_conninfo
from db.readiness import open_connection
from db.roles import APP_ROLE, SCHEMA
from log_config import log_event
from settings import DatabaseUrl

INTERVAL_SECONDS = 3600.0
CONNECT_DEADLINE_SECONDS = 5.0
BATCH_DEADLINE_SECONDS = 30.0
BATCH_SETTINGS = ("SET LOCAL lock_timeout = '5s'", "SET LOCAL statement_timeout = '20s'",
                  "SET LOCAL idle_in_transaction_session_timeout = '30s'")
SHIPPED = ("SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
           f"WHERE n.nspname = '{SCHEMA}' AND p.proname = 'purge_expired' AND p.pronargs = 0)")

logger = logging.getLogger("carvis.retention")


class NotShipped(RuntimeError):
    """This database has no ``carvis.purge_expired()`` (it is older than 0013)."""


async def _batch(conninfo: str, resolver: SharedResolver, opened: list) -> int:
    loop = asyncio.get_running_loop()
    connection = await open_connection(conninfo, resolver, loop.time() + CONNECT_DEADLINE_SECONDS, reserve_seconds=0.0)
    opened.append(connection)
    for statement in BATCH_SETTINGS:
        await connection.execute(statement)
    if not (await (await connection.execute(SHIPPED)).fetchone())[0]:
        raise NotShipped()
    await connection.execute(f"SET LOCAL ROLE {APP_ROLE}")
    cleared = (await (await connection.execute(f"SELECT {SCHEMA}.purge_expired()")).fetchone())[0]
    await connection.commit()
    return cleared


async def purge_batch(conninfo: str, resolver: SharedResolver, deadline_seconds: float = BATCH_DEADLINE_SECONDS) -> int:
    """One batch, committed. Raises on any failure, and ``TimeoutError`` after the deadline even if the connection hangs."""
    opened: list = []
    task = asyncio.ensure_future(_batch(conninfo, resolver, opened))
    try:
        done, _ = await asyncio.wait({task}, timeout=deadline_seconds)
        if not done:
            raise TimeoutError()
        return task.result()
    finally:
        # The socket is closed without waiting for the server: psycopg's own cancellation could hang with it. PostgreSQL
        # rolls back what was not committed.
        for connection in opened:
            connection.pgconn.finish()
        if not task.done():
            task.cancel()
            task.add_done_callback(lambda t: t.cancelled() or t.exception())


async def run_pass(batch: Callable[[], Awaitable[int]]) -> int:
    """Batches until one finds nothing due. Returns how many rows were cleared or deleted."""
    total = 0
    while cleared := await batch():
        total += cleared
    return total


class Retention:
    """The passes of one server process. ``sleep`` is replaced in tests."""

    def __init__(self, url: DatabaseUrl, interval_seconds: float = INTERVAL_SECONDS,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 after: Callable[[], Awaitable[object]] | None = None) -> None:
        self._conninfo, self._resolver = libpq_conninfo(url), SharedResolver(threads=1)
        self._interval, self._sleep = interval_seconds, sleep
        self._after = after  # the account purge (M2 B8c): after each pass, whatever its outcome; it logs its own
        self._task: asyncio.Task | None = None

    async def run_once(self) -> bool:
        """One logged pass. Never raises for a failed pass; False means that it did not complete."""
        started = time.monotonic()

        def logged(level: int, outcome: str, **fields) -> None:
            log_event(logger, level, "retention_purge", outcome=outcome,
                      elapsed_ms=round((time.monotonic() - started) * 1000), **fields)

        try:
            rows = await run_pass(lambda: purge_batch(self._conninfo, self._resolver))
        except NotShipped:
            logged(logging.WARNING, "not_shipped")
            return False
        except Exception as error:  # noqa: BLE001 - the next pass is an hour later, whatever went wrong
            logged(logging.ERROR, "failed", error=type(error).__name__)
            return False
        logged(logging.INFO, "complete", rows=rows)
        return True

    async def _loop(self) -> None:
        while True:
            await self.run_once()
            if self._after is not None:
                await self._after()
            await self._sleep(self._interval)

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait({self._task})
            self._task = None
        self._resolver.shutdown()


async def _command(url: DatabaseUrl) -> int:
    conninfo, resolver = libpq_conninfo(url), SharedResolver(threads=1)
    try:
        return await run_pass(lambda: purge_batch(conninfo, resolver))
    finally:
        resolver.shutdown()


def main() -> int:
    from settings import DATABASE_URL_ENV, DatabaseConfigurationError, load_database_url
    from webhook_auth import WebhookConfigurationError, deployment_environment

    try:
        _, url = load_database_url(DATABASE_URL_ENV, deployment_environment())
    except (DatabaseConfigurationError, WebhookConfigurationError) as error:  # these name settings and rules only
        print(error, file=sys.stderr)
        return 2
    if url is None:
        print(f"{DATABASE_URL_ENV} is not a supported PostgreSQL URL.", file=sys.stderr)
        return 2
    try:
        print(f"rows cleared: {asyncio.run(_command(url))}")
    except NotShipped:
        print("This database has no carvis.purge_expired(); migrate it to 0013_retention first.", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001 - the type name only: a message can carry connection details
        print(f"The purge failed: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
