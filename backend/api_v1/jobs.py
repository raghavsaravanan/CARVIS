"""Shop jobs (work orders) and observations (M4-8a, ADR-0012; contract: ``docs/architecture/05-api-v1.md``, "Jobs").

**Authority.** The verified caller and its own membership of the job's shop, never an ID from the body: a path names
the shop, job, observation or vehicle, and the caller's role there decides. A manager is an ``owner`` or ``admin``; a
technician is a ``member``. Every statement repeats the read rule in the application (:data:`READABLE`: a job assigned
to the caller, or any job of a shop it manages), and row-level security (migration 0021) is the second layer. Unknown,
malformed, unreadable and other shops' IDs answer the same 404; a job the caller may read but not change answers 403.

**Who may do what** (ADR-0012). Create: a manager, with any active member or nobody as assignee; a technician, always
for itself, whatever the body says. Assign and cancel: a manager; a technician may also cancel a job it created, while it
is scheduled and assigned to it. Start: the assignee, with a confirmed snapshot of the job's vehicle at its current
version. Complete (``confirmed: true``, an optional summary) and reopen: the assignee or a manager. Observations: sent by
the assignee of an in-progress job, read with the job, acknowledged by a manager, once. A manager never reaches a
conversation or a transcript here: no route reads one.

**Writes.** Each is one transaction: the job row locked (``FOR UPDATE``), the version compared (409
``job_version_conflict``), the change, and its ``work_order_events`` row. The database sets the times, ``completed_by``
and ``version`` (``work_orders_guard``) and refuses a stale or foreign snapshot, an archived vehicle and an inactive
assignee; those refusals are mapped by constraint name. Creates take an ``Idempotency-Key`` (as ``api_v1.vehicles``).
Every write counts against the caller's per-minute job limit (429); a replayed create does not.

**Reads.** ``simulated`` is the shop's immutable ``synthetic`` marker, read in the same statement. An observation's text
is null with ``text_available: false`` once its author's account was purged (ADR-0012, "Retention and deletion"). A
completion summary is optional, so a null one does not say whether it was removed.

Logs carry the event name, the action, a fixed outcome and the elapsed time only.
"""
from __future__ import annotations

import logging
import time
import uuid
from typing import Literal

from fastapi import Depends, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from typing_extensions import Annotated

from api_v1.auth import Caller, current_caller, tenant
from api_v1.errors import (ASSIGNEE_INVALID, FORBIDDEN, JOB_STATE_CONFLICT, JOB_VERSION_CONFLICT, NOT_FOUND,
                           RATE_LIMITED, SNAPSHOT_MISMATCH, SNAPSHOT_STALE, VALIDATION_FAILED, VEHICLE_ARCHIVED, ApiError,
                           ErrorEnvelope)
from api_v1.routes import DEFAULT_LIMIT, MAX_LIMIT, decode_cursor, encode_cursor, router, utc_timestamp
from api_v1.vehicles import (UUID_PATTERN, Text, Version, _canonical_list_query, _idempotent, _savepoint, _sqlstate,
                             _visible_vehicle, _workspace, idempotency_header, workspace_header)
from log_config import log_event

logger = logging.getLogger("carvis.v1")
MANAGERS = ("owner", "admin")
UUID_TEXT = r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$"

# --- statements ------------------------------------------------------------------------------------------------------

# The caller's own membership of a shop (memberships_self shows only the caller's rows).
SHOP = ("SELECT w.kind, w.synthetic, m.role FROM carvis.memberships AS m JOIN carvis.workspaces AS w "
        "ON w.id = m.workspace_id WHERE m.user_id = :u AND m.workspace_id = :ws")
_JOB_COLUMNS = ("j.id, j.workspace_id, j.vehicle_id, j.vehicle_snapshot_id, j.title, j.reference, j.assignee_user_id, "
                "j.status, j.created_by, j.created_at, j.started_at, j.completed_at, j.completed_by, j.completion_summary, "
                "j.version, w.synthetic AS simulated, m.role")
_JOB_FROM = ("FROM carvis.work_orders AS j JOIN carvis.workspaces AS w ON w.id = j.workspace_id "
             "JOIN carvis.memberships AS m ON m.workspace_id = j.workspace_id AND m.user_id = :u")
