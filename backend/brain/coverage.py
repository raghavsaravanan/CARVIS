"""The coverage manifest and audit report: what the Brain holds, per scope (M2 B7e; docs/architecture/07-brain.md "Coverage").

Usage (from ``backend/``, with ``CARVIS_OPERATOR_DATABASE_URL``, the login of a reviewer or a publisher, as for
``python -m brain.updates review``; ``CARVIS_ENV`` unset means production, which requires verified TLS)::

    python -m brain.coverage            the report as text
    python -m brain.coverage --json     the same as one JSON object (``carvis-coverage/1``)

Internal and operator-only. (``GET /v1/coverage`` applies :func:`assess` to one workspace's scopes as ``carvis_app`` and
shows only subjects: ``api_v1/coverage.py``.) It reads in one ``REPEATABLE READ READ ONLY`` transaction, so
everything in it is of one moment, and it changes nothing. It runs under the operators' roles and their row-level security
(``carvis_reviewer`` and ``carvis_publisher`` read every knowledge row); a login with neither is refused by the database.

For each scope:

- **covered**: the published records that can be served, by vehicle (make, model, years and the variants of their
  applicability), kind and subject. A step is part of its procedure, and a procedure with a missing step is a gap, not
  coverage. Being listed is not a promise that every question about it is answered: the gate decides per question.
- **counts** of records by the state of their latest decision: pending, verified, rejected, published, quarantined, suspect (a
  withdrawal for ``suspect_conflict``), withdrawn, erased (the right to their document has ended). Each record is in one.
- **sources**: each document with its rights basis, whether it allows storing and excerpts, its revisions, and the end of
  its right (the update that ended it) or ``in force``. Never the rights' ``reference``, which can name a contract or a
  person, and never a source's text.
- **gaps**, where they are defined: a subject with records that are not published and none that is (``not_published``); a
  procedure whose steps are not exactly 1 to ``step_count``, or (published) has a step that is not (``procedure_steps``); a
  record that no reader can serve because its content does not pass the contract (``unreadable``); a published record
  that cannot be spoken because it, or something that it requires directly or not (step, value, prerequisite, warning), is
  not published, not readable, or of a source whose rights do not allow excerpts (``not_servable``). Only a published
  record with none of these counts as covered.

**Stage S.** A synthetic scope is reported as "simulated — not coverage": its subjects are listed under ``simulated``, never
under ``covered``, and never counted in ``covered_subjects`` (roadmap M3; decision D-20).

Exit status: 0 done, 1 refused by the database, 2 usage or configuration error.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from typing import Any

from brain.contracts import EvidenceError, digest, parse
from brain.entries import Refused, UsageError
from brain.updates import ERASED, _database

SCHEMA = "carvis-coverage/1"
SIMULATED = "simulated — not coverage"
REAL = "real"
STATES = ("pending", "verified", "rejected", "published", "quarantined", "suspect", "withdrawn", "erased")
VARIANTS = ("trim", "engine", "transmission", "drivetrain", "wheel_size", "market", "production_from", "production_to",
            "production_plant")
POSITIONS = ("axle", "side", "level", "depth")
WAITING = ("pending", "verified", "quarantined", "suspect")  # not published, and not set aside

NEWEST = "SELECT number, kind, head FROM carvis.brain_updates ORDER BY number DESC LIMIT 1"
SCOPES = "SELECT id, kind, workspace_id, synthetic FROM carvis.brain_scopes ORDER BY kind, created_at, id"
DOCUMENTS = """SELECT d.id, d.scope_id, d.synthetic, d.title, d.doc_type, x.basis, x.allow_store, x.allow_excerpt,
       e.update_number AS ended_update, u.created_at AS ended_at
  FROM carvis.source_documents AS d
  LEFT JOIN LATERAL (SELECT r.basis, r.allow_store, r.allow_excerpt FROM carvis.source_rights AS r
                     WHERE r.document_id = d.id ORDER BY r.ordinal DESC LIMIT 1) AS x ON true
  LEFT JOIN carvis.brain_ended_documents AS e ON e.document_id = d.id
  LEFT JOIN carvis.brain_updates AS u ON u.number = e.update_number
 ORDER BY d.created_at, d.id"""
REVISIONS = "SELECT id, document_id, label, sha256 FROM carvis.document_revisions ORDER BY created_at, id"
RECORDS = """SELECT r.id, r.scope_id, r.kind, r.component, r.operation, r.property, r.axle, r.side, r.level, r.depth,
       r.make, r.model, r.year_from, r.year_to, r.procedure_key, r.revision_id, v.document_id, r.content, r.digest,
       b.state, b.reason, b.digest AS decided
  FROM carvis.evidence_records AS r JOIN carvis.document_revisions AS v ON v.id = r.revision_id
  LEFT JOIN LATERAL (SELECT x.state, x.reason, x.digest FROM carvis.brain_decisions AS x WHERE x.record_id = r.id
                     ORDER BY x.version DESC LIMIT 1) AS b ON true
 ORDER BY r.created_at, r.id"""
DEPENDENCIES = "SELECT record_id, requires_id, role FROM carvis.evidence_dependencies ORDER BY record_id, ordinal"


def _state(row: Any, ended: set[Any]) -> str:
    if row.document_id in ended or _content(row).get("schema") == ERASED:
        return "erased"
    state = row.state or "pending"
    return "suspect" if state == "withdrawn" and row.reason == "suspect_conflict" else state


def _content(row: Any) -> dict[str, Any]:
    try:
        value = json.loads(row.content)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _readable(row: Any) -> bool:
    """What the answer's reader (brain/scope.py) would accept: the contract, and the digest of the row and its decision."""
    try:
        parse(row.content)
    except EvidenceError:
        return False
    return digest(row.content) == row.digest and row.decided in (None, row.digest)


