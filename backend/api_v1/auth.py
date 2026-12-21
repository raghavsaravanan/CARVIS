"""The ``/v1`` authentication dependency and request runtime (M2 B2c; ADR-0002, ADR-0003, doc 04).

Every ``/v1`` request passes :func:`current_caller` (a router-level dependency), in this order, each step fail-closed:

1. no runtime (lifespan not run) ⇒ 503; 2. issuer settings unset ⇒ 503 (ADR-0002 transitional rule);
3. database URL unset ⇒ 503;
4. bearer credential from the raw headers: none ⇒ 401 ``WWW-Authenticate: Bearer``; anything unacceptable ⇒
   401 ``Bearer error="invalid_token"``;
5. :meth:`auth.tokens.TokenVerifier.verify`: ``InvalidToken`` ⇒ 401; ``AuthUnavailable`` (no usable keys) ⇒ 503;
6. outside local, the runtime-login check on first use (:class:`LoginGate`) ⇒ 503 while it fails;
7. bootstrap transaction (:func:`db.context.provision`); 8. a non-active user ⇒ 401, no tenant transaction;
9. the route's tenant unit of work (:func:`tenant`).

Steps 6–9 share one deadline (:data:`REQUEST_DATABASE_DEADLINE_SECONDS`); expiry or any database error ⇒ 503.
Reason codes go to logs only. Tokens, emails and exception messages are never logged or returned.
"""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import AsyncIterator, Callable

from fastapi import Request, Security
from fastapi.security import HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from api_v1.errors import SERVICE_UNAVAILABLE, UNAUTHORIZED, ApiError
from api_v1.limits import PerMinute, PerSecond
from auth.jwks import AuthUnavailable
from auth.tokens import MAX_TOKEN_BYTES, InvalidToken, Principal
from db.context import BootstrapContext, ProvisionedUser, account_session, provision, snapshot_session, tenant_session

REQUEST_DATABASE_DEADLINE_SECONDS = 5.0
LOGIN_CHECK_DEADLINE_SECONDS = 2.0
CONVERSATIONS_PER_MINUTE = 20  # per user, new conversations (M2 B5b) and calls (B5c) together
BINDS_PER_MINUTE = 10  # per user (M2 B5c)
BINDS_PER_SECOND = 5  # all users together
TOOL_CALLS_PER_MINUTE = 60  # per Vapi call (M2 B5d)
TOOL_REQUESTS_PER_SECOND = 20  # all Vapi calls together
EXPORTS_PER_MINUTE = 2  # per user (M2 B8d)
QUESTIONS_PER_MINUTE = 20  # per user, typed questions (M4-5)
UTTERANCES_PER_MINUTE = 60  # per user, voice-session utterances (VC-2); a technical one is also a question
ACCOUNT_REQUESTS_PER_MINUTE = 10  # per user: deletion, its state, restore, members and naming an owner together (M2 B8c)
JOB_WRITES_PER_MINUTE = 60  # per user: every work-order and observation write together (M4-8a)
GATE_STATEMENT_TIMEOUT_MS = 1500
GATE_LOCK_TIMEOUT_MS = 500

AUTHORIZATION = b"authorization"
CHALLENGE = {"www-authenticate": "Bearer"}
INVALID_TOKEN_CHALLENGE = {"www-authenticate": 'Bearer error="invalid_token"'}
# RFC 6750 §2.1 credentials: "Bearer" 1*SP b64token; auth-scheme is case-insensitive (RFC 9110 §11.1).
_BEARER = re.compile(r"(?i:bearer) +([A-Za-z0-9\-._~+/]+=*)")
_BEARER_SCHEME = re.compile(r"(?i:bearer)(?:\s.*)?", re.DOTALL)
MAX_AUTHORIZATION_BYTES = MAX_TOKEN_BYTES + 64

# Documents the scheme in OpenAPI only; its parsed value is never used (parsing is on the raw headers below).
bearer_scheme = HTTPBearer(auto_error=False, description="Access JWT from the CARVIS issuer.")


