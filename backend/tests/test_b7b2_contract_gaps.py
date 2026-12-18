"""M2 follow-up: the B7a-1 contract gaps that B7b-2 deferred (``brain.contracts``; docs/architecture/07-brain.md).

1. Limit words in another script or in fullwidth form ("ｍａｘ", Cyrillic "mах") are limit words: the lists are matched on
   compatibility-folded text, and a letter of another script than Latin is refused, since it can stand for a Latin one.
2. Lowercase "nm" is not N·m (it may be nanometres): only a capital N names newton metres.
3. A negation beside a value ("not max. 12 mm", "never 12 mm") refuses it.
4. A further stage in another cell of the row (an angle, or a stage, step or pass column) refuses a torque or a sequence:
   the value is then one stage of several.
"""
from __future__ import annotations

import pytest

from brain.contracts import parse
from tests.test_b7a_contracts import refused
from tests.test_b7b2_contract_forms import cell, limit, prose, sequence

MM12 = {"form": "value", "value": "12", "unit": "mm"}
NM20 = {"form": "value", "value": "20", "unit": "N·m"}
FW_MAX = "ｍａｘ"  # fullwidth
CY_MAX = "mаx"  # Cyrillic a


# --- 1. limit words in another script ----------------------------------------------------------------------------------

@pytest.mark.parametrize("raw,quantity", [
    (f"{FW_MAX}. 12 mm", MM12), (f"{CY_MAX} 12 mm", MM12), (f"12 mm {FW_MAX}.", MM12), (f"12 mm {CY_MAX}", MM12),
    (f"{FW_MAX}. 12 mm", limit("max", "12", "mm")), (f"{CY_MAX} 12 mm", limit("max", "12", "mm")),
    ("12 mm ｏｒ ｌｅｓｓ", MM12), ("ｕｐ ｔｏ 12 mm", MM12), ("12 mm ＋", MM12),
])
def test_a_limit_word_in_another_script_in_the_value_is_refused(raw, quantity):
    refused(prose(raw, quantity, f"Runout: {raw}"))
    refused(cell("Part | Value", f"Disc | {raw}", "Value", raw, quantity))


@pytest.mark.parametrize("excerpt,raw,quantity", [
    (f"Runout: 12 mm {FW_MAX}.", "12 mm", MM12), (f"Runout: 12 mm {CY_MAX}", "12 mm", MM12),
    (f"{CY_MAX}imum runout: 12 mm", "12 mm", MM12), ("Ｍａｘｉｍｕｍ runout: 12 mm", "12 mm", MM12),
    (f"Runout: max. 12 mm {CY_MAX}", "max. 12 mm", limit("max", "12", "mm")),
    ("Bolt: 20 N·m + 90°, ｔｈｅｎ a turn", "20 N·m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
])
def test_a_limit_word_in_another_script_beside_the_value_is_refused(excerpt, raw, quantity):
    refused(prose(raw, quantity, excerpt))


@pytest.mark.parametrize("header,excerpt,column,raw,quantity", [
    ("Item | Thickness (mm) | Note", f"Pad | 2 | {CY_MAX}imum", "Thickness (mm)", "2", {"form": "value", "value": "2", "unit": "mm"}),
    ("Item | Thickness (mm) | Note", "Pad | 2 | ｍｉｎｉｍｕｍ", "Thickness (mm)", "2", {"form": "value", "value": "2", "unit": "mm"}),
    (f"Item | {CY_MAX}. thickness (mm)", "Pad | 2", f"{CY_MAX}. thickness (mm)", "2", {"form": "value", "value": "2", "unit": "mm"}),
])
def test_a_limit_word_in_another_script_in_the_row_is_refused(header, excerpt, column, raw, quantity):
    refused(cell(header, excerpt, column, raw, quantity))


def test_a_limit_word_in_another_script_in_the_section_or_table_is_refused():
    refused(prose("12 mm", MM12, section=f"{CY_MAX}imum runout"))
    refused(prose("12 mm", MM12, table="Ｒｕｎｏｕｔ ｌｉｍｉｔｓ"))
    refused(prose("max. 12 mm", limit("max", "12", "mm"), section="Ｍａｘｉｍｕｍ runout"))


def test_latin_letters_with_accents_and_unit_signs_stay_accepted():
    assert parse(prose("20 N·m", NM20, "Écrou de roue: 20 N·m")).body.quantity.value == "20"
    assert parse(prose("12 mm", MM12, "Runout: 12 mm", section="Bremsscheibe Rundlauf")).body.quantity.value == "12"
    assert parse(cell("Bolt | Torque (N·m)", "Tête | 20", "Torque (N·m)", "20", NM20)).body.quantity.value == "20"


# --- 2. lowercase nm ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw,quantity", [
    ("20 nm", NM20), ("20 n·m", NM20), ("20 n.m", NM20), ("20 n m", NM20),
    ("max. 150 nm", limit("max", "150", "N·m")), ("150 nm max", limit("max", "150", "N·m")),
    ("20 nm + 90°", sequence(("20", "N·m"), ("90", "degree"))),
    ("20 N·m + 30 nm", sequence(("20", "N·m"), ("30", "N·m"))),
])
def test_lowercase_nm_is_not_newton_metres(raw, quantity):
    refused(prose(raw, quantity))
    refused(cell("Part | Value", f"Nut | {raw}", "Value", raw, quantity))


