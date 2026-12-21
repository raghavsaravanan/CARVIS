"""Typed startup settings for the Carvis API (M2 Track B1).

:func:`load_settings` is the single startup entry point for configuration. It runs the existing
fail-closed guards unchanged and in their original order (the Vapi webhook secret and environment
from :mod:`webhook_auth`, then the explicit shop, collection and SpacetimeDB names from
:mod:`deployment_config`), then adds the PostgreSQL settings. It reads ``os.environ`` only, the same
source those guards read, so settings and guards can never see different environments.

``CARVIS_DATABASE_URL`` is optional in B1 by owner decision (transitional): requiring it outside
local would refuse boot on the current deployment. A missing or invalid URL never produces
readiness (``/readyz`` answers 503). Outside local an invalid URL refuses boot. Supported schemes
(``postgresql``, ``postgres``, ``postgresql+psycopg``) are normalized to the psycopg 3 driver;
nothing about hosts, ports, poolers or issuers is assumed, and query parameters pass through. Outside
local, :func:`load_database_url` requires verified TLS to any other machine (M2 B10; :mod:`db.conninfo`).

No setting value is ever logged or placed in an exception: errors name the setting only, and the
URL is held in :class:`DatabaseUrl`, whose ``repr`` and ``str`` are redacted.

M2 B2a adds two connection rules (:mod:`db.conninfo`): libpq service files are refused, and the
effective host, ``hostaddr`` and port counts (URL, else ``PGHOST``/``PGHOSTADDR``/``PGPORT``) must
follow libpq's rule. A URL that
breaks either rule is ``invalid``. It also adds the optional, transitional issuer settings
(``CARVIS_AUTH_ISSUER``, ``CARVIS_AUTH_AUDIENCE``, ``CARVIS_AUTH_JWKS_URL``; ADR-0002): all unset means
auth is unconfigured; a partial set, or a JWKS URL that is not ``https://``, refuses boot outside
local. B2c uses them for ``/v1``; while unset ``/v1`` answers 503.

M2 B5c adds ``CARVIS_VAPI_INGRESS``. Until the second version of the Vapi path has been validated live (B5e), its only
value is ``legacy``, the default; anything else, ``v2`` included, refuses boot in every environment.

M2 B8b adds ``CARVIS_FEEDBACK_COMMENTS``, ``on`` or ``off`` (the default): whether a feedback report may hold a comment.
Any other value refuses boot outside local and means ``off`` in local.

M2 B7f adds ``CARVIS_BRAIN_PIN``, the switch of the Brain's answers (protocol 13, section 1: "No pin: no technical answers").
Unset or blank is off, the default. Otherwise it must be the 64 lowercase hexadecimal digits that ``brain.updates pin``
shows; any other value refuses boot in every environment, so a mistyped pin never looks like a switch that is off. The pin
alone activates nothing that is live: the Brain answers only on version 2 of ``/vapi-tool``, which needs B5e.

VC-2 adds ``CARVIS_VOICE_SESSIONS``, ``on`` or ``off`` (the default): whether the voice-session routes of ADR-0013 exist
(``/v1/conversations/{id}/voice-sessions``, ``/v1/voice-sessions/{id}/utterances`` and ``/end``; VC-4a adds
``/v1/turns/{id}/delivery``). Off, they answer 404.
Any other value refuses boot outside local and means ``off`` in local. It contacts no provider: the routes use the fixture
intent model and the typed-question transaction.

VC-3 adds ``CARVIS_SPEECH_SIGNING_KEY``, the Ed25519 key that signs speech tickets (ADR-0013 M6): the 32-byte seed in
base64. Unset, local generates an ephemeral key at boot; outside local, boot is refused when ``CARVIS_VOICE_SESSIONS`` is
``on`` and there is simply no key while it is off. A value that is not a key refuses boot in every environment. The key is
never logged; only its public half and key ID leave the process.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Literal, Mapping
from urllib.parse import urlsplit

from deployment_config import require_explicit_configuration_at_boot
from webhook_auth import LOCAL, require_webhook_secret_at_boot

DATABASE_URL_ENV = "CARVIS_DATABASE_URL"
MIGRATION_DATABASE_URL_ENV = "CARVIS_MIGRATION_DATABASE_URL"
LOADER_DATABASE_URL_ENV = "CARVIS_LOADER_DATABASE_URL"  # an operator's, for ``brain.entries``; no server reads it
OPERATOR_DATABASE_URL_ENV = "CARVIS_OPERATOR_DATABASE_URL"  # a reviewer's or publisher's, for ``brain.updates``; likewise
PSYCOPG_DRIVER = "postgresql+psycopg"
SUPPORTED_SCHEMES = frozenset({"postgresql", "postgres", PSYCOPG_DRIVER})
READINESS_TIMEOUT_SECONDS = 2.0
REDACTED = "[redacted]"

DatabaseStatus = Literal["configured", "unconfigured", "invalid"]
AuthStatus = Literal["configured", "unconfigured", "invalid"]

AUTH_ISSUER_ENV = "CARVIS_AUTH_ISSUER"
AUTH_AUDIENCE_ENV = "CARVIS_AUTH_AUDIENCE"
AUTH_JWKS_URL_ENV = "CARVIS_AUTH_JWKS_URL"
AUTH_ENVS = (AUTH_ISSUER_ENV, AUTH_AUDIENCE_ENV, AUTH_JWKS_URL_ENV)


class DatabaseConfigurationError(RuntimeError):
    """Raised at startup when the database URL is unusable outside local. Names the setting only."""


class AuthConfigurationError(RuntimeError):
    """Raised at startup when the issuer settings are unusable outside local. Names settings only."""


class DatabaseUrl:
    """A database URL that never renders its value; use :meth:`reveal` to pass it to a driver."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return f"DatabaseUrl({REDACTED})"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        return isinstance(other, DatabaseUrl) and other._value == self._value

    def __hash__(self) -> int:
        return hash(self._value)


