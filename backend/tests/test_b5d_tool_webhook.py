# ci-shard: db-12
"""M2 B5d: version 2 of ``/vapi-tool``.

Each test names the B5 design's test ID (design section 10.1). No server can run version 2 (T-SET-1 in
``test_b5c_call_bind.py``): these tests give the app its ingress object, with Vapi in memory. Evidence is synthetic and its
vehicle is fictional. Time passes by moving a call's times as the superuser with triggers off.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import re
import time

import httpx
import pytest
from qdrant_client import QdrantClient
from sqlalchemy.ext.asyncio import AsyncSession

import main
from api_v1.auth import TOOL_CALLS_PER_MINUTE, TOOL_REQUESTS_PER_SECOND, V1Runtime
from conversation import TOOL_NAMES
from conversation_store import store as cs
from db.readiness import UnsafeLogin
from qdrant_v2 import configure, upsert_records
from spec_extract import extract_records
from spec_retrieval import SpecificationRefusal, lookup
from spec_schema import Vehicle
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b4_migration import (add_conversation, add_snapshot, admin, app, login,  # noqa: F401
                                     people, tenant_connection, wait_until_blocked)
from tests.test_b5c_call_bind import CHANGES, calling, forced, head, moved, stored  # noqa: F401
from tests.test_b6_history import headers
from tests.test_specs_v2 import Embeddings, reviewed
from vapi import ingress, question
from webhook_auth import rotating_secret_authorized

SECRET, PREVIOUS = "current-webhook-secret", "previous-webhook-secret"
COLLECTION = "carvis_specs_v2_b5d"
CAR = {"year": "2031", "make": "zorvane", "model": "quell nine"}  # fictional
PAGE = """Note: Zqanswer fasteners are cleaned first.

## Synthetic fasteners
| Application | Torque |
| --- | --- |
| Wheel nuts | 101 N·m |
| Camber bolt | 202 N·m |

## Synthetic capacity
| Item | Condition | Unit | 6MT | CVT |
| --- | --- | --- | --- | --- |
| Engine oil | When replacing engine oil and oil filter | L | 4.5 | 9.9 |
| Engine oil | When replacing engine oil only | L | 4.3 | 9.7 |

## Synthetic suspension height
| Model | Front | Rear | Unit |
| --- | --- | --- | --- |
| 17-inch model | 133 | 120 | mm |
| 18-inch model | 138 | 125 | mm |
"""
TORQUE = "What is the wheel nut torque?"
OIL = "engine oil capacity with the filter"
HEIGHT = "front suspension height"


@pytest.fixture(scope="module")
def evidence():
    records = extract_records([{"page": 1, "markdown": PAGE}], Vehicle(shop_id="shop_demo", **CAR),
                              document_ref="synthetic", source_file="synthetic.pdf", document_hash="a" * 64,
                              parser_version="synthetic")
    client = QdrantClient(":memory:")
    configure(client, COLLECTION)
    upsert_records(client, Embeddings(), [reviewed(r) for r in records if r.record_kind == "specification"], COLLECTION)
    yield client
    client.close()


class Lookups:
    """Counts lookups; ``during`` runs inside the next one."""

    def __init__(self, original):
        self.original, self.count, self.during = original, 0, None

    async def __call__(self, *args, **kwargs):
        self.count += 1
        action, self.during = self.during, None
        if action is not None:
            await asyncio.to_thread(action)
        return await self.original(*args, **kwargs)


@pytest.fixture(autouse=True)
def server(evidence, monkeypatch):
    """The app as version 2 sees it, with a short wait. Any use of the legacy conversation path fails the test."""
    monkeypatch.setenv("VAPI_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("VAPI_WEBHOOK_SECRET_PREVIOUS", PREVIOUS)
    monkeypatch.setattr(main, "COLLECTION_NAME", COLLECTION)
    monkeypatch.setattr(main.app.state, "qdrant", evidence, raising=False)
    monkeypatch.setattr(main.app.state, "embedder", Embeddings(), raising=False)
    monkeypatch.setattr(ingress, "WAIT_SECONDS", 0.3)
    monkeypatch.setattr(ingress, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(main, "conversations", None)
    monkeypatch.setattr(main, "conversation_tools", None)
    lookups = Lookups(main.search_top_chunk)
    monkeypatch.setattr(main, "search_top_chunk", lookups)
    monkeypatch.setattr(main, "_snapshot_lookup", transport_lookup)
    return lookups


PRODUCTION_LOOKUP = main._snapshot_lookup  # refuses every question; see test_the_server_never_looks_up_outside_the_brain


async def transport_lookup(query: str, vehicle: dict[str, str], context: dict[str, str]):
    """A stand-in for the transport tests only (bind, renewal, replay, read-back, refusal mapping): a search of the
    fixture's evidence through ``main.search_top_chunk``, in the default shop. The server's own lookup searches nothing
    and refuses, because in version 2 only the Brain answers."""
    return await main.search_top_chunk(main.app.state.qdrant, main.app.state.embedder, query, vehicle["year"],
                                       vehicle["make"], vehicle["model"], main.DEFAULT_SHOP_ID, context)


def tool(id_, name="lookup_spec", **arguments) -> dict:
    return {"id": id_, "type": "function", "function": {"name": name, "arguments": arguments}}


def message(*calls, vapi_id="vapi-1", **change) -> dict:
    return {"message": {"type": "tool-calls", "call": {"id": vapi_id}, "toolCallList": list(calls), **change}}


async def post(client, body, secret=SECRET, **extra):
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return await client.post("/vapi-tool", content=content, headers={"x-vapi-secret": secret, **extra})


async def ask(phone, *calls, **change) -> list[dict]:
    response = await post(phone.client, message(*calls, **change))
    assert response.status_code == 200 and set(response.json()) == {"results"}, response.text
    return response.json()["results"]


def result(entry) -> dict:
    return json.loads(entry["result"])


def statuses(entries) -> list[str]:
    return [result(e)["status"] for e in entries]


def job(scratch, p, who="a", workspace=None, year=2031, not_applicable=(), **attributes) -> dict:
    """``who``'s open conversation about the fictional car with these attributes."""
    names = "".join(f", {name}" for name in attributes)
    values = "".join(", '" + value.replace("'", "''") + "'" for value in attributes.values())
    vehicle = str(app(scratch, p, who, f"INSERT INTO carvis.vehicles (workspace_id, year, make, model, not_applicable{names})"
                      f" VALUES ('{workspace or p['w' + who]}', {year}, 'Zorvane', 'Quell Nine', "
                      f"'{{{','.join(not_applicable)}}}'{values}) RETURNING id")[0][0])
    snapshot = add_snapshot(scratch, p, who, vehicle)
    return {"vehicle": vehicle, "snapshot": snapshot, "conversation": add_conversation(scratch, p, who, snapshot)}


async def on_a_call(phone, conversation, vapi_id="vapi-1") -> dict:
    call = await phone.dial(conversation, vapi_id)
    response = await phone.bind(call, vapi_id)
    assert response.status_code == 200, response.text
    return call


def talking(scratch, login, people, scenario, c=None, **options):
    """``scenario(phone, provider)`` during ``a``'s bound call ``vapi-1`` in the conversation ``c``."""
    c = c or job(scratch, people)

    async def steps(phone, provider):
        c["call"] = (await on_a_call(phone, c["conversation"]))["call_id"]
        return await scenario(phone, provider)
    return calling(login, steps, **options)


def each(scratch, login, people, changes, one) -> dict:
    """``one(phone, provider, c, vapi_id, change)`` for each change, with a vehicle, a conversation and a bound call of its
    own."""
    async def steps(phone, provider):
        out, phone.runtime.bind_total.limit = {}, 1000
        for n, change in enumerate(changes):
            c = await in_thread(job, scratch, people)
            c["call"] = (await on_a_call(phone, c["conversation"], f"vapi-{n}"))["call_id"]
            out[change] = await one(phone, provider, c, f"vapi-{n}", change)
        return out
    return calling(login, steps)


def rows(scratch, table, columns="count(*)") -> list:
    return admin(scratch, f"SELECT {columns} FROM carvis.{table}" + ("" if "count" in columns else " ORDER BY 1"))


def in_thread(function, *args):
    return asyncio.to_thread(function, *args)


# --- the words of a question (T-TOOL-2, T-TOOL-4), without a database ---------------------------------------------------

def config(**attributes) -> dict:
    """A snapshot's configuration; a value is known, ``None`` is unknown and ``...`` not applicable."""
    state = {None: {"state": "unknown"}, ...: {"state": "not_applicable"}}
    return {"year": 2031, "make": " Zorvane", "model": "Quell Nine", "attributes": {
        name: state.get(value) or {"state": "known", "value": value} for name, value in attributes.items()}}


def checked(query, args=None, **attributes):
    return question.check(query, args or {}, question.vehicle_of(config(**attributes)))


