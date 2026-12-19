"""Entry files: how evidence gets into the knowledge tables (M2 B7b-1; docs/architecture/07-brain.md).

Usage (from ``backend/``; ``load`` and ``workspace`` connect with ``CARVIS_LOADER_DATABASE_URL``, an operator's login that
may ``SET ROLE carvis_loader`` and nothing else; ``CARVIS_ENV`` unset means production, which requires verified TLS)::

    python -m brain.entries build DRAFT ENTRY --scope ID [--document ENTRY0]
    python -m brain.entries load ENTRY
    python -m brain.entries workspace FILE [--new --name NAME --owner USER_ID ... [--member USER_ID ...]]
    python -m brain.entries jobs FILE --workspace ID --manager USER_ID --technician USER_ID

- A **draft** (``carvis-draft/1``) is what a person writes, with local names. ``build`` gives everything an ID, once, and
  writes the **entry file** (``carvis-entry/1``): exactly the rows to insert. It is never changed afterwards, so loading it
  again, after a restore too, puts back the missing rows with the same IDs and digests.
- What is loaded is ``pending``: nothing reads it yet. Only synthetic sources can enter (decision D-20), and a file can only
  use vocabulary that a reviewed migration added.
- A **jobs file** (``carvis-shop-jobs/1``, M4-8c; ``brain/fixtures/simmotors-shop.jobs.json``) is a fixture shop's first
  fictional vehicles, work orders and observations, by local names and without people: ``jobs`` loads it into a fixture
  shop (synthetic, not a demonstration shop; made by ``workspace``), with ``--manager`` (an owner or admin of the shop)
  as the creator of every job and the one who acknowledges, and ``--technician`` (a ``member``) as the assignee who
  starts, observes and completes. Each vehicle gets a confirmed snapshot, and each job its ``work_order_events``. The IDs
  are derived from the shop's ID and the local names, so loading again puts back the missing rows with the same IDs; a
  snapshot's ID is the database's, and the vehicle's first snapshot is used again. A real shop, a demonstration shop and a
  personal workspace are refused, by this command and by the database (migration 0023).
- Every command is all or nothing. Output names IDs, local names, fields and constraints, never content.

Exit status: 0 done, 1 refused, 2 usage or configuration error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import sys
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Annotated, Any, Iterator, Literal, TypeVar
from uuid import UUID, uuid5

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from brain.contracts import BODIES, Evidence, EvidenceError, Key, Kind, Role, parse, serialize, table_cells

MAX_FILE_BYTES = 20 * 1024 * 1024


class Refused(RuntimeError):
    """The file or the database refuses. Names the place and the rule, never content."""


class UsageError(RuntimeError):
    """Bad arguments or configuration. Names the problem, never a value."""


# --- Files ---------------------------------------------------------------------------------------------------------

def new_id() -> UUID:
    """A UUID version 7 (RFC 9562), as ``carvis.uuid_v7()`` makes them."""
    value = time.time_ns() // 1_000_000 << 80 | secrets.randbits(80)
    return UUID(int=value & ~(0xF << 76) & ~(0x3 << 62) | 0x7 << 76 | 0x2 << 62)


def _version_7(value: UUID) -> UUID:
    if value.version != 7:
        raise ValueError("not a UUID version 7")
    return value


def _text(limit: int):
    return Annotated[str, StringConstraints(min_length=1, max_length=limit, pattern=r"^[^\x00]*$")]


Id = Annotated[UUID, AfterValidator(_version_7)]
Page = Annotated[int, Field(ge=1, le=100000)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Source(_Model):
    title: _text(300)
    publisher: _text(200)
    doc_type: Literal["service_manual", "specification_table"]
    provenance: _text(1000)


class Rights(_Model):
    """All four permissions are explicit. Only a synthetic source can be loaded, and its text is stored."""

    basis: Literal["synthetic"]
    reference: _text(300)
    allow_store: Literal[True]
    allow_cloud_parse: bool
    allow_external_model: bool
    allow_excerpt: bool


class Original(_Model):
    """The original that a parser read (B7b-2): then it, not the draft, is what the revision is."""
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    media_type: Literal["application/pdf", "text/markdown"]


class DraftRevision(_Model):
    label: _text(100)
    page_count: Page | None = None
    parser: _text(100)  # who or what transcribed the fragments
    parser_version: _text(100)
    original: Original | None = None


class _Place(_Model):
    kind: Literal["text", "table", "row", "warning", "figure"]
    page: Page | None = None
    section: _text(300) | None = None
    locator: _text(300) | None = None
    original_text: _text(20000)


class DraftFragment(_Place):
    name: Key


class DraftSource(BaseModel):
    """``fragments`` by name; everything else is the contract's ``source``, which :class:`Evidence` checks."""

    model_config = ConfigDict(extra="allow", frozen=True, strict=True)
    fragments: tuple[Key, ...] = Field(min_length=1, max_length=16)


