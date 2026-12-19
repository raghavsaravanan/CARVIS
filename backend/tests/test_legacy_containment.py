"""Containment of the legacy routes (roadmap "Legacy containment").

Outside ``CARVIS_ENV=local`` every route without user authentication answers 404 before anything of the request is read, and
the legacy lookup behind the webhook secret is off with them. In every environment the shop is the server's, never the
caller's, and no legacy route reads the ``/v1`` database. Vehicles and values here are invented.
"""
from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import conversation
import main
from api_v1.account import account_router
from api_v1.routes import router as v1_router
from legacy_containment import legacy_routes_on
from spec_retrieval import SpecificationRefusal

SECRET = "carvis-containment-secret"
HEADERS = {"x-vapi-secret": SECRET}
NOT_FOUND = {"detail": "Not Found"}
VEHICLE = {"year": "2020", "make": "simmotors", "model": "qzx"}
JPEG = b"\xff\xd8\xff\xe0demo"
FORM = {"question": "engine oil capacity with filter", "session_id": "s-1", "transmission": "6mt", **VEHICLE}
# None: CARVIS_ENV is not set. The last two are not valid environments.
OFF = [None, "", "staging", "production", "locale", "local,staging"]
OTHER_SHOP = "shop_other"


def flat_routes(routes):
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        else:
            yield from flat_routes(getattr(getattr(route, "original_router", None) or route, "routes", None) or [])


def contained_routes():
    return [route for route in flat_routes(main.app.routes) if getattr(type(route), "contained", False)]


def operations():
    return [(method, re.sub(r"\{generation\}", "1", re.sub(r"\{\w+\}", "x", route.path)).replace("/x/", "/{sid}/", 1)
             if route.path.startswith("/conversation/sessions/{session_id}/") else
             route.path.replace("{session_id}", "{sid}"))
            for route in contained_routes() for method in sorted(route.methods)]


@pytest.fixture
def lookup(monkeypatch):
    """The only way to evidence; records its arguments and refuses."""
    spy = AsyncMock(side_effect=SpecificationRefusal("No reviewed record.", "not_found"))
    monkeypatch.setattr(main, "search_top_chunk", spy)
    monkeypatch.setattr(main, "identify_component", AsyncMock(side_effect=AssertionError("no inference")))
    monkeypatch.setattr(main, "conversations", conversation.ConversationStore())
    monkeypatch.setenv("VAPI_WEBHOOK_SECRET", SECRET)
    monkeypatch.delenv("RENDER", raising=False)
    for name in ("qdrant", "embedder"):
        monkeypatch.setattr(main.app.state, name, None, raising=False)
    return spy


@pytest.fixture
def http(lookup):
    return TestClient(main.app)


def set_environment(monkeypatch, value):
    monkeypatch.delenv("CARVIS_ENV") if value is None else monkeypatch.setenv("CARVIS_ENV", value)


def shops(lookup):
    """The shop each lookup was asked for (``search_top_chunk(client, embedder, query, year, make, model, shop, context)``)."""
    return {call.args[6] for call in lookup.await_args_list}


# --- What is contained ---------------------------------------------------------------------------


def test_every_route_without_its_own_authentication_is_contained():
    """A new route on the app must be contained, or be named here on purpose."""
    v1 = {route.path for route in flat_routes([*v1_router.routes, *account_router.routes])}  # M2 B8c: account routes
    own_rules = {"/health", "/healthz", "/readyz", "/upload", "/vapi-tool"}
    others = {route.path for route in flat_routes(main.app.routes) if not getattr(type(route), "contained", False)}
    assert others == v1 | own_rules
    contained = {route.path for route in contained_routes()}
    assert "/vision-query" in contained and "/conversation/sessions" in contained
    assert len(contained_routes()) == 10


# --- Off outside local ---------------------------------------------------------------------------


@pytest.mark.parametrize("environment", OFF)
def test_only_local_turns_the_legacy_routes_on(monkeypatch, environment):
    monkeypatch.delenv("RENDER", raising=False)
    assert legacy_routes_on()
    set_environment(monkeypatch, environment)
    assert not legacy_routes_on()


