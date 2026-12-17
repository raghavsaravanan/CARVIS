"""M2 B7f preparation: the latency of Stage S under synthetic load (PRD section 13; ADR-0011).

**Not collected by CI** (the name does not start with ``test_``). Run it by naming the file, against a PostgreSQL 16 that is
only yours (``CARVIS_TEST_POSTGRES_URL``; never the shared scratch server):

    .venv/bin/python -m pytest backend/tests/latency_b7f.py -q -s -p no:cacheprovider

What is measured: the whole ``POST /vapi-tool`` of version 2 (B5d) with Stage S answering (B7e), through the real app in
this process (ASGI, no network), on real PostgreSQL at the Brain's revision. Each simulated technician has an own user,
vehicle, conversation and bound call, and asks one question, waits for the reply, then thinks for a while. Each request has
one tool call and a new tool call ID, except for a few repeats. Vapi's API (asked when a call's lease is old) is mocked
with a fixed delay.

What is not measured: Vapi's speech recognition, end of turn, its model and its speech synthesis, the network between Vapi and
the server, TLS, and several server processes. Those need live validation (B5e).

Settings: ``CARVIS_LATENCY_TECHNICIANS`` (levels, default ``1,4,8,16``), ``CARVIS_LATENCY_SECONDS`` (per level, default 60),
``CARVIS_LATENCY_NOISE`` (published records of other cars and parts, default 2000), ``CARVIS_LATENCY_VAPI_DELAY``
(seconds, default 0.4), ``CARVIS_LATENCY_THINK`` (seconds, default ``1.0,2.0``), ``CARVIS_LATENCY_REPORT`` (a JSON file).
"""
from __future__ import annotations

import asyncio
import itertools
import json
import os
import random
import statistics
import time

import psycopg
import pytest

from brain import answer
from db.roles import PUBLISHER_ROLE, REVIEWER_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import ensure
from tests.test_b2c_v1_postgres import run
from tests.test_b4_migration import login  # noqa: F401
from tests.test_b5c_call_bind import Phone, Provider, VapiClient, KEY, ASSISTANT
from tests.test_b5d_tool_webhook import message, post, result, server, evidence, tool  # noqa: F401
from tests.test_b7a2_decisions import HEAD, PUBLISHER, REVIEWER, Brain
from tests.test_b7d_scope import Shelf

import httpx
from sqlalchemy import event

LEVELS = [int(n) for n in os.environ.get("CARVIS_LATENCY_TECHNICIANS", "1,4,8,16").split(",")]
SECONDS = float(os.environ.get("CARVIS_LATENCY_SECONDS", "60"))
NOISE = int(os.environ.get("CARVIS_LATENCY_NOISE", "2000"))
VAPI_DELAY = float(os.environ.get("CARVIS_LATENCY_VAPI_DELAY", "0.4"))
THINK = tuple(float(n) for n in os.environ.get("CARVIS_LATENCY_THINK", "1.0,2.0").split(","))
REPORT = os.environ.get("CARVIS_LATENCY_REPORT")
SEED = int(os.environ.get("CARVIS_LATENCY_SEED", "17"))

# The questions, by what Stage S does with them (test_b7e_stage_s.py), and how often each is asked.
ANSWERED = ["lug nut torque for installation", "what's the wheel nut torque for installation",
            "torque on the lug nuts when installing", "lug nut torque for installation please"]
REFUSED = ["oil filter torque for installation"]  # unsupported: nothing published
ASKED_BACK = ["caliper torque"]  # clarification
MIX = [(ANSWERED, 0.70), (REFUSED, 0.15), (ASKED_BACK, 0.15)]
REPEATS = 0.05
FEEDBACK_TARGET, ANSWER_TARGET = 2.0, 8.0


@pytest.fixture
def head(scratch, migrator):  # noqa: F811
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


class SlowVapi(Provider):
    """Vapi's API with a fixed delay, as a real request would have."""

    async def handler(self, request):
        await asyncio.sleep(VAPI_DELAY)
        return await super().handler(request)