class DraftRequirement(_Model):
    record: Key
    role: Role
    when: str | None = None


class DraftRecord(_Model):
    name: Key
    kind: Kind
    subject: dict[str, Any]
    applicability: dict[str, Any]
    unresolved: tuple[str, ...]
    source: DraftSource
    requires: tuple[DraftRequirement, ...] = ()
    body: dict[str, Any]


class Draft(_Model):
    schema_: Literal["carvis-draft/1"] = Field(alias="schema")
    document: Source | None = None  # both left out for a further revision of an earlier entry file's document
    rights: Rights | None = None
    revision: DraftRevision
    fragments: tuple[DraftFragment, ...] = Field(min_length=1)
    records: tuple[DraftRecord, ...] = Field(min_length=1)


class EntryDocument(Source):
    id: Id
    scope_id: Id
    synthetic: Literal[True]


class EntryRevision(_Model):
    id: Id
    label: _text(100)
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    media_type: _text(100)
    page_count: Page | None = None


class EntryFragment(_Place):
    id: Id
    parser: _text(100)
    parser_version: _text(100)


class EntryRecord(_Model):
    id: Id
    content: str


class Entry(_Model):
    """The rows, in the order in which they are inserted. A link that follows from the file's shape (the document of its
    revision and rights, the revision of its fragments, the scope of its records) is not repeated."""

    schema_: Literal["carvis-entry/1"] = Field(alias="schema")
    document: EntryDocument
    rights: Rights
    revision: EntryRevision
    fragments: tuple[EntryFragment, ...] = Field(min_length=1)
    records: tuple[EntryRecord, ...] = Field(min_length=1)


class Member(_Model):
    user_id: UUID
    role: Literal["owner", "admin", "member"]


class Workspace(_Model):
    schema_: Literal["carvis-workspace/1"] = Field(alias="schema")
    workspace_id: Id
    scope_id: Id
    name: _text(200)
    members: tuple[Member, ...]

    @model_validator(mode="after")
    def _owned(self):
        if len({member.user_id for member in self.members}) != len(self.members):
            raise ValueError("a user is named twice")
        if not any(member.role == "owner" for member in self.members):
            raise ValueError("no owner")
        return self


Moment = AwareDatetime


class FixtureVehicle(_Model):
    """A fictional vehicle (D-20: no VIN, the reserved make)."""
    name: Key
    year: Annotated[int, Field(ge=1900, le=2100)]
    make: Literal["SimMotors"]
    model: _text(64)
    trim: _text(100) | None = None
    engine: _text(100) | None = None
    transmission: _text(100) | None = None
    drivetrain: _text(100) | None = None


class FixtureObservation(_Model):
    """Sent by the technician; acknowledged by the manager when ``acknowledged_at`` is given."""
    name: Key
    text: _text(500)
    created_at: Moment
    acknowledged_at: Moment | None = None


class FixtureJob(_Model):
    """Created by the manager and assigned to the technician, who starts and completes it; the manager cancels."""
    name: Key
    vehicle: Key
    title: _text(120)
    reference: _text(40) | None = None
    status: Literal["scheduled", "in_progress", "completed", "cancelled"]
    created_at: Moment
    started_at: Moment | None = None
    completed_at: Moment | None = None
    cancelled_at: Moment | None = None
    completion_summary: _text(1000) | None = None
    observations: tuple[FixtureObservation, ...] = Field(default=(), max_length=20)

    @model_validator(mode="after")
    def _consistent(self):
        now, started = datetime.now(timezone.utc), self.started_at is not None
        if (self.status in ("in_progress", "completed") and not started) or (self.status == "scheduled" and started):
            raise ValueError("started_at does not fit the status")
        if (self.completed_at is not None) != (self.status == "completed"):
            raise ValueError("completed_at does not fit the status")
        if (self.cancelled_at is not None) != (self.status == "cancelled"):
            raise ValueError("cancelled_at does not fit the status")
        if self.completion_summary is not None and self.status != "completed":
            raise ValueError("only a completed job has a summary")
        if self.observations and not started:
            raise ValueError("only a started job has observations")
        end = self.completed_at or self.cancelled_at or now
        steps = [self.created_at, *([self.started_at] if started else []), end]
        if any(a > b for a, b in zip(steps, steps[1:])) or end > now:
            raise ValueError("the times are out of order or in the future")
        for observation in self.observations:
            acknowledged = observation.acknowledged_at
            if not steps[-2] <= observation.created_at <= end or (
                    acknowledged is not None and not observation.created_at <= acknowledged <= now):
                raise ValueError("an observation's times are out of order or in the future")
        return self