def _parse(raw: str, environ: Mapping[str, str]) -> str | None:
    """The URL normalized to psycopg 3, or ``None``. Never raises: a parse error can quote the URL."""
    try:
        from sqlalchemy.engine import make_url

        from db.conninfo import libpq_string, validate_conninfo

        url = make_url(raw)
        if url.drivername not in SUPPORTED_SCHEMES or not url.database and not url.host and not url.query:
            return None
        # N2/N3 (B2a): the libpq form must be explicit (no service files) with a valid host/port count.
        validate_conninfo(libpq_string(url), environ)
        return url.set(drivername=PSYCOPG_DRIVER).render_as_string(hide_password=False)
    except Exception:  # noqa: BLE001 - any failure means "not a supported URL"; its text is discarded
        return None


def normalize_database_url(raw: str | None,
                           environ: Mapping[str, str] | None = None) -> tuple[DatabaseStatus, DatabaseUrl | None]:
    """Classify and normalize a database URL setting (``environ`` supplies the libpq variables)."""
    value = (raw or "").strip()
    if not value:
        return "unconfigured", None
    normalized = _parse(value, os.environ if environ is None else environ)
    if normalized is None:
        return "invalid", None
    return "configured", DatabaseUrl(normalized)


def load_database_url(name: str, environment: str) -> tuple[DatabaseStatus, DatabaseUrl | None]:
    """The URL in the setting ``name``, ready to connect with. Every CARVIS connection starts here: the API, the
    migrations, ``db.runtime_login``, ``db.retention`` and ``brain.entries``. Outside local a URL that breaks the TLS rule
    raises."""
    status, url = normalize_database_url(os.getenv(name))
    if url is None or environment == LOCAL:
        return status, url
    from sqlalchemy.engine import make_url

    from db.conninfo import ConnectionConfigError, verified_tls_parameters
    from db.engine import libpq_conninfo

    try:
        parameters = verified_tls_parameters(libpq_conninfo(url))
    except ConnectionConfigError as exc:
        raise DatabaseConfigurationError(f"{name}: {exc}") from None
    secured = make_url(url.reveal()).update_query_dict(parameters)
    return status, DatabaseUrl(secured.render_as_string(hide_password=False))


