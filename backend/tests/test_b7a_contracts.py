"""M2 B7a-1: the evidence content contract ``carvis-evidence/1`` (T-CT and the prose half of T-EV). No database."""
from __future__ import annotations

import copy
import hashlib
import json
import uuid

import pytest

from brain.contracts import Evidence, EvidenceError, digest, parse, prose_problem, serialize

A, B, C = (str(uuid.UUID(int=n)) for n in (1, 2, 3))
SOURCE = {"revision_id": A, "fragment_ids": [B], "page": 7, "section": "Wheels", "excerpt": "Wheel nut: 120 N·m"}
FITS = {"make": "simmotors", "model": "sim_one", "year_from": 2020, "year_to": 2021}


def document(kind: str, **body) -> dict:
    subject = {"specification": {"component": "wheel_fastener", "operation": "installation", "property": "torque"},
               "procedure": {"component": "wheel_fastener", "operation": "installation"},
               "procedure_step": {}, "warning": {"component": "wheel_fastener"}}[kind]
    default = {
        "specification": {"raw_value": "120 N·m", "quantity": {"form": "value", "value": "120", "unit": "N·m"},
                          "conditions": [], "warnings": ["Dry threads at 20 °C"], "notes": []},
        "procedure": {"procedure_key": "wheel", "title": "Install the wheel", "step_count": 1, "tools": ["torque_wrench"],
                      "warnings": [], "conditions": []},
        "procedure_step": {"procedure_key": "wheel", "number": 1, "text": "Tighten the nuts to {value:1}.", "warnings": []},
        "warning": {"text": "Never work under a car held by a jack."}}[kind]
    requires = {"procedure": [{"evidence_id": B, "role": "step"}],
                "procedure_step": [{"evidence_id": A, "role": "value"}]}.get(kind, [])
    return copy.deepcopy({"schema": "carvis-evidence/1", "kind": kind, "subject": subject, "applicability": FITS,
                          "unresolved": [], "source": SOURCE, "requires": requires, "body": {**default, **body}})


def text(value: dict) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def changed(kind: str, path: str, value) -> str:
    """The document with one field set (``...`` removes it). ``path`` is dotted; a number indexes a list."""
    result = node = document(kind)
    *parents, last = path.split(".")
    for key in parents:
        node = node[int(key)] if isinstance(node, list) else node[key]
    if value is ...:
        del node[last]
    else:
        node[last] = value
    return text(result)


def refused(content: str) -> None:
    with pytest.raises(EvidenceError) as error:
        parse(content)
    # Neither the message nor the traceback repeats the content.
    assert "Wheel" not in str(error.value) and error.value.__cause__ is None


KINDS = ("specification", "procedure", "procedure_step", "warning")


@pytest.mark.parametrize("kind", KINDS)
def test_round_trip(kind):
    """T-CT: the bytes that are read are the bytes that are written, and they are what is digested."""
    content = text(document(kind))
    evidence = parse(content)
    assert evidence.kind == kind and serialize(evidence) == content
    assert digest(content) == hashlib.sha256(content.encode("utf-8")).hexdigest()


def test_numbers_stay_the_strings_of_the_source():
    content = text(document("specification", raw_value="120.50 N·m",
                            quantity={"form": "value", "value": "120.50", "unit": "N·m"}))
    content = content.replace("Wheel nut: 120 N·m", "Wheel nut: 120.50 N·m")
    assert parse(content).body.quantity.value == "120.50"
    refused(content.replace('"value":"120.50"', '"value":"120.5"'))
    refused(content.replace('"value":"120.50"', '"value":120.50'))


@pytest.mark.parametrize("raw,header,quantity", [
    ("10-12 mm", None, {"form": "range", "min": "10", "max": "12", "unit": "mm"}),
    ("42 N·m (31 ft-lb)", None, {"form": "value", "value": "42", "unit": "N·m"}),
    ("+36 mm -17 mm (+1.42 in -0.67 in)", None, {"form": "tolerance", "lower": "-17", "upper": "+36", "unit": "mm"}),
    ("120", "Torque (N·m)", {"form": "value", "value": "120", "unit": "N·m"}),
])
def test_each_form_that_the_parser_reads(raw, header, quantity):
    value = document("specification", raw_value=raw, quantity=quantity)
    value["source"]["excerpt"] = f"Wheel nut | {raw}"
    if header:
        value["source"].update(header=f"Part | {header}", value_column=header)
    assert parse(text(value)).body.quantity.model_dump() == quantity