class Jobs(_Model):
    schema_: Literal["carvis-shop-jobs/1"] = Field(alias="schema")
    vehicles: tuple[FixtureVehicle, ...] = Field(min_length=1, max_length=20)
    jobs: tuple[FixtureJob, ...] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _named(self):
        names = [v.name for v in self.vehicles] + [j.name for j in self.jobs] + [
            o.name for j in self.jobs for o in j.observations]
        if len(set(names)) != len(names):
            raise ValueError("a name is used twice")
        if not {job.vehicle for job in self.jobs} <= {vehicle.name for vehicle in self.vehicles}:
            raise ValueError("a job names an unknown vehicle")
        return self


def _problem(error: ValidationError) -> str:
    """Where the first problem is and which rule it breaks. The input and an unknown field's name are left out."""
    first = error.errors(include_url=False, include_input=False)[0]
    place = first["loc"][:-1] if first["type"] == "extra_forbidden" else first["loc"]
    rule = str(first["ctx"]["error"]) if first["type"] == "value_error" else first["type"]
    return f"{'.'.join(str(part) for part in place) or 'the top level'}: {rule}"


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("a key twice")  # pydantic would take the last one
    return dict(pairs)


Model = TypeVar("Model", bound=BaseModel)


def read(path: Path, model: type[Model]) -> tuple[Model, bytes]:
    try:
        with open(path, "rb") as file:
            data = file.read(MAX_FILE_BYTES + 1)
    except OSError as error:
        raise UsageError(f"The input file cannot be read ({type(error).__name__}).") from None
    if len(data) > MAX_FILE_BYTES:
        raise Refused("the file is larger than 20 MB")
    try:
        json.loads(data, object_pairs_hook=_unique)
        return model.model_validate_json(data), data
    except ValidationError as error:  # a ValueError too
        raise Refused(f"not a valid {model.__name__.lower()} file: {_problem(error)}") from None
    except (ValueError, RecursionError):
        raise Refused("the file is not JSON in UTF-8 with unique keys") from None


def _write_new(path: Path, value: BaseModel) -> None:
    """Never over an existing file: an entry file does not change after ``build``."""
    text = value.model_dump_json(by_alias=True, exclude_none=True, indent=2) + "\n"
    try:
        with open(path, "x", encoding="utf-8") as file:
            file.write(text)
    except OSError as error:
        raise UsageError(f"The output file cannot be written ({type(error).__name__}).") from None


# --- Checks and build ------------------------------------------------------------------------------------------------

# What may stand next to a quoted number: the edge of the text, a table cell's border, or a word (then punctuation).
_BEFORE_NUMBER = re.compile(r"(?:^|\||[^\W\d_][.,;:!?)]*) ?\(?$")
_AFTER_NUMBER = re.compile(r"[.,;:!?)]*(?:$| \||(?: [–—-])? [^\W\d_]| \(\w)")
_ENDS_WITH_NUMBER = re.compile(r"\d\S*(?: \S*[^\s.!?]){0,2}$")  # with its unit, if it has one ("88 lb ft")
_TOLERANCE = re.compile(r"[.,;:!?)]* ?[(\[{]? ?(?:[±+/]|[–—−-] ?\d)")  # "88 lb ft ± 5", "88 lb. ft. (±5)": belongs to what stands before it, whatever that is

_RULE = re.compile(r":?-+:?")  # the line under a Markdown table's header


def _beside(text: str) -> str:
    """``½`` and ``²`` are letters for ``re``, and parts of a number here."""
    return re.sub(r"[^\W\d_]", lambda letter: letter[0] if letter[0].isalpha() else "0", text)


def _cells(line: str) -> list[str]:
    return [" ".join(cell.split()) for cell in table_cells(line)]


