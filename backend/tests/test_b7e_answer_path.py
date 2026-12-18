# ci-shard: db-4
"""M2 B7e: the answer transaction (``brain/answer.py``) on real PostgreSQL 16 at revision 0016, as ``carvis_app``.

Each test names its case of ``docs/architecture/13-evidence-protocol.md`` section 8. An answer is stopped at a step of
section 5 by replacing ``brain.answer._reached``; a window is opened, applied or closed by the operators' logins of
``test_b7a2_decisions.py``, whose 30 seconds are shortened as each test says.
"""
from __future__ import annotations

import asyncio
import threading
import time
import uuid

import psycopg
import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from api_v1.auth import database_errors
from brain import answer as a
from brain import compile as words
from conversation_store.store import DurableConversationStore
from db.context import ProvisionedUser, create_request_session_factory
from tests.test_b1_migrations import admin_url  # noqa: F401
from tests.test_b7a2_decisions import PUBLISHER, REVIEWER, brain, empty_database, shared  # noqa: F401
from tests.test_b7d_scope import Shelf

TORQUE = "lug nut torque for installation"
LABEL = "Simulated data. "


def close(brain) -> str:  # noqa: F811
    """Ends an open window with an empty ``apply``; the pin of the newest update."""
    if brain.newest()[2] == "open":
        brain.send(REVIEWER, brain.text("apply", decisions=[]))
    elif brain.newest()[0] == 0:
        brain.apply(REVIEWER)
    return brain.newest()[1]


class Desk:
    """One conversation about the synthetic car in ``shelf``'s shop, and its current call."""

    def __init__(self, shelf: Shelf, workspace: str | None = None):
        self.shelf, self.brain = shelf, shelf.brain
        self.workspace = workspace or shelf.shop
        user = str(uuid.uuid4())  # one open conversation per user
        self.user = ProvisionedUser(uuid.UUID(user), "active")
        with psycopg.connect(self.brain.url) as conn:
            conn.execute("INSERT INTO carvis.users (id, auth_issuer, auth_subject) VALUES (%s, 'i', %s)", (user, user))
            conn.execute("INSERT INTO carvis.memberships VALUES (%s, %s, 'owner')", (self.workspace, user))
            conn.execute("SET LOCAL ROLE carvis_app")
            conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                         (user, "{%s}" % self.workspace))
            synthetic = conn.execute("SELECT synthetic FROM carvis.workspaces WHERE id = %s", (self.workspace,)).fetchone()[0]
            make, model = ("SimMotors", "Sim One") if synthetic else ("Acme", "Roadster")
            self.vehicle = conn.execute("INSERT INTO carvis.vehicles (workspace_id, year, make, model) VALUES (%s, 2021, %s, %s) "
                                        "RETURNING id", (self.workspace, make, model)).fetchone()[0]
            snapshot = conn.execute("INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) VALUES (%s, 1) "
                                    "RETURNING id", (self.vehicle,)).fetchone()[0]
            self.conversation = conn.execute("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s) RETURNING id",
                                             (snapshot,)).fetchone()[0]
        self.keys = iter(range(10 ** 6))

    def run(self, scenario):
        """``scenario(desk)`` with a store on its own engine, and a current call in ``self.capture``."""
        async def steps():
            engine = create_async_engine(make_url(self.brain.url).set(drivername="postgresql+psycopg"))
            self.store = DurableConversationStore(create_request_session_factory(engine))
            try:
                call = await self.store.start_call(self.user, self.conversation)
                self.capture = await self.store.capture(self.user, call.id)
                return await scenario(self)
            finally:
                await engine.dispose()
        return asyncio.run(steps())

    async def ask(self, query=TORQUE, pin=..., key=None, repeat=False, capture=None) -> a.Reply | None:
        key = key or f"tool-{next(self.keys)}"
        self.key = key
        return await a.respond(self.store, self.user, capture or self.capture, pin=self.brain.newest()[1] if pin is ... else pin,
                               tool_call_id=key, query=query, repeat=repeat)

    def turn(self, key=None) -> tuple:
        rows = self.brain.rows("SELECT t.outcome, t.refusal_reason, t.answer_text, t.question_text, t.id FROM carvis.turns AS t "
                               "JOIN carvis.calls AS k ON k.id = t.call_id WHERE k.conversation_id = %s AND t.tool_call_id = %s",
                               self.conversation, key or self.key)
        return rows[0] if rows else None

    def references(self, key=None) -> list:
        return self.brain.rows("SELECT r.evidence_id, r.state_version, r.digest FROM carvis.evidence_references AS r "
                               "WHERE r.turn_id = %s ORDER BY r.ordinal", self.turn(key)[4])


