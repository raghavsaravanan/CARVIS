"""The output policy guard on conversational text (ADR-0013 mechanism M5; VC-2).

Every phrase the orchestration plane renders passes :func:`check` before it is spoken or shown. The guard is deterministic
and refuses, by word and by sequence of words:

- ``digit``: any digit character, in any script (``7``, ``٣``, ``½``);
- ``number_word``: number words and ordinals (``seven``, ``hundred``, ``third``, ``half``, ``dozen``);
- ``unit``: units of measure (``newton``, ``ft``, ``quarts``, ``psi``, ``degrees``);
- ``technical_term``: specification and procedure vocabulary: every component, property, procedure and operation phrase of
  the Brain's reviewed list (``brain.questions.PHRASES``), the parts it knows it does not cover (``NOT_COVERED``), and the
  words of specifications and procedures (``torque``, ``tighten``, ``spec``, ``steps``, ``clearance``);
- ``code_like``: part-number or code-like tokens (two capitals in a row, except ``CARVIS``; letters joined by ``-`` or ``.``
  where a part is a single letter or all capitals, as in ``X-ray`` or ``e.g``; ``/``, ``_`` and ``#`` are refused as
  characters);
- ``safety_claim``: claims about safety or correctness (``safe``, ``fine to drive``, ``guaranteed``, ``warning``);
- ``character``: anything but ASCII letters, spaces and ``. , ! ? ' -`` (so a look-alike letter from another script cannot
  hide a word);
- ``empty``: nothing to say.

A refusal falls back to a fixed reviewed phrase (:mod:`voice.phrases`). The Brain's own text never passes through here: it is
the protected plane and is spoken verbatim. The only text exempt from the guard is what this technician wrote in the current
action (:class:`voice.phrases.Authored`, VC-5); every other record text (a job title a manager wrote, a vehicle name) is
checked.
"""
from __future__ import annotations

import re
import unicodedata

from brain.questions import NOT_COVERED, NUMBERS, PHRASES, UNITS

PASS = "pass"
RESULTS = (PASS, "empty", "character", "digit", "code_like", "number_word", "unit", "technical_term", "safety_claim")

_ALLOWED = re.compile(r"[A-Za-z .,!?'\-]*")
_WORD = re.compile(r"[a-z]+(?:'[a-z]+)?")
_CAPITALS = re.compile(r"[A-Z]{2,}")
_JOINED = re.compile(r"[A-Za-z]+(?:[-.][A-Za-z]+)+")
ALLOWED_CAPITALS = frozenset({"CARVIS"})

NUMBER_WORDS = frozenset(NUMBERS - {"oh"}) | frozenset("""zero nought thousand thousands million millions billion hundreds
    dozen dozens half halves quarter quarters third thirds fourth fifth sixth seventh eighth ninth tenth twice thrice
    single double triple first second once""".split())
UNIT_WORDS = frozenset(UNITS) | frozenset("""newton newtons nm ft lbf kgf kg kilo kilos kilogram kilograms gram grams g oz
    ounce ounces gallon gallons gal pint pints ml millilitre millilitres milliliter milliliters cc cl litre l qt qts
    cm centimeter centimeters centimetre centimetres metre metres meter meters km kilometre kilometers kilometres
    kilometer mile miles thou mil mils micron microns psi kpa bar bars pascal pascals degree degrees celsius fahrenheit
    kelvin volt volts amp amps ampere amperes ohm ohms watt watts rpm mph kph hz foot feet inch yard yards""".split())
# Specification and procedure words beyond the Brain's phrase list.
TECHNICAL_WORDS = frozenset("""torque torques torqued tighten tightened tightening loosen loosening spec specs specification
    specifications capacity tolerance tolerances clearance clearances gap gaps thickness minimum maximum min max limit
    limits pressure pressures procedure procedures step steps sequence pattern wrench socket install installation
    remove removal refill bleed bleeding thread threads threaded runout endplay preload backlash viscosity grade
    rating dimension dimensions diameter length width depth height measurement measure value values reading readings
    setting settings calibrate calibration adjust adjustment part parts component components fastener fasteners bolt bolts
    nut nuts stud studs washer gasket oil fluid coolant filter plug brake brakes rotor rotors pad pads tire tires tyre
    tyres wheel wheels lug lugs""".split())
SAFETY_WORDS = frozenset("""safe safely safety unsafe danger dangerous hazard hazardous risk risky warning warnings caution
    cautions guaranteed guarantee certified approved verified correct correctly accurate harmless roadworthy""".split())
SAFETY_PHRASES = tuple(tuple(p.split()) for p in ("fine to drive", "ok to drive", "okay to drive", "good to go",
                                                    "no problem", "won't hurt", "nothing to worry", "should be fine",
                                                    "you'll be fine", "it's fine"))
# The Brain's phrases that name what a specification or a procedure is about (not the positions alone: "right", "back").
_TECHNICAL_KEYS = ("component", "property", "kind", "operation", "hardware")
TECHNICAL_PHRASES = tuple(sorted({phrase for phrase, meaning in PHRASES.items()
                                  if any(key in meaning for key in _TECHNICAL_KEYS)}, key=len, reverse=True))
_SEQUENCES = ((TECHNICAL_PHRASES, "technical_term"), (SAFETY_PHRASES, "safety_claim"))


def _words(text: str) -> tuple[str, ...]:
    return tuple(_WORD.findall(text.lower()))


def _contains(words: tuple[str, ...], phrase: tuple[str, ...]) -> bool:
    n = len(phrase)
    return any(words[i:i + n] == phrase for i in range(len(words) - n + 1))


def check(text: str) -> str:
    """:data:`PASS`, or the first rule ``text`` breaks (one of :data:`RESULTS`)."""
    if not isinstance(text, str) or not text.strip():
        return "empty"
    if any(unicodedata.category(c) == "Nd" or c.isnumeric() for c in text):
        return "digit"
    if _ALLOWED.fullmatch(text) is None:
        return "character"
    if any(m.group() not in ALLOWED_CAPITALS for m in _CAPITALS.finditer(text)):
        return "code_like"
    for joined in _JOINED.finditer(text):
        if any(len(p) == 1 or p.isupper() for p in re.split(r"[-.]", joined.group())):
            return "code_like"
    words = _words(text)
    singles = set(words) | {w.split("'")[0] for w in words}
    for vocabulary, result in ((NUMBER_WORDS, "number_word"), (UNIT_WORDS, "unit"), (TECHNICAL_WORDS, "technical_term"),
                               (NOT_COVERED, "technical_term"), (SAFETY_WORDS, "safety_claim")):
        if singles & vocabulary:
            return result
    for phrases, result in _SEQUENCES:
        if any(_contains(words, phrase) for phrase in phrases):
            return result
    return PASS