def _has_row(fragment: str, row: str) -> bool:
    """``row`` is one whole line of ``fragment``, cell for cell: not "Bolt | 106" of "Bolt | 106 in-lb"."""
    return any(_cells(line) == _cells(row) for line in fragment.splitlines())


def _has_table_row(fragment: str, header: str, row: str) -> bool:
    """``row`` stands directly under ``header``, on the first lines of ``fragment``, so the header's names and units are the
    row's. Any line between them could be the header of another table, so each cited row has its own fragment. Only
    Markdown's one rule line, as wide as the header, may stand there."""
    lines = [_cells(line) for line in fragment.splitlines()]
    if len(lines) > 1 and len(lines[1]) == len(lines[0]) and all(map(_RULE.fullmatch, lines[1])):
        del lines[1]
    return lines[:2] == [_cells(header), _cells(row)]


def _holds(fragment: str, quoted: str) -> bool:
    """``quoted`` stands in ``fragment``, white space collapsed, and cuts no word and no number: not "2 L" of "1/2 L", "20 mm"
    of "≤ 20 mm" or "120 N·m" of "120 N·m ± 5 N·m". A limit in words ("max. 20 mm", "10 to 20 mm") is for the reviewer."""
    lines = fragment.splitlines()
    # The end of a table's line ends its last cell: not "143 N·m" of "143" and "N·m | ft-lb". The whole text is checked too.
    if "|" in fragment and len(lines) > 1 and not any(_holds(line, quoted) for line in lines):
        return False
    fragment, quoted = " ".join(fragment.split()), " ".join(quoted.split())
    if not quoted:
        return False
    for found in re.finditer(rf"(?<![^\s(]){re.escape(quoted)}(?=[.,;:!?)]*(?:\s|$))", fragment):
        before, after = (_beside(text) for text in (  # a few characters decide
            fragment[max(0, found.start() - 20):found.start()], fragment[found.end():found.end() + 20]))
        if (not _TOLERANCE.match(after) and (quoted[0].isalpha() or _BEFORE_NUMBER.search(before))
                and (not _ENDS_WITH_NUMBER.search(quoted) or _AFTER_NUMBER.match(after))):
            return True
    return False


def check(entry: Entry, names: dict[UUID, str] | None = None) -> None:
    """Every rule that needs no database. ``names`` are the draft's, for the messages of ``build``."""
    ids = [entry.document.id, entry.revision.id, *(row.id for row in (*entry.fragments, *entry.records))]
    if len(set(ids)) != len(ids):
        raise Refused("an ID is used twice")
    fragments = {fragment.id: fragment for fragment in entry.fragments}
    cited: set[UUID] = set()
    earlier: set[UUID] = set()
    for record in entry.records:
        def refuse(reason: str) -> Refused:
            return Refused(f"record {(names or {}).get(record.id, record.id)}: {reason}")

        try:
            evidence = parse(record.content)
        except EvidenceError as error:
            raise refuse(str(error)) from None
        source = evidence.source
        if source.revision_id != entry.revision.id or not set(source.fragment_ids) <= set(fragments):
            raise refuse("its source is not in this file")
        if not {entry_.evidence_id for entry_ in evidence.requires} <= earlier:
            raise refuse("a record that it requires does not stand before it")
        own = [fragments[fragment] for fragment in source.fragment_ids]
        holds = _holds if source.header is None else _has_row  # a header: a table's row
        for field, quoted in (("excerpt", source.excerpt), ("header", source.header)):
            if quoted is not None and not any(
                    fragment.page in (None, source.page) and holds(fragment.original_text, quoted) for fragment in own):
                raise refuse(f"its {field} is not in a fragment of its page")
        if source.header is not None and not any(fragment.page in (None, source.page) and _has_table_row(
                fragment.original_text, source.header, source.excerpt) for fragment in own):
            raise refuse("its row is not directly under its header in one fragment")
        cited.update(source.fragment_ids)
        earlier.add(record.id)
    for fragment in set(fragments) - cited:
        raise Refused(f"fragment {(names or {}).get(fragment, fragment)}: no record uses it")


def _named(kind: str, rows: tuple[Any, ...]) -> dict[str, UUID]:
    ids: dict[str, UUID] = {}
    for row in rows:
        if row.name in ids:
            raise Refused(f"{kind} {row.name}: the name is used twice")
        ids[row.name] = new_id()
    return ids