@pytest.mark.parametrize("raw,quantity", [
    ("120 N·m", {"form": "value", "value": "121", "unit": "N·m"}),
    ("120 N·m", {"form": "value", "value": "120", "unit": "ft-lb"}),
    ("120", {"form": "value", "value": "120", "unit": "N·m"}),  # no unit anywhere in the source
    ("10-12 mm", {"form": "value", "value": "10", "unit": "mm"}),
    ("10-12 mm", {"form": "tolerance", "lower": "10", "upper": "12", "unit": "mm"}),
    ("12-10 mm", {"form": "range", "min": "12", "max": "10", "unit": "mm"}),
    # B7b-2 reads limits and sequences (test_b7b2_contract_forms.py); another reading of them is still refused.
    ("max. 12 mm", {"form": "limit", "bound": "min", "value": "12", "unit": "mm"}),
    ("20 N·m + 90 degrees", {"form": "sequence", "stages": [{"value": "90", "unit": "degree"},
                                                          {"value": "20", "unit": "N·m"}]}),
])
def test_a_quantity_that_does_not_read_back_is_refused(raw, quantity):
    value = document("specification", raw_value=raw, quantity=quantity)
    value["source"]["excerpt"] = f"Wheel nut | {raw}"
    refused(text(value))


def row(header, excerpt, column, raw, value, unit, **fits) -> str:
    """A specification whose value is the cell of ``column`` in a table row."""
    result = document("specification", raw_value=raw, quantity={"form": "value", "value": value, "unit": unit})
    result["source"].update(excerpt=excerpt, header=header, value_column=column)
    result["applicability"].update(fits)
    return text(result)


