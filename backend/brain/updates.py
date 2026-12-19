"""The operators' commands for decisions about evidence (M2 B7c; docs/architecture/13-evidence-protocol.md sections 6, 7).

Usage (from ``backend/``, with ``CARVIS_BRAIN_REGISTER`` and ``CARVIS_OPERATOR_DATABASE_URL``, the login of a reviewer or a
publisher; commands that load also need ``CARVIS_LOADER_DATABASE_URL``)::

    python -m brain.updates review [RECORD ...]       what a reviewer compares; without IDs, what waits for a decision
    python -m brain.updates prepare DRAFT FILE        before the window: make the update file of a list of decisions
    python -m brain.updates open                      stop all technical answers
    python -m brain.updates apply FILE                make the decisions; waits 30 seconds
    python -m brain.updates pin                       the value of CARVIS_BRAIN_PIN to deploy
    python -m brain.updates finish --pin HEAD         every running copy has this pin: the update is done
    python -m brain.updates check                     compare the register with the database; changes nothing
    python -m brain.updates load ENTRY                register an entry file and insert its rows
    python -m brain.updates replay                    add whatever the database has lost, in order
    python -m brain.updates recover GIVEN_UP --pin-removed    when ``replay`` cannot
    python -m brain.updates erase                     delete the entry files of ended documents that no backup needs

- An update is written into the register **before** it goes to the database. So a command that died and a database that was
  set back look the same, and ``replay`` cures both. While an update of the list is missing in the database, only ``check``,
  ``load`` (of a listed file), ``replay`` and ``recover`` work, and no pin is shown.
- Of the commands that write (:data:`WRITING`) one runs at a time, so the list has the order in which the database changed.
- DRAFT is ``{"schema": "carvis-decisions/1", "decisions": [...]}``, each decision as section 6.1 of the protocol has it.
  GIVEN_UP is ``{"schema": "carvis-given-up/1", "given_up": [{"record": ID, "reason": TEXT}, ...]}``.
- Only ``review`` and ``prepare`` print content: the text that the person confirms.
- **Source removal.** An update that ends the right to a document (``end_rights``, or a ``recover`` that names it) also erases
  the document's text in the database (migration 0018). Its records keep a form without words (``carvis-erased/1``), and they
  and the entry files that ``erase`` has marked count as accounted for everywhere: in ``check``, ``replay`` and ``review``.
  ``erase`` deletes such a file only when the end is older than every database backup that may still be restored
  (``CARVIS_BACKUP_DAYS``, default 14, plus one day): a restore from such a backup needs the file for ``replay``, which
  then ends the right, and erases, again.

Exit status: 0 done, 1 refused (``check``: something differs), 2 usage or configuration error.
"""
from __future__ import annotations

import argparse
import json
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from pydantic import ValidationError

from brain import entries
from brain.contracts import EvidenceError, parse
from brain.entries import Entry, Refused, UsageError, _code
from brain.register import NOTHING, Item, Register, RegisterError, from_environment, sha256, update_text

REVIEW = {"verify", "reapprove"}
WRITING = {"open", "apply", "load", "replay", "recover", "erase"}
ERASED = "carvis-erased/1"
BACKUP_DAYS_ENV = "CARVIS_BACKUP_DAYS"
BACKUP_DAYS = 14  # the life of a database backup (the staging bucket's lifecycle, B10)


# --- The database ----------------------------------------------------------------------------------------------------

@contextmanager
def _database() -> Iterator[Any]:
    """The operator's connection, in autocommit mode: each statement is one transaction."""
    import psycopg
    from psycopg.rows import namedtuple_row

    from db.engine import connect
    from settings import OPERATOR_DATABASE_URL_ENV, DatabaseConfigurationError, load_database_url
    from webhook_auth import WebhookConfigurationError, deployment_environment

    try:  # the TLS rule of every connection: CARVIS_ENV unset means production, which requires verified TLS
        _, url = load_database_url(OPERATOR_DATABASE_URL_ENV, deployment_environment())
    except (DatabaseConfigurationError, WebhookConfigurationError) as error:  # these name settings and rules only
        raise UsageError(str(error)) from None
    if url is None:
        raise UsageError(f"{OPERATOR_DATABASE_URL_ENV} must be a supported PostgreSQL URL.")
    try:
        connection = connect(url, connect_timeout=5, autocommit=True, row_factory=namedtuple_row)
    except psycopg.Error:
        raise UsageError(f"Could not connect with {OPERATOR_DATABASE_URL_ENV}.") from None
    try:
        connection.execute("SET default_transaction_isolation = 'read committed'")
        connection.execute("SET statement_timeout = '120s'")  # longer than the wait of an update
        yield connection
    except psycopg.Error as error:
        raise Refused(f"database: {_code(error)}") from None
    finally:
        connection.close()