def build(draft: Draft, data: bytes, scope: UUID, earlier: Entry | None = None) -> Entry:
    """The entry file of a draft whose bytes are ``data``. ``earlier`` gives the document and the rights."""
    if (draft.document is None) != (earlier is not None) or (draft.rights is None) != (earlier is not None):
        raise Refused("the document and its rights come from the draft or from an earlier entry file, not from both")
    if earlier is not None and earlier.document.scope_id != scope:
        raise Refused("the earlier entry file is of another scope")
    document = earlier.document.model_dump() if earlier is not None else {
        "id": new_id(), "scope_id": scope, "synthetic": True, **draft.document.model_dump()}
    fragments, records = _named("fragment", draft.fragments), _named("record", draft.records)
    revision_id = new_id()

    def content(record: DraftRecord) -> str:
        own = record.source.model_extra or {}
        unknown = [name for name in record.source.fragments if name not in fragments]
        if unknown or {"revision_id", "fragment_ids"} & set(own):
            raise Refused(f"record {record.name}: " + (f"unknown fragment {unknown[0]}" if unknown else "source: an ID"))
        value = {
            "schema": "carvis-evidence/1", "kind": record.kind, "subject": record.subject,
            "applicability": record.applicability, "unresolved": record.unresolved,
            "source": {**own, "revision_id": revision_id, "fragment_ids": [fragments[n] for n in record.source.fragments]},
            "requires": [{"evidence_id": records[entry.record], "role": entry.role, "when": entry.when}
                         for entry in record.requires],
            "body": record.body}
        try:
            BODIES[record.kind].model_validate_json(json.dumps(record.body))  # alone first, for an error of the right kind
            return serialize(Evidence.model_validate_json(json.dumps(value, default=str)))
        except ValidationError as error:
            raise Refused(f"record {record.name}: {_problem(error)}") from None
        except EvidenceError as error:
            raise Refused(f"record {record.name}: {error}") from None

    by_name = {record.name: record for record in draft.records}
    for record in draft.records:
        for entry in record.requires:
            if entry.record not in by_name:
                raise Refused(f"record {record.name}: unknown record {entry.record}")
    try:
        order = list(TopologicalSorter(
            {record.name: [entry.record for entry in record.requires] for record in draft.records}).static_order())
    except CycleError as error:
        raise Refused(f"records in a cycle: {', '.join(sorted(set(error.args[1])))}") from None
    parser = {"parser": draft.revision.parser, "parser_version": draft.revision.parser_version}
    value = {
        "schema": "carvis-entry/1", "document": document, "rights": (draft.rights or earlier.rights).model_dump(),
        # The draft is the original of a structured source, so its bytes are what the revision is; a parsed one names its own.
        "revision": {"id": revision_id, "label": draft.revision.label,
                     **({"sha256": hashlib.sha256(data).hexdigest(), "media_type": "application/json"}
                        if draft.revision.original is None else draft.revision.original.model_dump()),
                     "page_count": draft.revision.page_count},
        "fragments": tuple({"id": fragments[fragment.name], **fragment.model_dump(exclude={"name"}), **parser}
                           for fragment in draft.fragments),
        "records": tuple({"id": records[name], "content": content(by_name[name])} for name in order)}
    try:
        entry = Entry.model_validate(value)
    except ValidationError as error:  # the scope's ID, for one
        raise Refused(_problem(error)) from None
    check(entry, {**{id_: name for name, id_ in fragments.items()}, **{id_: name for name, id_ in records.items()}})
    return entry


# --- Database --------------------------------------------------------------------------------------------------------

@contextmanager
def _loading(lock: UUID) -> Iterator[Any]:
    """One READ COMMITTED transaction as ``carvis_loader``. Two that load the same document or workspace run one after the
    other: without the lock, both would give a document without rights its first rights row."""
    import psycopg

    from db.engine import connect
    from db.roles import LOADER_ROLE
    from settings import LOADER_DATABASE_URL_ENV, DatabaseConfigurationError, load_database_url
    from webhook_auth import WebhookConfigurationError, deployment_environment

    try:
        _, url = load_database_url(LOADER_DATABASE_URL_ENV, deployment_environment())
    except (DatabaseConfigurationError, WebhookConfigurationError) as error:  # these name settings and rules only
        raise UsageError(str(error)) from None
    if url is None:
        raise UsageError(f"{LOADER_DATABASE_URL_ENV} must be a supported PostgreSQL URL.")
    try:
        connection = connect(url, connect_timeout=5)
    except psycopg.Error:
        raise UsageError(f"Could not connect with {LOADER_DATABASE_URL_ENV}.") from None
    try:
        with connection:  # commits, or rolls everything back; the owner check of a shop runs at the commit
            connection.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
            connection.execute("SET LOCAL statement_timeout = '30s'")
            connection.execute("SET LOCAL lock_timeout = '5s'")
            connection.execute(f"SET LOCAL ROLE {LOADER_ROLE}")
            connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, 0))",
                               (f"carvis.entries:{lock}",))
            yield connection
    except psycopg.Error as error:
        raise Refused(f"database: {_code(error)}") from None


