# ci-shard: db-4
"""M2 B7d: which records matter, on real PostgreSQL 16 at revision 0016, read as ``carvis_app``.

The cases are those of ``docs/architecture/13-evidence-protocol.md`` section 8. The outcome of each belongs to B7e; here it is
shown that the right records are in the right uses, with the right fit. What ``trace`` alone decides is tested without a
database at the end.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import uuid
from datetime import date
from types import SimpleNamespace

import psycopg
import pytest
from sqlalchemy.engine import make_url
from sqlalchemy import text as sql
from sqlalchemy.ext.asyncio import create_async_engine

from brain import scope
from brain.contracts import Evidence, read_quantity, serialize
from brain.questions import Question
from brain.scope import AUTHORIZING, MAYBE, NOT_APPLICABLE, QUARANTINED, REMOVED, UNMAPPED, UNPUBLISHED, YES, TooMany, Vehicle
from tests.test_b1_migrations import admin_url  # noqa: F401
from tests.test_b7a2_decisions import PUBLISHER, REVIEWER, brain, empty_database, shared  # noqa: F401
from tests.test_b7a_knowledge import RECORD, add_source

TORQUE = Question("specification", "wheel_fastener", "torque", "installation")
CAR = {"year": 2021, "make": "SimMotors", "model": "Sim One", "attributes": {}}
PAGES = itertools.count(1)
REVISION = uuid.uuid4()
FRONT, REAR, LEFT = ("front", None, None, None), ("rear", None, None, None), (None, "left", None, None)


def known(**values) -> dict:
    return {**CAR, "attributes": {name: value if isinstance(value, dict) else {"state": "known", "value": value}
                                  for name, value in values.items()}}


class Shelf:
    """Contract evidence of one new shop, so that no test sees the records of another."""

    def __init__(self, brain):
        self.brain, self.shop, self.user = brain, str(uuid.uuid4()), brain.world["a"]
        with psycopg.connect(brain.url) as conn:
            conn.execute("INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES (%s, 'shop', 'S', true)", (self.shop,))
            conn.execute("INSERT INTO carvis.memberships VALUES (%s, %s, 'owner')", (self.shop, self.user))
            self.scope = conn.execute("INSERT INTO carvis.brain_scopes (kind, workspace_id, synthetic) VALUES ('workspace', %s, true) "
                                      "RETURNING id", (self.shop,)).fetchone()[0]
            conn.execute("INSERT INTO carvis.vocabulary (kind, key, label) VALUES ('trim', 'sport', 'S'), ('transmission', 'cvt', 'C') "
                         "ON CONFLICT DO NOTHING")
            self.source = add_source(conn, self.scope, True)

    def text(self, kind="specification", value=103, requires=(), body=None, limits=None, source=None, **subject) -> str:
        raw = f"{value} N·m"
        subjects = {"specification": {"component": "wheel_fastener", "operation": "installation", "property": "torque"},
                    "procedure_step": {}}
        bodies = {"specification": lambda: {"raw_value": raw, "quantity": read_quantity(raw).model_dump()},
                  "procedure": lambda: {"procedure_key": "wheels", "title": "Fit the wheels", "step_count": 1},
                  "procedure_step": lambda: {"procedure_key": "wheels", "number": 1, "text": "Fit the wheel"},
                  "warning": lambda: {"text": "Do not reuse a nut"}}
        base = subjects.get(kind, {"component": "wheel_fastener", "operation": "installation"})
        return serialize(Evidence.model_validate_json(json.dumps({
            "schema": "carvis-evidence/1", "kind": kind, "subject": {k: v for k, v in {**base, **subject}.items() if v},
            "applicability": {"make": "simmotors", "model": "sim_one", "year_from": 2020, "year_to": 2022, **(limits or {})},
            "unresolved": [], "requires": [{"evidence_id": i, "role": r} for i, r in requires],
            "source": {"revision_id": (source or self.source)["revision_id"], "fragment_ids": (source or self.source)["fragment_ids"],
                       "page": next(PAGES), "section": "Wheels", "excerpt": f"Wheel nut torque: {raw}"},
            "body": {**bodies[kind](), **(body or {})}}, default=str)))

    def add(self, state="published", **what) -> uuid.UUID:
        return self.many([self.text(**what)], state)[0]

    def many(self, texts, state="published") -> list[uuid.UUID]:
        with psycopg.connect(self.brain.url) as conn:
            ids = [conn.execute(RECORD + " RETURNING id", (self.scope, t)).fetchone()[0] for t in texts]
        for decision in {"pending": (), "verified": ("verify",), "published": ("verify", "publish"), "rejected": ("reject",),
                         "quarantined": ("verify", "quarantine"), "withdrawn": ("verify", "withdraw")}[state]:
            self.brain.apply(PUBLISHER if decision == "publish" else REVIEWER, *(self.brain.decide(decision, str(i)) for i in ids))
        return ids

    def read(self, question=TORQUE, car=CAR, shop=None, context=()) -> scope.Scope:
        async def run():
            engine = create_async_engine(make_url(self.brain.url).set(drivername="postgresql+psycopg"))
            try:
                async with engine.connect() as conn:
                    await conn.execute(sql("SELECT set_config('app.user_id', :u, true), set_config('app.workspace_ids', :w, true)"),
                                       {"u": self.user, "w": "{%s}" % ",".join((shop or self.shop, *context))})
                    await conn.execute(sql("SET LOCAL ROLE carvis_app"))
                    return await scope.read(conn, uuid.UUID(shop or self.shop), question, Vehicle.of(car))
            finally:
                await engine.dispose()
        return asyncio.run(run())


@pytest.fixture
def shelf(brain):  # noqa: F811
    return Shelf(brain)


def asked(found) -> dict:
    """The members of the question's own use."""
    return found.uses[0].members