@dataclass(frozen=True)
class AuthSettings:
    """Issuer settings for JWT verification (ADR-0002). Values are not secrets but are never logged."""

    status: AuthStatus
    issuer: str = field(default="", repr=False)
    audience: str = field(default="", repr=False)
    jwks_url: str = field(default="", repr=False)

    @property
    def configured(self) -> bool:
        return self.status == "configured"


def load_auth_settings(environment: str, environ: Mapping[str, str] | None = None) -> AuthSettings:
    """All three set and valid, or none set; anything else is invalid (boot refused outside local)."""
    environ = os.environ if environ is None else environ
    values = {name: (environ.get(name) or "").strip() for name in AUTH_ENVS}
    present = [name for name, value in values.items() if value]
    if not present:
        return AuthSettings("unconfigured")
    missing = [name for name in AUTH_ENVS if not values[name]]
    problem = f"{', '.join(missing)} must also be set" if missing else None
    if problem is None:
        jwks = urlsplit(values[AUTH_JWKS_URL_ENV])
        allowed = ("https",) if environment != LOCAL else ("https", "http")
        if jwks.scheme not in allowed or not jwks.hostname or jwks.username or jwks.password:
            problem = f"{AUTH_JWKS_URL_ENV} must be an https:// URL without credentials"
    if problem is not None:
        if environment != LOCAL:
            raise AuthConfigurationError(problem + ".")
        return AuthSettings("invalid")
    return AuthSettings("configured", values[AUTH_ISSUER_ENV], values[AUTH_AUDIENCE_ENV],
                        values[AUTH_JWKS_URL_ENV])


VIN_DECODER_ENV = "CARVIS_VIN_DECODER"
VPIC_BASE_URL_ENV = "CARVIS_VPIC_BASE_URL"
VAPI_INGRESS_ENV = "CARVIS_VAPI_INGRESS"
FEEDBACK_COMMENTS_ENV = "CARVIS_FEEDBACK_COMMENTS"
BRAIN_PIN_ENV = "CARVIS_BRAIN_PIN"
VOICE_SESSIONS_ENV = "CARVIS_VOICE_SESSIONS"
SPEECH_SIGNING_KEY_ENV = "CARVIS_SPEECH_SIGNING_KEY"
BRAIN_PIN = re.compile(r"[0-9a-f]{64}")


class DecoderConfigurationError(RuntimeError):
    """The VIN decoder settings are invalid; boot is refused outside local."""


@dataclass(frozen=True)
class DecoderSettings:
    """``kind`` is ``vpic`` (NHTSA, the default, owner-approved 2026-11-25) or ``none`` (decode answers 503)."""

    kind: str = "none"
    base_url: str = ""


def load_decoder_settings(environment: str, environ: Mapping[str, str] | None = None) -> DecoderSettings:
    from garage.vpic import DEFAULT_BASE_URL

    environ = os.environ if environ is None else environ
    kind = (environ.get(VIN_DECODER_ENV) or "vpic").strip().lower()
    base = (environ.get(VPIC_BASE_URL_ENV) or DEFAULT_BASE_URL).strip()
    problem = None
    if kind not in ("vpic", "none"):
        problem = f"{VIN_DECODER_ENV} must be vpic or none"
    elif kind == "vpic":
        parts = urlsplit(base)
        # The decode path carries the full VIN, so the destination is pinned: outside local it is exactly NHTSA's
        # vPIC API (owner approval, 2026-11-25); local may point at a test server. Never a fragment, query,
        # credentials or explicit port, which would misroute the VIN or the decode path.
        malformed = (not parts.hostname or parts.username or parts.password or parts.query or parts.fragment
                     or "#" in base or "?" in base or parts.port is not None)
        if environment != LOCAL:
            if base.rstrip("/") != DEFAULT_BASE_URL:
                problem = f"{VPIC_BASE_URL_ENV} must be {DEFAULT_BASE_URL} outside local"
        elif parts.scheme not in ("https", "http") or malformed:
            problem = f"{VPIC_BASE_URL_ENV} must be an http(s):// URL without credentials, port, query or fragment"
    if problem is not None:
        if environment != LOCAL:
            raise DecoderConfigurationError(problem + ".")
        return DecoderSettings("none")
    return DecoderSettings(kind, base if kind == "vpic" else "")