def database_errors() -> tuple[type[BaseException], ...]:
    """Every exception meaning "the database is unavailable" on the request path (⇒ 503)."""
    import psycopg
    from sqlalchemy import exc as sa_exc

    from db.conninfo import ConnectionConfigError
    from db.readiness import NoAddress, ResolverBusy, RuntimeRoleMissing, UnsafeLogin

    return (NoAddress, ResolverBusy, ConnectionConfigError, RuntimeRoleMissing, UnsafeLogin, OSError, TimeoutError,
            psycopg.Error, sa_exc.DBAPIError, sa_exc.InterfaceError, sa_exc.TimeoutError)


def unavailable(reason: str) -> ApiError:
    return ApiError(SERVICE_UNAVAILABLE, reason)


def bearer_token(scope: dict) -> str:
    """The bearer token from exactly one ``Authorization`` header, or :class:`ApiError` 401."""
    values = [value for name, value in scope.get("headers", []) if name.lower() == AUTHORIZATION]
    if not values:
        raise ApiError(UNAUTHORIZED, "missing_credentials", CHALLENGE)
    if len(values) != 1 or len(values[0]) > MAX_AUTHORIZATION_BYTES:
        raise ApiError(UNAUTHORIZED, "invalid_credentials", INVALID_TOKEN_CHALLENGE)
    try:
        value = values[0].decode("ascii")
    except UnicodeDecodeError:
        raise ApiError(UNAUTHORIZED, "invalid_credentials", INVALID_TOKEN_CHALLENGE) from None
    match = _BEARER.fullmatch(value)
    if match is not None:
        return match.group(1)
    if _BEARER_SCHEME.fullmatch(value) is None:
        raise ApiError(UNAUTHORIZED, "missing_credentials", CHALLENGE)  # another scheme: no bearer credential
    raise ApiError(UNAUTHORIZED, "invalid_credentials", INVALID_TOKEN_CHALLENGE)


class LoginGate:
    """Doc 04: outside local, ``/v1`` stays at 503 until the runtime login passes the B2a login check.

    The check (:func:`db.readiness._check_login`, the readiness self-check) runs on a raw pooled connection of the
    request engine: no session context, only ``pg_catalog`` reads, transaction-scoped timeouts, rolled back. The
    first success is kept for the process; a failure is not. Concurrent callers share one shielded in-flight check.
    """

    def __init__(self, engine, deadline_seconds: float = LOGIN_CHECK_DEADLINE_SECONDS) -> None:
        self._engine = engine
        self._deadline = deadline_seconds
        self._passed = False
        self._inflight: asyncio.Future | None = None
        self.checks = 0

    @property
    def passed(self) -> bool:
        return self._passed

    async def ensure(self) -> None:
        if self._passed:
            return
        if self._inflight is None or self._inflight.done():
            self._inflight = asyncio.ensure_future(self._check())
            self._inflight.add_done_callback(_consume)
        await asyncio.shield(self._inflight)

    async def _check(self) -> None:
        from db.readiness import _check_login

        self.checks += 1
        async with asyncio.timeout(self._deadline):  # covers the pool checkout and connect too
            connection = await self._engine.connect()
            await self._run(connection, _check_login)
        self._passed = True

    @staticmethod
    async def _run(connection, check_login) -> None:
        try:
            await connection.exec_driver_sql(f"SET LOCAL statement_timeout = {GATE_STATEMENT_TIMEOUT_MS}")
            await connection.exec_driver_sql(f"SET LOCAL lock_timeout = {GATE_LOCK_TIMEOUT_MS}")
            raw = await connection.get_raw_connection()
            async with raw.driver_connection.cursor() as cursor:
                await check_login(cursor)
            await connection.rollback()
        except BaseException:
            await connection.invalidate()  # never return a connection in an unknown state to the pool
            raise
        finally:
            await connection.close()


def _consume(future: asyncio.Future) -> None:
    if not future.cancelled():
        future.exception()


