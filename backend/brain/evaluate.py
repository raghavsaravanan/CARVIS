"""Whether a question may be answered, and with which records (M2 B7e; docs/architecture/13-evidence-protocol.md section 4).

:func:`evaluate` has the stages S3 to S9 in their order; the first that applies ends it. It is pure: S0 is the pin
(``brain/answer.py``), S1 the question (``brain/questions.py``), and S2 the reader (``brain/scope.py``).
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import chain
from typing import Iterable
from uuid import UUID

from brain.questions import POSITIONS, PROCEDURE, SPECIFICATION
from brain.scope import (
    AUTHORIZING, MAYBE, NO, QUARANTINED, REMOVED, SUSPECT, UNMAPPED, UNPUBLISHED, VARIANTS, YES, Position, Record, Scope, Use,
    Vehicle, fits, trace,
)

VERIFIED, CLARIFICATION, UNSUPPORTED, INCOMPLETE, CONFLICT, UNVERIFIED = (
    "verified", "clarification", "unsupported", "incomplete", "conflict", "unverified")
MAX_CITED = 32  # what one turn can reference (B6a)
# What the user can supply, in the order in which it is asked for: by saying it, and by completing the vehicle in the app.
DETAILS = (*POSITIONS, *VARIANTS[:-1], "production_date", VARIANTS[-1])


@dataclass(frozen=True)
class Verdict:
    """``detail``: what is asked for (``operation``, ``narrow`` or one of DETAILS), or ``not_covered`` if the vehicle has a
    detail that nobody can supply. ``cited``: every record that is spoken, those of the question first."""
    outcome: str
    detail: str | None = None
    cited: tuple[UUID, ...] = ()


def evaluate(scope: Scope) -> Verdict:
    if len(scope.operations) != 1:
        return Verdict(CLARIFICATION, "operation") if scope.operations else Verdict(UNSUPPORTED)
    records, vehicle, uses = scope.records, scope.vehicle, scope.uses
    inside = [records[i] for use in uses for i in use.members if records[i].cls != REMOVED]
    if any(r.cls == QUARANTINED or r.evidence is None for r in inside):  # S3
        return Verdict(UNVERIFIED)
    if any(r.cls == SUSPECT for r in inside):  # S4
        return Verdict(CONFLICT)
    asked = [records[i] for i in uses[0].members if records[i].cls == AUTHORIZING]
    if not any(r.kind == scope.question.kind for r in asked):  # S5
        return Verdict(UNSUPPORTED)
    certain = trace(scope.question, vehicle, records, (YES,))
    if _conflict(_pools(certain, records)):  # S6
        return Verdict(CONFLICT)
    if any(_incomplete(use, records) for use in certain):  # S7
        return Verdict(INCOMPLETE)
    # S8: first the published records, and only if they are all certain the others that would contradict one.
    missing = [d for use in uses for i, fit in use.members.items() if fit == MAYBE and records[i].cls == AUTHORIZING
               for d in _missing(records[i], use, vehicle)]
    if not missing:
        pools = _pools(uses, records)
        for n, use in enumerate(uses):
            for i, fit in use.members.items():
                if fit == MAYBE and records[i].cls == UNPUBLISHED and _conflict(
                        [*pools[:n], [*pools[n], records[i]], *pools[n + 1:]]):
                    missing += _missing(records[i], use, vehicle)
    if missing:
        wanted = next((name for name in DETAILS if name in missing), None)
        return Verdict(CLARIFICATION, wanted) if wanted else Verdict(UNSUPPORTED, "not_covered")
    cited = tuple(dict.fromkeys([*(r.id for r in asked), *(use.target for use in uses if use.target is not None)]))
    return Verdict(CLARIFICATION, "narrow") if len(cited) > MAX_CITED else Verdict(VERIFIED, cited=cited)  # S9


def _pools(uses: Iterable[Use], records: dict[UUID, Record]) -> list[list[Record]]:
    """For each use the records that certainly fit and can contradict each other."""
    return [[records[i] for i, fit in use.members.items() if fit == YES and records[i].cls in (AUTHORIZING, UNPUBLISHED)]
            for use in uses]


def _conflict(pools: list[list[Record]]) -> bool:
    """Every contradiction needs at least one published record."""
    everything = list(chain.from_iterable(pools))
    revisions: dict[UUID, set[UUID]] = {}
    for r in everything:
        revisions.setdefault(r.document_id, set()).add(r.revision_id)
    return any(_disagree(a, b) for pool in pools for a in pool if a.cls == AUTHORIZING for b in pool if a is not b) or any(
        a.cls == AUTHORIZING and len(revisions[a.document_id]) > 1 for a in everything)


def _disagree(a: Record, b: Record) -> bool:
    """Two records in one use: another value, a second procedure, or a step that the procedure does not name."""
    if a.kind == PROCEDURE:
        return b.kind == PROCEDURE or (b.kind == "procedure_step" and b.id not in a.requires
                                       and (b.revision_id, b.procedure_key) == (a.revision_id, a.procedure_key))
    return a.kind == b.kind == SPECIFICATION and _says(a) != _says(b)


def _says(r: Record) -> tuple[object, ...]:
    body = r.evidence.body
    return body.quantity, body.conditions, body.warnings, body.notes


def _incomplete(use: Use, records: dict[UUID, Record]) -> bool:
    if use.target is not None and (use.missing or records[use.target].cls != AUTHORIZING):
        return True
    needed = [records[use.target]] if use.target is not None else [
        records[i] for i, fit in use.members.items() if fit == YES and records[i].cls == AUTHORIZING]
    for r in needed:
        if r.kind == PROCEDURE:
            steps = [records.get(entry.evidence_id) for entry in r.evidence.requires if entry.role == "step"]
            if sorted(s.evidence.body.number for s in steps if s and s.evidence and s.kind == "procedure_step") != list(
                    range(1, r.evidence.body.step_count + 1)):
                return True
    return False


def _missing(record: Record, use: Use, vehicle: Vehicle) -> list[str]:
    """Every detail that keeps this record undetermined in this use."""
    found = [name for name, mine, said in zip(POSITIONS, record.position, use.position) if mine and said is None]
    limits = record.evidence.applicability
    for name in VARIANTS:
        if getattr(limits, name) and (known := vehicle.attributes.get(name)) in (None, UNMAPPED):
            found.append(name if known is None else "not_covered")
    if (limits.production_from or limits.production_to) and not isinstance(vehicle.month, tuple) and vehicle.month is None:
        found.append("production_date")
    elif fits(record, vehicle) == MAYBE and (limits.production_from or limits.production_to):
        found.append("not_covered")  # the day of the month, or a date that is no date
    return found
