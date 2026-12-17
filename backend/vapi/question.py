"""Which vehicle a question is about, and whether every word of it is understood (M2 B5d; B5 design 6.4).

Retrieval gets the vehicle from the confirmed snapshot alone. It would not notice "Toyota Camry" in the question, so every
word of the question must be on a closed list: the snapshot's own vehicle words, or :data:`WORDS`. Another vehicle's year
or variant is a conflict. Any other word or number is not understood, and nothing is answered. No list of cars is needed.

**Adding a word or a spelling is a reviewed change.** A word must not be a make, a model or a variant, and not name a part
or system that the extractor does not know: "transmission oil capacity" would be read as engine oil.
"""
from __future__ import annotations

import re

from conversation import OPERATIONS, SPEC_TYPES
from spec_extract import COMPONENTS
from spec_schema import VARIANTS

VEHICLE_CONFLICT, CLARIFICATION = "vehicle_conflict", "clarification"

_SIZES = [str(size) for size in range(14, 23)]
# Exact spellings, and the code that evidence records use for them. Records have no reviewed code for a trim, a market or an
# engine yet, so those are never known here.
SPELLINGS: dict[str, dict[str, str]] = {
    "transmission": {
        **dict.fromkeys(("6mt", "6-mt", "6 mt", "6-speed manual", "6 speed manual", "six-speed manual", "six speed manual",
                         "6-speed manual transmission", "6 speed manual transmission"), "6mt"),
        **dict.fromkeys(("cvt", "cvt transmission", "continuously variable transmission"), "cvt")},
    "wheel_size": {spelling: f"{size}-inch" for size in _SIZES
                   for spelling in (f"{size}-inch", f"{size} inch", f"{size} inches", f"{size}in", f'{size}"')},
}
COMPONENT_CODES, OPERATION_CODES, SPEC_TYPE_CODES = frozenset(COMPONENTS), frozenset(OPERATIONS), frozenset(SPEC_TYPES)
CODES = {"component": COMPONENT_CODES, "operation": OPERATION_CODES, "spec_type": SPEC_TYPE_CODES}

# What spec_extract reads: components, operations, specification types and positions.
EXTRACTOR_WORDS = frozenset("""
    alignment allowable allowed amount back bolt bolts camber capacity change drain dry engine fastener fasteners fill filter
    front height inspection install installation installing intake lug manifold meters minus newton nm no nut nuts oil only
    out overhaul plug rear replacing ride spec suspension tighten tightened tightening tolerance tolerances torque
    vehicle wheel wheels with within without""".split())
ORDINARY_WORDS = frozenset("""
    a about an and any are be can car changing check confirm correct could do does doing find foot for get give have help how i
    in is it job know lb lbs like liter liters litre litres look looking many me meter metre metres much my need of on
    please pound pounds proper quart quarts recommended replace replacement required should show spec specification
    specifications specified specs take tell that the this to torqued use using value want we what when which working would
    you your 're 's 'd 'll""".split())
WORDS = EXTRACTOR_WORDS | ORDINARY_WORDS
# Left out on purpose, because they end, begin or make a car's name: "plus" (Prius Plus), "l" (500L), "am" (Can-Am), "'m"
# (Corolla iM), "new" (New Beetle). What may follow the car's own name, year or variant is a list of its own: nothing that
# could make it another car ("Prius Plug-in", "BMW i", "TLX A-Spec").
AFTER_THE_CAR = frozenset("""
    alignment bolt bolts camber drain engine fastener fasteners for front height how intake lug need nut nuts oil please rear
    ride should specification specifications specs suspension take tightening torque use vehicle what wheel wheels when
    with without 's""".split()) & WORDS
_MEASURED = ("amount", "capacity", "height", "oil", "spec", "tolerance", "torque")
_ASKING = ("can", "could", "do", "should", "would", "when", "how")


def _in_its_place(word: str, before: str, after: str) -> bool:
    """Whether a listed word is used as the ordinary word that it is, also where the car is not named: "the Lexus IS", "my
    Plug-in", "the i", "the A-Spec", "Out back", "I on" (Saturn)."""
    if word == "is":
        return before in ("what", "much") or (before in _MEASURED and after in ("required", "recommended", "specified"))
    return {"out": after == "of", "on": before != "i", "plug": before == "drain", "i": before in _ASKING or after in ("have", "need"),
            "a": after not in ("spec", "") and before not in ("the", "my", "this", "that")}.get(word, True)