def percentile(values: list[float], p: float) -> float:
    """Nearest rank."""
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered) - 1, -(-len(ordered) * p // 100) - 1))] if ordered else float("nan")


def summary(values: list[float]) -> dict:
    return {"n": len(values), "p50": percentile(values, 50), "p95": percentile(values, 95), "p99": percentile(values, 99),
            "max": max(values, default=float("nan")), "mean": statistics.fmean(values) if values else float("nan")}


def seed(brain: Brain, shelf: Shelf, noise: int) -> None:
    """The answer (2021 SimMotors Sim One, wheel nut torque) and ``noise`` published records of other cars and parts."""
    texts = [shelf.text()]
    names = [f"sim_{n}" for n in ("two", "three", "four", "five", "six", "seven", "eight", "nine")]
    with psycopg.connect(brain.url) as conn:
        for name in names:
            conn.execute("INSERT INTO carvis.vocabulary (kind, key, label) VALUES ('model', %s, %s) ON CONFLICT DO NOTHING",
                         (name, name))
    models = itertools.cycle(names)
    for n in range(noise):
        if n % 4 == 0:  # the same car, other years: read by the index and filtered by the year
            texts.append(shelf.text(value=90 + n % 40, limits={"year_from": 2010 + n % 8, "year_to": 2010 + n % 8 + 1}))
        else:
            texts.append(shelf.text(value=80 + n % 60, limits={"model": next(models)}))
    for start in range(0, len(texts), 500):
        shelf.many(texts[start:start + 500])


def technicians(scratch, login, shelf: Shelf, count: int) -> list[tuple[str, str]]:  # noqa: F811
    """``(who, conversation)`` for ``count`` members of the synthetic shop, each with an own vehicle."""
    out = []
    for i in range(count):
        who = f"t{i}"
        user = str(ensure(login, f"user-{who}")[1][0])
        with psycopg.connect(scratch.db_admin) as conn:
            conn.execute("INSERT INTO carvis.memberships VALUES (%s, %s, 'member') ON CONFLICT DO NOTHING", (shelf.shop, user))
        with psycopg.connect(scratch.db_admin) as conn:
            conn.execute("SET LOCAL ROLE carvis_app")
            conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                         (user, "{%s}" % shelf.shop))
            vehicle = conn.execute("INSERT INTO carvis.vehicles (workspace_id, year, make, model) VALUES (%s, 2021, "
                                   "'SimMotors', 'Sim One') RETURNING id", (shelf.shop,)).fetchone()[0]
            snapshot = conn.execute("INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) VALUES (%s, 1) "
                                    "RETURNING id", (vehicle,)).fetchone()[0]
            conversation = conn.execute("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s) RETURNING id",
                                        (snapshot,)).fetchone()[0]
        out.append((who, str(conversation)))
    return out


async def technician(client, who: str, vapi_id: str, until: float, rng: random.Random, samples: list) -> None:
    asked: list[tuple[str, str]] = []
    n = 0
    while time.monotonic() < until:
        if asked and rng.random() < REPEATS:
            key, query = rng.choice(asked)
        else:
            n += 1
            questions = rng.choices([q for q, _ in MIX], [w for _, w in MIX])[0]
            key, query = f"{who}-{n}", rng.choice(questions)
            asked.append((key, query))
        started = time.perf_counter()
        response = await post(client, message(tool(key, query=query), vapi_id=vapi_id))
        took = time.perf_counter() - started
        entries = response.json().get("results", []) if response.status_code == 200 else []
        status = result(entries[0])["status"] if entries else f"http_{response.status_code}"
        spoken = bool(entries and (entries[0].get("message") or {}).get("content"))
        samples.append({"took": took, "status": status, "spoken": spoken, "expected": (
            "answered" if query in ANSWERED else "unsupported" if query in REFUSED else "clarification")})
        await asyncio.sleep(rng.uniform(*THINK))


