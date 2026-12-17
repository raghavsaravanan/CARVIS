"""The PostgreSQL-backed conversation store (M2 B4; design note sections 3–6; doc 03 "Vehicle context rules").

Its request-path caller is version 2 of ``/vapi-tool`` (``vapi.ingress``, M2 B5d), which no server can run before B5e; the
legacy in-memory ``conversation.ConversationStore`` keeps serving the protected routes until then.

**Transaction ownership.** Every method takes the verified principal (:class:`db.context.ProvisionedUser`), never a
session, and opens, runs and commits its own tenant transaction (:func:`db.context.tenant_session`). It returns only
after that transaction has committed, so no response can leave the store for a turn or event that is later rolled
back. A non-active principal is refused before any SQL (:class:`db.context.InactivePrincipal`).

**Authority.** The database derives identity and authority (``user_id``, ``workspace_id``, the snapshot, the
generation, the sequence number) in its admit triggers, and refuses a stale, archived, ended or foreign context under
row locks. The store adds the application layer: every read filters by the caller's user and workspaces (a miss is
``None``, identical to nonexistence), writes on a conversation filter by its owner, and every input is checked before
any SQL (``invalid_input``). Refusals are mapped by constraint name only; any other database error propagates with the
transaction rolled back.

**Evidence references (M2 B6a).** ``release(evidence=...)`` records the answer's evidence references, in citation
order, in the same SAVEPOINT as the turn, its event and its state: a refusal of any of them writes none. The database
admits a reference only in the transaction that inserted its turn (``evidence_references_admit``). No runtime caller
passes references until B7e/B7f; without them ``release`` behaves exactly as in B4.

**Minimization.** The configuration stays in the snapshot, referenced by ID. A stored response is refused when it
carries one of an exact, case-insensitive denylist of vehicle-bearing keys (``VEHICLE_KEYS``) at any depth or JSON
encoded inside a string; other keys and free text are not inspected (B5 builds stored results from an allowlist). Logs
carry only fixed event names, codes, counts, an 8-hex conversation prefix and fingerprinted tool-call IDs.

Every SQL statement is a module constant, so tests that step a race on a raw connection replay exactly these
statements.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import unicodedata
import uuid
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from typing import Any, AsyncIterator, Awaitable, Callable

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from api_v1.vehicles import storable_text
from db.context import WORKSPACES_KEY, ProvisionedUser, tenant_session
from log_config import log_event

logger = logging.getLogger("carvis.conversation_store")

# --- refusal codes ------------------------------------------------------------------------------------

NOT_FOUND = "not_found"
VEHICLE_ARCHIVED = "vehicle_archived"
SNAPSHOT_STALE = "snapshot_stale"
CONVERSATION_ENDED = "conversation_ended"
CALL_NOT_CURRENT = "call_not_current"
CONVERSATION_CONFLICT = "conversation_conflict"
ISOLATION_UNSUPPORTED = "isolation_unsupported"
INVALID_INPUT = "invalid_input"
CODES = (NOT_FOUND, VEHICLE_ARCHIVED, SNAPSHOT_STALE, CONVERSATION_ENDED, CALL_NOT_CURRENT, CONVERSATION_CONFLICT,
         ISOLATION_UNSUPPORTED, INVALID_INPUT)
# Not the database's: the caller's last check in the turn's SAVEPOINT failed, and nothing of the turn was kept (M2 B7e).
LAST_CHECK_FAILED = "last_check_failed"

_REFUSALS: dict[str, str] = {"conversations_one_open_per_user": CONVERSATION_CONFLICT,
                             "conversations_ended_is_terminal": CONVERSATION_ENDED,
                             "calls_ended_is_terminal": CALL_NOT_CURRENT, "calls_bind_once": CALL_NOT_CURRENT}
for _table in ("conversations", "calls", "turns", "webhook_events", "vehicles"):
    _REFUSALS[f"{_table}_read_committed"] = ISOLATION_UNSUPPORTED
for _table in ("conversations", "calls", "turns", "webhook_events"):
    _REFUSALS.update({f"{_table}_vehicle_not_archived": VEHICLE_ARCHIVED,
                      f"{_table}_snapshot_current": SNAPSHOT_STALE,
                      f"{_table}_conversation_open": CONVERSATION_ENDED,
                      f"{_table}_call_current": CALL_NOT_CURRENT})
_REFUSALS.update({"conversations_snapshot_visible": NOT_FOUND, "calls_conversation_visible": NOT_FOUND,
                  "turns_call_visible": NOT_FOUND, "webhook_events_call_visible": NOT_FOUND,
                  # A grounded_turn_id that is not a turn of this conversation (the only foreign key the store's input
                  # can reach; every other link column is derived by an admit trigger before its FK is checked).
                  "conversations_grounded_turn_fk": INVALID_INPUT})
# The database's input bounds (CHECK constraints named ``<table>_<column>_value``) are a second layer behind the checks
# below; reaching one is still invalid input, never a database failure.
_INPUT_CHECKS = ("conversations_", "turns_", "webhook_events_", "evidence_references_")
DUPLICATE_KEYS = ("turns_call_id_tool_call_id_key", "webhook_events_call_id_event_key_key")

# --- input classes ------------------------------------------------------------------------------------

OUTCOMES = ("answered", "refused", "clarification", "error")
END_CALL_REASONS = ("app", "provider")
STATE_FIELDS = ("work_component", "work_operation", "work_spec_type", "pending_question", "visual_hypothesis",
                "grounded_turn_id")
_CODE = re.compile(r"[abcdefghijklmnopqrstuvwxyz0123456789_]{1,64}")
_REASON = re.compile(r"[abcdefghijklmnopqrstuvwxyz_]{1,64}")
PG_INT_MAX = 2_147_483_647
MAX_QUESTION = 2000
MAX_ANSWER = 8000
MAX_KEY = 128
MAX_RESPONSE_BYTES = 65536
MAX_VISUAL_BYTES = 4096
MAX_EVIDENCE = 32  # references per turn (evidence_references_ordinal_value)
_DIGEST = re.compile(r"[0123456789abcdef]{64}")
# Legacy result shapes that carry vehicle text (conversation.py: memory_for_model, vehicle_summary, tool results).
# Vehicle configuration lives only in the snapshot, so a stored response may not carry any of these keys.
VEHICLE_KEYS = frozenset({"vehicle", "vehicle_summary", "vehicle_on_file", "confirmed_vehicle", "vehicle_model",
                          "memory", "config", "vin"})

# --- statements (module constants; tests replay them on raw connections) --------------------------------

OPEN_CALL = "('created', 'bound', 'active')"
# The call's part of "current call" (M2 B5c; the admit triggers of 0014 use the same condition): the last provider answer
# "this call is live" still counts, or the call is one that no provider knows. A bound call is not current yet.
CURRENT_CALL = "(k.status = 'created' OR (k.status = 'active' AND k.live_until > clock_timestamp()))"
CONVERSATION_COLUMNS = ("c.id, c.workspace_id, c.vehicle_snapshot_id, c.created_at, c.last_activity_at, c.ended_at, "
                        "c.end_reason, c.work_component, c.work_operation, c.work_spec_type, c.pending_question, "
                        "c.grounded_turn_id, c.visual_hypothesis, c.state_version")
PERSONAL_WORKSPACE = ("SELECT w.id FROM carvis.workspaces AS w WHERE w.kind = 'personal' "
                      "AND w.personal_owner_user_id = :u")
SNAPSHOT_IN_WORKSPACE = "SELECT s.id FROM carvis.vehicle_snapshots AS s WHERE s.id = :snapshot AND s.workspace_id = :wsid"
INSERT_CONVERSATION = ("INSERT INTO carvis.conversations AS c (vehicle_snapshot_id) VALUES (:snapshot) "
                       f"RETURNING {CONVERSATION_COLUMNS}")
GET_CONVERSATION = (f"SELECT {CONVERSATION_COLUMNS} FROM carvis.conversations AS c "
                    "WHERE c.id = :conversation AND c.user_id = :u AND c.workspace_id = ANY(:ws)")
END_CONVERSATION = ("UPDATE carvis.conversations AS c SET ended_at = now(), end_reason = 'user' "
                    "WHERE c.id = :conversation AND c.user_id = :u AND c.workspace_id = ANY(:ws) "
                    "AND c.ended_at IS NULL RETURNING c.id")
INSERT_CALL = "INSERT INTO carvis.calls (conversation_id) VALUES (:conversation) RETURNING id, generation, status"
END_CALL = ("UPDATE carvis.calls AS k SET status = 'ended', ended_at = now(), end_reason = :reason "
            "FROM carvis.conversations AS c "
            f"WHERE k.id = :call AND k.generation = :generation AND k.status IN {OPEN_CALL} "
            "AND k.workspace_id = ANY(:ws) AND c.id = k.conversation_id AND c.workspace_id = k.workspace_id "
            "AND c.user_id = :u RETURNING k.id")
# The capture: call identity and the snapshot's configuration (never the vehicle's), only while the call is current.
CAPTURE = ("SELECT k.id, k.generation, k.conversation_id, k.workspace_id, s.id, s.vehicle_id, s.vehicle_version, "
           "s.config, s.config_hash FROM carvis.calls AS k "
           "JOIN carvis.conversations AS c ON c.id = k.conversation_id AND c.workspace_id = k.workspace_id "
           "JOIN carvis.vehicle_snapshots AS s ON s.id = c.vehicle_snapshot_id AND s.workspace_id = c.workspace_id "
           "JOIN carvis.vehicles AS v ON v.id = s.vehicle_id AND v.workspace_id = s.workspace_id "
           f"WHERE k.id = :call AND c.user_id = :u AND k.workspace_id = ANY(:ws) AND {CURRENT_CALL} "
           "AND c.ended_at IS NULL AND v.archived_at IS NULL AND v.version = s.vehicle_version")
INSERT_TURN = ("INSERT INTO carvis.turns (call_id, tool_call_id, question_text, answer_text, outcome, refusal_reason, "
               "latency_ms) VALUES (:call, :tool_call_id, :question_text, :answer_text, :outcome, :refusal_reason, "
               ":latency_ms) RETURNING id")
# One statement per reference, in citation order; the admit trigger derives the links and the ordinal.
INSERT_EVIDENCE = ("INSERT INTO carvis.evidence_references (turn_id, evidence_id, state_version, digest) "
                   "VALUES (:turn, :evidence_id, :state_version, :digest)")
INSERT_EVENT = ("INSERT INTO carvis.webhook_events (call_id, event_key, response) "
                "VALUES (:call, :event_key, CAST(:response AS jsonb))")
# A replay answers only while the call is current: CURRENT_CALL, conversation open, vehicle not archived and still at the
# snapshot's version. A plain read; it writes nothing. The answer's text is only in its turn (M2 B5d; NULL for a tool
# without one, and once it has been purged).
REPLAY = ("SELECT e.response, t.answer_text FROM carvis.webhook_events AS e "
          "LEFT JOIN carvis.turns AS t ON t.call_id = e.call_id AND t.tool_call_id = e.event_key "
          "AND t.workspace_id = e.workspace_id "
          "JOIN carvis.calls AS k ON k.id = e.call_id AND k.workspace_id = e.workspace_id "
          "JOIN carvis.conversations AS c ON c.id = k.conversation_id AND c.workspace_id = k.workspace_id "
          "JOIN carvis.vehicle_snapshots AS s ON s.id = c.vehicle_snapshot_id AND s.workspace_id = c.workspace_id "
          "JOIN carvis.vehicles AS v ON v.id = s.vehicle_id AND v.workspace_id = s.workspace_id "
          "WHERE e.call_id = :call AND e.event_key = :event_key AND c.user_id = :u AND e.workspace_id = ANY(:ws) "
          f"AND {CURRENT_CALL} AND c.ended_at IS NULL AND v.archived_at IS NULL "
          "AND v.version = s.vehicle_version")
# The same for several keys: one statement, so one snapshot and one time decide whether all of them may still be sent.
READ_BACK = (REPLAY.replace("SELECT ", "SELECT e.event_key, ", 1)
             .replace("e.event_key = :event_key", "e.event_key = ANY(:event_keys)")
             .replace("clock_timestamp()", "statement_timestamp()"))
# update_state's locks, in the global order (vehicle, conversation, call); then a conditional update.
LOCK_VEHICLE = ("SELECT v.archived_at, v.version FROM carvis.vehicles AS v "
                "WHERE v.id = :vehicle AND v.workspace_id = :wsid FOR SHARE")
LOCK_CONVERSATION = ("SELECT c.ended_at FROM carvis.conversations AS c WHERE c.id = :conversation AND c.user_id = :u "
                     "AND c.workspace_id = ANY(:ws) FOR NO KEY UPDATE")
LOCK_CALL = ("SELECT k.status FROM carvis.calls AS k WHERE k.id = :call AND k.conversation_id = :conversation "
             "FOR SHARE")
STATE_LOCKS = (LOCK_VEHICLE, LOCK_CONVERSATION, LOCK_CALL)
# Asked after the locks are held, so the time spent waiting for them counts.
CALL_IS_CURRENT = f"SELECT 1 FROM carvis.calls AS k WHERE k.id = :call AND {CURRENT_CALL}"

# --- binding a call to its Vapi call (M2 B5c; used by api_v1.calls) ---------------------------------------

START_CALL = ("INSERT INTO carvis.calls (conversation_id, bind_nonce_hash) VALUES (:conversation, :nonce_hash) "
              "RETURNING id, generation, bind_expires_at")
# The caller's own call in every status: what is over or has changed is data here, never a filter.
BIND_READ = ("SELECT k.generation, k.status, k.vapi_call_id, k.bind_nonce_hash, k.workspace_id, k.conversation_id, "
             "s.vehicle_id, k.bind_expires_at > clock_timestamp() AS nonce_alive, "
             "k.bound_at <= clock_timestamp() - interval '1 hour' AS too_old, c.ended_at IS NOT NULL AS conversation_over, "
             "v.archived_at IS NOT NULL AS archived, v.version <> s.vehicle_version AS edited FROM carvis.calls AS k "
             "JOIN carvis.conversations AS c ON c.id = k.conversation_id AND c.workspace_id = k.workspace_id "
             "JOIN carvis.vehicle_snapshots AS s ON s.id = c.vehicle_snapshot_id AND s.workspace_id = c.workspace_id "
             "JOIN carvis.vehicles AS v ON v.id = s.vehicle_id AND v.workspace_id = s.workspace_id "
             "WHERE k.id = :call AND c.user_id = :u AND k.workspace_id = ANY(:ws)")
_OWN_OPEN_CONVERSATION = (
    "FROM carvis.conversations AS c "
    "JOIN carvis.vehicle_snapshots AS s ON s.id = c.vehicle_snapshot_id AND s.workspace_id = c.workspace_id "
    "JOIN carvis.vehicles AS v ON v.id = s.vehicle_id AND v.workspace_id = s.workspace_id "
    "WHERE k.id = :call AND k.workspace_id = ANY(:ws) AND c.id = k.conversation_id AND c.workspace_id = k.workspace_id "
    "AND c.user_id = :u AND c.ended_at IS NULL AND v.archived_at IS NULL AND v.version = s.vehicle_version ")
# After LOCK_VEHICLE and LOCK_CONVERSATION. The database sets bound_at.
BIND_CALL = ("UPDATE carvis.calls AS k SET status = 'bound', vapi_call_id = :vapi_call_id, bind_nonce_hash = NULL "
             f"{_OWN_OPEN_CONVERSATION}AND k.status = 'created' AND k.vapi_call_id IS NULL "
             "AND k.bind_nonce_hash = :nonce_hash AND k.bind_expires_at > clock_timestamp() RETURNING k.id")
# After the same two locks, and only right after Vapi said that this call is live. The database sets live_until: a minute, never past the hour.
CONFIRM_CALL = ("UPDATE carvis.calls AS k SET status = 'active' "
                f"{_OWN_OPEN_CONVERSATION}AND k.status IN ('bound', 'active') AND k.vapi_call_id = :vapi_call_id "
                "AND k.bound_at > clock_timestamp() - interval '1 hour' RETURNING k.id")
VAPI_CALL_TAKEN = "calls_vapi_call_id_key"
# Before a tool call is worked on (M2 B5d). 15 seconds is more than the webhook's whole deadline.
CALL_LEASE = ("SELECT k.status, COALESCE(k.live_until > clock_timestamp() + interval '15 seconds', false) "
              "FROM carvis.calls AS k "
              "JOIN carvis.conversations AS c ON c.id = k.conversation_id AND c.workspace_id = k.workspace_id "
              "WHERE k.id = :call AND c.user_id = :u AND k.workspace_id = ANY(:ws)")
# The actor, the time and the proof that the call is the caller's are the database's (0013).
INSERT_BIND_CONFLICT = ("INSERT INTO carvis.audit_events (workspace_id, action, target_id, request_id) "
                        "VALUES (:wsid, 'call_bind_conflict', :call, :request_id)")


def update_conversation(fields: tuple[str, ...]) -> str:
    """The conditional update of the activity time and the named derived-state fields (a fixed whitelist)."""
    if any(field not in STATE_FIELDS for field in fields):
        raise ValueError("unknown state field")
    sets = "".join(f", {field} = CAST(:{field} AS jsonb)" if field == "visual_hypothesis" else f", {field} = :{field}"
                   for field in fields)
    return (f"UPDATE carvis.conversations AS c SET last_activity_at = now(){sets} "
            "WHERE c.id = :conversation AND c.user_id = :u AND c.workspace_id = ANY(:ws) AND c.ended_at IS NULL "
            "AND c.id = (SELECT k.conversation_id FROM carvis.calls AS k WHERE k.id = :call) RETURNING c.id")


# --- results ------------------------------------------------------------------------------------------

class ConversationRefused(Exception):
    """A refusal with one of :data:`CODES`; carries no database text."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Conversation:
    id: uuid.UUID
    workspace_id: uuid.UUID
    vehicle_snapshot_id: uuid.UUID
    created_at: datetime
    last_activity_at: datetime
    ended_at: datetime | None
    end_reason: str | None
    work_component: str | None
    work_operation: str | None
    work_spec_type: str | None
    pending_question: str | None
    grounded_turn_id: uuid.UUID | None
    visual_hypothesis: dict | None
    state_version: int
    # Every conversation is bound to a confirmed snapshot (doc 03); there is no unconfirmed state.
    vehicle_confirmed: bool = True