# The application's read rule, the same as the row policy work_orders_read.
READABLE = "(j.assignee_user_id = :u OR m.role IN ('owner', 'admin'))"
GET_JOB = f"SELECT {_JOB_COLUMNS} {_JOB_FROM} WHERE j.id = :id AND {READABLE}"
LOCK_JOB = GET_JOB + " FOR UPDATE OF j"
LIST_JOBS = f"SELECT {_JOB_COLUMNS} {_JOB_FROM} WHERE j.workspace_id = :ws AND {READABLE}{{after}} ORDER BY j.id LIMIT :rows"
VEHICLE_JOBS = (f"SELECT {_JOB_COLUMNS} {_JOB_FROM} WHERE j.workspace_id = :ws AND j.vehicle_id = :vehicle "
                f"AND j.status = 'completed' AND {READABLE}{{after}} ORDER BY j.id LIMIT :rows")
INSERT_JOB = ("INSERT INTO carvis.work_orders (workspace_id, vehicle_id, title, reference, assignee_user_id, created_by) "
              "VALUES (:ws, :vehicle, :title, :reference, :assignee, :u) RETURNING id")
INSERT_EVENT = ("INSERT INTO carvis.work_order_events (workspace_id, work_order_id, kind, actor_user_id, observation_id) "
                "VALUES (:ws, :job, :kind, :u, :observation)")
_OBSERVATION_COLUMNS = ("o.id, o.workspace_id, o.work_order_id, o.author_user_id, o.text, o.created_at, o.acknowledged_by, "
                        "o.acknowledged_at, w.synthetic AS simulated, m.role")
_OBSERVATION_FROM = ("FROM carvis.observations AS o JOIN carvis.work_orders AS j ON j.id = o.work_order_id "
                     "AND j.workspace_id = o.workspace_id JOIN carvis.workspaces AS w ON w.id = o.workspace_id "
                     "JOIN carvis.memberships AS m ON m.workspace_id = o.workspace_id AND m.user_id = :u")
GET_OBSERVATION = f"SELECT {_OBSERVATION_COLUMNS} {_OBSERVATION_FROM} WHERE o.id = :id AND {READABLE}"
LIST_OBSERVATIONS = (f"SELECT {_OBSERVATION_COLUMNS} {_OBSERVATION_FROM} WHERE j.id = :job AND {READABLE}{{after}} "
                     "ORDER BY o.id LIMIT :rows")
INSERT_OBSERVATION = ("INSERT INTO carvis.observations (workspace_id, work_order_id, author_user_id, text) "
                      "VALUES (:ws, :job, :u, :text) RETURNING id")
# Only an unacknowledged one (the row policy says the same): a concurrent acknowledgment wins, and this one adds nothing.
ACKNOWLEDGE = ("UPDATE carvis.observations AS o SET acknowledged_by = :u WHERE o.id = :id AND o.acknowledged_by IS NULL "
               "RETURNING o.id")

# A database refusal (constraint name) -> the answer. Anything else stays a database error (503).
REFUSALS = {
    "work_orders_vehicle_fk": (NOT_FOUND, "vehicle_not_found"),
    "work_orders_vehicle_active": (VEHICLE_ARCHIVED, "vehicle_archived"),
    "work_orders_assignee_active": (ASSIGNEE_INVALID, "assignee_invalid"),
    "work_orders_snapshot_vehicle": (SNAPSHOT_MISMATCH, "snapshot_mismatch"),
    "work_orders_snapshot_current": (SNAPSHOT_STALE, "snapshot_stale"),
    "work_orders_transition": (JOB_STATE_CONFLICT, "job_state_conflict"),
}

_ERRORS = {401: {"model": ErrorEnvelope, "description": "Missing or unacceptable credentials"},
           404: {"model": ErrorEnvelope, "description": "Not a job, shop or observation the caller may read (one answer)"},
           422: {"model": ErrorEnvelope, "description": "Invalid parameters or body"},
           500: {"model": ErrorEnvelope, "description": "Unexpected error"},
           503: {"model": ErrorEnvelope, "description": "Temporarily unavailable (retryable)"}}
