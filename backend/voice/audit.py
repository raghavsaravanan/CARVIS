"""The routing audit event (ADR-0013 mechanism M8; VC-2).

Every utterance on a session the caller owns leaves exactly one event (the rule is in ``api_v1.voice_sessions``), and the
event holds no text: the conversation's log prefix and the call generation, the turn as an 8-hex-digit prefix, the
intent, the route, the model and its version, the schema result, the grounding result, the guard result, whether a
fallback was taken, the inherited slot keys, a confidence bucket, the outcome and the latency. Every value is a
code from a closed list registered with the log allowlist (``log_config``), so a transcript, a phrase or a model's output
cannot reach it.

**Stored (VC-4a).** Each event is also a row of ``carvis.audit_events`` (action ``voice_routing``, migration 0024:
append-only for every role, unreadable by every runtime role, kept one year under ADR-0009): :func:`store` writes the
same values, with the full IDs of the session (its call) and the turn instead of their log prefixes, and the request ID.
The database proves that the session is a call of the current user and the turn one of that call, and its constraints
admit only lower-case codes in every enumeration column, so no text fits. The structured log line
``voice_utterance_routed`` (:data:`SINK`) stays, for correlation with the other log lines.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import asdict, dataclass
from typing import Callable

from sqlalchemy import text

from log_config import log_event, register_values
from voice import fixture_model, guard, intents, phrases, router

logger = logging.getLogger("carvis.voice")
EVENT = "voice_utterance_routed"
MODELS = (fixture_model.MODEL_ID, "device")
MODEL_VERSIONS = (fixture_model.MODEL_VERSION, "unversioned")
SCHEMA_RESULTS = ("valid", *intents.REJECTIONS)
GROUNDING_RESULTS = ("not_applicable",)  # the resolver and its grounding check are VC-4
GUARD_RESULTS = ("not_applicable", *guard.RESULTS)  # not_applicable: a Brain turn, which the guard never sees
CONFIDENCE_BUCKETS = ("none", "low", "medium", "high")


@dataclass(frozen=True)
class RoutingEvent:
    session: str  # the conversation's log prefix (conversation_store.store._session_prefix), as the store's lines
    generation: int  # the session's call generation
    turn: str | None
    intent: str
    route: str
    model: str
    model_version: str
    schema_result: str
    grounding_result: str
    guard_result: str
    fallback: bool
    inherited_slots: tuple[str, ...]
    confidence_bucket: str
    phrase: str | None
    outcome: str
    elapsed_ms: int


def _log(event: RoutingEvent) -> None:
    fields = asdict(event)
    fields["inherited_slots"] = list(event.inherited_slots)
    log_event(logger, logging.INFO, EVENT, **fields)


SINK: Callable[[RoutingEvent], None] = _log


def emit(event: RoutingEvent) -> None:
    SINK(event)


STORE = ("INSERT INTO carvis.audit_events (workspace_id, action, target_id, request_id, turn_id, intent, route, model, "
         "model_version, schema_result, grounding_result, guard_result, fallback, inherited_slots, confidence_bucket, "
         "phrase, outcome, elapsed_ms) VALUES (:workspace, 'voice_routing', :session, :request_id, :turn, :intent, :route, "
         ":model, :model_version, :schema_result, :grounding_result, :guard_result, :fallback, "
         "CAST(:inherited_slots AS text[]), :confidence_bucket, :phrase, :outcome, :elapsed_ms)")


async def store(session, event: RoutingEvent, *, workspace: uuid.UUID, call: uuid.UUID, turn: uuid.UUID | None,
                request_id: str) -> None:
    """The event as a ``voice_routing`` row, in ``session``'s tenant transaction (the caller's own)."""
    fields = {name: value for name, value in asdict(event).items() if name not in ("session", "generation", "turn")}
    await session.execute(text(STORE), {**fields, "inherited_slots": list(event.inherited_slots), "workspace": workspace,
                                         "session": call, "turn": turn, "request_id": request_id})


register_values("intent", intents.INTENTS)
register_values("route", router.ROUTES)
register_values("model", MODELS)
register_values("model_version", MODEL_VERSIONS)
register_values("schema_result", SCHEMA_RESULTS)
register_values("grounding_result", GROUNDING_RESULTS)
register_values("guard_result", GUARD_RESULTS)
register_values("confidence_bucket", CONFIDENCE_BUCKETS)
register_values("phrase", tuple(phrases.LIBRARY.phrases))
register_values("inherited_slots", tuple(intents.SLOTS))