def test_no_listed_word_is_a_vehicle_or_another_system():
    """Design 6.4: a new word is a reviewed change. Nor do listed words that stand together make one: every way to cut a
    name of the list into listed words is refused, after the car's own make too."""
    cars = """acura audi bmw buick cadillac chevrolet chevy chrysler dodge fiat ford genesis gmc honda hyundai infiniti
        jaguar jeep kia lexus lincoln mazda mercedes benz mini mitsubishi nissan porsche ram rivian scion smart subaru suzuki
        tesla toyota volkswagen vw volvo
        accent accord altima ascent baja bolt-ev bronco brz camaro camry canyon challenger charger civic colorado compass
        corolla corvette crosstrek dart durango edge element equinox escape escort expedition explorer fiesta fit flex focus
        forester frontier fusion gladiator golf impala impreza insight journey jetta juke leaf legacy liberty mustang neon note
        odyssey optima outback passat patriot pilot prius ranger rogue sentra sierra silverado solterra sonata soul spark sport
        sti tacoma tahoe titan transit traverse tundra up versa volt wrangler wrx yaris z one two three
        manual automatic auto cvt mt dct turbo hybrid electric diesel base premium limited touring sedan coupe wagon hatchback
        awd fwd rwd gt ltd plus l s e x m am ion canam plugin im new inch usdm jdm euro california federal""".split()
    systems = """transmission gearbox differential transfer brake caliper rotor coolant radiator clutch steering axle hub
        cylinder head valve spark rod main bearing turbocharger exhaust battery gear housing caps or not both except
        instead than other another old left right""".split()
    assert question.WORDS.isdisjoint(cars) and question.WORDS.isdisjoint(systems)

    def cuts(name):
        yield from ([name[:n], *rest] for n in range(1, len(name)) if name[:n] in question.WORDS for rest in cuts(name[n:]))
        if name in question.WORDS:
            yield [name]
    split = [" ".join(cut) for name in (*cars, "is", "aspec") for cut in cuts(name)]
    assert {"is", "out back", "i on", "plug in", "a spec"} <= set(split)
    for name in split:
        for text in ("wheel nut torque on the {}", "wheel nut torque on my Zorvane {}", "the {} wheel nut torque", "{} wheel nut torque"):
            assert checked(text.format(name)) == "clarification", (text, name)
    for car in ("Zorvane", "Quell Nine", "Zorvane Quell Nine", "Quell Nine 2031", "Zorvane's"):
        for name in (*split, "a", "i", "in", "on", "it", "any", "car", "value", "spec", "back"):  # one letter or word more
            assert checked(f"wheel nut torque on the {car} {name}") == "clarification", (car, name)
    assert all(word.strip("'").isalpha() and question.tokens(word) == (word,) for word in question.WORDS)
    assert not any(phrase[0] in question.WORDS for phrase in question._SPELLED)


KNOWN = {"transmission": "6-Speed Manual", "wheel_size": '18"'}


@pytest.mark.parametrize("query,args,expected", [
    (TORQUE, {}, None), ("What’s the wheel-nut torque, please?", {}, None),
    ("2031 Zorvane Quell Nine wheel nut torque", {}, None), ("QUELL-NINE wheel nut torque", {}, None),
    ("6MT engine oil capacity with the filter", {}, None), ("six speed manual engine oil change", {}, None),
    ("front ride height on the 18 inch wheels", {}, None), ('front ride height for 18" wheels', {}, None),
    (TORQUE, {"year": "2031", "make": "ZORVANE", "model": "Quell Nine", "transmission": "6MT", "wheel_size": "18-inch"}, None),
    (TORQUE, {"component": "wheel fastener", "operation": "installation", "spec_type": "torque"}, None),
    ("What is the wheel nut torque?", {}, None), ("How much is the oil capacity with the filter", {}, None),
    ("what camber is", {}, "clarification"), ("camber out of spec", {}, None), ("What oil do I need on the Zorvane", {}, None),
    ("What torque is required for the wheel nuts", {}, None), ("my Zorvane's wheel nut torque", {}, None),
    ("What torque should I use on the 2031 Quell Nine with 18-inch wheels for the lug nuts?", {}, None),
    ("2031 Zorvane Quell Nine 6MT engine oil capacity with a filter", {}, None), ("oil drain plug torque", {}, None),
    ("On my Zorvane, what is the wheel nut torque?", {}, None), ("For a 2031 Quell Nine, how much oil with the filter?", {}, None),
    ("I need the wheel nut torque", {}, None),
    ("rear ride height", {"component": "suspension_height_rear"}, None),
    # another vehicle in listed words (the last word of each is missing from the list, or not in its place)
    ("What is the wheel nut torque on the Zorvane IS?", {}, "clarification"), ("wheel nut torque for that IS", {}, "clarification"),
    ("the IS recommended wheel nut torque", {}, "clarification"),
    ("wheel nut torque on the Zorvane Out-Back", {}, "clarification"), ("Quell Nine Plus wheel nut torque", {}, "clarification"),
    ("Quell Nine L wheel nut torque", {}, "clarification"), ("wheel nut torque on the Can-Am", {}, "clarification"),
    ("wheel nut torque on the 2031 Quell Nine Plug-in", {}, "clarification"), ("Zorvane Plug-in wheel nut torque", {}, "clarification"),
    ("wheel nut torque on my plug-in", {}, "clarification"), ("wheel nut torque on the Quell Nine I'm", {}, "clarification"),
    ("wheel nut torque on the Quell Nine A-Spec", {}, "clarification"), ("wheel nut torque, the A-Spec", {}, "clarification"),
    ("wheel nut torque on the Zorvane A", {}, "clarification"), ("wheel nut torque on the Zorvane i", {}, "clarification"),
    ("New Quell Nine wheel nut torque", {}, "clarification"), ("wheel nut torque on the i", {}, "clarification"),
    ("the A wheel nut torque", {}, "clarification"), ("wheel nut torque on the A", {}, "clarification"),
    ("wheel nut torque IS", {}, "clarification"),
    # both axles
    ("front and rear suspension height", {}, "clarification"), ("front and back ride height", {}, "clarification"),
    ("what is the rear ride spec", {"component": "suspension_height_front"}, "clarification"),
    # another vehicle
    ("2030 wheel nut torque", {}, "vehicle_conflict"), ("wheel nut torque for the CVT", {}, "vehicle_conflict"),
    ("17-inch front ride height", {}, "vehicle_conflict"), ("6MT or CVT oil capacity", {}, "vehicle_conflict"),
    (TORQUE, {"year": "2030"}, "vehicle_conflict"), (TORQUE, {"make": "Toyota"}, "vehicle_conflict"),
    (TORQUE, {"model": "Quell"}, "vehicle_conflict"), (TORQUE, {"transmission": "cvt"}, "vehicle_conflict"),
    (TORQUE, {"trim": "Limited"}, "vehicle_conflict"), (TORQUE, {"engine_code": "fa24"}, "vehicle_conflict"),
    ("Toyota wheel nut torque", {"year": "2030"}, "vehicle_conflict"),
    # not understood
    ("Toyota Camry wheel nut torque", {}, "clarification"), ("Quell wheel nut torque", {}, "clarification"),
    ("Quell Ten wheel nut torque", {}, "clarification"), ("manual wheel nut torque", {}, "clarification"),
    ("wheel nut torque for the 5-speed manual", {}, "clarification"), ("wheel nut torque Limited", {}, "clarification"),
    ("19.5 inch wheel nut torque", {}, "clarification"), ("23-inch wheel nut torque", {}, "clarification"),
    ("is the wheel nut torque 101", {}, "clarification"), ("'31 wheel nut torque", {}, "clarification"),
    ("transmission oil capacity with the filter", {}, "clarification"), ("wheel nut torque СVT", {}, "clarification"),
    ("wheel nut torque ２０３０", {}, "clarification"), ("oil capacity with or without the filter", {}, "clarification"),
    (TORQUE, {"component": "spark plug"}, "clarification"), (TORQUE, {"spec_type": "x"}, "clarification"),
    (TORQUE, {"transmission": "manual"}, "clarification")])
def test_the_words_of_a_question(query, args, expected):
    assert checked(query, args, **KNOWN) == expected


@pytest.mark.parametrize("value", ["5-speed manual", "manual", "6-speed", "Lineartronic CVT", "unknown", "", None, ...])
def test_an_unrecognised_variant_is_absent(value):
    """E-6: never a guess and never a filter. A question or an argument that names one is refused."""
    vehicle = question.vehicle_of(config(transmission=value, wheel_size=value, trim="Base", market="US", engine="2.0"))
    assert vehicle == CAR
    assert checked("6MT wheel nut torque", transmission=value) == "vehicle_conflict"
    assert checked(TORQUE, {"transmission": "6mt"}, transmission=value) == "vehicle_conflict"


