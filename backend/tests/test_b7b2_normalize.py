"""Technical normalization golden tests (M2 B7b-2; docs/architecture/07-brain.md "Knowledge construction").

Every form that 07 lists keeps its value, unit, sign, decimal, range, tolerance, position, row and column association,
warning scope and heading context, and its exact source text. Everything here is invented.
"""
import pytest

from brain.normalize import Measure, Token, blocks, tokens


def only(text: str) -> Token:
    found = [token for token in tokens(text) if token.kind != "word"]
    assert len(found) == 1, found
    token = found[0]
    assert text[token.start:token.end] == token.raw  # the original representation is kept
    return token


@pytest.mark.parametrize("text,raw,value", [
    # 07: "3.5 L"
    ("Capacity 3.5 L", "3.5 L", Measure("value", ("3.5",), "L")),
    ("Capacity 3.5L", "3.5L", Measure("value", ("3.5",), "L")),
    ("Capacity 3.50 L", "3.50 L", Measure("value", ("3.50",), "L")),  # source precision: never 3.5
    # 07: "10.5 Ω" (the ohm sign and the Greek letter are one unit)
    ("Resistance 10.5 Ω", "10.5 Ω", Measure("value", ("10.5",), "Ω")),
    ("Resistance 10.5 Ω", "10.5 Ω", Measure("value", ("10.5",), "Ω")),
    ("Resistance 10.5 ohms", "10.5 ohms", Measure("value", ("10.5",), "Ω")),
    # units
    ("Torque 143 N·m", "143 N·m", Measure("value", ("143",), "N·m")),
    ("Torque 143 Nm", "143 Nm", Measure("value", ("143",), "N·m")),
    ("Torque 143 N.m", "143 N.m", Measure("value", ("143",), "N·m")),
    ("Torque 105 ft-lb", "105 ft-lb", Measure("value", ("105",), "ft-lb")),
    ("Torque 105 lb·ft", "105 lb·ft", Measure("value", ("105",), "ft-lb")),
    ("Torque 89 in-lb", "89 in-lb", Measure("value", ("89",), "in-lb")),
    ("Gap 0.8 mm", "0.8 mm", Measure("value", ("0.8",), "mm")),
    ("Turn 90°", "90°", Measure("value", ("90",), "degree")),
    ("Opens at 82 °C", "82 °C", Measure("value", ("82",), "°C")),  # a temperature is not an angle
    ("Opens at 180°F", "180°F", Measure("value", ("180",), "°F")),
    ("Pressure 250 kPa", "250 kPa", Measure("value", ("250",), "kPa")),
    ("Voltage 12.6 V", "12.6 V", Measure("value", ("12.6",), "V")),
    # sign and decimal
    ("Camber -0.5°", "-0.5°", Measure("value", ("-0.5",), "degree")),
    ("Camber −0.5°", "−0.5°", Measure("value", ("-0.5",), "degree")),  # the minus sign is a minus
    ("Toe +0.10 mm", "+0.10 mm", Measure("value", ("+0.10",), "mm")),
    ("Gap .8 mm", ".8 mm", Measure("value", (".8",), "mm")),
    # range
    ("Gap 0.7-0.9 mm", "0.7-0.9 mm", Measure("range", ("0.7", "0.9"), "mm")),
    ("Gap 0.7 – 0.9 mm", "0.7 – 0.9 mm", Measure("range", ("0.7", "0.9"), "mm")),
    ("Camber -1.0 - +0.5°", "-1.0 - +0.5°", Measure("range", ("-1.0", "+0.5"), "degree")),
    # tolerance
    ("Height 731 ± 15 mm", "± 15 mm", Measure("tolerance", ("-15", "+15"), "mm")),
    ("Height +36 mm -17 mm", "+36 mm -17 mm", Measure("tolerance", ("-17", "+36"), "mm")),
    # limit
    ("Runout max. 0.05 mm", "max. 0.05 mm", Measure("limit", ("0.05",), "mm", "max")),
    ("Thickness minimum 1.6 mm", "minimum 1.6 mm", Measure("limit", ("1.6",), "mm", "min")),
    ("Runout 0.05 mm max", "0.05 mm max", Measure("limit", ("0.05",), "mm", "max")),
    ("Runout ≤ 0.05 mm", "≤ 0.05 mm", Measure("limit", ("0.05",), "mm", "max")),
    ("Thickness ≥ 1.6 mm", "≥ 1.6 mm", Measure("limit", ("1.6",), "mm", "min")),
])
def test_a_quantity_keeps_its_value_unit_and_text(text, raw, value):
    token = only(text)
    assert (token.kind, token.raw, token.value) == ("quantity", raw, value)


@pytest.mark.parametrize("text,raw,stages", [
    # 07: "90° + 45°"
    ("Then 90° + 45°", "90° + 45°", (("90", "degree"), ("45", "degree"))),
    ("Bolt 30 N·m + 90°", "30 N·m + 90°", (("30", "N·m"), ("90", "degree"))),
    ("Bolt 30 N·m + 90° + 90°", "30 N·m + 90° + 90°", (("30", "N·m"), ("90", "degree"), ("90", "degree"))),
])
def test_a_sequence_keeps_its_stages_in_order(text, raw, stages):
    token = only(text)
    assert (token.kind, token.raw) == ("sequence", raw)
    assert tuple((stage.numbers[0], stage.unit) for stage in token.value) == stages


