"""The evidence content contract ``carvis-evidence/1`` (M2 B7a-1; docs/architecture/07-brain.md).

``evidence_records.content`` holds exactly the text that :func:`serialize` writes, and its digest is the SHA-256 of those
bytes. PostgreSQL checks structure, vocabulary keys and links; this module checks the values. A reviewer's approval and
serving both go through :func:`parse` again, so a row that was inserted around it can never be served.

- Numbers are decimal strings at source precision, and the quantity must read back from ``raw_value``. Nothing is converted
  or rounded. In a table row ``raw_value`` is the whole cell of the named ``value_column``, and a unit that the cell lacks
  comes from that column's header or from the row's ``Unit`` column, if those name exactly one. Elsewhere it stands alone:
  its sentence holds no other number or sign. So a wrong column, half a range or another column's unit is refused, and so
  is a good value that this code cannot place. Until B7b extends the parser, a word of :data:`LIMIT` near the value is
  refused too. That is a fixed list, not proof: the reviewer compares the record with the page.
- A row that names a variant (a transmission, trim, market or wheel size column) must have that attribute set or unresolved.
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

from spec_schema import UNIT_PATTERNS, VARIANTS, parse_quantity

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
UNIT_WORDS = frozenset("""nm newton newtons ftlb ftlbs lbft inlb inlbs feet inch inches pounds millimeter millimeters
    millimetre millimetres centimeter centimeters centimetre centimetres meter meters metre metres mm cm psi kpa liter liters
    litre litres ml quart quarts qt pint pints gallon gallons ounce ounces oz gram grams kg degree degrees celsius fahrenheit
    seconds minute minutes hour hours mile miles kilometer kilometers kilometre kilometres km percent turns rotations
    revolutions clicks""".split())
UNIT_SYMBOLS = re.compile(r"n\s*[·⋅.*-]\s*m\b|\b(?:ft|in|lbf?)\s*[·⋅.*-]?\s*(?:lbs?|lbf|ft|in)\b|[°%′″]")
COUNTED = re.compile(r"\b(?:an?|full|complete|partial|part|another|extra|further|additional|more|last|final)\s+"
                     r"(?:turn|rotation|revolution|click)\b")
# Ordinary words too ("pry bar", "turn the wrench"), so refused only directly after a placeholder.
AFTER_A_VALUE = re.compile(r"\}\s*(?:bar|foot|pound|turn|rotation|revolution|click)\b", re.I)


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


# --- A specification's value in its source -----------------------------------------------------------------------------

# Words of a limit, a sign or a further stage.
LIMIT = re.compile(r"\b(?:max|min|maximum|minimum|limits?|least|most|up\s+to|exceed\w*|than|below|above|under|over|within|"
                   r"between|approx\w*|about|minus|negative|then|plus|followed|further|additional|another)\b|[±<>≤≥~≈]", re.I)
SENTENCE_END = re.compile(r";|[.!?]\s")
VARIANT_FIELDS = {name: "engine" if name == "engine_code" else name for name in VARIANTS}
NOT_GIVEN = ("", "-", "–", "—", "n/a")


def _cells(row: str) -> list[str]:
    return [cell.strip() for cell in row.strip().strip("|").split("|")]


def _label(header: str) -> str:
    return header.lower().replace(" ", "_")


def _units(text: str) -> set[str]:
    return {unit for unit, pattern in UNIT_PATTERNS.items() if re.search(pattern, text, re.I)}


def source_row(source: Source) -> dict[str, str]:
    """The table row by column header."""
    headers, cells = _cells(source.header or ""), _cells(source.excerpt)
    if len(headers) != len(cells) or len(set(headers)) != len(headers):
        raise ValueError("the row does not fit its header")
    return dict(zip(headers, cells))


def outside_unit(source: Source, raw: str) -> str | None:
    """Raise unless ``raw`` stands whole in the source. Return the one unit that the table gives it, or None."""
    if any(LIMIT.search(text or "") for text in (raw, source.excerpt, source.table, source.value_column)):
        raise ValueError("a limit or a sequence")
    if source.header is None:
        for sentence in SENTENCE_END.split(source.excerpt):
            before, found, after = sentence.partition(raw)
            if found and not re.search(r"\d", before + after) and not re.search(r"(?:[\w.,/]|[+−–—-]\s*)$", before) \
                    and not re.match(r"[\w/]|\s*[+−–—(-]", after):
                return None
        raise ValueError("the value does not stand alone in the excerpt")
    row = source_row(source)
    if source.value_column is None or row.get(source.value_column) != raw:
        raise ValueError("the value is not the cell of its column")
    if any(re.search(rf"\d[\s-]*(?:{pattern})", source.value_column, re.I) for pattern in UNIT_PATTERNS.values()):
        raise ValueError("a size in the column's header")  # "Torque, 12 mm bolt" gives no unit of the value
    columns = [cell for header, cell in row.items() if _label(header) in ("unit", "units")]
    units = _units("\n".join([source.value_column, *columns]))
    own = _units(parse_quantity(raw).get("unit", ""))
    if len(units) > 1 or (units and own and units != own):
        raise ValueError("the table gives more than one unit")
    return next(iter(units), None)


def read_quantity(raw: str, unit: str | None = None) -> Quantity | None:
    """The quantity that ``raw`` states, with its own unit or else with ``unit``."""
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
        if self.source.header is None:
            return
        named = {field for header, cell in source_row(self.source).items()
                 if (field := VARIANT_FIELDS.get(_label(header))) and cell.lower() not in NOT_GIVEN}
        if re.search(r"\b(?:6mt|cvt)\b", self.source.value_column.lower()):
            named.add("transmission")
        if any(getattr(self.applicability, name) is None and name not in self.unresolved for name in named):
            raise ValueError("the row names a variant that the record leaves out")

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