def test_a_model_name_that_holds_a_variant_gives_none():
    """The question's variants would otherwise reach the filter through the car's own name."""
    vehicle = {**CAR, "model": "quell cvt"}
    assert question.check("Quell CVT oil capacity with the filter", {}, vehicle) is not None
    assert question.check(TORQUE, {}, {**CAR, "model": "-"}) is None


def looked_up(query, evidence, args=None, **attributes) -> tuple[str, str | None]:
    """The status and answer of version 2 for this vehicle."""
    class Found:
        def __init__(self, arguments):
            self.args = arguments

        text = ingress._ToolCall.text

    async def find(q, vehicle, context):
        return lookup(evidence, Embeddings(), COLLECTION, q,
                      Vehicle(shop_id="shop_demo", **{k: vehicle[k] for k in CAR}), context)

    work = ingress._Work(V1Runtime("local", None, None, None), find, "vapi-1", [], 0)
    stored_, turn = asyncio.run(work._lookup(config(**attributes), query, Found({"query": query, **(args or {})})))
    assert ("answer_text" in turn) == (stored_["status"] == "answered") and "answer" not in stored_
    return stored_["status"], turn.get("answer_text")


@pytest.mark.parametrize("value,expected", [
    ("6MT", "4.5"), ("6-speed manual", "4.5"), ("CVT", "9.9"), ("5-speed manual", None), ("Lineartronic CVT", None),
    (None, None), (..., None)])
def test_records_that_differ_by_variant_are_never_chosen_by_a_guess(evidence, value, expected):
    """T-TOOL-2 (I-38): the recognised variant selects; with any other state the disagreement stays visible."""
    status, answer = looked_up(OIL, evidence, transmission=value)
    assert (status, expected in (answer or "")) == ("answered", True) if expected else status == "clarification"
    status, answer = looked_up(TORQUE, evidence, transmission=value)  # this record names no variant
    assert status == "answered" and "101 newton-meters" in answer


def test_wheel_sizes_select_the_same_way(evidence):
    for value, expected in (('18"', "138"), ("17 inch", "133"), ("18x8.5", None), (None, None)):
        status, answer = looked_up(HEIGHT, evidence, wheel_size=value)
        assert (expected in answer) if expected else status == "clarification"


QUESTIONS = ["oil capacity with and without the filter", "oil capacity without and with the filter",
             "wheel nut and camber bolt torque", "torque", "oil capacity", "wheel nut", "suspension height", OIL, TORQUE,
             HEIGHT, "engine oil capacity without the filter", "camber bolt torque", "camber and lug nut torque",
             "oil drain plug torque", "17 inch and 18 inch front height", "6MT and CVT oil capacity with filter",
             "2030 wheel nut torque", "2031 wheel nut torque", "CVT oil capacity with filter", "rear suspension height",
             "front suspension height 17-inch", "intake manifold bolt torque", "engine oil overhaul capacity", "nonsense"]
ARGUMENTS = [{}, {"component": "camber_fastener"}, {"component": "engine_oil"}, {"component": "wheel_fastener"},
             {"operation": "oil_only"}, {"operation": "oil_and_filter"}, {"operation": "installation"},
             {"spec_type": "torque"}, {"spec_type": "fluid_capacity"}, {"spec_type": "dimension"}, {"year": "2030"},
             {"model": "other"}]


def test_version_2_refuses_wherever_the_lookup_of_today_does(evidence):
    """T-TOOL-4 (I-40): never an answer where today's lookup, given the same vehicle and arguments, refuses; and where both
    answer, the same text."""
    both = 0
    for query, args, size in itertools.product(QUESTIONS, ARGUMENTS, (None, "18-inch")):
        attributes = {"transmission": "6mt", "wheel_size": size}
        codes = {**{k: v for k, v in attributes.items() if v}, **{k: v for k, v in args.items() if k in question.CODES}}
        car = Vehicle(shop_id="shop_demo", **{**CAR, **{k: v for k, v in args.items() if k in CAR}})
        try:
            today = cs.json.dumps([r.numeric_value for r in lookup(
                evidence, Embeddings(), COLLECTION, query, car, codes).records])
        except SpecificationRefusal:
            today = None
        status, answer = looked_up(query, evidence, args, **attributes)
        if status == "answered":
            assert today is not None and json.loads(today)[0] in answer, (query, args)
            both += 1
        for phrase in ("with and without", "without and with", "wheel nut and camber", "camber and lug"):
            assert phrase not in query or status != "answered"
    assert both > 20


# --- the rendered entry (T-TOOL-3), the credential (T-WH-1) -----------------------------------------------------------

def test_an_entry_holds_only_the_listed_keys():
    event = {"tool": "lookup_spec", "source": "s", "status": "answered", "source_grounded": True, "vehicle": "x", "extra": 1}
    entry = ingress.render("lookup_spec", "t", event, "Text 5.")
    assert entry == {"name": "lookup_spec", "toolCallId": "t",
                     "result": '{"status": "answered", "source_grounded": true, "answer": "Text 5.", "source": "s"}',
                     "message": {"type": "request-complete", "role": "assistant", "content": "Text 5."}}
    unavailable = {"name": "lookup_spec", "toolCallId": "t", "result": '{"status": "unavailable"}'}
    assert ingress.render("lookup_spec", "t", event, None) == unavailable  # the text has been purged
    other = ingress.render("look_at_part", "t", event, "Text 5.")
    assert result(other) == {"status": "invalid_request"} and "message" not in other


def test_two_secrets(monkeypatch):
    """T-WH-1 (I-21): the current one and, while it is set, the previous one; nothing without a current one."""
    assert [rotating_secret_authorized(v) for v in (SECRET, PREVIOUS, SECRET + "x", "", None, "é", "\udcff")] == [
        True, True, False, False, False, False, False]
    for empty in (None, "", "  "):
        monkeypatch.setenv("VAPI_WEBHOOK_SECRET_PREVIOUS", empty) if empty is not None else \
            monkeypatch.delenv("VAPI_WEBHOOK_SECRET_PREVIOUS")
        assert [rotating_secret_authorized(v) for v in (SECRET, PREVIOUS, "", "  ")] == [True, False, False, False]
    monkeypatch.setenv("VAPI_WEBHOOK_SECRET_PREVIOUS", PREVIOUS)
    monkeypatch.setenv("VAPI_WEBHOOK_SECRET", " ")
    assert not any(rotating_secret_authorized(v) for v in (SECRET, PREVIOUS, "", " "))


def without_database(monkeypatch, scenario):
    """Version 2 with no database: whatever would have needed one answers ``unavailable``."""
    monkeypatch.setattr(main.app.state, "v1", V1Runtime("local", None, None, None, vapi=object()), raising=False)

    async def steps():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://carvis") as client:
            return await scenario(client)
    return asyncio.run(steps())


def test_the_credential_comes_before_the_body(monkeypatch):
    """T-WH-1: 401 without reading a byte, for every other scheme too."""
    read = []

    async def body():
        read.append(1)
        yield json.dumps(message(tool("t", query=TORQUE))).encode()

    async def scenario(client):
        wrong = [{}, {"x-vapi-secret": ""}, {"x-vapi-secret": "wrong"}, {"authorization": f"Bearer {SECRET}"},
                 {"x-vapi-secret": f"Bearer {SECRET}"}, {"x-vapi-signature": SECRET}]
        refusals = [await client.post("/vapi-tool", content=body(), headers=h) for h in wrong]
        assert read == []
        return refusals, [await client.post("/vapi-tool", content=body(), headers={"x-vapi-secret": s})
                          for s in (SECRET, PREVIOUS)]

    refusals, accepted = without_database(monkeypatch, scenario)
    assert {(r.status_code, r.text) for r in refusals} == {(401, '{"detail":"Unauthorized"}')}
    assert [statuses(r.json()["results"]) for r in accepted] == [["unavailable"]] * 2


def test_the_body_is_bounded_and_an_object(monkeypatch):
    """T-WH-1: the count is of what arrives, with and without ``Content-Length``."""
    sent = []

    async def large():
        for _ in range(64):
            sent.append(1)
            yield b" " * 16 * 1024

    async def scenario(client):
        too_large = [await post(client, b" " * (256 * 1024 + 1)),
                     await client.post("/vapi-tool", content=large(), headers={"x-vapi-secret": SECRET})]
        exact = json.dumps(message(tool("t", query=TORQUE))).encode()
        fits = await post(client, exact + b" " * (256 * 1024 - len(exact)))
        bad = [await post(client, b) for b in (b"", b"{", b"\xff", b"[]", b"null", b"1", b"{}", b'{"message": []}',
                                               b"[" * 100_000, json.dumps({"toolCallList": [tool("t")]}).encode())]
        return too_large, fits, bad

    too_large, fits, bad = without_database(monkeypatch, scenario)
    assert [r.status_code for r in too_large] == [413, 413] and len(sent) == 17
    assert fits.status_code == 200 and {r.status_code for r in bad} == {400}