class IngressConfigurationError(RuntimeError):
    """The Vapi ingress setting is not one this build can run. Names the setting only."""


def require_legacy_ingress(environ: Mapping[str, str] | None = None) -> None:
    environ = os.environ if environ is None else environ
    if (environ.get(VAPI_INGRESS_ENV) or "legacy").strip() != "legacy":
        raise IngressConfigurationError(f"{VAPI_INGRESS_ENV} must be legacy or unset: version 2 has not been validated.")


class FeedbackConfigurationError(RuntimeError):
    """The feedback comment setting is neither on nor off; boot is refused outside local."""


def load_feedback_comments(environment: str, environ: Mapping[str, str] | None = None) -> bool:
    environ = os.environ if environ is None else environ
    value = (environ.get(FEEDBACK_COMMENTS_ENV) or "off").strip()
    if value not in ("on", "off") and environment != LOCAL:
        raise FeedbackConfigurationError(f"{FEEDBACK_COMMENTS_ENV} must be on or off.")
    return value == "on"


class VoiceConfigurationError(RuntimeError):
    """The voice-session setting is neither on nor off; boot is refused outside local."""


def load_voice_sessions(environment: str, environ: Mapping[str, str] | None = None) -> bool:
    """Whether the voice-session routes exist (VC-2). Off unless exactly ``on``."""
    environ = os.environ if environ is None else environ
    value = (environ.get(VOICE_SESSIONS_ENV) or "off").strip()
    if value not in ("on", "off") and environment != LOCAL:
        raise VoiceConfigurationError(f"{VOICE_SESSIONS_ENV} must be on or off.")
    return value == "on"


class SpeechKeyConfigurationError(RuntimeError):
    """The speech signing key is missing where it is needed, or is not a key. Names the setting only."""


def load_speech_key(environment: str, voice_sessions: bool, environ: Mapping[str, str] | None = None):
    """The speech ticket signing key (``voice.tickets.SpeechKey``), or ``None`` (voice sessions off, outside local)."""
    from voice.tickets import SpeechKey, SpeechKeyError

    environ = os.environ if environ is None else environ
    value = (environ.get(SPEECH_SIGNING_KEY_ENV) or "").strip()
    if value:
        try:
            return SpeechKey.from_setting(value)
        except SpeechKeyError:
            raise SpeechKeyConfigurationError(f"{SPEECH_SIGNING_KEY_ENV} must be a base64 32-byte Ed25519 seed.") from None
    if environment == LOCAL:
        return SpeechKey.generate()
    if voice_sessions:
        raise SpeechKeyConfigurationError(f"{SPEECH_SIGNING_KEY_ENV} is required while {VOICE_SESSIONS_ENV} is on.")
    return None


class BrainConfigurationError(RuntimeError):
    """The Brain's pin is not one. Names the setting only."""


def load_brain_pin(environ: Mapping[str, str] | None = None) -> str | None:
    """The pin, or ``None``: off. A value that is not a pin refuses boot in every environment."""
    environ = os.environ if environ is None else environ
    value = (environ.get(BRAIN_PIN_ENV) or "").strip()
    if not value:
        return None
    if BRAIN_PIN.fullmatch(value) is None:
        raise BrainConfigurationError(f"{BRAIN_PIN_ENV} must be unset or the 64 lowercase hexadecimal digits of a head.")
    return value

