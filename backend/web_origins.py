"""Cross-origin access to ``/v1`` for the manager web dashboard (roadmap 15, M4-13; ``web/``).

``CARVIS_WEB_ORIGINS`` is a comma-separated allowlist of exact origins, empty by default. Empty means no
cross-origin header is ever added and preflights reach the application as before, so the API is unchanged unless it is
configured. When it is set:

- only ``/v1`` paths are affected; the legacy routes, ``/healthz`` and ``/readyz`` never answer cross-origin;
- a request whose single ``Origin`` header is exactly one of the listed origins gets
  ``Access-Control-Allow-Origin: <that origin>`` and ``Vary: Origin``; any other origin gets nothing added;
- a preflight (``OPTIONS`` with ``Access-Control-Request-Method``) from a listed origin is answered here, 204, with
  the methods and headers the dashboard uses; from any other origin it reaches the application unchanged;
- there is no wildcard and no ``Access-Control-Allow-Credentials``: the dashboard sends a bearer token in
  ``Authorization``, never a cookie.

An origin is ``https://host[:port]``; ``http://`` is accepted only for a loopback host (``localhost``, ``127.0.0.1``,
``[::1]``) with ``CARVIS_ENV=local``. A scheme's default port (``https://host:443``, ``http://host:80``) is refused,
because a browser never sends it in ``Origin``, so it could never match. Anything else (a wildcard, ``null``, a path, a
query, credentials, another scheme) refuses boot in every environment (``main`` reads it at import, :func:`boot_web_origins`), so a mistyped origin never
silently widens or narrows the list. The value is never
logged or echoed.
"""
from __future__ import annotations

import os
import re
from typing import Any, Mapping
from urllib.parse import urlsplit

from api_v1.errors import is_v1_path
from webhook_auth import LOCAL

WEB_ORIGINS_ENV = "CARVIS_WEB_ORIGINS"
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
DEFAULT_PORTS = {"https": 443, "http": 80}  # never in a browser's Origin header
ALLOWED_METHODS = "GET, POST, PATCH, DELETE"
ALLOWED_HEADERS = "Authorization, Content-Type, Idempotency-Key, X-Workspace-Id, X-Request-ID"
EXPOSED_HEADERS = "X-Request-ID, Idempotency-Replayed"
MAX_AGE_SECONDS = "600"

_HOST = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")
_ORIGIN = b"origin"
_REQUEST_METHOD = b"access-control-request-method"


class WebOriginsError(RuntimeError):
    """``CARVIS_WEB_ORIGINS`` holds something that is not an acceptable origin. Names the setting only."""


def _origin(value: str, environment: str) -> str | None:
    """The canonical form of one configured origin, or ``None`` when it is not acceptable. Raises
    :class:`WebOriginsError` for a scheme's default port, with its own message."""
    if not value.isascii() or not value.isprintable() or "*" in value:
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname
    if not host or parts.username or parts.password or parts.path or parts.query or parts.fragment:
        return None
    if "?" in value or "#" in value or not (_HOST.fullmatch(host) or host == "::1"):
        return None
    scheme = parts.scheme.lower()
    if scheme == "http":
        if host not in LOOPBACK_HOSTS or environment != LOCAL:
            return None
    elif scheme != "https":
        return None
    if port == DEFAULT_PORTS[scheme]:
        raise WebOriginsError(f"{WEB_ORIGINS_ENV}: leave out the default port (:443 for https://, :80 for http://); "
                              "a browser never sends it in Origin, so the origin could never match.")
    shown = f"[{host}]" if ":" in host else host
    canonical = f"{scheme}://{shown}" + (f":{port}" if port is not None else "")
    return canonical if value.lower() == canonical else None


def load_web_origins(environment: str, environ: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """The allowlist, in order and without duplicates; empty when unset. Raises :class:`WebOriginsError`."""
    environ = os.environ if environ is None else environ
    raw = environ.get(WEB_ORIGINS_ENV) or ""
    origins: list[str] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        origin = _origin(item, environment)
        if origin is None:
            raise WebOriginsError(f"{WEB_ORIGINS_ENV} must be a comma-separated list of https://host[:port] origins "
                                  "(http:// only for a loopback host with CARVIS_ENV=local), without wildcards.")
        if origin not in origins:
            origins.append(origin)
    return tuple(origins)


def boot_web_origins(environ: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """The allowlist for ``main``, read when ``main`` is imported, so an unacceptable value fails the import and the
    server never starts (a raise inside the lifespan would not stop uvicorn's default ``--lifespan auto``). Only
    ``CARVIS_ENV=local`` admits loopback ``http://`` origins; an unset or unknown environment is treated as not local
    (the lifespan's own guard refuses an unknown one)."""
    environ = os.environ if environ is None else environ
    environment = (environ.get("CARVIS_ENV") or "").strip().lower()
    return load_web_origins(LOCAL if environment == LOCAL else "production", environ)


class WebOriginsMiddleware:
    """Pure ASGI over an allowlist already validated (:func:`boot_web_origins`); it reads no setting itself."""

    def __init__(self, app: Any, origins: tuple[str, ...]) -> None:
        self.app = app
        self.origins = frozenset(origins)

    def _allowed(self, scope: dict) -> bytes | None:
        """The request's one ``Origin`` when it is listed; ``None`` otherwise (absent, repeated or not listed)."""
        values = [value for name, value in scope.get("headers", []) if name.lower() == _ORIGIN]
        if len(values) != 1:
            return None
        try:
            origin = values[0].decode("ascii")
        except UnicodeDecodeError:
            return None
        return values[0] if origin in self.origins else None

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or not self.origins or not is_v1_path(scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        origin = self._allowed(scope)
        if origin is None:
            await self.app(scope, receive, send)
            return
        preflight = scope.get("method") == "OPTIONS" and any(
            name.lower() == _REQUEST_METHOD for name, _ in scope.get("headers", []))
        if preflight:
            await send({"type": "http.response.start", "status": 204, "headers": [
                (b"access-control-allow-origin", origin),
                (b"access-control-allow-methods", ALLOWED_METHODS.encode("ascii")),
                (b"access-control-allow-headers", ALLOWED_HEADERS.encode("ascii")),
                (b"access-control-max-age", MAX_AGE_SECONDS.encode("ascii")),
                (b"vary", b"Origin"),
                (b"cache-control", b"no-store"),
            ]})
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_with_origin(message: dict) -> None:
            if message["type"] == "http.response.start":
                headers = [(name, value) for name, value in message.get("headers", [])
                           if not name.lower().startswith(b"access-control-")]
                headers += [(b"access-control-allow-origin", origin),
                            (b"access-control-expose-headers", EXPOSED_HEADERS.encode("ascii")),
                            (b"vary", b"Origin")]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_origin)