def _vehicle(row: Any) -> dict[str, Any]:
    limits = _content(row).get("applicability") or {}
    limits = limits if isinstance(limits, dict) else {}
    return {"make": row.make, "model": row.model, "year_from": row.year_from, "year_to": row.year_to,
            **{name: str(limits[name]) for name in VARIANTS if limits.get(name)}}


def _subject(row: Any) -> dict[str, Any]:
    return {name: value for name in ("component", "operation", "property", *POSITIONS) if (value := getattr(row, name))}


def _key(row: Any) -> str:
    return json.dumps([_vehicle(row), row.kind, _subject(row)], sort_keys=True)


def _body(row: Any) -> dict[str, Any]:
    body = _content(row).get("body")
    return body if isinstance(body, dict) else {}


def _procedure_gap(row: Any, state: str, steps: list[Any], states: dict[Any, str]) -> dict[str, Any] | None:
    """The steps of a live procedure that are not there as 1 to ``step_count``; of a published one also those that are not
    published."""
    count = _body(row).get("step_count")
    if not isinstance(count, int):
        return None
    own = [s for s in steps if (s.revision_id, s.procedure_key) == (row.revision_id, row.procedure_key)
           and states[s.id] not in ("rejected", "withdrawn", "erased")]
    numbers = {_body(s).get("number"): s for s in own}
    missing = [n for n in range(1, count + 1) if n not in numbers]
    unpublished = [n for n in range(1, count + 1)
                   if state == "published" and n in numbers and states[numbers[n].id] != "published"]
    extra = sorted(str(n) for n in numbers if not (isinstance(n, int) and 1 <= n <= count))
    if not (missing or unpublished or extra) and len(own) == count:
        return None
    return {"gap": "procedure_steps", "record": str(row.id), "state": state, "vehicle": _vehicle(row), "kind": row.kind,
            "subject": _subject(row), "step_count": count, "missing": missing, "unpublished": unpublished,
            "unexpected": extra, "linked": len(own)}


def report(connection: Any) -> dict[str, Any]:
    """The whole report, read in one read-only transaction."""
    connection.execute("SET default_transaction_read_only = on")
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        newest = connection.execute(NEWEST).fetchone()
        scopes = connection.execute(SCOPES).fetchall()
        documents = connection.execute(DOCUMENTS).fetchall()
        revisions = connection.execute(REVISIONS).fetchall()
        records = connection.execute(RECORDS).fetchall()
        links = connection.execute(DEPENDENCIES).fetchall()
    return {"schema": SCHEMA,
            "newest_update": None if newest is None else {"number": newest.number, "kind": newest.kind, "head": newest.head},
            **assess(scopes, documents, revisions, records, links)}


