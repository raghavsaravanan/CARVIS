"""MOTOR DaaS proof of concept (M3, owner decision 15): MOTOR-shaped Specification responses as draft entry files, and the
request signature. Only its tests and the owner-gated sandbox script (``ops/motor_sandbox.py``, never run by CI) import
this module; it makes no call, reads no key and keeps no response.

:func:`to_draft` maps each **active** specification item of a response to one fragment and one ``specification`` record of a
``carvis-draft/1`` draft (``brain.entries``), and checks each one alone through the existing :func:`brain.entries.build` and
:func:`~brain.entries.check`. The fragment is a Markdown table row that the adapter writes (header, rule line, the row, then
the item's notes), with ``page = 1`` and ``locator = ApplicationID/SpecificationID``. Everything else is refused and reported
by locator and reason, never by content, and one refused item never takes its neighbours with it:

- an inactive record (``IsActive`` not exactly ``true`` is malformed);
- a unit that ``carvis-evidence/1`` cannot express (only L, US qt, Imp qt, N·m, ft-lb, in-lb, mm and degree, in the
  spellings that the contract reads), and text that cannot stand in one table cell;
- any qualifier (free text, no structured mapping) and any vehicle attribute: SM, EN, TR, DT and CO have no reviewed
  translation of MOTOR's IDs yet, and the rest (BS, BR, WB, ...) have no field at all;
- a record of another vehicle than the registered one (never a fallback), and a taxonomy and position that do not resolve
  whole to a component, an operation and a property through the B7d term list (``brain.terms``);
- a locator that the response gives twice (every occurrence: which answer is right is unknown);
- a value that is not one plain decimal or one Min/Max pair (one bound alone, both forms at once, an exponent, an explicit
  plus, which would turn a range into a tolerance);
- every fluid's grade, viscosity and capacity;
- whatever the contract itself refuses (``contract: <its rule>``).

The response's shape beyond the field names of the public schema is an **assumption** to confirm in the owner-authorized
smoke run: a JSON object with a ``Body`` list; ``BaseVehicle`` with ``Year``, ``MakeName`` and ``ModelName``;
``Taxonomy.Name``; ``AttributeMappings`` as objects with an ``AttributeType`` code; ``Qualifiers`` as text or a list.

The signature (:func:`signature`, :func:`signed_query`) is HMAC-SHA256 with the private key over
``publicKey\\nMETHOD\\nunixTime\\nURI``, in Base64 (the encoding is also to confirm), sent as
``Scheme=Shared&ApiKey&Sig&XDate``. It is a pure function: keys and time are arguments.

**What licensed production would need** (reported, not done; each is a reviewed change outside V1, and
``checkpoints/m3-motor-2026-12-18/licensed-transition.md`` lists them with their places in the code):

1. ``Rights.basis`` (``brain.entries``) is ``synthetic`` only, and ``source_documents_synthetic_only`` refuses every real
   document: a ``licensed`` basis and a reviewed migration that lifts the constraint.
2. Units: pressure, temperature, resistance, voltage and bare quarts have no ``Unit``.
3. A non-numeric fluid body: grade and viscosity, and a capacity's "includes filter" as an operation.
4. More vehicle attributes (body style, brakes, wheelbase, ...) and a reviewed translation of MOTOR's attribute IDs.
5. A qualifier model: conditions in free text today have no structured place.
6. A citation without pages: the adapter writes page 1, and the response has no revision date or OEM citation.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from brain.contracts import _unit, read_quantity
from brain.entries import Draft, Refused, Rights, build, new_id
from brain.sources import Vehicle
from brain.terms import Unresolved, resolve

MAPPING_VERSION = "1"
MAX_RESPONSE_BYTES = 20 * 1024 * 1024

INACTIVE = "inactive"
UNKNOWN_UNIT = "a unit that the contract cannot express"
QUALIFIER = "qualifiers have no structured mapping"
ATTRIBUTE_UNTRANSLATED = "a vehicle attribute without a reviewed translation"
ATTRIBUTE_INEXPRESSIBLE = "a vehicle attribute that the contract cannot express"
FLUID_GRADE = "a fluid grade or viscosity has no contract field"
FLUID_CAPACITY = "a fluid capacity has no reviewed mapping"
OTHER_VEHICLE = "another vehicle than the registered one"
SUBJECT = "taxonomy and position do not resolve to a whole subject"
VALUE_FORM = "a value in a form that the adapter does not map"
TEXT = "text that cannot stand in one table cell"
MALFORMED = "not in the expected shape"
DUPLICATE = "the same locator twice"

TRANSLATABLE = frozenset({"SM", "EN", "TR", "DT", "CO"})  # trim, engine, transmission, drivetrain, market
FLUID_FIELDS = ("Grade", "Viscosity", "Capacity")
HEADER = "Specification | Position | Value | Unit"
RULE = "--- | --- | --- | ---"
_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?")  # no plus: "-5-+5" would read as a tolerance, not a range


@dataclass(frozen=True)
class Refusal:
    locator: str  # ApplicationID/SpecificationID, ApplicationID/field, or "record N" when the record has no usable ID
    reason: str


@dataclass(frozen=True)
class Mapped:
    draft: Draft | None  # None: nothing could be mapped
    data: bytes | None  # the draft's bytes, which ``build`` digests as the revision
    refused: tuple[Refusal, ...]


class _Refuse(Exception):
    def __init__(self, reason: str):
        self.reason = reason


def response_sha256(response: bytes) -> str:
    return hashlib.sha256(response).hexdigest()


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("a key twice")
    return dict(pairs)


def _read(response: bytes) -> list[Any]:
    if len(response) > MAX_RESPONSE_BYTES:
        raise Refused("the response is larger than 20 MB")
    try:
        value = json.loads(response.decode("utf-8"), object_pairs_hook=_unique, parse_float=Decimal)
    except (ValueError, RecursionError):  # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise Refused("the response is not JSON in UTF-8 with unique keys") from None
    if not isinstance(value, dict) or not isinstance(value.get("Body"), list):
        raise Refused("the response has no Body list")
    return value["Body"]


def _id(value: Any) -> str:
    if type(value) is int and value >= 0:
        return str(value)
    if isinstance(value, str) and _ID.fullmatch(value):
        return value
    raise _Refuse(MALFORMED)


def _key(name: Any) -> str:
    if not isinstance(name, str):
        raise _Refuse(MALFORMED)
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def _cell(text: Any) -> str:
    if not isinstance(text, str) or not text.strip():
        raise _Refuse(MALFORMED)
    if "|" in text or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise _Refuse(TEXT)
    return " ".join(text.split())


def _number(value: Any) -> str:
    """A plain decimal as the response writes it: an exponent, a boolean or text with a unit is no value here."""
    if type(value) is int:
        text = str(value)
    elif isinstance(value, (Decimal, str)):
        text = str(value)
    else:
        raise _Refuse(VALUE_FORM)
    if not _NUMBER.fullmatch(text):
        raise _Refuse(VALUE_FORM)
    return text


def _year(record: dict, vehicle: Vehicle) -> int:
    """The record's model year, if it is the registered vehicle's."""
    base = record.get("BaseVehicle")
    if not isinstance(base, dict) or type(base.get("Year")) is not int:
        raise _Refuse(MALFORMED)
    if (_key(base.get("MakeName")), _key(base.get("ModelName"))) != (vehicle.make, vehicle.model) \
            or not vehicle.year_from <= base["Year"] <= vehicle.year_to:
        raise _Refuse(OTHER_VEHICLE)
    return base["Year"]


def _no_qualifiers(record: dict) -> None:
    qualifiers = record.get("Qualifiers")
    if qualifiers is None or qualifiers == [] or qualifiers == "":
        return
    if isinstance(qualifiers, (str, list)):
        raise _Refuse(QUALIFIER)
    raise _Refuse(MALFORMED)


def _no_attributes(record: dict) -> None:
    attributes = record.get("AttributeMappings")
    if attributes is None or attributes == []:
        return
    if not isinstance(attributes, list) or not all(
            isinstance(a, dict) and isinstance(a.get("AttributeType"), str) for a in attributes):
        raise _Refuse(MALFORMED)
    raise _Refuse(ATTRIBUTE_UNTRANSLATED if all(a["AttributeType"] in TRANSLATABLE for a in attributes)
                  else ATTRIBUTE_INEXPRESSIBLE)


def _subject(record: dict) -> tuple[str, str, dict[str, str]]:
    """The taxonomy and position cells and the subject that they name together."""
    taxonomy = record.get("Taxonomy")
    if not isinstance(taxonomy, dict):
        raise _Refuse(MALFORMED)
    name = _cell(taxonomy.get("Name"))
    position = record.get("Position")
    position = "" if position is None else _cell(position)
    try:
        subject = resolve(f"{name} {position}")
    except Unresolved:
        subject = {}
    if not {"component", "operation", "property"} <= set(subject):
        raise _Refuse(SUBJECT)
    return name, position, subject


def _raw_value(item: dict) -> str:
    value, low, high = item.get("Value"), item.get("MinValue"), item.get("MaxValue")
    if value is None:
        return f"{_number(low)}-{_number(high)}"  # both bounds: one alone is no number
    if low is not None or high is not None:
        raise _Refuse(VALUE_FORM)
    return _number(value)


def _unit_cell(item: dict) -> tuple[str, str]:
    text = item.get("UnitOfMeasure")
    if not isinstance(text, str) or "|" in text or "\n" in text:
        raise _Refuse(UNKNOWN_UNIT)
    unit = _unit(text)
    if unit is None:
        raise _Refuse(UNKNOWN_UNIT)
    return _cell(text), unit


def _notes(item: dict) -> tuple[str, ...]:
    notes = item.get("Notes")
    if notes is None or notes == "":
        return ()
    if not isinstance(notes, str):
        raise _Refuse(MALFORMED)
    return (notes,)


def _document(vehicle: Vehicle, response: bytes) -> dict:
    years = f"{vehicle.year_from}" if vehicle.year_from == vehicle.year_to else f"{vehicle.year_from}-{vehicle.year_to}"
    return {"title": f"MOTOR-shaped specifications for {vehicle.make} {vehicle.model} {years}",
            "publisher": "MOTOR-shaped response, mapped by brain.motor", "doc_type": "specification_table",
            "provenance": f"brain.motor {MAPPING_VERSION} mapped a response with SHA-256 {response_sha256(response)}. "
                          "Page 1 is the adapter's: the response has no pages."}


def _draft(document: dict, rights: Rights, label: str, items: list[tuple[dict, dict]]) -> tuple[Draft, bytes]:
    value = {"schema": "carvis-draft/1", "document": document, "rights": rights.model_dump(),
             "revision": {"label": label, "page_count": 1, "parser": "brain.motor", "parser_version": MAPPING_VERSION},
             "fragments": [fragment for fragment, _ in items], "records": [record for _, record in items]}
    data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()
    return Draft.model_validate_json(data), data


def _item(record: dict, item: dict, at: int, year: int, vehicle: Vehicle,
          cells: tuple[str, str, dict[str, str]]) -> tuple[dict, dict]:
    """The fragment and the record of one item."""
    name, position, subject = cells
    raw = _raw_value(item)
    unit_text, unit = _unit_cell(item)
    notes = _notes(item)
    quantity = read_quantity(raw, unit)
    row = f"{name} | {position} | {raw} | {unit_text}"
    text = "\n".join((HEADER, RULE, row)) + "".join(f"\n\n{note}" for note in notes)
    label = f"item-{at}"
    fragment = {"name": label, "kind": "row", "page": 1, "section": name,
                "locator": f"{_id(record.get('ApplicationID'))}/{_id(item.get('SpecificationID'))}",
                "original_text": text}
    evidence = {"name": label, "kind": "specification", "subject": subject,
                "applicability": {"make": vehicle.make, "model": vehicle.model, "year_from": year, "year_to": year},
                "unresolved": [],
                "source": {"fragments": [label], "page": 1, "section": name, "table": "Specifications", "row": 1,
                           "excerpt": row, "header": HEADER, "value_column": "Value"},
                "body": {"raw_value": raw, "quantity": quantity.model_dump() if quantity else None,
                         **({"notes": list(notes)} if notes else {})}}
    return fragment, evidence


def _item_locators(record: Any) -> list[str]:
    """The locators of a specification record's items, or none if the record is refused before its items."""
    try:
        if not isinstance(record, dict) or any(record.get(field) is not None for field in FLUID_FIELDS):
            return []
        items = record.get("Items")
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            return []
        app = _id(record.get("ApplicationID"))
        return [f"{app}/{_id(item.get('SpecificationID'))}" for item in items]
    except _Refuse:
        return []


