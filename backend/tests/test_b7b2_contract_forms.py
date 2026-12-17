"""M2 B7b-2: the parser extensions for limits and torque-angle sequences in the content contract (``brain.contracts``;
docs/architecture/07-brain.md "Knowledge model"). Accepted forms read back exactly; every neighbour stays refused.
Design review findings 1 and 2 (limit words outside the one bound token; sequences only of torque and angle)."""
from __future__ import annotations

import json

import pytest

from brain.compile import quantity as spoken
from brain.contracts import parse
from tests.test_b7a_contracts import document, refused, text


def limit(bound: str, value: str, unit: str) -> dict:
    return {"form": "limit", "bound": bound, "value": value, "unit": unit}


def sequence(*stages) -> dict:
    return {"form": "sequence", "stages": [{"value": value, "unit": unit} for value, unit in stages]}


def prose(raw: str, quantity: dict, excerpt: str | None = None, **source) -> str:
    value = document("specification", raw_value=raw, quantity=quantity)
    value["source"].update(excerpt=excerpt if excerpt is not None else f"Wheel nut: {raw}", **source)
    return text(value)


def cell(header: str, excerpt: str, column: str, raw: str, quantity: dict) -> str:
    value = document("specification", raw_value=raw, quantity=quantity)
    value["source"].update(excerpt=excerpt, header=header, value_column=column)
    return text(value)