def _alone(connection: Any) -> None:
    """Held until the connection ends, also by the database's side of a command that died while it waited."""
    if not connection.execute("SELECT pg_try_advisory_lock(hashtextextended('carvis.brain.updates', 0))").fetchone()[0]:
        raise Refused("another command is writing; wait until it has ended")


def _dry_run(connection: Any, data: bytes) -> None:
    """The database checks the update without adding it, so what it refuses never gets onto the list."""
    connection.execute("SELECT count(*) FROM carvis.brain_update_plan(%s)", (data.decode(),))


def _insert(connection: Any, item: Item, data: bytes) -> None:
    """One transaction. If its result is unknown, the update is on the list and ``replay`` finds or adds it."""
    import psycopg

    try:
        connection.execute("INSERT INTO carvis.brain_updates (content) VALUES (%s)", (data.decode(),))
    except psycopg.Error as error:
        raise Refused(f"{item.name} is on the list, but the database has not confirmed it ({_code(error)}); "
                      "run `replay`") from None


# --- The register against the database -------------------------------------------------------------------------------

@dataclass(frozen=True)
class State:
    """``chain``: the updates of the list that count. ``stored``: the updates of the database. ``missing``: those of the list
    that the database lacks."""
    items: list[Item]
    chain: list[Item]
    stored: list[Any]
    missing: list[Item]

    @property
    def newest(self) -> tuple[int, str, str | None]:
        """(number, head, kind) of the newest update in the database."""
        return (self.stored[-1].number, self.stored[-1].head, self.stored[-1].kind) if self.stored else (0, NOTHING, None)


def _state(connection: Any, register: Register) -> State:
    items, chain = register.items(), register.updates()
    stored = connection.execute("SELECT number, previous, kind, content, head, created_at FROM carvis.brain_updates "
                                "ORDER BY number").fetchall()
    same = 0
    while same < min(len(stored), len(chain)) and stored[same].head == chain[same].sha256:
        same += 1
    if more := stored[same:]:
        raise Refused(f"update {more[0].number} of the database is not in the register: this is another database, or the "
                      "register is not complete")
    return State(items, chain, stored, chain[same:])


def _in_step(connection: Any, register: Register) -> State:
    state = _state(connection, register)
    if state.missing:
        raise Refused(f"the database lacks {state.missing[0].name}; run `replay`")
    return state


def _contents(state: State, register: Register) -> list[dict[str, Any]]:
    """Every update that counts, in order: from the database, and what it lacks from the register."""
    known = len(state.chain) - len(state.missing)
    return [json.loads(update.content) for update in state.stored[:known]] + [
        json.loads(register.read(item)) for item in state.missing]


def _ended(contents: list[dict[str, Any]]) -> set[str]:
    return {d["document"] for update in contents for d in update.get("decisions", ()) if d["decision"] == "end_rights"} | {
        document for update in contents for document in update.get("ended_documents", ())}


def _entry(register: Register, item: Item) -> Entry:
    try:
        return Entry.model_validate_json(register.read(item))
    except ValidationError:
        raise RegisterError(f"the file of {item.name} is not an entry file") from None


def _order(state: State, register: Register) -> list[Item]:
    """Every entry file and every update that counts, in the order in which they go into an empty database. That is the order
    of the list, but a file whose records a later recovery did not find goes in after that recovery: the recovery names every
    record there was."""
    counts = {item.place for item in state.chain}
    recoveries = [(item.place, {r["record"] for r in content["records"]})
                  for item, content in zip(state.chain, _contents(state, register)) if item.kind == "recover"]

    def key(item: Item) -> tuple[int, bool, int]:
        place = item.place
        if item.type == "entry" and any(later > place for later, _ in recoveries):
            try:
                records = {str(record.id) for record in _entry(register, item).records}
            except RegisterError:
                return place, False, item.place  # named where it is needed
            for later, found in recoveries:
                if later > place and not records <= found:
                    place = later
        return place, place != item.place, item.place
    return sorted((item for item in state.items if item.type == "entry" or item.place in counts), key=key)