def _code(error: Any) -> str:
    """The constraint or the SQLSTATE: a message can hold content."""
    return error.diag.constraint_name or error.sqlstate or type(error).__name__


def _put(connection: Any, table: str, row: dict[str, Any], key: tuple[str, ...] = ("id",)) -> bool:
    """Insert the row or find exactly it. True if it was added."""
    import psycopg

    columns, name = ", ".join(row), f"{table} {' '.join(str(row[column]) for column in key)}"
    try:
        added = connection.execute(f"INSERT INTO carvis.{table} ({columns}) VALUES "
                                   f"({', '.join(f'%({column})s' for column in row)}) ON CONFLICT DO NOTHING", row).rowcount
        stored = connection.execute(f"SELECT {columns} FROM carvis.{table} WHERE "
                                    + " AND ".join(f"{column} = %({column})s" for column in key), row).fetchone()
    except psycopg.Error as error:
        raise Refused(f"{name}: {_code(error)}") from None
    if stored is None:
        raise Refused(f"{name}: a row with another ID, or one that this role may not see, holds one of its unique values")
    if stored != tuple(row.values()):
        raise Refused(f"{name}: the stored row differs")
    return added == 1


def _put_rights(connection: Any, document: UUID, rights: Rights) -> bool:
    """The document's only rights row. Its number comes from a trigger, so it has no key to conflict on."""
    import psycopg

    row = rights.model_dump()
    columns = ", ".join(row)
    statement = f"SELECT {columns} FROM carvis.source_rights WHERE document_id = %s"
    try:
        stored = connection.execute(statement, (document,)).fetchall()
        if added := not stored:
            connection.execute(f"INSERT INTO carvis.source_rights (document_id, {columns}) VALUES "
                               f"(%s{', %s' * len(row)})", (document, *row.values()))
            stored = connection.execute(statement, (document,)).fetchall()
    except psycopg.Error as error:
        raise Refused(f"source_rights {document}: {_code(error)}") from None
    if stored != [tuple(row.values())]:
        raise Refused(f"source_rights {document}: the stored rights differ")
    return added


def load(entry: Entry, keep: bool = True) -> Counter[bool]:
    """How many rows were added (True) and were there already (False). Without ``keep`` the database checks them all and
    keeps none."""
    check(entry)
    document, revision = entry.document.model_dump(), entry.revision.model_dump()
    with _loading(entry.document.id) as connection:
        done = [_put(connection, "source_documents", document),
                _put_rights(connection, entry.document.id, entry.rights),
                _put(connection, "document_revisions", {"document_id": entry.document.id, **revision})]
        done += [_put(connection, "source_fragments", {"revision_id": entry.revision.id, **fragment.model_dump()})
                 for fragment in entry.fragments]
        for record in entry.records:
            done.append(_put(connection, "evidence_records", {"scope_id": entry.document.scope_id, **record.model_dump()}))
            # A trigger adds these with the record. Here they are compared, and put back if they alone were lost.
            for ordinal, required in enumerate(parse(record.content).requires, 1):
                _put(connection, "evidence_dependencies",
                     {"record_id": record.id, "ordinal": ordinal, "requires_id": required.evidence_id,
                      "role": required.role}, ("record_id", "ordinal"))
        if not keep:
            connection.rollback()
    return Counter(done)


def create_workspace(file: Workspace) -> Counter[bool]:
    """The synthetic shop, its scope and its members, or whatever of it is missing."""
    with _loading(file.workspace_id) as connection:
        done = [_put(connection, "workspaces",
                     {"id": file.workspace_id, "kind": "shop", "name": file.name, "synthetic": True}),
                _put(connection, "brain_scopes",
                     {"id": file.scope_id, "kind": "workspace", "workspace_id": file.workspace_id, "synthetic": True})]
        done += [_put(connection, "memberships", {"workspace_id": file.workspace_id, **member.model_dump()},
                      ("workspace_id", "user_id"))
                 # Owners first: from 0019 a member joins only a shop that already has an active owner (M2 B8c).
                 for member in sorted(file.members, key=lambda member: member.role != "owner")]
    return Counter(done)


