"""M2 B7e: whether a question is answered and in which words (``brain/evaluate.py``, ``brain/compile.py``), without a database.

The records are those of the synthetic manual ``brain/fixtures/sim-one.draft.json``, changed for each case of
``docs/architecture/13-evidence-protocol.md`` section 8.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import replace

import pytest

from brain import compile as words
from brain import scope as s
from brain.contracts import Evidence, read_quantity
from brain.evaluate import DETAILS, MAX_CITED, Verdict, evaluate
from brain.questions import Question, Unclear, understand
from brain.scope import AUTHORIZING, INERT, QUARANTINED, REMOVED, SUSPECT, UNPUBLISHED
from tests.test_b7b_entries import as_json, entry_of

CAR = {"year": 2021, "make": "SimMotors", "model": "Sim One", "attributes": {}}
NAME = "2021 SimMotors Sim One"
TORQUE = Question("specification", "wheel_fastener", "torque", "installation", axle="front")
JOB = Question("procedure", "wheel_fastener", None, "installation", axle="front")


class Shelf:
    """Records by name. ``add`` copies one with changes, by dotted paths of its content."""

    def __init__(self):
        entry = entry_of()
        self.document, self.records = entry.document.id, {}
        for record in as_json(entry)["records"]:
            content = json.loads(record["content"])
            name = {"procedure": "job", "warning": "stands", "procedure_step": f"step{content['body'].get('number')}"}.get(
                content["kind"], "height" if content["subject"].get("property") == "dimension" else content["subject"].get("axle"))
            self._put(name, uuid.UUID(record["id"]), content, AUTHORIZING, self.document)
        assert set(self.records) == {"front", "rear", "height", "job", "step1", "step2", "step3", "stands"}

    def _put(self, name, i, content, cls, document):
        e = Evidence.model_validate_json(json.dumps(content))
        a = e.applicability
        self.records[name] = s.Record(
            id=i, kind=e.kind, component=e.subject.component, operation=e.subject.operation, property=e.subject.property,
            position=tuple(getattr(e.subject, axis) for axis in s.POSITIONS), make=a.make, model=a.model, year_from=a.year_from,
            year_to=a.year_to, procedure_key=getattr(e.body, "procedure_key", None), revision_id=e.source.revision_id,
            document_id=document, digest="0" * 64, version=2, cls=cls, evidence=e, excerpt=True,
            requires=tuple(dict.fromkeys(r.evidence_id for r in e.requires)))

    def content(self, name) -> dict:
        return json.loads(self.records[name].evidence.model_dump_json(by_alias=True, exclude_none=True))

    def change(self, name, cls=None, copy=None, **paths):
        """Dotted paths are written with two underscores. ``copy``: a new record of this name, from another document."""
        old, content = self.records[name], self.content(name)
        document = old.document_id
        if copy:
            document = uuid.uuid4()
            content["source"]["revision_id"] = str(uuid.uuid4())
        for path, value in paths.items():
            *parents, last = path.split("__")
            node = content
            for key in parents:
                node = node[key]
            if value is None:
                node.pop(last, None)
            else:
                node[last] = value
        self._put(copy or name, uuid.uuid4() if copy else old.id, content, cls or old.cls, document)
        return self

    def value(self, name, raw, cls=None, copy=None, **paths):
        """The same record with another value, in prose instead of the table."""
        return self.change(name, cls, copy, body__raw_value=raw, body__quantity=read_quantity(raw).model_dump(),
                           source__excerpt=f"Wheel nut torque: {raw}", source__header=None, source__value_column=None,
                           source__table=None, source__row=None, **paths)

    def look(self, question=TORQUE, car=CAR) -> tuple[s.Scope, Verdict]:
        records, vehicle = {r.id: r for r in self.records.values()}, s.Vehicle.of(car)
        meant = s.operations(question, vehicle, records.values())
        uses = ()
        if len(meant) == 1:
            question = replace(question, operation=meant[0])
            uses = tuple(s.trace(question, vehicle, records))
        found = s.Scope(question, vehicle, records, uses, meant)
        return found, evaluate(found)

    def outcome(self, question=TORQUE, car=CAR) -> str:
        verdict = self.look(question, car)[1]
        return verdict.outcome + (f" {verdict.detail}" if verdict.detail else "")

    def answer(self, question=TORQUE, car=CAR, synthetic=True) -> str:
        found, verdict = self.look(question, car)
        assert verdict.outcome == "verified", verdict
        return words.answer(found, verdict, NAME, synthetic)


@pytest.fixture
def shelf():
    return Shelf()


def trim(**value) -> dict:
    return {**CAR, "attributes": {"trim": value}} if value else CAR


UNMAPPED = trim(state="known", value="Sportline")
NO_TRIM = trim(state="not_applicable")
SPORT = {"applicability__trim": "sim_sport"}


# --- The outcome -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("cls, alone, beside", [
    (AUTHORIZING, "verified", "conflict"), (UNPUBLISHED, "unsupported", "conflict"), (INERT, "unsupported", "verified"),
    (REMOVED, "unsupported", "verified"), (QUARANTINED, "unverified", "unverified"), (SUSPECT, "conflict", "conflict")])
def test_case_1_every_class(shelf, cls, alone, beside):
    """Of the record that answers, and of one that contradicts it."""
    shelf.change("front", cls)
    assert shelf.outcome() == alone
    shelf = Shelf().value("front", "150 N·m", cls, copy="other")
    assert shelf.outcome() == beside


def test_case_2_and_3_a_contradiction_that_may_not_apply():
    for cls, unknown, other in ((UNPUBLISHED, "clarification trim", "verified"), (SUSPECT, "conflict", "verified"),
                                (QUARANTINED, "unverified", "verified"), (AUTHORIZING, "clarification trim", "verified")):
        shelf = Shelf().value("front", "150 N·m", cls, copy="other", **SPORT)
        assert (shelf.outcome(), shelf.outcome(car=NO_TRIM)) == (unknown, other), cls
    shelf = Shelf().change("front", UNPUBLISHED, copy="same", **SPORT)
    assert shelf.outcome() == "verified"  # it says the same, so the trim does not matter


def test_case_3a_what_is_certain_needs_no_question():
    for car in (CAR, UNMAPPED):
        shelf = Shelf().value("front", "150 N·m", copy="other").value("front", "160 N·m", copy="sport", **SPORT)
        assert shelf.outcome(car=car) == "conflict"
        shelf = Shelf().change("step2", REMOVED).change("job", copy="sport", **SPORT)
        assert shelf.outcome(JOB, car) == "incomplete"


@pytest.mark.parametrize("name", ["step1", "step3", "stands", "front"])
def test_case_18_a_required_record_that_is_not_there(name):
    for cls in (INERT, UNPUBLISHED, REMOVED):
        assert Shelf().change(name, cls).outcome(JOB) == "incomplete", cls
    assert Shelf().change(name, applicability__model="other").outcome(JOB) == "incomplete"
    assert Shelf().change(name, **SPORT).outcome(JOB, NO_TRIM) == "incomplete"
    assert Shelf().change(name, **SPORT).outcome(JOB) == "clarification trim"
    assert Shelf().change(name, **SPORT).outcome(JOB, UNMAPPED) == "unsupported not_covered"


def test_case_18_the_steps():
    assert Shelf().change("job", body__step_count=4).outcome(JOB) == "incomplete"
    assert Shelf().change("step2", body__number=3).outcome(JOB) == "incomplete"
    assert Shelf().change("step2", body__number=4).outcome(JOB) == "incomplete"
    shelf = Shelf().change("step2", source__revision_id=str(uuid.uuid4()))
    assert shelf.outcome(JOB) == "conflict"  # two revisions of one document


def test_case_18a_a_step_that_the_procedure_does_not_name():
    for cls, outcome in ((AUTHORIZING, "conflict"), (UNPUBLISHED, "conflict"), (SUSPECT, "conflict"), (QUARANTINED, "unverified"),
                         (INERT, "verified"), (REMOVED, "verified")):
        shelf = Shelf()
        shelf._put("again", uuid.uuid4(), shelf.content("step2"), cls, shelf.document)
        assert shelf.outcome(JOB) == outcome, cls


def test_case_19_another_value_for_what_a_step_needs():
    for cls, outcome in ((AUTHORIZING, "conflict"), (UNPUBLISHED, "conflict"), (SUSPECT, "conflict"), (QUARANTINED, "unverified")):
        assert Shelf().value("front", "150 N·m", cls, copy="other").outcome(JOB) == outcome, cls


def test_case_20_to_24_the_question_back(shelf):
    unknown = replace(TORQUE, axle=None)
    assert shelf.outcome(unknown) == "clarification axle"
    assert shelf.outcome(replace(unknown, operation=None)) == "clarification axle"
    shelf.change("rear", copy="check", subject__operation="inspection")
    assert shelf.outcome(replace(unknown, operation=None)) == "clarification operation"
    assert shelf.outcome(replace(TORQUE, operation=None)) == "verified"
    assert shelf.outcome(Question("specification", "oil_filter", "torque")) == "unsupported"
    assert Shelf().value("front", "150 N·m", copy="other", **SPORT).outcome(car=UNMAPPED) == "unsupported not_covered"


def test_what_is_asked_first():
    """By saying it before by the app; what nobody can supply only if nothing else is left."""
    limits = {"applicability__trim": "sim_sport", "applicability__engine": "big", "applicability__production_from": "2021-03-10"}
    shelf = Shelf().change("front", subject__side="left", **limits)
    assert shelf.outcome() == "clarification side"
    left = replace(TORQUE, side="left")
    car = {**CAR, "attributes": {}}
    for name, value in (("trim", "x"), ("engine", "y")):
        assert shelf.outcome(left, car) == f"clarification {name}"
        car["attributes"][name] = {"state": "known", "value": value}
    assert shelf.outcome(left, car) == "clarification production_date"
    car["attributes"]["production_date"] = {"state": "known", "value": "2021-03"}
    assert shelf.outcome(left, car) == "unsupported not_covered"
    assert len(DETAILS) == len(set(DETAILS)) == 12


def test_case_26_warnings(shelf):
    assert "Support the car on stands" in shelf.answer()
    shelf.change("stands", subject__axle="rear")
    assert "Support the car on stands" not in shelf.answer()


def test_case_27_how_many_records():
    shelf = Shelf()
    for n in range(MAX_CITED - 2):  # beside the value and the warning
        shelf.change("front", copy=f"same{n}")
    assert len(shelf.look()[1].cited) == MAX_CITED and shelf.outcome() == "verified"
    shelf.change("front", copy="one more")
    assert shelf.outcome() == "clarification narrow"


def test_case_32_the_same_number_with_something_else():
    for change in ({"body__conditions": ["With dry threads"]}, {"body__warnings": ["Use new nuts"]}, {"body__notes": ["Cold"]}):
        assert Shelf().change("front", copy="other", **change).outcome() == "conflict"
    assert Shelf().value("front", "143 ft-lb", copy="other").outcome() == "conflict"
    assert Shelf().value("front", "143 N·m", copy="other").outcome() == "verified"


def test_an_unreadable_record():
    for cls, outcome in ((AUTHORIZING, "unverified"), (UNPUBLISHED, "unverified"), (SUSPECT, "unverified"), (REMOVED, "unsupported")):
        shelf = Shelf()
        shelf.records["front"] = replace(shelf.records["front"], cls=cls, evidence=None, requires=())
        assert shelf.outcome() == outcome, cls


# --- The words -------------------------------------------------------------------------------------------------------

def test_an_answer_names_the_car_and_its_subject(shelf):
    assert shelf.answer() == (
        "Simulated data. For the 2021 SimMotors Sim One, the front wheel fastener torque for installation is 143 newton meters. "
        "Warning: Support the car on stands before you remove a wheel. A car that only a jack holds can fall.")
    assert shelf.answer(synthetic=False).startswith("For the 2021 SimMotors Sim One, the front wheel fastener torque")


def test_a_procedure_is_whole_and_has_its_numbers(shelf):
    text = shelf.answer(JOB)
    parts = ["Simulated data.", NAME, "the front wheel fastener procedure for installation", "Warning: Support the car", "Install a front wheel.",
             "Tools: torque wrench.", "Step 1: Place", "Step 2: Turn", "Step 3: Lower", "to 143 newton meters with a torque wrench."]
    places = [text.index(part) for part in parts]
    assert places == sorted(places) and text.count("Support the car") == 1 and "{" not in text
    shelf.value("front", "150 N·m")
    assert "to 150 newton meters with" in shelf.answer(JOB)


def test_what_a_value_says_beside_itself_is_spoken_with_it(shelf):
    shelf.change("front", body__conditions=["With dry threads"], body__warnings=["Use new nuts"], body__notes=["Check again later."],
                 applicability__trim="sim_sport")
    shelf.change("stands", INERT).change("job", requires=shelf.content("job")["requires"][:3])
    car = {"trim": "sim_sport"}
    found = shelf.look()[0]
    sport = replace(found.vehicle, attributes=car)
    for question in (TORQUE, JOB):
        records = found.records
        scope = s.Scope(question, sport, records, tuple(s.trace(question, sport, records)), ("installation",))
        text = words.answer(scope, evaluate(scope), NAME, True)
        assert "With dry threads. Warning: Use new nuts. Check again later." in text and "trim sim sport" in text


def test_a_condition_of_a_requirement_is_spoken_before_it(shelf):
    requires = shelf.content("job")["requires"]
    requires[1]["when"] = "the wheel was off"
    requires[3]["when"] = "the car is lifted"
    shelf.change("job", requires=requires).change("stands", subject__operation="inspection")
    text = shelf.answer(JOB)
    assert "Step 2, only when the wheel was off: Turn" in text
    assert "The next point applies when the car is lifted. Warning: Support the car" in text
    requires[3].pop("when")
    shelf.change("job", copy=None, requires=requires)
    assert "applies when" not in shelf.answer(JOB)


def test_a_warning_for_one_case_and_for_every_case_is_spoken_for_every_case(shelf):
    """The procedure requires it under a condition, and the question's own warnings have none."""
    requires = shelf.content("job")["requires"]
    requires[3]["when"] = "the car is lifted"
    text = shelf.change("job", requires=requires).answer(JOB)
    assert text.count("Support the car") == 1 and "applies when" not in text