def _given_up(connection: Any, state: State, register: Register) -> list[Item]:
    """Lost entry files that nothing needs any more: they stand before the newest recovery, and every record which is there, or
    which that recovery or a later update names, is in a file that can be read. Otherwise one of the lost files is still needed
    and nobody can say which, so none is returned."""
    places = [n for n, item in enumerate(state.chain) if item.kind == "recover"]
    if not places:
        return []
    try:
        contents = _contents(state, register)[places[-1]:]
    except RegisterError:
        return []
    needed = {d["record"] for update in contents for name in ("records", "decisions") for d in update.get(name, ()) if "record" in d}
    needed |= {str(row[0]) for row in connection.execute("SELECT id FROM carvis.evidence_records").fetchall()}
    needed -= _erased_records(connection)  # accounted for: their document has ended, and their text is gone
    lost = []
    for item in state.items:
        if item.type == "entry" and not register.is_erased(item):
            try:
                needed -= {str(record.id) for record in _entry(register, item).records}
            except RegisterError:
                if item.place < state.chain[places[-1]].place and not (register.files / f"{item.sha256}.json").exists():
                    lost.append(item)
    return [] if needed else lost


# --- The window ------------------------------------------------------------------------------------------------------

def _add(connection: Any, register: Register, data: bytes, after: int) -> Item:
    """Check, list, insert: in this order."""
    _dry_run(connection, data)
    item = register.add_update(data, after)
    _insert(connection, item, data)
    return item


def open_window(connection: Any, register: Register) -> str:
    state = _in_step(connection, register)
    number, head, kind = state.newest
    if kind == "open":
        return f"update {number} (open) is there already: no technical answer is given"
    item = _add(connection, register, update_text("open", number + 1, head), len(state.items))
    return f"{item.name} is in force: no technical answer is given until a window is finished"


def apply(connection: Any, register: Register, path: Path) -> str:
    state = _in_step(connection, register)
    number, head, kind = state.newest
    data = _bytes(path)
    if kind != "open":
        raise Refused("no window is open; run `open` first")
    value = _json(data)
    if (value.get("kind"), value.get("number"), value.get("previous")) != ("apply", number + 1, head):
        raise Refused("the file was not made for this window; run `prepare` again")
    _dry_run(connection, data)
    for item in state.items:  # a load that died: replay would load the file before this update, so it has to be there now
        if item.type == "entry" and item.document in _ended([value]) and (register.files / f"{item.sha256}.json").exists() \
                and not _there(connection, [str(record.id) for record in _entry(register, item).records]):
            raise Refused(f"the database lacks rows of {item.name}, whose document this update ends; run `replay`")
    _insert(connection, register.add_update(data, len(state.items)), data)
    return _pin(data)


def _pin(data: bytes) -> str:
    return f"deploy CARVIS_BRAIN_PIN={sha256(data)}"


def _last_update(connection: Any, register: Register) -> Item:
    """The update whose head is the pin."""
    state = _in_step(connection, register)
    if not state.chain or state.chain[-1].kind == "open":
        raise Refused("a window is open; apply an update first" if state.chain else "there is no update yet")
    return state.chain[-1]


def pin(connection: Any, register: Register) -> str:
    return _pin(register.read(_last_update(connection, register)))


def finish(connection: Any, register: Register, head: str) -> str:
    item = _last_update(connection, register)
    if item.sha256 != head:
        raise Refused(f"this is not the pin of {item.name}; compare the host's deployment status with `pin`")
    register.mark_done(item)
    return f"{item.name} is done: every later answer uses it, or nothing is answered"


# --- What a person reviews -------------------------------------------------------------------------------------------

RECORDS = """SELECT r.id::text, r.kind, r.component, r.procedure_key, r.revision_id, r.scope_id, r.digest, r.content,
       r.created_at, d.id::text AS document, d.title, v.label, COALESCE(b.state, 'pending') AS state,
       COALESCE(b.version, 0) AS version, b.reason
  FROM carvis.evidence_records AS r JOIN carvis.document_revisions AS v ON v.id = r.revision_id
  JOIN carvis.source_documents AS d ON d.id = v.document_id
  LEFT JOIN LATERAL (SELECT x.state, x.version, x.reason FROM carvis.brain_decisions AS x WHERE x.record_id = r.id
                     ORDER BY x.version DESC LIMIT 1) AS b ON true
  ORDER BY r.created_at, r.id"""