def to_draft(response: bytes, vehicle: Vehicle, rights: Rights, *, content_version: str) -> Mapped:
    """The draft of a response's active, expressible specification items, and every refusal. ``vehicle`` is what the
    operator registered; ``content_version`` is MOTOR's content version, the revision's label. Raises
    :class:`~brain.entries.Refused` only when the response as a whole cannot be read."""
    body = _read(response)
    document = _document(vehicle, response)
    accepted: list[tuple[dict, dict]] = []
    refused: list[Refusal] = []
    # Two answers for one locator: which is right is unknown, so every occurrence is refused, the first one too.
    counts = Counter(locator for record in body for locator in _item_locators(record))
    for number, record in enumerate(body, 1):
        try:
            if not isinstance(record, dict):
                raise _Refuse(MALFORMED)
            app = _id(record.get("ApplicationID"))
        except _Refuse as refusal:
            refused.append(Refusal(f"record {number}", refusal.reason))
            continue
        fluid = [field for field in FLUID_FIELDS if record.get(field) is not None]
        if fluid:
            refused += [Refusal(f"{app}/{field}", FLUID_CAPACITY if field == "Capacity" else FLUID_GRADE)
                        for field in FLUID_FIELDS if field in fluid]
            continue
        items = record.get("Items")
        try:
            if not isinstance(items, list) or not items or not all(isinstance(item, dict) for item in items):
                raise _Refuse(MALFORMED)
            locators = [f"{app}/{_id(item.get('SpecificationID'))}" for item in items]
        except _Refuse as refusal:
            refused.append(Refusal(app, refusal.reason))
            continue
        try:  # what holds for the whole record, in this order
            if record.get("IsActive") is not True:
                raise _Refuse(INACTIVE if record.get("IsActive") is False else MALFORMED)
            year = _year(record, vehicle)
            _no_qualifiers(record)
            _no_attributes(record)
            cells = _subject(record)
        except _Refuse as refusal:
            refused += [Refusal(locator, refusal.reason) for locator in locators]
            continue
        for item, locator in zip(items, locators):
            if counts[locator] > 1:
                refused.append(Refusal(locator, DUPLICATE))
                continue
            try:
                candidate = _item(record, item, len(accepted) + 1, year, vehicle, cells)
            except _Refuse as refusal:
                refused.append(Refusal(locator, refusal.reason))
                continue
            try:  # alone, through the existing build and check, so that one item's contract refusal is its own
                draft, data = _draft(document, rights, content_version, [candidate])
                build(draft, data, new_id())
            except Refused as error:
                refused.append(Refusal(locator, f"contract: {error}"))
                continue
            except ValueError:  # pydantic's draft validation; its message may repeat content
                refused.append(Refusal(locator, "contract: not a valid draft"))
                continue
            accepted.append(candidate)
    if not accepted:
        return Mapped(None, None, tuple(refused))
    draft, data = _draft(document, rights, content_version, accepted)
    return Mapped(draft, data, tuple(refused))