def test_everything_that_is_cited_is_spoken_or_nothing_is(shelf, monkeypatch):
    found, verdict = shelf.look()
    for cited in ((), (*verdict.cited, shelf.records["rear"].id), verdict.cited[:1]):
        with pytest.raises(words.Uncompiled):
            words.answer(found, Verdict("verified", cited=cited), NAME, True)
    for cls in (UNPUBLISHED, QUARANTINED):  # whatever the verdict says, the compiler speaks only published records
        records = {**found.records, verdict.cited[0]: replace(found.records[verdict.cited[0]], cls=cls)}
        with pytest.raises(words.Uncompiled):
            words.answer(replace(found, records=records), verdict, NAME, True)
    monkeypatch.setattr(words, "MAX_TEXT", 100)
    with pytest.raises(words.Uncompiled):  # never shortened
        words.answer(found, verdict, NAME, True)


# --- Source text and allow_excerpt -----------------------------------------------------------------------------------

QUESTIONS = {"front": TORQUE, "rear": replace(TORQUE, axle="rear"), "job": JOB}


class _Untouchable:
    def __getattr__(self, name):
        raise AssertionError(f"the compiler read source.{name}")


@pytest.mark.parametrize("name", list(QUESTIONS))
def test_a_source_without_the_right_to_excerpts_is_never_spoken(shelf, name):
    """Every record that an answer would speak (the value, its warning, the procedure and each step) must allow excerpts; one
    that does not makes the whole answer refused."""
    found, verdict = shelf.look(QUESTIONS[name])
    assert verdict.outcome == "verified" and len(verdict.cited) > 1 and words.answer(found, verdict, NAME, True)
    for i in verdict.cited:
        records = {**found.records, i: replace(found.records[i], excerpt=False)}
        with pytest.raises(words.Uncompiled):
            words.answer(replace(found, records=records), verdict, NAME, True)