@pytest.mark.parametrize("header,excerpt,column,raw,value,unit", [
    ("Part | N·m | ft-lb", "Nut | 42 | 31", "N·m", "42", "42", "N·m"),
    ("Part | N·m | ft-lb", "Nut | 42 | 31", "ft-lb", "31", "31", "ft-lb"),
    ("| Part | Torque | Unit |", "| Nut | 42 | N·m |", "Torque", "42", "42", "N·m"),
    ("Part | Torque | Unit", "Nut | 42 N·m | N·m", "Torque", "42 N·m", "42", "N·m"),
    ("Part | N·m (ft-lb)", "Nut | 42 N·m", "N·m (ft-lb)", "42 N·m", None, None),
    ("Part | Torque | Unit | Units", "Nut | 42 | N·m | ft-lb", "Torque", "42", None, None),
    ("Part | Torque | Unit", "Nut | 42 N·m | ft-lb", "Torque", "42 N·m", None, None),
    ("Part | Torque | Note", "Nut | 42 | ft-lb scale", "Torque", "42", None, None),
    ("Part | Torque | Unit", "Nut | 42 | see note", "Torque", "42", None, None),
    ("Part | Torque, 12 mm bolt", "Nut | 42", "Torque, 12 mm bolt", "42", None, None),
    ("Part | N·m | ft-lb", "Nut | 42 | 31", "N·m", "31", None, None),
    ("Part | N·m | N·m", "Nut | 42 | 31", "N·m", "31", None, None),
    ("Part | N·m", "Nut | 42 | 31", "N·m", "42", None, None),
    ("Part | N·m | ft-lb", "Nut | 42 | 31", "Torque", "42", None, None),
    ("Part | N·m | ft-lb", "Nut | 42 | 31", None, "42", None, None),
    ("Part | N·m", "Nut | 142", "N·m", "42", None, None),
    ("Part | Max. N·m", "Nut | 42", "Max. N·m", "42", None, None),
    ("Part | N·m | Note", "Nut | 42 | then loosen", "N·m", "42", None, None),
    # The second review: a unit that the grammar does not know, or only half knows, beside one that it knows.
    ("Part | Thickness, in. (mm)", "Pad | 0.08 (2.0)", "Thickness, in. (mm)", "0.08 (2.0)", None, None),
    ("Part | Thickness, in. (mm)", "Pad | 0.08", "Thickness, in. (mm)", "0.08", None, None),
    ("Part | N-m (ft-lb)", "Nut | 108 (80)", "N-m (ft-lb)", "108 (80)", None, None),
    ("Part | N-m (ft-lb)", "Nut | 108", "N-m (ft-lb)", "108", None, None),
    ("Part | Torque lbf·ft (N·m)", "Nut | 80", "Torque lbf·ft (N·m)", "80", None, None),
    ("Part | Torque kgf (N·m)", "Nut | 400", "Torque kgf (N·m)", "400", None, None),
    ("Part | Thickness mils (mm)", "Pad | 80", "Thickness mils (mm)", "80", None, None),
    ("Part | Torque pounds (N·m)", "Nut | 400", "Torque pounds (N·m)", "400", None, None),
    ("Part | Torque | Unit", "Nut | 400 | kgf·cm (N·m)", "Torque", "400", None, None),
    ("Part | Rate (N/mm)", "Spring | 25", "Rate (N/mm)", "25", None, None),
    ("Part | Torque | Unit", "Nut | 42 (ft-lb) | N·m", "Torque", "42 (ft-lb)", None, None),
    ("Part | Torque (N·m)", "Nut | 42 (ft-lb)", "Torque (N·m)", "42 (ft-lb)", None, None),
    ("Part | Torque (N·m)", "Nut | 42 (CVT)", "Torque (N·m)", "42 (CVT)", None, None),
    ("Part | Metric | Unit | Imperial | Imperial unit", "Nut | 42 | N·m | 31 | ft-lb", "Imperial", "31", None, None),
    ("||N·m|ft-lb|", "|Nut|42||", "ft-lb", "42", None, None),
    ("||N·m|ft-lb|", "|Nut|42||", "N·m", "42", "42", "N·m"),
    ("Part | Wheel nut torque, N·m", "Nut | 42", "Wheel nut torque, N·m", "42", "42", "N·m"),
    ("Part | Minimum torque (N·m)", "Nut | 42", "Minimum torque (N·m)", "42", None, None),
    ("Part | Torque", "Nut | 42 N·m (dry)", "Torque", "42 N·m (dry)", None, None),
    ("Part | Torque (N·m) | Unit", "Nut | 42 | kgf·cm", "Torque (N·m)", "42", None, None),
    ("Part | Torque [ft-lb]", "Nut | 42", "Torque [ft-lb]", "42", "42", "ft-lb"),
    ("Part | Torque (M12 bolt)", "Nut | 42 N·m (31 ft-lb)", "Torque (M12 bolt)", "42 N·m (31 ft-lb)", None, None),
    ("Part | Torque", "Nut | 42 N·m (31 ft-lb)", "Torque", "42 N·m (31 ft-lb)", "42", "N·m"),
    # The third review: a cell with a unit under a header that names something else.
    ("Item | Opens at (°F)", "Thermostat | 180 degrees", "Opens at (°F)", "180 degrees", None, None),
    ("Part | Rate (N/mm)", "Spring | 25 mm", "Rate (N/mm)", "25 mm", None, None),
    ("Part | Torque lbf·ft (N·m)", "Nut | 80 N·m", "Torque lbf·ft (N·m)", "80 N·m", None, None),
    ("Part | Torque | Unit", "Nut | 42 N·m | -", "Torque", "42 N·m", "42", "N·m"),
    ("Part | Torque, foot pound (N·m)", "Nut | 80", "Torque, foot pound (N·m)", "80", None, None),
    ("Part | Torque foot pound | Unit", "Nut | 80 | N·m", "Torque foot pound", "80", None, None),
    ("Part | Runout microns (mm)", "Hub | 80", "Runout microns (mm)", "80", None, None),
    ("Part | Torque hundred (N·m)", "Nut | 80", "Torque hundred (N·m)", "80", None, None),
    ("Part | Lug nut torque (N·m)", "Nut | 80", "Lug nut torque (N·m)", "80", "80", "N·m"),
    ("Part | N·m", "Nut | 42 (31 ft-lb)", "N·m", "42 (31 ft-lb)", None, None),
    ("| N·m | ft-lb", "Nut | 42 |", "ft-lb", "42", None, None),
    ("| N·m | ft-lb", "Nut | 42 |", "N·m", "42", "42", "N·m"),
    # A parenthesis is the same value, range or tolerance in another unit, or the value is refused.
    *(("Part | Size", f"Nut | {cell}", "Size", cell, None, None) for cell in (
        "12 mm (+0.5 -0.2 mm)", "12 mm (+0.5 mm)", "12 mm (+0.5 in)", "12 mm (0.5 in -0.2 in)", "12 mm (12.5 mm)", "12 mm (0.4-0.5 in)",
        "42 N·m (+ 90 deg)", "42 N·m (90 degrees)", "42 N·m (5AT)", "42 N·m (2 bolts)", "42 N·m (31 psi)", "42 N·m (31 L)", "12 mm (5 bar)", "42 N·m (45 N-m)", "42 N·m (19 mm)",
        "12 mm (0.4 in -0.2 in)", "42 N·m (30-31 ft-lb)", "-10 mm (0.3-0.4 in)", "42 N·m (31 ft-lb dry)")),
    *(("Part | Size", f"Nut | {cell}", "Size", cell, "42", "N·m") for cell in (
        "42 N·m (31 lbf·ft)", "42 N·m (31 lb.-ft.)", "42 N·m (4.3 kgf·m)", "42 N·m (31 ft. lbs.)")),
])
def test_a_value_is_the_whole_cell_of_its_column(header, excerpt, column, raw, value, unit):
    """With exactly one unit, its own column's. ``None`` marks a row that is refused whatever it claims."""
    units = ("N·m", "ft-lb", "mm", "degree")
    accepted = {claim for claim in units
                if not _refuses(row(header, excerpt, column, raw, raw.split()[0], claim))}
    assert accepted == ({unit} if value else set())


