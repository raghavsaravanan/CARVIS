"""M4-13: the ``CARVIS_WEB_ORIGINS`` allowlist for the manager web dashboard (``backend/web_origins.py``).

No allowlist (the default) adds no cross-origin header anywhere; a listed origin gets them on ``/v1`` only; any other
origin, a repeated ``Origin`` and the legacy routes get none. Requests go through the full ``main.app`` stack, wrapped
in a middleware with a given list (``main.app``'s own list is read once, when ``main`` is imported). No route
here reaches a database: ``/v1`` answers 503 without a runtime, which is enough to see the headers.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
from web_origins import (ALLOWED_HEADERS, WEB_ORIGINS_ENV, WebOriginsError, WebOriginsMiddleware,
                         boot_web_origins, load_web_origins)

BACKEND = Path(main.__file__).resolve().parent
DASHBOARD = "https://manager.example.com"
LOCAL_DASHBOARD = "http://localhost:8787"
PREFLIGHT = {"Access-Control-Request-Method": "PATCH",
             "Access-Control-Request-Headers": "authorization, content-type, idempotency-key"}


def cors(response) -> dict[str, str]:
    return {name: value for name, value in response.headers.items() if name.lower().startswith("access-control-")}


@pytest.fixture
def allowed():
    return TestClient(WebOriginsMiddleware(main.app, origins=(DASHBOARD, LOCAL_DASHBOARD)))


# --- no allowlist: the API is unchanged ------------------------------------------------------------------------------

def test_main_app_has_no_allowlist_by_default():
    client = TestClient(main.app)
    response = client.get("/v1/me", headers={"Origin": DASHBOARD})
    assert cors(response) == {}
    assert "origin" not in response.headers.get("vary", "").lower()
    preflight = client.options("/v1/jobs/x", headers={"Origin": DASHBOARD, **PREFLIGHT})
    assert cors(preflight) == {}
    assert preflight.status_code == 405  # the application's own answer, as before


def test_empty_list_passes_everything_through():
    client = TestClient(WebOriginsMiddleware(main.app, origins=()))
    assert cors(client.get("/v1/me", headers={"Origin": DASHBOARD})) == {}
    assert client.options("/v1/me", headers={"Origin": DASHBOARD, **PREFLIGHT}).status_code == 405


# --- a listed origin -------------------------------------------------------------------------------------------------

def test_allowed_origin_gets_headers_on_v1(allowed):
    response = allowed.get("/v1/me", headers={"Origin": DASHBOARD})
    assert response.headers["access-control-allow-origin"] == DASHBOARD
    assert "X-Request-ID" in response.headers["access-control-expose-headers"]
    assert "Origin" in response.headers["vary"]
    assert "access-control-allow-credentials" not in response.headers
    assert response.headers["cache-control"] == "no-store"  # the /v1 headers are still there
    assert response.json()["error"]["code"]  # the application's envelope, unchanged


def test_allowed_origin_preflight_is_answered(allowed):
    response = allowed.options("/v1/jobs/00000000-0000-0000-0000-000000000000", headers={"Origin": DASHBOARD,
                                                                                          **PREFLIGHT})
    assert response.status_code == 204
    assert response.headers["access-control-allow-origin"] == DASHBOARD
    assert set(response.headers["access-control-allow-methods"].split(", ")) == {"GET", "POST", "PATCH", "DELETE"}
    assert response.headers["access-control-allow-headers"] == ALLOWED_HEADERS
    assert "access-control-allow-credentials" not in response.headers
    assert response.content == b""


def test_local_loopback_origin(allowed):
    assert allowed.get("/v1/me", headers={"Origin": LOCAL_DASHBOARD}).headers[
        "access-control-allow-origin"] == LOCAL_DASHBOARD


# --- anything else gets nothing --------------------------------------------------------------------------------------

@pytest.mark.parametrize("origin", ["https://evil.example.com", "https://manager.example.com.evil.example",
                                    "http://manager.example.com", "https://manager.example.com:8443", "null",
                                    "HTTPS://MANAGER.EXAMPLE.COM/", "https://manager.example.co"])
def test_other_origins_get_no_headers(allowed, origin):
    response = allowed.get("/v1/me", headers={"Origin": origin})
    assert cors(response) == {}
    preflight = allowed.options("/v1/me", headers={"Origin": origin, **PREFLIGHT})
    assert preflight.status_code == 405
    assert cors(preflight) == {}


def test_no_origin_gets_no_headers(allowed):
    assert cors(allowed.get("/v1/me")) == {}


def test_repeated_origin_gets_no_headers(allowed):
    response = allowed.get("/v1/me", headers=[("Origin", DASHBOARD), ("Origin", DASHBOARD)])
    assert cors(response) == {}


@pytest.mark.parametrize("path", ["/healthz", "/readyz", "/health", "/vapi-tool", "/v1x/me", "/v2/me"])
def test_only_v1_paths(allowed, path):
    assert cors(allowed.get(path, headers={"Origin": DASHBOARD})) == {}


def test_response_cannot_carry_its_own_cross_origin_headers(allowed, monkeypatch):
    """A listed origin's response carries exactly the middleware's headers, never a route's own."""
    from starlette.responses import PlainTextResponse

    main.app.add_api_route("/v1/__cors_probe", lambda: PlainTextResponse(
        "x", headers={"Access-Control-Allow-Credentials": "true", "Access-Control-Allow-Origin": "*"}))
    route = main.app.router.routes[-1]
    try:
        response = allowed.get("/v1/__cors_probe", headers={"Origin": DASHBOARD})
    finally:
        main.app.router.routes.remove(route)
    assert response.headers.get_list("access-control-allow-origin") == [DASHBOARD]
    assert "access-control-allow-credentials" not in response.headers