def assess(scopes: list[Any], documents: list[Any], revisions: list[Any], records: list[Any],
           links: list[Any]) -> dict[str, Any]:
    """The report of these rows, as :func:`report` reads them; also used by ``GET /v1/coverage`` for one workspace's scopes."""
    ended = {d.id for d in documents if d.ended_update is not None}
    states = {r.id: _state(r, ended) for r in records}
    by_id = {r.id: r for r in records}
    excerpt = {d.id: d.allow_excerpt is True for d in documents}  # no rights row: no excerpts
    readable = {r.id: _readable(r) for r in records}
    steps: dict[Any, list[Any]] = {}
    needs: dict[Any, list[tuple[Any, str]]] = {}
    for link in links:
        needs.setdefault(link.record_id, []).append((link.requires_id, link.role))
        if link.role == "step" and link.requires_id in by_id and by_id[link.requires_id].kind == "procedure_step":
            steps.setdefault(link.record_id, []).append(by_id[link.requires_id])

    def unservable(record: Any) -> list[dict[str, Any]]:
        """Why a published record cannot be spoken: it or anything that it requires, directly or not, is not published,
        not readable, or of a source without the right to excerpts (what brain/evaluate.py and brain/compile.py refuse)."""
        found, seen, todo = [], set(), [(record.id, None)]
        while todo:
            i, role = todo.pop(0)
            if i in seen:
                continue
            seen.add(i)
            r = by_id.get(i)
            reason = ("missing" if r is None else f"not published ({states[i]})" if states[i] != "published"
                      else "unreadable" if not readable[i] else "excerpts not allowed" if not excerpt.get(r.document_id)
                      else None)
            if reason:
                found.append({"record": str(i), "role": role, "reason": reason})
            todo += needs.get(i, [])
        return found
    result = []
    for scope in scopes:
        mine = [r for r in records if r.scope_id == scope.id]
        gaps, subjects, published = [], {}, set()
        for r in mine:
            state = states[r.id]
            if state not in ("rejected", "withdrawn", "erased") and not readable[r.id]:
                gaps.append({"gap": "unreadable", "record": str(r.id), "state": state, "kind": r.kind})
                continue
            if r.kind == "procedure_step":
                continue
            subjects.setdefault(_key(r), Counter())[state] += 1
            if r.kind == "procedure" and state not in ("rejected", "withdrawn", "erased", "suspect"):
                gap = _procedure_gap(r, state, steps.get(r.id, []), states)
                if gap:
                    gaps.append(gap)
                    continue
            if state == "published":
                problems = unservable(r)
                if problems:
                    gaps.append({"gap": "not_servable", "record": str(r.id), "vehicle": _vehicle(r), "kind": r.kind,
                                 "subject": _subject(r), "because": problems})
                else:
                    published.add(_key(r))
        served = []
        for key, counts in sorted(subjects.items()):
            vehicle, kind, subject = json.loads(key)
            if key in published:
                served.append({"vehicle": vehicle, "kind": kind, "subject": subject, "records": counts["published"]})
            elif counts["published"] == 0 and any(counts[s] for s in WAITING):
                gaps.append({"gap": "not_published", "vehicle": vehicle, "kind": kind, "subject": subject,
                             "states": {s: counts[s] for s in STATES if counts[s]}})
        sources = []
        for d in (d for d in documents if d.scope_id == scope.id):
            sources.append({
                "document": str(d.id), "title": d.title if d.title is not None else "(erased)", "doc_type": d.doc_type,
                "basis": d.basis, "allow_store": bool(d.allow_store), "allow_excerpt": bool(d.allow_excerpt),
                "revisions": [{"revision": str(v.id), "label": v.label if v.label is not None else "(erased)",
                               "sha256": v.sha256} for v in revisions if v.document_id == d.id],
                "rights": "in force" if d.ended_update is None else {
                    "ended_by_update": d.ended_update, "ended_at": d.ended_at.isoformat() if d.ended_at else None},
                "records": sum(1 for r in mine if r.document_id == d.id)})
        counted = Counter(states[r.id] for r in mine)
        result.append({
            "scope": str(scope.id), "kind": scope.kind, "workspace": str(scope.workspace_id) if scope.workspace_id else None,
            "synthetic": scope.synthetic, "stage": SIMULATED if scope.synthetic else REAL,
            "counts": {**{s: counted[s] for s in STATES}, "total": len(mine)},
            "covered": [] if scope.synthetic else served, "simulated": served if scope.synthetic else [],
            "sources": sources, "gaps": gaps})
    return {"covered_subjects": sum(len(s["covered"]) for s in result),
            "simulated_subjects": sum(len(s["simulated"]) for s in result),
            "scopes": result}


# --- Text --------------------------------------------------------------------------------------------------------------

def _vehicle_text(vehicle: dict[str, Any]) -> str:
    years = f"{vehicle['year_from']}" if vehicle["year_from"] == vehicle["year_to"] else \
        f"{vehicle['year_from']}-{vehicle['year_to']}"
    rest = "".join(f", {name} {vehicle[name]}" for name in VARIANTS if name in vehicle)
    return f"{vehicle['make']} {vehicle['model']} {years}{rest}"


