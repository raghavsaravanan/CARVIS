"""The deterministic fixture intent model (ADR-0013 §6 arm A0; VC-2).

Rules over the transcript's words, for tests and the synthetic shop; no network, no learned model. Its output is a plain
JSON-shaped object, exactly what any other intent model would emit, and goes through the same strict validator
(:func:`voice.intents.validate`): the fixture model has no privileged path.

The rules are deliberately narrow. An utterance is classified as something other than a question only when it is, as a
whole, a control word, a greeting, a thanks, a question about which vehicle this is, a vehicle description or a workflow
request. A description or request that names anything on the Brain's reviewed list is not "as a whole" one: it is
``technical``. Everything else is ``technical`` (it names something on the Brain's reviewed list) or ``unknown``, and
both go to the Brain, which clarifies or refuses with its own fixed text.
"""
from __future__ import annotations

import re
from typing import Any

from brain.questions import PHRASES
from voice.intents import VERSION

MODEL_ID = "fixture"
MODEL_VERSION = "fixture_1"

_WORDS = re.compile(r"[a-z]+(?:'[a-z]+)?")
# Words that may surround any of the whole-utterance forms below without changing them.
_POLITE = frozenset("""carvis hey ok okay please uh um so well yeah alright oh hmm right now just""".split())


def _phrases(*texts: str) -> frozenset[tuple[str, ...]]:
    return frozenset(tuple(text.split()) for text in texts)


CONTROLS = {
    "stop": _phrases("stop", "stop talking", "be quiet", "quiet", "shut up", "cancel", "never mind", "nevermind"),
    "wait": _phrases("wait", "hold on", "hang on", "one sec", "one second", "give me a sec", "give me a second"),
    "repeat": _phrases("repeat", "repeat that", "say that again", "say again", "come again", "what was that"),
    "continue": _phrases("continue", "go on", "keep going", "carry on"),
    "end": _phrases("end", "end session", "goodbye", "bye", "that's all", "that's it", "we're done", "i'm done",
                    "off duty", "end the session"),
}
GREETINGS = _phrases("hi", "hello", "hey", "hey there", "good morning", "good afternoon", "good evening", "you there",
                     "are you there", "how are you", "how's it going")
THANKS = _phrases("thanks", "thank you", "cheers", "thanks a lot", "thank you very much", "appreciate it", "much appreciated")
WHICH_VEHICLE = _phrases("what car is this", "which car is this", "what vehicle is this", "which vehicle is this",
                         "what car am i on", "what vehicle am i on", "which car am i on", "which vehicle am i on",
                         "what car is it", "what vehicle is it", "what are we working on")
VEHICLE_IDENTIFY = re.compile(r"^(?:it's an? |this is an? |switch (?:to )?(?:the )?|change (?:the )?(?:car|vehicle)|"
                              r"different (?:car|vehicle)|other (?:car|vehicle)|another (?:car|vehicle))")
ACTIONS = (
    ("start_job", re.compile(r"^(?:start|begin|open) (?:the |this |a |my )?job\b")),
    ("complete_job", re.compile(r"^(?:complete|finish|close) (?:the |this |my )?job\b"
                                r"|^(?:mark )?(?:the )?job (?:as )?(?:done|complete|finished)\b")),
    ("add_observation", re.compile(r"^(?:add|log|note|record) (?:an? |the )?(?:observation|note)\b|^note that\b")),
    ("request_review", re.compile(r"^(?:request|ask for|get) (?:a |the )?(?:manager'?s? )?review\b"
                                  r"|^(?:ask|tell) (?:my |the )?manager\b")),
    ("job_status", re.compile(r"^(?:what's|what is) (?:the )?(?:status|next)\b|^job status\b")),
)
# A phrase of the Brain's reviewed list (a component, property, kind or operation) marks an utterance as technical.
_TECHNICAL = tuple(phrase for phrase, meaning in PHRASES.items()
                   if any(k in meaning for k in ("component", "property", "kind", "operation")))


def _words(transcript: str) -> tuple[str, ...]:
    return tuple(_WORDS.findall(transcript.lower().replace("’", "'")))


def _technical(words: tuple[str, ...]) -> bool:
    return any(words[i:i + len(p)] == p for p in _TECHNICAL for i in range(len(words) - len(p) + 1))


def _core(words: tuple[str, ...]) -> tuple[str, ...]:
    """The utterance without the polite words around it."""
    start, end = 0, len(words)
    while start < end and words[start] in _POLITE:
        start += 1
    while end > start and words[end - 1] in _POLITE:
        end -= 1
    return words[start:end]


def _output(intent: str, confidence: float, **fields: Any) -> dict[str, Any]:
    return {"version": VERSION, "intent": intent, "confidence": confidence, **fields}


def classify(transcript: str) -> dict[str, Any]:
    """The model output for ``transcript``: one JSON-shaped object, validated by the caller like any model's."""
    words = _words(transcript)
    core = _core(words)
    for control, forms in CONTROLS.items():
        if core in forms:
            return _output("control", 1.0, control=control)
    if not core and words:  # only polite words: "hey CARVIS"
        return _output("greeting", 0.95)
    if core in GREETINGS:
        return _output("greeting", 0.95)
    if core in THANKS:
        return _output("thanks", 0.95)
    if core in WHICH_VEHICLE:
        return _output("which_vehicle", 0.95)
    sentence = " ".join(core)
    # Anything that names something on the Brain's list is the Brain's: a workflow request or a vehicle description is
    # recognized only when it holds no technical phrase at all.
    if _technical(core):
        return _output("technical", 0.9)
    for action, pattern in ACTIONS:
        if pattern.search(sentence):
            return _output("action", 0.9, action=action)
    if VEHICLE_IDENTIFY.search(sentence):
        return _output("vehicle_identify", 0.9)
    return _output("unknown", 0.0)