# --- the setting -----------------------------------------------------------------------------------------------------

def test_unset_and_blank_mean_empty():
    assert load_web_origins("production", {}) == ()
    assert load_web_origins("production", {WEB_ORIGINS_ENV: " , ,"}) == ()


def test_list_is_canonical_and_deduplicated():
    value = f" {DASHBOARD} ,https://Manager.Example.com,https://other.example:8443,{DASHBOARD}"
    assert load_web_origins("production", {WEB_ORIGINS_ENV: value}) == (DASHBOARD, "https://other.example:8443")


def test_loopback_http_only_in_local():
    assert load_web_origins("local", {WEB_ORIGINS_ENV: "http://localhost:8787,http://127.0.0.1:8787,http://[::1]:8787"}) \
        == ("http://localhost:8787", "http://127.0.0.1:8787", "http://[::1]:8787")
    for environment in ("staging", "production"):
        with pytest.raises(WebOriginsError):
            load_web_origins(environment, {WEB_ORIGINS_ENV: "http://localhost:8787"})


@pytest.mark.parametrize("value", ["*", "https://*.example.com", "null", "https://example.com/", "https://example.com/app",
                                   "https://example.com?x=1", "https://example.com#x", "https://user@example.com",
                                   "ftp://example.com", "example.com", "http://example.com", "https://example.com:99999",
                                   "https://exa mple.com", "http://localhost.example.com", "https://"])
def test_unacceptable_values_refuse_boot_everywhere(value):
    for environment in ("local", "staging", "production"):
        with pytest.raises(WebOriginsError) as raised:
            load_web_origins(environment, {WEB_ORIGINS_ENV: f"{DASHBOARD},{value}"})
        message = str(raised.value)  # names the setting, never the value
        assert message.startswith(WEB_ORIGINS_ENV) and DASHBOARD not in message and "example.com" not in message


@pytest.mark.parametrize("value", ["https://manager.example.com:443", "HTTPS://manager.example.com:443",
                                   "https://manager.example.com:0443"])
def test_a_default_port_refuses_boot(value):
    """A browser never sends a scheme's default port in ``Origin``, so ``https://x:443`` (or ``http://x:80``) could
    never match: it refuses boot, with a message that says to leave the default port out."""
    for environment in ("local", "staging", "production"):
        with pytest.raises(WebOriginsError) as raised:
            load_web_origins(environment, {WEB_ORIGINS_ENV: value})
        message = str(raised.value)
        assert message.startswith(WEB_ORIGINS_ENV) and "default port" in message and "example.com" not in message
    with pytest.raises(WebOriginsError, match="default port"):
        load_web_origins("local", {WEB_ORIGINS_ENV: "http://localhost:80"})
    # Any other port is the browser's own form and stays accepted.
    assert load_web_origins("local", {WEB_ORIGINS_ENV: "https://manager.example.com:444,http://localhost:8080"}) == (
        "https://manager.example.com:444", "http://localhost:8080")


def test_boot_reads_the_environment():
    assert boot_web_origins({WEB_ORIGINS_ENV: DASHBOARD}) == (DASHBOARD,)
    assert boot_web_origins({}) == ()
    assert boot_web_origins({"CARVIS_ENV": "local", WEB_ORIGINS_ENV: LOCAL_DASHBOARD}) == (LOCAL_DASHBOARD,)
    for environment in ("", "staging", "production", "nonsense"):  # anything but local is strict
        with pytest.raises(WebOriginsError):
            boot_web_origins({"CARVIS_ENV": environment, WEB_ORIGINS_ENV: LOCAL_DASHBOARD})
    assert main.WEB_ORIGINS == ()  # the suite's own boot: unset


def _start(value: str) -> subprocess.CompletedProcess:
    """Load ``main:app`` the way ``uvicorn main:app`` does (default ``--lifespan auto``), in a fresh interpreter."""
    env = {**os.environ, WEB_ORIGINS_ENV: value, "PYTHONDONTWRITEBYTECODE": "1"}
    code = ("import uvicorn; config = uvicorn.Config('main:app', lifespan='auto'); config.load(); import main; "
            "print('LOADED', [m.kwargs.get('origins') for m in main.app.user_middleware "
            "if m.cls.__name__ == 'WebOriginsMiddleware'])")
    return subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env, capture_output=True, text=True,
                          timeout=120)


@pytest.mark.parametrize("value", ["*", "https://example.com/app", "http://manager.example.com"])
def test_unacceptable_value_refuses_boot_under_uvicorn(value):
    started = _start(value)
    assert started.returncode != 0
    assert "LOADED" not in started.stdout
    assert "WebOriginsError" in started.stderr and value not in started.stderr.split("WebOriginsError", 1)[1]


def test_acceptable_value_boots():
    started = _start(DASHBOARD)
    assert started.returncode == 0, started.stderr[-2000:]
    assert f"LOADED [('{DASHBOARD}',)]" in started.stdout  # the app's middleware got the list read at boot