@pytest.fixture
def desk(brain):  # noqa: F811
    close(brain)
    shelf = Shelf(brain)
    shelf.record = shelf.add()
    close(brain)
    yield Desk(shelf)
    close(brain)


def stop_at(monkeypatch, step, action, nth=1, **more):
    """Runs ``action`` (sync or async) once, when an answer reaches ``step`` for the ``nth`` time; ``more``: other steps and
    their actions, each once, at their first time."""
    actions, counts = {step: (nth, action), **{name: (1, other) for name, other in more.items()}}, {}

    async def reached(name):
        counts[name] = counts.get(name, 0) + 1
        if name in actions and counts[name] == actions[name][0]:
            done = actions.pop(name)[1]()
            if asyncio.iscoroutine(done):
                await done
    monkeypatch.setattr(a, "_reached", reached)


def sqlstate(info) -> str | None:
    return getattr(getattr(info.value, "orig", None), "sqlstate", None)


def delivered(reply) -> bool:
    return reply is not None and reply.status == "answered" and reply.kept and reply.clock.fresh()


# --- what is recorded ------------------------------------------------------------------------------------------------

def test_an_answer_is_recorded_with_its_references(desk):
    reply = desk.run(lambda d: d.ask())
    assert delivered(reply) and reply.text.startswith(LABEL + "For the 2021 SimMotors Sim One, the wheel fastener torque")
    assert "103 newton meters" in reply.text
    assert desk.turn()[:4] == ("answered", None, reply.text, TORQUE)
    record = desk.shelf.record
    assert desk.references() == [(record, desk.brain.state(str(record))[0], desk.brain.digest(str(record)))]


def test_a_refusal_is_a_refused_turn_with_its_text(desk):
    reply = desk.run(lambda d: d.ask("oil filter torque for installation"))
    assert (reply.status, reply.kept) == ("unsupported", True) and reply.text.startswith(LABEL)
    assert desk.turn()[:3] == ("refused", "unsupported", reply.text) and desk.references() == []
    reply = desk.run(lambda d: d.ask("caliper torque"))
    assert reply.status == "clarification" and desk.turn()[:2] == ("clarification", "clarification")
    assert "Do you mean" not in reply.text  # nothing is kept that a "yes" could confirm


def test_another_workspace_is_not_answered_here(desk, brain):  # noqa: F811
    real = str(uuid.uuid4())
    with psycopg.connect(brain.url) as conn:
        conn.execute("INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES (%s, 'shop', 'R', false)", (real,))
        conn.execute("INSERT INTO carvis.memberships VALUES (%s, %s, 'owner')", (real, desk.shelf.user))
    other = Desk(desk.shelf, real)
    assert other.run(lambda d: d.ask()) is None and other.turn() is None


# --- the pin (case 8) and the steps (cases 4 to 6) -------------------------------------------------------------------

def test_case_8_only_the_pin_of_the_newest_update_in_force(desk, brain):  # noqa: F811
    before = brain.newest()[1]
    brain.apply(REVIEWER)
    after = brain.newest()[1]
    unavailable = words.refusal(words.UNAVAILABLE, True)
    for pin in (None, "0" * 64, "f" * 64, before, after.upper()):
        reply = desk.run(lambda d: d.ask(pin=pin))
        assert (reply.status, reply.text, reply.kept) == ("brain_unavailable", unavailable, True), pin
        assert desk.turn()[:3] == ("refused", "brain_unavailable", unavailable) and desk.references() == []
    brain.open()
    opened = brain.newest()[1]
    assert desk.run(lambda d: d.ask(pin=opened)).status == "brain_unavailable"
    assert desk.run(lambda d: d.ask(pin=after)).status == "brain_unavailable"
    assert delivered(desk.run(lambda d: d.ask(pin=close(brain))))


@pytest.mark.parametrize("step, answered", [
    ("A2", False), ("A3 records", False), ("A4", False), ("A5", True), ("A6", True)])
def test_case_4_an_open_at_each_step(desk, brain, monkeypatch, step, answered):  # noqa: F811
    stop_at(monkeypatch, step, brain.open)
    reply = desk.run(lambda d: d.ask())
    assert brain.newest()[2] == "open"
    assert delivered(reply) is answered and (answered or reply.status == "brain_unavailable")
    assert desk.turn()[:2] == (("answered", None) if answered else ("refused", "brain_unavailable"))
    assert (desk.references() != []) is answered


def test_case_5_an_answer_that_waits_is_not_delivered(desk, monkeypatch):
    stop_at(monkeypatch, "A5", lambda: asyncio.sleep(5))
    with pytest.raises(database_errors()):  # before its COMMIT: the session or the deadline ends it
        desk.run(lambda d: d.ask())
    assert desk.turn() is None
    stop_at(monkeypatch, "A6", lambda: asyncio.sleep(5.2))  # after its COMMIT
    reply = desk.run(lambda d: d.ask())
    assert reply.status == "answered" and not reply.clock.fresh() and desk.turn()[0] == "answered"