def _sheet(connection: Any, record: Any, everything: list[Any], past: dict[str, list[str]]) -> str:
    """What the reviewer compares and confirms, and what the protocol asks to show beside it."""
    content = json.loads(record.content)
    if content.get("schema") == ERASED:
        return "\n".join([f"=== {record.kind} {record.id}", f"digest   {record.digest}",
                          f"state    {record.state}" + (f" ({record.reason})" if record.reason else "") + f", version {record.version}",
                          "source   erased: the right to it has ended", *(f"history  {line}" for line in past.get(record.id, ()))])
    fragments = connection.execute("SELECT kind, page, original_text FROM carvis.source_fragments WHERE id = ANY(%s::uuid[])",
                                   (content["source"]["fragment_ids"],)).fetchall()
    named = {entry["evidence_id"]: entry["role"] for entry in content["requires"]}
    by_id = {other.id: other for other in everything}
    lines = [f"=== {record.kind} {record.id}", f"digest   {record.digest}",
             f"state    {record.state}" + (f" ({record.reason})" if record.reason else "") + f", version {record.version}",
             f"source   {record.title}, revision {record.label}"]
    lines += [f"history  {line}" for line in past.get(record.id, ())]
    lines += [f"{name:8} {json.dumps(content[name], ensure_ascii=False)}"
              for name in ("subject", "applicability", "unresolved", "body")]
    lines += [f"quoted   {content['source'].get('excerpt')}"]
    lines += [f"original page {f.page}, {f.kind}: {f.original_text}" for f in fragments]
    lines += [f"requires {role}: {by_id[i].kind} {i}, {by_id[i].state}" for i, role in named.items()]
    if record.kind in ("procedure", "procedure_step"):
        lines += [f"NOT REQUIRED, warning on the same component: {o.id}, {o.state}" for o in everything
                  if record.kind == "procedure" and o.kind == "warning" and o.scope_id == record.scope_id
                  and o.component == record.component and o.id not in named]
    if record.kind == "procedure":
        lines += [f"NOT REQUIRED, step of the same procedure: {o.id}, {o.state}" for o in everything
                  if o.kind == "procedure_step" and (o.revision_id, o.procedure_key) == (
                      record.revision_id, record.procedure_key) and o.id not in named]
    return "\n".join(lines)


def _past(register: Register) -> dict[str, list[str]]:
    """What every update of the list said about each record, also one that a recovery gave up."""
    counts = {item.place for item in register.updates()}
    found: dict[str, list[str]] = {}
    for item in register.items():
        if item.type == "update" and item.kind != "open":
            try:
                value = json.loads(register.read(item))
            except RegisterError:
                continue
            for d in value.get("decisions", value.get("given_up", ())):
                if "record" in d:
                    what = d.get("decision", "given up") + (f" ({d['reason']})" if "reason" in d else "")
                    found.setdefault(d["record"], []).append(
                        f"{item.name}: {what}" + ("" if item.place in counts else ", given up by a recovery"))
    return found


def review(connection: Any, register: Register, wanted: list[str]) -> str:
    everything = connection.execute(RECORDS).fetchall()
    ended = {str(row[0]) for row in connection.execute("SELECT document_id FROM carvis.brain_ended_documents").fetchall()}
    if unknown := set(wanted) - {record.id for record in everything}:
        raise Refused(f"no record {sorted(unknown)[0]}")
    chosen = [r for r in everything if (r.id in wanted if wanted else
                                        r.state in ("pending", "verified", "quarantined") and r.document not in ended)]
    past = _past(register)
    return "\n\n".join(_sheet(connection, record, everything, past) for record in chosen) or "nothing waits for a decision"


def prepare(connection: Any, register: Register, draft: Path, path: Path) -> str:
    """The update file for the next window. Its head is known now, because that of the ``open`` before it is."""
    state = _in_step(connection, register)
    value = _json(_bytes(draft))
    if set(value) != {"schema", "decisions"} or value["schema"] != "carvis-decisions/1" or not isinstance(value["decisions"], list):
        raise Refused("the draft is not a carvis-decisions/1 file")
    everything = connection.execute(RECORDS).fetchall()
    by_id, past, sheets = {record.id: record for record in everything}, _past(register), []
    for n, decision in enumerate(value["decisions"], 1):
        if not isinstance(decision, dict) or not isinstance(decision.get("decision"), str):
            raise Refused(f"decision {n} is not an object with a decision")
        if decision["decision"] == "end_rights":
            sheets.append(f"=== end_rights {decision.get('document')}")
            continue
        record = by_id.get(str(decision.get("record")))
        if record is None or decision.get("digest") != record.digest:
            raise Refused(f"decision {n} names no record with this ID and digest")
        if decision["decision"] in REVIEW | {"publish"}:
            try:
                parse(record.content)
            except EvidenceError as error:
                raise Refused(f"decision {n}: {error}") from None
        sheets.append(f"{decision['decision']}:\n{_sheet(connection, record, everything, past)}")
    number, head, kind = state.newest
    if kind != "open":
        number, head = number + 1, sha256(update_text("open", number + 1, head))
    data = update_text("apply", number + 1, head, decisions=value["decisions"])
    try:
        with open(path, "xb") as file:
            file.write(data)
    except OSError as error:
        raise UsageError(f"The output file cannot be written ({type(error).__name__}).") from None
    return "\n\n".join([*sheets, f"update {number + 1}, {len(value['decisions'])} decisions, head {sha256(data)}"])