@pytest.mark.parametrize("header,excerpt,column", [
    ("Bolt | Torque (nm)", "Head | 20", "Torque (nm)"), ("Bolt | Torque, nm", "Head | 20", "Torque, nm"),
    ("Bolt | Torque | Unit", "Head | 20 | nm", "Torque"), ("Bolt | nm", "Head | 20", "nm"),
])
def test_lowercase_nm_in_a_header_or_unit_column_is_not_newton_metres(header, excerpt, column):
    refused(cell(header, excerpt, column, "20", NM20))


@pytest.mark.parametrize("raw", ["20 N·m", "20 N.m", "20 Nm", "20 N m", "20 newton-meters"])
def test_newton_metres_with_a_capital_n_stay_accepted(raw):
    assert parse(prose(raw, NM20)).body.quantity.unit == "N·m"


def test_a_header_with_capital_nm_stays_accepted():
    assert parse(cell("Bolt | Torque (Nm)", "Head | 20", "Torque (Nm)", "20", NM20)).body.quantity.unit == "N·m"


# --- 3. a negation beside the value ------------------------------------------------------------------------------------

@pytest.mark.parametrize("excerpt,raw,quantity", [
    ("Runout: not max. 12 mm", "max. 12 mm", limit("max", "12", "mm")),
    ("Runout must not be max. 12 mm", "max. 12 mm", limit("max", "12", "mm")),
    ("Thickness: never min. 2 mm", "min. 2 mm", limit("min", "2", "mm")),
    ("Runout: max. 12 mm is not permitted", "max. 12 mm", limit("max", "12", "mm")),
    ("Runout: not 12 mm", "12 mm", MM12), ("Runout, never 12 mm", "12 mm", MM12),
    ("Runout: 12 mm is no longer used", "12 mm", MM12), ("Do not use 12 mm", "12 mm", MM12),
    ("Wheel nut: don't torque to 20 N·m", "20 N·m", NM20), ("Wheel nut: 20 N·m does not apply", "20 N·m", NM20),
    ("Bolt: not 20 N·m + 90°", "20 N·m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
    ("Bolt: 20 N·m + 90° without the angle", "20 N·m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
])
def test_a_negation_beside_the_value_is_refused(excerpt, raw, quantity):
    refused(prose(raw, quantity, excerpt))


@pytest.mark.parametrize("header,excerpt,column,raw,quantity", [
    ("Item | Not to use (mm)", "Pad | 2", "Not to use (mm)", "2", {"form": "value", "value": "2", "unit": "mm"}),
    ("Item | Thickness never", "Pad | min. 2 mm", "Thickness never", "min. 2 mm", limit("min", "2", "mm")),
])
def test_a_negation_in_the_value_column_header_is_refused(header, excerpt, column, raw, quantity):
    refused(cell(header, excerpt, column, raw, quantity))


def test_a_negation_in_the_section_or_table_is_refused():
    refused(prose("12 mm", MM12, section="Not applicable runout"))
    refused(prose("max. 12 mm", limit("max", "12", "mm"), table="Values not used"))


def test_words_that_contain_a_negation_stay_accepted():
    assert parse(prose("12 mm", MM12, "Knot runout: 12 mm")).body.quantity.value == "12"
    assert parse(prose("max. 12 mm", limit("max", "12", "mm"), "Notched disc runout: max. 12 mm")).body.quantity


# --- 4. a further stage in another cell --------------------------------------------------------------------------------

@pytest.mark.parametrize("header,excerpt,column,raw,quantity", [
    ("Bolt | Torque (N·m) | Angle", "Head | 20 | 90°", "Torque (N·m)", "20", NM20),
    ("Bolt | Torque (N·m) | Angle", "Head | 20 | 90", "Torque (N·m)", "20", NM20),
    ("Bolt | Torque (N·m) | Then", "Head | 20 | 90 degrees", "Torque (N·m)", "20", NM20),
    ("Bolt | Torque | Turn", "Head | 20 N·m | 90°", "Torque", "20 N·m", NM20),
    ("Bolt | Stage 1 (N·m) | Stage 2 (N·m)", "Head | 20 | 40", "Stage 1 (N·m)", "20", NM20),
    ("Bolt | Step 1 (N·m) | Step 2", "Head | 20 | 90°", "Step 1 (N·m)", "20", NM20),
    ("Bolt | 1st (N·m) | 2nd (N·m)", "Head | 20 | 40", "1st (N·m)", "20", NM20),
    ("Bolt | Torque (N·m) | Final", "Head | 20 | 40", "Torque (N·m)", "20", NM20),
    ("Bolt | Torque (N·m) | Second pass", "Head | 20 | 40", "Torque (N·m)", "20", NM20),
    ("Bolt | Initial torque (N·m)", "Head | 20", "Initial torque (N·m)", "20", NM20),
    ("Bolt | Torque | Angle", "Head | max. 150 N·m | 90°", "Torque", "max. 150 N·m", limit("max", "150", "N·m")),
    ("Bolt | Torque | Angle", "Head | 20 N·m + 90° | 45°", "Torque", "20 N·m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
    ("Bolt | Torque | Final", "Head | 20 N·m + 90° | 45", "Torque", "20 N·m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
])
def test_a_further_stage_in_another_cell_is_refused(header, excerpt, column, raw, quantity):
    refused(cell(header, excerpt, column, raw, quantity))


@pytest.mark.parametrize("header,excerpt,column,raw,quantity", [
    ("Bolt | Torque (N·m) | Torque (ft-lb)", "Head | 20 | 15", "Torque (N·m)", "20", NM20),  # a conversion column
    ("Bolt | Torque (N·m) | Note", "Head | 20 | Replace the bolt", "Torque (N·m)", "20", NM20),
    ("Bolt | Torque | Unit", "Head | 20 | N·m", "Torque", "20", NM20),
    ("Part | Thickness (mm) | Angle", "Pad | 2 | 90°", "Thickness (mm)", "2", {"form": "value", "value": "2", "unit": "mm"}),
])
def test_a_row_without_a_further_stage_stays_accepted(header, excerpt, column, raw, quantity):
    assert parse(cell(header, excerpt, column, raw, quantity)).body.quantity


@pytest.mark.parametrize("note", ["＞", "＜", "≦"])  # fullwidth and compatibility signs fold to a limit sign
def test_a_compatibility_limit_sign_in_another_cell_is_refused(note):
    refused(cell("Item | Thickness (mm) | Note", f"Pad | 2 | {note}", "Thickness (mm)", "2",
                 {"form": "value", "value": "2", "unit": "mm"}))


@pytest.mark.parametrize("extra", ["90°", "90 degrees", "90 deg"])
def test_an_angle_in_a_neutral_column_is_a_further_stage(extra):
    refused(cell("Bolt | Torque (N·m) | Extra", f"Head | 20 | {extra}", "Torque (N·m)", "20", NM20))
    refused(cell("Bolt | Torque | Extra", f"Head | 20 N·m + 90° | {extra}", "Torque", "20 N·m + 90°",
                 sequence(("20", "N·m"), ("90", "degree"))))