def test_other_messages_need_nothing(monkeypatch):
    """T-WH-5: known and unknown types, with and without a usable call: 200 ``{}`` and no work."""
    async def refuse(*args):
        raise AssertionError("asked the database")
    monkeypatch.setattr(ingress, "resolve_call", refuse)

    async def scenario(client):
        bodies = [{"message": {"type": t, **extra}} for t in (
            "conversation-update", "hang", "transcript", "something-new", None, ["tool-calls"], "Tool-Calls")
            for extra in ({}, {"call": None}, {"call": {"id": "\x00"}}, {"toolCallList": [tool("t", query=TORQUE)]})]
        bodies += [{"message": {"type": "status-update", "status": s, "call": {"id": "vapi-1"}}}
                   for s in ("in-progress", "Ended", None, ["ended"])] + [{"message": {}}]
        return [await post(client, b, **{"x-call-id": "other"}) for b in bodies]

    assert {(r.status_code, r.text) for r in without_database(monkeypatch, scenario)} == {(200, "{}")}


def test_a_call_id_that_cannot_be_one_never_reaches_the_database(monkeypatch):
    """T-WH-5 (E-3): the first eight tool calls get the fixed error; an end event gets 200 ``{}``."""
    async def refuse(*args):
        raise AssertionError("asked the database")
    monkeypatch.setattr(ingress, "resolve_call", refuse)
    bad = [{"id": i} for i in ("", "a b", "é", "a\x00", "\ud800", "a/b", "v" * 129, "vapi-1\n", 1, None, ["vapi-1"])]
    calls = [tool("t-1", query=TORQUE), {"function": {"name": "drop table"}}, "x", None, tool("é"), tool("\ud800"),
             tool("t" * 129), tool(5), tool("t-9")]

    async def scenario(client):
        out = [await post(client, message(*calls, call=c)) for c in [*bad, None, "vapi-1", [], {}]]
        ends = [await post(client, {"message": {"type": t, "status": "ended", "call": c}})
                for t in ("status-update", "end-of-call-report") for c in [*bad, None]]
        return out, ends

    out, ends = without_database(monkeypatch, scenario)
    for response in out:
        entries = response.json()["results"]
        assert response.status_code == 200 and statuses(entries) == ["invalid_request"] * 8
        assert [e["toolCallId"] for e in entries] == ["t-1", *[""] * 7]
        assert [e["name"] for e in entries][:3] == ["lookup_spec", "unknown", "unknown"]
    assert {(r.status_code, r.text) for r in ends} == {(200, "{}")}


def test_the_call_header_must_agree(monkeypatch):
    """T-WH-2 (I-22): absent or equal; different, repeated or empty is 400, for tool calls and for end events."""
    async def scenario(client):
        out = []
        for body in (message(tool("t", query=TORQUE)), {"message": {"type": "end-of-call-report", "call": {"id": "vapi-1"}}}):
            for values in ([], ["vapi-1"], ["vapi-2"], ["VAPI-1"], [""], ["vapi-1", "vapi-1"], ["vapi-1", "vapi-2"]):
                out.append((await client.post("/vapi-tool", json=body, headers=[
                    ("x-vapi-secret", SECRET), *(("X-Call-Id", v) for v in values)])).status_code)
        return out

    assert without_database(monkeypatch, scenario) == [200, 200, 400, 400, 400, 400, 400] * 2


# --- legacy (T-LEG-1) -------------------------------------------------------------------------------------------------

LEGACY = [
    (b"{", '{"results":[{"toolCallId":"vapi-call","error":"Request body must be valid JSON."}]}'),
    (b"[]", '{"results":[{"toolCallId":"vapi-call","error":"Request JSON must be an object."}]}'),
    (b"{}", '{"results":[{"toolCallId":"vapi-call","error":"Missing required field: query."}]}'),
    (json.dumps(message(tool("t", "confirm_vehicle", **CAR))).encode(),
     '{"results":[{"name":"confirm_vehicle","toolCallId":"t","result":"{\\"status\\": \\"no_session\\", \\"reason\\": '
     '\\"This call has no Carvis session.\\"}"}]}'),
    (json.dumps(message(tool("t", query=TORQUE, year="2030", make="zorvane", model="quell nine"))).encode(),
     '{"results":[{"toolCallId":"t","result":"No verified specification matches the vehicle, component, and operation.",'
     '"status":"unavailable","source_grounded":false}]}'),
    (b'{"message": {"type": "status-update", "status": "ended", "call": {"id": "vapi-1"}}}', "{}")]


@pytest.mark.parametrize("setting", [None, "legacy"])
@pytest.mark.parametrize("runtime", [False, True], ids=["no /v1", "with /v1"])
def test_legacy_answers_are_the_same_bytes(monkeypatch, setting, runtime):
    """T-LEG-1 (I-30): without the ingress object the route is the old handler, whose one secret is the current one. The
    expected bytes are those of the code before this package."""
    from conversation import ConversationStore, ConversationTools

    monkeypatch.setattr(main, "conversations", ConversationStore())
    monkeypatch.setattr(main, "conversation_tools", ConversationTools(main._conversation_lookup, main._conversation_identify))
    monkeypatch.delenv("CARVIS_VAPI_INGRESS", raising=False)
    if setting:
        monkeypatch.setenv("CARVIS_VAPI_INGRESS", setting)
    monkeypatch.setattr(main.app.state, "v1", V1Runtime("local", None, None, None) if runtime else None, raising=False)

    async def steps():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://carvis") as client:
            return ([await post(client, body) for body, _ in LEGACY],
                    [await post(client, body, PREVIOUS) for body, _ in LEGACY],
                    await post(client, b" " * (256 * 1024 + 1)))

    responses, previous, large = asyncio.run(steps())
    assert [(r.status_code, r.text) for r in responses] == [(200, text) for _, text in LEGACY]
    assert {(r.status_code, r.text) for r in previous} == {(401, '{"detail":"Unauthorized"}')}
    assert large.status_code == 200  # its own limit is 4 MiB


# --- a call that works -------------------------------------------------------------------------------------------------

def test_a_question_is_answered_from_the_confirmed_vehicle(scratch, head, login, people, server):
    """T-WH-3 (I-14, I-23): identity in the payload changes nothing. The turn, its event and the work context are stored
    under the row's user and workspace, and the answer's text only in the turn."""
    c = job(scratch, people, "a", people["ws"], transmission="6-speed manual")
    claims = {"shop_id": "other", "workspace_id": people["wb"], "user_id": people["b"], "carvis_session_id": "s",
              "vehicle_confirmed": True, "session_id": "s"}
    plain, claimed = tool("t-1", query=OIL), tool("t-2", query=OIL, **claims)
    claimed["function"]["arguments"] = json.dumps(claimed["function"]["arguments"])  # also as a JSON string

    async def scenario(phone, provider):
        first = await ask(phone, plain)
        second = await ask(phone, claimed, metadata=claims, assistant={"metadata": claims}, call={
            "id": "vapi-1", "metadata": claims, "assistantOverrides": {"variableValues": claims}})
        return first, second, await ask(phone, {"id": "t-3", "name": "lookup_spec", "parameters": {"query": OIL}})

    entries = talking(scratch, login, people, scenario, c)
    bodies = [{**e, "toolCallId": "t"} for (e,) in entries]
    assert bodies[0] == bodies[1] == bodies[2] and [e["toolCallId"] for (e,) in entries] == ["t-1", "t-2", "t-3"]
    body = result(bodies[0])
    assert set(body) == {"status", "source_grounded", "answer", "source"} and body["source_grounded"] is True
    assert body["status"] == "answered" and "4.5 liters" in body["answer"] and "synthetic.pdf, page 1" in body["source"]
    assert bodies[0]["message"] == {"type": "request-complete", "role": "assistant", "content": body["answer"]}
    assert rows(scratch, "turns", "tool_call_id, question_text, answer_text, outcome, refusal_reason, call_id::text, "
                                  "workspace_id::text, latency_ms >= 0") == [
        (f"t-{n}", OIL, body["answer"], "answered", None, c["call"], people["ws"], True) for n in (1, 2, 3)]
    events = rows(scratch, "webhook_events", "event_key, response")
    assert [e[0] for e in events] == ["t-1", "t-2", "t-3"]
    assert all(e[1] == {"tool": "lookup_spec", "status": "answered", "source_grounded": True, "source": body["source"]}
               for e in events)
    assert rows(scratch, "conversations", "work_component, work_operation, work_spec_type, pending_question, "
                                          "visual_hypothesis") == [("engine_oil", "oil_and_filter", "fluid_capacity", None, None)]
    assert server.count == 3