def _one_axle(words: tuple[str, ...], component: str) -> bool:
    """The extractor takes one axle of "front and rear", and an argument hides the question's. Neither is answered."""
    named = {"front" if word == "front" else "rear" for word in words if word in ("front", "rear", "back")}
    return len(named | ({component.rpartition("_")[2]} & {"front", "rear"})) < 2


_TOKEN = re.compile(r"[a-z]+|[0-9]+|'[a-z]+|[^\s]")
_SEPARATORS = frozenset("-_,.?!;:()")
_TYPOGRAPHIC = str.maketrans({"’": "'", "‘": "'", "”": '"', "“": '"', "″": '"', "–": "-", "—": "-", "‑": "-"})
_YEAR = re.compile(r"(?:19|20|21)[0-9]{2}")
# What normalize_request would read as a variant. A make or model that holds it ("WRX CVT") is not accepted as a word.
_VARIANT_IN_TEXT = re.compile(r"\b(?:6mt|cvt)\b|\b[0-9]{2}[- ]?inch")


def tokens(text: str) -> tuple[str, ...]:
    """Runs of ASCII letters, runs of digits, and every other character by itself."""
    return tuple(t for t in _TOKEN.findall(text.translate(_TYPOGRAPHIC).lower()) if t not in _SEPARATORS)


_SPELLED = {tokens(spelling): (attribute, code) for attribute, table in SPELLINGS.items()
            for spelling, code in table.items()}


def vehicle_of(config: dict) -> dict[str, str]:
    """What retrieval may know of a snapshot: year, make and model, and each variant whose spelling is in the table. Any
    other variant is absent, so a record that depends on it asks for clarification and is never hidden."""
    vehicle = {name: str(config[name]).strip().lower() for name in ("year", "make", "model")}
    for attribute, table in SPELLINGS.items():
        value = config["attributes"].get(attribute) or {}
        code = table.get(str(value.get("value")).strip().lower()) if value.get("state") == "known" else None
        if code is not None:
            vehicle[attribute] = code
    return vehicle


def code_of(value: str) -> str:
    return value.strip().lower().replace(" ", "_")


def check(query: str, args: dict[str, str], vehicle: dict[str, str]) -> str | None:
    """``None`` when the question and the tool's arguments are about this vehicle and understood; otherwise
    :data:`VEHICLE_CONFLICT` or :data:`CLARIFICATION`. ``args`` holds the non-empty arguments as text."""
    understood = all(code_of(args[name]) in codes for name, codes in CODES.items() if name in args)
    for name in ("year", "make", "model"):
        if name in args and args[name].lower() != vehicle[name]:
            return VEHICLE_CONFLICT
    for name in VARIANTS:
        if name in args:
            code = SPELLINGS.get(name, {}).get(args[name].lower())
            if name not in vehicle or code not in (None, vehicle[name]):
                return VEHICLE_CONFLICT
            understood = understood and code is not None
    words, at = tokens(query), 0
    understood = understood and _one_axle(words, code_of(args.get("component", "")))
    own = {phrase for name in ("make", "model")
           if (phrase := tokens(vehicle[name])) and not _VARIANT_IN_TEXT.search(vehicle[name])}
    longest = max(map(len, (*own, *_SPELLED)))
    after_the_car = False
    while at < len(words):
        for length in range(longest, 0, -1):  # the longest phrase wins: "6-speed manual transmission"
            phrase = words[at:at + length]
            if phrase in own:
                break
            if phrase in _SPELLED:
                attribute, code = _SPELLED[phrase]
                if vehicle.get(attribute) != code:
                    return VEHICLE_CONFLICT
                break
        else:
            length, phrase = 1, None
            if _YEAR.fullmatch(words[at]):
                if words[at] != vehicle["year"]:
                    return VEHICLE_CONFLICT
                phrase = words[at:at + 1]
            elif words[at] not in (AFTER_THE_CAR if after_the_car else WORDS) or not _in_its_place(
                    words[at], words[at - 1] if at else "", words[at + 1] if at + 1 < len(words) else ""):
                understood = False
        after_the_car = phrase is not None or (after_the_car and words[at] == "'s")
        at += length
    return None if understood else CLARIFICATION