def test_a6_counts_both_clocks(monkeypatch):
    clock = a.Clock.start()
    assert clock.fresh()
    assert not a.Clock(clock.monotonic - 5.1, clock.wall).fresh()
    assert not a.Clock(clock.monotonic, clock.wall - 5.1).fresh()


@pytest.mark.parametrize("step, answered", [
    ("A2", False), ("A3 records", False), ("A4", False), ("A5", True), ("A6", True)])
def test_case_6_a_whole_window_runs_past(desk, brain, monkeypatch, step, answered):  # noqa: F811
    """The wait is 1.5 s and an answer lives 1 s: an answer delivered while the window runs comes before its decision."""
    monkeypatch.setattr(a, "LIFETIME", 1.0)
    brain.wait(1.5)
    decided = {}

    def window():
        brain.open()

        def rest():
            try:
                brain.apply(REVIEWER, brain.decide("withdraw", str(desk.shelf.record)))
            finally:
                decided["at"] = time.monotonic()
        decided["thread"] = threading.Thread(target=rest)
        decided["thread"].start()
    stop_at(monkeypatch, step, window)
    reply = desk.run(lambda d: d.ask())
    sent, fresh = time.monotonic(), delivered(reply)
    decided["thread"].join()
    brain.wait(0)
    assert fresh is answered and brain.state(str(desk.shelf.record))[1] == "withdrawn"
    if answered:
        assert sent < decided["at"]
    assert desk.run(lambda d: d.ask(pin=close(brain))).status == "unsupported"


def test_the_timeouts_of_a1(desk, brain, monkeypatch):  # noqa: F811
    monkeypatch.setattr(a, "LIFETIME", 30.0)
    holder = psycopg.connect(brain.url)
    try:
        def lock():
            holder.execute("LOCK TABLE carvis.evidence_records IN ACCESS EXCLUSIVE MODE")
        stop_at(monkeypatch, "A3 records", lock)
        started = time.monotonic()
        with pytest.raises(database_errors()) as refused:
            desk.run(lambda d: d.ask())
        # lock_timeout (55P03) and statement_timeout (57014) are both 2 s; the statement's starts first and wins
        assert sqlstate(refused) in ("55P03", "57014") and 1.5 < time.monotonic() - started < 6
    finally:
        holder.rollback()
        holder.close()
    stop_at(monkeypatch, "A4", lambda: asyncio.sleep(4.5))
    with pytest.raises(database_errors()):  # idle_in_transaction_session_timeout
        desk.run(lambda d: d.ask())
    assert desk.turn() is None
    monkeypatch.setattr(a, "NEWEST", a.NEWEST.replace("FROM carvis.brain_updates AS u", "FROM carvis.brain_updates AS u, pg_sleep(2.5)"))
    stop_at(monkeypatch, "A1", lambda: None)
    with pytest.raises(database_errors()) as refused:
        desk.run(lambda d: d.ask())
    assert sqlstate(refused) == "57014" and desk.turn() is None  # statement_timeout


def test_an_answer_lives_at_most_5_seconds_in_all(desk, monkeypatch):
    """No pause is long enough for the session to end it, but together they are."""
    stop_at(monkeypatch, "A3", lambda: asyncio.sleep(2.8), A4=lambda: asyncio.sleep(2.8))
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        desk.run(lambda d: d.ask())
    assert time.monotonic() - started < 5.8 and desk.turn() is None


# --- the call (case 28) and a repeat (case 29) -----------------------------------------------------------------------

def test_case_28_the_call_is_superseded_before_a4(desk, monkeypatch):
    stop_at(monkeypatch, "A4", lambda: desk.store.start_call(desk.user, desk.conversation))
    reply = desk.run(lambda d: d.ask())
    assert reply.text is None and desk.turn() is None