# --- with the database -----------------------------------------------------------------------------------------------

def test_every_state_has_its_class(shelf):
    ids = {state: shelf.add(state, value=100 + n) for n, state in enumerate(
        ("pending", "rejected", "verified", "published", "quarantined", "withdrawn"))}
    found = shelf.read()
    assert {state: found.records[i].cls for state, i in ids.items() if i in found.records} == {
        "verified": UNPUBLISHED, "published": AUTHORIZING, "quarantined": QUARANTINED, "withdrawn": REMOVED}
    assert set(asked(found)) == {ids[s] for s in ("verified", "published", "quarantined", "withdrawn")}
    record = found.records[ids["published"]]
    assert record.version == 2 and record.evidence.body.raw_value == "103 N·m"
    shelf.brain.apply(REVIEWER, shelf.brain.decide("withdraw", str(ids["published"]), reason="suspect_conflict"))
    assert shelf.read().records[ids["published"]].cls == scope.SUSPECT


def test_case_17_the_limit(shelf):
    """256 records in the uses; pending and superseded ones beside them do not count."""
    shelf.many([shelf.text() for _ in range(256)], "published")
    shelf.many([shelf.text() for _ in range(300)], "pending")
    shelf.many([shelf.text() for _ in range(300)], "withdrawn")
    found = shelf.read()
    assert sum(found.records[i].cls == AUTHORIZING for i in asked(found)) == 256
    shelf.add()
    with pytest.raises(TooMany):
        shelf.read()


def test_case_17_rows_that_are_read(shelf, monkeypatch):
    monkeypatch.setattr(scope, "MAX_ROWS", 3)
    shelf.many([shelf.text() for _ in range(3)], "withdrawn")
    shelf.read()
    shelf.add()
    with pytest.raises(TooMany):
        shelf.read()