LIMITS = [
    ("max. 12 mm", limit("max", "12", "mm")), ("max 12 mm", limit("max", "12", "mm")),
    ("maximum 0.05 mm", limit("max", "0.05", "mm")), ("min. 1.6 mm", limit("min", "1.6", "mm")),
    ("minimum 1.6 mm", limit("min", "1.6", "mm")), ("≤ 0.05 mm", limit("max", "0.05", "mm")),
    ("≥1.6 mm", limit("min", "1.6", "mm")), ("12 mm max.", limit("max", "12", "mm")), ("12 mm max", limit("max", "12", "mm")),
    ("1.6 mm minimum", limit("min", "1.6", "mm")), ("max. 760 mm", limit("max", "760", "mm")),
    ("max. 150 N·m", limit("max", "150", "N·m")),
]
SEQUENCES = [
    ("20 N·m + 90 degrees", sequence(("20", "N·m"), ("90", "degree"))),
    ("20 N·m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
    ("30 N·m + 90° + 45°", sequence(("30", "N·m"), ("90", "degree"), ("45", "degree"))),
    ("15 ft-lb + 25 ft-lb + 90°", sequence(("15", "ft-lb"), ("25", "ft-lb"), ("90", "degree"))),
]


@pytest.mark.parametrize("raw,quantity", LIMITS + SEQUENCES)
def test_a_limit_or_a_sequence_reads_back_in_prose(raw, quantity):
    assert parse(prose(raw, quantity)).body.quantity.model_dump(mode="json") == quantity


@pytest.mark.parametrize("raw,quantity", LIMITS + SEQUENCES)
def test_a_limit_or_a_sequence_reads_back_in_a_table_cell(raw, quantity):
    assert parse(cell("Part | Value", f"Nut | {raw}", "Value", raw, quantity)).body.quantity.model_dump(mode="json") == quantity


@pytest.mark.parametrize("raw,quantity", LIMITS + SEQUENCES)
def test_another_reading_of_the_same_text_is_refused(raw, quantity):
    """The bound, the value, the unit and every stage must be the source's."""
    wrong = json.loads(json.dumps(quantity))
    if wrong["form"] == "limit":
        for change in ({"bound": "min" if wrong["bound"] == "max" else "max"}, {"value": wrong["value"] + "1"},
                       {"unit": "ft-lb" if wrong["unit"] != "ft-lb" else "N·m"}):
            refused(prose(raw, {**wrong, **change}))
        refused(prose(raw, {"form": "value", "value": wrong["value"], "unit": wrong["unit"]}))
    else:
        refused(prose(raw, {**wrong, "stages": wrong["stages"][::-1]}))
        refused(prose(raw, {**wrong, "stages": wrong["stages"][:-1] if len(wrong["stages"]) > 2 else wrong["stages"][:1]}))
        refused(prose(raw, {"form": "value", **wrong["stages"][0]}))


@pytest.mark.parametrize("raw,quantity", [
    # still not a known form
    ("< 12 mm", limit("max", "12", "mm")), ("> 1.6 mm", limit("min", "1.6", "mm")),
    ("12 mm or less", limit("max", "12", "mm")), ("up to 12 mm", limit("max", "12", "mm")),
    ("max. 10-12 mm", limit("max", "10", "mm")), ("max. ±12 mm", limit("max", "12", "mm")),
    ("max. 12", limit("max", "12", "mm")),  # a bound needs the value's own unit
    ("5 min", limit("min", "5", "mm")),  # minutes, not a minimum
    ("max. -12 mm", limit("max", "-12", "mm")), ("max. 12 mm max.", limit("max", "12", "mm")),
    ("25 N·m (18 ft-lb) max", limit("max", "25", "N·m")), ("max. 25 N·m (18 ft-lb)", limit("max", "25", "N·m")),
    ("max.12 mm", limit("max", "12", "mm")), ("approx. 12 mm", limit("max", "12", "mm")),
    # a sequence is torque, then torque or angle, each stage with its own unit and no sign
    ("45 mm + 0.5 mm", sequence(("45", "mm"), ("0.5", "mm"))), ("4.0 L + 0.3 L", sequence(("4.0", "L"), ("0.3", "L"))),
    ("90° + 45°", sequence(("90", "degree"), ("45", "degree"))), ("20 N·m + 12 mm", sequence(("20", "N·m"), ("12", "mm"))),
    ("20 + 90°", sequence(("20", "N·m"), ("90", "degree"))), ("20 N·m + -90°", sequence(("20", "N·m"), ("-90", "degree"))),
    ("+20 N·m + 90°", sequence(("+20", "N·m"), ("90", "degree"))), ("20 N·m +90°", sequence(("20", "N·m"), ("90", "degree"))),
    ("20 N·m, then 90°", sequence(("20", "N·m"), ("90", "degree"))), ("20 N·m + 90° max", sequence(("20", "N·m"), ("90", "degree"))),
    ("20 N·m + 90 degrees C", sequence(("20", "N·m"), ("90", "degree"))),
])
def test_a_neighbouring_form_stays_refused(raw, quantity):
    refused(prose(raw, quantity))
    refused(cell("Part | Value", f"Nut | {raw}", "Value", raw, quantity))


@pytest.mark.parametrize("excerpt,raw,quantity", [
    # review finding 1: the limit word stands beside the value, not in it
    ("Pad thickness: 2 mm min.", "2 mm", {"form": "value", "value": "2", "unit": "mm"}),
    ("Pad thickness: 2 mm minimum", "2 mm", {"form": "value", "value": "2", "unit": "mm"}),
    ("Maximum runout: 12 mm", "12 mm", {"form": "value", "value": "12", "unit": "mm"}),
    ("Pad thickness: min. 2 mm or more", "min. 2 mm", limit("min", "2", "mm")),
    ("Runout: max. 12 mm, below the limit", "max. 12 mm", limit("max", "12", "mm")),
    ("Runout: max. 12 mm max.", "max. 12 mm", limit("max", "12", "mm")),
    ("Bolt: 20 N·m + 90° + 90°", "20 N·m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
    ("Bolt: 10 N·m + 20 N·m + 90°", "20 N·m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
    ("Bolt: 20 N·m + 90°, then a further turn", "20 N·m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
])
def test_a_limit_word_or_a_stage_beside_the_value_is_refused(excerpt, raw, quantity):
    refused(prose(raw, quantity, excerpt))


@pytest.mark.parametrize("header,excerpt,column,raw,quantity", [
    ("Item | Thickness (mm) | Note", "Pad | 2 | minimum", "Thickness (mm)", "2", {"form": "value", "value": "2", "unit": "mm"}),
    ("Item | Thickness | Note", "Pad | min. 2 mm | or more", "Thickness", "min. 2 mm", limit("min", "2", "mm")),
    ("Item | Max. thickness", "Pad | max. 2 mm", "Max. thickness", "max. 2 mm", limit("max", "2", "mm")),
    ("Item | Thickness (in)", "Pad | min. 2 mm", "Thickness (in)", "min. 2 mm", limit("min", "2", "mm")),
    ("Item | Thickness | Unit", "Pad | min. 2 mm | in", "Thickness", "min. 2 mm", limit("min", "2", "mm")),
    ("Bolt | Torque (N·m)", "Head | 20 N·m + 90°", "Torque (N·m)", "20 N·m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
    ("Bolt | Torque | Unit", "Head | 20 N·m + 90° | N·m", "Torque", "20 N·m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
    ("Bolt | Torque | Stage", "Head | 20 N·m + 90° | then 90°", "Torque", "20 N·m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
])
def test_a_table_gives_a_limit_or_a_sequence_no_other_unit_or_bound(header, excerpt, column, raw, quantity):
    refused(cell(header, excerpt, column, raw, quantity))


def test_the_same_unit_in_the_header_is_one_unit_for_a_limit():
    parse(cell("Item | Thickness (mm)", "Pad | 2", "Thickness (mm)", "2", {"form": "value", "value": "2", "unit": "mm"}))
    # A limit carries its own unit; a header that names the same one is one unit, as for a value.
    assert parse(cell("Item | Thickness (mm)", "Pad | min. 2 mm", "Thickness (mm)", "min. 2 mm", limit("min", "2", "mm"))).body.quantity


def test_a_limit_word_in_the_section_or_table_still_refuses():
    refused(prose("max. 12 mm", limit("max", "12", "mm"), section="Maximum runout"))
    refused(prose("max. 12 mm", limit("max", "12", "mm"), table="Runout limits"))


@pytest.mark.parametrize("raw,quantity,words", [
    ("max. 12 mm", limit("max", "12", "mm"), "at most 12 millimeters"),
    ("1.6 mm minimum", limit("min", "1.6", "mm"), "at least 1.6 millimeters"),
    ("20 N·m + 90°", sequence(("20", "N·m"), ("90", "degree")), "20 newton meters, then 90 degrees"),
])
def test_the_compiler_speaks_what_was_read(raw, quantity, words):
    assert spoken(parse(prose(raw, quantity)).body.quantity) == words


@pytest.mark.parametrize("raw,quantity", LIMITS[:1] + SEQUENCES[:1])
def test_a_limit_or_a_sequence_must_be_the_cell_of_its_column(raw, quantity):
    refused(cell("Part | Value | Other", f"Nut | 1 mm | {raw}", "Value", raw, quantity))
    refused(cell("Part | Value", f"Nut | {raw} (old)", "Value", raw, quantity))
