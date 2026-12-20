"""The structured intent schema and its strict validator (ADR-0013 mechanism M1; VC-2).

An intent model (the fixture model here, a device or production model later) emits **one JSON object** against this schema.
The schema has **no free-text field**: only enumerations (intent, control, action, phrase ID, slot keys and values from the
Brain's reviewed vocabulary), a confidence number, an index into a server-provided candidate list, and transcript spans as
character offsets (Unicode code points of the transcript as received).

Fields (``version``, ``intent`` and ``confidence`` are required; every other field may be absent, which means null):

- ``version``: ``1``.
- ``intent``: one of :data:`INTENTS`. ``technical`` and ``unknown`` go to the Brain (the router's default).
- ``confidence``: a finite number from 0 to 1.
- ``control``: one of :data:`CONTROLS`, present exactly when ``intent`` is ``control``.
- ``action``: one of :data:`ACTIONS`, present exactly when ``intent`` is ``action``.
- ``phrase_id``: an ID of the reviewed phrase library; never with ``technical`` or ``unknown``.
- ``slots``: only with ``technical``; an object from slot keys (:data:`SLOTS`) to ``{value, source, span}``: ``value`` from
  the reviewed vocabulary, ``source`` ``heard`` (with the ``span`` where it was heard) or ``inherited`` (``span`` null).
- ``target``: only with ``action`` or ``vehicle_identify``; an index into the candidate list the server offered.
- ``span``: only with ``action``; the transcript span of the technician's own words (a draft, VC-5).

The validator accepts exactly this: no extra field, exact types (a boolean is not a number), enumerations compared exactly,
spans inside the transcript. Anything else is :class:`Rejected` with a reason code, and the router treats it as ``unknown``
with a reviewed clarification phrase. A provider's structured-output mode is a convenience, never the guarantee.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from brain.questions import COMPONENTS, OPERATIONS, POSITIONS, PROCEDURE, PROPERTIES, SPECIFICATION

VERSION = 1
TECHNICAL, UNKNOWN, CONTROL, ACTION = "technical", "unknown", "control", "action"
INTENTS = (TECHNICAL, UNKNOWN, "greeting", "thanks", "which_vehicle", "vehicle_identify", ACTION, CONTROL)
CONTROLS = ("stop", "wait", "repeat", "continue", "end")
ACTIONS = ("start_job", "add_observation", "request_review", "complete_job", "job_status")
SOURCES = ("heard", "inherited")
# The Brain's reviewed vocabulary (brain.questions): slot keys and the values each may take.
SLOTS: dict[str, tuple[str, ...]] = {
    "kind": (SPECIFICATION, PROCEDURE),
    "component": tuple(COMPONENTS),
    "property": tuple(PROPERTIES),
    "operation": tuple(OPERATIONS),
    **{name: tuple(values) for name, values in POSITIONS.items()},
}
FIELDS = ("version", "intent", "confidence", "control", "action", "phrase_id", "slots", "target", "span")
REQUIRED = ("version", "intent", "confidence")
SLOT_FIELDS = ("value", "source", "span")
MAX_CANDIDATES = 32
# Why an output was rejected: logged and audited, never the output itself.
REJECTIONS = ("not_object", "unknown_field", "missing_field", "version", "intent", "confidence", "control", "action",
              "phrase_id", "slots", "target", "span", "inconsistent")
# Every string an accepted intent can serialize to (the property test checks the re-serialization against it).
ENUMERATIONS = frozenset((*INTENTS, *CONTROLS, *ACTIONS, *SOURCES, *SLOTS, *(v for vs in SLOTS.values() for v in vs)))


@dataclass(frozen=True)
class Slot:
    value: str
    source: str
    span: tuple[int, int] | None


@dataclass(frozen=True)
class Intent:
    """An accepted model output: enumerations, numbers and offsets only."""
    intent: str
    confidence: float
    control: str | None = None
    action: str | None = None
    phrase_id: str | None = None
    slots: tuple[tuple[str, Slot], ...] = ()
    target: int | None = None
    span: tuple[int, int] | None = None

    def inherited(self) -> tuple[str, ...]:
        return tuple(key for key, slot in self.slots if slot.source == "inherited")

    def serialize(self) -> dict[str, Any]:
        return {"version": VERSION, "intent": self.intent, "confidence": self.confidence, "control": self.control,
                "action": self.action, "phrase_id": self.phrase_id,
                "slots": {key: {"value": slot.value, "source": slot.source,
                                "span": list(slot.span) if slot.span else None} for key, slot in self.slots},
                "target": self.target, "span": list(self.span) if self.span else None}


@dataclass(frozen=True)
class Rejected:
    """A model output that is not an :class:`Intent`. ``reason`` is one of :data:`REJECTIONS`."""
    reason: str


class _Invalid(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _enum(value: Any, allowed, reason: str, *, nullable: bool = True) -> str | None:
    if value is None and nullable:
        return None
    if type(value) is not str or value not in allowed:
        raise _Invalid(reason)
    return value


def _index(value: Any, size: int, reason: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 0 <= value < size:
        raise _Invalid(reason)
    return value


def _span(value: Any, transcript: str, reason: str) -> tuple[int, int] | None:
    if value is None:
        return None
    if type(value) not in (list, tuple) or len(value) != 2 or any(type(v) is not int for v in value):
        raise _Invalid(reason)
    start, end = value
    if not 0 <= start < end <= len(transcript):
        raise _Invalid(reason)
    return start, end


def _confidence(value: Any) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
        raise _Invalid("confidence")
    return float(value)


def _slots(value: Any, transcript: str) -> tuple[tuple[str, Slot], ...]:
    if value is None:
        return ()
    if type(value) is not dict or len(value) > len(SLOTS):
        raise _Invalid("slots")
    slots = []
    for key in sorted(value, key=lambda k: (type(k) is not str, str(k))):
        item = value[key]
        if type(key) is not str or key not in SLOTS or type(item) is not dict or set(item) != set(SLOT_FIELDS) \
                or any(type(name) is not str for name in item):
            raise _Invalid("slots")
        slot = Slot(_enum(item["value"], SLOTS[key], "slots", nullable=False),
                    _enum(item["source"], SOURCES, "slots", nullable=False), _span(item["span"], transcript, "slots"))
        if (slot.source == "heard") != (slot.span is not None):
            raise _Invalid("slots")
        slots.append((key, slot))
    return tuple(slots)


def validate(output: Any, transcript: str, *, phrase_ids, candidates: int = 0) -> Intent | Rejected:
    """``output`` (a parsed JSON value from any intent model) as an :class:`Intent`, or :class:`Rejected`. ``phrase_ids`` are
    the reviewed library's IDs; ``candidates`` is the length of the candidate list the server offered (none in VC-2)."""
    try:
        return _validated(output, transcript, frozenset(phrase_ids), candidates)
    except _Invalid as invalid:
        return Rejected(invalid.reason)
    except RecursionError:  # unreachable: only ``slots`` is descended into, one level
        return Rejected("not_object")