_WRITE = {**_ERRORS, 403: {"model": ErrorEnvelope, "description": "The caller's role does not allow this"},
          409: {"model": ErrorEnvelope, "description": "job_version_conflict, job_state_conflict, snapshot_stale, "
                                                       "snapshot_mismatch or vehicle_archived"},
          429: {"model": ErrorEnvelope, "description": "Too many job writes"}}


# --- models ----------------------------------------------------------------------------------------------------------

class Job(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    vehicle_id: uuid.UUID
    vehicle_snapshot_id: uuid.UUID | None
    title: str
    reference: str | None
    assignee_user_id: uuid.UUID | None
    status: Literal["scheduled", "in_progress", "completed", "cancelled"]
    created_by: uuid.UUID
    created_at: str
    started_at: str | None
    completed_at: str | None
    completed_by: uuid.UUID | None
    completion_summary: str | None
    version: int
    simulated: bool  # the shop's synthetic marker (D-20): a simulated job, never synchronized anywhere


class JobPage(BaseModel):
    items: list[Job]
    next_cursor: str | None


class Observation(BaseModel):
    id: uuid.UUID
    work_order_id: uuid.UUID
    author_user_id: uuid.UUID
    text: str | None
    text_available: bool  # false once the author's account was purged
    created_at: str
    acknowledged_by: uuid.UUID | None
    acknowledged_at: str | None
    simulated: bool


class ObservationPage(BaseModel):
    items: list[Observation]
    next_cursor: str | None


_STRICT = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
Title = Annotated[Text, Field(min_length=1, max_length=120)]
Reference = Annotated[Text, Field(min_length=1, max_length=40)]
Summary = Annotated[Text, Field(min_length=1, max_length=1000)]
ObservationText = Annotated[Text, Field(min_length=1, max_length=500)]
Id = Annotated[str, Field(pattern=UUID_TEXT)]


class JobCreate(BaseModel):
    model_config = _STRICT
    vehicle_id: Id
    title: Title
    reference: Reference | None = None
    assignee_user_id: Id | None = Field(None, description="A manager's choice; a technician's job is always its own.")


class JobPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True,
                              json_schema_extra={"oneOf": [{"required": ["assignee_user_id"]}, {"required": ["status"]}]})
    version: Version
    assignee_user_id: Id | None = Field(None, description="Assign (or null: unassign). Managers only.")
    status: Literal["cancelled"] = Field(None, description="Cancel the job.")