def test_local_on_render_is_off(monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    assert not legacy_routes_on()


@pytest.mark.parametrize("environment", OFF)
@pytest.mark.parametrize("method, path", operations())
def test_contained_routes_answer_404_to_a_valid_session(http, lookup, monkeypatch, environment, method, path):
    telemetry = AsyncMock()
    monkeypatch.setattr(main, "_spacetime_call_reducer", telemetry)
    created = http.post("/conversation/sessions", json={"owner_name": "A", "vehicle": VEHICLE}).json()
    before = main.conversations.authenticate(created["session_id"], created["device_token"]).view()
    set_environment(monkeypatch, environment)
    sent = {"data": FORM, "files": {"file": ("f.jpg", JPEG, "image/jpeg")}} if path == "/vision-query" else \
        {"json": {"owner_name": "B", "vehicle": VEHICLE, **VEHICLE, "vapi_call_id": "v-1", "reason": "app"}} \
        if method in ("POST", "PUT") else {}
    response = http.request(method, path.replace("{sid}", created["session_id"]),
                            headers={"Authorization": f"Bearer {created['device_token']}"}, **sent)
    assert (response.status_code, response.json()) == (404, NOT_FOUND)
    assert main.conversations.authenticate(created["session_id"], created["device_token"]).view() == before
    assert not lookup.called and not main.identify_component.called and not telemetry.called


def asgi(path, headers, length=((b"content-length", b"500"),)):
    """One POST whose body must not be read; returns the status and the response headers."""
    sent = []

    async def receive():
        raise AssertionError("the body was read")

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": path, "raw_path": path.encode(), "root_path": "", "query_string": b"", "client": ("127.0.0.1", 1),
             "server": ("carvis", 80), "headers": [*length, *headers]}
    asyncio.run(main.app(scope, receive, send))
    return sent[0]["status"], dict(sent[0]["headers"])


@pytest.mark.parametrize("path", ["/vision-query", "/conversation/sessions", "/vapi-tool"])
def test_the_body_is_not_read_and_the_connection_closes(http, monkeypatch, path):
    monkeypatch.setenv("CARVIS_ENV", "staging")
    status, headers = asgi(path, [(b"x-vapi-secret", SECRET.encode())])
    assert status == 404 and headers[b"connection"] == b"close"


@pytest.mark.parametrize("path", ["/vision-query", "/vapi-tool"])
@pytest.mark.parametrize("length, closes", [(((b"transfer-encoding", b"chunked"),), True), ((), False)])
def test_only_an_unread_body_closes_the_connection(http, monkeypatch, path, length, closes):
    monkeypatch.setenv("CARVIS_ENV", "staging")
    status, headers = asgi(path, [(b"x-vapi-secret", SECRET.encode())], length)
    assert status == 404 and (headers.get(b"connection") == b"close") is closes


@pytest.mark.parametrize("environment", OFF)
def test_the_webhook_checks_its_secret_first_and_then_is_off(http, lookup, monkeypatch, environment):
    body = {"query": "engine oil capacity", **VEHICLE}
    assert http.post("/vapi-tool", json=body, headers=HEADERS).status_code == 200 and lookup.await_count == 1
    handled = []
    monkeypatch.setattr(main.conversations, "handle_call_event", handled.append)
    set_environment(monkeypatch, environment)
    for headers in ({}, {"x-vapi-secret": "wrong"}):
        assert http.post("/vapi-tool", json=body, headers=headers).status_code == 401
    ended = {"message": {"type": "status-update", "status": "ended", "call": {"id": "v-1"}}}
    for sent in (body, ended):
        response = http.post("/vapi-tool", json=sent, headers=HEADERS)
        assert (response.status_code, response.json()) == (404, NOT_FOUND)
    assert lookup.await_count == 1 and not handled


# --- The shop is the server's --------------------------------------------------------------------


@pytest.mark.parametrize("environment", OFF)
def test_version_2_of_the_webhook_is_not_contained(http, lookup, monkeypatch, environment):
    """It authenticates by itself and never falls back to the legacy handler."""
    handle = AsyncMock(return_value=JSONResponse({"results": []}))
    monkeypatch.setattr(main.vapi_ingress, "handle", handle)
    monkeypatch.setattr(main.app.state, "v1", SimpleNamespace(vapi=object()), raising=False)
    set_environment(monkeypatch, environment)
    answer = http.post("/vapi-tool", json={})
    assert (answer.status_code, answer.json(), handle.await_count) == (200, {"results": []}, 1)
    lookup.assert_not_awaited()


def tool_call(arguments, name="search_specification"):
    return {"message": {"toolCallList": [{"id": "tc-1", "function": {"name": name, "arguments": arguments}}]}}


