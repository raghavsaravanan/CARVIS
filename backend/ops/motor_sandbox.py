"""MOTOR DaaS sandbox validation, prepared and NOT run (M3, owner decision 15, M-1). Run only as the run sheet says
(``checkpoints/m3-motor-2026-12-18/sandbox-run-sheet.md``), after the owner has accepted the sandbox terms.

    python -m ops.motor_sandbox --owner-authorization "owner YYYY-MM-DD <reference>" \\
        --make KEY --model KEY --year YYYY --content-version VERSION \\
        --specifications-path PATH [--lookup-path PATH]

- It refuses to start without ``--owner-authorization`` in that form, without the three environment variables
  ``MOTOR_SANDBOX_PUBLIC_KEY``, ``MOTOR_SANDBOX_PRIVATE_KEY`` and ``MOTOR_SANDBOX_BASE_URL`` (https, host only), or with a
  path that is not a plain path. No key and no URL is in this repository.
- It makes at most two signed, read-only ``GET`` requests: the optional vehicle lookup (VIN or year/make/model) and the
  Specifications request, with the paths copied from the documentation. It follows no redirect.
- It runs :func:`brain.motor.to_draft` in memory and prints only counts and refusal reasons. It writes no file, database
  row or log, calls no model, and never prints a URL, a signature, a key, an ID or any value of a response. An error is
  printed as its type or HTTP status only.
- The rights that ``to_draft`` requires can only be ``synthetic`` today (contract gap 1). The draft is never built into
  an entry file or stored; the rights' reference says that the data is not synthetic.

Exit status: 0 done, 1 refused or failed, 2 usage error.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from typing import Callable, Mapping

from brain.entries import Refused, Rights
from brain.motor import MAX_RESPONSE_BYTES, signed_query, to_draft
from brain.sources import Vehicle

ENV_PUBLIC, ENV_PRIVATE, ENV_BASE = "MOTOR_SANDBOX_PUBLIC_KEY", "MOTOR_SANDBOX_PRIVATE_KEY", "MOTOR_SANDBOX_BASE_URL"
AUTHORIZATION = re.compile(r"owner \d{4}-\d{2}-\d{2} \S.{0,200}")
PATH = re.compile(r"/(?!/)[A-Za-z0-9/._~%=&-]*(?:\?[A-Za-z0-9._~%=&,:-]*)?")
TIMEOUT_SECONDS = 20
# In memory only. No basis fits sandbox data; this one exists only because to_draft's checks require a Rights value.
RIGHTS = Rights(basis="synthetic", reference="NOT SYNTHETIC: MOTOR sandbox evaluation, in memory only, never stored",
                allow_store=True, allow_cloud_parse=False, allow_external_model=False, allow_excerpt=False)

Fetch = Callable[[str, Mapping[str, str]], bytes]  # (url, headers) -> body; raises on failure


class Usage(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # a signed query is never sent to another place
        return None


def _fetch(url: str, headers: Mapping[str, str]) -> bytes:
    """One GET. Never logs; the caller prints only the error's type or status."""
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(urllib.request.Request(url, headers=dict(headers), method="GET"), timeout=TIMEOUT_SECONDS) as answer:
        data = answer.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise Refused("the response is larger than 20 MB")
    return data


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m ops.motor_sandbox")
    parser.add_argument("--owner-authorization", required=True)
    parser.add_argument("--make", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--content-version", required=True)
    parser.add_argument("--specifications-path", required=True)
    parser.add_argument("--lookup-path")
    return parser.parse_args(argv)


def _settings(arguments: argparse.Namespace, env: Mapping[str, str]) -> tuple[str, str, str, Vehicle]:
    if not AUTHORIZATION.fullmatch(arguments.owner_authorization):
        raise Usage('--owner-authorization must read "owner YYYY-MM-DD <reference>".')
    public, private, base = (env.get(name, "").strip() for name in (ENV_PUBLIC, ENV_PRIVATE, ENV_BASE))
    if not (public and private and base):
        raise Usage(f"{ENV_PUBLIC}, {ENV_PRIVATE} and {ENV_BASE} must be set.")
    parts = urllib.parse.urlsplit(base)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise Usage(f"{ENV_BASE} must be an https URL without credentials, query or fragment.")
    for path in filter(None, (arguments.specifications_path, arguments.lookup_path)):
        if not PATH.fullmatch(path):
            raise Usage("A path must be a plain path beginning with one /.")
    try:
        vehicle = Vehicle(make=arguments.make, model=arguments.model, year_from=arguments.year, year_to=arguments.year)
    except ValueError:
        raise Usage("--make and --model must be keys (lowercase letters, digits, _), --year a year.") from None
    return public, private, base.rstrip("/"), vehicle


def _get(fetch: Fetch, base: str, public: str, private: str, path: str, now: int) -> bytes:
    """``path`` relative to the base URL's path, signed over the full path. The signed URL never leaves this function."""
    full = urllib.parse.urlsplit(base).path + path
    route, _, query = full.partition("?")
    signed = urllib.parse.urlencode(signed_query(public, private, "GET", now, route))
    return fetch(f"{base}{path}{'&' if query else '?'}{signed}", {"Accept": "application/json"})


def run(argv: list[str] | None, env: Mapping[str, str], fetch: Fetch = _fetch, now: Callable[[], int] = None,
        out=sys.stdout) -> int:
    try:
        arguments = _arguments(argv)
        public, private, base, vehicle = _settings(arguments, env)
    except Usage as error:
        print(str(error), file=out)
        return 2
    clock = now or (lambda: int(time.time()))
    try:
        if arguments.lookup_path:
            lookup = _get(fetch, base, public, private, arguments.lookup_path, clock())
            print(f"lookup: {len(lookup)} bytes received", file=out)
            del lookup
        response = _get(fetch, base, public, private, arguments.specifications_path, clock())
        mapped = to_draft(response, vehicle, RIGHTS, content_version=arguments.content_version)
        del response
    except urllib.error.HTTPError as error:
        print(f"failed: HTTP {error.code}", file=out)
        return 1
    except Refused as error:  # names the rule, never content
        print(f"refused: {error}", file=out)
        return 1
    except Exception as error:  # noqa: BLE001 - its message may hold the URL
        print(f"failed: {type(error).__name__}", file=out)
        return 1
    mapped_items = len(mapped.draft.records) if mapped.draft else 0
    print(f"items mapped: {mapped_items}, items refused: {len(mapped.refused)}", file=out)
    reasons = Counter(re.sub(r"^contract: record item-\d+: ", "contract: ", r.reason) for r in mapped.refused)
    for reason, count in sorted(reasons.items()):
        print(f"refused {count}: {reason}", file=out)
    del mapped
    return 0


def main() -> int:
    import os

    return run(sys.argv[1:], os.environ)


if __name__ == "__main__":
    sys.exit(main())
