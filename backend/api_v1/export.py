"""``GET /v1/me/export``: everything the server holds about the caller, as one JSON document (M2 B8d).

Contract: ``docs/architecture/05-api-v1.md`` (provisional); design: the B8 design note, sections 2 and 3.

**Authority.** The verified caller only: user-scoped, ``X-Workspace-Id`` is ignored. Every statement filters by the caller,
and row-level security is the second layer. Of a shop, the document holds its name, the caller's role, the caller's own
conversations there, and the snapshots the caller confirmed or used; not the shop's vehicles.

**One moment.** All statements run in one read-only REPEATABLE READ transaction, so nothing that is committed, deleted or
purged meanwhile can make the document inconsistent.

**No size limit.** Rows are read in batches and written, compressed, to a temporary file without a name, which is gone when
it is closed or the process ends. The transaction ends before the first byte is sent, so a slow phone holds no database
connection. If the time, the disk or the database fails first, the answer is 503 ``export_failed``, never part of a document.

One document is built at a time in the process. Logs carry the event name, the size and the elapsed time only.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import tempfile
import time
import uuid
import zlib
from typing import IO, Iterator

from fastapi import Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import text

from api_v1.auth import Caller, current_caller, tenant
from api_v1.errors import RATE_LIMITED, SERVICE_UNAVAILABLE, ApiError, ErrorEnvelope
from api_v1.history import (_SIMULATED, DELIVERY_COLUMNS, EvidenceItem, FeedbackView, Turn, _snapshot, _turn_fields,
                            evidence_status)
from api_v1.routes import Workspace, router, utc_timestamp
from api_v1.vehicles import VEHICLE_COLUMNS, Snapshot, Vehicle, _vehicle
from log_config import log_event

logger = logging.getLogger("carvis.v1")

DEADLINE_SECONDS = 300.0
BATCH_ROWS = 500
CHUNK_BYTES = 64 * 1024
RETRY_AFTER_SECONDS = 30
FIRST = uuid.UUID(int=0)  # below every ID

# --- statements (module constants; the isolation tests run exactly these). Lists are read in ID order. --------------

PROFILE = "SELECT u.id, u.email, u.display_name, u.created_at, now() AS exported_at FROM carvis.users AS u WHERE u.id = :u"
_PERSONAL = "(SELECT w.id FROM carvis.workspaces AS w WHERE w.personal_owner_user_id = :u)"
WORKSPACES = ("SELECT w.id, w.kind, w.name, m.role, w.created_at, m.created_at AS member_since "
              "FROM carvis.memberships AS m JOIN carvis.workspaces AS w ON w.id = m.workspace_id "
              "WHERE m.user_id = :u AND w.id > :after ORDER BY w.id LIMIT :rows")
VEHICLES = (f"SELECT {VEHICLE_COLUMNS} FROM carvis.vehicles WHERE workspace_id = {_PERSONAL} AND id > :after "
            "ORDER BY id LIMIT :rows")
SNAPSHOTS = ("SELECT s.id, s.id AS snapshot_id, s.workspace_id, s.vehicle_id, s.vehicle_version, s.schema_version, "
             "s.config, s.config_hash, s.source, s.confirmed_at, s.confirmed_by = :u AS confirmed_by_you "
             f"FROM carvis.vehicle_snapshots AS s WHERE (s.workspace_id = {_PERSONAL} OR s.confirmed_by = :u "
             "OR EXISTS (SELECT 1 FROM carvis.conversations AS c WHERE c.vehicle_snapshot_id = s.id "
             "AND c.workspace_id = s.workspace_id AND c.user_id = :u)) AND s.id > :after ORDER BY s.id LIMIT :rows")
CONVERSATIONS = ("SELECT c.id, c.workspace_id, c.vehicle_snapshot_id, c.created_at, c.last_activity_at, c.ended_at, "
                 "c.end_reason, c.work_component, c.work_operation, c.work_spec_type, c.pending_question, "
                 f"c.grounded_turn_id, c.visual_hypothesis, {_SIMULATED.format(alias='c')} FROM carvis.conversations AS c "
                 "WHERE c.user_id = :u AND c.id > :after ORDER BY c.id LIMIT :rows")
CALLS = ("SELECT k.id, k.conversation_id, k.generation, k.status, k.vapi_call_id, k.created_at, k.bind_expires_at, "
         "k.bound_at, k.live_until, k.ended_at, k.end_reason FROM carvis.calls AS k "
         "JOIN carvis.conversations AS c ON c.id = k.conversation_id AND c.workspace_id = k.workspace_id "
         "WHERE c.user_id = :u AND k.id > :after ORDER BY k.id LIMIT :rows")
TURNS = ("SELECT t.id, t.conversation_id, t.call_id, t.seq, t.tool_call_id, t.created_at, t.outcome, t.refusal_reason, "
         f"t.question_text, t.answer_text, t.latency_ms, {DELIVERY_COLUMNS}, {_SIMULATED.format(alias='t')} "
         "FROM carvis.turns AS t "
         "JOIN carvis.conversations AS c ON c.id = t.conversation_id AND c.workspace_id = t.workspace_id "
         "WHERE c.user_id = :u AND t.id > :after ORDER BY t.id LIMIT :rows")
EVIDENCE = ("SELECT e.turn_id, e.ordinal, e.evidence_id, e.state_version, "
            f"{_SIMULATED.format(alias='e')} FROM carvis.evidence_references AS e "
            "JOIN carvis.conversations AS c ON c.id = e.conversation_id AND c.workspace_id = e.workspace_id "
            "WHERE e.turn_id = ANY(:ids) AND c.user_id = :u ORDER BY e.turn_id, e.ordinal")
FEEDBACK = ("SELECT f.turn_id, f.id, f.kind, f.comment, f.created_at FROM carvis.feedback AS f "
            "WHERE f.turn_id = ANY(:ids) AND f.user_id = :u")


# --- models -------------------------------------------------------------------------------------------

class ExportProfile(BaseModel):
    id: uuid.UUID
    email: str | None
    display_name: str | None
    created_at: str


class ExportWorkspace(Workspace):
    member_since: str


class ExportSnapshot(Snapshot):
    workspace_id: uuid.UUID
    confirmed_by_you: bool


class ExportConversation(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    vehicle_snapshot_id: uuid.UUID
    created_at: str
    last_activity_at: str
    ended_at: str | None
    end_reason: str | None
    work_component: str | None
    work_operation: str | None
    work_spec_type: str | None
    pending_question: str | None
    grounded_turn_id: uuid.UUID | None
    visual_hypothesis: dict | None
    simulated: bool  # a conversation of a synthetic workspace (Stage S, B7f)


class ExportCall(BaseModel):
    id: uuid.UUID
    conversation_id: uuid.UUID
    generation: int
    status: str
    vapi_call_id: str | None
    created_at: str
    bind_expires_at: str | None
    bound_at: str | None
    live_until: str | None
    ended_at: str | None
    end_reason: str | None


class ExportTurn(Turn):
    evidence: list[EvidenceItem]  # as recorded; the provenance of turn reads (M4-2) is not the caller's data
    call_id: uuid.UUID
    seq: int
    tool_call_id: str
    latency_ms: int | None


class Export(BaseModel):
    exported_at: str
    profile: ExportProfile
    workspaces: list[ExportWorkspace]
    vehicles: list[Vehicle]
    snapshots: list[ExportSnapshot]
    conversations: list[ExportConversation]
    calls: list[ExportCall]
    turns: list[ExportTurn]


# --- rows to items ------------------------------------------------------------------------------------

def _plain(model: type[BaseModel]):
    """The item whose fields are the row's columns, with timestamps in the ``/v1`` form."""
    def item(row) -> BaseModel:
        return model(**{name: utc_timestamp(value) if hasattr(value, "tzinfo") else value
                        for name, value in row._mapping.items()})
    return item