def _subject_text(kind: str, subject: dict[str, Any]) -> str:
    return " ".join([kind, *(str(subject[name]) for name in ("component", "operation", "property") if name in subject)]) + (
        f" ({', '.join(str(subject[name]) for name in POSITIONS if name in subject)})"
        if any(name in subject for name in POSITIONS) else "")


def text(found: dict[str, Any]) -> str:
    newest = found["newest_update"]
    lines = ["CARVIS Brain coverage report (internal, read-only)",
             "newest update: " + ("none" if newest is None else f"{newest['number']} ({newest['kind']}), head {newest['head']}"),
             f"covered subjects: {found['covered_subjects']}",
             f"simulated subjects: {found['simulated_subjects']} (Stage S: simulated — not coverage)"]
    for scope in found["scopes"]:
        stage = "STAGE S: SIMULATED — NOT COVERAGE" if scope["synthetic"] else "real"
        lines += ["", f"scope {scope['scope']} ({scope['kind']}" + (f", workspace {scope['workspace']}" if scope["workspace"]
                                                                   else "") + f") — {stage}"]
        counts = scope["counts"]
        lines.append(f"  records: {counts['total']} (" + ", ".join(f"{s} {counts[s]}" for s in STATES) + ")")
        listed = scope["simulated"] if scope["synthetic"] else scope["covered"]
        lines.append("  simulated (not coverage):" if scope["synthetic"] else "  covered:")
        lines += [f"    {_vehicle_text(c['vehicle'])}: {_subject_text(c['kind'], c['subject'])} — {c['records']} published"
                  for c in listed] or ["    none"]
        lines.append("  sources:")
        for d in scope["sources"]:
            rights = d["rights"] if d["rights"] == "in force" else \
                f"ended by update {d['rights']['ended_by_update']} at {d['rights']['ended_at']}"
            revisions = ", ".join(f"{v['label']} ({v['sha256'][:12]})" for v in d["revisions"]) or "none"
            lines.append(f"    {d['document']} \"{d['title']}\" {d['doc_type']}; basis {d['basis']}; "
                         f"store {'allowed' if d['allow_store'] else 'NOT allowed'}; "
                         f"excerpts {'allowed' if d['allow_excerpt'] else 'NOT allowed'}; rights {rights}; "
                         f"revisions {revisions}; records {d['records']}")
        if not scope["sources"]:
            lines.append("    none")
        lines.append("  gaps:")
        for g in scope["gaps"]:
            if g["gap"] == "not_published":
                states = ", ".join(f"{s} {n}" for s, n in g["states"].items())
                lines.append(f"    not published: {_vehicle_text(g['vehicle'])}: {_subject_text(g['kind'], g['subject'])}"
                             f" — {states}")
            elif g["gap"] == "procedure_steps":
                parts = [f"{name} {', '.join(map(str, g[name]))}" for name in ("missing", "unpublished", "unexpected")
                         if g[name]] or [f"{g['linked']} of {g['step_count']} steps linked"]
                lines.append(f"    procedure steps: {g['record']} ({g['state']}) {_vehicle_text(g['vehicle'])}: "
                             f"{_subject_text(g['kind'], g['subject'])} — steps {'; '.join(parts)}")
            elif g["gap"] == "not_servable":
                because = "; ".join(f"{b['role'] or 'itself'} {b['record']} {b['reason']}" for b in g["because"])
                lines.append(f"    not servable: {g['record']} {_vehicle_text(g['vehicle'])}: "
                             f"{_subject_text(g['kind'], g['subject'])} — {because}")
            else:
                lines.append(f"    unreadable: {g['record']} ({g['kind']}, {g['state']})")
        if not scope["gaps"]:
            lines.append("    none")
    return "\n".join(lines)


def run(argv: list[str] | None = None) -> str:
    parser = argparse.ArgumentParser(prog="python -m brain.coverage", description="The Brain's coverage manifest and audit.")
    parser.add_argument("--json", action="store_true", help=f"one JSON object ({SCHEMA})")
    a = parser.parse_args(argv)
    with _database() as connection:
        found = report(connection)
    return json.dumps(found, indent=2, ensure_ascii=False) if a.json else text(found)


def main(argv: list[str] | None = None) -> int:
    try:
        output = run(argv)
    except Refused as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    except UsageError as error:
        print(error, file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
