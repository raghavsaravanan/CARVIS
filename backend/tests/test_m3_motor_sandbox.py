"""M3 MOTOR sandbox validation script, prepared and never run here. Its guards, and what it prints, with an injected fetch
that returns the synthetic fixture: no network, no key, no MOTOR data. Invented keys and an ``.invalid`` host only."""
from __future__ import annotations

import ast
import io
import urllib.parse
from pathlib import Path

import pytest

from ops import motor_sandbox
from ops.motor_sandbox import ENV_BASE, ENV_PRIVATE, ENV_PUBLIC, run
from tests.test_m3_motor import FLUIDS, SPECIFICATIONS

SCRIPT = Path(motor_sandbox.__file__)
ENV = {ENV_PUBLIC: "sim-public-key-not-real", ENV_PRIVATE: "sim-private-key-not-real",
       ENV_BASE: "https://sandbox.example.invalid/v1"}
AUTHORIZED = ["--owner-authorization", "owner 2026-12-19 accepted the sandbox terms (simulated)"]
VEHICLE = ["--make", "simmotors", "--model", "sim_one", "--year", "2021", "--content-version", "sim-content-1"]
PATHS = ["--specifications-path", "/Simulated/Specifications?Year=2021"]


class Recorder:
    def __init__(self, *answers: bytes, error: Exception | None = None):
        self.answers, self.error, self.calls = list(answers), error, []

    def __call__(self, url, headers):
        self.calls.append((url, dict(headers)))
        if self.error:
            raise self.error
        return self.answers.pop(0)


def ran(argv, env=ENV, fetch=None) -> tuple[int, str, Recorder]:
    fetch = fetch or Recorder(SPECIFICATIONS.read_bytes())
    out = io.StringIO()
    return run(argv, env, fetch, now=lambda: 1798761600, out=out), out.getvalue(), fetch


def test_it_refuses_to_start_without_the_flag(capsys):
    fetch = Recorder()
    with pytest.raises(SystemExit) as caught:
        ran(VEHICLE + PATHS, fetch=fetch)
    assert caught.value.code == 2 and fetch.calls == []


@pytest.mark.parametrize("value", ["yes", "owner accepted", "owner 2026-12-19", "owner 2026-12-19 ", "Owner 2026-12-19 x"])
def test_it_refuses_to_start_without_the_owners_authorization(value):
    code, out, fetch = ran(["--owner-authorization", value] + VEHICLE + PATHS)
    assert code == 2 and "owner-authorization" in out and fetch.calls == []


@pytest.mark.parametrize("env", [
    {}, {k: v for k, v in ENV.items() if k != ENV_PRIVATE}, {**ENV, ENV_PUBLIC: " "},
    {**ENV, ENV_BASE: "http://sandbox.example.invalid/v1"}, {**ENV, ENV_BASE: "https://u:p@sandbox.example.invalid"},
    {**ENV, ENV_BASE: "https://sandbox.example.invalid/v1?x=1"}, {**ENV, ENV_BASE: "sandbox.example.invalid"},
])
def test_it_refuses_to_start_without_safe_settings(env):
    code, out, fetch = ran(AUTHORIZED + VEHICLE + PATHS, env=env)
    assert code == 2 and fetch.calls == []
    assert "sim-private-key-not-real" not in out


@pytest.mark.parametrize("path", ["Simulated/Specifications", "//other.invalid/x", "https://other.invalid/x",
                                  "/Simulated/Spec ifications", "/Simulated/Specifications#x", "/a\n/b"])
def test_it_refuses_a_path_that_is_not_a_plain_path(path):
    code, out, fetch = ran(AUTHORIZED + VEHICLE + ["--specifications-path", path])
    assert code == 2 and fetch.calls == []