def _refuses(content: str) -> bool:
    try:
        parse(content)
    except EvidenceError:
        return True
    return False


@pytest.mark.parametrize("header,raw,low,high", [
    ("Size (mm)", "+0.1 -0.2", "+0.1", "0.2"), ("Size (mm)", "0 -0.05", "0", "0.05"), ("Size (mm)", "-2 -1", "-2", "1"),
    ("Size (mm)", "+12-24", "+12", "24"), ("Size (mm)", "+12 - 24", "+12", "24"), ("Size", "+12 -24 mm", "+12", "24"),
    ("Size", "0 –0.05 mm", "0", "0.05")])
def test_two_offsets_are_not_a_range(header, raw, low, high):
    refused(text(_cell(header, raw, {"form": "range", "min": low, "max": high, "unit": "mm"})))


def test_a_range_and_a_tolerance_with_their_conversion():
    for raw, form in (("10-12 N·m (7-9 ft-lb)", {"form": "range", "min": "10", "max": "12", "unit": "N·m"}),
                      ("10 - 12 N·m", {"form": "range", "min": "10", "max": "12", "unit": "N·m"}),
                      ("10-12 ft-lb (14-16 N·m)", {"form": "range", "min": "10", "max": "12", "unit": "ft-lb"}),
                      ("12 mm (0.47 in.)", {"form": "value", "value": "12", "unit": "mm"}),
                      ("4.2 L (4.4 US qt)", {"form": "value", "value": "4.2", "unit": "L"}),
                      ("4 US qt (3.8 L)", {"form": "value", "value": "4", "unit": "US qt"}),
                      ("-1 - -0.5 degrees", {"form": "range", "min": "-1", "max": "-0.5", "unit": "degree"}),
                      ("+36 mm -17 mm (+1.42 in -0.67 in)", {"form": "tolerance", "lower": "-17", "upper": "+36", "unit": "mm"})):
        parse(text(_cell("Size", raw, form)))


def _cell(header: str, raw: str, quantity: dict) -> dict:
    value = json.loads(row(f"Part | {header}", f"Nut | {raw}", header, raw, "1", "mm"))
    value["body"]["quantity"] = quantity
    return value