def _snapshot_item(row) -> ExportSnapshot:
    return ExportSnapshot(**_snapshot(row).model_dump(), workspace_id=row.workspace_id,
                          confirmed_by_you=row.confirmed_by_you)


def _turn_item(evidence: dict, feedback: dict):
    def item(row) -> ExportTurn:
        return ExportTurn(**_turn_fields(row, evidence, feedback), call_id=row.call_id, seq=row.seq,
                          tool_call_id=row.tool_call_id, latency_ms=row.latency_ms)
    return item


async def _turns_with_details(session, user: uuid.UUID, rows):
    params = {"ids": [row.id for row in rows], "u": user}
    evidence: dict[uuid.UUID, list[EvidenceItem]] = {}
    for row in (await session.execute(text(EVIDENCE), params)).all():
        evidence.setdefault(row.turn_id, []).append(EvidenceItem(
            ordinal=row.ordinal, evidence_id=row.evidence_id, version=row.state_version, status=evidence_status(row.simulated)))
    feedback = {row.turn_id: FeedbackView(id=row.id, kind=row.kind, comment=row.comment,
                                          created_at=utc_timestamp(row.created_at))
                for row in (await session.execute(text(FEEDBACK), params)).all()}
    return _turn_item(evidence, feedback)


LISTS = (("workspaces", WORKSPACES, _plain(ExportWorkspace)), ("vehicles", VEHICLES, _vehicle),
         ("snapshots", SNAPSHOTS, _snapshot_item), ("conversations", CONVERSATIONS, _plain(ExportConversation)),
         ("calls", CALLS, _plain(ExportCall)), ("turns", TURNS, None))