def test_case_20_one_use_for_each_required_position(shelf):
    """Front and rear differ and are never compared; a second source at the rear is seen there only."""
    front, rear = shelf.add(value=103, axle="front"), shelf.add(value=120, axle="rear")
    step = shelf.add(kind="procedure_step", requires=[(front, "value"), (rear, "value")],
                     body={"text": "Tighten to {value:1} in front and {value:2} behind"})
    job = shelf.add(kind="procedure", requires=[(step, "step")])
    question = Question("procedure", "wheel_fastener", None, "installation")
    uses = {u.target: u for u in shelf.read(question).uses}
    assert set(uses) == {None, step, front, rear}
    assert (uses[front].position[0], uses[rear].position[0]) == ("front", "rear")
    assert set(uses[front].members) == {front} and set(uses[rear].members) == {rear} and set(uses[None].members) == {job}
    other = shelf.add("verified", value=125, axle="rear")
    uses = {u.target: u for u in shelf.read(question).uses}
    assert set(uses[front].members) == {front} and set(uses[rear].members) == {rear, other}


def test_case_21_the_axle(shelf):
    front, everywhere = shelf.add(value=103, axle="front"), shelf.add(value=120)
    assert asked(shelf.read()) == {front: MAYBE, everywhere: YES}
    for axle, members in (("front", {front: YES, everywhere: YES}), ("rear", {everywhere: YES})):
        assert asked(shelf.read(Question("specification", "wheel_fastener", "torque", "installation", axle=axle))) == members


def test_case_22_the_trim(shelf):
    plain, sport = shelf.add(), shelf.add(value=120, limits={"trim": "sport"})
    assert asked(shelf.read()) == {plain: YES, sport: MAYBE}
    assert asked(shelf.read(car=known(trim="Sportline"))) == {plain: YES, sport: MAYBE}  # unmapped
    assert asked(shelf.read(car=known(trim={"state": "not_applicable"}))) == {plain: YES}


def test_case_24_the_operation(shelf):
    question = Question("specification", "wheel_fastener", "torque")
    assert shelf.read(question).operations == ()
    one = shelf.add()
    shelf.add("withdrawn", value=90, operation="inspection")
    shelf.add(value=91, operation="alignment", limits={"trim": "sport"})
    for car in (known(trim={"state": "not_applicable"}),):
        found = shelf.read(question, car)
        assert found.operations == ("installation",) and found.question.operation == "installation" and set(asked(found)) == {one}
    found = shelf.read(question)  # undetermined: it may be meant
    assert found.operations == ("alignment", "installation") and found.uses == ()
    shelf.add("pending", value=92, operation="general")
    assert shelf.read(question, known(trim={"state": "not_applicable"})).operations == ("installation",)


def test_an_unreadable_record_counts_with_its_columns(shelf):
    """Changed content, digest, column, requirement or decision: the record stays in the use and has no evidence."""
    value = shelf.add(value=111, operation="inspection")
    warning = shelf.add(kind="warning", requires=[(value, "value")], body={"text": "Not above {value:1}"})
    good = shelf.add()
    for record, change in ((good, "UPDATE carvis.evidence_records SET content = replace(content, '103', '104') WHERE id = %s"),
                           (good, "UPDATE carvis.evidence_records SET year_to = 2021 WHERE id = %s"),
                           (good, "UPDATE carvis.evidence_records SET side = 'left' WHERE id = %s"),
                           (good, "UPDATE carvis.brain_decisions SET digest = repeat('0', 64) WHERE record_id = %s"),
                           (good, "UPDATE carvis.evidence_records SET digest = repeat('0', 64) WHERE id = %s"),
                           (warning, "UPDATE carvis.evidence_dependencies SET role = 'warning' WHERE record_id = %s"),
                           (warning, "DELETE FROM carvis.evidence_dependencies WHERE record_id = %s")):
        assert shelf.read().records[record].evidence is not None
        with psycopg.connect(shelf.brain.url, autocommit=True) as conn:
            tables = ("evidence_records", "brain_decisions", "evidence_dependencies")
            conn.execute("SET session_replication_role = replica")
            for table in tables:
                conn.execute(f"CREATE TEMP TABLE kept_{table} AS SELECT * FROM carvis.{table} WHERE "
                             f"{'id' if table == 'evidence_records' else 'record_id'} = '{record}'")
            conn.execute(change, (record,))
            found = shelf.read()
            assert found.records[record].evidence is None and record in asked(found), change
            for table in tables:
                conn.execute(f"DELETE FROM carvis.{table} WHERE {'id' if table == 'evidence_records' else 'record_id'} = '{record}'")
                columns = [c for c, in conn.execute("SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 "
                                                    "AND NOT attisdropped AND attgenerated = ''", (f"carvis.{table}",))]
                conn.execute(f"INSERT INTO carvis.{table} ({', '.join(columns)}) SELECT {', '.join(columns)} FROM kept_{table}")