def test_it_makes_signed_read_only_gets_and_prints_only_counts_and_reasons():
    code, out, fetch = ran(AUTHORIZED + VEHICLE + PATHS + ["--lookup-path", "/Simulated/Vehicles?Year=2021"],
                           fetch=Recorder(b'{"Body": []}', SPECIFICATIONS.read_bytes()))
    assert code == 0
    assert out.splitlines() == [
        "lookup: 12 bytes received",
        "items mapped: 3, items refused: 7",
        "refused 1: a unit that the contract cannot express",
        "refused 1: a vehicle attribute that the contract cannot express",
        "refused 1: a vehicle attribute without a reviewed translation",
        "refused 1: another vehicle than the registered one",
        "refused 1: inactive",
        "refused 1: qualifiers have no structured mapping",
        "refused 1: taxonomy and position do not resolve to a whole subject",
    ]
    assert len(fetch.calls) == 2
    url, headers = fetch.calls[1]
    parts = urllib.parse.urlsplit(url)
    assert (parts.scheme, parts.netloc, parts.path) == ("https", "sandbox.example.invalid", "/v1/Simulated/Specifications")
    query = dict(urllib.parse.parse_qsl(parts.query))
    assert query["Year"] == "2021" and query["Scheme"] == "Shared" and query["XDate"] == "1798761600"
    assert query["ApiKey"] == ENV[ENV_PUBLIC] and "sim-private-key-not-real" not in url
    # the signature covers the full path, base path included
    from brain.motor import signature
    assert query["Sig"] == signature(ENV[ENV_PUBLIC], ENV[ENV_PRIVATE], "GET", 1798761600, "/v1/Simulated/Specifications")
    for secret in (ENV[ENV_PRIVATE], ENV[ENV_PUBLIC], query["Sig"], "sandbox.example.invalid", "900001", "SimMotors",
                   "143", "Wheel nut"):
        assert secret not in out


def test_a_fluid_response_prints_its_refusals():
    code, out, _ = ran(AUTHORIZED + VEHICLE + PATHS, fetch=Recorder(FLUIDS.read_bytes()))
    assert code == 0 and out.splitlines()[0] == "items mapped: 0, items refused: 3"


@pytest.mark.parametrize("error, line", [
    (OSError("https://sandbox.example.invalid/v1/x?Sig=secret"), "failed: OSError"),
    (motor_sandbox.urllib.error.HTTPError("https://sandbox.example.invalid/x?Sig=s", 403, "no", {}, None), "failed: HTTP 403"),
])
def test_a_failure_prints_its_type_or_status_never_the_url(error, line):
    code, out, _ = ran(AUTHORIZED + VEHICLE + PATHS, fetch=Recorder(error=error))
    assert code == 1 and out.strip() == line


def test_an_unreadable_response_is_refused_by_rule():
    code, out, _ = ran(AUTHORIZED + VEHICLE + PATHS, fetch=Recorder(b"<xml/>"))
    assert code == 1 and out.strip() == "refused: the response is not JSON in UTF-8 with unique keys"


def test_the_script_writes_nothing_logs_nothing_and_calls_no_model():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
                for alias in node.names} | {(node.module or "").split(".")[0] for node in ast.walk(tree)
                                            if isinstance(node, ast.ImportFrom)}
    assert not imported & {"logging", "sqlite3", "psycopg", "sqlalchemy", "anthropic", "openai", "llama_parse",
                           "tempfile", "shutil", "pickle", "db"}
    calls = [node.func for node in ast.walk(tree) if isinstance(node, ast.Call)]
    assert not {f.id for f in calls if isinstance(f, ast.Name)} & {"open", "build", "load", "print_exc"}
    assert not {f.attr for f in calls if isinstance(f, ast.Attribute)} & {
        "write", "write_text", "write_bytes", "build", "load", "dump", "mkdir", "execute"}
    source = SCRIPT.read_text(encoding="utf-8")
    assert "motor.com" not in source.lower() and "http://" not in source


def test_the_redirect_handler_follows_nothing():
    assert motor_sandbox._NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://other.invalid") is None
