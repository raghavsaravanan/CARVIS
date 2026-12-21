"""The text of an answer or a refusal (M2 B7e; docs/architecture/13-evidence-protocol.md section 4, 07 "Outcomes and response
compiler").

One deterministic text, from which both speech and display come. It says nothing that is not in a cited record, the question
or a fixed sentence below, and it is never shortened: a text that is too long is a refusal. Every technical answer names the
vehicle and its subject. In a synthetic workspace every text, refusals too, begins with "Simulated data".

**Source text and ``allow_excerpt``.** A record's body holds its source's words (a specification's conditions, warnings and
notes; the prose of a procedure, a step or a warning), and an answer speaks them. So an answer is compiled only if the rights of
every record that it cites allow excerpts (``Record.excerpt``, read with the record; what is spoken is exactly what is
cited, which is checked below); otherwise it is :class:`Uncompiled`, which is refused as ``unverified``. ``source``
(excerpt, header, section, table, fragments) is never read here: a fragment's text reaches no answer. The same text is the turn's, so the history, the export and the webhook's reply carry nothing else. Any
future path that gives out a source's words must check ``allow_excerpt`` the same way (docs/architecture/07-brain.md).
"""
from __future__ import annotations

from typing import Any, NamedTuple
from uuid import UUID

from brain.contracts import PLACEHOLDER
from brain.evaluate import CLARIFICATION, CONFLICT, INCOMPLETE, UNSUPPORTED, UNVERIFIED, VERIFIED, Verdict
from brain.questions import OPERATIONS, POSITIONS, PROCEDURE, SPECIFICATION, Question, Unclear
from brain.scope import AUTHORIZING, VARIANTS, Record, Scope

LABEL = "Simulated data."
UNAVAILABLE = "brain_unavailable"
MAX_TEXT = 8000  # what a turn can store
UNITS = {"L": "liters", "US qt": "U.S. quarts", "Imp qt": "imperial quarts", "N·m": "newton meters", "ft-lb": "foot-pounds",
         "in-lb": "inch-pounds", "mm": "millimeters", "degree": "degrees"}
ASKED = {"axle": "Is it the front or the rear?", "side": "Is it the left or the right side?",
         "level": "Is it the upper or the lower one?", "depth": "Is it the inner or the outer one?",
         "narrow": "Too many records match. Ask about one part and one job.",
         "component": "Which part do you mean?", "property": "What do you need: the torque, the capacity, a dimension, a "
         "tolerance, or the procedure?", "kind": "Do you want the value or the procedure?"}


# Segment metadata (ADR-0013 §4, 07 "Additive compiler output"; VC-3). The text is split at the compiler's own sentence
# boundaries, one segment per line it says, and each segment is marked with what it carries. The metadata changes no text:
# the segments joined by single spaces are exactly the text. Voice resumes only at a segment start and never lets a warning
# go unheard silently.
STATEMENT, CONDITION, WARNING, CAUTION = "statement", "condition", "warning", "caution"
SEGMENT_KINDS = (STATEMENT, CONDITION, WARNING, CAUTION)


class Segment(NamedTuple):
    text: str
    kind: str


class Compiled(NamedTuple):
    """A compiled text and its segments; ``" ".join(s.text for s in segments) == text``."""
    text: str
    segments: tuple[Segment, ...]


def _warning(text: str) -> str:
    """A source's own "CAUTION" is a caution; any other warning line is a warning."""
    return CAUTION if text.lstrip(" *").upper().startswith("CAUTION") else WARNING


class Uncompiled(Exception):
    """The cited records and the spoken ones are not the same, or the text is too long."""


def _signed(number: str) -> str:
    """A sign is a word, so that speech cannot drop it."""
    return {"-": "minus ", "+": "plus "}.get(number[0], "") + number.lstrip("+-")


def quantity(value: Any) -> str:
    """The numbers as the record has them."""
    if value.form == "sequence":
        return ", then ".join(f"{_signed(stage.value)} {UNITS[stage.unit]}" for stage in value.stages)
    unit = UNITS[value.unit]
    if value.form == "range":
        return f"{_signed(value.min)} to {_signed(value.max)} {unit}"
    if value.form == "limit":
        return f"{'at least' if value.bound == 'min' else 'at most'} {_signed(value.value)} {unit}"
    if value.form == "tolerance":
        return f"{_signed(value.upper)} {unit}, {_signed(value.lower)} {unit}"
    return f"{_signed(value.value)} {unit}"


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