def test_requirements_peers_and_unnamed_steps_are_read(shelf):
    """Also those of another component, which the question alone would not find."""
    oil = {"component": "oil_drain_plug", "operation": "installation", "property": "torque"}
    needed, peer = shelf.add(value=40, **oil), shelf.add("verified", value=45, **oil)
    step = shelf.add(kind="procedure_step", requires=[(needed, "value")], body={"text": "Tighten to {value:1}"})
    unnamed = shelf.add("verified", kind="procedure_step", body={"number": 2, "text": "And again"})
    elsewhere = shelf.add(kind="procedure_step", body={"procedure_key": "another"})
    job = shelf.add(kind="procedure", requires=[(step, "step")])
    found = shelf.read(Question("procedure", "wheel_fastener", None, "installation"))
    uses = {u.target: set(u.members) for u in found.uses}
    assert uses == {None: {job, unnamed}, step: {step}, needed: {needed, peer}} and elsewhere not in found.records
    shelf.brain.apply(REVIEWER, shelf.brain.decide("withdraw", str(needed)))
    assert {u.target: u.missing for u in shelf.read(Question("procedure", "wheel_fastener", None, "installation")).uses} == {
        None: False, step: False, needed: True}


def test_another_shops_records_are_not_there(shelf, brain):  # noqa: F811
    other = Shelf(brain)
    other.add()
    assert shelf.read(Question("specification", "wheel_fastener", "torque")).operations == ()
    # Not even if the context of the transaction had both.
    assert shelf.read(context=(other.shop,)).records == {}
    assert other.read().uses[0].members and not shelf.read(shop=other.shop[:-1] + ("0" if other.shop[-1] != "0" else "1")).records


def test_another_vehicles_records_are_not_read(shelf):
    shelf.add()
    for change in ({"year": 2019}, {"year": 2023}, {"model": "Sim Two"}, {"make": "Acme"}):
        assert shelf.read(car={**CAR, **change}).records == {}
    assert shelf.read(car={**CAR, "make": " simmotors", "model": "SIM-ONE"}).records


# --- without a database ----------------------------------------------------------------------------------------------

def record(kind="specification", cls=AUTHORIZING, requires=(), position=scope.ANYWHERE, columns=None, **limits):
    names = dict.fromkeys((*scope.VARIANTS, "production_from", "production_to"))
    of = {"specification": ("c", "o", "p"), "procedure": ("c", "o", None), "warning": ("c", "o", None), "procedure_step": (None,) * 3}
    component, operation, prop = of[kind]
    return scope.Record(**{**dict(
        id=uuid.uuid4(), kind=kind, component=component, operation=operation, property=prop, position=position, make="simmotors",
        model="sim_one", year_from=2000, year_to=2030, procedure_key="k" if kind.startswith("procedure") else None, revision_id=REVISION,
        document_id=REVISION, digest="", version=2, cls=cls, requires=tuple(r.id for r in requires),
        evidence=SimpleNamespace(applicability=SimpleNamespace(**{**names, **limits}))), **(columns or {})})