# --- the document -------------------------------------------------------------------------------------

class _Document:
    """The compressed document in ``file``. Its methods run in a thread: compressing and writing would block others."""

    def __init__(self, file: IO[bytes]) -> None:
        self._file, self._gzip = file, zlib.compressobj(wbits=31)

    def write(self, value: str) -> None:
        self._file.write(self._gzip.compress(value.encode("utf-8")))

    def write_items(self, rows, item, first: bool) -> None:
        items = ",".join(item(row).model_dump_json() for row in rows)
        self.write(items if first or not items else "," + items)

    def finish(self) -> int:
        self._file.write(self._gzip.flush())
        size = self._file.tell()
        self._file.seek(0)  # also writes what is still buffered, so a full disk shows here
        return size


async def _write(session, user: uuid.UUID, document: _Document) -> int:
    profile = (await session.execute(text(PROFILE), {"u": user})).one()
    person = ExportProfile(id=profile.id, email=profile.email, display_name=profile.display_name,
                           created_at=utc_timestamp(profile.created_at))
    document.write(f'{{"exported_at":"{utc_timestamp(profile.exported_at)}","profile":{person.model_dump_json()}')
    for name, statement, item in LISTS:
        document.write(f',"{name}":[')
        after = FIRST
        while True:
            rows = (await session.execute(text(statement), {"u": user, "after": after, "rows": BATCH_ROWS})).all()
            view = item or await _turns_with_details(session, user, rows)
            await asyncio.to_thread(document.write_items, rows, view, after == FIRST)
            if len(rows) < BATCH_ROWS:
                break
            after = rows[-1].id
        document.write("]")
    document.write("}")
    return await asyncio.to_thread(document.finish)


async def _build(request: Request, caller: Caller) -> tuple[IO[bytes], int]:
    """The finished document and its size. The database transaction is over when this returns."""
    file = tempfile.TemporaryFile()
    try:
        async with tenant(request, caller, snapshot=True) as session:
            size = await _write(session, caller.user.user_id, _Document(file))
        return file, size
    except BaseException:
        with contextlib.suppress(OSError):  # on a full disk, closing fails again on what is still buffered
            file.close()
        raise


def _chunks(file: IO[bytes]) -> Iterator[bytes]:
    with file:
        while chunk := file.read(CHUNK_BYTES):
            yield chunk


@router.get("/me/export", response_model=Export, operation_id="export_me", summary="Everything held about the caller",
            responses={401: {"model": ErrorEnvelope, "description": "Missing or unacceptable credentials"},
                       429: {"model": ErrorEnvelope, "description": "More than 2 exports in a minute"},
                       500: {"model": ErrorEnvelope, "description": "Unexpected error"},
                       503: {"model": ErrorEnvelope, "description": "Temporarily unavailable (retryable); with "
                                                                    "`Retry-After` while another export is built"}},
            description="One JSON document that shows one moment, always sent with `Content-Encoding: gzip`. It has no "
                        "size limit, and the server takes up to 5 minutes before the first byte. Lists are in ID order.")
async def export_me(request: Request, caller: Caller = Depends(current_caller)) -> StreamingResponse:
    started = time.monotonic()
    runtime = caller.runtime
    if runtime.export_running.locked():
        raise ApiError(SERVICE_UNAVAILABLE, "export_busy", {"retry-after": str(RETRY_AFTER_SECONDS)})
    if not runtime.export_limit.admit(caller.user.user_id):
        raise ApiError(RATE_LIMITED, "export_rate_limited")
    async with runtime.export_running:
        request.state.v1_deadline = asyncio.get_running_loop().time() + DEADLINE_SECONDS
        try:
            file, size = await _build(request, caller)
        except (ApiError, OSError) as exc:  # the time, the database or the disk
            raise ApiError(SERVICE_UNAVAILABLE, "export_failed") from exc
    log_event(logger, logging.INFO, "account_export", outcome="exported", bytes=size,
              elapsed_ms=round((time.monotonic() - started) * 1000))
    return StreamingResponse(_chunks(file), media_type="application/json",
                             headers={"content-encoding": "gzip", "content-length": str(size)})