class _Text:
    """Speaks records and remembers which."""

    def __init__(self, records: dict[UUID, Record]):
        self.records, self.lines, self.kinds = records, [], []
        self.spoken: dict[UUID, str | None] = {}  # under which condition; None: for every case

    def say(self, *texts: str, kind: str = STATEMENT) -> None:
        self.lines += [_sentence(text) for text in texts]
        self.kinds += [kind] * len(texts)

    def warn(self, *texts: str) -> None:
        """Each ``Warning: …`` line, marked as a warning or a caution."""
        for text in texts:
            self.say(f"Warning: {text}", kind=_warning(text))

    def prose(self, record: Record, text: str) -> str:
        """With each placeholder's value, and with what that value's record says beside it."""
        requires = record.evidence.requires

        def value(match: Any) -> str:
            return quantity(self.records[requires[int(match[1]) - 1].evidence_id].evidence.body.quantity)
        return PLACEHOLDER.sub(value, text)

    def qualifications(self, record: Record) -> None:
        body = record.evidence.body
        self.say(*body.conditions, kind=CONDITION)
        self.warn(*body.warnings)
        self.say(*body.notes)

    def required(self, record: Record, *roles: str, named: tuple[int, ...] = ()) -> None:
        """What the record requires in these roles. ``named``: the values that its text has already given."""
        for number, entry in enumerate(record.evidence.requires, 1):
            if entry.role in roles:
                needed = self.records[entry.evidence_id]
                when = self.prose(record, entry.when) if entry.when else None
                if number in named:
                    self.spoken.setdefault(needed.id, when)
                    self.qualifications(needed)
                else:
                    self.record(needed, when)

    def record(self, record: Record, when: str | None = None) -> None:
        if record.id in self.spoken and self.spoken[record.id] in (None, when):
            return
        self.spoken[record.id] = when
        if when:
            self.say(f"The next point applies when {when}", kind=CONDITION)
        body = record.evidence.body
        if record.kind == SPECIFICATION:
            self.say(f"{_capital(_subject(record).spoken())} is {quantity(body.quantity)}")
            self.qualifications(record)
        elif record.kind == PROCEDURE:
            self.say(self.prose(record, body.title))
            self.say(*(self.prose(record, text) for text in body.conditions), kind=CONDITION)
            self.warn(*(self.prose(record, text) for text in body.warnings))
            if body.tools:
                self.say("Tools: " + ", ".join(tool.replace("_", " ") for tool in body.tools))
            self.required(record, "warning", "prerequisite", "value")
            steps = [(self.records[entry.evidence_id], entry.when) for entry in record.evidence.requires if entry.role == "step"]
            for step, when in sorted(steps, key=lambda pair: pair[0].evidence.body.number):
                self.step(record, step, when)
        elif record.kind == "warning":
            named = _named(body.text)
            self.warn(self.prose(record, body.text))
            self.required(record, "value", named=named)

    def step(self, procedure: Record, step: Record, when: str | None) -> None:
        self.spoken[step.id] = when
        body = step.evidence.body
        condition = f", only when {self.prose(procedure, when)}" if when else ""
        self.required(step, "warning")
        self.say(f"Step {body.number}{condition}: {self.prose(step, body.text)}", kind=CONDITION if when else STATEMENT)
        self.warn(*(self.prose(step, text) for text in body.warnings))
        self.required(step, "value", named=_named(body.text, *body.warnings))


def _named(*texts: str) -> tuple[int, ...]:
    return tuple(int(number) for text in texts for number in PLACEHOLDER.findall(text))


def _subject(record: Record) -> Question:
    return Question(record.kind, record.component, record.property, record.operation, *record.position)


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _limits(records: list[Record]) -> str:
    """The variant that the records are for, if they name one."""
    found = {name: key for r in records for name in VARIANTS if (key := getattr(r.evidence.applicability, name))}
    return "".join(f", {name.replace('_', ' ')} {key.replace('_', ' ')}" for name, key in found.items())


def answer(scope: Scope, verdict: Verdict, car: str, synthetic: bool) -> str:
    """``car``: the confirmed year, make and model as the user knows them."""
    return compiled_answer(scope, verdict, car, synthetic).text


