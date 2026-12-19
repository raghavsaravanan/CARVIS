"""``GET /v1/coverage``: what CARVIS can answer in the selected workspace (M4-2; contract: ``docs/architecture/05-api-v1.md``).

The selected workspace comes from the caller (``X-Workspace-Id``, validated against the caller's memberships, else the
personal workspace), never from a parameter. Only the workspace's own Brain scopes are read (``carvis.brain_scope_ids``,
which gives a synthetic workspace its own scope only and a real one its scope and the global scope), as ``carvis_app``
under its row-level security, in the route's one tenant transaction.

What is listed is the coverage manifest's ``covered`` and ``simulated`` subjects (:func:`brain.coverage.assess`, the same
rules as the operators' report): a published, readable record whose requirements are all published and readable and whose
source allows excerpts, with a complete procedure. Two rules are added here, both narrowing: only specifications and
procedures (the kinds a question asks for), and a subject is left out when it has more than one published record or any
record that is verified, quarantined or suspect (each can make the gate refuse or disagree). Pending, rejected, withdrawn
and erased records are never listed; an ended right withdraws every record of its document. Being listed is not a promise
that every question about it is answered: the gate decides per question. ``simulated`` is the scope's synthetic marker.

``carvis_app`` cannot read ``brain_ended_documents``; that is not needed, because the update that ends a right withdraws
every record of the document in the same statement and erases its content (0016, 0018), which :func:`brain.coverage.assess`
reads as withdrawn and erased. The five reads are READ COMMITTED statements; a change between them can only leave a
subject out (a record, link or document that one read misses is treated as missing), never add one.
"""
from __future__ import annotations

import json
import uuid
from collections import Counter
from typing import Literal

from fastapi import Depends, Request
from pydantic import BaseModel
from sqlalchemy import text

from api_v1.auth import Caller, current_caller, tenant
from api_v1.errors import ErrorEnvelope
from api_v1.routes import router
from api_v1.vehicles import _workspace, workspace_header
from brain.coverage import VARIANTS, _key, _state, assess

KINDS = ("specification", "procedure")
UNSETTLED = ("verified", "quarantined", "suspect")  # a record in one of these states can change what the gate says

_MINE = "IN (SELECT carvis.brain_scope_ids(:ws))"
SCOPES = f"SELECT s.id, s.kind, s.workspace_id, s.synthetic FROM carvis.brain_scopes AS s WHERE s.id {_MINE} ORDER BY s.kind, s.created_at, s.id"
DOCUMENTS = f"""SELECT d.id, d.scope_id, d.synthetic, d.title, d.doc_type, x.basis, x.allow_store, x.allow_excerpt,
       NULL::integer AS ended_update, NULL::timestamptz AS ended_at
  FROM carvis.source_documents AS d LEFT JOIN carvis.source_rights AS x ON x.document_id = d.id
 WHERE d.scope_id {_MINE} ORDER BY d.created_at, d.id"""
REVISIONS = f"""SELECT v.id, v.document_id, v.label, v.sha256 FROM carvis.document_revisions AS v
  JOIN carvis.source_documents AS d ON d.id = v.document_id WHERE d.scope_id {_MINE} ORDER BY v.created_at, v.id"""
RECORDS = f"""SELECT r.id, r.scope_id, r.kind, r.component, r.operation, r.property, r.axle, r.side, r.level, r.depth,
       r.make, r.model, r.year_from, r.year_to, r.procedure_key, r.revision_id, v.document_id, r.content, r.digest,
       b.state, b.reason, b.digest AS decided
  FROM carvis.evidence_records AS r JOIN carvis.document_revisions AS v ON v.id = r.revision_id
  LEFT JOIN LATERAL (SELECT x.state, x.reason, x.digest FROM carvis.brain_decisions AS x WHERE x.record_id = r.id
                     ORDER BY x.version DESC LIMIT 1) AS b ON true
 WHERE r.scope_id {_MINE} ORDER BY r.created_at, r.id"""
DEPENDENCIES = f"""SELECT x.record_id, x.requires_id, x.role FROM carvis.evidence_dependencies AS x
  JOIN carvis.evidence_records AS r ON r.id = x.record_id WHERE r.scope_id {_MINE} ORDER BY x.record_id, x.ordinal"""

_ERRORS = {401: {"model": ErrorEnvelope, "description": "Missing or unacceptable credentials"},
           404: {"model": ErrorEnvelope, "description": "X-Workspace-Id is not one of your workspaces"},
           422: {"model": ErrorEnvelope, "description": "Invalid X-Workspace-Id"},
           500: {"model": ErrorEnvelope, "description": "Unexpected error"},
           503: {"model": ErrorEnvelope, "description": "Temporarily unavailable (retryable)"}}


class CoveredVehicle(BaseModel):
    """Vocabulary keys. A variant that is null is not restricted by the source."""
    make: str
    model: str
    year_from: int
    year_to: int
    trim: str | None = None
    engine: str | None = None
    transmission: str | None = None
    drivetrain: str | None = None
    wheel_size: str | None = None
    market: str | None = None
    production_from: str | None = None
    production_to: str | None = None
    production_plant: str | None = None


class CoveredSubject(BaseModel):
    component: str
    operation: str | None = None
    property: str | None = None
    axle: str | None = None
    side: str | None = None
    level: str | None = None
    depth: str | None = None


class CoverageItem(BaseModel):
    vehicle: CoveredVehicle
    kind: Literal["specification", "procedure"]
    subject: CoveredSubject
    simulated: bool  # synthetic evidence of Stage S: "Simulated data", never coverage of a real vehicle


class Coverage(BaseModel):
    items: list[CoverageItem]


def covered(scopes, documents, revisions, records, links) -> list[CoverageItem]:
    """The listed subjects of these rows (all of the selected workspace's scopes)."""
    states: dict[tuple, Counter] = {}
    for r in records:
        states.setdefault((r.scope_id, _key(r)), Counter())[_state(r, set())] += 1
    synthetic = {s.id: s.synthetic for s in scopes}
    items = []
    for scope in assess(scopes, documents, revisions, records, links)["scopes"]:
        sid = uuid.UUID(scope["scope"])
        for entry in scope["simulated"] if scope["synthetic"] else scope["covered"]:
            counts = states[(sid, json.dumps([entry["vehicle"], entry["kind"], entry["subject"]], sort_keys=True))]
            if entry["kind"] not in KINDS or counts["published"] != 1 or any(counts[s] for s in UNSETTLED):
                continue
            items.append(CoverageItem(vehicle=CoveredVehicle(**{k: entry["vehicle"].get(k) for k in (
                "make", "model", "year_from", "year_to", *VARIANTS)}), kind=entry["kind"],
                subject=CoveredSubject(**entry["subject"]), simulated=synthetic[sid] is True))
    return items


@router.get("/coverage", response_model=Coverage, responses=_ERRORS, operation_id="get_coverage",
            dependencies=[Depends(workspace_header)], summary="What CARVIS can answer in the selected workspace",
            description="The vehicles and question subjects for which the selected workspace's own Brain holds servable "
                        "evidence. `simulated` items are synthetic (Stage S). An empty list is a valid answer. Being "
                        "listed is not a promise that every question is answered.")
async def get_coverage(request: Request, caller: Caller = Depends(current_caller)) -> Coverage:
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        rows = [(await session.execute(text(statement), {"ws": workspace})).all()
                for statement in (SCOPES, DOCUMENTS, REVISIONS, RECORDS, DEPENDENCIES)]
    return Coverage(items=covered(*rows))