ARGUMENTS = {"query": "engine oil capacity", **VEHICLE, "shop_id": OTHER_SHOP}


@pytest.mark.parametrize("body", [
    ARGUMENTS,
    {**tool_call(json.dumps({k: v for k, v in ARGUMENTS.items() if k != "shop_id"})), "shop_id": OTHER_SHOP},
    tool_call(json.dumps(ARGUMENTS)),
    tool_call(ARGUMENTS),
    {"message": {"toolCallList": [{"id": "tc-1", "parameters": ARGUMENTS}]}},
    {"parameters": ARGUMENTS},
    {"parameters": json.dumps(ARGUMENTS)},
], ids=["flat", "beside-the-call", "json-arguments", "arguments", "parameters", "nested", "nested-json"])
def test_the_webhook_ignores_a_shop_in_every_place_it_can_stand(http, lookup, body):
    response = http.post("/vapi-tool", json=body, headers=HEADERS)
    assert response.status_code == 200 and response.json()["results"][0]["status"] == "not_found", response.text
    assert shops(lookup) == {main.DEFAULT_SHOP_ID}


def test_handle_tool_call_ignores_a_shop(monkeypatch):
    asked = []
    monkeypatch.setattr(main, "_search_top_chunk_sync", lambda **kw: asked.append(kw["shop_id"]) or "text")
    main.handle_tool_call(tool_call(ARGUMENTS)["message"]["toolCallList"][0], 0, client=None, embedder=None)
    assert asked == [main.DEFAULT_SHOP_ID]


@pytest.mark.parametrize("sent", [{}, {"shop_id": OTHER_SHOP}], ids=["omitted", "sent"])
def test_vision_query_uses_the_servers_shop(http, lookup, sent):
    response = http.post("/vision-query", data={**FORM, **sent}, files={"file": ("f.jpg", JPEG, "image/jpeg")})
    assert response.json()["status"] == "not_found", response.text  # the lookup's refusal, not the containment
    assert shops(lookup) == {main.DEFAULT_SHOP_ID}


@pytest.mark.parametrize("sent", [{}, {"shop_id": OTHER_SHOP}], ids=["omitted", "sent"])
def test_a_conversation_uses_the_servers_shop_when_created_and_when_its_vehicle_changes(http, sent):
    created = http.post("/conversation/sessions", json={"owner_name": "A", "vehicle": {**VEHICLE, **sent}})
    assert created.status_code == 200, created.text
    sid, token = created.json()["session_id"], created.json()["device_token"]
    session = main.conversations.authenticate(sid, token)
    assert session.vehicle.shop_id == main.DEFAULT_SHOP_ID
    changed = http.put(f"/conversation/sessions/{sid}/vehicle", json={**VEHICLE, "year": "2021", **sent},
                       headers={"Authorization": f"Bearer {token}"})
    assert changed.status_code == 200, changed.text
    assert (session.vehicle.year, session.vehicle.shop_id) == ("2021", main.DEFAULT_SHOP_ID)


# --- No /v1 database -----------------------------------------------------------------------------


class Untouchable:
    """Stands for the /v1 runtime and session factory. ``vapi`` is the one attribute version 2's dispatch may read."""

    vapi = None

    def __getattr__(self, name):
        raise AssertionError(f"a legacy route read the /v1 database ({name})")

    def __call__(self, *args, **kwargs):
        raise AssertionError("a legacy route opened a /v1 session")


def test_legacy_routes_never_read_the_v1_database(http, lookup, monkeypatch):
    for name in ("v1", "db_session_factory"):
        monkeypatch.setattr(main.app.state, name, Untouchable(), raising=False)
    created = http.post("/conversation/sessions", json={"owner_name": "A", "vehicle": VEHICLE}).json()
    auth = {"Authorization": f"Bearer {created['device_token']}"}
    base = f"/conversation/sessions/{created['session_id']}"
    assert http.get(base, headers=auth).status_code == 200
    call = http.post(f"{base}/calls", headers=auth, json={}).json()
    assert http.post(f"{base}/calls/{call['generation']}/bind", headers=auth, json={"vapi_call_id": "v-1"}).status_code == 200
    assert http.post("/vapi-tool", json=ARGUMENTS, headers=HEADERS).status_code == 200
    assert "session_id" in http.post("/vision-query", data=FORM, files={"file": ("f.jpg", JPEG, "image/jpeg")}).json()
    assert lookup.await_count == 2