@pytest.mark.parametrize("excerpt,raw", [
    ("Gap \u00ad12 mm", "12 mm"), ("Gap (-) 12 mm", "12 mm"), ("Gap (-)12 mm", "12 mm"), ("Gap -\u200b12 mm", "12 mm"),
    ("Gap \u207b12 mm", "12 mm"), ("Gap (-): 12 mm", "12 mm"), ("Vacuum: 450 mm of mercury", "450 mm"), ("Vacuum: 450 mm of Hg", "450 mm"),
    ("Pressure: 450 mm of water", "450 mm"), ("Pressure: 450 mm water", "450 mm"), ("Vacuum: 450 mm column of water", "450 mm"),
    ("Vacuum: 450 mm as a column of water", "450 mm"), ("Vacuum: 450 mm high column", "450 mm"), ("Vacuum: 450 mm as read in Hg", "450 mm"),
    ("Pressure in psi: 12 mm", "12 mm"), ("Spring rate (N/mm): 12 mm", "12 mm"), ("Torque (ft-lb): 80 N·m", "80 N·m"),
    ("Torque in lbf·ft = 80 N·m", "80 N·m"), ("Stiffness N·m/degree: 25 N·m", "25 N·m"), ("Flow (L/h) and gap: 12 mm", "12 mm"),
    ("Gap 12 mm, see the N·m column", "12 mm"), ("Gap | - | 12 mm", "12 mm"), ("Gap -= 12 mm", "12 mm"),
    ("Gap neg. 12 mm", "12 mm"), ("Gap neg 12 mm", "12 mm"), ("Gap 12 mm or 14 mm", "12 mm"), ("Gap 12 mm or 14", "12 mm"),
    ("Gap ca. 12 mm", "12 mm"), ("Gap 12 mm X", "12 mm"), ("Gap 10 mm. to 12 mm", "12 mm"), ("Nut 10 ft-lbs. to 12 N·m.", "12 N·m"), ("Gap \u00bd to 12 mm", "12 mm"),
    ("Turn 90 degrees. Gap 12 mm.", "12 mm"), ("Vacuum 450 mm. Mercury", "450 mm"), ("Gap 12 mm. to the edge", "12 mm"), ("Gap 0 . 25 mm", "25 mm"), ("Gap . 25 mm", "25 mm"), ("Vacuum: 450 mm Hg", "450 mm"),
    ("Vacuum: 450 mm hg", "450 mm"), ("Stiffness 25 N·m / degree", "25 N·m"), ("Stiffness 25 N·m·s", "25 N·m"),
    ("Gap 12 mm, per side", "12 mm"), ("The maxi\u00admum is as given. Gap 12 mm", "12 mm"),
    ("Wheel nut: 155 N·m", "5 N·m"), ("Wheel nut: 1.5 N·m", "5 N·m"), ("Gap -12 mm", "12 mm"), ("Gap − 12 mm", "12 mm"),
    ("Gap 10-12 mm", "12 mm"), ("Gap 10 to 12 mm", "12 mm"), ("Gap 10 -\n12 mm", "12 mm"), ("Gap max. 12 mm", "12 mm"),
    ("Gap not more\nthan 12 mm", "12 mm"), ("Gap up to 12 mm", "12 mm"), ("Gap ±12 mm", "12 mm"), ("Gap minus 12 mm", "12 mm"),
    ("Nut 20 N·m + 90 degrees", "20 N·m"), ("Nut 20 N·m, then a turn", "20 N·m"), ("Nut 42 N·m (31 ft-lb)", "42 N·m"),
    ("Gap 12 mm - 14 mm", "12 mm"), ("Gap 12 mm/side", "12 mm"), ("Gap 12 mm per turn", "12 mm"), ("Gap 12 mm", "12"), ("Gap 0. 25 mm", "25 mm"),
    *((f"Gap 12 mm or {word}", "12 mm") for word in ("less", "more", "greater", "higher", "lower")),
    ("Gap X12 mm", "12 mm"), ("Gap 12 mm (CVT)", "12 mm (CVT)"),
    *((f"Gap {sign}12 mm", "12 mm") for sign in "+-\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe63\uff0d"),
])
def test_a_value_outside_a_table_stands_alone(excerpt, raw):
    """Part of a number, range, limit, sign, sequence or conversion is not the value that the source states."""
    for unit in ("N·m", "mm"):
        value = document("specification", raw_value=raw, quantity={"form": "value", "value": raw.split()[0], "unit": unit})
        value["source"]["excerpt"] = excerpt
        refused(text(value))