@dataclass
class V1Runtime:
    """What ``/v1`` needs at request time; built in the lifespan (``main``) and closed at shutdown."""

    environment: str
    verifier: object | None
    session_factory: object | None
    login_gate: LoginGate | None
    deadline_seconds: float = REQUEST_DATABASE_DEADLINE_SECONDS
    closers: list[Callable] = field(default_factory=list)
    decoder: object | None = None  # garage.vpic.VpicDecoder, or None when VIN decoding is turned off (B3b)
    conversation_limit: PerMinute = field(default_factory=lambda: PerMinute(CONVERSATIONS_PER_MINUTE))  # M2 B5b
    bind_limit: PerMinute = field(default_factory=lambda: PerMinute(BINDS_PER_MINUTE))
    bind_total: PerSecond = field(default_factory=lambda: PerSecond(BINDS_PER_SECOND))
    tool_limit: PerMinute = field(default_factory=lambda: PerMinute(TOOL_CALLS_PER_MINUTE))
    tool_total: PerSecond = field(default_factory=lambda: PerSecond(TOOL_REQUESTS_PER_SECOND))
    feedback_comments: bool = False  # CARVIS_FEEDBACK_COMMENTS (M2 B8b)
    tool_waiting: set[str] = field(default_factory=set)  # Vapi calls with a webhook request that waits for their bind
    export_limit: PerMinute = field(default_factory=lambda: PerMinute(EXPORTS_PER_MINUTE))  # M2 B8d
    export_running: asyncio.Lock = field(default_factory=asyncio.Lock)  # one export at a time in this process
    account_limit: PerMinute = field(default_factory=lambda: PerMinute(ACCOUNT_REQUESTS_PER_MINUTE))  # M2 B8c
    question_limit: PerMinute = field(default_factory=lambda: PerMinute(QUESTIONS_PER_MINUTE))  # M4-5
    job_limit: PerMinute = field(default_factory=lambda: PerMinute(JOB_WRITES_PER_MINUTE))  # M4-8a
    # M4-8b: shop creation and invitation writes, per user, at the rate of conversation starts (ADR-0012).
    shop_limit: PerMinute = field(default_factory=lambda: PerMinute(CONVERSATIONS_PER_MINUTE))
    # The version 2 ingress: a vapi.client.VapiClient. No setting builds one before live validation (M2 B5e); until then
    # only tests set it. Without it a call can be neither started nor bound, and /vapi-tool is the legacy handler.
    vapi: object | None = None
    # The head that the Brain's answers expect: CARVIS_BRAIN_PIN (settings.load_brain_pin; protocol 13, section 1), the switch
    # of B7f, off by default. Without it every question of a synthetic workspace is brain_unavailable (S0). It is used by
    # version 2 of /vapi-tool, which needs ``vapi`` above (B5e), and by typed questions (M4-5), which do not.
    brain_pin: str | None = None
    # CARVIS_VOICE_SESSIONS (VC-2, ADR-0013): whether the voice-session routes exist; off, they answer 404.
    voice_sessions: bool = False
    utterance_limit: PerMinute = field(default_factory=lambda: PerMinute(UTTERANCES_PER_MINUTE))  # VC-2
    # CARVIS_SPEECH_SIGNING_KEY (VC-3, ADR-0013 M6): a voice.tickets.SpeechKey that signs speech tickets; without it a voice
    # session cannot start (503).
    speech_key: object | None = field(default=None, repr=False)

    async def close(self) -> None:
        closers, self.closers = self.closers, []
        for closer in reversed(closers):
            result = closer()
            if asyncio.iscoroutine(result):
                await result


def build_v1_runtime(settings) -> V1Runtime:
    """The runtime for ``settings``. Creates clients and the engine but connects to nothing."""
    import httpx

    from auth.tokens import build_verifier
    from db.context import create_request_session_factory
    from webhook_auth import LOCAL

    runtime = V1Runtime(settings.environment, None, None, None,
                        feedback_comments=getattr(settings, "feedback_comments", False))
    runtime.brain_pin = getattr(settings, "brain_pin", None)
    runtime.voice_sessions = getattr(settings, "voice_sessions", False)
    runtime.speech_key = getattr(settings, "speech_key", None)
    if settings.auth.configured:
        client = httpx.AsyncClient(trust_env=False, follow_redirects=False)
        runtime.closers.append(client.aclose)
        runtime.verifier = build_verifier(settings.auth, client, settings.environment)
    decoder_settings = getattr(settings, "decoder", None)
    if decoder_settings is not None and decoder_settings.kind == "vpic":
        from garage.vpic import VpicDecoder

        vpic_client = httpx.AsyncClient(trust_env=False, follow_redirects=False)
        runtime.closers.append(vpic_client.aclose)
        runtime.decoder = VpicDecoder(vpic_client, decoder_settings.base_url)
    if settings.database_ready_to_probe:
        from db.engine import create_async_app_engine

        engine, resolver = create_async_app_engine(settings.database_url)
        runtime.closers.append(resolver.shutdown)
        runtime.closers.append(engine.dispose)
        runtime.session_factory = create_request_session_factory(engine)
        if settings.environment != LOCAL:
            runtime.login_gate = LoginGate(engine)
    return runtime


