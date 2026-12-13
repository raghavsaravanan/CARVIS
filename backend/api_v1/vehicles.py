"""Garage API: ``/v1/vehicles*`` (M2 B3b; contract: ``docs/architecture/05-api-v1.md``; design in the checkpoint).

Authority: the verified caller (``current_caller``) and the selected workspace. ``X-Workspace-Id`` only selects
among the caller's own memberships (absent: the personal workspace; malformed: 422; not a member: 404). Every
statement filters ``workspace_id = :ws`` in the application, with row-level security as the second layer. Object IDs
outside the selected workspace answer 404, identically to IDs that do not exist.

Every mutating statement runs in a SAVEPOINT, so a database refusal (a duplicate VIN, a trigger refusal) leaves the
tenant transaction usable for the read that classifies it, by SQLSTATE and constraint name only, never by message.
Versioned writes (PATCH, restore) lock the row (``FOR UPDATE``) and recheck ``version`` before updating, so a stale
version can never overwrite a concurrent edit. Confirm first selects the vehicle in the selected workspace
(``FOR SHARE``): the B3a trigger alone would accept any workspace the caller belongs to.

``Idempotency-Key`` (create and confirm; IETF draft-ietf-httpapi-idempotency-key-header-09): an sf-string without
parameters, or a bare token, of 1-128 characters from ``[A-Za-z0-9._:-]``. Scoped per workspace, user and
operation. The key row is inserted in the same transaction as the effect, so both commit or neither does. A repeated
request with the same key and fingerprint replays the stored response (``Idempotency-Replayed: true``); a different
fingerprint is 422 ``idempotency_key_reused``; a concurrent duplicate waits for the first, then replays (a documented
deviation from the draft's 409); a failed attempt stores nothing, so a corrected retry may reuse the key.

VIN decode (``POST /v1/vehicles/decode``) is user-scoped and returns a provisional proposal from NHTSA vPIC
(``garage.vpic``). Nothing is persisted; only ``POST /v1/vehicles`` with technician-confirmed values persists.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from typing import Literal, Optional

from fastapi import Depends, Header, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from typing_extensions import Annotated
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from api_v1.auth import Caller, current_caller, tenant
from api_v1.errors import (DECODER_NOT_CONFIGURED, DECODER_UNAVAILABLE, IDEMPOTENCY_KEY_REUSED, NOT_FOUND,
                           RATE_LIMITED, SERVER_ERROR, SERVICE_UNAVAILABLE, VALIDATION_FAILED, VEHICLE_ARCHIVED,
                           VEHICLE_ARCHIVED_VIN, VEHICLE_NOT_ARCHIVED, VEHICLE_VERSION_CONFLICT, VEHICLE_VIN_EXISTS,
                           VIN_INVALID, ApiError, ErrorEnvelope)
from api_v1.routes import DEFAULT_LIMIT, MAX_LIMIT, decode_cursor, encode_cursor, router, utc_timestamp
from db.context import WORKSPACES_KEY
from garage.vin import normalize_vin, validate_vin
from log_config import log_event

logger = logging.getLogger("carvis.v1")
ATTRIBUTES = ("trim", "engine", "transmission", "drivetrain", "wheel_size", "market", "production_date",
              "production_plant")
VEHICLE_COLUMNS = ("id, workspace_id, vin, year, make, model, " + ", ".join(ATTRIBUTES)
                   + ", not_applicable, source, version, archived_at, created_at, updated_at")
KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
UUID_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

_ERRORS = {401: {"model": ErrorEnvelope, "description": "Missing or unacceptable credentials"},
           404: {"model": ErrorEnvelope, "description": "Not found in the selected workspace"},
           422: {"model": ErrorEnvelope, "description": "Invalid parameters, body or VIN"},
           500: {"model": ErrorEnvelope, "description": "Unexpected error"},
           503: {"model": ErrorEnvelope, "description": "Temporarily unavailable (retryable)"}}
_CONFLICT = {409: {"model": ErrorEnvelope, "description": "Conflict: VIN exists, archived, or version changed"}}

# Routes register on the one /v1 router (prefix, caller dependency, envelope route class): a nested router would keep
# its routes outside the /v1 route list that the every-route-requires-the-caller guard walks.


# --- models -----------------------------------------------------------------------------------------

# Input-class rules (B3b round 5): anything the request validator accepts must be storable, so the database never
# answers for invalid input (a 503 or 500 instead of 422).
PG_INT_MAX = 2_147_483_647  # PostgreSQL integer, the type of vehicles.version and vehicle_snapshots.vehicle_version


def storable_text(value):
    """PostgreSQL text holds valid UTF-8 without NUL: refuse NUL and lone surrogates as invalid input (422)."""
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("text must not contain NUL")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("text must be valid UTF-8") from None
    return value


# The schema states the NUL rule as a pattern (a lone surrogate is not a Unicode string in the schema's sense);
# storable_text stays the enforcing check.
Text = Annotated[str, AfterValidator(storable_text), Field(json_schema_extra={"pattern": "^[^\\u0000]*$"})]
Version = Annotated[int, Field(ge=1, le=PG_INT_MAX)]

# Request models are strict: JSON types are not coerced ("4", 5.0 or true are not integers), so the validator accepts
# exactly what the published schema describes.
#
# An attribute's state and value as a discriminated union, so the published schema says exactly what is accepted:
# a known attribute carries a value, any other state carries none.
class KnownAttribute(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    state: Literal["known"]
    value: Text = Field(min_length=1, max_length=100)


class KnownProductionDate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    state: Literal["known"]
    # ASCII digits, exactly the database CHECK (vehicles_production_date_value); \d would also accept other scripts.
    value: str = Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")


class AttributeWithoutValue(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    state: Literal["unknown", "not_applicable"]


AttributeIn = Annotated[KnownAttribute | AttributeWithoutValue, Field(discriminator="state")]
ProductionDateIn = Annotated[KnownProductionDate | AttributeWithoutValue, Field(discriminator="state")]


class AttributesIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    # Optional names, never null: omitting a name means unknown; a supplied name carries its state. The schema says
    # exactly that (no null), so clients cannot be told null is accepted.
    trim: AttributeIn = None
    engine: AttributeIn = None
    transmission: AttributeIn = None
    drivetrain: AttributeIn = None
    wheel_size: AttributeIn = None
    market: AttributeIn = None
    production_date: ProductionDateIn = None
    production_plant: AttributeIn = None

    @model_validator(mode="before")
    @classmethod
    def supplied_names_carry_a_state(cls, data):
        """Omitting a name means unknown; supplying it means giving its state, so an explicit null is refused."""
        if isinstance(data, dict):
            for name, item in data.items():
                if item is None:
                    raise ValueError(f"attribute {name} must be an object with a state")
        return data

# VIN fields carry no length limit of their own: every VIN, of any length, goes through garage.vin so an invalid one
# always answers vin_invalid with its reason (the request body limit bounds the size).
class VehicleCreate(BaseModel):
    # A decoded vehicle needs its VIN: the route enforces it and the schema states it (OpenAPI 3.1 if/then).
    model_config = ConfigDict(extra="forbid", strict=True, json_schema_extra={
        "if": {"properties": {"source": {"const": "vin_decode"}}, "required": ["source"]},
        "then": {"required": ["vin"], "properties": {"vin": {"type": "string"}}}})
    vin: str | None = None
    year: int = Field(ge=1900, le=2100)
    make: Text = Field(min_length=1, max_length=64)
    model: Text = Field(min_length=1, max_length=64)
    attributes: AttributesIn = None  # optional, never null
    source: Literal["manual", "vin_decode"] = "manual"


class VehiclePatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Version
    vin: str | None = None  # the one nullable field: null clears the VIN
    # Optional, never null: an explicit null would otherwise be a silent no-op that still bumps the version.
    year: int = Field(None, ge=1900, le=2100)
    make: Text = Field(None, min_length=1, max_length=64)
    model: Text = Field(None, min_length=1, max_length=64)
    attributes: AttributesIn = None


class VersionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Version


class DecodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    vin: str
    model_year: int | None = Field(None, ge=1900, le=2100)


class Attribute(BaseModel):
    state: Literal["known", "unknown", "not_applicable"]
    value: str | None = None


class Vehicle(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    vin: str | None
    year: int
    make: str
    model: str
    attributes: dict[str, Attribute]
    source: Literal["manual", "vin_decode"]
    version: int
    archived_at: str | None
    created_at: str
    updated_at: str


class VehiclePage(BaseModel):
    items: list[Vehicle]
    next_cursor: str | None


class Snapshot(BaseModel):
    id: uuid.UUID
    vehicle_id: uuid.UUID
    vehicle_version: int
    schema_version: int
    config: dict
    config_hash: str
    source: Literal["manual", "vin_decode"]
    confirmed_at: str


class DecodeWarning(BaseModel):
    code: str
    message: str


class DecodeProposalBody(BaseModel):
    year: int | None
    make: str | None
    model: str | None
    attributes: dict[str, Attribute]


class DecodeResult(BaseModel):
    vin: str
    provider: Literal["nhtsa_vpic"]
    provisional: Literal[True]
    proposal: DecodeProposalBody
    warnings: list[DecodeWarning]


# --- helpers ----------------------------------------------------------------------------------------

def _vehicle(row) -> Vehicle:
    not_applicable = set(row.not_applicable or ())
    attributes = {}
    for name in ATTRIBUTES:
        value = getattr(row, name)
        if value is not None:
            attributes[name] = Attribute(state="known", value=value)
        elif name in not_applicable:
            attributes[name] = Attribute(state="not_applicable")
        else:
            attributes[name] = Attribute(state="unknown")
    return Vehicle(id=row.id, workspace_id=row.workspace_id, vin=row.vin, year=row.year, make=row.make,
                   model=row.model, attributes=attributes, source=row.source, version=row.version,
                   archived_at=utc_timestamp(row.archived_at) if row.archived_at else None,
                   created_at=utc_timestamp(row.created_at), updated_at=utc_timestamp(row.updated_at))


def _checked_vin(raw: str | None) -> str | None:
    if raw is None:
        return None
    vin = normalize_vin(raw)
    result = validate_vin(vin)
    if not result.ok:
        raise ApiError(VIN_INVALID, "vin_invalid", details={"reason": result.reason})
    return vin


def _attribute_columns(attributes: AttributesIn | None, current: dict | None = None) -> tuple[dict, list[str]]:
    """Column values and the not_applicable list; names absent from the input keep ``current`` (PATCH) or are
    unknown (create)."""
    values = dict(current["values"]) if current else {name: None for name in ATTRIBUTES}
    not_applicable = set(current["not_applicable"]) if current else set()
    for name in ATTRIBUTES:
        item = getattr(attributes, name) if attributes is not None else None
        if item is None:
            continue
        values[name] = item.value if item.state == "known" else None
        not_applicable.discard(name)
        if item.state == "not_applicable":
            not_applicable.add(name)
    return values, sorted(not_applicable)


def _sqlstate(exc: DBAPIError) -> tuple[str | None, str | None]:
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    return getattr(orig, "sqlstate", None), getattr(diag, "constraint_name", None)


async def _savepoint(session, statement: str, params: dict):
    """Run one statement in a SAVEPOINT; on a database error roll back to it and return the error."""
    try:
        async with session.begin_nested():
            return await session.execute(text(statement), params), None
    except DBAPIError as exc:
        return None, exc


async def _workspace(request: Request, session, caller: Caller) -> uuid.UUID:
    values = request.headers.getlist("x-workspace-id")
    if len(values) > 1:
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    if values:
        raw = values[0].strip().lower()
        if not UUID_PATTERN.fullmatch(raw):
            raise ApiError(VALIDATION_FAILED, "invalid_parameter")
        workspace = uuid.UUID(raw)
        if workspace not in session.info.get(WORKSPACES_KEY, frozenset()):
            raise ApiError(NOT_FOUND, "workspace_not_member")
        return workspace
    rows = (await session.execute(text(
        "SELECT w.id FROM carvis.workspaces AS w WHERE w.kind = 'personal' AND w.personal_owner_user_id = :u"),
        {"u": caller.user.user_id})).all()
    if len(rows) != 1:
        raise ApiError(SERVER_ERROR, "unhandled_error")  # ensure_principal guarantees exactly one
    return rows[0][0]


# The headers the routes read are declared for OpenAPI with the same rules the handlers apply (_workspace and
# _idempotency_key stay authoritative and also refuse a repeated header).
WORKSPACE_HEADER_PATTERN = r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$"
KEY_HEADER_PATTERN = r'^([A-Za-z0-9._:-]{1,128}|"[A-Za-z0-9._:-]{1,128}")$'


def workspace_header(x_workspace_id: Annotated[Optional[str], Header(
        alias="X-Workspace-Id", pattern=WORKSPACE_HEADER_PATTERN,
        description="Workspace to act in (a UUID of one of your workspaces); absent means your personal workspace. "
                    "Send at most once.")] = None) -> None:
    return None


def idempotency_header(idempotency_key: Annotated[Optional[str], Header(
        alias="Idempotency-Key", pattern=KEY_HEADER_PATTERN,
        description="Optional retry key: 1-128 of A-Z a-z 0-9 . _ : -, bare or as a quoted string. Send at most once.")]
        = None) -> None:
    return None


def _canonical_list_query(request: Request) -> None:
    """Query parameters are accepted only in their published form: each at most once, ``limit`` as plain decimal
    digits (no sign, space, decimal point or underscore), ``include_archived`` as ``true`` or ``false``."""
    query = request.query_params
    if any(len(query.getlist(name)) > 1 for name in ("limit", "cursor", "include_archived")):
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    if "limit" in query and not re.fullmatch(r"[0-9]{1,4}", query["limit"]):
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    if "include_archived" in query and query["include_archived"] not in ("true", "false"):
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")


def _idempotency_key(request: Request) -> str | None:
    values = request.headers.getlist("idempotency-key")
    if not values:
        return None
    if len(values) > 1:
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    value = values[0].strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]  # sf-string; escapes and parameters fail the pattern below
    if not KEY_PATTERN.fullmatch(value):
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    return value


def _fingerprint(operation: str, workspace: uuid.UUID, params: dict, body: dict) -> str:
    canonical = json.dumps({"operation": operation, "workspace": str(workspace), "params": params, "body": body},
                           sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class Idempotency:
    """One key slot inside the tenant transaction."""

    def __init__(self, session, workspace, user, operation, key, fingerprint):
        self.session, self.workspace, self.user = session, workspace, user
        self.operation, self.key, self.fingerprint = operation, key, fingerprint
        self.replay: JSONResponse | None = None

    async def claim(self) -> None:
        """Insert the key (waiting for a concurrent holder), or prepare a replay, or refuse a reused key."""
        params = {"ws": self.workspace, "u": self.user, "op": self.operation, "k": self.key, "fp": self.fingerprint}
        inserted = (await self.session.execute(text(
            "INSERT INTO carvis.idempotency_keys (workspace_id, user_id, operation, key, fingerprint) "
            "VALUES (:ws, :u, :op, :k, :fp) ON CONFLICT (workspace_id, user_id, operation, key) DO NOTHING "
            "RETURNING 1"), params)).first()
        if inserted:
            return
        row = (await self.session.execute(text(
            "SELECT fingerprint, status_code, response FROM carvis.idempotency_keys WHERE workspace_id = :ws "
            "AND user_id = :u AND operation = :op AND key = :k"), params)).first()
        if row is None or row.status_code is None:
            # The row that stopped the INSERT is gone: deleting feedback removes its key (M2 B6b), and that delete
            # committed between the two statements. Nothing was stored; a retry starts over.
            raise ApiError(SERVICE_UNAVAILABLE, "database_unavailable")
        if row.fingerprint != self.fingerprint:
            raise ApiError(IDEMPOTENCY_KEY_REUSED, "idempotency_key_reused")
        self.replay = JSONResponse(row.response, status_code=row.status_code,
                                   headers={"Idempotency-Replayed": "true"})

    async def complete(self, status: int, body) -> None:
        await self.session.execute(text(
            "UPDATE carvis.idempotency_keys SET status_code = :s, response = CAST(:r AS jsonb) WHERE workspace_id = :ws "
            "AND user_id = :u AND operation = :op AND key = :k"),
            {"s": status, "r": json.dumps(jsonable_encoder(body)), "ws": self.workspace, "u": self.user,
             "op": self.operation, "k": self.key})


@asynccontextmanager
async def _idempotent(request, session, workspace, caller, operation, params, body):
    key = _idempotency_key(request)
    if key is None:
        yield None
        return
    slot = Idempotency(session, workspace, caller.user.user_id, operation, key,
                       _fingerprint(operation, workspace, params, body))
    await slot.claim()
    yield slot


async def _visible_vehicle(session, workspace, vehicle_id, lock: str = ""):
    return (await session.execute(text(
        f"SELECT {VEHICLE_COLUMNS} FROM carvis.vehicles AS v WHERE v.id = :id AND v.workspace_id = :ws {lock}"),
        {"id": vehicle_id, "ws": workspace})).first()


async def _vin_conflict(session, workspace, vin) -> ApiError:
    row = (await session.execute(text(
        "SELECT v.id, v.archived_at FROM carvis.vehicles AS v WHERE v.workspace_id = :ws AND v.vin = :vin"),
        {"ws": workspace, "vin": vin})).first()
    if row is None:
        return ApiError(VEHICLE_VERSION_CONFLICT, "vin_conflict")  # the duplicate vanished: retry with a reload
    error = VEHICLE_ARCHIVED_VIN if row.archived_at is not None else VEHICLE_VIN_EXISTS
    return ApiError(error, "vin_conflict", details={"vehicle_id": str(row.id)})


def _write_error(exc: DBAPIError) -> ApiError | None:
    state, constraint = _sqlstate(exc)
    # Only the vehicle's own CHECKs describe its attributes. A CHECK reached through a trigger cascade (M2 B4: ending
    # conversations and calls on archive) is re-raised and answers 503, never a 422 about the vehicle.
    if state == "23514" and constraint is not None and constraint.startswith("vehicles_"):
        return ApiError(VALIDATION_FAILED, "invalid_attributes")
    if state == "22003":
        # The version counter is exhausted (2^31 - 1 writes; unreachable in practice): the vehicle cannot change
        # again. Invalid input for this vehicle, never a database-caused 503.
        return ApiError(VALIDATION_FAILED, "invalid_parameter")
    if constraint == "vehicles_archived_is_terminal":
        return ApiError(VEHICLE_ARCHIVED, "vehicle_archived")
    return None


def _uuid_or_404(raw: str) -> uuid.UUID:
    if not UUID_PATTERN.fullmatch(raw.lower()):
        raise ApiError(NOT_FOUND, "vehicle_not_found")
    return uuid.UUID(raw.lower())


# --- routes -----------------------------------------------------------------------------------------

@router.get("/vehicles", response_model=VehiclePage, responses=_ERRORS, operation_id="list_vehicles",
            dependencies=[Depends(workspace_header)], summary="Vehicles in the selected workspace")
async def list_vehicles(request: Request, caller: Caller = Depends(current_caller),
                        limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
                        cursor: str | None = Query(None, max_length=64),
                        include_archived: bool = Query(False)) -> VehiclePage:
    _canonical_list_query(request)
    after = decode_cursor(cursor) if cursor is not None else None
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        clauses = ["v.workspace_id = :ws"]
        params = {"ws": workspace, "rows": limit + 1}
        if not include_archived:
            clauses.append("v.archived_at IS NULL")
        if after is not None:
            clauses.append("v.id > :after")
            params["after"] = after
        rows = (await session.execute(text(
            f"SELECT {VEHICLE_COLUMNS} FROM carvis.vehicles AS v WHERE {' AND '.join(clauses)} "
            "ORDER BY v.id LIMIT :rows"), params)).all()
    page = rows[:limit]
    return VehiclePage(items=[_vehicle(r) for r in page],
                       next_cursor=encode_cursor(page[-1].id) if len(rows) > limit else None)


@router.post("/vehicles", status_code=201, response_model=Vehicle, responses={**_ERRORS, **_CONFLICT},
             dependencies=[Depends(workspace_header), Depends(idempotency_header)],
             operation_id="create_vehicle", summary="Add a technician-confirmed vehicle")
async def create_vehicle(body: VehicleCreate, request: Request, caller: Caller = Depends(current_caller)):
    vin = _checked_vin(body.vin)
    if body.source == "vin_decode" and vin is None:
        raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    values, not_applicable = _attribute_columns(body.attributes)
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        # Fingerprint the normalized values that will be written (design section 4), so a retry differing only in
        # VIN case, surrounding whitespace or an empty attributes object replays instead of being refused.
        written = {"vin": vin, "year": body.year, "make": body.make, "model": body.model, "source": body.source,
                   "attributes": values, "not_applicable": not_applicable}
        async with _idempotent(request, session, workspace, caller, "create_vehicle", {}, written) as slot:
            if slot is not None and slot.replay is not None:
                return slot.replay
            params = {"ws": workspace, "vin": vin, "year": body.year, "make": body.make, "model": body.model,
                      "na": not_applicable, "source": body.source, **values}
            result, error = await _savepoint(session, (
                f"INSERT INTO carvis.vehicles (workspace_id, vin, year, make, model, {', '.join(ATTRIBUTES)}, "
                f"not_applicable, source) VALUES (:ws, :vin, :year, :make, :model, "
                f"{', '.join(':' + a for a in ATTRIBUTES)}, CAST(:na AS text[]), :source) "
                f"RETURNING {VEHICLE_COLUMNS}"), params)
            if error is not None:
                state, constraint = _sqlstate(error)
                if state == "23505" and constraint == "vehicles_workspace_vin_key":
                    raise await _vin_conflict(session, workspace, vin)
                raise _write_error(error) or error
            vehicle = _vehicle(result.first())
            if slot is not None:
                await slot.complete(201, vehicle)
    return JSONResponse(jsonable_encoder(vehicle), status_code=201)


@router.get("/vehicles/{vehicle_id}", response_model=Vehicle, responses=_ERRORS, operation_id="get_vehicle",
            dependencies=[Depends(workspace_header)], summary="One vehicle in the selected workspace")
async def get_vehicle(vehicle_id: str, request: Request, caller: Caller = Depends(current_caller)) -> Vehicle:
    vid = _uuid_or_404(vehicle_id)
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        row = await _visible_vehicle(session, workspace, vid)
    if row is None:
        raise ApiError(NOT_FOUND, "vehicle_not_found")
    return _vehicle(row)


@router.patch("/vehicles/{vehicle_id}", response_model=Vehicle, responses={**_ERRORS, **_CONFLICT},
              dependencies=[Depends(workspace_header)],
              operation_id="update_vehicle", summary="Edit a vehicle at the version the technician saw")
async def update_vehicle(vehicle_id: str, body: VehiclePatch, request: Request,
                         caller: Caller = Depends(current_caller)) -> Vehicle:
    vid = _uuid_or_404(vehicle_id)
    sent = body.model_fields_set
    for name in ("year", "make", "model"):
        if name in sent and getattr(body, name) is None:
            raise ApiError(VALIDATION_FAILED, "invalid_parameter")
    vin = _checked_vin(body.vin) if "vin" in sent else None
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        row = await _visible_vehicle(session, workspace, vid, "FOR UPDATE")
        if row is None:
            raise ApiError(NOT_FOUND, "vehicle_not_found")
        if row.archived_at is not None:
            raise ApiError(VEHICLE_ARCHIVED, "vehicle_archived")
        if row.source == "vin_decode" and "vin" in sent and vin is None:
            raise ApiError(VALIDATION_FAILED, "invalid_parameter")  # a decoded vehicle keeps its VIN (provenance)
        if row.version != body.version:
            raise ApiError(VEHICLE_VERSION_CONFLICT, "version_conflict")
        current = {"values": {a: getattr(row, a) for a in ATTRIBUTES}, "not_applicable": list(row.not_applicable)}
        values, not_applicable = _attribute_columns(body.attributes, current)
        params = {"id": vid, "ws": workspace, "v": body.version, "na": not_applicable, **values,
                  "vin": vin if "vin" in sent else row.vin, "year": body.year if "year" in sent else row.year,
                  "make": body.make if "make" in sent else row.make,
                  "model": body.model if "model" in sent else row.model}
        unchanged = (all(params[c] == getattr(row, c) for c in ("vin", "year", "make", "model", *ATTRIBUTES))
                     and not_applicable == sorted(row.not_applicable))
        if unchanged:
            return _vehicle(row)  # nothing to write: no version bump, so other clients' versions stay current
        result, error = await _savepoint(session, (
            "UPDATE carvis.vehicles AS v SET vin = :vin, year = :year, make = :make, model = :model, "
            + ", ".join(f"{a} = :{a}" for a in ATTRIBUTES) + ", not_applicable = CAST(:na AS text[]) "
            f"WHERE v.id = :id AND v.workspace_id = :ws AND v.version = :v AND v.archived_at IS NULL "
            f"RETURNING {VEHICLE_COLUMNS}"), params)
        if error is not None:
            state, constraint = _sqlstate(error)
            if state == "23505" and constraint == "vehicles_workspace_vin_key":
                raise await _vin_conflict(session, workspace, params["vin"])
            raise _write_error(error) or error
        updated = result.first()
        if updated is None:
            raise ApiError(VEHICLE_VERSION_CONFLICT, "version_conflict")  # unreachable under the row lock
    return _vehicle(updated)


@router.delete("/vehicles/{vehicle_id}", status_code=204, response_class=Response, responses=_ERRORS,
               dependencies=[Depends(workspace_header)],
               operation_id="archive_vehicle", summary="Archive a vehicle (history is kept)")
async def archive_vehicle(vehicle_id: str, request: Request, caller: Caller = Depends(current_caller)):
    vid = _uuid_or_404(vehicle_id)
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        result, error = await _savepoint(session, (
            "UPDATE carvis.vehicles AS v SET archived_at = now() WHERE v.id = :id AND v.workspace_id = :ws "
            "AND v.archived_at IS NULL RETURNING v.id"), {"id": vid, "ws": workspace})
        if error is not None:
            raise _write_error(error) or error
        if result.first() is None and await _visible_vehicle(session, workspace, vid) is None:
            raise ApiError(NOT_FOUND, "vehicle_not_found")
    return Response(status_code=204)


@router.post("/vehicles/{vehicle_id}/restore", response_model=Vehicle, responses={**_ERRORS, **_CONFLICT},
             dependencies=[Depends(workspace_header)],
             operation_id="restore_vehicle", summary="Restore an archived vehicle (same identity, new version)")
async def restore_vehicle(vehicle_id: str, body: VersionBody, request: Request,
                          caller: Caller = Depends(current_caller)) -> Vehicle:
    vid = _uuid_or_404(vehicle_id)
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        row = await _visible_vehicle(session, workspace, vid, "FOR UPDATE")
        if row is None:
            raise ApiError(NOT_FOUND, "vehicle_not_found")
        if row.archived_at is None:
            raise ApiError(VEHICLE_NOT_ARCHIVED, "vehicle_not_archived")
        if row.version != body.version:
            raise ApiError(VEHICLE_VERSION_CONFLICT, "version_conflict")
        result, error = await _savepoint(session, (
            "UPDATE carvis.vehicles AS v SET archived_at = NULL WHERE v.id = :id AND v.workspace_id = :ws "
            f"AND v.version = :v AND v.archived_at IS NOT NULL RETURNING {VEHICLE_COLUMNS}"),
            {"id": vid, "ws": workspace, "v": body.version})
        if error is not None:
            raise _write_error(error) or error
        restored = result.first()
        if restored is None:
            raise ApiError(VEHICLE_VERSION_CONFLICT, "version_conflict")  # unreachable under the row lock
    return _vehicle(restored)


@router.post("/vehicles/{vehicle_id}/confirm", status_code=201, response_model=Snapshot,
             responses={**_ERRORS, **_CONFLICT},
             dependencies=[Depends(workspace_header), Depends(idempotency_header)], operation_id="confirm_vehicle",
             summary="Confirm the vehicle at the version the technician saw (creates a snapshot)")
async def confirm_vehicle(vehicle_id: str, body: VersionBody, request: Request,
                          caller: Caller = Depends(current_caller)):
    vid = _uuid_or_404(vehicle_id)
    async with tenant(request, caller) as session:
        workspace = await _workspace(request, session, caller)
        async with _idempotent(request, session, workspace, caller, "confirm_vehicle", {"vehicle_id": str(vid)},
                               body.model_dump(mode="json")) as slot:
            if slot is not None and slot.replay is not None:
                return slot.replay
            if await _visible_vehicle(session, workspace, vid, "FOR SHARE") is None:
                raise ApiError(NOT_FOUND, "vehicle_not_found")
            result, error = await _savepoint(session, (
                "INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) VALUES (:id, :v) "
                "RETURNING id, vehicle_id, vehicle_version, schema_version, config, config_hash, source, "
                "confirmed_at"), {"id": vid, "v": body.version})
            if error is not None:
                _, constraint = _sqlstate(error)
                mapped = {"vehicle_snapshots_vehicle_visible": ApiError(NOT_FOUND, "vehicle_not_found"),
                          "vehicle_snapshots_vehicle_not_archived": ApiError(VEHICLE_ARCHIVED, "vehicle_archived"),
                          "vehicle_snapshots_current_version": ApiError(VEHICLE_VERSION_CONFLICT,
                                                                         "version_conflict")}.get(constraint)
                raise mapped or error
            row = result.first()
            snapshot = Snapshot(id=row.id, vehicle_id=row.vehicle_id, vehicle_version=row.vehicle_version,
                                schema_version=row.schema_version, config=row.config, config_hash=row.config_hash,
                                source=row.source, confirmed_at=utc_timestamp(row.confirmed_at))
            if slot is not None:
                await slot.complete(201, snapshot)
    return JSONResponse(jsonable_encoder(snapshot), status_code=201)


@router.post("/vehicles/decode", response_model=DecodeResult,
             responses={**_ERRORS, 429: {"model": ErrorEnvelope, "description": "Decode rate limit"}},
             operation_id="decode_vin", summary="Decode a VIN into a provisional proposal (NHTSA vPIC)")
async def decode_vin(body: DecodeRequest, request: Request, caller: Caller = Depends(current_caller)) -> DecodeResult:
    from garage.vpic import DecoderUnavailable, RateLimited

    vin = _checked_vin(body.vin)
    decoder = caller.runtime.decoder
    if decoder is None:
        raise ApiError(DECODER_NOT_CONFIGURED, "decoder_not_configured")
    started = time.monotonic()
    outcome = "decoded"
    try:
        proposal = await decoder.decode(vin, body.model_year, caller.user.user_id)
    except RateLimited:
        outcome = "rate_limited"
        raise ApiError(RATE_LIMITED, "decode_rate_limited") from None
    except DecoderUnavailable:
        outcome = "unavailable"
        raise ApiError(DECODER_UNAVAILABLE, "decoder_unavailable") from None
    finally:
        log_event(logger, logging.INFO, "vin_decode", outcome=outcome,
                  elapsed_ms=round((time.monotonic() - started) * 1000))
    return DecodeResult(vin=proposal.vin, provider="nhtsa_vpic", provisional=True,
                        proposal=DecodeProposalBody(year=proposal.year, make=proposal.make, model=proposal.model,
                                                    attributes={k: Attribute(**v) for k, v in
                                                                proposal.attributes.items()}),
                        warnings=[DecodeWarning(**w) for w in proposal.warnings])


# History (M2 B6a) and feedback (M2 B6b) routes register on the same router and reuse this module's workspace selection,
# Snapshot model and Idempotency-Key handling, so they are imported once this module is complete, whichever of
# api_v1.routes, this module or the conversation store is imported first.
import api_v1.history  # noqa: E402,F401
import api_v1.feedback  # noqa: E402,F401