MANAGERS = ("owner", "admin")


def fixture_id(workspace: UUID, kind: str, *names: str) -> UUID:
    """The ID of a row of a jobs file in this shop: the same each time, another in another shop."""
    return uuid5(workspace, "/".join(("carvis-shop-jobs/1", kind, *names)))


def _snapshot(connection: Any, workspace: UUID, vehicle: UUID) -> tuple[UUID, bool]:
    """The vehicle's first snapshot, or a new one: ``vehicle_snapshots_confirm`` sets its ID, confirmer and time."""
    import psycopg

    try:
        found = connection.execute("SELECT id FROM carvis.vehicle_snapshots WHERE workspace_id = %s AND vehicle_id = %s "
                                   "ORDER BY confirmed_at, id LIMIT 1", (workspace, vehicle)).fetchone()
        if found is not None:
            return found[0], False
        return connection.execute(
            "INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) SELECT v.id, v.version "
            "FROM carvis.vehicles AS v WHERE v.id = %s RETURNING id", (vehicle,)).fetchone()[0], True
    except psycopg.Error as error:
        raise Refused(f"vehicle_snapshots of {vehicle}: {_code(error)}") from None


def _events(job: FixtureJob, ids: dict[str, UUID], manager: UUID, technician: UUID) -> list[tuple]:
    """``(kind, actor, at, observation)`` of a job, as the API would have written them."""
    events = [("created", manager, job.created_at, None)]
    if job.started_at is not None:
        events.append(("started", technician, job.started_at, None))
    for observation in job.observations:
        events.append(("observation_sent", technician, observation.created_at, ids[observation.name]))
        if observation.acknowledged_at is not None:
            events.append(("observation_acknowledged", manager, observation.acknowledged_at, ids[observation.name]))
    if job.completed_at is not None:
        events.append(("completed", technician, job.completed_at, None))
    if job.cancelled_at is not None:
        events.append(("cancelled", manager, job.cancelled_at, None))
    return events


def load_jobs(file: Jobs, workspace: UUID, manager: UUID, technician: UUID) -> Counter[bool]:
    """A jobs file in a fixture shop, or whatever of it is missing (module text)."""
    import psycopg

    if manager == technician:
        raise UsageError("--manager and --technician must be two people.")
    with _loading(workspace) as connection:
        # The snapshot's confirmer is app.user_id; the assignee trigger reads the shop's members through app.workspace_ids.
        connection.execute("SELECT pg_catalog.set_config('app.user_id', %s, true), "
                           "pg_catalog.set_config('app.workspace_ids', %s, true)", (str(manager), "{" + str(workspace) + "}"))
        try:
            shop = connection.execute("SELECT 1 FROM carvis.workspaces WHERE id = %s AND kind = 'shop' AND synthetic "
                                      "AND NOT demonstration", (workspace,)).fetchone()
            roles = dict(connection.execute("SELECT user_id, role FROM carvis.memberships WHERE workspace_id = %s",
                                            (workspace,)).fetchall())
        except psycopg.Error as error:
            raise Refused(f"workspace {workspace}: {_code(error)}") from None
        if shop is None:
            raise Refused(f"workspace {workspace}: not a fixture shop (synthetic, not a demonstration shop)")
        if roles.get(manager) not in MANAGERS:
            raise Refused(f"--manager {manager}: not an owner or admin of the shop")
        if roles.get(technician) != "member":
            raise Refused(f"--technician {technician}: not a member of the shop")
        ids = {vehicle.name: fixture_id(workspace, "vehicle", vehicle.name) for vehicle in file.vehicles}
        ids |= {job.name: fixture_id(workspace, "job", job.name) for job in file.jobs}
        ids |= {o.name: fixture_id(workspace, "observation", o.name) for job in file.jobs for o in job.observations}
        done, snapshots = [], {}
        for vehicle in file.vehicles:
            done.append(_put(connection, "vehicles", {"id": ids[vehicle.name], "workspace_id": workspace,
                                                      **vehicle.model_dump(exclude={"name"})}))
            snapshots[vehicle.name], added = _snapshot(connection, workspace, ids[vehicle.name])
            done.append(added)
        for job in file.jobs:
            done.append(_put(connection, "work_orders", {
                "id": ids[job.name], "workspace_id": workspace, "vehicle_id": ids[job.vehicle],
                "vehicle_snapshot_id": snapshots[job.vehicle] if job.started_at is not None else None,
                "title": job.title, "reference": job.reference, "assignee_user_id": technician, "status": job.status,
                "created_by": manager, "created_at": job.created_at, "started_at": job.started_at,
                "completed_at": job.completed_at, "completed_by": technician if job.completed_at else None,
                "completion_summary": job.completion_summary}))
            for observation in job.observations:
                done.append(_put(connection, "observations", {
                    "id": ids[observation.name], "workspace_id": workspace, "work_order_id": ids[job.name],
                    "author_user_id": technician, "text": observation.text, "created_at": observation.created_at,
                    "acknowledged_by": manager if observation.acknowledged_at else None,
                    "acknowledged_at": observation.acknowledged_at}))
            for kind, actor, at, observation in _events(job, ids, manager, technician):
                done.append(_put(connection, "work_order_events", {
                    "id": fixture_id(workspace, "event", job.name, kind, *([str(observation)] if observation else [])),
                    "workspace_id": workspace, "work_order_id": ids[job.name], "kind": kind, "actor_user_id": actor,
                    "at": at, "observation_id": observation}))
    return Counter(done)


