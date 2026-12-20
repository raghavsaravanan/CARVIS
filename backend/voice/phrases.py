"""The reviewed phrase library with slot filling (ADR-0013 mechanism M5; VC-2).

The model never writes a word. It may pick a phrase ID allowed for the intent it classified; the server picks the variant
(deterministic rotation), fills its slots **only from server records** (:data:`SLOT_SOURCES`), and runs the output guard
(:mod:`voice.guard`) on the result. A guard failure falls back to the phrase's ``on_guard_failure``, else to the library's
fixed fallback. The library (``phrases.yaml``) is linted when this module loads, so a server with a broken library does not
boot, and by the test suite ("at build").

Read-back of the technician's own words is the one exemption (VC-5): an :class:`Authored` value, taken from the current
utterance's transcript by span, is inserted without the guard; the rest of the phrase is still checked.
"""
from __future__ import annotations

import hashlib
import re
import string
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from voice import guard
from voice.intents import CONTROL, CONTROLS, INTENTS, TECHNICAL, UNKNOWN

PATH = Path(__file__).with_name("phrases.yaml")
PHRASE_ID = re.compile(r"[a-z][a-z0-9_]{0,47}")
# Slot name -> the server record it is filled from. A model never supplies a slot value.
SLOT_SOURCES = {"vehicle": "the conversation's confirmed snapshot: make and model"}
# A neutral value for linting a slot's variants (the real value is checked again when rendered).
_LINT_VALUE = "Sim"
_TOP = {"version", "fallback", "clarify", "phrases"}
_PHRASE_KEYS = {"intents", "controls", "slots", "variants", "on_guard_failure"}
PHRASE_INTENTS = tuple(i for i in INTENTS if i not in (TECHNICAL, UNKNOWN))


class PhraseLibraryError(ValueError):
    """The library breaks a lint rule; the message names the phrase and the rule, never a model's output."""


@dataclass(frozen=True)
class Phrase:
    id: str
    intents: tuple[str, ...]
    controls: tuple[str, ...]
    slots: tuple[str, ...]
    variants: tuple[str, ...]
    on_guard_failure: str | None


@dataclass(frozen=True)
class Library:
    phrases: Mapping[str, Phrase]
    fallback: str
    clarify: str

    def allowed(self, phrase_id: str | None, intent: str, control: str | None = None) -> bool:
        phrase = self.phrases.get(phrase_id) if phrase_id is not None else None
        return phrase is not None and intent in phrase.intents and (intent != CONTROL or control in phrase.controls)

    def default(self, intent: str, control: str | None = None) -> str:
        return next(p.id for p in self.phrases.values() if self.allowed(p.id, intent, control))


@dataclass(frozen=True)
class Authored:
    """Text this technician wrote in the current action: exactly a span of the current utterance's transcript (VC-5)."""
    text: str

    @classmethod
    def from_span(cls, transcript: str, span: tuple[int, int]) -> Authored:
        start, end = span
        if not 0 <= start < end <= len(transcript):
            raise ValueError("the span is not inside the transcript")
        return cls(transcript[start:end])


@dataclass(frozen=True)
class Rendered:
    phrase_id: str  # the phrase actually spoken (the fallback's after a guard failure)
    text: str
    guard_result: str  # the guard's result on the requested phrase
    fallback: bool


class _UniqueKeys(yaml.SafeLoader):
    """A safe loader that refuses a key given twice (plain YAML would keep the last one silently)."""


def _mapping(loader: _UniqueKeys, node: yaml.MappingNode, deep: bool = False) -> dict:
    keys = [loader.construct_object(key, deep=deep) for key, _ in node.value]
    if len(keys) != len(set(map(repr, keys))):
        raise PhraseLibraryError("a key is given twice")
    return loader.construct_mapping(node, deep=deep)


_UniqueKeys.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def _fields(variant: str) -> set[str]:
    names = set()
    for _, name, spec, conversion in string.Formatter().parse(variant):
        if name is None:
            continue
        if not name or not name.isidentifier() or spec or conversion:
            raise PhraseLibraryError("a slot must be a plain {name}")
        names.add(name)
    return names


def _strings(value: Any, where: str, *, allowed=None, required: bool = False) -> tuple[str, ...]:
    if value is None and not required:
        return ()
    if type(value) is not list or not value or any(type(v) is not str for v in value) or len(set(value)) != len(value):
        raise PhraseLibraryError(f"{where} must be a list of distinct strings")
    if allowed is not None and not set(value) <= set(allowed):
        raise PhraseLibraryError(f"{where} names an unknown value")
    return tuple(value)