@dataclass(frozen=True)
class Call:
    id: uuid.UUID
    conversation_id: uuid.UUID
    generation: int
    status: str


@dataclass(frozen=True)
class Capture:
    """What a request may use, captured when it begins (doc 03): the call generation and the snapshot's
    configuration. The lookup between :meth:`DurableConversationStore.capture` and ``release`` reads only this."""
    call_id: uuid.UUID
    generation: int
    conversation_id: uuid.UUID
    workspace_id: uuid.UUID
    snapshot_id: uuid.UUID
    vehicle_id: uuid.UUID
    vehicle_version: int
    config: dict
    config_hash: str


@dataclass(frozen=True)
class EvidenceReference:
    """One recorded evidence reference of an answer (M2 B6a): the evidence record's ID, its state version as recorded
    (opaque; never interpreted here) and a 64-hex SHA-256 digest. No foreign key until B7a's evidence schema exists."""
    evidence_id: uuid.UUID
    state_version: int
    digest: str


@dataclass(frozen=True)
class Released:
    """A committed release: ``response`` may now leave the store."""
    response: dict
    turn_id: uuid.UUID | None = None
    replayed: bool = False


@dataclass(frozen=True)
class Refused:
    code: str


class _LastCheckFailed(Exception):
    """Undoes the turn's SAVEPOINT."""