@pytest.mark.parametrize("excerpt", ["Opens at 82 degrees C", "Opens at 82 degrees F.", "Opens at 82 degrees Celsius",
                                     "Opens at 82 degrees celsius", "Opens at 82 degrees Centigrade", "Opens at 82 degrees, C",
                                     "Opens at 82 degrees Kelvin", "Opens at 82 degrees c", "Opens at 82 degrees of Celsius", "Opens at 82 degrees as read in C"])
def test_a_temperature_is_not_an_angle(excerpt):
    value = document("specification", raw_value="82 degrees", quantity={"form": "value", "value": "82", "unit": "degree"})
    value["source"]["excerpt"] = excerpt
    refused(text(value))
    value["source"]["excerpt"] = "Turn 82 degrees"
    parse(text(value))
    refused(row("Item | Opens at (°F)", "Thermostat | 180", "Opens at (°F)", "180", "180", "degree"))
    parse(row("Item | Angle (°)", "Bolt | 90", "Angle (°)", "90", "90", "degree"))


@pytest.mark.parametrize("excerpt", [
    "Tighten the wheel nuts to 120 N·m.", "Wheel nut (front): 120 N·m", "Wheel nut=120 N·m", "120 N·m", "Wheel nut, 120 N·m, with the wheel raised",
    "Raise the wheel. Wheel nut: 120 N·m! Refit the cap.", "Wheel nut | 120 N·m | dry", "Water pump bolt: 120 N·m", "Use 120 N·m of torque"])
def test_an_ordinary_sentence_is_accepted(excerpt):
    parse(changed("specification", "source.excerpt", excerpt))


def test_a_limit_in_the_name_of_the_table_is_refused():
    refused(changed("specification", "source.section", "Minimum thickness"))
    refused(changed("specification", "source.table", "Maximum torque"))
    parse(changed("specification", "source.table", "Wheel torque"))


def test_a_column_needs_a_header():
    refused(changed("specification", "source.value_column", "Torque"))


@pytest.mark.parametrize("header,cell,column,name", [
    ("Transmission", "CVT", "N·m", "transmission"), ("Transmission type", "Manual", "N·m", "transmission"),
    ("Engine code", "K20", "N·m", "engine"), ("Engine", "2.0L", "N·m", "engine"), ("Trim", "Sport", "N·m", "trim"),
    ("Market", "US", "N·m", "market"), ("wheel_size", "17", "N·m", "wheel_size"), ("Drivetrain", "All", "N·m", "drivetrain"),
    ("Production plant", "Ohio", "N·m", "production_plant"), ("Production date", "May", "N·m", "production_date"),
    ("Part", "Nut", "6MT, N·m", "transmission"), ("Part", "Nut", "AWD (N·m)", "drivetrain"),
    ("Part", "Drain plug (CVT)", "N·m", "transmission"), ("Part", "Drain plug M/T", "N·m", "transmission")])
def test_a_variant_in_the_row_is_set_or_unresolved(header, cell, column, name):
    source = (f"{header} | {column}", f"{cell} | 42", column, "42", "42", "N·m")
    refused(row(*source))
    parse(row(*source, **({"production_from": "2020-05-01"} if name == "production_date" else {name: "some"})))
    value = json.loads(row(*source))
    value["unresolved"] = [name]
    parse(text(value))
    if column == "N·m" and header != "Part":
        parse(row(source[0], "- | 42", *source[2:]))


def test_the_axle_of_the_column_is_the_records():
    source = ("Part | Front (mm) | Rear (mm)", "Pad | 12 | 10", "Rear (mm)", "10", "10", "mm")
    for axle, accepted in ((None, False), ("front", False), ("rear", True)):
        value = json.loads(row(*source))
        if axle:
            value["subject"]["axle"] = axle
        assert _refuses(text(value)) is not accepted


