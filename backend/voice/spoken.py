"""The spoken form of the Brain's text and the inbound normalizer of heard text (ADR-0013 §8 and M6; VC-3). Pure.

**Outbound: :func:`spoken_form`.** What the voice reads is a deterministic rendering of the recorded text, never a model's:
numbers, signs, units, symbols and codes become words, so no vendor text normalization is needed (it is off) and no digit
reaches the synthesizer. It is versioned (:data:`VERSION`); a change to any rule is a new version, and every speech ticket
names the version it was made with. The rules work token by token on whitespace with no state between tokens, so the spoken
form of a text is the spoken forms of its compiler segments joined by single spaces (the ticket hashes rely on this; the
tests prove it on every fixture).

- A number (optional sign ``+ - − ±``, optional thousands commas, optional decimals) is read as a cardinal ("103" is "one
  hundred three"), its decimals digit by digit ("0.05" is "zero point zero five"). An integer with a leading zero, or more
  than twelve digits, is read digit by digit.
- A number with a unit stuck to it ("25mm", "90°C", "12V") is the number, then the unit's words.
- A unit or symbol standing alone ("mm", "N·m", "%", "°F", "±", "&", "≤") is its words; a comparison stuck to a value
  ("<5mm", "≥12V") is its words, then the value.
- A simple fraction ("1/2", "3⁄8") is read as one ("one half", "three eighths"); a whole number directly before it
  reads "and" ("1 1/2" is "one and one half"). A token of values joined by ``/`` ("Nm/18") reads each value with
  "slash" between them; values joined by an en dash are a range ("10–20" is "ten to twenty").
- Anything else that holds a digit is a code (a trouble code, a part number, a VIN, "5W-30", "M12x1.5"), spelled one
  character at a time: letters as capitals, digits as words, ``-`` and dashes as "dash", ``/`` as "slash", ``.`` as
  "point", ``²`` as "squared", ``°`` as "degrees", comparisons as words. A sign before a number may be an en dash
  ("–40°C" is "minus forty degrees Celsius").
- Leading and trailing punctuation stays where it is. Every other token is left as it is.

The only rule that looks past one token is the "and" between a whole number and a fraction; it never crosses a segment
boundary, because the number must have no trailing punctuation and a compiled segment ends with a sentence. Should a
segment ever end that way, the server's check that the segments read exactly ``spoken_form(text)`` fails and no ticket is
minted (nothing is read, it fails closed).

**Inbound: :func:`normalize_heard`.** A recognizer may spell a code out ("P zero four two zero"). The heard text is
rewritten only in two forms that are unambiguous: a trouble code, one of P, B, C or U followed by exactly four digits or
digit words ("P0420"); and, right after a word that announces a code ("code", "number", "VIN", "DTC", "part" within the
two words before), a capital letter (not I, O or Q) and at least two digits, or at least two digits alone ("part number
one two three four" is "part number 1234"). Any other run of number words is left alone ("steps one two three",
"cylinders one two three four"), and so are number words in a question ("twenty nineteen", "one hundred"): the Brain
reads them itself (``brain.questions``).
"""
from __future__ import annotations

import re

VERSION = "carvis-spoken-1"

ONES = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
        "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen")
TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
SCALES = ((10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand"))

UNITS = {
    "mm": "millimeters", "cm": "centimeters", "m": "meters", "km": "kilometers", "in": "inches", "ft": "feet",
    "L": "liters", "l": "liters", "mL": "milliliters", "ml": "milliliters", "qt": "quarts", "gal": "gallons",
    "°": "degrees", "°C": "degrees Celsius", "°F": "degrees Fahrenheit", "%": "percent",
    "Nm": "newton meters", "N·m": "newton meters", "N-m": "newton meters",
    "ft-lb": "foot-pounds", "ft-lbs": "foot-pounds", "lb-ft": "pound-feet", "in-lb": "inch-pounds",
    "in-lbs": "inch-pounds", "lb": "pounds", "lbs": "pounds", "kg": "kilograms", "g": "grams",
    "V": "volts", "A": "amps", "Ω": "ohms", "kΩ": "kilohms", "W": "watts", "kW": "kilowatts",
    "psi": "P S I", "kPa": "kilopascals", "bar": "bar", "rpm": "R P M", "s": "seconds", "min": "minutes",
    "mm²": "square millimeters", "cm²": "square centimeters", "m²": "square meters", "mm³": "cubic millimeters",
    "cm³": "cubic centimeters",
}
SYMBOLS = {"%": "percent", "°": "degrees", "±": "plus or minus", "&": "and", "@": "at", "+": "plus", "=": "equals",
           "~": "about", "/": "slash", "×": "by", "#": "number", "½": "one half", "¼": "one quarter",
           "¾": "three quarters", "≤": "at most", "≥": "at least", "<": "less than", ">": "more than"}
COMPARISONS = {"≤": "at most", "≥": "at least", "<": "less than", ">": "more than"}
# Standing alone, only units that are never ordinary words ("in", "m", "A", "s", "g", "min", "bar" are, so they stay).
ALONE = {**{unit: words for unit, words in UNITS.items()
            if unit not in ("in", "m", "A", "s", "g", "min", "bar", "l", "L", "W", "V", "ft", "lb", "gal")},
         **SYMBOLS}
CODE_SYMBOLS = {"-": "dash", "–": "dash", "—": "dash", "/": "slash", "⁄": "slash", ".": "point", "·": "dot", "×": "by",
                "+": "plus", "#": "number", "²": "squared", "³": "cubed", "°": "degrees", **COMPARISONS}
SIGNS = {"-": "minus", "−": "minus", "–": "minus", "+": "plus", "±": "plus or minus"}
# Denominators read as words; a fraction with another denominator is read with "slash".
FRACTIONS = {2: ("half", "halves"), 3: ("third", "thirds"), 4: ("quarter", "quarters"), 8: ("eighth", "eighths"),
             16: ("sixteenth", "sixteenths"), 32: ("thirty-second", "thirty-seconds"),
             64: ("sixty-fourth", "sixty-fourths")}

_PREFIX = "\"'([{“‘"
_SUFFIX = ".,;:!?\"')]}”’"
_TOKEN = re.compile(rf"^([{re.escape(_PREFIX)}]*)(.*?)([{re.escape(_SUFFIX)}]*)$", re.DOTALL)
_NUMBER = r"[+\-−–±]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_PLAIN = re.compile(_NUMBER)
_WITH_UNIT = re.compile(rf"({_NUMBER})({'|'.join(sorted(map(re.escape, UNITS), key=len, reverse=True))})")
_DIGIT = re.compile(r"\d")
_FRACTION = re.compile(r"(\d{1,2})[/⁄](\d{1,2})")
_WHOLE = re.compile(r"\d+")
# What an original text carries that a duck may hide: a digit, a symbol, a unit's words, a number word, a sign word.
_VALUE_WORDS = frozenset({word for words in UNITS.values() for word in words.lower().split() if len(word) > 2}
                         | set(ONES) | set(TENS[2:]) | {"hundred", "thousand", "million", "half", "quarter",
                                                       "minus", "plus", "point"}) - {"bar"}


def _below_thousand(n: int) -> list[str]:
    words = []
    if n >= 100:
        words += [ONES[n // 100], "hundred"]
        n %= 100
    if n >= 20:
        words.append(TENS[n // 10])
        n %= 10
        if n:
            words.append(ONES[n])
    elif n or not words:
        words.append(ONES[n])
    return words


def cardinal(n: int) -> str:
    """0 <= n < 10**12, in words, without "and"."""
    if n < 1000:
        return " ".join(_below_thousand(n))
    words = []
    for scale, name in SCALES:
        if n >= scale:
            words += _below_thousand(n // scale) + [name]
            n %= scale
    if n:
        words += _below_thousand(n)
    return " ".join(words)


def digits(text: str) -> str:
    return " ".join(ONES[int(c)] for c in text)


def _number(text: str) -> str:
    sign = SIGNS.get(text[0], "")
    body = text.lstrip("+-−–±").replace(",", "")
    whole, _, fraction = body.partition(".")
    if (len(whole) > 1 and whole.startswith("0")) or len(whole) > 12:
        said = digits(whole)
    else:
        said = cardinal(int(whole))
    if fraction:
        said += " point " + digits(fraction)
    return f"{sign} {said}" if sign else said


def _code(text: str) -> str:
    """Spelled one character at a time."""
    out = []
    for c in text:
        if c.isdigit() and c in "0123456789":
            out.append(ONES[int(c)])
        elif c.isascii() and c.isalpha():
            out.append(c.upper())
        elif c in CODE_SYMBOLS:
            out.append(CODE_SYMBOLS[c])
        elif c.isdigit():  # another script's digit: never left for the synthesizer to guess
            out.append(ONES[int(c)] if c.isdecimal() else "number")
        else:
            out.append(c)
    return " ".join(out)


def _fraction(core: str) -> str | None:
    found = _FRACTION.fullmatch(core)
    if not found:
        return None
    top, bottom = int(found[1]), int(found[2])
    if bottom not in FRACTIONS or not 0 < top < bottom:
        return None
    return f"{cardinal(top)} {FRACTIONS[bottom][0 if top == 1 else 1]}"


def _value(core: str, unit: bool = False) -> str | None:
    """A number, a number with its unit, a fraction, or (``unit``: inside a joined token such as "Nm/18") a unit; None
    for anything else. A unit standing alone goes through ``ALONE``, which leaves the ones that are also words."""
    if _PLAIN.fullmatch(core):
        return _number(core)
    found = _WITH_UNIT.fullmatch(core)
    if found:
        return f"{_number(found[1])} {UNITS[found[2]]}"
    if unit and core in UNITS:
        return UNITS[core]
    return _fraction(core)


def _core(core: str) -> str:
    if not core:
        return core
    value = _value(core) if core not in ALONE else None
    if value is not None:
        return value
    if core in ALONE:
        return ALONE[core]
    if core[0] in COMPARISONS and len(core) > 1 and _value(core[1:]) is not None:  # "<5mm", "≥12V"
        return f"{COMPARISONS[core[0]]} {_value(core[1:])}"
    for joiner, word in (("/", "slash"), ("–", "to")):  # "Nm/18": values either side; "10–20": a range
        if joiner in core and any(c.isdigit() for c in core):
            said = [_value(part, unit=True) for part in core.split(joiner)]
            if all(said):
                return f" {word} ".join(said)
    if any(c.isdigit() for c in core):
        return _code(core)
    if core[0] in SIGNS and len(core) > 1 and core[1:] in ALONE:  # "±%" and the like: never silently dropped
        return f"{SIGNS[core[0]]} {ALONE[core[1:]]}"
    return core


def _token(token: str) -> str:
    prefix, core, suffix = _TOKEN.fullmatch(token).groups()
    if core == "" and (prefix or suffix):
        return token
    return f"{prefix}{_core(core)}{suffix}"


def spoken_form(text: str) -> str:
    """The text as it is read aloud (:data:`VERSION`); see the module documentation."""
    tokens = text.split()
    said = []
    for at, token in enumerate(tokens):
        spoken = _token(token)
        if _WHOLE.fullmatch(token) and at + 1 < len(tokens):
            prefix, nxt, _ = _TOKEN.fullmatch(tokens[at + 1]).groups()
            if not prefix and _fraction(nxt) is not None:
                spoken += " and"  # "1 1/2": one and one half
        said.append(spoken)
    return " ".join(said)


def carries_values(text: str) -> bool:
    """Whether an original segment holds a number, a unit, a symbol or a code: if a duck overlapped it, it is read again
    from its start (ADR-0013 §4)."""
    if _DIGIT.search(text) or any(symbol in text for symbol in SYMBOLS):
        return True
    words = {word.strip(_PREFIX + _SUFFIX).lower() for word in text.split()}
    return bool(words & _VALUE_WORDS)


# Inbound.
HEARD_DIGITS = {"zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
                "seven": "7", "eight": "8", "nine": "9"}


def _bare(token: str) -> tuple[str, str]:
    prefix, core, suffix = _TOKEN.fullmatch(token).groups()
    return prefix + core, suffix


def _digit(token: str) -> str | None:
    core = _bare(token)[0]
    return HEARD_DIGITS.get(core.lower()) or (core if core.isdigit() and core.isascii() else None)


DTC_LETTERS = "PBCU"
CODE_WORDS = frozenset({"code", "codes", "number", "vin", "dtc", "part"})


def _announced(words: list[str], at: int) -> bool:
    """A word announcing a code is one of the two words before ``at``."""
    return any(_bare(w)[0].lower() in CODE_WORDS for w in words[max(0, at - 2):at])


def normalize_heard(transcript: str) -> str:
    """The heard text with spelled-out codes joined, in the two forms of the module documentation only."""
    words = transcript.split()
    out, at = [], 0
    while at < len(words):
        core, suffix = _bare(words[at])
        letter = len(core) == 1 and core.isascii() and core.isupper() and core not in "IOQ" and not suffix
        first = at + 1 if letter else at
        end = first
        while end < len(words) and _digit(words[end]) is not None:
            end += 1
            if _bare(words[end - 1])[1]:  # punctuation ends the run
                break
        run = end - first
        trouble_code = letter and core in DTC_LETTERS and run == 4
        announced = run >= 2 and _announced(words, at)
        if trouble_code or announced:
            joined = (core if letter else "") + "".join(_digit(w) for w in words[first:end])
            out.append(joined + _bare(words[end - 1])[1])
            at = end
            continue
        out.append(words[at])
        at += 1
    return " ".join(out)