# --- Evidence ---------------------------------------------------------------------------------------------------------

def load(connection: Any, register: Register, path: Path) -> str:
    """Check, register, insert. A listed file is loaded again, also while updates are missing, if it belongs before them."""
    entry, data = entries.read(path, Entry)
    state = _state(connection, register)
    listed = next((item for item in state.items if item.sha256 == sha256(data)), None)
    if str(entry.document.id) in _ended(_contents(state, register)):
        raise Refused("the right to this document has ended; only `replay` still loads it")
    if state.missing:
        order = _order(state, register)
        if listed is None or order.index(listed) > order.index(state.missing[0]):
            raise Refused(f"the database lacks {state.missing[0].name}; run `replay`")
    entries.load(entry, keep=False)
    if listed is None:
        register.add_entry(data, entry.document.id, len(state.items))
    done = entries.load(entry)
    return f"rows added: {done[True]}, already there: {done[False]}"


# --- After a crash or a restore ---------------------------------------------------------------------------------------

def replay(connection: Any, register: Register) -> str:
    """Add what the database lacks, in order, with the old bytes: then the heads come out the same, and that proves that
    everything is back. Whoever lacks the role for one step stops there, and somebody who has it goes on."""
    state = _state(connection, register)
    missing = {item.place for item in state.missing}
    added, notes, lost = [], [], _given_up(connection, state, register)
    for item in _order(state, register):
        if item in lost:
            continue
        if item.type == "update":
            if item.place in missing:
                try:
                    data = register.read(item)
                    _dry_run(connection, data)
                    _insert(connection, item, data)
                except Exception as error:
                    import psycopg
                    if not isinstance(error, (Refused, RegisterError, psycopg.Error)):
                        raise
                    reason = _code(error) if isinstance(error, psycopg.Error) else str(error)
                    raise Refused("; ".join([*(f"added {name}" for name in added), *notes,
                                             *(f"lost before the last recovery: {file.name}" for file in lost),
                                             f"stopped at {item.name}: {reason}"])) from None
                added.append(item.name)
            continue
        if register.is_erased(item):  # its document has ended: the update that ended it is replayed, and erases again
            continue
        try:
            entry = _entry(register, item)
            records = [str(record.id) for record in entry.records]
            if _there(connection, records):
                continue
            entries.load(entry)
            added.append(item.name)
        except (Refused, RegisterError, UsageError) as error:  # an update that needs it will be refused, and says where
            notes.append(f"{item.name}: {error}")
    if notes:
        raise Refused("; ".join([*(f"added {name}" for name in added), *(f"not loaded: {note}" for note in notes)]))
    return "\n".join([*(f"added {name}" for name in added), *(f"lost before the last recovery: {item.name}" for item in lost)]
                     or ["nothing is missing"])


def _erased_records(connection: Any) -> set[str]:
    """The records of every document whose right has ended."""
    return {str(row[0]) for row in connection.execute(
        "SELECT r.id FROM carvis.evidence_records AS r JOIN carvis.document_revisions AS v ON v.id = r.revision_id "
        "JOIN carvis.brain_ended_documents AS x ON x.document_id = v.document_id").fetchall()}


def _still_stored(connection: Any) -> list[str]:
    """Ended documents of which the database still holds text (none, unless something went around migration 0018). Before
    0018 the database erases nothing, so nothing is reported."""
    if connection.execute("SELECT pg_catalog.to_regprocedure('carvis.brain_erase(uuid)') IS NULL").fetchone()[0]:
        return []
    return [str(row[0]) for row in connection.execute(f"""
        SELECT x.document_id FROM carvis.brain_ended_documents AS x WHERE
          EXISTS (SELECT 1 FROM carvis.source_documents AS d WHERE d.id = x.document_id
                  AND num_nonnulls(d.title, d.publisher, d.provenance) > 0)
          OR EXISTS (SELECT 1 FROM carvis.document_revisions AS v WHERE v.document_id = x.document_id AND (v.label IS NOT NULL
                     OR EXISTS (SELECT 1 FROM carvis.source_fragments AS f WHERE f.revision_id = v.id
                                AND num_nonnulls(f.original_text, f.section, f.locator) > 0)
                     OR EXISTS (SELECT 1 FROM carvis.evidence_records AS r WHERE r.revision_id = v.id
                                AND r.content::jsonb ->> 'schema' <> '{ERASED}')))
        ORDER BY 1""").fetchall()]


def _backup_days() -> int:
    import os

    value = os.getenv(BACKUP_DAYS_ENV, str(BACKUP_DAYS))
    if not value.isdigit() or not 1 <= int(value) <= 3650:
        raise UsageError(f"{BACKUP_DAYS_ENV} must be the number of days a database backup is kept, 1 to 3650.")
    return int(value)