# --- input checks (before any SQL) --------------------------------------------------------------------

def _invalid() -> ConversationRefused:
    return ConversationRefused(INVALID_INPUT)


def _uuid(value) -> uuid.UUID:
    if not isinstance(value, uuid.UUID):
        raise _invalid()
    return value


def _text(value, maximum: int, *, optional: bool = True) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not 1 <= len(value) <= maximum:
        raise _invalid()
    try:
        storable_text(value)
    except ValueError:
        raise _invalid() from None
    return value


def _key(value) -> str:
    """A tool-call ID or event key: 1–128 characters, storable, no control characters."""
    _text(value, MAX_KEY, optional=False)
    if any(unicodedata.category(ch) == "Cc" for ch in value):
        raise _invalid()
    return value


def _code(value, pattern: re.Pattern[str]) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise _invalid()
    return value


def _looks_like_json(value: str) -> bool:
    stripped = value.strip()
    if not stripped or stripped[0] not in "{[":
        return False
    try:
        json.loads(stripped)
    except ValueError:
        return False
    return True


def _check_structure(value, *, depth: int = 0) -> None:
    """Strings storable, no vehicle-bearing key at any depth, no JSON encoded inside a string."""
    if depth > 32:
        raise _invalid()
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or key.casefold() in VEHICLE_KEYS:
                raise _invalid()
            if key:
                _text(key, MAX_RESPONSE_BYTES, optional=False)
            _check_structure(item, depth=depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_structure(item, depth=depth + 1)
    elif isinstance(value, str):
        if value:
            _text(value, MAX_RESPONSE_BYTES, optional=False)
        if _looks_like_json(value):
            raise _invalid()
    elif value is None or isinstance(value, (bool, int, float)):
        return
    else:
        raise _invalid()


def _json_object(value, maximum: int) -> str:
    if not isinstance(value, dict):
        raise _invalid()
    _check_structure(value)
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        size = len(encoded.encode("utf-8"))
    except (TypeError, ValueError, UnicodeEncodeError):
        raise _invalid() from None
    if size > maximum:
        raise _invalid()
    return encoded


def _evidence(references) -> list[dict[str, Any]]:
    """At most :data:`MAX_EVIDENCE` :class:`EvidenceReference` values, each valid, no evidence ID twice."""
    if not isinstance(references, (list, tuple)) or len(references) > MAX_EVIDENCE:
        raise _invalid()
    params: list[dict[str, Any]] = []
    seen: set[uuid.UUID] = set()
    for reference in references:
        if not isinstance(reference, EvidenceReference):
            raise _invalid()
        evidence_id = _uuid(reference.evidence_id)
        version = reference.state_version
        if isinstance(version, bool) or not isinstance(version, int) or not 0 <= version <= PG_INT_MAX:
            raise _invalid()
        if not isinstance(reference.digest, str) or not _DIGEST.fullmatch(reference.digest):
            raise _invalid()
        if evidence_id in seen:
            raise _invalid()
        seen.add(evidence_id)
        params.append({"evidence_id": evidence_id, "state_version": version, "digest": reference.digest})
    return params


def _state(changes: dict[str, Any]) -> dict[str, Any]:
    """Derived-state changes: known fields only, each valid or None (cleared)."""
    params: dict[str, Any] = {}
    for field, value in changes.items():
        if field not in STATE_FIELDS:
            raise _invalid()
        if field in ("work_component", "work_operation", "work_spec_type"):
            params[field] = _code(value, _CODE)
        elif field == "pending_question":
            params[field] = _text(value, MAX_QUESTION)
        elif field == "grounded_turn_id":
            params[field] = None if value is None else _uuid(value)
        else:
            params[field] = None if value is None else _json_object(value, MAX_VISUAL_BYTES)
    return params


def _turn(capture, tool_call_id, outcome, response, question_text, answer_text, refusal_reason, latency_ms, state,
          evidence) -> tuple[dict, dict, dict, list]:
    """The checked parameters of a turn, its event, its state and its references. Raises :class:`ConversationRefused`."""
    params = {"call": capture.call_id, "tool_call_id": _key(tool_call_id),
              "question_text": _text(question_text, MAX_QUESTION),
              "answer_text": _text(answer_text, MAX_ANSWER),
              "outcome": outcome if outcome in OUTCOMES else None,
              "refusal_reason": _code(refusal_reason, _REASON), "latency_ms": latency_ms}
    if params["outcome"] is None or (outcome == "answered" and refusal_reason is not None):
        raise _invalid()
    if latency_ms is not None and (isinstance(latency_ms, bool) or not isinstance(latency_ms, int)
                                   or not 0 <= latency_ms <= PG_INT_MAX):
        raise _invalid()
    event = {"call": capture.call_id, "event_key": tool_call_id, "response": _json_object(response, MAX_RESPONSE_BYTES)}
    return params, event, _state(state or {}), _evidence(evidence)


def _user(user) -> ProvisionedUser:
    if not isinstance(user, ProvisionedUser):
        raise TypeError("the store takes the verified principal (ProvisionedUser)")
    return user


def _capture(capture) -> Capture:
    if not isinstance(capture, Capture):
        raise TypeError("the store takes a Capture from capture()")
    return capture


# --- database errors ----------------------------------------------------------------------------------

def _diagnostics(exc: DBAPIError) -> tuple[str | None, str | None]:
    orig = getattr(exc, "orig", None)
    return getattr(orig, "sqlstate", None), getattr(getattr(orig, "diag", None), "constraint_name", None)


def _refusal(exc: DBAPIError) -> str | None:
    state, constraint = _diagnostics(exc)
    if constraint is None:
        return None
    if state == "23514" and constraint.startswith(_INPUT_CHECKS) and constraint.endswith("_value"):
        return INVALID_INPUT
    return _REFUSALS.get(constraint)


def _session_prefix(conversation_id: uuid.UUID) -> str:
    return conversation_id.hex[:8]


# --- the store ----------------------------------------------------------------------------------------

class DurableConversationStore:
    """Holds nothing but the request-session factory (``db.context.create_request_session_factory``)."""

    def __init__(self, session_factory):
        self._factory = session_factory

    @asynccontextmanager
    async def _transaction(self, user: ProvisionedUser, deadline: float | None) -> AsyncIterator:
        """The store's own tenant transaction: committed when the block exits normally, rolled back otherwise. The
        deadline (an absolute event-loop time) bounds the whole transaction, commit included."""
        timeout = asyncio.timeout_at(deadline) if deadline is not None else nullcontext()
        async with timeout:
            async with tenant_session(self._factory, _user(user)) as session:
                yield session

    @staticmethod
    def _workspaces(session) -> list[uuid.UUID]:
        return sorted(session.info.get(WORKSPACES_KEY, frozenset()))

    @staticmethod
    async def _write(session, statement: str, params: dict):
        """One write in a SAVEPOINT: a refusal leaves the transaction usable and is mapped by constraint name."""
        try:
            async with session.begin_nested():
                return await session.execute(text(statement), params), None
        except DBAPIError as exc:
            return None, exc

    # -- conversations --------------------------------------------------------------------------------

    async def create(self, user: ProvisionedUser, workspace_id: uuid.UUID | None, snapshot_id: uuid.UUID, *,
                     deadline: float | None = None) -> Conversation:
        """Start a conversation on a confirmed snapshot in the selected workspace (``None``: personal). Ends the user's
        other open conversations and their calls in the same transaction. Raises :class:`ConversationRefused`."""
        _uuid(snapshot_id)
        if workspace_id is not None:
            _uuid(workspace_id)
        started = time.monotonic()
        async with self._transaction(user, deadline) as session:
            if workspace_id is None:
                rows = (await session.execute(text(PERSONAL_WORKSPACE), {"u": user.user_id})).all()
                if len(rows) != 1:
                    raise ConversationRefused(NOT_FOUND)
                workspace_id = rows[0][0]
            elif workspace_id not in session.info.get(WORKSPACES_KEY, frozenset()):
                raise ConversationRefused(NOT_FOUND)
            # The trigger alone would accept a snapshot in any of the caller's workspaces (I-06).
            if (await session.execute(text(SNAPSHOT_IN_WORKSPACE),
                                      {"snapshot": snapshot_id, "wsid": workspace_id})).first() is None:
                raise ConversationRefused(NOT_FOUND)
            result, error = await self._write(session, INSERT_CONVERSATION, {"snapshot": snapshot_id})
            if error is not None:
                code = _refusal(error)
                if code is None:
                    raise error
                raise ConversationRefused(code)
            conversation = Conversation(*result.one())
        log_event(logger, logging.INFO, "conversation_created", session=_session_prefix(conversation.id),
                  elapsed_ms=round((time.monotonic() - started) * 1000))
        return conversation

    async def get(self, user: ProvisionedUser, conversation_id: uuid.UUID, *,
                  deadline: float | None = None) -> Conversation | None:
        if not isinstance(conversation_id, uuid.UUID):
            return None
        async with self._transaction(user, deadline) as session:
            row = (await session.execute(text(GET_CONVERSATION), {
                "conversation": conversation_id, "u": user.user_id, "ws": self._workspaces(session)})).first()
        return Conversation(*row) if row is not None else None

    async def end(self, user: ProvisionedUser, conversation_id: uuid.UUID, *, deadline: float | None = None) -> bool:
        """End the caller's own open conversation (and, in the database, its calls). ``False`` when there is none."""
        if not isinstance(conversation_id, uuid.UUID):
            return False
        async with self._transaction(user, deadline) as session:
            row = (await session.execute(text(END_CONVERSATION), {
                "conversation": conversation_id, "u": user.user_id, "ws": self._workspaces(session)})).first()
        if row is not None:
            log_event(logger, logging.INFO, "conversation_ended", session=_session_prefix(conversation_id),
                      outcome="user")
        return row is not None

    # -- calls ----------------------------------------------------------------------------------------

    async def start_call(self, user: ProvisionedUser, conversation_id: uuid.UUID, opening_question: str | None = None,
                         *, deadline: float | None = None) -> Call:
        """A new call generation on the caller's open conversation; supersedes the open call. ``opening_question``
        becomes the pending question. Raises :class:`ConversationRefused`."""
        _uuid(conversation_id)
        question = _text(opening_question, MAX_QUESTION)
        async with self._transaction(user, deadline) as session:
            result, error = await self._write(session, INSERT_CALL, {"conversation": conversation_id})
            if error is not None:
                code = _refusal(error)
                if code is None:
                    raise error
                raise ConversationRefused(code)
            call_id, generation, status = result.one()
            if question is not None:
                params = {"conversation": conversation_id, "call": call_id, "u": user.user_id,
                          "ws": self._workspaces(session), "pending_question": question}
                if (await session.execute(text(update_conversation(("pending_question",))), params)).first() is None:
                    raise ConversationRefused(CONVERSATION_ENDED)  # unreachable: the call insert locked it open
        log_event(logger, logging.INFO, "call_started", session=_session_prefix(conversation_id),
                  generation=generation, has_opening_question=question is not None)
        return Call(call_id, conversation_id, generation, status)

    async def end_call(self, user: ProvisionedUser, call_id: uuid.UUID, generation: int, reason: str, *,
                       deadline: float | None = None) -> bool:
        """End the caller's own call of that generation if it is still open. ``reason`` is a closed code
        (:data:`END_CALL_REASONS`); phone-supplied text is never stored."""
        _uuid(call_id)
        if reason not in END_CALL_REASONS or isinstance(generation, bool) or not isinstance(generation, int) \
                or not 1 <= generation <= PG_INT_MAX:
            raise _invalid()
        async with self._transaction(user, deadline) as session:
            row = (await session.execute(text(END_CALL), {
                "call": call_id, "generation": generation, "reason": reason, "u": user.user_id,
                "ws": self._workspaces(session)})).first()
        log_event(logger, logging.INFO, "call_ended", generation=generation, outcome=reason if row else "not_current")
        return row is not None

    async def lease(self, user: ProvisionedUser, call_id: uuid.UUID, *,
                    deadline: float | None = None) -> tuple[str, bool] | None:
        """The status of the caller's own call, and whether Vapi's last answer "live" still counts for a whole request."""
        async with self._transaction(user, deadline) as session:
            row = (await session.execute(text(CALL_LEASE), {
                "call": _uuid(call_id), "u": user.user_id, "ws": self._workspaces(session)})).first()
        return (row[0], row[1]) if row is not None else None

    async def confirm_live(self, user: ProvisionedUser, call_id: uuid.UUID, vapi_call_id: str, *,
                           deadline: float | None = None) -> bool:
        """Only right after Vapi said that this call is live: count that answer for another minute. ``False`` when the
        call, its conversation or its vehicle is no longer current. The locks come first, in the global order: without
        them the statement could read the version before an edit and commit after it."""
        async with self._transaction(user, deadline) as session:
            params = {"call": _uuid(call_id), "u": user.user_id, "ws": self._workspaces(session)}
            row = (await session.execute(text(BIND_READ), params)).first()
            if row is None:
                return False
            await session.execute(text(LOCK_VEHICLE), {"vehicle": row.vehicle_id, "wsid": row.workspace_id})
            await session.execute(text(LOCK_CONVERSATION), {**params, "conversation": row.conversation_id})
            result, error = await self._write(session, CONFIRM_CALL, {**params, "vapi_call_id": vapi_call_id})
            if error is not None and _refusal(error) is None:
                raise error
            return error is None and result.first() is not None

    # -- the request path -----------------------------------------------------------------------------

    async def capture(self, user: ProvisionedUser, call_id: uuid.UUID, *,
                      deadline: float | None = None) -> Capture | None:
        """The call and snapshot a request runs against, or ``None`` unless the call is the caller's current call."""
        if not isinstance(call_id, uuid.UUID):
            return None
        async with self._transaction(user, deadline) as session:
            row = (await session.execute(text(CAPTURE), {
                "call": call_id, "u": user.user_id, "ws": self._workspaces(session)})).first()
        return Capture(*row) if row is not None else None

    async def release(self, user: ProvisionedUser, capture: Capture, *, tool_call_id: str, outcome: str,
                      response: dict, question_text: str | None = None, answer_text: str | None = None,
                      refusal_reason: str | None = None, latency_ms: int | None = None,
                      state: dict[str, Any] | None = None, evidence: tuple[EvidenceReference, ...] = (),
                      deadline: float | None = None) -> Released | Refused:
        """Persist the turn, its evidence references (in citation order), its webhook event and any derived state,
        and commit; only then return the response.

        Refused (nothing written) unless the captured call is still current, checked under locks in the transaction
        that persists the turn. A duplicate ``tool_call_id`` on the current call returns the stored response and writes
        no reference."""
        _capture(capture)
        try:
            checked = _turn(capture, tool_call_id, outcome, response, question_text, answer_text, refusal_reason,
                            latency_ms, state, evidence)
        except ConversationRefused as refused:
            return Refused(refused.code)
        started = time.monotonic()
        async with self._transaction(user, deadline) as session:
            outcome_of = await self._persist(session, user, capture, INSERT_TURN, *checked)
        # The transaction has committed: the response may leave the store.
        log_event(logger, logging.INFO, "turn_released", session=_session_prefix(capture.conversation_id),
                  generation=capture.generation, tool_call_id=tool_call_id,
                  outcome=outcome_of.code if isinstance(outcome_of, Refused) else
                  ("replayed" if outcome_of.replayed else "released"),
                  elapsed_ms=round((time.monotonic() - started) * 1000))
        if isinstance(outcome_of, Released) and not outcome_of.replayed:
            return Released(response, outcome_of.turn_id)
        return outcome_of

    async def _release_in(self, session, user: ProvisionedUser, capture: Capture, *, tool_call_id: str, outcome: str,
                         response: dict, question_text: str | None = None, answer_text: str | None = None,
                         refusal_reason: str | None = None, latency_ms: int | None = None,
                         evidence: tuple[EvidenceReference, ...] = (),
                         last: Callable[[Any], Awaitable[bool]] | None = None) -> Released | Refused:
        """``release`` in a transaction of :meth:`_transaction` that the caller commits: only ``brain.answer`` (M2 B7e, the
        answer transaction), which reads the evidence in the transaction that records the turn. Private, so that no public
        method takes a session (T-STORE-5).
        ``last`` runs as the last statement in the turn's SAVEPOINT; if it says no, nothing of the turn is kept and the
        result is ``Refused(LAST_CHECK_FAILED)``. Nothing may leave before the caller's commit has succeeded."""
        _capture(capture)
        try:
            checked = _turn(capture, tool_call_id, outcome, response, question_text, answer_text, refusal_reason,
                            latency_ms, None, evidence)
        except ConversationRefused as refused:
            return Refused(refused.code)
        return await self._persist(session, user, capture, INSERT_TURN, *checked, last=last)

    async def record_event(self, user: ProvisionedUser, capture: Capture, event_key: str, response: dict,
                           state: dict[str, Any] | None = None, *,
                           deadline: float | None = None) -> Released | Refused:
        """A non-lookup tool result: the event and any state change commit together, on the current call only."""
        _capture(capture)
        try:
            event = {"call": capture.call_id, "event_key": _key(event_key),
                     "response": _json_object(response, MAX_RESPONSE_BYTES)}
            changes = _state(state or {})
        except ConversationRefused as refused:
            return Refused(refused.code)
        async with self._transaction(user, deadline) as session:
            outcome_of = await self._persist(session, user, capture, None, None, event, changes)
        log_event(logger, logging.INFO, "event_recorded", session=_session_prefix(capture.conversation_id),
                  generation=capture.generation, tool_call_id=event_key,
                  outcome=outcome_of.code if isinstance(outcome_of, Refused) else
                  ("replayed" if outcome_of.replayed else "released"))
        if isinstance(outcome_of, Released) and not outcome_of.replayed:
            return Released(response)
        return outcome_of

    async def _persist(self, session, user, capture, turn_sql, turn_params, event_params, changes, references=(),
                       last=None):
        workspaces = self._workspaces(session)
        turn_id = None
        updated = None
        update = update_conversation(tuple(changes))
        try:
            # One SAVEPOINT for the turn, its references, the event and the state: a refusal of any of them undoes
            # them all.
            async with session.begin_nested():
                if turn_sql is not None:
                    turn_id = (await session.execute(text(turn_sql), turn_params)).scalar_one()
                    for reference in references:
                        await session.execute(text(INSERT_EVIDENCE), {"turn": turn_id, **reference})
                await session.execute(text(INSERT_EVENT), event_params)
                updated = (await session.execute(text(update), {
                    "conversation": capture.conversation_id, "call": capture.call_id, "u": user.user_id,
                    "ws": workspaces, **changes})).first()
                if last is not None and updated is not None and not await last(session):
                    raise _LastCheckFailed
        except _LastCheckFailed:
            return Refused(LAST_CHECK_FAILED)
        except DBAPIError as exc:
            _, constraint = _diagnostics(exc)
            if constraint in DUPLICATE_KEYS:
                # A duplicate on the current call (the admit trigger has just checked it under locks): the stored
                # response, written nothing new.
                stored = (await session.execute(text(REPLAY), {
                    "call": capture.call_id, "event_key": event_params["event_key"], "u": user.user_id,
                    "ws": workspaces})).first()
                return Released(stored[0], replayed=True) if stored is not None else Refused(CALL_NOT_CURRENT)
            code = _refusal(exc)
            if code is None:
                raise
            return Refused(code)
        if updated is None:
            raise ConversationRefused(CONVERSATION_ENDED)  # unreachable: the admit trigger holds the conversation
        return Released({}, turn_id)

    async def update_state(self, user: ProvisionedUser, capture: Capture, *, deadline: float | None = None,
                           **changes) -> bool:
        """Write derived state on behalf of the captured call, only while it is still current (under locks)."""
        _capture(capture)
        params = _state(changes)
        async with self._transaction(user, deadline) as session:
            workspaces = self._workspaces(session)
            vehicle = (await session.execute(text(LOCK_VEHICLE), {
                "vehicle": capture.vehicle_id, "wsid": capture.workspace_id})).first()
            conversation = (await session.execute(text(LOCK_CONVERSATION), {
                "conversation": capture.conversation_id, "u": user.user_id, "ws": workspaces})).first()
            call = (await session.execute(text(LOCK_CALL), {
                "call": capture.call_id, "conversation": capture.conversation_id})).first()
            live = (await session.execute(text(CALL_IS_CURRENT), {"call": capture.call_id})).first()
            current = (vehicle is not None and vehicle[0] is None and vehicle[1] == capture.vehicle_version
                       and conversation is not None and conversation[0] is None
                       and call is not None and live is not None)
            if current:
                result, error = await self._write(session, update_conversation(tuple(params)), {
                    "conversation": capture.conversation_id, "call": capture.call_id, "u": user.user_id,
                    "ws": workspaces, **params})
                if error is not None:
                    code = _refusal(error)
                    if code is None:
                        raise error
                    raise ConversationRefused(code)
                current = result.first() is not None
        log_event(logger, logging.INFO, "state_updated", session=_session_prefix(capture.conversation_id),
                  generation=capture.generation, outcome="written" if current else "not_current")
        return current

    async def replay(self, user: ProvisionedUser, call_id: uuid.UUID, event_key: str, *,
                     deadline: float | None = None) -> dict | None:
        """The stored response for ``event_key``, only while the call is the caller's current call. Writes nothing."""
        if not isinstance(call_id, uuid.UUID):
            return None
        try:
            _key(event_key)
        except ConversationRefused:
            return None
        async with self._transaction(user, deadline) as session:
            row = (await session.execute(text(REPLAY), {
                "call": call_id, "event_key": event_key, "u": user.user_id, "ws": self._workspaces(session)})).first()
        return row[0] if row is not None else None

    async def read_back(self, user: ProvisionedUser, call_id: uuid.UUID, event_keys: list[str], *,
                        deadline: float | None = None) -> dict[str, tuple[dict, str | None]]:
        """What may be sent now (M2 B5d): the stored response and the answer's text for each key, read by one statement
        in a new transaction, so there is something for every key or, unless the call is still current, for none."""
        async with self._transaction(user, deadline) as session:
            rows = await session.execute(text(READ_BACK), {
                "call": _uuid(call_id), "event_keys": [_key(key) for key in event_keys], "u": user.user_id,
                "ws": self._workspaces(session)})
            return {key: (response, answer) for key, response, answer in rows}
