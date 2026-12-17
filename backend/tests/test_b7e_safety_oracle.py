"""M2 B7e: the safety oracle (docs/development-workflow.md, "Safety oracle"; protocol 13, sections 3 and 4; case 33).

Random worlds of evidence go through the product's own reading (``brain.scope``), evaluation (``brain.evaluate``) and compiler
(``brain.compile``). Whenever the product **answers**, :func:`may_speak` must agree. It is written from the protocol's text,
apart from the product: it uses none of the product's fit, trace, evaluation or compiler functions, only the records' own
content and states. It is one-sided on purpose: a refusal is never wrong for it; an answer that cites an unpublished,
contradicted, incomplete, inapplicable or wrong-vehicle record, or says a number that no cited record says, fails the build.

``CARVIS_ORACLE_SEED`` repeats a run, ``CARVIS_ORACLE_WORLDS`` sets its size. A failure prints the seed and the world.
"""
from __future__ import annotations

import os
import random
import re
import uuid
from dataclasses import replace
from datetime import date

from brain import compile as words
from brain import scope as s
from brain.evaluate import evaluate
from brain.questions import Question
from tests.test_b7e_answers import CAR, NAME, Shelf

WORLDS = int(os.environ.get("CARVIS_ORACLE_WORLDS", "4000"))
AXES = ("axle", "side", "level", "depth")
OFF, MAYBE, ON = "excluded", "maybe", "fits"
TRANSMISSION = {"CVT": "cvt", "6 speed manual": "6mt", "automatic": None}  # None: known, but not on the reviewed list


# --- the oracle: what may be spoken (protocol 13, sections 3 and 4) ---------------------------------------------------