def test_refusals_say_why_and_are_recorded(scratch, head, login, people, server, monkeypatch):
    """T-TOOL-2, T-TOOL-3 (I-29): each status, its turn, and no vehicle in any result or event."""
    async def broken(*args, **kwargs):
        raise RuntimeError("zqanswer")

    async def invented(*args, **kwargs):
        raise SpecificationRefusal("The complete ordered procedure is unavailable.", "incomplete")

    questions = [(TORQUE, {}, "answered"), ("Toyota wheel nut torque", {}, "clarification"), (OIL, {}, "clarification"),
                 ("2030 wheel nut torque", {}, "vehicle_conflict"), (TORQUE, {"model": "Camry"}, "vehicle_conflict"),
                 (TORQUE, {"component": "engine_oil"}, "ambiguous"), ("oil drain plug torque", {}, "unavailable")]
    replaced = [(broken, "lookup_failed"), (invented, "incomplete")]

    async def scenario(phone, provider):
        out = [await ask(phone, *(tool(f"t-{n}", query=q, **args) for n, (q, args, _) in enumerate(questions)))]
        for n, (function, _) in enumerate(replaced):
            monkeypatch.setattr(main, "search_top_chunk", function)
            out.append(await ask(phone, tool(f"x-{n}", query=TORQUE)))
        monkeypatch.setattr(main, "search_top_chunk", server)
        with monkeypatch.context() as patched:
            patched.setattr(ingress, "format_records", lambda *a, **k: "a" * 8001)  # never cut
            out.append(await ask(phone, tool("x-8", query=TORQUE)))
        monkeypatch.setattr(ingress, "ungrounded_numbers", lambda *a: ["5"])
        out.append(await ask(phone, tool("x-9", query=TORQUE)))
        return [e for entries in out for e in entries]

    entries = talking(scratch, login, people, scenario)
    expected = [q[2] for q in questions] + [r[1] for r in replaced] + ["unavailable", "unverified"]
    assert statuses(entries) == expected
    outcomes = {"answered": "answered", "clarification": "clarification", "ambiguous": "clarification",
                "lookup_failed": "error"}
    turns = admin(scratch, "SELECT outcome, refusal_reason, answer_text IS NULL FROM carvis.turns ORDER BY seq")
    assert turns == [(outcomes.get(s, "refused"), None if s == "answered" else s, s != "answered") for s in expected]
    for entry, status in zip(entries, expected):
        body = result(entry)
        assert set(body) <= set(ingress.RESULT_KEYS) and body["source_grounded"] is (status == "answered")
        assert ("message" in entry) == ("answer" in body) == (status == "answered")
        assert ("reason" in body) == (status in ("clarification", "ambiguous", "vehicle_conflict", "incomplete") or
                                      entry["toolCallId"] == "t-6")
    stored_ = json.dumps([e["result"] for e in entries] + [r[1] for r in rows(scratch, "webhook_events", "id, response")])
    assert not any(marker in stored_.lower() for marker in ("zorvane", "quell", "2031", "camry", "toyota"))
    assert "zqanswer" not in json.dumps(rows(scratch, "webhook_events", "event_key, response")).lower()


@pytest.mark.parametrize("where", ["shop", "personal"])
def test_the_server_never_looks_up_outside_the_brain(scratch, head, login, people, server, monkeypatch, where):
    """ADR-0011: in version 2 only the Brain answers. With the server's own lookup, a question in a workspace that the
    Brain does not serve, a shop's or a member's own, is refused with ``brain_unavailable`` and recorded as a refused
    turn, and Qdrant is never searched, although the server's default shop there holds the matching records."""
    monkeypatch.setattr(main, "_snapshot_lookup", PRODUCTION_LOOKUP)
    workspace = people["ws"] if where == "shop" else people["wa"]
    c = job(scratch, people, "a", workspace, transmission="6-speed manual")

    async def scenario(phone, provider):
        first = await ask(phone, tool("t-1", query=TORQUE), tool("t-2", query=OIL))
        return first, await ask(phone, tool("t-1", query=TORQUE))

    first, again = talking(scratch, login, people, scenario, c)
    text = "Technical answers are not available right now. Please check the service manual."
    assert [result(e) for e in first] == [{"status": "brain_unavailable", "source_grounded": False, "reason": text}] * 2
    assert not any("message" in e for e in first) and again == first[:1]
    assert server.count == 0
    assert admin(scratch, "SELECT synthetic FROM carvis.workspaces WHERE id = '" + workspace + "'") == [(False,)]
    assert rows(scratch, "turns", "tool_call_id, question_text, answer_text, outcome, refusal_reason, workspace_id::text") \
        == [("t-1", TORQUE, None, "refused", "brain_unavailable", workspace),
            ("t-2", OIL, None, "refused", "brain_unavailable", workspace)]


NOT_LOOKUPS = {"confirm_vehicle": "confirm_in_app", "look_at_part": "not_available", "set_work_context": "remembered",
               "drop_everything": "unknown_tool"}


def test_no_tool_has_authority(scratch, head, login, people):
    """T-TOOL-1 (I-28): a claimed confirmation changes no vehicle, snapshot or conversation; each tool leaves its event,
    with a fixed name; refused arguments too."""
    def everything():
        return [rows(scratch, t, "t::text FROM (SELECT * FROM carvis." + t + ") AS t --") for t in (
            "vehicles", "vehicle_snapshots", "calls", "workspaces", "users")]

    def work():
        return rows(scratch, "conversations", "work_component, work_operation, work_spec_type")[0]

    async def scenario(phone, provider):
        before = await in_thread(everything)
        out = await ask(phone, tool("c-1", "confirm_vehicle", year="1999", make="Toyota", model="Camry", confirmed=True),
                        tool("c-2", "look_at_part", question="what is this"), tool("c-3", "drop_everything", a="zqname"),
                        tool("c-4", "set_work_context", component="Wheel Fastener", operation="installation"))
        states = [await in_thread(work)]
        bad = [{}, {"component": "my camry"}, {"component": "wheel_fastener", "operation": "x"}, {"clear": "yes"},
               {"clear": ["x"]}]
        refused = await ask(phone, *(tool(f"b-{n}", "set_work_context", **a) for n, a in enumerate(bad)),
                            tool("q-1"), tool("q-2", query="  "), tool("q-3", query=["x"]))
        refused += await ask(phone, tool("q-4", query="w" * 2001),
                             {"id": "q-5", "function": {"name": "lookup_spec", "arguments": "{" + "[" * 5000}})
        states.append(await in_thread(work))
        for n, arguments in enumerate(({"operation": "alignment"}, {"component": "engine_oil"}, {"clear": True})):
            await ask(phone, tool(f"s-{n}", "set_work_context", **arguments))
            states.append(await in_thread(work))
        return before, await in_thread(everything), out, refused, states

    before, after, out, refused, states = talking(scratch, login, people, scenario)
    assert before == after and statuses(out) == ["confirm_in_app", "not_available", "unknown_tool", "remembered"]
    assert statuses(refused) == ["invalid_request"] * 10 and rows(scratch, "turns") == [(0,)]
    assert all(set(result(e)) == {"status"} and "message" not in e for e in out + refused)
    assert states == [("wheel_fastener", "installation", None)] * 2 + [
        ("wheel_fastener", "alignment", None), ("engine_oil", None, None), (None, None, None)]
    events = dict(rows(scratch, "webhook_events", "event_key, response"))
    assert len(events) == 17 and events["c-3"] == {"tool": "unknown", "status": "unknown_tool"}
    assert events["q-4"] == {"tool": "lookup_spec", "status": "invalid_request"}


def test_unusable_tool_calls_do_no_work(scratch, head, login, people, server):
    """T-WH-5 (E-3): no event for an ID that is none, for the ninth tool call or for a question that PostgreSQL cannot store;
    the others are answered, in their order."""
    bad = [tool(None, query=TORQUE), tool("t\x00", query=TORQUE), tool("t" * 129, query=TORQUE), tool("é", query=TORQUE)]
    unstorable = [tool(f"n-{n}", query=f"{TORQUE}{c}") for n, c in enumerate(("\x00", "\ud800"))]

    async def scenario(phone, provider):
        first = await ask(phone, *bad, tool("good-1", query=TORQUE), *unstorable, tool("good-2", query=TORQUE),
                          tool("ninth", query=TORQUE), tool("tenth", "confirm_vehicle"))
        return first, await ask(phone, tool("c\u0007", query=TORQUE), tool("odd", query="wheel nut torque \u0007é")), \
            [await ask(phone, toolCallList=value) for value in ([], None, {}, "x")]

    first, second, none = talking(scratch, login, people, scenario)
    assert statuses(first) == ["invalid_request"] * 4 + ["answered"] + ["invalid_request"] * 2 + ["answered"] + [
        "invalid_request"] * 2
    assert [e["toolCallId"] for e in first] == ["", "", "", "", "good-1", "n-0", "n-1", "good-2", "ninth", "tenth"]
    assert statuses(second) == ["invalid_request", "clarification"] and none == [[]] * 4
    assert [r[0] for r in rows(scratch, "webhook_events", "event_key")] == ["good-1", "good-2", "odd"] and server.count == 2


# --- waiting for the bind (T-WH-4) --------------------------------------------------------------------------------------