def uses(*records, question=Question("specification", "c", "p", "o"), car=None, allowed=(YES, MAYBE)) -> dict:
    """Target and position to the members. A target that is missing has the mark ``missing`` among them."""
    found = scope.trace(question, car or Vehicle.of(CAR), {r.id: r for r in records}, allowed)
    return {(u.target, u.position): set(u.members) | ({"missing"} if u.missing else set()) for u in found}


@pytest.mark.parametrize("limits, months", [
    ({"production_to": date(2015, 6, 15)}, {"2015-05": YES, "2015-06": MAYBE, "2015-07": scope.NO}),
    ({"production_from": date(2015, 6, 15)}, {"2015-05": scope.NO, "2015-06": MAYBE, "2015-07": YES}),
    ({"production_from": date(2015, 6, 1), "production_to": date(2015, 6, 30)}, {
        "2015-05": scope.NO, "2015-06": YES, "2015-07": scope.NO, "2015-13": MAYBE, "2015-00": MAYBE, "June 2015": MAYBE}),
    ({}, {"2015-06": YES, "June 2015": YES})])
def test_case_25_the_production_month(limits, months):
    for month, fit in months.items():
        assert scope.fits(record(**limits), Vehicle.of(known(production_date=month))) == fit, month
    assert scope.fits(record(**limits), Vehicle.of(CAR)) == (MAYBE if limits else YES)
    assert scope.fits(record(**limits), Vehicle.of(known(production_date={"state": "not_applicable"}))) == (scope.NO if limits else YES)


def test_case_23_an_attribute_is_looked_up_among_its_own_terms():
    car = Vehicle.of(known(trim="Automatic", transmission="CVT", drivetrain={"state": "unknown"}, market={"state": "not_applicable"}))
    assert car.attributes == {"trim": UNMAPPED, "transmission": "cvt", "market": NOT_APPLICABLE}
    assert Vehicle.of(known(trim="CVT")).attributes == {"trim": UNMAPPED}
    for limits, fit in (({"transmission": "cvt"}, YES), ({"transmission": "6mt"}, scope.NO), ({"trim": "sport"}, MAYBE),
                        ({"drivetrain": "awd"}, MAYBE), ({"market": "us"}, scope.NO),
                        ({"trim": "sport", "transmission": "6mt"}, scope.NO)):
        assert scope.fits(record(**limits), car) == fit, limits


def test_the_order_of_the_records_does_not_matter():
    one, two = record(), record(trim="sport")
    car = Vehicle.of(CAR)
    question = Question("specification", "c", "p", "o")
    forward = scope.trace(question, car, {r.id: r for r in (one, two)})
    assert forward == scope.trace(question, car, {r.id: r for r in (two, one)}) and forward[0].members == {one.id: YES, two.id: MAYBE}
    assert json.dumps(sorted(forward[0].members.values())) == json.dumps(sorted([YES, MAYBE]))


def test_a_record_of_another_vehicle_never_fits():
    car = Vehicle.of(CAR)
    for columns in ({"year_to": 2020}, {"year_from": 2022}, {"model": "other"}, {"make": "other"}):
        for evidence in ({}, {"evidence": None}):
            assert scope.fits(record(columns={**columns, **evidence}), car) == scope.NO
    assert scope.fits(record(columns={"evidence": None}), car) == YES


def test_the_position_of_a_requirement_comes_from_the_nearest_that_names_it():
    """Axis by axis: the record itself, then what requires it, then the question."""
    asked_rear = Question("specification", "c", "p", "o", axle="rear", side="left")
    for own, parent, expected in ((FRONT, REAR, ("front", "left", None, None)), (scope.ANYWHERE, REAR, ("rear", "left", None, None)),
                                  (scope.ANYWHERE, scope.ANYWHERE, ("rear", "left", None, None))):
        value = record(position=own, columns={"component": "d"})
        first = record(position=parent, requires=[value])
        assert (value.id, expected) in uses(value, first, question=asked_rear)
    value = record(position=FRONT, columns={"component": "d"})
    parent = record(position=REAR, requires=[value])
    assert (value.id, FRONT) in uses(value, parent) and uses(value, parent)[value.id, FRONT] == {value.id}