def test_a_record_that_does_not_say_whether_excerpts_are_allowed_does_not_allow_them():
    assert s.Record.__dataclass_fields__["excerpt"].default is False


@pytest.mark.parametrize("name", list(QUESTIONS))
def test_the_source_block_of_a_record_never_reaches_an_answer(shelf, name):
    """Excerpt, header, section, table and fragments are never read by the compiler, so no fragment's text reaches an answer
    (the invariant behind allow_excerpt for fragments; a change that reads any of it fails here)."""
    found, verdict = shelf.look(QUESTIONS[name])
    text = words.answer(found, verdict, NAME, True)
    blind = {i: replace(r, evidence=r.evidence.model_copy(update={"source": _Untouchable()})) if r.evidence else r
             for i, r in found.records.items()}
    assert words.answer(replace(found, records=blind), verdict, NAME, True) == text


@pytest.mark.parametrize("raw, text", [
    ("20 - 25 N·m", "20 to 25 newton meters"), ("5.0 L", "5.0 liters"), ("5.3 US qt", "5.3 U.S. quarts"), ("12 ft-lb", "12 foot-pounds"),
    ("-0.5 mm", "minus 0.5 millimeters"), ("143 N·m (105 ft-lb)", "143 newton meters")])
def test_quantities(raw, text):
    assert words.quantity(read_quantity(raw)) == text