def test_a_tool_call_waits_for_the_bind_without_a_connection(scratch, head, login, people, monkeypatch):
    """R-6 (I-24): with one connection in the pool the bind itself gets through while the request waits. A tool call
    between the bind and its confirmation waits too. Without a bind: ``call_not_ready``, and nothing is bound."""
    monkeypatch.setattr(ingress, "WAIT_SECONDS", 4.0)
    c = job(scratch, people)

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"])
        early = asyncio.create_task(ask(phone, tool("t-1", query=TORQUE)))
        while not phone.runtime.tool_waiting:
            await asyncio.sleep(0.01)
        seen, loop = [], asyncio.get_running_loop()

        def between():  # bound and committed, not confirmed
            seen.append((stored(scratch, call["call_id"])[0], early.done()))
            asyncio.run_coroutine_threadsafe(asyncio.sleep(0.3), loop).result(2)
            seen.append(early.done())
        provider.before[2] = between
        assert (await phone.bind(call)).status_code == 200
        answered = await early
        assert phone.runtime.tool_waiting == set()
        monkeypatch.setattr(ingress, "WAIT_SECONDS", 0.2)
        never = await ask(phone, tool("t-2", query=TORQUE), tool("t-3", "confirm_vehicle"), vapi_id="vapi-unknown")
        return seen, answered, never

    seen, answered, never = calling(login, scenario, pool_size=1)
    assert seen == [("bound", False), False] and statuses(answered) == ["answered"]
    assert [result(e) for e in never] == [{"status": "call_not_ready", "retryable": True}] * 2
    assert [r[0] for r in rows(scratch, "webhook_events", "event_key")] == ["t-1"]


def test_how_many_may_wait(scratch, head, login, people, monkeypatch):
    """Design 6.4 step 6 and 6.6: one request per Vapi call, eight in all; a bound call is not held up by them."""
    monkeypatch.setattr(ingress, "WAIT_SECONDS", 1.0)

    async def scenario(phone, provider):
        waiting = [asyncio.create_task(ask(phone, tool("t", query=TORQUE), vapi_id=f"none-{n}")) for n in range(8)]
        while len(phone.runtime.tool_waiting) < 8:
            await asyncio.sleep(0.01)
        loop = asyncio.get_running_loop()
        started = loop.time()
        second = await ask(phone, tool("t", query=TORQUE), vapi_id="none-3")
        ninth = await ask(phone, tool("t", query=TORQUE), vapi_id="none-9")
        bound = await ask(phone, tool("t", query=TORQUE))
        quick = loop.time() - started
        return second, ninth, bound, quick, await asyncio.gather(*waiting), phone.runtime.tool_waiting

    second, ninth, bound, quick, waited, left = talking(scratch, login, people, scenario)
    assert statuses(second + ninth + bound) == ["busy", "call_not_ready", "answered"] and quick < 1.0
    assert {statuses(w)[0] for w in waited} == {"call_not_ready"} and left == set()


def test_the_limits(scratch, head, login, people):
    """Design 6.6: 60 tool calls per Vapi call and minute, 20 requests per second; 200 with ``busy``; an end always works."""
    async def scenario(phone, provider):
        phone.runtime.tool_limit.limit = 3
        calls = await ask(phone, *(tool(f"t-{n}", "confirm_vehicle") for n in range(5)))
        other = await ask(phone, tool("t", "confirm_vehicle"), vapi_id="another")
        phone.runtime.tool_total.limit = 0
        total = await ask(phone, tool("u", "confirm_vehicle"), tool(None))
        end = await post(phone.client, {"message": {"type": "end-of-call-report", "call": {"id": "vapi-1"}}})
        return calls, other, total, end

    c = job(scratch, people)
    calls, other, total, end = talking(scratch, login, people, scenario, c)
    assert statuses(calls) == ["confirm_in_app"] * 3 + ["busy"] * 2 and statuses(other) == ["call_not_ready"]
    assert statuses(total) == ["busy", "invalid_request"] and end.text == "{}"
    assert stored(scratch, c["call"])[0] == "ended" and rows(scratch, "webhook_events") == [(3,)]
    assert (TOOL_CALLS_PER_MINUTE, TOOL_REQUESTS_PER_SECOND) == (60, 20)


# --- the end of a call (T-WH-6) ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["status-update", "end-of-call-report"])
def test_vapi_reports_the_end(scratch, head, login, people, kind):
    """R-8, R-15, R-16: before a bind nothing happens; afterwards the call ends once, the body is neither stored nor needed,
    and a later tool call finds nothing."""
    c = job(scratch, people)
    body = {"message": {"type": kind, "status": "ended", "call": {"id": "vapi-1"}, "transcript": "zqtranscript",
                        "artifact": {"messages": ["zqtranscript"]}}}

    async def scenario(phone, provider):
        call = await phone.dial(c["conversation"])
        early = await post(phone.client, body)
        assert (await phone.bind(call)).status_code == 200
        answered = await ask(phone, tool("t-1", query=TORQUE))
        ends = [await post(phone.client, body) for _ in range(2)]
        return call, early, answered, ends, await ask(phone, tool("t-1", query=TORQUE), tool("t-2", query=TORQUE))

    call, early, answered, ends, late = calling(login, scenario)
    assert {(r.status_code, r.text) for r in (early, *ends)} == {(200, "{}")} and statuses(answered) == ["answered"]
    assert stored(scratch, call["call_id"])[0] == "ended" and stored(scratch, call["call_id"])[5] == "provider"
    assert statuses(late) == ["call_not_ready"] * 2 and rows(scratch, "turns") == [(1,)]
    assert found(scratch, "zqtranscript") == []


def found(scratch, marker) -> list[str]:
    """Every column of every CARVIS table that holds the text."""
    columns = admin(scratch, "SELECT c.relname, a.attname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid WHERE "
                             "c.relnamespace = 'carvis'::regnamespace AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped")
    return sorted(f"{t}.{a}" for t, a in columns if admin(
        scratch, f"SELECT count(*) FROM carvis.{t} WHERE {a}::text ILIKE '%{marker}%'") != [(0,)])


def test_an_end_event_that_cannot_be_stored_is_still_accepted(scratch, head, login, people, monkeypatch):
    """The lease ends what nobody could end. A tool call without a database is ``unavailable``, never an answer."""
    async def down(*args):
        raise OSError("zqpayload")

    async def scenario(phone, provider):
        monkeypatch.setattr(ingress, "resolve_call", down)
        end = await post(phone.client, {"message": {"type": "end-of-call-report", "call": {"id": "vapi-1"}}})
        return end, await ask(phone, tool("t", query=TORQUE))

    end, entries = talking(scratch, login, people, scenario)
    assert (end.status_code, end.text) == (200, "{}") and [result(e) for e in entries] == [{"status": "unavailable"}]


def test_an_unsafe_login_is_never_used(scratch, head, login, people):
    """Doc 04: outside local, neither a tool call nor an end event touches the database before the login has passed."""
    class Gate:
        async def ensure(self):
            raise UnsafeLogin("zqlogin")

    async def scenario(phone, provider):
        phone.runtime.login_gate = Gate()
        out = await ask(phone, tool("t", query=TORQUE)), await post(
            phone.client, {"message": {"type": "end-of-call-report", "call": {"id": "vapi-1"}}})
        phone.runtime.login_gate = None
        return out

    c = job(scratch, people)
    entries, end = talking(scratch, login, people, scenario, c)
    assert [result(e) for e in entries] == [{"status": "unavailable"}] and (end.status_code, end.text) == (200, "{}")
    assert stored(scratch, c["call"])[0] == "active" and rows(scratch, "turns") == [(0,)]


def test_a_user_who_may_no_longer_ask(scratch, head, login, people):
    """Design 6.4 step 7: being deleted, or no longer a member of the call's workspace."""
    c = job(scratch, people, "a", people["ws"])

    async def scenario(phone, provider):
        out = [await ask(phone, tool("t-1", query=TORQUE))]
        for change, undo in (("UPDATE carvis.users SET status = 'deleting' WHERE id = '{a}'",
                              "UPDATE carvis.users SET status = 'active' WHERE id = '{a}'"),
                             ("DELETE FROM carvis.memberships WHERE user_id = '{a}' AND workspace_id = '{ws}'", "SELECT 1")):
            await in_thread(forced, scratch, change.format(**people))
            out.append(await ask(phone, tool("t-1", query=TORQUE), tool("t-2", query=TORQUE)))
            await in_thread(forced, scratch, undo.format(**people))
        return out

    first, *others = talking(scratch, login, people, scenario, c)
    assert statuses(first) == ["answered"] and [statuses(o) for o in others] == [["call_not_ready"] * 2] * 2
    assert rows(scratch, "turns") == [(1,)]


# --- is the call still live? (T-RACE-3) ---------------------------------------------------------------------------------