@dataclass(frozen=True)
class Caller:
    principal: Principal
    user: ProvisionedUser
    runtime: V1Runtime = field(repr=False)


async def current_caller(request: Request, _documented=Security(bearer_scheme)) -> Caller:
    """Steps 1–8 of the module docstring. The tenant unit of work (step 9) is :func:`tenant`."""
    return await _caller(request, ("active",))


async def account_caller(request: Request, _documented=Security(bearer_scheme)) -> Caller:
    """:func:`current_caller` for the three account routes only (M2 B8c): it also admits a user whose account is being
    deleted, who may read and restore it. ``deleted`` is refused here too."""
    return await _caller(request, ("active", "deleting"))


async def _caller(request: Request, admitted: tuple[str, ...]) -> Caller:
    runtime = getattr(request.app.state, "v1", None)
    if not isinstance(runtime, V1Runtime):
        raise unavailable("v1_not_started")
    if runtime.verifier is None:
        raise unavailable("auth_unconfigured")
    if runtime.session_factory is None:
        raise unavailable("database_unconfigured")
    token = bearer_token(request.scope)
    try:
        principal = await runtime.verifier.verify(token)
    except InvalidToken as exc:
        raise ApiError(UNAUTHORIZED, "token_rejected", INVALID_TOKEN_CHALLENGE) from exc
    except AuthUnavailable:
        raise unavailable("auth_unavailable") from None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + runtime.deadline_seconds
    request.state.v1_deadline = deadline
    errors = database_errors()
    from db.readiness import RuntimeRoleMissing, UnsafeLogin

    try:
        async with asyncio.timeout_at(deadline):
            if runtime.login_gate is not None:
                await runtime.login_gate.ensure()
            user = await provision(runtime.session_factory,
                                   BootstrapContext(principal.issuer, principal.subject, principal.email))
    except TimeoutError:
        raise unavailable("request_deadline") from None
    except (UnsafeLogin, RuntimeRoleMissing) as exc:
        raise unavailable("login_unsafe") from exc
    except errors as exc:
        raise unavailable("database_unavailable") from exc
    if user.status not in admitted:
        raise ApiError(UNAUTHORIZED, "inactive_user", INVALID_TOKEN_CHALLENGE)
    return Caller(principal, user, runtime)


@asynccontextmanager
async def tenant(request: Request, caller: Caller, *, snapshot: bool = False,
                 account: bool = False) -> AsyncIterator[AsyncSession]:
    """Step 9: the caller's tenant unit of work, within the request's remaining deadline; failures ⇒ 503. With
    ``snapshot`` it only reads, and all of it one moment (:func:`db.context.snapshot_session`). With ``account`` a user
    whose account is being deleted is admitted too (:func:`db.context.account_session`, M2 B8c)."""
    open_session = snapshot_session if snapshot else account_session if account else tenant_session
    errors = database_errors()
    deadline = getattr(request.state, "v1_deadline", None)
    if deadline is None:
        deadline = asyncio.get_running_loop().time() + caller.runtime.deadline_seconds
    try:
        async with asyncio.timeout_at(deadline):
            async with open_session(caller.runtime.session_factory, caller.user) as session:
                yield session
    except TimeoutError:
        raise unavailable("request_deadline") from None
    except errors as exc:
        raise unavailable("database_unavailable") from exc