def test_a_requirement_in_two_positions_has_two_uses():
    """Its peers are compared with the position of each."""
    value, peer = record(columns={"component": "d"}), record(cls=UNPUBLISHED, position=REAR, columns={"component": "d"})
    front, rear = (record(position=p, requires=[value]) for p in (FRONT, REAR))
    found = uses(value, peer, front, rear)
    assert found[value.id, FRONT] == {value.id} and found[value.id, REAR] == {value.id, peer.id}


def test_the_operation_is_meant_only_by_a_record_that_fits_the_position():
    front, rear = record(position=FRONT), record(position=REAR, columns={"operation": "inspection"})
    question = Question("specification", "c", "p", axle="rear")
    assert scope.operations(question, Vehicle.of(CAR), [front, rear]) == ("inspection",)


def test_a_warning_counts_for_its_operation_or_for_all():
    value = record()
    every, same, other = (record("warning", columns={"operation": o}) for o in (None, "o", "inspection"))
    assert uses(value, every, same, other) == {(None, scope.ANYWHERE): {value.id, every.id, same.id}}


def test_only_a_published_record_that_fits_opens_the_uses_of_its_requirements():
    value = record(columns={"component": "d"})
    for cls in (UNPUBLISHED, QUARANTINED, scope.SUSPECT, REMOVED):
        assert len(uses(value, record(cls=cls, requires=[value]))) == 1
    maybe = record(requires=[value], trim="sport")
    assert len(uses(value, maybe)) == 2 and len(uses(value, maybe, allowed=(YES,))) == 1
    inner = record(columns={"component": "e"})
    for cls, opened in ((AUTHORIZING, 3), (QUARANTINED, 2), (UNPUBLISHED, 2)):
        middle = record(cls=cls, requires=[inner], columns={"component": "d"})
        assert len(uses(inner, middle, record(requires=[middle]))) == opened


def test_what_makes_a_requirement_missing():
    for change in ({"cls": scope.INERT}, {"cls": REMOVED}, {"columns": {"component": "d", "model": "other"}}):
        value = record(**{"columns": {"component": "d"}, **change})
        found = uses(value, record(requires=[value]))
        assert "missing" in found[value.id, scope.ANYWHERE], change
    gone = record()
    assert uses(record(requires=[gone]))[gone.id, scope.ANYWHERE] == {"missing"}
    held = record(cls=QUARANTINED, columns={"component": "d"})
    assert uses(held, record(requires=[held]))[held.id, scope.ANYWHERE] == {held.id}


def test_the_position_of_a_named_requirement_is_not_compared():
    """The reviewed link chose it. With two axes that differ from the use, it stays."""
    value = record(position=LEFT, columns={"component": "d"})
    peer = record(position=(None, "right", None, None), columns={"component": "d"})
    question = Question("specification", "c", "p", "o", side="right")
    assert uses(value, peer, record(requires=[value]), question=question)[value.id, LEFT] == {value.id}


def test_unnamed_steps_are_those_of_the_same_procedure_in_the_same_revision():
    named, unnamed = record("procedure_step"), record("procedure_step", UNPUBLISHED)
    others = [record("procedure_step", columns=c) for c in ({"procedure_key": "x"}, {"revision_id": uuid.uuid4()})]
    job = record("procedure", requires=[named])
    found = uses(named, unnamed, *others, record("procedure_step", scope.INERT), job, question=Question("procedure", "c", None, "o"))
    assert found[None, scope.ANYWHERE] == {job.id, unnamed.id} and found[named.id, scope.ANYWHERE] == {named.id}


def test_steps_and_warnings_have_no_peers():
    step, other = record("procedure_step"), record("procedure_step", columns={"procedure_key": "x"})
    job = record("procedure", requires=[step])
    assert uses(step, other, job, question=Question("procedure", "c", None, "o"))[step.id, scope.ANYWHERE] == {step.id}