def test_case_29_a_repeat_is_evaluated_again(desk, brain, monkeypatch):  # noqa: F811
    async def twice(d, between=None):
        first = await d.ask()
        if between:
            done = between(d)
            if asyncio.iscoroutine(done):
                await done
        return first, await d.ask(key=d.key, repeat=True)

    first, again = desk.run(twice)
    assert delivered(first) and delivered(again) and again.text == first.text

    def republished(d):  # the same content and text, a new version
        record = str(d.shelf.record)
        brain.apply(REVIEWER, brain.decide("quarantine", record))
        brain.apply(REVIEWER, brain.decide("reapprove", record))
        brain.apply(PUBLISHER, brain.decide("publish", record))
    first, again = desk.run(lambda d: twice(d, republished))
    assert delivered(first) and (again.status, again.kept) == ("unverified", False)
    assert delivered(desk.run(lambda d: d.ask()))

    def contradicted(d):
        d.shelf.add("verified", value=150)
        return close(brain)
    first, again = desk.run(lambda d: twice(d, contradicted))
    assert delivered(first) and (again.status, again.kept) == ("conflict", False) and again.text.startswith(LABEL)

    desk = Desk(Shelf(brain))
    desk.shelf.record = desk.shelf.add()

    def withdrawn(d):
        brain.apply(REVIEWER, brain.decide("withdraw", str(d.shelf.record)))
    first, again = desk.run(lambda d: twice(d, withdrawn))
    assert delivered(first) and (again.status, again.kept) == ("unsupported", False)

    desk = Desk(Shelf(brain))
    desk.shelf.record = desk.shelf.add()
    close(brain)
    first, again = desk.run(lambda d: twice(d, lambda _: monkeypatch.setattr(words, "LABEL", "Simulated.")))
    assert delivered(first) and (again.status, again.kept) == ("unverified", False)
    monkeypatch.setattr(words, "LABEL", "Simulated data.")

    def switched(d):
        with psycopg.connect(brain.url) as conn:
            conn.execute("UPDATE carvis.vehicles SET version = version + 1 WHERE id = %s", (d.vehicle,))
    first, again = desk.run(lambda d: twice(d, switched))
    assert delivered(first) and again.text is None  # a repeat adds no turn:
    assert len(brain.rows("SELECT 1 FROM carvis.turns AS t JOIN carvis.calls AS k ON k.id = t.call_id "
                          "WHERE k.conversation_id = %s AND t.tool_call_id = %s", desk.conversation, desk.key)) == 1


def test_case_29_a_repeat_locks_like_a_new_turn_and_checks_the_pin_last(desk, brain, monkeypatch):  # noqa: F811
    edits = {}

    def edit():
        with psycopg.connect(brain.url) as conn:
            conn.execute("SET lock_timeout = '300ms'")
            try:
                conn.execute("UPDATE carvis.vehicles SET version = version + 1 WHERE id = %s", (desk.vehicle,))
            except psycopg.errors.LockNotAvailable:
                edits["waited"] = True
    stop_at(monkeypatch, "A3", edit, nth=2)

    async def twice(d):
        await d.ask()
        return await d.ask(key=d.key, repeat=True)
    assert delivered(desk.run(twice)) and edits == {"waited": True}
    stop_at(monkeypatch, "A4", brain.open, nth=2)
    again = desk.run(twice)
    assert (again.status, again.kept) == ("brain_unavailable", False)


# --- what was altered (case 30) and what belongs to others (case 31) -------------------------------------------------

def altered(brain, statement, *params):  # noqa: F811
    with psycopg.connect(brain.url) as conn:
        conn.execute("SET session_replication_role = replica")
        conn.execute(statement, params)


@pytest.mark.parametrize("change", ["content", "column", "requirement", "decision", "contract", "contradicting"])
def test_case_30_what_a_superuser_altered_is_unverified(desk, brain, change):  # noqa: F811
    shelf, record = desk.shelf, desk.shelf.record
    if change == "requirement":
        step = shelf.add(kind="procedure_step")
        record = shelf.add(kind="procedure", requires=[(step, "step")])
        query = "lug nut procedure for installation"
    else:
        query = TORQUE
    close(brain)
    assert delivered(desk.run(lambda d: d.ask(query)))
    if change == "content":
        altered(brain, "UPDATE carvis.evidence_records SET content = replace(content, '103', '130') WHERE id = %s", record)
    elif change == "column":  # the record is still read, and its content says no axle
        altered(brain, "UPDATE carvis.evidence_records SET axle = 'front' WHERE id = %s", record)
    elif change == "requirement":
        altered(brain, "UPDATE carvis.evidence_dependencies SET role = 'value' WHERE record_id = %s", record)
    elif change == "decision":
        altered(brain, "UPDATE carvis.brain_decisions SET digest = %s WHERE record_id = %s", "e" * 64, record)
    else:
        target = record if change == "contract" else shelf.add("verified", value=150)
        close(brain)
        altered(brain, "UPDATE carvis.evidence_records SET content = replace(content, '\"carvis-evidence/1\"', '\"x\"') "
                       "WHERE id = %s", target)
    reply = desk.run(lambda d: d.ask(query))
    assert (reply.status, desk.references()) == ("unverified", []), change


def test_case_31_other_shops_records_change_nothing(desk, brain):  # noqa: F811
    first = desk.run(lambda d: d.ask())
    other = Shelf(brain)
    for state in ("pending", "verified", "published", "rejected", "quarantined", "withdrawn"):
        other.add(state, value=150)
    close(brain)
    again = desk.run(lambda d: d.ask())
    assert delivered(again) and again.text == first.text
