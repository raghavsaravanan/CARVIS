"""The browser page for the live voice test (M2 B10, staging plan part B), served on this Mac only.

    python backend/ops/staging/call_page.py --api https://carvis-staging.onrender.com [--port 8765]

Asks for the test user's access token (never on the command line) and serves ``call-page.html`` at
http://127.0.0.1:8765/. The page talks to Vapi itself, with the public key that the tester types into it. The six ``/v1``
requests it needs go through this process, which adds the token, so the token never reaches the browser and the API
needs no cross-origin rule. Only those six requests are forwarded; nothing is logged but the method, the route's name
and the status.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PAGE = Path(__file__).with_name("call-page.html")
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
ROUTES = {  # page path -> (name, API path)
    re.compile(r"/api/vehicles"): "create_vehicle",
    re.compile(rf"/api/vehicles/{UUID}/confirm"): "confirm_vehicle",
    re.compile(r"/api/conversations"): "create_conversation",
    re.compile(rf"/api/conversations/{UUID}/calls"): "start_call",
    re.compile(rf"/api/calls/{UUID}/bind"): "bind_call",
    re.compile(rf"/api/calls/{UUID}/end"): "end_call",
}
MAX_BODY = 16 * 1024


def route(path: str) -> str | None:
    return next((name for pattern, name in ROUTES.items() if pattern.fullmatch(path)), None)


def forward(api: str, token: str, path: str, body: bytes) -> tuple[int, bytes]:
    request = urllib.request.Request(api.rstrip("/") + "/v1" + path.removeprefix("/api"), data=body, method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                              "Accept": "application/json", "User-Agent": "carvis-call-page/1"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, response.read(MAX_BODY * 4)
    except urllib.error.HTTPError as error:
        return error.code, error.read(MAX_BODY * 4)
    except (urllib.error.URLError, TimeoutError, OSError):
        return 502, json.dumps({"error": "the staging API could not be reached"}).encode()


def handler(api: str, token: str, port: int, send=forward):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # the default would print request lines with IDs
            pass

        def _answer(self, status: int, body: bytes, kind: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _local(self) -> bool:
            # Another site in the same browser must not drive this process (DNS rebinding, cross-site requests).
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in allowed_hosts and (
                origin is None or origin in {f"http://{h}" for h in allowed_hosts})

        def do_GET(self) -> None:
            if not self._local() or self.path != "/":
                return self._answer(404, b"{}")
            self._answer(200, PAGE.read_bytes(), "text/html; charset=utf-8")

        def do_POST(self) -> None:
            name = route(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            if not self._local() or name is None or self.headers.get("Content-Type") != "application/json" \
                    or not 0 <= length <= MAX_BODY:
                return self._answer(404, b"{}")
            status, body = send(api, token, self.path, self.rfile.read(length))
            print(f"POST {name} {status}", file=sys.stderr, flush=True)
            self._answer(status, body)

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", required=True, help="the staging API's https:// address")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?/?", args.api):
        parser.error("--api must be an https:// address without a path")
    token = (os.getenv("STAGING_ACCESS_TOKEN") or "").strip() or getpass.getpass("Test user's access token: ").strip()
    if not token:
        raise SystemExit("No token.")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler(args.api, token, args.port))
    print(f"Open http://127.0.0.1:{args.port}/ (Ctrl-C ends it)", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
