"""M2 B7b-2: source registration before transmission, and the parser adapter. No network: every socket is refused, and the
LlamaParse client is a recorded, hand-written synthetic response (``fixtures/ingest/README.md``)."""
from __future__ import annotations

import json
import socket
import sys
import types
from pathlib import Path

import pytest

from brain import sources
from brain.entries import Refused
from brain.sources import LlamaParseAdapter, ParserError, Transcript, pages_of, parse, permit, register

RECORDED = Path(__file__).parent / "fixtures" / "ingest" / "llamaparse-sim-one.json"
ORIGINAL = b"%PDF-1.7\n% synthetic stand-in for an invented SimMotors manual\n"
DOCUMENT = {"title": "SimMotors Sim One service manual (simulated)", "publisher": "SimMotors (fictional)",
            "doc_type": "service_manual", "provenance": "Written for CARVIS. Every name and value is invented."}
VEHICLE = {"make": "simmotors", "model": "sim_one", "year_from": 2020, "year_to": 2021}


VERSION = "0.6.94-test"


def rights(cloud: bool, model: bool | None = None) -> dict:
    return {"basis": "synthetic", "reference": "Invented for CARVIS tests", "allow_store": True,
            "allow_cloud_parse": cloud, "allow_external_model": cloud if model is None else model, "allow_excerpt": True}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any connection or name lookup fails the test."""
    def refuse(*_args, **_kwargs):
        raise AssertionError("a test reached the network")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


class Recorded:
    """A client that answers with the recorded response and remembers what it was given."""
    def __init__(self, response=None):
        self.response = json.loads(RECORDED.read_text()) if response is None else response
        self.sent: list[bytes] = []

    async def aget_json(self, path):
        self.sent.append(Path(path).read_bytes())
        return self.response


class Spy:
    def __init__(self, client):
        self.client, self.calls = client, 0

    def __call__(self):
        self.calls += 1
        return self.client


def test_the_recorded_response_parses_with_permission():
    spy = Spy(Recorded())
    pages = parse(register(ORIGINAL, "application/pdf", DOCUMENT, rights(True), VEHICLE), ORIGINAL, LlamaParseAdapter(VERSION, spy))
    assert spy.calls == 1 and spy.client.sent == [ORIGINAL]  # exactly the registered bytes went out
    assert [page.number for page in pages.pages] == [12, 13]
    assert pages.parser == "llamaparse" and pages.cloud and pages.source_sha256 == sources.sha256(ORIGINAL)
    assert pages.parser_version.startswith("llama-parse ")


@pytest.mark.parametrize("cloud,model,data,media_type,message", [
    (False, True, ORIGINAL, "application/pdf", "do not permit a cloud parser"),
    (True, False, ORIGINAL, "application/pdf", "do not permit an external model"),
    (True, True, ORIGINAL + b" ", "application/pdf", "not the registered one"),
    (True, True, ORIGINAL, "text/markdown", "does not read text/markdown"),
])
def test_nothing_is_sent_without_a_registered_permission(cloud, model, data, media_type, message):
    """07: no cloud parser and no external model receives a source without source-specific permission."""
    spy = Spy(Recorded())
    registration = register(ORIGINAL, media_type, DOCUMENT, rights(cloud, model), VEHICLE)
    with pytest.raises(Refused, match=message):
        parse(registration, data, LlamaParseAdapter(VERSION, spy))
    assert spy.calls == 0 and spy.client.sent == []  # the client is not even made


def test_a_real_source_cannot_be_registered_yet():
    with pytest.raises(Refused, match="rights.basis"):
        register(ORIGINAL, "application/pdf", DOCUMENT, {**rights(True), "basis": "licensed"}, VEHICLE)
    with pytest.raises(Refused, match="allow_store"):
        register(ORIGINAL, "application/pdf", DOCUMENT, {**rights(True), "allow_store": False}, VEHICLE)
    with pytest.raises(Refused, match="vehicle"):
        register(ORIGINAL, "application/pdf", DOCUMENT, rights(True), {**VEHICLE, "year_from": 2022})


def test_a_local_parser_needs_no_cloud_permission():
    text = "<!-- page 3 -->\n# Wheels\n\nText.\n<!-- page 4 -->\nMore.\n".encode()
    pages = parse(register(text, "text/markdown", DOCUMENT, rights(False), VEHICLE), text, Transcript())
    assert [(page.number, page.markdown) for page in pages.pages] == [(3, "# Wheels\n\nText."), (4, "More.")]
    assert not pages.cloud


@pytest.mark.parametrize("text,message", [
    (b"# No page mark\n", "page mark"), (b"intro\n<!-- page 1 -->\nx\n", "page mark"), (b"\xff\xfe", "UTF-8"),
    (b"<!-- page 2 -->\nx\n<!-- page 1 -->\ny\n", "pages out of order"),
    (b"<!-- page 1 -->\nx\n<!-- page 1 -->\ny\n", "pages out of order"), (b"<!-- page 1 -->\n\n", "pages.0.markdown")])
def test_a_bad_transcript_is_refused(text, message):
    with pytest.raises(Refused, match=message):
        parse(register(text, "text/markdown", DOCUMENT, rights(False), VEHICLE), text, Transcript())


def _with(**page):
    return [{"pages": [{"page": 1, "md": "# x", "success": True, **page}]}]


@pytest.mark.parametrize("response,message", [
    ([], "no result"), ({}, "no result"), ([{"text": "x"}], "without pages"), (_with(success=False), "failed"),
    (_with(page=0), "number"), (_with(page="1"), "number"), (_with(page=True), "number"), (_with(md=None), "text"),
    (_with(md="  \n"), "text"), ([{"pages": []}], "no pages"),
    ([{"pages": [{"page": 1, "md": "a"}]}, {"pages": [{"page": 1, "md": "b"}]}], "twice"),
])
def test_an_unexpected_response_is_refused(response, message):
    with pytest.raises(ParserError, match=message):
        pages_of(response)
    with pytest.raises(Refused, match=message):
        parse(register(ORIGINAL, "application/pdf", DOCUMENT, rights(True), VEHICLE), ORIGINAL,
              LlamaParseAdapter(VERSION, lambda: Recorded(response)))


def test_a_provider_failure_names_no_content():
    class Failing:
        async def aget_json(self, path):
            raise RuntimeError("Wheel nut 143 N·m leaked in an error")
    with pytest.raises(Refused) as error:
        parse(register(ORIGINAL, "application/pdf", DOCUMENT, rights(True), VEHICLE), ORIGINAL,
              LlamaParseAdapter(VERSION, lambda: Failing()))
    assert "RuntimeError" in str(error.value) and "143" not in str(error.value)


def test_a_slow_provider_times_out():
    class Slow:
        async def aget_json(self, path):
            import asyncio
            await asyncio.sleep(5)
    with pytest.raises(Refused, match="TimeoutError"):
        parse(register(ORIGINAL, "application/pdf", DOCUMENT, rights(True), VEHICLE), ORIGINAL,
              LlamaParseAdapter(VERSION, lambda: Slow(), timeout=0.05))


def test_the_real_client_needs_a_key_and_asks_the_service_not_to_keep_the_source(monkeypatch):
    monkeypatch.delenv(sources.API_KEY_ENV, raising=False)
    monkeypatch.setitem(sys.modules, "llama_parse", None)  # importing it would fail the test
    registration = register(ORIGINAL, "application/pdf", DOCUMENT, rights(True), VEHICLE)
    with pytest.raises(Refused, match="LLAMA_CLOUD_API_KEY is not set"):
        parse(registration, ORIGINAL, LlamaParseAdapter(VERSION))
    made = {}

    class Fake:
        def __init__(self, **options):
            made.update(options)

        async def aget_json(self, path):
            return json.loads(RECORDED.read_text())
    monkeypatch.setitem(sys.modules, "llama_parse", types.SimpleNamespace(LlamaParse=Fake))
    monkeypatch.setenv(sources.API_KEY_ENV, "test-not-a-key")
    parse(registration, ORIGINAL, LlamaParseAdapter(VERSION))
    assert made["do_not_cache"] is True and made["invalidate_cache"] is True and made["ignore_errors"] is False
    assert made["system_prompt"] == sources.PARSE_PROMPT and made["max_timeout"] == 600 and made["version"] == VERSION


def test_the_prompt_is_the_prototypes():
    import ingest
    assert sources.PARSE_PROMPT == ingest.PARSE_PROMPT


@pytest.mark.parametrize("version", ["latest", "LATEST", "", "a b", "x" * 40])
def test_the_service_version_is_pinned(version):
    from brain.entries import UsageError
    with pytest.raises(UsageError):
        LlamaParseAdapter(version)