# --- The request signature ---------------------------------------------------------------------------------------------

def _line(value: Any, pattern: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError("an input that cannot be signed unambiguously")
    return value


def signature(public_key: str, private_key: str, method: str, unix_time: int, uri: str) -> str:
    """Base64 of HMAC-SHA256, keyed with ``private_key``, over ``public_key\\nMETHOD\\nunix_time\\nuri``. ``uri`` is a path
    (with its query, if any) beginning with one ``/``: never a host. Errors name no input."""
    printable = r"[\x21-\x7e]+"
    if type(unix_time) is not int or unix_time < 0:
        raise ValueError("an input that cannot be signed unambiguously")
    message = "\n".join((_line(public_key, printable), _line(method, r"[A-Z]+"), str(unix_time),
                         _line(uri, r"/(?!/)[\x21-\x7e]*")))
    key = _line(private_key, printable).encode()
    return base64.b64encode(hmac.new(key, message.encode(), hashlib.sha256).digest()).decode()


def signed_query(public_key: str, private_key: str, method: str, unix_time: int, uri: str) -> dict[str, str]:
    """The query parameters of a signed request. The private key is never one of them."""
    return {"Scheme": "Shared", "ApiKey": public_key,
            "Sig": signature(public_key, private_key, method, unix_time, uri), "XDate": str(unix_time)}
