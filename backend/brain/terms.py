"""Terminology resolution for operator ingestion (M2 B7b-2; docs/architecture/07-brain.md "Entity and terminology").

A source's words map to vocabulary keys through **the same reviewed list and tokenizer as a technician's question**
(``brain.questions.PHRASES`` and ``tokens``), so ingestion and query agree on what "lug nut" or "front axle" means. A text
resolves only **whole**: every word must be a phrase of that list, a fastener word (``HARDWARE``) or one of a few joining
words (:data:`JOINING`). The question side's ignore lists (``FILLER``, ``ORDINARY``) do not count here: in a source, "snug",
"first" or "replacement" can change what a value is for. An unknown word, or two meanings for one key, leaves the text
unresolved, and the extractor then leaves the record out. It never picks the nearest part.
"""
from __future__ import annotations

from brain.questions import HARDWARE, PHRASES, tokens

KEYS = ("component", "property", "operation", "axle", "side", "level", "depth")
JOINING = frozenset("the of and for a an to on with".split())
_LIST = {**{(word,): {} for word in JOINING}, **HARDWARE, **PHRASES}
_LONGEST = max(map(len, _LIST))


class Unresolved(ValueError):
    """The text is not on the reviewed list, or says two things. Names the rule, never the text."""


def resolve(text: str) -> dict[str, str]:
    """The vocabulary keys that ``text`` names: component, property, operation and positions, each at most once."""
    words = tokens(text)
    said: dict[str, str] = {}
    at = 0
    while at < len(words):
        for length in range(min(_LONGEST, len(words) - at), 0, -1):
            meaning = _LIST.get(words[at:at + length])
            if meaning is not None:
                break
        else:
            raise Unresolved("a word that is not on the reviewed list")
        for key, value in meaning.items():
            if key in KEYS:
                if said.get(key, value) != value:
                    raise Unresolved(f"two meanings for the {key}")
                said[key] = value
        at += length
    return said


def merge(*meanings: dict[str, str]) -> dict[str, str]:
    """One meaning of several texts (the headings, the table, the row, the column). Two that disagree: unresolved."""
    said: dict[str, str] = {}
    for meaning in meanings:
        for key, value in meaning.items():
            if said.get(key, value) != value:
                raise Unresolved(f"two meanings for the {key}")
            said[key] = value
    return said