# --- Commands --------------------------------------------------------------------------------------------------------

def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m brain.entries")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("build", help="make an entry file of a draft; no database")
    command.add_argument("draft", type=Path)
    command.add_argument("entry", type=Path)
    command.add_argument("--scope", type=UUID, required=True)
    command.add_argument("--document", type=Path, help="an earlier entry file of the same document")
    command = commands.add_parser("load", help="insert the rows of an entry file that are missing")
    command.add_argument("entry", type=Path)
    command = commands.add_parser("workspace", help="create the synthetic workspace of a file, or with --new the file")
    command.add_argument("file", type=Path)
    command.add_argument("--new", action="store_true")
    command.add_argument("--name")
    command.add_argument("--owner", type=UUID, action="append", default=[])
    command.add_argument("--member", type=UUID, action="append", default=[])
    command = commands.add_parser("jobs", help="load a jobs file into a fixture shop, or what of it is missing")
    command.add_argument("file", type=Path)
    command.add_argument("--workspace", type=UUID, required=True, help="the fixture shop")
    command.add_argument("--manager", type=UUID, required=True, help="an owner or admin of the shop")
    command.add_argument("--technician", type=UUID, required=True, help="a member of the shop")
    arguments = parser.parse_args(argv)
    if arguments.command == "workspace" and (
            not (arguments.name and arguments.owner) if arguments.new else
            arguments.name or arguments.owner or arguments.member):
        parser.error("--new needs --name and --owner; without --new the file says everything")
    return arguments


def run(argv: list[str] | None = None) -> str:
    arguments = _arguments(argv)
    if arguments.command == "build":
        draft, data = read(arguments.draft, Draft)
        earlier = read(arguments.document, Entry)[0] if arguments.document else None
        entry = build(draft, data, arguments.scope, earlier)
        _write_new(arguments.entry, entry)
        return f"document {entry.document.id}, revision {entry.revision.id}, records: {len(entry.records)}"
    if arguments.command == "workspace" and arguments.new:
        try:
            file = Workspace.model_validate({
                "schema": "carvis-workspace/1", "workspace_id": new_id(), "scope_id": new_id(), "name": arguments.name,
                "members": tuple({"user_id": user, "role": role} for role, users in (
                    ("owner", arguments.owner), ("member", arguments.member)) for user in users)})
        except ValidationError as error:
            raise Refused(_problem(error)) from None
        _write_new(arguments.file, file)
        return f"workspace {file.workspace_id}, scope {file.scope_id}"
    if arguments.command == "jobs":
        done = load_jobs(read(arguments.file, Jobs)[0], arguments.workspace, arguments.manager, arguments.technician)
    elif arguments.command == "load":
        done = load(read(arguments.entry, Entry)[0])
    else:
        done = create_workspace(read(arguments.file, Workspace)[0])
    return f"rows added: {done[True]}, already there: {done[False]}"


def main(argv: list[str] | None = None) -> int:
    try:
        print(run(argv))
    except (Refused, UsageError) as error:
        print(f"refused: {error}" if isinstance(error, Refused) else str(error), file=sys.stderr)
        return 1 if isinstance(error, Refused) else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