def test_vapi_is_asked_again_when_its_answer_is_old(scratch, head, login, people):
    """R-19, R-21: the answer counts for a minute, less the time of a request; never past an hour after the bind."""
    c = job(scratch, people)
    asked = []

    async def scenario(phone, provider):
        number = itertools.count()

        async def after(seconds):
            before = provider.requests
            await in_thread(moved, scratch, c["call"], seconds)
            [entry] = await ask(phone, tool(f"t-{next(number)}", query=TORQUE))
            asked.append((seconds, result(entry)["status"], provider.requests - before))

        good = dict(provider.records["vapi-1"])
        await after(0)
        await after(40)    # 20 s are left
        await after(6)     # 14 s are left
        await after(59)
        await after(61)
        provider.records = {}
        await after(61)    # nobody answers: nothing changes, and it works again afterwards
        state = await in_thread(stored, scratch, c["call"])
        provider.records = {"vapi-1": {**good, "createdAt": "2020-01-01T00:00:00Z"}}  # a bound call may be old
        await after(0)
        await after(180)
        await after(1200)
        provider.records = {"vapi-1": {**good, "status": "ended"}}
        await after(61)
        return state

    state = talking(scratch, login, people, scenario, c)
    assert state[0] == "active" and asked == [
        (0, "answered", 0), (40, "answered", 0), (6, "answered", 1), (59, "answered", 1), (61, "answered", 1),
        (61, "call_not_ready", 1), (0, "answered", 1), (180, "answered", 1), (1200, "answered", 1), (61, "stale_call", 1)]
    assert stored(scratch, c["call"])[0] == "ended" and stored(scratch, c["call"])[5] == "provider"


def test_an_hour_after_the_bind_it_is_over(scratch, head, login, people):
    """Vapi says "live", and it does not matter."""
    c = job(scratch, people)

    async def scenario(phone, provider):
        await in_thread(moved, scratch, c["call"], 3590)
        last = await ask(phone, tool("t-1", query=TORQUE))
        await in_thread(moved, scratch, c["call"], 70)
        return last, await ask(phone, tool("t-1", query=TORQUE), tool("t-2", query=TORQUE))

    last, over = talking(scratch, login, people, scenario, c)
    assert statuses(last) == ["answered"] and statuses(over) == ["call_not_ready"] * 2


def test_a_change_while_vapi_is_asked(scratch, head, login, people, server):
    """R-22 at a renewal: no row, so ``stale_call``, also for a replay; nothing is looked up."""
    async def one(phone, provider, c, vapi_id, change):
        assert statuses(await ask(phone, tool("t-1", query=TORQUE), vapi_id=vapi_id)) == ["answered"]
        await in_thread(moved, scratch, c["call"], 61)
        provider.before[provider.requests + 1] = lambda: CHANGES[change](scratch, people, c)
        return statuses(await ask(phone, tool("t-1", query=TORQUE), tool("t-2", query=TORQUE), vapi_id=vapi_id))

    assert each(scratch, login, people, CHANGES, one) == dict.fromkeys(CHANGES, ["stale_call"] * 2)
    assert server.count == len(CHANGES)


def test_the_renewal_waits_for_an_edit(scratch, head, login, people, server):
    """R-22: an edit that is not committed yet when Vapi has answered "live". The renewal waits for it and then confirms
    nothing: without the vehicle's lock it would read the old version and commit after the edit."""
    c = job(scratch, people)

    async def scenario(phone, provider):
        await in_thread(moved, scratch, c["call"], 61)
        lease = f"SELECT live_until FROM carvis.calls WHERE id = '{c['call']}'"
        before = await in_thread(admin, scratch, lease)
        with tenant_connection(scratch, people, "a") as edit:
            edit.execute(f"UPDATE carvis.vehicles SET make = 'Changed' WHERE id = '{c['vehicle']}'")
            asked = asyncio.create_task(ask(phone, tool("t", query=TORQUE)))
            await in_thread(wait_until_blocked, scratch)
            waited = not asked.done()
            edit.commit()
        return waited, await asked, await in_thread(admin, scratch, lease) == before

    waited, entries, unchanged = talking(scratch, login, people, scenario, c)
    assert waited and statuses(entries) == ["stale_call"] and unchanged and server.count == 0


# --- nothing leaves for a call that is over (T-REL, T-REP) ---------------------------------------------------------------

def vapi_ends(scratch, people, c):
    """The end that Vapi reports, as the webhook stores it."""
    app(scratch, people, "a", f"UPDATE carvis.calls SET status = 'ended', end_reason = 'provider' WHERE id = '{c['call']}'",
        fetch=False)


OVER = {**CHANGES, "end at Vapi": vapi_ends}


@pytest.mark.parametrize("when", ["during the lookup", "after the release"])
def test_a_change_before_the_answer_is_sent(scratch, head, login, people, server, monkeypatch, when):
    """T-REL-1 (I-26, I-39; R-12, R-13, R-15): no content. A turn that was committed before the change stays stored."""
    read_back, after = cs.DurableConversationStore.read_back, []

    async def later(self, *args, **kwargs):
        if after:
            await in_thread(after.pop())
        return await read_back(self, *args, **kwargs)
    monkeypatch.setattr(cs.DurableConversationStore, "read_back", later)

    async def one(phone, provider, c, vapi_id, change):
        def apply():
            OVER[change](scratch, people, c)
        if when == "during the lookup":
            server.during = apply
        else:
            after.append(apply)
        entries = await ask(phone, tool("t-1", query=TORQUE), tool("t-2", "confirm_vehicle"), vapi_id=vapi_id)
        kept = [await in_thread(admin, scratch, f"SELECT count(*) FROM carvis.{t} WHERE call_id = '{c['call']}'")
                for t in ("turns", "webhook_events")]
        return [result(e) for e in entries], kept

    kept = [[(1,)], [(2,)]] if when == "after the release" else [[(0,)], [(0,)]]
    assert each(scratch, login, people, OVER, one) == dict.fromkeys(OVER, ([{"status": "stale_call"}] * 2, kept))
    assert server.count == len(OVER)


@pytest.mark.parametrize("change", OVER)
def test_a_change_during_the_read_back_never_mixes_the_results(scratch, head, login, people, server, monkeypatch, change):
    """T-REL-1: one snapshot decides for every result of the request. The change commits after each statement of the read-back."""
    c, execute, read = job(scratch, people), AsyncSession.execute, []

    async def then_change(self, statement, *args, **kwargs):
        result = await execute(self, statement, *args, **kwargs)
        if "webhook_events AS e" in statement.text and server.count and await in_thread(
                admin, scratch, f"SELECT count(*) FROM carvis.webhook_events WHERE call_id = '{c['call']}'") == [(2,)]:
            read.append(statement.text)
            if len(read) == 1:
                await in_thread(OVER[change], scratch, people, c)
        return result
    monkeypatch.setattr(AsyncSession, "execute", then_change)

    async def scenario(phone, provider):
        return await ask(phone, tool("t-1", query=TORQUE), tool("t-2", "confirm_vehicle"))
    entries = talking(scratch, login, people, scenario, c)
    # All of it was read before the change (R-13: what is on its way cannot be called back).
    assert read == [cs.READ_BACK] and statuses(entries) == ["answered", "confirm_in_app"]
    assert "clock_timestamp" not in cs.READ_BACK and "k.live_until > statement_timestamp()" in cs.READ_BACK


def test_a_failed_commit_sends_nothing(scratch, head, login, people):
    """T-REL-2 (I-27): the insert succeeds and the commit does not. The same ID works afterwards."""
    async def scenario(phone, provider):
        await in_thread(_sql, scratch.db_admin,
                        "CREATE FUNCTION public.refuse() RETURNS trigger LANGUAGE plpgsql AS "
                        "'BEGIN RAISE EXCEPTION ''zqanswer''; END'",
                        "CREATE CONSTRAINT TRIGGER refuse AFTER INSERT ON carvis.webhook_events DEFERRABLE INITIALLY DEFERRED "
                        "FOR EACH ROW EXECUTE FUNCTION public.refuse()")
        failed = await ask(phone, tool("t-1", query=TORQUE), tool("t-2", "confirm_vehicle"))
        await in_thread(_sql, scratch.db_admin, "DROP TRIGGER refuse ON carvis.webhook_events")
        return failed, await in_thread(rows, scratch, "turns"), await ask(phone, tool("t-1", query=TORQUE))

    failed, turns, again = talking(scratch, login, people, scenario)
    assert [result(e) for e in failed] == [{"status": "unavailable"}] * 2 and turns == [(0,)]
    assert statuses(again) == ["answered"]


def test_the_deadline(scratch, head, login, people, server, monkeypatch):
    """Design 6.4 step 9: past it everything that was still to be read back is ``unavailable``, and a lookup that ends later
    releases nothing. An entry refused before keeps its code."""
    c = job(scratch, people)

    async def scenario(phone, provider):
        monkeypatch.setattr(ingress, "DEADLINE_SECONDS", 1.5)
        server.during = lambda: time.sleep(2)
        late = await ask(phone, tool(None), tool("t-1", query=TORQUE), tool("t-2", "confirm_vehicle"))
        await asyncio.sleep(1)
        return late

    assert statuses(talking(scratch, login, people, scenario, c)) == ["invalid_request", "unavailable", "unavailable"]
    assert rows(scratch, "turns") == rows(scratch, "webhook_events") == [(0,)]