def lint(document: Any) -> Library:
    """The library in ``document`` (parsed YAML), or :class:`PhraseLibraryError` naming the first broken rule."""
    if type(document) is not dict or set(document) != _TOP or document["version"] != 1:
        raise PhraseLibraryError("the library needs exactly version 1, fallback, clarify and phrases")
    raw = document["phrases"]
    if type(raw) is not dict or not raw:
        raise PhraseLibraryError("phrases must be a mapping")
    phrases: dict[str, Phrase] = {}
    for phrase_id, body in raw.items():
        if type(phrase_id) is not str or PHRASE_ID.fullmatch(phrase_id) is None:
            raise PhraseLibraryError("a phrase ID must be lowercase letters, digits and underscores")
        if type(body) is not dict or not set(body) <= _PHRASE_KEYS:
            raise PhraseLibraryError(f"{phrase_id}: unknown keys")
        phrase = Phrase(phrase_id, _strings(body.get("intents"), f"{phrase_id}.intents", allowed=PHRASE_INTENTS),
                        _strings(body.get("controls"), f"{phrase_id}.controls", allowed=CONTROLS),
                        _strings(body.get("slots"), f"{phrase_id}.slots", allowed=SLOT_SOURCES),
                        _strings(body.get("variants"), f"{phrase_id}.variants", required=True),
                        body.get("on_guard_failure"))
        if bool(phrase.controls) != (CONTROL in phrase.intents):
            raise PhraseLibraryError(f"{phrase_id}: controls are given exactly for the control intent")
        for variant in phrase.variants:
            if _fields(variant) != set(phrase.slots):
                raise PhraseLibraryError(f"{phrase_id}: every variant uses exactly the declared slots")
            filled = variant.format(**dict.fromkeys(phrase.slots, _LINT_VALUE))
            if (result := guard.check(filled)) != guard.PASS:
                raise PhraseLibraryError(f"{phrase_id}: a variant fails the guard ({result})")
        if (phrase.on_guard_failure is not None) != bool(phrase.slots):
            raise PhraseLibraryError(f"{phrase_id}: on_guard_failure is given exactly for a phrase with slots")
        phrases[phrase_id] = phrase
    for phrase in phrases.values():
        if phrase.on_guard_failure is not None and (phrase.on_guard_failure not in phrases
                                                    or phrases[phrase.on_guard_failure].slots):
            raise PhraseLibraryError(f"{phrase.id}: on_guard_failure must name a phrase without slots")
    for name in ("fallback", "clarify"):
        if document[name] not in phrases or phrases[document[name]].slots:
            raise PhraseLibraryError(f"{name} must name a phrase without slots")
    library = Library(phrases, document["fallback"], document["clarify"])
    for intent in PHRASE_INTENTS:
        for control in (CONTROLS if intent == CONTROL else (None,)):
            if not any(library.allowed(p, intent, control) for p in phrases):
                raise PhraseLibraryError(f"no phrase for {intent} {control or ''}".strip())
    return library


def load(path: Path = PATH) -> Library:
    with path.open(encoding="utf-8") as handle:
        try:
            document = yaml.load(handle, Loader=_UniqueKeys)  # noqa: S506 - a SafeLoader subclass
        except yaml.YAMLError as exc:
            raise PhraseLibraryError("the library is not valid YAML") from exc
    return lint(document)


LIBRARY = load()


def _variant(phrase: Phrase, seed: str) -> str:
    """Deterministic rotation among the approved variants: a retry hears the same words."""
    return phrase.variants[hashlib.sha256(seed.encode("utf-8")).digest()[0] % len(phrase.variants)]


def render(phrase_id: str, values: Mapping[str, str | Authored] | None = None, *, seed: str,
           library: Library = LIBRARY) -> Rendered:
    """The phrase's text with its slots filled, checked by the guard; on failure the reviewed fallback phrase."""
    phrase = library.phrases[phrase_id]
    values = dict(values or {})
    if set(values) != set(phrase.slots) or any(type(v) not in (str, Authored) for v in values.values()):
        raise ValueError("the values must fill exactly the phrase's slots")
    variant = _variant(phrase, seed)
    text = variant.format(**{k: v.text if isinstance(v, Authored) else v for k, v in values.items()})
    # The guard sees record values as they are; the technician's own words (Authored) only as a neutral placeholder.
    checked = variant.format(**{k: _LINT_VALUE if isinstance(v, Authored) else v for k, v in values.items()})
    result = guard.check(checked)
    if result == guard.PASS:
        return Rendered(phrase_id, text, result, False)
    fixed = library.phrases[phrase.on_guard_failure or library.fallback]
    return Rendered(fixed.id, _variant(fixed, seed), result, True)