def _now():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


def _erasable(connection: Any, register: Register) -> tuple[list[Item], list[tuple[Item, Any]]]:
    """(entry files that may go now, entry files of ended documents that must wait, with the time from which they may go).
    A file may go when its document's right ended more than every backup's life and a day ago, and the database holds none of
    its text."""
    from datetime import timedelta

    wait = timedelta(days=_backup_days() + 1)
    ended = {str(document): created for document, created in connection.execute(
        "SELECT x.document_id, u.created_at FROM carvis.brain_ended_documents AS x "
        "JOIN carvis.brain_updates AS u ON u.number = x.update_number").fetchall()}
    stored = set(_still_stored(connection))
    now, ready, waiting = _now(), [], []
    for item in register.items():
        if item.type != "entry" or item.document not in ended or not (register.files / f"{item.sha256}.json").exists():
            continue
        if item.document in stored or now - ended[item.document] <= wait:
            waiting.append((item, ended[item.document] + wait))
        else:
            ready.append(item)
    return ready, waiting


def erase(connection: Any, register: Register) -> str:
    """Delete the files that no restore can need any more, after marking them."""
    _in_step(connection, register)
    ready, waiting = _erasable(connection, register)
    for item in ready:
        register.erase(item)
    return "\n".join([*(f"erased {item.name}" for item in ready),
                      *(f"waits until {when:%Y-%m-%d %H:%M} UTC: {item.name}" for item, when in waiting)]
                     or ["nothing to erase"])


def _there(connection: Any, records: list[str]) -> bool:
    return connection.execute("SELECT count(*) FROM carvis.evidence_records WHERE id = ANY(%s::uuid[])",
                              (records,)).fetchone()[0] == len(records)


def recover(connection: Any, register: Register, path: Path) -> str:
    """Every record that is there goes into quarantine, and every lost one is given up by name. The pin must be removed."""
    state = _state(connection, register)
    if not state.missing:
        raise Refused("nothing is missing")
    value = _json(_bytes(path))
    given_up = value.get("given_up")
    if set(value) != {"schema", "given_up"} or value["schema"] != "carvis-given-up/1" or not isinstance(given_up, list) \
            or not all(isinstance(g, dict) and set(g) == {"record", "reason"} and isinstance(g["record"], str) for g in given_up):
        raise Refused("the file is not a carvis-given-up/1 file")
    if not connection.execute("SELECT pg_catalog.pg_has_role('carvis_reviewer', 'USAGE')").fetchone()[0]:
        raise Refused("only a reviewer recovers")
    contents = _contents(state, register)  # raises if the file of a lost update is missing: nobody knows what it decided
    # A record that a recovery gave up is named by no update before it that still counts. But if the database lacks that
    # recovery, this one takes its place and has to give the record up again.
    named = {d["record"] for update in contents for key in ("decisions", "records") for d in update.get(key, ()) if "record" in d}
    named |= {g["record"] for update in contents[len(contents) - len(state.missing):] for g in update.get("given_up", ())}
    records = {str(row.id): row.digest for row in connection.execute("SELECT id, digest FROM carvis.evidence_records").fetchall()}
    lost = named - set(records)
    if lost != {g["record"] for g in given_up}:
        raise Refused("; ".join([f"lost, and neither loaded again nor given up: {i}" for i in sorted(lost - {
            g["record"] for g in given_up})] + [f"given up, but not lost: {i}" for i in sorted({
                g["record"] for g in given_up} - lost)]))
    ended = _ended(contents) | {str(row[0]) for row in connection.execute(
        "SELECT document_id FROM carvis.brain_ended_documents").fetchall()}
    number, head, kind = state.newest
    after = len(state.items)
    if kind != "open":
        opened = update_text("open", number + 1, head)
        _add(connection, register, opened, after)
        number, head, after = number + 1, sha256(opened), after + 1
    data = update_text("recover", number + 1, head, given_up=given_up, ended_documents=sorted(ended),
                       records=[{"record": i, "digest": d} for i, d in sorted(records.items())])
    _add(connection, register, data, after)
    return f"{len(records)} records need a new review, {len(given_up)} were given up\n{_pin(data)}"


# --- check -----------------------------------------------------------------------------------------------------------

def _derived(record: Any) -> dict[str, Any]:
    """The columns that 0011 derives from the content."""
    evidence = parse(record.content)
    subject, fits = evidence.subject, evidence.applicability
    return {"digest": sha256(record.content.encode()), "kind": evidence.kind, "revision_id": evidence.source.revision_id,
            **{name: getattr(subject, name) for name in ("component", "operation", "property", "axle", "side", "level", "depth")},
            **{name: getattr(fits, name) for name in ("make", "model", "year_from", "year_to")},
            "procedure_key": getattr(evidence.body, "procedure_key", None)}