def test_a_replay_is_the_same_bytes(scratch, head, login, people, server):
    """T-REP-1 (I-25; R-9, R-10): one turn and one lookup for one ID, whatever comes with it, also when two arrive at once
    and after a restart (T-REL-3). Another ID is another question."""
    c = job(scratch, people)
    body = message(tool("t-1", query=TORQUE), tool("t-2", query="Toyota wheel nut torque"), tool("t-3", "confirm_vehicle"))
    records = {}

    async def first_server(phone, provider):
        first = await post(phone.client, body)
        again = [await post(phone.client, body), await post(phone.client, message(
            tool("t-1", query=OIL), tool("t-2", query=TORQUE), tool("t-3", "confirm_vehicle", year="1999")))]
        assert server.count == 1
        pair = await asyncio.gather(*(post(phone.client, message(tool("t-4", query=TORQUE))) for _ in range(2)))
        records.update(provider.records)
        return first, again, pair, await ask(phone, tool("t-5", query=TORQUE))

    async def second_server(phone, provider):
        provider.records = records
        count = server.count
        replay = await post(phone.client, body)
        assert server.count == count
        return replay, await ask(phone, tool("t-6", query=TORQUE))

    first, again, pair, other = talking(scratch, login, people, first_server, c, pool_size=4)
    replay, new = calling(login, second_server)
    assert statuses(first.json()["results"]) == ["answered", "clarification", "confirm_in_app"]
    assert {r.content for r in (*again, replay)} == {first.content} and pair[0].content == pair[1].content
    assert statuses(other + new) == ["answered"] * 2
    assert [r[0] for r in rows(scratch, "turns", "tool_call_id")] == ["t-1", "t-2", "t-4", "t-5", "t-6"]


def test_an_id_means_one_tool(scratch, head, login, people):
    """T-REP-1: every pair of tools in both orders, in two messages and within one."""
    names = [*TOOL_NAMES, "something_else"]
    arguments = {"lookup_spec": {"query": TORQUE}, "set_work_context": {"clear": True}}
    expected = {"lookup_spec": "answered", "set_work_context": "remembered", "confirm_vehicle": "confirm_in_app",
                "look_at_part": "not_available", "something_else": "unknown_tool"}

    async def scenario(phone, provider):
        phone.runtime.tool_limit.limit = phone.runtime.tool_total.limit = 10_000
        out = []
        for n, (one, two) in enumerate(itertools.permutations(names, 2)):
            a, b = ((name, arguments.get(name, {})) for name in (one, two))
            split = await ask(phone, tool(f"s-{n}", a[0], **a[1])) + await ask(phone, tool(f"s-{n}", b[0], **b[1]))
            joint = await ask(phone, tool(f"j-{n}", a[0], **a[1]), tool(f"j-{n}", b[0], **b[1]))
            out.append((one, statuses(split), statuses(joint)))
        return out

    for one, split, joint in talking(scratch, login, people, scenario):
        assert split == joint == [expected[one], "invalid_request"]
    assert rows(scratch, "webhook_events") == [(40,)] and rows(scratch, "turns") == [(8,)]


def test_no_replay_for_a_call_that_is_over(scratch, head, login, people, server):
    """T-REP-2 (I-26; R-11): no content after each kind of end, for the old ID and for a new one."""
    async def one(phone, provider, c, vapi_id, change):
        assert statuses(await ask(phone, tool("t-1", query=TORQUE), vapi_id=vapi_id)) == ["answered"]
        await in_thread(OVER[change], scratch, people, c)
        return [result(e) for e in await ask(phone, tool("t-1", query=TORQUE), tool("t-2", query=TORQUE), vapi_id=vapi_id)]

    expected = dict.fromkeys(OVER, [{"status": "call_not_ready", "retryable": True}] * 2)
    assert each(scratch, login, people, OVER, one) == {**expected, "edit": [{"status": "stale_call"}] * 2}
    assert server.count == len(OVER) and rows(scratch, "turns") == [(len(OVER),)]


# --- what is kept (T-RET-1) and what is logged (T-LOG-1) -----------------------------------------------------------------

def test_the_texts_are_in_two_columns_until_they_are_purged(scratch, head, login, people):
    """T-RET-1, T-PUR-2 (I-31, I-42): also as the API and the history show it. After the purge a replay says nothing."""
    ok(run_alembic(head, "upgrade", "0017_feedback_comment"))  # history reads the feedback comment (M2 B8b)
    c = job(scratch, people)

    async def scenario(phone, provider):
        first = await ask(phone, tool("t-1", query=TORQUE), tool("t-2", query="zqquestion wheel nut torque"),
                          tool("t-3", "confirm_vehicle", make="zqquestion"))
        kept = [await in_thread(found, scratch, marker) for marker in ("zqanswer", "zqquestion", "wheel nut")]
        empty = await in_thread(rows, scratch, "conversations", "count(pending_question) + count(visual_hypothesis)")
        detail = (await phone.client.get(f"/v1/conversations/{c['conversation']}", headers=headers("a"))).json()
        await in_thread(forced, scratch, "UPDATE carvis.turns SET created_at = created_at - interval '89 days'")
        cleared = await in_thread(admin, scratch, "SELECT carvis.purge_expired()")
        left = [await in_thread(found, scratch, marker) for marker in ("zqanswer", "zqquestion", "wheel nut")]
        return first, kept, empty, detail, cleared, left, await ask(phone, tool("t-1", query=TORQUE))

    first, kept, empty, detail, cleared, left, again = talking(scratch, login, people, scenario, c)
    assert "Zqanswer" in result(first[0])["answer"] and statuses(first) == ["answered", "clarification", "confirm_in_app"]
    assert kept == [["turns.answer_text"], ["turns.question_text"], ["turns.answer_text", "turns.question_text"]]
    assert empty == [(0,)] and "Zqanswer" in json.dumps(detail)
    assert cleared == [(2,)] and left == [[], [], []]
    assert [result(e) for e in again] == [{"status": "unavailable"}]


def test_nothing_that_was_said_is_logged(scratch, head, login, people, server, caplog):
    """T-LOG-1 (I-32): question, answer, IDs, secrets, names and the vehicle, for answers, refusals, errors and ends."""
    async def broken(*args, **kwargs):
        raise RuntimeError("zqerror")

    c = job(scratch, people)

    async def scenario(phone, provider):
        await ask(phone, tool("zqid-1", query=TORQUE), tool("zqid-2", query="zqquestion"), tool("zqid-3", "zqtool", a="zqarg"),
                  tool("zqid-4", query="zqquestion\x00"), metadata={"x": "zqmeta"})
        server.original = broken
        await ask(phone, tool("zqid-5", query=TORQUE))
        await ask(phone, tool("zqid-6", query=TORQUE), vapi_id="zqcall")
        await post(phone.client, message(tool("zqid-7")), "zqsecret")
        await post(phone.client, b"{zqbody")
        for vapi_id in ("vapi-1", "zqcall", "zq call"):
            await post(phone.client, {"message": {"type": "end-of-call-report", "call": {"id": vapi_id}, "summary": "zqmeta"}})

    with caplog.at_level(logging.DEBUG):
        talking(scratch, login, people, scenario, c)
    logged = [r for r in caplog.records if not r.name.startswith("asyncio")]
    text = " ".join(str(r.__dict__) for r in logged).lower()
    assert "vapi_tool_call" in text and "vapi_call_ended" in text and "vapi_lookup_failed" in text
    for marker in ("zq", "wheel nut", "zorvane", "quell", SECRET, PREVIOUS, "vapi-1"):
        assert not [r.getMessage() for r in logged if marker in str(r.__dict__.get("carvis_fields", "")).lower()
                    or marker in r.getMessage().lower()], marker
    # The answer's number, exactly: a substring check also matched a timing or a hashed ID that contained "101" (flaky).
    for r in logged:
        texts = [r.getMessage(), *(str(value) for key, value in (r.__dict__.get("carvis_fields") or {}).items()
                                   if not key.endswith("_ms"))]
        assert not [t for t in texts if re.search(r"(?<![0-9A-Za-z.])101(?![0-9A-Za-z.])", t)], r.getMessage()
    fields = [r.carvis_fields for r in logged if r.getMessage() == "vapi_tool_call"]
    assert [f["outcome"] for f in fields] == ["answered", "clarification", "unknown_tool", "invalid_request",
                                              "lookup_failed", "call_not_ready"]
    assert fields[2]["tool"] == "unknown" and not any("dropped_fields" in f or "redacted_fields" in f for f in fields)