def compiled_answer(scope: Scope, verdict: Verdict, car: str, synthetic: bool) -> Compiled:
    """:func:`answer`'s text with its segments."""
    cited = [scope.records[i] for i in verdict.cited]
    if not cited or any(r.cls != AUTHORIZING or r.evidence is None or not r.excerpt for r in cited):
        raise Uncompiled
    own = [r for i in scope.uses[0].members if (r := scope.records[i]).cls == AUTHORIZING]  # not from the verdict: it is checked below
    warnings, main = [r for r in own if r.kind == "warning"], [r for r in own if r.kind != "warning"]
    text = _Text(scope.records)
    subject = scope.question.spoken()
    intro = f"For the {car}{_limits(cited)}"
    if scope.question.kind == SPECIFICATION:
        text.say(f"{intro}, {subject} is {quantity(main[0].evidence.body.quantity)}")
        for record in main:  # the others say the same: evaluate has compared them
            text.spoken[record.id] = None
        text.qualifications(main[0])
        for record in warnings:
            text.record(record)
    else:
        text.say(f"{intro}, {subject}")
        for record in (*warnings, *main):
            text.record(record)
    if set(text.spoken) != set(verdict.cited):
        raise Uncompiled
    return _finish(text.lines, synthetic, text.kinds)


def _finish(lines: list[str], synthetic: bool, kinds: list[str] | None = None) -> Compiled:
    kinds = [STATEMENT] * len(lines) if kinds is None else kinds
    segments = tuple(Segment(line, kind) for line, kind in zip([LABEL, *lines] if synthetic else lines,
                                                                [STATEMENT, *kinds] if synthetic else kinds))
    text = " ".join(segment.text for segment in segments)
    if len(text) > MAX_TEXT:
        raise Uncompiled
    return Compiled(text, segments)


def refusal(outcome: str, synthetic: bool, question: Question | None = None, detail: str | None = None,
            choices: tuple[str, ...] = ()) -> str:
    """``choices``: the operations that the question can mean."""
    return compiled_refusal(outcome, synthetic, question, detail, choices).text


def compiled_refusal(outcome: str, synthetic: bool, question: Question | None = None, detail: str | None = None,
                     choices: tuple[str, ...] = ()) -> Compiled:
    """:func:`refusal`'s text with its segments."""
    about = question.spoken() if question else "that"
    if outcome == CLARIFICATION and detail == "operation" and choices:
        names = [OPERATIONS.get(name, name.replace("_", " ")) for name in choices]
        line = f"I have {about} for more than one job. Is it {', '.join(names[:-1])} or {names[-1]}?"
    elif outcome == CLARIFICATION:
        line = (f"About {about}: " if question else "") + (ASKED.get(detail) or (
            f"I need this car's {detail.replace('_', ' ')}. Please complete the vehicle in the app."))
    elif outcome == UNSUPPORTED:
        line = f"I have no approved information on {about} for this car." + (
            " A detail of this vehicle is not covered yet." if detail == "not_covered" else "")
    else:
        line = {INCOMPLETE: f"My information on {about} is incomplete, so I will not give a part of it.",
                CONFLICT: f"My sources contradict each other on {about}. Please check the service manual.",
                UNVERIFIED: f"I cannot confirm my information on {about} right now. Please check the service manual.",
                UNAVAILABLE: "Technical answers are not available right now. Please check the service manual."}[outcome]
    return _finish([line], synthetic)


def unclear(found: Unclear, synthetic: bool) -> str:
    """What the user is asked back when the question is not understood. The word itself is the user's own."""
    return compiled_unclear(found, synthetic).text


def compiled_unclear(found: Unclear, synthetic: bool) -> Compiled:
    """:func:`unclear`'s text with its segments."""
    line = {"word": f'I did not understand "{found.what}".', "not_covered": f'I have nothing about "{found.what}".',
            "not": "I am not sure what you do not mean.", "vehicle": f'"{found.what}" does not fit the car in this conversation. '
            "Please check the vehicle in the app.", "missing": ASKED.get(found.what, "Which part do you mean?"),
            "several": "I can answer one question at a time."}[found.reason]
    if found.offer:
        line += f" Do you mean {found.offer.spoken()}?"
    elif found.reason in ("word", "not", "several"):
        line += " Please ask again with only the part and what you need."
    return _finish([line], synthetic)