def _is_erased(content: str) -> bool:
    try:
        return json.loads(content).get("schema") == ERASED
    except (ValueError, AttributeError):
        return False


def _erased_faults(record: Any, links: list[Any], ended: bool) -> list[str]:
    """What can still be compared once the text is gone: the columns that find the record, and its requirements. Its digest
    cannot, since the content it covered is gone."""
    value = json.loads(record.content)
    subject, fits, source = value.get("subject") or {}, value.get("applicability") or {}, value.get("source") or {}
    wrong = [] if ended else ["document (its right has not ended)"]
    said = {"kind": value.get("kind"), "revision_id": source.get("revision_id"),
            **{name: subject.get(name) for name in ("component", "operation", "property", "axle", "side", "level", "depth")},
            **{name: fits.get(name) for name in ("make", "model", "year_from", "year_to")}}
    wrong += [name for name, want in said.items() if str(getattr(record, name)) != str(want) and not (
        getattr(record, name) is None and want is None)]
    if (record.procedure_key is not None) != (value.get("kind") in ("procedure", "procedure_step")) or (
            record.procedure_key is not None and not record.procedure_key.startswith("erased:")):
        wrong.append("procedure_key")
    if [(str(r.get("evidence_id")), r.get("role")) for r in value.get("requires", ())] != [(str(i), role) for i, role in links]:
        wrong.append("requirements")
    return wrong


def _faults(connection: Any, state: State) -> list[str]:
    """Everything that can be computed again from the rows: contents, heads, lookup columns, requirements and decisions."""
    found, previous = [], NOTHING
    for n, update in enumerate(state.stored, 1):
        value = json.loads(update.content)
        if (update.number, update.previous, update.kind, update.head) != (
                n, previous, value.get("kind"), sha256(update.content.encode())) or (
                value.get("number"), value.get("previous")) != (n, previous):
            found.append(f"update {update.number} does not fit its content or the update before it")
        previous = update.head
    records = connection.execute("SELECT r.*, v.document_id::text AS document FROM carvis.evidence_records AS r "
                                 "JOIN carvis.document_revisions AS v ON v.id = r.revision_id").fetchall()
    links: dict[Any, list[Any]] = {}
    for row in connection.execute("SELECT record_id, requires_id, role FROM carvis.evidence_dependencies "
                                  "ORDER BY record_id, ordinal").fetchall():
        links.setdefault(row.record_id, []).append((row.requires_id, row.role))
    ended_documents = {str(row[0]) for row in connection.execute("SELECT document_id FROM carvis.brain_ended_documents").fetchall()}
    for record in records:
        if _is_erased(record.content):
            wrong = _erased_faults(record, links.get(record.id, []), record.document in ended_documents)
            found += [f"record {record.id}: {name} differs from the erased content" for name in wrong]
            continue
        try:
            wrong = [name for name, value in _derived(record).items() if getattr(record, name) != value]
            if [(r.evidence_id, r.role) for r in parse(record.content).requires] != links.get(record.id, []):
                wrong.append("requirements")
        except EvidenceError:
            wrong = ["content"]
        found += [f"record {record.id}: {name} differs from the content" for name in wrong]
    document, digest = {str(r.id): r.document for r in records}, {str(r.id): r.digest for r in records}
    rows: dict[int, dict[str, tuple[Any, ...]]] = {}
    for d in connection.execute("SELECT * FROM carvis.brain_decisions ORDER BY record_id, version").fetchall():
        rows.setdefault(d.update_number, {})[str(d.record_id)] = (d.version, d.decision, d.reason, d.digest)
    versions: dict[str, int] = {}
    ended: dict[str, int] = {}
    for update in state.stored:
        value, actual = json.loads(update.content), rows.pop(update.number, {})
        want = {}
        for d in value.get("decisions", ()):
            if d["decision"] == "end_rights":
                # Every record of it that had a decision; one that had none may have been loaded later.
                want |= {i: ("end_rights", "rights", digest[i]) for i, of in document.items()
                         if of == d["document"] and (i in versions or i in actual)}
                ended[d["document"]] = update.number
            else:
                want[d["record"]] = (d["decision"], d.get("reason"), d["digest"])
        for r in value.get("records", ()):
            want[r["record"]] = ("recover", "rights" if document.get(r["record"]) in value["ended_documents"] else None, r["digest"])
        for name in value.get("ended_documents", ()):
            ended.setdefault(name, update.number)
        for record in sorted(want.keys() | actual.keys()):
            expected = (versions.get(record, 0) + 1, *want[record]) if record in want else None
            if actual.get(record) != expected:
                found.append(f"update {update.number}: the decision about record {record} differs")
            versions[record] = versions.get(record, 0) + 1
    found += [f"a decision of update {number}, which is not there" for number in rows]
    if {(str(row.document_id), row.update_number) for row in connection.execute(
            "SELECT document_id, update_number FROM carvis.brain_ended_documents").fetchall()} != set(ended.items()):
        found.append("the documents whose right has ended differ from the updates")
    return found