def level(scratch, login, shelf, pin, count: int) -> list[dict]:  # noqa: F811
    people = technicians(scratch, login, shelf, count)
    rng = random.Random(SEED + count)
    provider = SlowVapi()

    async def steps(client, runtime, engine):
        statements = [0]
        event.listen(engine.sync_engine, "before_cursor_execute", lambda *_: statements.__setitem__(0, statements[0] + 1))
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider.handler)) as http:
            runtime.vapi = VapiClient(http, KEY, ASSISTANT)
            for i, (who, conversation) in enumerate(people):
                phone = Phone(client, provider, who)
                call = await phone.dial(conversation, f"vapi-{count}-{who}")
                bound = await phone.bind(call, f"vapi-{count}-{who}")
                assert bound.status_code == 200, bound.text
                if i % 4 == 3:
                    await asyncio.sleep(1.0)  # binds: 5 a second, for all users together
            runtime.brain_pin = pin
            samples: list[dict] = []
            until = time.monotonic() + SECONDS
            statements[0] = 0
            await asyncio.gather(*(technician(client, who, f"vapi-{count}-{who}", until, random.Random(rng.random()), samples)
                                   for who, _ in people))
            # Statements sent by the app, per request: what a database farther away than this one adds, times its round trip.
            return samples, statements[0] / max(1, len(samples))

    from db.engine import APP_POOL_SIZE  # the request path's pool, without its overflow
    return run(login, steps, pool_size=APP_POOL_SIZE)


def test_latency_under_synthetic_load(scratch, login, monkeypatch):  # noqa: F811
    urls = {}
    for name, role in ((REVIEWER, REVIEWER_ROLE), (PUBLISHER, PUBLISHER_ROLE)):
        urls[name] = scratch.login(name)
        _sql(scratch.admin, f"GRANT {role} TO {name} WITH INHERIT TRUE, SET FALSE")
    people = {"a": str(ensure(login, "user-a")[1][0])}
    brain = Brain(scratch, urls, {"a": people["a"]})
    report = {"settings": {"levels": LEVELS, "seconds": SECONDS, "noise": NOISE, "vapi_delay": VAPI_DELAY, "think": THINK,
                           "seed": SEED, "lifetime": answer.LIFETIME}, "levels": {}}
    try:
        brain.wait(0)
        shelf = Shelf(brain)
        started = time.perf_counter()
        seed(brain, shelf, NOISE)
        report["settings"]["seeded_seconds"] = round(time.perf_counter() - started, 1)
        report["settings"]["records"] = brain.rows("SELECT count(*) FROM carvis.evidence_records")[0][0]
        pin = brain.newest()[1]
        for count in LEVELS:
            samples, per_request = level(scratch, login, shelf, pin, count)
            every = [s["took"] for s in samples]
            answered = [s["took"] for s in samples if s["status"] == "answered"]
            report["levels"][count] = {
                "requests": len(samples), "rate_per_s": round(len(samples) / SECONDS, 2),
                "statements_per_request": round(per_request, 1),
                "first_feedback": summary(every), "verified_answer": summary(answered),
                "statuses": {k: sum(1 for s in samples if s["status"] == k) for k in sorted({s["status"] for s in samples})},
                "unexpected": sum(1 for s in samples if s["status"] != s["expected"]),
                "unspoken": sum(1 for s in samples if not s["spoken"])}
            print(json.dumps({count: report["levels"][count]}, default=float), flush=True)
    finally:
        brain.close()
    if REPORT:
        with open(REPORT, "w") as out:
            json.dump(report, out, indent=2)
    for count, numbers in report["levels"].items():
        assert numbers["unexpected"] == 0 and numbers["unspoken"] == 0, (count, numbers["statuses"])
        assert numbers["first_feedback"]["p95"] <= FEEDBACK_TARGET, (count, numbers["first_feedback"])
        assert numbers["verified_answer"]["p95"] <= ANSWER_TARGET, (count, numbers["verified_answer"])