def test_a_procedure_key_is_at_most_100_characters():
    for kind in ("procedure", "procedure_step"):
        parse(changed(kind, "body.procedure_key", "x" * 100))
        refused(changed(kind, "body.procedure_key", "x" * 101))


@pytest.mark.parametrize("kind,path,value", [
    ("specification", "schema", "carvis-evidence/2"),
    ("specification", "extra", 1),
    ("specification", "unresolved", ...),
    ("specification", "kind", "note"),
    ("specification", "kind", "warning"),
    ("specification", "subject.property", ...),
    ("specification", "subject.axle", "middle"),
    ("specification", "subject.component", "Wheel Fastener"),
    ("procedure", "subject.operation", ...),
    ("procedure", "subject.property", "torque"),
    ("procedure_step", "subject.component", "wheel_fastener"),
    ("procedure_step", "subject.side", "left"),
    ("warning", "subject.component", ...),
    ("warning", "subject.property", "torque"),
    ("specification", "applicability.make", ...),
    ("specification", "applicability.year_from", 2022),
    ("specification", "applicability.year_from", "2020"),
    ("specification", "applicability.year_to", 2021.0),
    ("specification", "applicability.production_from", "2020-13-01"),
    ("specification", "unresolved", ["trim", "trim"]),
    ("specification", "unresolved", ["colour"]),
    ("specification", "source.fragment_ids", []),
    ("specification", "source.fragment_ids", [B, B]),
    ("specification", "source.fragment_ids", [B.upper().replace("0", "A")]),
    ("specification", "source.page", 0),
    ("specification", "source.excerpt", "Wheel nut: see the table"),
    ("specification", "source.excerpt", "Wheel nut: 120 N·m\0"),
    ("specification", "requires", [{"evidence_id": A, "role": "value"}]),
    ("procedure", "requires", [{"evidence_id": A, "role": "step"}, {"evidence_id": A, "role": "step"}]),
    ("procedure", "requires", [{"evidence_id": A, "role": "step"},
                               {"evidence_id": A, "role": "step", "when": "After the wash"}]),
    ("procedure_step", "requires", [{"evidence_id": A, "role": "value"}, {"evidence_id": B, "role": "step"}]),
    ("warning", "requires", [{"evidence_id": A, "role": "warning"}]),
    ("procedure", "body.tools", ["Torque wrench set to 55 N·m"]),
    ("procedure", "body.step_count", 0),
    ("procedure_step", "body.number", True),
    ("specification", "body.quantity.unit", "bar"),
    ("specification", "body.quantity.value", "1e2"),
    ("specification", "body.quantity.value", "１２０"),
])
def test_malformed_content_is_refused(kind, path, value):
    """T-CT: each malformed form alone."""
    refused(changed(kind, path, value))


def test_an_unknown_field_is_refused_when_evidence_is_built():
    """Not only by the canonical form of :func:`parse`: a builder's misspelled field must not disappear silently."""
    for path in ("extra", "subject.place", "source.url", "body.note"):
        with pytest.raises(ValueError):
            Evidence.model_validate_json(changed("specification", path, "x"))


def test_an_attribute_is_either_given_or_unresolved():
    value = document("specification")
    value["applicability"]["trim"] = "sport"
    parse(text(value))
    value["unresolved"] = ["trim"]
    refused(text(value))
    value = document("specification")
    value["applicability"]["production_from"], value["unresolved"] = "2020-02-01", ["production_date"]
    refused(text(value))
    value["applicability"]["production_to"], value["unresolved"] = "2020-01-01", []
    refused(text(value))


def test_only_the_canonical_bytes_are_accepted():
    """T-EV: a duplicate key, another key order, spaces, escapes and an explicit null change the digest, not the meaning."""
    content = text(document("warning"))
    for other in (content.replace('"kind":"warning"', '"kind":"procedure","kind":"warning"'),
                  content.replace('"kind":"warning"', '"kind": "warning"'),
                  json.dumps(document("warning"), separators=(",", ":")),
                  content.replace("Never", "\\u004eever"),
                  content.replace('"subject":{', '"subject":{"axle":null,'),
                  content + "\n", "[]", "", "{"):
        assert other != content
        refused(other)