class JobStart(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Version
    vehicle_snapshot_id: Id = Field(description="A confirmed snapshot of the job's vehicle at its current version.")


class JobComplete(BaseModel):
    model_config = _STRICT
    version: Version
    confirmed: Literal[True] = Field(description="The person completing the job confirmed it; anything else is 422.")
    summary: Summary | None = None


class VersionOnly(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Version


class ObservationCreate(BaseModel):
    model_config = _STRICT
    text: ObservationText


# --- helpers ---------------------------------------------------------------------------------------------------------

def _stamp(value) -> str | None:
    return utc_timestamp(value) if value is not None else None


def _job(row) -> Job:
    return Job(id=row.id, workspace_id=row.workspace_id, vehicle_id=row.vehicle_id,
               vehicle_snapshot_id=row.vehicle_snapshot_id, title=row.title, reference=row.reference,
               assignee_user_id=row.assignee_user_id, status=row.status, created_by=row.created_by,
               created_at=utc_timestamp(row.created_at), started_at=_stamp(row.started_at),
               completed_at=_stamp(row.completed_at), completed_by=row.completed_by,
               completion_summary=row.completion_summary, version=row.version, simulated=row.simulated)


def _observation(row) -> Observation:
    return Observation(id=row.id, work_order_id=row.work_order_id, author_user_id=row.author_user_id, text=row.text,
                       text_available=row.text is not None, created_at=utc_timestamp(row.created_at),
                       acknowledged_by=row.acknowledged_by, acknowledged_at=_stamp(row.acknowledged_at),
                       simulated=row.simulated)


def _id(raw: str, reason: str) -> uuid.UUID:
    """A path ID, or 404: a malformed one names nothing of the caller's."""
    if not UUID_PATTERN.fullmatch(raw.lower()):
        raise ApiError(NOT_FOUND, reason)
    return uuid.UUID(raw.lower())


def _logged(action: str, outcome: str, started: float) -> None:
    log_event(logger, logging.INFO, "job_write", stage=action, outcome=outcome,
              elapsed_ms=round((time.monotonic() - started) * 1000))


def _admit(caller: Caller, action: str, started: float) -> None:
    if not caller.runtime.job_limit.admit(caller.user.user_id):
        _logged(action, "rate_limited", started)
        raise ApiError(RATE_LIMITED, "job_rate_limited")


def _manager(row) -> bool:
    return row.role in MANAGERS


async def _shop(session, caller: Caller, workspace: uuid.UUID):
    """The caller's membership of a shop, or 404 (not a member, or a personal workspace)."""
    row = (await session.execute(text(SHOP), {"u": caller.user.user_id, "ws": workspace})).first()
    if row is None or row.kind != "shop":
        raise ApiError(NOT_FOUND, "workspace_not_found")
    return row


async def _locked_job(session, caller: Caller, job: uuid.UUID):
    row = (await session.execute(text(LOCK_JOB), {"id": job, "u": caller.user.user_id})).first()
    if row is None:
        raise ApiError(NOT_FOUND, "job_not_found")
    return row


def _check_version(row, version: int) -> None:
    if row.version != version:
        raise ApiError(JOB_VERSION_CONFLICT, "version_conflict")


async def _write(session, statement: str, params: dict):
    """One write in a SAVEPOINT; a refusal the API knows becomes its answer."""
    result, error = await _savepoint(session, statement, params)
    if error is not None:
        _, constraint = _sqlstate(error)
        if constraint in REFUSALS:
            code, reason = REFUSALS[constraint]
            raise ApiError(code, reason) from None
        raise error
    return result


async def _event(session, caller: Caller, workspace, job, kind: str, observation=None) -> None:
    await session.execute(text(INSERT_EVENT), {"ws": workspace, "job": job, "kind": kind, "u": caller.user.user_id,
                                               "observation": observation})


async def _reread(session, caller: Caller, job) -> Job:
    return _job((await session.execute(text(GET_JOB), {"id": job, "u": caller.user.user_id})).one())


async def _change(session, caller: Caller, row, kind: str, assignments: str, params: dict) -> Job:
    """Update the locked job, append its event, answer its new state."""
    await _write(session, f"UPDATE carvis.work_orders AS j SET {assignments} WHERE j.id = :id",
                 {**params, "id": row.id})
    await _event(session, caller, row.workspace_id, row.id, kind)
    return await _reread(session, caller, row.id)


def _page(rows, limit: int, convert):
    page = rows[:limit]
    return [convert(r) for r in page], (encode_cursor(page[-1].id) if len(rows) > limit else None)


def _list_params(cursor: str | None, limit: int, params: dict) -> tuple[str, dict]:
    if cursor is None:
        return "", {**params, "rows": limit + 1}
    return " AND {alias}.id > :after", {**params, "rows": limit + 1, "after": decode_cursor(cursor)}


# --- routes ----------------------------------------------------------------------------------------------------------

@router.get("/workspaces/{workspace_id}/jobs", response_model=JobPage, responses=_ERRORS, operation_id="list_jobs",
            summary="The shop's jobs the caller may read",
            description="A manager reads every job of the shop; a technician only the jobs assigned to it.")
async def list_jobs(workspace_id: str, request: Request, caller: Caller = Depends(current_caller),
                    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
                    cursor: str | None = Query(None, max_length=64)) -> JobPage:
    _canonical_list_query(request)
    workspace = _id(workspace_id, "workspace_not_found")
    after, params = _list_params(cursor, limit, {"ws": workspace, "u": caller.user.user_id})
    async with tenant(request, caller) as session:
        await _shop(session, caller, workspace)
        rows = (await session.execute(text(LIST_JOBS.format(after=after.format(alias="j"))), params)).all()
    items, next_cursor = _page(rows, limit, _job)
    return JobPage(items=items, next_cursor=next_cursor)


@router.post("/workspaces/{workspace_id}/jobs", status_code=201, response_model=Job, responses=_WRITE,
             dependencies=[Depends(idempotency_header)], operation_id="create_job", summary="Create a job",
             description="A manager may assign it to any active member, or to nobody. A technician's job is always "
                         "assigned to itself, whatever `assignee_user_id` says. The job starts `scheduled`.")
async def create_job(workspace_id: str, body: JobCreate, request: Request, caller: Caller = Depends(current_caller)):
    started = time.monotonic()
    workspace = _id(workspace_id, "workspace_not_found")
    user = caller.user.user_id
    async with tenant(request, caller) as session:
        shop = await _shop(session, caller, workspace)
        assignee = (uuid.UUID(body.assignee_user_id) if body.assignee_user_id else None) if _manager(shop) else user
        written = {"vehicle_id": str(uuid.UUID(body.vehicle_id)), "title": body.title, "reference": body.reference,
                   "assignee_user_id": str(assignee) if assignee else None}
        async with _idempotent(request, session, workspace, caller, "create_work_order", {}, written) as slot:
            if slot is not None and slot.replay is not None:
                _logged("create", "replayed", started)
                return slot.replay
            _admit(caller, "create", started)
            result = await _write(session, INSERT_JOB, {"ws": workspace, "vehicle": uuid.UUID(body.vehicle_id),
                                                        "title": body.title, "reference": body.reference,
                                                        "assignee": assignee, "u": user})
            job = result.one().id
            await _event(session, caller, workspace, job, "created")
            created = await _reread(session, caller, job)
            if slot is not None:
                await slot.complete(201, created)
    _logged("create", "done", started)
    return JSONResponse(jsonable_encoder(created), status_code=201)


@router.get("/jobs/{job_id}", response_model=Job, responses=_ERRORS, operation_id="get_job", summary="One job")
async def get_job(job_id: str, request: Request, caller: Caller = Depends(current_caller)) -> Job:
    job = _id(job_id, "job_not_found")
    async with tenant(request, caller) as session:
        row = (await session.execute(text(GET_JOB), {"id": job, "u": caller.user.user_id})).first()
    if row is None:
        raise ApiError(NOT_FOUND, "job_not_found")
    return _job(row)


@router.patch("/jobs/{job_id}", response_model=Job, responses=_WRITE, operation_id="update_job",
              summary="Assign or cancel a job, at the version the caller saw",
              description="Exactly one of `assignee_user_id` (managers; null unassigns) and `status: cancelled` (managers, "
                          "or the technician who created a scheduled job assigned to it).")
async def update_job(job_id: str, body: JobPatch, request: Request, caller: Caller = Depends(current_caller)) -> Job:
    started = time.monotonic()
    job = _id(job_id, "job_not_found")
    sent = body.model_fields_set - {"version"}
    if len(sent) != 1 or ("status" in sent and body.status is None):
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    _admit(caller, "update", started)
    user = caller.user.user_id
    async with tenant(request, caller) as session:
        row = await _locked_job(session, caller, job)
        if "assignee_user_id" in sent:
            if not _manager(row):
                raise ApiError(FORBIDDEN, "not_manager")
            _check_version(row, body.version)
            if row.status not in ("scheduled", "in_progress"):
                raise ApiError(JOB_STATE_CONFLICT, "job_state_conflict")
            assignee = uuid.UUID(body.assignee_user_id) if body.assignee_user_id else None
            if assignee == row.assignee_user_id:
                return _job(row)  # nothing to write: no version bump, no event
            changed = await _change(session, caller, row, "assigned", "assignee_user_id = :assignee",
                                    {"assignee": assignee})
        else:
            own_draft = row.created_by == user and row.assignee_user_id == user and row.status == "scheduled"
            if not (_manager(row) or own_draft):
                raise ApiError(FORBIDDEN, "not_manager")
            _check_version(row, body.version)
            if row.status not in ("scheduled", "in_progress"):
                raise ApiError(JOB_STATE_CONFLICT, "job_state_conflict")
            changed = await _change(session, caller, row, "cancelled", "status = 'cancelled'", {})
    _logged("update", "done", started)
    return changed


@router.post("/jobs/{job_id}/start", response_model=Job, responses=_WRITE, operation_id="start_job",
             summary="Start the caller's job on a confirmed vehicle",
             description="Only the assignee. The snapshot must be of the job's vehicle at its current version "
                         "(`snapshot_mismatch`, `snapshot_stale`).")
async def start_job(job_id: str, body: JobStart, request: Request, caller: Caller = Depends(current_caller)) -> Job:
    started = time.monotonic()
    job = _id(job_id, "job_not_found")
    _admit(caller, "start", started)
    async with tenant(request, caller) as session:
        row = await _locked_job(session, caller, job)
        if row.assignee_user_id != caller.user.user_id:
            raise ApiError(FORBIDDEN, "not_assignee")
        _check_version(row, body.version)
        if row.status != "scheduled":
            raise ApiError(JOB_STATE_CONFLICT, "job_state_conflict")
        changed = await _change(session, caller, row, "started",
                                "status = 'in_progress', vehicle_snapshot_id = :snapshot",
                                {"snapshot": uuid.UUID(body.vehicle_snapshot_id)})
    _logged("start", "done", started)
    return changed


@router.post("/jobs/{job_id}/complete", response_model=Job, responses=_WRITE, operation_id="complete_job",
             summary="Complete an in-progress job, with the caller's explicit confirmation",
             description="The assignee or a manager. `confirmed` must be true; the optional summary is stored as sent "
                         "(trimmed) and is removed when the completing account is purged.")
async def complete_job(job_id: str, body: JobComplete, request: Request,
                       caller: Caller = Depends(current_caller)) -> Job:
    started = time.monotonic()
    job = _id(job_id, "job_not_found")
    _admit(caller, "complete", started)
    async with tenant(request, caller) as session:
        row = await _locked_job(session, caller, job)
        _check_version(row, body.version)
        if row.status != "in_progress":
            raise ApiError(JOB_STATE_CONFLICT, "job_state_conflict")
        changed = await _change(session, caller, row, "completed", "status = 'completed', completion_summary = :summary",
                                {"summary": body.summary})
    _logged("complete", "done", started)
    return changed


@router.post("/jobs/{job_id}/reopen", response_model=Job, responses=_WRITE, operation_id="reopen_job",
             summary="Reopen a completed job", description="The assignee or a manager. The summary and "
                                                            "`completed_by` are cleared; the job is in progress again.")
async def reopen_job(job_id: str, body: VersionOnly, request: Request, caller: Caller = Depends(current_caller)) -> Job:
    started = time.monotonic()
    job = _id(job_id, "job_not_found")
    _admit(caller, "reopen", started)
    async with tenant(request, caller) as session:
        row = await _locked_job(session, caller, job)
        _check_version(row, body.version)
        if row.status != "completed":
            raise ApiError(JOB_STATE_CONFLICT, "job_state_conflict")
        changed = await _change(session, caller, row, "reopened", "status = 'in_progress'", {})
    _logged("reopen", "done", started)
    return changed


@router.get("/jobs/{job_id}/observations", response_model=ObservationPage, responses=_ERRORS,
            operation_id="list_observations", summary="A job's observations, oldest first")
async def list_observations(job_id: str, request: Request, caller: Caller = Depends(current_caller),
                            limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
                            cursor: str | None = Query(None, max_length=64)) -> ObservationPage:
    _canonical_list_query(request)
    job = _id(job_id, "job_not_found")
    after, params = _list_params(cursor, limit, {"job": job, "u": caller.user.user_id})
    async with tenant(request, caller) as session:
        if (await session.execute(text(GET_JOB), {"id": job, "u": caller.user.user_id})).first() is None:
            raise ApiError(NOT_FOUND, "job_not_found")
        rows = (await session.execute(text(LIST_OBSERVATIONS.format(after=after.format(alias="o"))), params)).all()
    items, next_cursor = _page(rows, limit, _observation)
    return ObservationPage(items=items, next_cursor=next_cursor)


@router.post("/jobs/{job_id}/observations", status_code=201, response_model=Observation, responses=_WRITE,
             dependencies=[Depends(idempotency_header)], operation_id="create_observation",
             summary="Send an observation on the caller's in-progress job",
             description="Only the assignee, only while the job is in progress. The text is the one the technician "
                         "confirmed; nothing else (no conversation, no turn) is linked.")
async def create_observation(job_id: str, body: ObservationCreate, request: Request,
                             caller: Caller = Depends(current_caller)):
    started = time.monotonic()
    job = _id(job_id, "job_not_found")
    user = caller.user.user_id
    async with tenant(request, caller) as session:
        row = await _locked_job(session, caller, job)
        async with _idempotent(request, session, row.workspace_id, caller, "create_observation", {"job_id": str(job)},
                               {"text": body.text}) as slot:
            if slot is not None and slot.replay is not None:
                _logged("observe", "replayed", started)
                return slot.replay
            _admit(caller, "observe", started)
            if row.assignee_user_id != user:
                raise ApiError(FORBIDDEN, "not_assignee")
            if row.status != "in_progress":
                raise ApiError(JOB_STATE_CONFLICT, "job_state_conflict")
            observation = (await _write(session, INSERT_OBSERVATION, {"ws": row.workspace_id, "job": job, "u": user,
                                                                      "text": body.text})).one().id
            await _event(session, caller, row.workspace_id, job, "observation_sent", observation)
            created = _observation((await session.execute(text(GET_OBSERVATION), {"id": observation, "u": user})).one())
            if slot is not None:
                await slot.complete(201, created)
    _logged("observe", "done", started)
    return JSONResponse(jsonable_encoder(created), status_code=201)


@router.post("/observations/{observation_id}/acknowledge", response_model=Observation, responses=_WRITE,
             operation_id="acknowledge_observation", summary="Acknowledge an observation (managers)",
             description="Once: a repeated request answers the acknowledged observation. An acknowledgment records "
                         "that a manager read it; it authorizes nothing.")
async def acknowledge_observation(observation_id: str, request: Request,
                                  caller: Caller = Depends(current_caller)) -> Observation:
    started = time.monotonic()
    observation = _id(observation_id, "observation_not_found")
    _admit(caller, "acknowledge", started)
    user = caller.user.user_id
    async with tenant(request, caller) as session:
        row = (await session.execute(text(GET_OBSERVATION), {"id": observation, "u": user})).first()
        if row is None:
            raise ApiError(NOT_FOUND, "observation_not_found")
        if not _manager(row):
            raise ApiError(FORBIDDEN, "not_manager")
        if row.acknowledged_by is None:
            if (await session.execute(text(ACKNOWLEDGE), {"id": observation, "u": user})).first() is not None:
                await _event(session, caller, row.workspace_id, row.work_order_id, "observation_acknowledged",
                             observation)
            row = (await session.execute(text(GET_OBSERVATION), {"id": observation, "u": user})).one()
    _logged("acknowledge", "done", started)
    return _observation(row)


@router.get("/vehicles/{vehicle_id}/jobs", response_model=JobPage, responses=_ERRORS,
            dependencies=[Depends(workspace_header)], operation_id="list_vehicle_jobs",
            summary="Service history: the vehicle's completed jobs that the caller may read",
            description="The vehicle in the selected workspace (`X-Workspace-Id`, as the vehicle routes).")
async def list_vehicle_jobs(vehicle_id: str, request: Request, caller: Caller = Depends(current_caller),
                            limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
                            cursor: str | None = Query(None, max_length=64)) -> JobPage:
    _canonical_list_query(request)
    vehicle = _id(vehicle_id, "vehicle_not_found")
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        if await _visible_vehicle(session, workspace, vehicle) is None:
            raise ApiError(NOT_FOUND, "vehicle_not_found")
        after, params = _list_params(cursor, limit, {"ws": workspace, "vehicle": vehicle, "u": caller.user.user_id})
        rows = (await session.execute(text(VEHICLE_JOBS.format(after=after.format(alias="j"))), params)).all()
    items, next_cursor = _page(rows, limit, _job)
    return JobPage(items=items, next_cursor=next_cursor)
