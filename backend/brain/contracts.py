"""The evidence content contract ``carvis-evidence/1`` (M2 B7a-1; docs/architecture/07-brain.md).

``evidence_records.content`` holds exactly the text that :func:`serialize` writes, and its digest is the SHA-256 of those
bytes. PostgreSQL checks structure, vocabulary keys and links; this module checks the values. A reviewer's approval and
serving both go through :func:`parse` again, so a row that was inserted around it can never be served.

- Numbers are decimal strings at source precision, and the quantity must read back from ``raw_value``. Nothing is converted
  or rounded. A value, its unit and its place are accepted only in known forms, and everything else is refused, good values
  that this code cannot place included:
  - the value: a number or a range, with its unit and at most that value's conversion behind it, or with nothing at all;
  - in a table row it is the whole cell of the named ``value_column``. Its unit is the cell's own, that column's header's
    ("Torque (N·m)", see :func:`header_unit`) or a unit column's. All that name one must name the same, and a header
    that may name something else is refused even if the cell has a unit;
  - elsewhere it has its own unit and stands alone: the excerpt holds no other number and no other unit that this
    code knows (so cut it to one value), and directly beside it stand only ordinary words.
- What a source says *in words* is found with fixed lists: limits and further stages (:data:`LIMIT`; B7b-2 accepts exactly the forms of
  :func:`limit_or_sequence`), variants of the vehicle (:data:`VARIANT_LABELS`, :data:`VARIANT_WORDS`, which must be set or unresolved) and
  the axle of the value's column. The value and every text of its source (section, table, excerpt, header and value
  column) may hold only :data:`ALLOWED` characters (ASCII and a few unit and sign characters), so no lookalike or
  invisible character can hide a word or a sign of the lists ("ｍａｘ", Cyrillic "mах", a fullwidth "Ｆｉｎａｌ" header,
  "máx", "90º"). A negation beside a value (:data:`NEGATION`) refuses it, and so does a further stage beside a torque or
  a sequence (a stage word or an angle in its row, :func:`_further_stage`, or a stage word in its excerpt); the stage
  words (:data:`STAGE_WORDS`) include every number word and every turn word (:data:`TURNS`) of the prose check. "nm"
  with a lowercase n is not N·m. They are a net, not proof (headers are not read for limit words or negations, and
  "+ 90" or "90 grad" holds no stage word): the reviewer compares the record with the page.
- A quantity in prose (the title, text, warnings and conditions of a procedure, a step or a warning, and every ``when``) is
  a placeholder ``{value:N}`` for the Nth entry of ``requires``. :func:`prose_problem` is a fixed list, not proof that a
  text states no quantity: the reviewer confirms that. A specification's own conditions, warnings and notes are the
  source's words and may hold numbers.
- Content is immutable and digest-bound: a later version may add an optional field, never change what these bytes mean.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, Union
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from spec_schema import UNIT_PATTERNS, parse_quantity

MAX_BYTES = 32768
MAX_REQUIRES = 64


class EvidenceError(ValueError):
    """The content is not a valid ``carvis-evidence/1`` document."""


# --- Prose ---------------------------------------------------------------------------------------------------------

PLACEHOLDER = re.compile(r"\{value:([1-9][0-9]?)\}")
NUMBER_WORDS = frozenset("""zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen
    sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million dozen
    dozens once twice thrice single double triple quadruple pair pairs couple first second third fourth fifth sixth seventh
    eighth ninth tenth half halves thirds quarter quarters fourths fifths eighths tenths""".split())
# Words of turning a fastener on: a unit in prose ("a turn", "{value:1} clicks") and a further stage of a torque.
TURNS = ("turn", "rotation", "revolution", "click", "twist")
_TURN = "|".join(TURNS)
UNIT_WORDS = {f"{word}s" for word in TURNS} | frozenset("""nm newton newtons ftlb ftlbs lbft inlb inlbs feet inch inches pounds millimeter millimeters
    millimetre millimetres centimeter centimeters centimetre centimetres meter meters metre metres mm cm psi kpa liter liters
    litre litres ml quart quarts qt pint pints gallon gallons ounce ounces oz gram grams kg degree degrees celsius fahrenheit
    seconds minute minutes hour hours mile miles kilometer kilometers kilometre kilometres km percent mils thou psig psia lbin kgfm kgfcm kgcm kilogram kilograms kilopascal kilopascals""".split())
UNIT_SYMBOLS = re.compile(r"n\s*[·⋅.*-]\s*m\b|\b(?:ft|in|lbf?)\s*[·⋅.*-]?\s*(?:lbs?|lbf|ft|in)\b|[°%′″]")
COUNTED = re.compile(r"\b(?:an?|full|complete|partial|part|another|extra|further|additional|more|last|final)\s+"
                     rf"(?:{_TURN})\b")
# Ordinary words too ("pry bar", "turn the wrench"), so refused only directly after a placeholder.
AFTER_A_VALUE = re.compile(rf"\}}\s*(?:bar|foot|pound|{_TURN})\b", re.I)


def prose_problem(text: str) -> str | None:
    """Why this prose is refused, or None. Any digit, number word or unit outside a placeholder is refused."""
    rest = PLACEHOLDER.sub(" ", text)
    plain = unicodedata.normalize("NFKC", rest).lower()
    if any(unicodedata.category(ch) == "Cf" for ch in text):
        return "invisible character"
    if any(unicodedata.numeric(ch, None) is not None for ch in rest + plain):
        return "digit"
    words = set(re.findall(r"[^\W_]+", plain))
    if words & NUMBER_WORDS:
        return "number word"
    if words & UNIT_WORDS or UNIT_SYMBOLS.search(plain) or COUNTED.search(plain) or AFTER_A_VALUE.search(text):
        return "unit"
    return "brace" if "{" in rest or "}" in rest else None


def _prose(text: str) -> str:
    problem = prose_problem(text)
    if problem:
        raise ValueError(f"prose holds a quantity or a malformed placeholder ({problem})")
    return text


def _storable(text: str) -> str:
    if "\0" in text:
        raise ValueError("text holds a NUL")  # PostgreSQL cannot store it
    return text


# --- Models --------------------------------------------------------------------------------------------------------

def _text(limit: int):
    return Annotated[str, StringConstraints(min_length=1, max_length=limit), AfterValidator(_storable)]


Line = _text(300)
SourceText = _text(4000)
Prose = Annotated[_text(2000), AfterValidator(_prose)]
Key = Annotated[str, StringConstraints(max_length=100, pattern=r"^[a-z0-9]+([_.-][a-z0-9]+)*$")]
Number = Annotated[str, StringConstraints(max_length=40, pattern=r"^[+-]?[0-9]+(\.[0-9]+)?$")]
Unit = Literal["L", "US qt", "Imp qt", "N·m", "ft-lb", "in-lb", "mm", "degree"]
Kind = Literal["specification", "procedure", "procedure_step", "warning"]
Role = Literal["step", "value", "prerequisite", "warning"]
Attribute = Literal["trim", "engine", "transmission", "drivetrain", "wheel_size", "market", "production_date",
                    "production_plant"]
ROLES: dict[str, tuple[str, ...]] = {"specification": (), "procedure": ("step", "value", "prerequisite", "warning"),
                                     "procedure_step": ("value", "warning"), "warning": ("value",)}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Subject(_Model):
    component: Key | None = None
    operation: Key | None = None
    property: Key | None = None
    axle: Literal["front", "rear"] | None = None
    side: Literal["left", "right"] | None = None
    level: Literal["upper", "lower"] | None = None
    depth: Literal["inner", "outer"] | None = None


class Applicability(_Model):
    """What the source restricts. An omitted attribute means that the source applies to every value of it."""

    make: Key
    model: Key
    year_from: int = Field(ge=1900, le=2100)
    year_to: int = Field(ge=1900, le=2100)
    trim: Key | None = None
    engine: Key | None = None
    transmission: Key | None = None
    drivetrain: Key | None = None
    wheel_size: Key | None = None
    market: Key | None = None
    production_from: date | None = None
    production_to: date | None = None
    production_plant: Key | None = None

    @model_validator(mode="after")
    def _ordered(self):
        if self.year_from > self.year_to:
            raise ValueError("reversed years")
        if self.production_from and self.production_to and self.production_from > self.production_to:
            raise ValueError("reversed production dates")
        return self


class Source(_Model):
    revision_id: UUID
    fragment_ids: tuple[UUID, ...] = Field(min_length=1, max_length=16)
    page: int = Field(ge=1, le=100000)
    section: Line
    table: Line | None = None
    row: int | None = Field(default=None, ge=1)
    excerpt: SourceText
    header: SourceText | None = None
    value_column: Line | None = None  # the header of the cell that a specification's raw_value is

    @model_validator(mode="after")
    def _distinct(self):
        if len(set(self.fragment_ids)) != len(self.fragment_ids):
            raise ValueError("a fragment is named twice")
        if self.value_column and not self.header:
            raise ValueError("a column without a header")
        return self


class Requirement(_Model):
    evidence_id: UUID
    role: Role
    when: Prose | None = None


class Value(_Model):
    form: Literal["value"]
    value: Number
    unit: Unit


class Range(_Model):
    form: Literal["range"]
    min: Number
    max: Number
    unit: Unit


class Limit(_Model):
    form: Literal["limit"]
    bound: Literal["min", "max"]
    value: Number
    unit: Unit


class Tolerance(_Model):
    """Signed offsets from nominal, with the signs of the source."""

    form: Literal["tolerance"]
    lower: Number
    upper: Number
    unit: Unit


class Stage(_Model):
    value: Number
    unit: Unit


class Sequence(_Model):
    """Torque and angle stages, in order."""

    form: Literal["sequence"]
    stages: tuple[Stage, ...] = Field(min_length=2, max_length=10)


Quantity = Annotated[Union[Value, Range, Limit, Tolerance, Sequence], Field(discriminator="form")]


class SpecificationBody(_Model):
    raw_value: Line
    quantity: Quantity
    conditions: tuple[SourceText, ...] = ()
    warnings: tuple[SourceText, ...] = ()
    notes: tuple[SourceText, ...] = ()


class ProcedureBody(_Model):
    procedure_key: _text(100)
    title: Prose
    step_count: int = Field(ge=1, le=MAX_REQUIRES)
    tools: tuple[Key, ...] = ()
    warnings: tuple[Prose, ...] = ()
    conditions: tuple[Prose, ...] = ()


class StepBody(_Model):
    procedure_key: _text(100)
    number: int = Field(ge=1, le=MAX_REQUIRES)
    text: Prose
    warnings: tuple[Prose, ...] = ()


class WarningBody(_Model):
    text: Prose


BODIES: dict[str, type[_Model]] = {"specification": SpecificationBody, "procedure": ProcedureBody,
                                   "procedure_step": StepBody, "warning": WarningBody}


# --- A specification's value in its source ----------------------------------------------------------------------------

# Words of a limit, a sign or a further stage.
LIMIT = re.compile(r"\b(?:max|min|maximum|minimum|limits?|least|most|up\s+to|exceed\w*|than|or\s+(?:less|more|greater|higher|"
                   r"lower)|below|above|under|over|within|between|approx\w*|about|minus|neg|negative|then|plus|followed|further|"
                   r"additional|another)\b|[±<>≤≥~≈]", re.I)
SECTION_LIMIT = re.compile(r"\b(?:max|min|maximum|minimum|limits?)\b", re.I)
# A negation beside a value says it is not the value ("not max. 12 mm", "do not use 12 mm"); checked wherever LIMIT is.
NEGATION = re.compile(r"\b(?:not|never|nor|none|without|except|unless|cannot)\b|\bno\b(?!\.)|n['’]t\b", re.I)
# Words of one stage of several, or of a further stage of a torque, in a header, another cell or the excerpt: a few stage
# words, every turn word (:data:`TURNS`) and every number word (:data:`NUMBER_WORDS`: "first", "a quarter", "twice"). Built
# from the prose vocabulary, so the lists cannot drift apart.
STAGE_WORDS = re.compile(rf"\b(?:stages?|steps?|pass(?:es)?|final|initial|angle|then|again|(?:{_TURN})s?|"
                         rf"{'|'.join(sorted(NUMBER_WORDS))}|\d+(?:st|nd|rd|th))\b", re.I)
# "nm" with a lowercase n may be nanometres: only a capital N names newton metres, whatever the case of the m.
LOWER_NM = re.compile(r"(?<![^\W\d_])n\s*[·•⋅.]?\s*[mM](?![^\W\d_])")
# The only characters that the words around a value may hold: any other one may stand for a letter or a sign of the lists
# above without matching them (Cyrillic "mах", small capital "ᴍᴀx", "máx", "90º"), so it refuses the value.
ALLOWED = frozenset(map(chr, range(0x20, 0x7F))) | frozenset("\t\n·⋅•°–—≤≥±")
NUMBER = r"\d+(?:\.\d+)?"
PLAIN = re.compile(rf"[+-]?{NUMBER}(?:\s*[–—-]\s*[+-]?{NUMBER})?")
# "+0.1 -0.2" and "0 -0.05" are two offsets, not a range: their unit must stand behind both (``Tolerance``).
OFFSETS = re.compile(rf"\d\s+[+–—-]\d|^\+{NUMBER}\s*[–—-]")
_N_M, _KG_M, _FT_LB, _IN_LB = (rf"(?:{a}[\s·⋅.-]*{b}|{b}[\s·⋅.-]*{a})\.?" for a, b in (
    ("N", "m"), ("kgf?", "c?m"), ("ft", "lb[fs]?"), ("in", "lb[fs]?")))
_VOLUME = r"(?:qts?|gals?|pts?)\.?"
# The units that a value's conversion may have: the same dimension, never the value's own unit in another spelling.
CONVERSIONS = {"N·m": f"{_FT_LB}|{_IN_LB}|{_KG_M}", "ft-lb": f"{_N_M}|{_IN_LB}|{_KG_M}", "in-lb": f"{_N_M}|{_FT_LB}|{_KG_M}",
               "mm": r"in\.?|inch(?:es)?|cm", "L": rf"(?:(?:US|Imp)\.?\s*)?{_VOLUME}",
               "US qt": rf"L|Imp\.?\s*{_VOLUME}", "Imp qt": rf"L|US\.?\s*{_VOLUME}"}
# Outside a table the excerpt holds one value; what may stand directly before and after it. Anything else could be a part of it.
BEFORE = re.compile(r"(?:^\s*|[^\W\d_]\)?(?:[:,]?\s+|\s*[:=|]\s*))$")
AFTER = re.compile(r"\s*[.!?:]?\s*$|\s*\||[.!?]\s+[A-Z][a-z]+\b|[,:]?\s+[a-z]{2,}\b")
NOT_BESIDE = UNIT_WORDS | {"per", "hg", "mercury", "kelvin", "centigrade", "squared", "cubed", "c", "f"}  # anywhere beside it
# Ordinary, though as short as a unit that this code does not know.
HEADER_WORDS = frozenset("nut oil gap lug hub pad end cap rod pin cam new air of the and for to at on".split())

VARIANT_LABELS = {"engine": "engine", "transmission": "transmission", "gearbox": "transmission", "drivetrain": "drivetrain",
                  "drive": "drivetrain", "trim": "trim", "grade": "trim", "market": "market", "region": "market",
                  "destination": "market", "wheel size": "wheel_size", "production date": "production_date",
                  "production plant": "production_plant", "plant": "production_plant"}
LABEL_ENDINGS = re.compile(r"\s+(?:type|code|model|level)$")
VARIANT_WORDS = {**dict.fromkeys(("5mt", "6mt", "m/t", "a/t", "cvt", "dct"), "transmission"),
                 **dict.fromkeys(("2wd", "4wd", "awd", "fwd", "rwd"), "drivetrain")}
NOT_IN_HEADER = UNIT_WORDS | NUMBER_WORDS | {
    "foot", "pound", "bars", "thousandths", "hundredths", "radian", "radians", "cups", "microns", "mbar"}
NOT_GIVEN = ("", "-", "–", "—", "n/a")


def table_cells(row: str) -> list[str]:
    row = row.strip()
    return [cell.strip() for cell in (row[1:-1] if re.fullmatch(r"\|.*\|", row) else row).split("|")]


def _label(header: str) -> str:
    return " ".join(re.split(r"[\s_]+", header.lower().strip()))


def _words(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+(?:/[^\W_]+)?", text.lower()))


def _unit(text: str) -> str | None:
    """The unit that ``text`` is, and nothing else."""
    unit = next((unit for unit, pattern in UNIT_PATTERNS.items() if re.fullmatch(pattern, text.strip(), re.I)), None)
    return None if unit == "N·m" and LOWER_NM.search(text) else unit


def _wording_problem(source: Source, raw: str, texts: list[str]) -> str | None:
    """Why the words around a value refuse it: a character outside :data:`ALLOWED` in ``raw`` or in any text of the source
    (so in every text that a check reads, headers included; an invisible character is outside it too), a limit word or a
    stage in ``texts`` (:data:`LIMIT`), or a negation in ``texts`` or the section (:data:`NEGATION`)."""
    every = (raw, source.section, source.table, source.excerpt, source.header, source.value_column)
    if any(ch not in ALLOWED for text in every if text for ch in text):
        return "a character outside the allowed set"
    if any(LIMIT.search(text) for text in texts) or SECTION_LIMIT.search(source.section):
        return "a limit or a sequence"
    if any(NEGATION.search(text) for text in (*texts, source.section)):
        return "a negation"
    return None


def _further_stage(row: dict[str, str], value_column: str) -> bool:
    """The row holds a further stage of a torque: a stage word in any header or another cell, or an angle in another cell."""
    others = [cell for header, cell in row.items() if header != value_column]
    return any(STAGE_WORDS.search(text) for text in (*row, *others)) or any(
        "°" in cell or _words(cell) & {"degree", "degrees", "deg"} for cell in others)


def _names_a_unit(text: str) -> bool:
    return bool(_words(text) & NOT_BESIDE or UNIT_SYMBOLS.search(text.lower())
                or any(re.search(pattern, text, re.I) for pattern in UNIT_PATTERNS.values()))


def header_unit(header: str) -> str | None:
    """The unit at the end of a column's header: "N·m", "Torque, N·m", "Torque (N·m)". None: it consists of words alone.

    Raise for anything else: every word before the unit must be an ordinary one (at least four letters and no unit, or in a
    short list), because a short or odd one may be a unit that this code does not know ("Thickness, in. (mm)")."""
    unit, rest = _unit(header), ""
    if unit is None:
        match = re.fullmatch(r"(.*?)[\s,]*[(\[]([^()\[\]]+)[)\]]", header.strip()) or \
            re.fullmatch(r"(.*?),\s*([^,]+)", header.strip())
        unit, rest = (_unit(match[2]), match[1]) if match and _unit(match[2]) else (None, header)
    for word in rest.lower().replace(",", " ").split():
        if not (word in HEADER_WORDS or word in VARIANT_WORDS or (re.fullmatch(r"[a-z]{4,}", word) and word not in NOT_IN_HEADER)):
            raise ValueError("a header that may name another unit")
    return unit


def source_row(source: Source) -> dict[str, str]:
    """The table row by column header."""
    headers, cells = table_cells(source.header or ""), table_cells(source.excerpt)
    if len(headers) != len(cells) or len(set(headers)) != len(headers):
        raise ValueError("the row does not fit its header")
    return dict(zip(headers, cells))


def _shape(text: str) -> tuple[int, list[str]]:
    """How many numbers, and each plus and minus (or "to") before one."""
    return len(re.findall(NUMBER, text)), ["+" if sign == "+" else "-" for sign in re.findall(r"[+–—-](?=\s*\d)", text)]


def _is_conversion(value: str, unit: str, conversion: str) -> bool:
    """It gives the same shape (one value, a range or a tolerance) in another unit of the same dimension."""
    other = f"(?P<unit>{CONVERSIONS.get(unit, '(?!)')})"
    return _shape(value) == _shape(conversion) and re.fullmatch(
        rf"\([+-]?{NUMBER}(?:\s*[–—-]\s*{NUMBER})?\s*{other}(?:\s*-{NUMBER}\s*(?P=unit))?\)", conversion, re.I) is not None


# Limits and torque-angle sequences (B7b-2). Exactly these forms; their neighbours stay refused by the guards below.
BOUND_WORD = r"(?:max\.?|maximum|min\.?|minimum)"
_ONE = rf"(?P<n>{NUMBER}) ?(?P<u>[^\d\s()+±,][^()+±,]*?)"  # an unsigned value and its unit
LIMIT_FORM = re.compile(rf"(?:(?P<pre>{BOUND_WORD}) |(?P<sym>[≤≥]) ?){_ONE}|{_ONE.replace('P<n>', 'P<m>').replace('P<u>', 'P<v>')} "
                        rf"(?P<post>{BOUND_WORD})", re.I)
TORQUE_UNITS = ("N·m", "ft-lb", "in-lb")


def limit_or_sequence(raw: str) -> Limit | Sequence | None:
    """``raw`` as a limit (a bound word or sign at one end of one value with its own unit) or as a sequence (2 to 10 unsigned
    stages joined by " + ", each with its own unit: first a torque, then torques or angles). None: neither."""
    found = LIMIT_FORM.fullmatch(raw)
    if found:
        number, unit = (found["n"], found["u"]) if found["n"] else (found["m"], found["v"])
        bound = (found["pre"] or found["sym"] or found["post"]).lower()
        if _unit(unit) is None:
            return None
        return Limit(form="limit", bound="max" if bound in ("≤",) or bound.startswith("max") else "min", value=number,
                     unit=_unit(unit))
    parts = raw.split(" + ")
    if not 2 <= len(parts) <= 10:
        return None
    stages = []
    for at, part in enumerate(parts):
        stage = re.fullmatch(_ONE, part)
        unit = _unit(stage["u"]) if stage else None
        if unit not in (TORQUE_UNITS if at == 0 else (*TORQUE_UNITS, "degree")):
            return None
        stages.append(Stage(value=stage["n"], unit=unit))
    return Sequence(form="sequence", stages=tuple(stages))


def _special_unit(source: Source, raw: str, special: Limit | Sequence) -> str:
    """As :func:`outside_unit` for a limit or a sequence: no other limit word or stage anywhere but its one bound token."""
    inner = LIMIT_FORM.fullmatch(raw)
    rest = (inner["u"] if inner["n"] else inner["v"]) if inner else ""  # the raw without its number and bound
    if source.header is None:
        before, found, after = source.excerpt.partition(raw)
        others = [before, after]
    else:
        row = source_row(source)
        if source.value_column is None or row.get(source.value_column) != raw:
            raise ValueError("the value is not the cell of its column")
        others = [cell for header, cell in row.items() if header != source.value_column]
    texts = [rest, *others, source.table or "", source.value_column or ""]
    problem = _wording_problem(source, raw, texts)
    if problem:
        raise ValueError(problem)
    own = special.unit if isinstance(special, Limit) else special.stages[0].unit
    if source.header is None:
        if own in TORQUE_UNITS and STAGE_WORDS.search(f"{before} {after}"):
            raise ValueError("a further stage beside the value")
        beside = f"{before} | {after}"
        if found and BEFORE.search(before) and AFTER.match(after) and not _names_a_unit(beside) \
                and not _words(after) & {"column", "water"} \
                and not any(unicodedata.numeric(ch, None) is not None for ch in beside):
            return own
        raise ValueError("the value does not stand alone in the excerpt")
    units = {_unit(cell) for header, cell in row.items() if {"unit", "units"} & _words(header) and cell not in NOT_GIVEN}
    header = header_unit(source.value_column)
    if own in TORQUE_UNITS and _further_stage(row, source.value_column):
        raise ValueError("a further stage in the row")
    if isinstance(special, Sequence):
        if units or header is not None:  # each stage has its own unit, and nothing else may name one
            raise ValueError("the table does not give exactly one unit")
        return own
    if len(units | ({header} - {None}) | {own}) != 1:
        raise ValueError("the table does not give exactly one unit")
    return own


def outside_unit(source: Source, raw: str) -> str | None:
    """Raise unless ``raw`` stands whole in the source, in a known form. Return the unit that the table gives a bare number."""
    special = limit_or_sequence(raw)
    if special is not None:
        return _special_unit(source, raw, special)
    texts = [text or "" for text in (raw, source.excerpt, source.table, source.value_column)]
    problem = _wording_problem(source, raw, texts)
    if problem:
        raise ValueError(problem)
    bare = PLAIN.fullmatch(raw) is not None
    own = None if bare else parse_quantity(raw).get("unit")
    if own == "N·m" and LOWER_NM.search(raw):
        raise ValueError("lowercase nm is not newton metres")
    value, bracket, rest = raw.partition("(")
    if OFFSETS.search(raw) or (not bare and own is None) or (bracket and not _is_conversion(value, own or "", bracket + rest)):
        raise ValueError("the value has no known form")
    if source.header is None:
        before, found, after = source.excerpt.partition(raw)
        if own in TORQUE_UNITS and STAGE_WORDS.search(f"{before} {after}"):
            raise ValueError("a further stage beside the value")
        beside = f"{before} | {after}"
        if found and BEFORE.search(before) and AFTER.match(after) and not _names_a_unit(beside) \
                and not _words(after) & {"column", "water"} \
                and not any(unicodedata.numeric(ch, None) is not None for ch in beside):
            return None
        raise ValueError("the value does not stand alone in the excerpt")
    row = source_row(source)
    if source.value_column is None or row.get(source.value_column) != raw:
        raise ValueError("the value is not the cell of its column")
    units = {_unit(cell) for header, cell in row.items() if {"unit", "units"} & _words(header) and cell not in NOT_GIVEN}
    units |= ({header_unit(source.value_column)} | {own}) - {None}
    if len(units) != 1:  # an unknown unit counts as one
        raise ValueError("the table does not give exactly one unit")
    unit = units.pop()
    if unit in TORQUE_UNITS and _further_stage(row, source.value_column):
        raise ValueError("a further stage in the row")
    return unit


def variants(source: Source) -> set[str]:
    """The attributes of a vehicle that the cited row or sentence names."""
    found = {VARIANT_WORDS[word] for word in _words(f"{source.value_column or ''} {source.excerpt}") & set(VARIANT_WORDS)}
    if source.header is not None:
        found |= {VARIANT_LABELS[label] for header, cell in source_row(source).items() if cell.lower() not in NOT_GIVEN
                  and (label := LABEL_ENDINGS.sub("", _label(header))) in VARIANT_LABELS}
    return found


def read_quantity(raw: str, unit: str | None = None) -> Quantity | None:
    """The quantity that ``raw`` states, with its own unit or else with ``unit``."""
    special = limit_or_sequence(raw)
    if special is not None:
        return special
    found = parse_quantity(raw) or parse_quantity(raw, unit)
    if "numeric_value" in found:
        return Value(form="value", value=found["numeric_value"], unit=found["unit"])
    if "value_min" not in found:
        return None
    low, high = found["value_min"], found["value_max"]
    if Decimal(low) > Decimal(high):
        return None
    if low[0] == "-" and high[0] == "+":
        return Tolerance(form="tolerance", lower=low, upper=high, unit=found["unit"])
    return Range(form="range", min=low, max=high, unit=found["unit"])


class Evidence(_Model):
    """One evidence record. ``requires[N-1]`` is what ``{value:N}`` names and what ``evidence_dependencies.ordinal`` N is."""

    schema_: Literal["carvis-evidence/1"] = Field(alias="schema")
    kind: Kind
    subject: Subject
    applicability: Applicability
    unresolved: tuple[Attribute, ...]
    source: Source
    requires: tuple[Requirement, ...] = Field(max_length=MAX_REQUIRES)
    body: Union[SpecificationBody, ProcedureBody, StepBody, WarningBody]

    @model_validator(mode="after")
    def _consistent(self):
        if not isinstance(self.body, BODIES[self.kind]):
            raise ValueError("the body is of another kind")
        self._check_subject()
        self._check_unresolved()
        self._check_requires()
        if isinstance(self.body, SpecificationBody):
            self._check_quantity(self.body)
        else:
            self._check_placeholders(self.body)
        return self

    def _check_subject(self) -> None:
        s = self.subject
        valid = {"specification": s.component and s.operation and s.property,
                 "procedure": s.component and s.operation and not s.property,
                 "warning": s.component and not s.property,
                 "procedure_step": s == Subject()}[self.kind]
        if not valid:
            raise ValueError("the subject does not fit the kind")

    def _check_unresolved(self) -> None:
        if len(set(self.unresolved)) != len(self.unresolved):
            raise ValueError("an attribute is unresolved twice")
        a = self.applicability
        for name in self.unresolved:
            given = (a.production_from or a.production_to) if name == "production_date" else getattr(a, name)
            if given:
                raise ValueError("an attribute has a value and is unresolved")

    def _check_requires(self) -> None:
        pairs = [(entry.evidence_id, entry.role) for entry in self.requires]
        if len(set(pairs)) != len(pairs):
            raise ValueError("a record is required twice in one role")
        if any(entry.role not in ROLES[self.kind] for entry in self.requires):
            raise ValueError("this kind has no requirement of that role")

    def _check_quantity(self, body: SpecificationBody) -> None:
        if read_quantity(body.raw_value, outside_unit(self.source, body.raw_value)) != body.quantity:
            raise ValueError("the quantity does not read back from the value in the source")
        a = self.applicability
        given = {"production_date": a.production_from or a.production_to}
        if any(not given.get(name, getattr(a, name, None)) and name not in self.unresolved for name in variants(self.source)):
            raise ValueError("the source names a variant that the record leaves out")
        axles = _words(self.source.value_column or "") & {"front", "rear"}
        if axles and axles != {self.subject.axle}:
            raise ValueError("the column is another axle's")

    def _check_placeholders(self, body: ProcedureBody | StepBody | WarningBody) -> None:
        texts = [getattr(body, "title", ""), getattr(body, "text", ""), *getattr(body, "warnings", ()),
                 *getattr(body, "conditions", ()), *(entry.when or "" for entry in self.requires)]
        named = {int(number) for text in texts for number in PLACEHOLDER.findall(text)}
        values = {n for n, entry in enumerate(self.requires, 1) if entry.role == "value"}
        if not named <= values:
            raise ValueError("a placeholder names no required value")
        # A procedure may list a value (a capacity, for example) without speaking of it.
        if self.kind != "procedure" and named != values:
            raise ValueError("a required value is not in the text")


# --- Bytes ---------------------------------------------------------------------------------------------------------

def serialize(evidence: Evidence) -> str:
    """The one text of this evidence: sorted keys, compact, absent fields left out."""
    text = json.dumps(evidence.model_dump(mode="json", by_alias=True, exclude_none=True), sort_keys=True,
                      ensure_ascii=False, separators=(",", ":"))
    if len(text.encode()) > MAX_BYTES:
        raise EvidenceError("the content is larger than 32 KB")
    return text


def digest(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


def parse(content: str) -> Evidence:
    """The evidence in ``content``, which must be exactly what :func:`serialize` writes. So a duplicate key, another
    spelling of a number or a key order that hides something is refused. Errors never repeat the content."""
    try:
        evidence = Evidence.model_validate_json(content)
        same = serialize(evidence) == content
    except ValueError:  # pydantic's error repeats its input
        raise EvidenceError("the content is not valid carvis-evidence/1") from None
    if not same:
        raise EvidenceError("the content is not in its canonical form")
    return evidence