def test_content_is_at_most_32_kb():
    value = document("specification")
    value["body"]["notes"] = ["€" * 3500] * 3
    parse(text(value))
    value["body"]["notes"] *= 2
    refused(text(value))
    with pytest.raises(EvidenceError):
        serialize(Evidence.model_validate_json(text(value)))


PROSE_FIELDS = (("procedure", "body.title", False), ("procedure", "body.warnings", True),
                ("procedure", "body.conditions", True), ("procedure", "requires.0.when", False),
                ("procedure_step", "body.warnings", True), ("procedure_step", "requires.0.when", False),
                ("warning", "body.text", False))


@pytest.mark.parametrize("kind,path,many", PROSE_FIELDS)
def test_every_prose_field_refuses_a_quantity(kind, path, many):
    """T-EV: and a specification's own words are the source's, so they may hold one."""
    for words in ("Tighten to 55", "Tighten to ten newton metres"):
        refused(changed(kind, path, [words] if many else words))
    parse(changed(kind, path, ["After the wash"] if many else "After the wash"))


def test_placeholders_and_values_belong_together():
    """T-EV: N counts every entry of ``requires`` from 1."""
    warning, value = {"evidence_id": B, "role": "warning"}, {"evidence_id": A, "role": "value"}

    def step(words, *requires):
        return text({**document("procedure_step", text=words), "requires": list(requires)})
    parse(step("Tighten to {value:2}.", warning, value))
    parse(step("Tighten.", warning))
    caution = {**document("warning", text="Hot oil."), "requires": [value]}
    refused(text(caution))
    caution["body"]["text"] = "Keep below {value:1}."
    parse(text(caution))
    for content in (step("Tighten to {value:1}.", warning, value), step("Tighten to {value:3}.", warning, value),
                    step("Tighten.", value), step("Tighten to {value:1}.")):
        refused(content)
    parse(text({**document("procedure"), "requires": [{"evidence_id": B, "role": "step"}, value]}))
    parse(text({**document("procedure", title="Tighten to {value:2}"), "requires": [{"evidence_id": B, "role": "step"}, value]}))
    refused(changed("procedure", "body.title", "Tighten to {value:1}"))  # entry 1 is a step, not a value


@pytest.mark.parametrize("words,why", [
    ("Tighten to 55", "digit"), ("Tighten to ５５", "digit"), ("Loosen ½ way", "digit"),
    ("Tighten to ten newton metres", "number word"), ("Tighten to fifty-five", "number word"),
    ("Repeat once", "number word"), ("Repeat twice", "number word"), ("Then one more turn", "number word"),
    ("Remove the first bolt", "number word"), ("Use a pair of wrenches", "number word"),
    ("Two more turns", "number word"), ("Back off a quarter turn", "number word"), ("Tighten a full turn", "unit"),
    ("Give it another turn", "unit"), ("Turn it a turn", "unit"), ("Wait some minutes", "unit"),
    ("Tighten in N·m", "unit"), ("Use the ft-lb scale", "unit"), ("Use the ft lbs scale", "unit"),
    ("Heat it to the ° mark", "unit"), ("Tighten by {value:1} degrees", "unit"), ("Inflate to {value:1} bar", "unit"),
    ("Loosen {value:1} turn", "unit"), ("Loosen {value:1} click", "unit"),
    ("Tighten to fif​ty", "invisible character"), ("Tighten to {value}", "brace"), ("{value:1", "digit"),
    ("Tighten to {value:0}", "digit"), ("Tighten to {value:01}", "digit"),
])
def test_prose_refused(words, why):
    """T-EV: every way a quantity reached prose in the design reviews."""
    assert prose_problem(words) == why


@pytest.mark.parametrize("words", [
    "Tighten the drain plug to {value:1}.", "Turn the wrench clockwise until the gasket seats.",
    "After the oil has drained, refit the plug.", "Use a pry bar.", "Remove the stabilizer bar link.",
    "Press the pedal with a foot.", "Tighten the bolts in a star pattern.", "Repeat for the remaining bolts.",
    "Lower the car, then check the level.", "Support the car on stands; never work under a car held by a jack.",
    "Tighten by {value:1}, then by {value:2}.",
])
def test_ordinary_workshop_text_is_accepted(words):
    assert prose_problem(words) is None