IDENTITY_ADMIN_KEY_ENV = "CARVIS_IDENTITY_ADMIN_KEY"
_KEY_CHARACTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~+/=")


class IdentityConfigurationError(RuntimeError):
    """The identity eraser's setting is unusable; boot is refused outside local. Names the setting only."""


@dataclass(frozen=True)
class IdentityEraserSettings:
    """M2 B8c: the identity provider's admin key, for deleting the sign-in record of an account that is due, and nothing
    else. The address is derived from the verified issuer (``<issuer>/admin/users/``), so the key can reach only it."""

    admin_url: str
    key: str = field(repr=False)


def load_identity_eraser(environment: str, auth: AuthSettings,
                         environ: Mapping[str, str] | None = None) -> IdentityEraserSettings | None:
    environ = os.environ if environ is None else environ
    key = (environ.get(IDENTITY_ADMIN_KEY_ENV) or "").strip()
    if not key:
        return None
    problem = None
    if not auth.configured:
        problem = f"{IDENTITY_ADMIN_KEY_ENV} needs the issuer settings ({', '.join(AUTH_ENVS)})"
    elif not set(key) <= _KEY_CHARACTERS or len(key) > 4096:
        problem = f"{IDENTITY_ADMIN_KEY_ENV} must be one token of printable characters"
    else:
        issuer = urlsplit(auth.issuer)
        allowed = ("https",) if environment != LOCAL else ("https", "http")
        if issuer.scheme not in allowed or not issuer.hostname or issuer.username or issuer.password \
                or issuer.query or issuer.fragment:
            problem = f"{IDENTITY_ADMIN_KEY_ENV} needs an https:// {AUTH_ISSUER_ENV} without credentials or query"
    if problem is not None:
        if environment != LOCAL:
            raise IdentityConfigurationError(problem + ".")
        return None
    return IdentityEraserSettings(auth.issuer.rstrip("/") + "/admin/users/", key)


@dataclass(frozen=True)
class Settings:
    environment: str
    database_status: DatabaseStatus
    database_url: DatabaseUrl | None
    readiness_timeout_seconds: float = READINESS_TIMEOUT_SECONDS
    local_defaults: tuple[str, ...] = ()
    auth: AuthSettings = AuthSettings("unconfigured")
    decoder: DecoderSettings = DecoderSettings("none")
    feedback_comments: bool = False
    brain_pin: str | None = None  # off
    voice_sessions: bool = False  # VC-2, off
    speech_key: object | None = field(default=None, repr=False)  # VC-3: voice.tickets.SpeechKey

    identity_eraser: IdentityEraserSettings | None = field(default=None, repr=False)  # M2 B8c

    @property
    def database_ready_to_probe(self) -> bool:
        return self.database_status == "configured" and self.database_url is not None


def load_settings() -> Settings:
    """Validate startup configuration; refuse to boot when a fail-closed rule is violated."""
    environment = require_webhook_secret_at_boot()
    require_legacy_ingress()
    local_defaults = tuple(require_explicit_configuration_at_boot(environment))
    status, url = load_database_url(DATABASE_URL_ENV, environment)
    if status == "invalid" and environment != LOCAL:
        raise DatabaseConfigurationError(f"{DATABASE_URL_ENV} is not a supported PostgreSQL URL.")
    auth = load_auth_settings(environment)
    decoder = load_decoder_settings(environment)
    feedback_comments = load_feedback_comments(environment)
    brain_pin = load_brain_pin()
    voice_sessions = load_voice_sessions(environment)
    speech_key = load_speech_key(environment, voice_sessions)
    identity_eraser = load_identity_eraser(environment, auth)
    return Settings(environment=environment, database_status=status, database_url=url,
                    local_defaults=local_defaults, auth=auth, decoder=decoder, feedback_comments=feedback_comments,
                    brain_pin=brain_pin, voice_sessions=voice_sessions, speech_key=speech_key,
                    identity_eraser=identity_eraser)
