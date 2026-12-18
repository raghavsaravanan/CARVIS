"""M2 B10, staging plan gap 4: the local call page forwards six /v1 requests with the token, and nothing else.

A real local HTTP server on 127.0.0.1 with a fake forwarder; nothing reaches staging, Vapi or the Internet.
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import re
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

OPS = Path(__file__).resolve().parents[1] / "ops" / "staging"
spec = importlib.util.spec_from_file_location("call_page", OPS / "call_page.py")
call_page = importlib.util.module_from_spec(spec)
spec.loader.exec_module(call_page)

TOKEN = "eyJ-test-access-token-value"
ID = "0190abcd-0000-7000-8000-00000000beef"


@pytest.fixture
def served():
    sent = []

    def send(api, token, path, body):
        sent.append((api, token, path, body))
        return 201, json.dumps({"ok": True}).encode()

    server = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = server.server_address[1]
    server.RequestHandlerClass = call_page.handler("https://staging.example.test", TOKEN, port, send)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield port, sent
    finally:
        server.shutdown()
        server.server_close()


def request(port, method, path, body=b"{}", **headers):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json", **headers}
    connection.request(method, path, body=body if method == "POST" else None, headers=headers)
    response = connection.getresponse()
    return response.status, response.read()


@pytest.mark.parametrize("path,name", [
    ("/api/vehicles", "create_vehicle"), (f"/api/vehicles/{ID}/confirm", "confirm_vehicle"),
    ("/api/conversations", "create_conversation"), (f"/api/conversations/{ID}/calls", "start_call"),
    (f"/api/calls/{ID}/bind", "bind_call"), (f"/api/calls/{ID}/end", "end_call")])
def test_the_six_requests_are_forwarded_with_the_token(served, path, name):
    port, sent = served
    status, body = request(port, "POST", path, b'{"a": 1}')
    assert status == 201 and TOKEN.encode() not in body
    assert sent == [("https://staging.example.test", TOKEN, path, b'{"a": 1}')]
    assert call_page.route(path) == name


@pytest.mark.parametrize("path", [
    "/api/me", "/api/vehicles/decode", f"/api/vehicles/{ID}", f"/api/vehicles/{ID}/restore", "/api/workspaces",
    f"/api/calls/{ID}/bind/x", f"/api/calls/{ID.upper()}/bind", "/api/calls/../me", "/v1/vehicles", "/api/vehicles?x=1",
    f"/api/turns/{ID}/feedback", "//evil.example/api/vehicles"])
def test_nothing_else_is_forwarded(served, path):
    port, sent = served
    assert request(port, "POST", path)[0] == 404 and sent == []


@pytest.mark.parametrize("headers", [{"Host": "evil.example"}, {"Origin": "https://evil.example"},
                                     {"Origin": "null"}, {"Content-Type": "text/plain"}])
def test_another_site_cannot_drive_it(served, headers):
    port, sent = served
    assert request(port, "POST", "/api/vehicles", **headers)[0] == 404 and sent == []


def test_a_large_body_is_refused(served):
    port, sent = served
    assert request(port, "POST", "/api/vehicles", b"{" + b" " * (20 * 1024) + b"}")[0] == 404 and sent == []


def test_the_page_is_served_and_holds_no_key_or_token(served):
    port, _ = served
    status, body = request(port, "GET", "/")
    page = body.decode()
    assert status == 200 and "<title>Carvis staging call</title>" in page and TOKEN not in page
    assert request(port, "GET", "/api/vehicles")[0] == 404
    assert not re.search(r"(?i)(api[_-]?key|token|secret)\s*[:=]\s*['\"][A-Za-z0-9-]{8,}", page)


def test_the_page_starts_calls_with_only_the_two_variables_and_invented_data():
    page = (OPS / "call-page.html").read_text()
    assert "variableValues: { carvis_call_id: carvisCallId, bind_nonce: bindNonce }" in page
    assert page.count("variableValues") == 1
    assert 'year: 2030, make: "Carvis", model: "Testbed"' in page
    assert "7.7 liters" in page  # the invented value of staging_synthetic
    assert "Authorization" not in page and "fetch(path" in page  # it talks only to this local process


def test_forward_sends_a_bearer_post_to_v1(monkeypatch):
    seen = {}

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            return b"{}"

    def urlopen(request, timeout):
        seen.update(url=request.full_url, method=request.get_method(), auth=request.get_header("Authorization"),
                    timeout=timeout)
        return Response()

    monkeypatch.setattr(call_page.urllib.request, "urlopen", urlopen)
    assert call_page.forward("https://staging.example.test/", TOKEN, f"/api/calls/{ID}/bind", b"{}") == (200, b"{}")
    assert seen == {"url": f"https://staging.example.test/v1/calls/{ID}/bind", "method": "POST",
                    "auth": f"Bearer {TOKEN}", "timeout": 20}


@pytest.mark.parametrize("api", ["http://staging.example.test", "https://staging.example.test/v1",
                                 "https://user:pw@staging.example.test", "staging.example.test"])
def test_only_an_https_address_without_a_path(monkeypatch, api):
    monkeypatch.setattr("sys.argv", ["call_page.py", "--api", api])
    with pytest.raises(SystemExit):
        call_page.main()