@pytest.mark.parametrize("text,raw,value", [
    # 07: "P0302"
    ("Code P0302 is stored", "P0302", "P0302"), ("code p0302", "p0302", "P0302"), ("U0100 lost", "U0100", "U0100"),
    ("B1A2F set", "B1A2F", "B1A2F"),
])
def test_a_trouble_code_is_one_token(text, raw, value):
    token = only(text)
    assert (token.kind, token.raw, token.value) == ("code", raw, value)


@pytest.mark.parametrize("text,raw,value", [
    # 07: "M12 × 1.5"
    ("Bolt M12 × 1.5", "M12 × 1.5", ("12", "1.5")), ("Bolt M12x1.5", "M12x1.5", ("12", "1.5")),
    ("Bolt M12 X 1.25", "M12 X 1.25", ("12", "1.25")), ("Bolt M8", "M8", ("8", None)),
])
def test_a_thread_is_not_a_quantity(text, raw, value):
    token = only(text)
    assert (token.kind, token.raw, token.value) == ("thread", raw, value)


@pytest.mark.parametrize("text,values", [
    ("Front left", ("front", "left")), ("rear right", ("rear", "right")), ("LH front", ("left", "front")),
    ("RH rear", ("right", "rear")), ("Upper inner", ("upper", "inner")), ("lower outer", ("lower", "outer")),
])
def test_positions_are_kept_and_never_swapped(text, values):
    found = [token for token in tokens(text) if token.kind == "position"]
    assert tuple(token.value for token in found) == values


@pytest.mark.parametrize("text", ["Gap 1,5 mm", "Torque 1,500 N·m", "Gap 0. 25 mm", "Gap 12 mm/side", "Bolt 12 mm per turn",
                                  "Gap X12 mm", "1/2 L"])
def test_an_ambiguous_number_is_not_a_quantity(text):
    """A decimal comma, a broken decimal, a rate and a fraction are never read as some other value."""
    assert not [token for token in tokens(text) if token.kind in ("quantity", "sequence")]


def test_two_values_stay_two():
    found = [token.value for token in tokens("Front 143 N·m, rear 151 N·m") if token.kind == "quantity"]
    assert found == [Measure("value", ("143",), "N·m"), Measure("value", ("151",), "N·m")]


def test_a_value_with_its_conversion_is_one_value_and_the_conversion():
    found = [token for token in tokens("Torque 143 N·m (105 ft-lb)") if token.kind == "quantity"]
    assert [(token.raw, token.value) for token in found] == [
        ("143 N·m", Measure("value", ("143",), "N·m")), ("105 ft-lb", Measure("value", ("105",), "ft-lb"))]


PAGE = """# Wheels

## Tightening torques for installation

Wheel fastener torques

| Fastener | Front axle torque (N·m) | Rear axle torque (N·m) |
|---|---|---|
| Wheel nut | 143 | 151 |
| Spare carrier bolt |  | 22 |

WARNING: Support the car on stands before you remove a wheel.

## Front wheel installation

1. Place the wheel on the hub.
2. Tighten the wheel nuts to 143 N·m.

CAUTION: Never use an impact gun on the wheel nuts.
"""


def test_a_table_row_keeps_its_columns():
    """Row and column association: each cell with its own header, an empty cell empty, never shifted."""
    tables = [block for block in blocks(PAGE) if block.kind == "table"]
    assert len(tables) == 1
    table = tables[0]
    assert table.title == "Wheel fastener torques" and table.section == ("Wheels", "Tightening torques for installation")
    assert table.header == ("Fastener", "Front axle torque (N·m)", "Rear axle torque (N·m)")
    assert [row.cells for row in table.rows] == [("Wheel nut", "143", "151"), ("Spare carrier bolt", "", "22")]
    assert [row.number for row in table.rows] == [1, 2]
    lines = PAGE.splitlines()
    for row in table.rows:  # header, rule and row are exact lines of the page
        assert row.text.splitlines() == [lines[6], lines[7], lines[8 + row.number - 1]]


def test_a_row_with_another_number_of_cells_is_not_a_row():
    page = "| A | B |\n|---|---|\n| x | 1 | 2 |\n| y | 3 |\n"
    (table,) = [block for block in blocks(page) if block.kind == "table"]
    assert [row.cells for row in table.rows] == [("y", "3")] and [row.number for row in table.rows] == [2]


def test_warning_scope_and_heading_context():
    found = [(block.kind, block.section, block.text) for block in blocks(PAGE) if block.kind in ("warning", "steps")]
    assert found == [
        ("warning", ("Wheels", "Tightening torques for installation"),
         "WARNING: Support the car on stands before you remove a wheel."),
        ("steps", ("Wheels", "Front wheel installation"), "1. Place the wheel on the hub.\n2. Tighten the wheel nuts to 143 N·m."),
        ("warning", ("Wheels", "Front wheel installation"), "CAUTION: Never use an impact gun on the wheel nuts."),
    ]
    (steps,) = [block for block in blocks(PAGE) if block.kind == "steps"]
    assert steps.steps == ((1, "Place the wheel on the hub."), (2, "Tighten the wheel nuts to 143 N·m."))


def test_a_list_out_of_order_is_kept_as_written():
    (steps,) = [block for block in blocks("## Job\n\n1. One thing.\n3. Another thing.\n") if block.kind == "steps"]
    assert steps.steps == ((1, "One thing."), (3, "Another thing."))  # the extractor refuses the gap, nothing renumbers