def check(connection: Any, register: Register) -> tuple[bool, str]:
    """(Is everything as the list says, what to report)."""
    state = _state(connection, register)
    try:
        wrong = _faults(connection, state)
    except (ValueError, KeyError, TypeError, AttributeError):  # changed by hand into something that is no update at all
        return False, "PROBLEM the content of an update is not that of an update"
    contents, lost = None, _given_up(connection, state, register)
    for item in state.items:
        if item in lost or register.is_erased(item):
            continue
        try:
            register.read(item)
        except RegisterError as error:
            wrong.append(str(error))
    wrong += [f"the database lacks {item.name}" for item in state.missing]
    if not state.missing:
        wrong += [f"the database still holds text of document {document}, whose right has ended"
                  for document in _still_stored(connection)]
        try:
            ready, _ = _erasable(connection, register)
        except UsageError as error:
            ready, wrong = [], [*wrong, str(error)]
        wrong += [f"the register still holds the text of {item.name}, whose right has ended; run `erase`" for item in ready]
    try:
        contents = _contents(state, register)
    except RegisterError:
        pass  # reported above
    if contents is not None:
        ended, given_up = _ended(contents), {g["record"] for update in contents for g in update.get("given_up", ())}
        for item in state.items:
            if item.type == "entry" and item.document not in ended:
                try:
                    records = [str(record.id) for record in _entry(register, item).records]
                except RegisterError:
                    continue
                if not set(records) <= given_up and not _there(connection, records):
                    wrong.append(f"the database lacks rows of {item.name}")
    number, head, kind = state.newest
    lines = [f"database: update {number}" + (f" ({kind}), head {head}" if number else ""), *(f"PROBLEM {text}" for text in wrong),
             *(f"lost before the last recovery: {item.name}" for item in lost)]
    if not wrong:
        last = state.chain[-1] if state.chain else None
        lines.append("no update yet" if last is None else "a window is open: no technical answer is given" if kind == "open"
                     else f"{_pin(register.read(last))}" + ("" if register.is_done(last) else " (not reported as done)"))
    return not wrong, "\n".join(lines)


# --- Commands --------------------------------------------------------------------------------------------------------

def _bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise UsageError(f"The input file cannot be read ({type(error).__name__}).") from None


def _json(data: bytes) -> dict[str, Any]:
    try:
        value = json.loads(data, object_pairs_hook=entries._unique)
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise Refused("the file is not one JSON object in UTF-8 with unique keys")
    return value


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m brain.updates")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("review").add_argument("records", nargs="*")
    command = commands.add_parser("prepare")
    command.add_argument("draft", type=Path)
    command.add_argument("file", type=Path)
    for name in ("open", "pin", "check", "replay", "erase"):
        commands.add_parser(name)
    for name in ("apply", "load", "recover"):
        command = commands.add_parser(name)
        command.add_argument("file", type=Path)
    command.add_argument("--pin-removed", action="store_true", required=True, help="no running copy of the app has a pin")
    commands.add_parser("finish").add_argument("--pin", required=True, help="what the host shows for every running copy")
    return parser.parse_args(argv)


def run(argv: list[str] | None = None) -> tuple[bool, str]:
    a = _arguments(argv)
    register = from_environment()
    with _database() as connection:
        if a.command in WRITING:
            _alone(connection)
        if a.command == "check":
            return check(connection, register)
        return True, {
            "review": lambda: review(connection, register, a.records),
            "prepare": lambda: prepare(connection, register, a.draft, a.file),
            "open": lambda: open_window(connection, register),
            "apply": lambda: apply(connection, register, a.file),
            "pin": lambda: pin(connection, register),
            "finish": lambda: finish(connection, register, a.pin),
            "load": lambda: load(connection, register, a.file),
            "replay": lambda: replay(connection, register),
            "recover": lambda: recover(connection, register, a.file),
            "erase": lambda: erase(connection, register),
        }[a.command]()


def main(argv: list[str] | None = None) -> int:
    try:
        good, text = run(argv)
    except (Refused, RegisterError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    except UsageError as error:
        print(error, file=sys.stderr)
        return 2
    print(text)
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
