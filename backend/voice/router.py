"""The router of the conversational plane (ADR-0013 §2; VC-2). Pure: it decides, the route handler acts.

- **Default to the Brain.** ``technical`` and ``unknown``, and any other intent below :data:`THRESHOLD`, go to the Brain:
  an utterance that may be technical and is not positively classified as something else is the Brain's, which
  clarifies or refuses with its own fixed text.
- **Rejected output** (M1): treated as ``unknown`` with a reviewed clarification phrase (the library's ``clarify``).
- **Phrases** (M5): a positively classified greeting, thanks, vehicle question, vehicle description or workflow request gets a
  reviewed phrase. The model's ``phrase_id`` is used only if the library allows it for that intent; otherwise the intent's
  default phrase, recorded as a fallback.
- **Controls**: ``stop``, ``wait``, ``repeat``, ``continue`` and ``end`` get their reviewed acknowledgement. Repeat and
  continue of a protected readout need speech tickets and stored segments (VC-3); until then the phrase asks for the
  question again.

VC-2 limits, by design: a vehicle description never changes the vehicle (D-19; candidates and on-screen confirmation are
VC-5), and a workflow request is never a proposal (VC-5); both get a phrase that points to the screen.
"""
from __future__ import annotations

from dataclasses import dataclass

from voice.intents import CONTROL, TECHNICAL, UNKNOWN, Intent, Rejected
from voice.phrases import LIBRARY, Library

THRESHOLD = 0.8
BRAIN, CLARIFY, PHRASE, CONTROL_ROUTE = "brain", "clarify", "phrase", "control"
ROUTES = (BRAIN, CLARIFY, PHRASE, CONTROL_ROUTE, "action_proposal")  # action_proposal: VC-5


@dataclass(frozen=True)
class Decision:
    route: str
    intent: str
    phrase_id: str | None = None
    control: str | None = None
    fallback: bool = False


def decide(result: Intent | Rejected, library: Library = LIBRARY) -> Decision:
    if isinstance(result, Rejected):
        return Decision(CLARIFY, UNKNOWN, library.clarify, fallback=True)
    intent = result.intent
    if intent in (TECHNICAL, UNKNOWN) or result.confidence < THRESHOLD:
        return Decision(BRAIN, intent)
    control = result.control if intent == CONTROL else None
    chosen = result.phrase_id
    allowed = library.allowed(chosen, intent, control)
    phrase_id = chosen if allowed else library.default(intent, control)
    return Decision(CONTROL_ROUTE if intent == CONTROL else PHRASE, intent, phrase_id, control,
                    fallback=chosen is not None and not allowed)
