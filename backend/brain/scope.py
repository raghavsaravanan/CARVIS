"""Which records matter for a question (M2 B7d; docs/architecture/13-evidence-protocol.md section 3).

:func:`read` fetches them in the transaction of the answer, as ``carvis_app``. :func:`trace` then finds the **uses**: each is a
reason to look at records, with a position. What the records say about each other is evaluated in B7e.

- The columns find a record. Each record that is read is then compared with them: its content must pass the contract, have the
  digest of the row and of the latest decision, and say the same as the columns and as the rows of its requirements. One that
  does not is *unreadable*, and stays in every use from which its columns do not exclude it.
- A position or an attribute that nobody knows never excludes a record. It is *undetermined*.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Iterable
from uuid import UUID

from sqlalchemy import text

from brain.contracts import Evidence, EvidenceError, digest, parse
from brain.questions import POSITIONS, PROCEDURE, SPECIFICATION, Question, attribute_code

YES, MAYBE, NO = "applicable", "undetermined", "inapplicable"
# The class of a record (section 4) by the state of its latest decision.
INERT, UNPUBLISHED, AUTHORIZING, QUARANTINED, SUSPECT, REMOVED = (
    "inert", "unpublished", "authorizing", "quarantined", "suspect_conflict", "removed")
CLASSES = {"pending": INERT, "rejected": INERT, "verified": UNPUBLISHED, "published": AUTHORIZING, "quarantined": QUARANTINED}
MAX_RECORDS = 256  # in the uses of one question
MAX_ROWS = 2048    # read to find them
UNMAPPED, NOT_APPLICABLE = object(), object()
VARIANTS = ("trim", "engine", "transmission", "drivetrain", "wheel_size", "market", "production_plant")
_MONTH = re.compile(r"([0-9]{4})-([0-9]{2})(?:-[0-9]{2})?")
Position = tuple[str | None, ...]  # in the order of POSITIONS
ANYWHERE: Position = (None,) * len(POSITIONS)


class TooMany(Exception):
    """More records than one question may have: the reply asks to narrow it."""


@dataclass(frozen=True)
class Vehicle:
    """The conversation's confirmed snapshot in the Brain's terms."""
    year: int
    make: str
    model: str
    attributes: dict[str, Any]  # a key of the vocabulary, UNMAPPED or NOT_APPLICABLE; absent: not known
    month: tuple[date, date] | object | None = None  # the first and the last day of the production month

    @classmethod
    def of(cls, config: dict[str, Any]) -> Vehicle:
        attributes, month = {}, None
        for name, value in (config.get("attributes") or {}).items():
            state = value.get("state")
            if name == "production_date":
                found = _MONTH.fullmatch(str(value.get("value"))) if state == "known" else None
                if found and 1 <= int(found[2]) <= 12:
                    year, number = int(found[1]), int(found[2])
                    month = date(year, number, 1), date(year, number, calendar.monthrange(year, number)[1])
                elif state in ("known", "not_applicable"):
                    month = UNMAPPED if state == "known" else NOT_APPLICABLE
            elif state == "not_applicable":
                attributes[name] = NOT_APPLICABLE
            elif state == "known":
                attributes[name] = attribute_code(name, str(value["value"])) or UNMAPPED
        return cls(int(config["year"]), key(str(config["make"])), key(str(config["model"])), attributes, month)


@dataclass(frozen=True, eq=False)
class Record:
    """One row with its latest decision. ``evidence`` is absent if the record is unreadable."""
    id: UUID
    kind: str
    component: str | None
    operation: str | None
    property: str | None
    position: Position
    make: str
    model: str
    year_from: int
    year_to: int
    procedure_key: str | None
    revision_id: UUID
    document_id: UUID
    digest: str
    version: int
    cls: str
    evidence: Evidence | None
    requires: tuple[UUID, ...] = ()
    # Whether the rights of the record's document allow its words to be given out (``source_rights.allow_excerpt``). False
    # when the database does not say so, so that a record built or read without it is never spoken (brain/compile.py).
    excerpt: bool = False

    @property
    def subject(self) -> tuple[str | None, ...]:
        return self.kind, self.component, self.operation, self.property


@dataclass(frozen=True)
class Use:
    """``target``: the required record that it is for, or ``None`` for the question itself. ``members``: the records in it, each
    applicable or undetermined. ``missing``: the target is not there, removed, inert or inapplicable."""
    target: UUID | None
    position: Position
    members: dict[UUID, str]
    missing: bool = False


@dataclass(frozen=True)
class Scope:
    """``operations``: what the question can mean, if it names none. With exactly one, ``question`` has it; otherwise there are
    no uses."""
    question: Question
    vehicle: Vehicle
    records: dict[UUID, Record]
    uses: tuple[Use, ...]
    operations: tuple[str, ...]


def key(words: str) -> str:
    """A make or model as its vocabulary key: compared exactly after lowercasing and collapsing spaces and separators."""
    return re.sub(r"[\s_-]+", "_", words.strip().lower())


# --- Whether a record fits -------------------------------------------------------------------------------------------

def worst(values: Iterable[str]) -> str:
    found = set(values)
    return NO if NO in found else MAYBE if MAYBE in found else YES


def _limit(constraint: Any, known: Any) -> str:
    if constraint is None:
        return YES
    if known is None or known is UNMAPPED:
        return MAYBE
    return YES if known == constraint else NO


def place(record: Record, position: Position) -> str:
    return worst(_limit(mine, said) for mine, said in zip(record.position, position))


def fits(record: Record, vehicle: Vehicle) -> str:
    """By the vehicle alone. An unreadable record is excluded only by its columns."""
    if (record.make, record.model) != (vehicle.make, vehicle.model) or not record.year_from <= vehicle.year <= record.year_to:
        return NO
    if record.evidence is None:
        return YES
    limits = record.evidence.applicability
    found = [_limit(getattr(limits, name), vehicle.attributes.get(name)) for name in VARIANTS]
    start, end = limits.production_from or date.min, limits.production_to or date.max
    if limits.production_from or limits.production_to:
        if vehicle.month is NOT_APPLICABLE:
            found.append(NO)
        elif not isinstance(vehicle.month, tuple):
            found.append(MAYBE)
        else:
            first, last = vehicle.month
            found.append(NO if last < start or first > end else YES if start <= first and last <= end else MAYBE)
    return worst(found)


# --- The uses --------------------------------------------------------------------------------------------------------

def _merge(*positions: Position) -> Position:
    """Each axis by itself: the first position that names it."""
    return tuple(next((value for value in axis if value), None) for axis in zip(*positions))


def position_of(question: Question) -> Position:
    return tuple(getattr(question, name) for name in POSITIONS)


def operations(question: Question, vehicle: Vehicle, records: Iterable[Record]) -> tuple[str, ...]:
    """What a question without an operation can mean. Warnings do not count: their operation may be absent."""
    if question.operation:
        return (question.operation,)
    return tuple(sorted({r.operation for r in records if (r.kind, r.component, r.property) == (
        question.kind, question.component, question.property) and r.cls not in (INERT, REMOVED)
        and worst((place(r, position_of(question)), fits(r, vehicle))) != NO}))


def trace(question: Question, vehicle: Vehicle, records: dict[UUID, Record], allowed: tuple[str, ...] = (YES, MAYBE)) -> list[Use]:
    """Every use, from the question to whatever is required. ``allowed``: only needed records that fit this well open further
    uses; with ``(YES,)`` these are the uses in which everything is certain. ``question`` names its operation here."""
    found, seen = [], set()
    todo: list[tuple[UUID | None, Position]] = [(None, position_of(question))]
    while todo:
        target_id, position = todo.pop(0)
        if (target_id, position) in seen:
            continue
        seen.add((target_id, position))
        members: dict[UUID, str] = {}
        needed: list[Record] = []
        if target_id is None:
            missing = False
            for r in records.values():
                asked = r.component == question.component and (
                    (r.kind, r.operation, r.property) == (question.kind, question.operation, question.property)
                    or r.kind == "warning" and r.operation in (None, question.operation))
                if asked and r.cls != INERT and (fit := worst((place(r, position), fits(r, vehicle)))) != NO:
                    members[r.id] = fit
                    if r.cls == AUTHORIZING and fit in allowed:
                        needed.append(r)
        else:
            target = records.get(target_id)
            missing = target is None or target.cls in (INERT, REMOVED) or fits(target, vehicle) == NO
            for r in records.values() if target else ():
                peer = target.kind in (SPECIFICATION, PROCEDURE) and r.subject == target.subject
                if r.cls == INERT or not (r is target or peer):
                    continue
                # The target's own position comes first in this one (_merge), so it never excludes the target.
                if (fit := worst((place(r, position), fits(r, vehicle)))) != NO:
                    members[r.id] = fit
            if not missing and target.cls == AUTHORIZING and members[target.id] in allowed:
                needed.append(target)
        for p in needed:
            if p.kind == PROCEDURE:  # its steps that it does not name
                members |= {r.id: fit for r in records.values() if r.kind == "procedure_step" and r.cls != INERT
                            and (r.revision_id, r.procedure_key) == (p.revision_id, p.procedure_key) and r.id not in p.requires
                            and (fit := fits(r, vehicle)) != NO}
            todo += [(required, _merge(records[required].position if required in records else ANYWHERE, p.position, position))
                     for required in p.requires]
        found.append(Use(target_id, position, members, missing))
    return found


# --- Reading ---------------------------------------------------------------------------------------------------------

_COLUMNS = ("kind", "component", "operation", "property", "make", "model", "year_from", "year_to", "procedure_key", "revision_id")
_SELECT = f"""SELECT r.id, {", ".join(f"r.{name}" for name in (*_COLUMNS, *POSITIONS))}, r.digest, r.content, v.document_id,
       b.version, b.state, b.reason, b.digest AS decided,
       COALESCE((SELECT pg_catalog.bool_and(x.allow_excerpt) FROM carvis.source_rights AS x
                 WHERE x.document_id = v.document_id), false) AS excerpt,
       ARRAY(SELECT x.requires_id FROM carvis.evidence_dependencies AS x WHERE x.record_id = r.id ORDER BY x.ordinal) AS linked,
       ARRAY(SELECT x.role FROM carvis.evidence_dependencies AS x WHERE x.record_id = r.id ORDER BY x.ordinal) AS roles
  FROM carvis.evidence_records AS r JOIN carvis.document_revisions AS v ON v.id = r.revision_id
  LEFT JOIN LATERAL (SELECT d.version, d.state, d.reason, d.digest FROM carvis.brain_decisions AS d WHERE d.record_id = r.id
                     ORDER BY d.version DESC LIMIT 1) AS b ON true
 WHERE r.scope_id IN (SELECT carvis.brain_scope_ids(:workspace))"""
_HERE = " AND r.make = :make AND r.model = :model AND :year BETWEEN r.year_from AND r.year_to"
_QUESTION = _SELECT + _HERE + """ AND b.state IS NOT NULL AND b.state <> 'rejected' AND r.component = :component AND (r.kind = 'warning'
   OR (r.kind = :kind AND r.property IS NOT DISTINCT FROM :property AND r.operation = COALESCE(:operation, r.operation)))
 LIMIT :most"""
_BY_ID = _SELECT + " AND r.id = ANY(:ids)"
_PEERS = _SELECT + _HERE + """ AND b.state IS NOT NULL AND b.state <> 'rejected' AND r.kind = :kind AND r.component = :component
   AND r.operation = :operation AND r.property IS NOT DISTINCT FROM :property LIMIT :most"""
_STEPS = _SELECT + _HERE + """ AND b.state IS NOT NULL AND b.state <> 'rejected' AND r.kind = 'procedure_step'
   AND r.revision_id = :revision AND r.procedure_key = :procedure_key LIMIT :most"""


def _record(row: Any) -> Record:
    evidence: Evidence | None = None
    try:
        evidence = parse(row.content)
        subject, limits = evidence.subject, evidence.applicability
        said = {"kind": evidence.kind, "revision_id": evidence.source.revision_id,
                "procedure_key": getattr(evidence.body, "procedure_key", None),
                **{name: getattr(subject, name) for name in ("component", "operation", "property", *POSITIONS)},
                **{name: getattr(limits, name) for name in ("make", "model", "year_from", "year_to")}}
        if (digest(row.content) != row.digest or row.decided not in (None, row.digest)
                or any(getattr(row, name) != value for name, value in said.items())
                or [(r.evidence_id, r.role) for r in evidence.requires] != list(zip(row.linked, row.roles))):
            evidence = None
    except EvidenceError:
        pass
    state = row.state or "pending"
    return Record(
        id=row.id, **{name: getattr(row, name) for name in _COLUMNS}, position=tuple(getattr(row, name) for name in POSITIONS),
        document_id=row.document_id, digest=row.digest, version=row.version or 0, evidence=evidence, excerpt=row.excerpt is True,
        cls=CLASSES.get(state) or (SUSPECT if row.reason == "suspect_conflict" else REMOVED),
        requires=tuple(dict.fromkeys(r.evidence_id for r in evidence.requires)) if evidence else ())


async def read(session: Any, workspace: UUID, question: Question, vehicle: Vehicle) -> Scope:
    """In the caller's transaction, which has the context of the user. Raises :class:`TooMany`."""
    records: dict[UUID, Record] = {}
    common = {"workspace": workspace, "make": vehicle.make, "model": vehicle.model, "year": vehicle.year, "most": MAX_ROWS + 1}

    async def fetch(statement: str, **values: Any) -> list[Record]:
        names = set(re.findall(r"(?<!:):([a-z_]+)", statement))
        rows = await session.execute(text(statement), {k: v for k, v in {**common, **values}.items() if k in names})
        fresh = [_record(row) for row in rows if row.id not in records]
        records.update((r.id, r) for r in fresh)
        if len(records) > MAX_ROWS:
            raise TooMany
        return fresh

    new = await fetch(_QUESTION, kind=question.kind, component=question.component, property=question.property,
                      operation=question.operation)
    meant = operations(question, vehicle, records.values())
    if len(meant) != 1:
        return Scope(question, vehicle, records, (), meant)
    question = replace(question, operation=meant[0])
    looked: set[Any] = {(question.kind, question.component, question.operation, question.property)}
    while new:  # whatever an authorizing record may need, whether it fits here or not: trace decides that
        ids = {i for r in new if r.cls == AUTHORIZING for i in r.requires} - set(records)
        required = await fetch(_BY_ID, ids=list(ids)) if ids else []
        more = list(required)
        known = {i for r in records.values() if r.cls == AUTHORIZING for i in r.requires}
        for r in [r for r in records.values() if r.id in known and r.kind in (SPECIFICATION, PROCEDURE)]:
            if r.subject not in looked:
                looked.add(r.subject)
                more += await fetch(_PEERS, kind=r.kind, component=r.component, operation=r.operation, property=r.property)
        for r in [r for r in records.values() if r.kind == PROCEDURE and r.cls == AUTHORIZING]:
            if (r.revision_id, r.procedure_key) not in looked:
                looked.add((r.revision_id, r.procedure_key))
                more += await fetch(_STEPS, revision=r.revision_id, procedure_key=r.procedure_key)
        new = more
    uses = trace(question, vehicle, records)
    if len({i for use in uses for i in use.members if records[i].cls != REMOVED} | {use.target for use in uses if use.target}) > MAX_RECORDS:
        raise TooMany
    return Scope(question, vehicle, records, tuple(uses), meant)