def test_other_forms_of_a_quantity():
    from brain.contracts import Limit, Sequence, Stage, Tolerance
    assert words.quantity(Limit(form="limit", bound="max", value="3", unit="mm")) == "at most 3 millimeters"
    assert words.quantity(Limit(form="limit", bound="min", value="3", unit="mm")) == "at least 3 millimeters"
    assert words.quantity(Tolerance(form="tolerance", lower="-0.2", upper="+0.1", unit="mm")) == \
        "plus 0.1 millimeters, minus 0.2 millimeters"
    assert words.quantity(Sequence(form="sequence", stages=(Stage(value="40", unit="N·m"), Stage(value="90", unit="degree")))) == \
        "40 newton meters, then 90 degrees"


def test_every_refusal_has_the_label_and_its_subject_and_no_value(shelf):
    for outcome, detail in [("clarification", d) for d in (*DETAILS, "operation", "narrow")] + [
            ("unsupported", None), ("unsupported", "not_covered"), ("incomplete", None), ("conflict", None), ("unverified", None)]:
        text = words.refusal(outcome, True, TORQUE, detail, ("inspection", "installation"))
        assert text.startswith("Simulated data. ") and "front wheel fastener torque" in text, text
        assert not any(c.isdigit() for c in text) and "verified" not in text
        assert words.refusal(outcome, False, TORQUE, detail, ("inspection", "installation")) == text.removeprefix("Simulated data. ")
    assert words.refusal("brain_unavailable", True).startswith("Simulated data. Technical answers are not available")
    for name in words.POSITIONS:
        assert words.ASKED[name] in words.refusal("clarification", True, TORQUE, name)


def test_every_question_back_has_the_label(shelf):
    for text in ("caliper torque", "the froobly lug nut torque", "what is the torque", "the oil filter", "honda lug torque",
                 "front and rear lug torque", "not the front lug torque", "lug nut specs and steps"):
        found = understand(text, CAR)
        assert isinstance(found, Unclear) and words.unclear(found, True).startswith("Simulated data. "), text
    offered = understand("the froobly thing, lug nut torque", CAR)
    assert words.unclear(offered, True).endswith("Do you mean the wheel fastener torque?")