def _validated(output: Any, transcript: str, phrase_ids: frozenset, candidates: int) -> Intent:
    if type(output) is not dict:
        raise _Invalid("not_object")
    if any(type(name) is not str or name not in FIELDS for name in output):
        raise _Invalid("unknown_field")
    if any(name not in output for name in REQUIRED):
        raise _Invalid("missing_field")
    if type(output["version"]) is not int or output["version"] != VERSION:
        raise _Invalid("version")
    intent = _enum(output["intent"], INTENTS, "intent", nullable=False)
    found = Intent(
        intent=intent, confidence=_confidence(output["confidence"]),
        control=_enum(output.get("control"), CONTROLS, "control"),
        action=_enum(output.get("action"), ACTIONS, "action"),
        phrase_id=_enum(output.get("phrase_id"), phrase_ids, "phrase_id"),
        slots=_slots(output.get("slots"), transcript),
        target=_index(output.get("target"), min(candidates, MAX_CANDIDATES), "target"),
        span=_span(output.get("span"), transcript, "span"))
    consistent = ((found.control is not None) == (intent == CONTROL)
                  and (found.action is not None) == (intent == ACTION)
                  and (not found.slots or intent == TECHNICAL)
                  and (found.phrase_id is None or intent not in (TECHNICAL, UNKNOWN))
                  and (found.target is None or intent in (ACTION, "vehicle_identify"))
                  and (found.span is None or intent == ACTION))
    if not consistent:
        raise _Invalid("inconsistent")
    return found


def confidence_bucket(confidence: float | None) -> str:
    if confidence is None:
        return "none"
    return "high" if confidence >= 0.9 else "medium" if confidence >= 0.6 else "low"