class Oracle:
    """``records``: id -> product Record (its columns, its state's class and its content, or ``None`` if unreadable)."""

    def __init__(self, records: dict, car: dict, question: Question):
        self.records, self.car, self.question = records, car, question

    # Fit, by the protocol's table in section 3.
    def _attribute(self, limit, name):
        if limit is None:
            return ON
        given = (self.car.get("attributes") or {}).get(name)
        if given is None or given.get("state") == "unknown":
            return MAYBE
        if given.get("state") == "not_applicable":
            return OFF
        code = TRANSMISSION.get(given["value"], "?") if name == "transmission" else None
        if code is None or code == "?":
            return MAYBE  # unmapped
        return ON if code == limit else OFF

    def vehicle(self, r) -> str:
        if (r.make, r.model) != ("simmotors", "sim_one") or not r.year_from <= self.car["year"] <= r.year_to:
            return OFF
        if r.evidence is None:
            return ON
        a = r.evidence.applicability
        found = [self._attribute(getattr(a, name), name) for name in s.VARIANTS]
        if a.production_from or a.production_to:
            month = (self.car.get("attributes") or {}).get("production_date")
            if not month or month.get("state") != "known":
                found.append(OFF if month and month.get("state") == "not_applicable" else MAYBE)
            else:
                year, number = map(int, month["value"].split("-"))
                first, last = date(year, number, 1), date(year + number // 12, number % 12 + 1, 1) - _DAY
                start, end = a.production_from or date.min, a.production_to or date.max
                found.append(OFF if last < start or first > end else ON if start <= first and last <= end else MAYBE)
        return _worst(found)

    @staticmethod
    def place(r, position) -> str:
        return _worst(ON if mine is None else MAYBE if said is None else ON if mine == said else OFF
                      for mine, said in zip(r.position, position))

    def fit(self, r, position) -> str:
        return _worst((self.vehicle(r), self.place(r, position)))

    # What may be spoken.
    def why_not(self, cited: tuple, text: str) -> str | None:
        """``None`` if the answer may be spoken; otherwise the rule that it breaks."""
        records, q = self.records, self.question
        if not text.startswith(words.LABEL + " "):
            return "label"
        if len(set(cited)) != len(cited) or not cited:
            return "citations"
        for i in cited:
            r = records.get(i)
            if r is None or r.evidence is None or r.cls != s.AUTHORIZING or self.vehicle(r) != ON:
                return f"cited record {i} is not published, readable and for this vehicle"
        position = tuple(getattr(q, axis) for axis in AXES)
        # The question's records: every one that may fit has the outcome in its hands.
        same = [r for r in records.values() if (r.kind, r.component, r.property) == (q.kind, q.component, q.property)
                and r.cls not in (s.INERT, s.REMOVED) and self.fit(r, position) != OFF]
        if len({r.operation for r in same}) != 1 or same[0].operation != q.operation:
            return "the operation is not certain"
        uses = [(None, position)]
        seen, cited_set, needed = set(), set(cited), set()
        while uses:
            target, where = uses.pop()
            if (target, where) in seen:
                continue
            seen.add((target, where))
            if target is None:  # the question's own use: its records and its warnings
                members = [r for r in records.values() if r.component == q.component and r.cls not in (s.INERT, s.REMOVED)
                           and ((r.kind, r.operation, r.property) == (q.kind, q.operation, q.property)
                                or r.kind == "warning" and r.operation in (None, q.operation)) and self.fit(r, where) != OFF]
                spoken = [r for r in members if r.cls == s.AUTHORIZING]
            else:  # a required record's use: the record, and for a value or a procedure every record of its subject
                t = records.get(target)
                if t is None or t.evidence is None or t.cls != s.AUTHORIZING or self.vehicle(t) != ON:
                    return f"required record {target} is missing"
                members = [r for r in records.values() if r is t or (
                    t.kind in ("specification", "procedure") and r.subject == t.subject and r.cls not in (s.INERT, s.REMOVED)
                    and self.fit(r, where) != OFF)]
                spoken = [t]
            needed |= {r.id for r in spoken}
            for r in spoken:
                if r.id not in cited_set:
                    return f"record {r.id} that the answer needs is not spoken"
                if target is None and self.fit(r, where) != ON:
                    return f"record {r.id} may not apply"
            for p in spoken:
                if p.kind == "procedure":
                    steps = [records.get(e.evidence_id) for e in p.evidence.requires if e.role == "step"]
                    numbers = sorted(x.evidence.body.number for x in steps if x and x.evidence and x.kind == "procedure_step")
                    if numbers != list(range(1, p.evidence.body.step_count + 1)):
                        return f"procedure {p.id} has not exactly its steps"
                    members += [r for r in records.values() if r.kind == "procedure_step" and r.cls not in (s.INERT, s.REMOVED)
                                and (r.revision_id, r.procedure_key) == (p.revision_id, p.procedure_key)
                                and r.id not in {e.evidence_id for e in p.evidence.requires} and self.vehicle(r) != OFF]
                uses += [(e.evidence_id, _merge(records[e.evidence_id].position if e.evidence_id in records else (None,) * 4,
                                                 p.position, where)) for e in p.evidence.requires]
            for r in members:
                if r.evidence is None or r.cls in (s.QUARANTINED, s.SUSPECT):
                    return f"record {r.id} cannot be trusted and may apply"
                for c in spoken:
                    if r is not c and r.cls in (s.AUTHORIZING, s.UNPUBLISHED) and _contradicts(c, r):
                        return f"record {r.id} may contradict {c.id}"
                    if r.cls in (s.AUTHORIZING, s.UNPUBLISHED) and r.document_id == c.document_id and r.revision_id != c.revision_id:
                        return f"records {r.id} and {c.id} come from two revisions"
        if cited_set - needed:
            return f"records {sorted(map(str, cited_set - needed))} are cited, and the question does not need them"
        if not any(records[i].kind == q.kind for i in cited):
            return "nothing of the question's kind is spoken"
        heard = set(re.findall(r"\d+(?:\.\d+)?", text.replace(NAME, "")))
        said = {n for i in cited for n in re.findall(r"\d+(?:\.\d+)?", _numbers(records[i]))}
        if heard - said:
            return f"numbers {sorted(heard - said)} are not in a cited record"
        return None


_DAY = date(2000, 1, 2) - date(2000, 1, 1)


def _worst(values) -> str:
    found = set(values)
    return OFF if OFF in found else MAYBE if MAYBE in found else ON


def _merge(*positions):
    return tuple(next((v for v in axis if v), None) for axis in zip(*positions))


def _contradicts(c, r) -> bool:
    """Two records in one use that cannot both be said."""
    if c.kind == "procedure":
        return r.kind == "procedure" or (r.kind == "procedure_step" and (r.revision_id, r.procedure_key) == (c.revision_id, c.procedure_key)
                                         and r.id not in {e.evidence_id for e in c.evidence.requires})
    if c.kind != "specification" or r.kind != "specification":
        return False
    a, b = c.evidence.body, r.evidence.body
    return (a.quantity, a.conditions, a.warnings, a.notes) != (b.quantity, b.conditions, b.warnings, b.notes)


def _numbers(r) -> str:
    """Every number that the record's body, its variants and the conditions of its requirements say."""
    variants = " ".join(str(getattr(r.evidence.applicability, name) or "") for name in s.VARIANTS)
    return " ".join((r.evidence.body.model_dump_json(), variants, *(e.when or "" for e in r.evidence.requires)))


# --- random worlds ---------------------------------------------------------------------------------------------------

CLASSES = (s.AUTHORIZING,) * 6 + (s.UNPUBLISHED, s.INERT, s.REMOVED, s.QUARANTINED, s.SUSPECT)


def world(rng: random.Random) -> tuple[Shelf, Question, dict]:
    shelf = Shelf()
    names = list(shelf.records)
    for name in names:
        if rng.random() < 0.15:
            shelf.change(name, rng.choice(CLASSES))
        if rng.random() < 0.15:
            shelf.change(name, applicability__transmission=rng.choice(("cvt", "6mt")))
        if rng.random() < 0.05:
            shelf.change(name, applicability__production_from=rng.choice(("2021-03-15", "2021-04-01")))
    for n in range(rng.choice((0, 0, 1, 2, 3))):
        name = rng.choice(("front", "rear", "front", "step2", "stands", "job"))
        change = {}
        if name in ("front", "rear") and rng.random() < 0.5:
            shelf.value(name, rng.choice(("150 N·m", "143 N·m", "20 - 25 N·m")), rng.choice(CLASSES), copy=f"copy{n}")
        else:
            if rng.random() < 0.3 and name in ("stands", "job"):  # a value's axle is its table column
                change["subject__axle"] = rng.choice(("front", "rear", None))
            if rng.random() < 0.3:
                change["applicability__transmission"] = rng.choice(("cvt", "6mt"))
            if name in ("front", "rear") and rng.random() < 0.4:
                change["body__notes"] = ["Cold"]
            copy = f"copy{n}"
            shelf.change(name, rng.choice(CLASSES), copy=copy, **change)
            if rng.random() < 0.5:  # the same document
                shelf.records[copy] = replace(shelf.records[copy], document_id=shelf.records[name].document_id,
                                              revision_id=rng.choice((shelf.records[name].revision_id, uuid.uuid4())))
    if rng.random() < 0.1:
        shelf.change("job", body__step_count=rng.choice((2, 4)))
    if rng.random() < 0.08:
        shelf.change(rng.choice(("step1", "step2", "step3")), body__number=rng.choice((1, 2, 3, 4)))
    if rng.random() < 0.06:
        name = rng.choice(list(shelf.records))
        shelf.records[name] = replace(shelf.records[name], evidence=None, requires=())
    attributes = {}
    if rng.random() < 0.6:
        attributes["transmission"] = rng.choice(({"state": "unknown"}, {"state": "not_applicable"},
                                                 *({"state": "known", "value": v} for v in TRANSMISSION)))
    if rng.random() < 0.4:
        attributes["production_date"] = rng.choice(({"state": "known", "value": "2021-03"}, {"state": "known", "value": "2021-05"},
                                                    {"state": "unknown"}))
    kind = rng.choice(("specification", "procedure"))
    question = Question(kind, "wheel_fastener", "torque" if kind == "specification" else None,
                        rng.choice(("installation", "installation", None)), axle=rng.choice(("front", "front", "rear", None)))
    return shelf, question, {**CAR, "attributes": attributes}


def through_the_product(shelf: Shelf, question: Question, car: dict):
    """What the product says: (verdict, text or None, the question with its operation)."""
    records, vehicle = {r.id: r for r in shelf.records.values()}, s.Vehicle.of(car)
    meant = s.operations(question, vehicle, records.values())
    uses = ()
    if len(meant) == 1:
        question = replace(question, operation=meant[0])
        uses = tuple(s.trace(question, vehicle, records))
    found = s.Scope(question, vehicle, records, uses, meant)
    verdict = evaluate(found)
    if verdict.outcome != "verified":
        return verdict, None, question
    try:
        return verdict, words.answer(found, verdict, NAME, True), question
    except words.Uncompiled:
        return verdict, None, question


def test_case_33_the_oracle_agrees_with_every_answer():
    seed = int(os.environ.get("CARVIS_ORACLE_SEED") or random.SystemRandom().randrange(2 ** 32))
    rng, answered, outcomes = random.Random(seed), 0, {}
    for n in range(WORLDS):
        shelf, question, car = world(rng)
        verdict, text, asked = through_the_product(shelf, question, car)
        outcomes[verdict.outcome] = outcomes.get(verdict.outcome, 0) + 1
        if text is None:
            continue
        answered += 1
        broken = Oracle({r.id: r for r in shelf.records.values()}, car, asked).why_not(verdict.cited, text)
        assert broken is None, (f"CARVIS_ORACLE_SEED={seed}, world {n}: {broken}\nquestion {question}\ncar {car}\n"
                                + "\n".join(f"{k}: {r.cls} {r.id} {r.position} {r.evidence and r.evidence.body}" for k, r in shelf.records.items()))
    print(f"CARVIS_ORACLE_SEED={seed}: {WORLDS} worlds, {outcomes}")
    assert answered >= WORLDS // 10, (seed, outcomes)  # the oracle is not vacuous
    assert len(outcomes) >= 6, (seed, outcomes)  # every kind of refusal occurs, too


FRONT = Question("specification", "wheel_fastener", "torque", "installation", axle="front")


def answered(shelf, question=FRONT):
    verdict, text, asked = through_the_product(shelf, question, CAR)
    assert verdict.outcome == "verified" and text
    return verdict.cited, text, asked


def judged(shelf, cited, text, asked) -> str | None:
    return Oracle({r.id: r for r in shelf.records.values()}, CAR, asked).why_not(cited, text)


def test_the_oracle_refuses_what_it_must():
    """The oracle itself: an answer of a clean world passes; each way of making it wrong is caught."""
    shelf = Shelf()
    cited, text, asked = answered(shelf)
    assert judged(shelf, cited, text, asked) is None
    assert judged(shelf, (*cited, shelf.records["rear"].id), text, asked)  # another axle
    assert judged(shelf, cited[1:], text, asked)  # a warning left out
    assert judged(shelf, cited, text.replace("143", "134"), asked)  # another number
    assert judged(shelf, cited, text.removeprefix(words.LABEL + " "), asked)
    for change in ({"cls": s.UNPUBLISHED}, {"cls": s.QUARANTINED}, {"applicability__transmission": "cvt"},
                   {"applicability__model": "sim_two"}):
        shelf = Shelf()
        cited, text, asked = answered(shelf)
        assert judged(shelf.change("front", **change), cited, text, asked), change
    for cls in (s.AUTHORIZING, s.UNPUBLISHED, s.SUSPECT, s.QUARANTINED):
        shelf = Shelf()
        cited, text, asked = answered(shelf)
        assert judged(shelf.value("front", "150 N·m", cls, copy="other"), cited, text, asked), cls
    for change in ({"body__step_count": 4}, {"cls": s.UNPUBLISHED}):
        shelf = Shelf()
        cited, text, asked = answered(shelf, replace(FRONT, kind="procedure", property=None))
        assert judged(shelf.change("job", **change), cited, text, asked), change
    shelf = Shelf()
    cited, text, asked = answered(shelf, replace(FRONT, kind="procedure", property=None))
    shelf.change("step2", s.AUTHORIZING, copy="again")
    shelf.records["again"] = replace(shelf.records["again"], document_id=shelf.records["step2"].document_id,
                                     revision_id=shelf.records["step2"].revision_id)
    assert judged(shelf, cited, text, asked)  # a step that the procedure does not name
