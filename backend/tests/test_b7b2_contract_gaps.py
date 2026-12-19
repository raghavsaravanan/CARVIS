"""M2 follow-up: the B7a-1 contract gaps that B7b-2 deferred (``brain.contracts``; docs/architecture/07-brain.md).

1. Limit words in another script or in fullwidth form ("ｍａｘ", Cyrillic "mах") cannot hide: the words around a value may
   hold only ASCII and the known unit and sign characters; any other character refuses it.
2. Lowercase "nm" is not N·m (it may be nanometres): only a capital N names newton metres.
3. A negation beside a value ("not max. 12 mm", "never 12 mm") refuses it.
4. A further stage beside a torque or a sequence refuses it (an angle or a stage word in another cell, a stage column, or a
   stage word in the excerpt): the value is then one stage of several.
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


def test_the_allowed_unit_and_sign_characters_stay_accepted():
    assert parse(prose("20 N·m", NM20, "Wheel nut: 20 N·m", table="Wheels \u2013 front")).body.quantity.value == "20"
    assert parse(prose("12 mm", MM12, "Runout: 12 mm", section="Disc runout \u2014 front")).body.quantity.value == "12"
    assert parse(cell("Bolt | Torque (N·m)", "Head | 20", "Torque (N·m)", "20", NM20)).body.quantity.value == "20"
    assert parse(prose("max. 12 mm", limit("max", "12", "mm"), "Runout: max. 12 mm")).body.quantity


def test_accented_latin_letters_are_refused_now():
    """Simplified on review: an accented letter can make a limit word ("máx"), so any letter outside ASCII refuses."""
    refused(prose("20 N·m", NM20, "Écrou de roue: 20 N·m"))
    refused(cell("Bolt | Torque (N·m)", "Tête | 20", "Torque (N·m)", "20", NM20))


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


# --- Review findings (Opus, on 405754b) --------------------------------------------------------------------------------
# B1 and B2 were the second blocking finding on the word lists, so the design was simplified: the words around a value
# may hold only ASCII and the known unit and sign characters (ALLOWED); any other character refuses it, whatever it looks
# like. B3: a lowercase n names no newton metres whatever the case of the m.

NM40 = {"form": "value", "value": "40", "unit": "N·m"}


@pytest.mark.parametrize("note", ["90º", "90˚", "90⁰", "tighten a 1/4 turn more", "a quarter turn"])
def test_review_b1_an_angle_written_otherwise_is_a_further_stage(note):
    refused(cell("Part | Torque, N·m | Note", f"Head bolt | 40 | {note}", "Torque, N·m", "40", NM40))
    refused(cell("Bolt | Torque | Note", f"Head | 20 N·m + 90° | {note}", "Torque", "20 N·m + 90°",
                 sequence(("20", "N·m"), ("90", "degree"))))


@pytest.mark.parametrize("excerpt", ["Head bolt: 40 N·m. Tighten a quarter turn more", "Head bolt: 40 N·m, final pass"])
def test_review_n3_a_further_stage_in_prose_is_refused(excerpt):
    refused(prose("40 N·m", NM40, excerpt))


@pytest.mark.parametrize("excerpt,note", [
    ("Runout ᴍᴀx 12 mm", "ᴍᴀxɪᴍᴜᴍ"), ("Runout máx 12 mm", "máximo"), ("Runout máx 12 mm", "máximo"),
    ("Runout: 12 mm (Écrou)", "Écrou"),
])
def test_review_b2_any_character_outside_the_allowed_set_is_refused(excerpt, note):
    refused(prose("12 mm", MM12, excerpt))
    refused(cell("Item | Runout (mm) | Note", f"Disc | 12 | {note}", "Runout (mm)", "12", MM12))


@pytest.mark.parametrize("raw", ["20 nM", "20 n·M", "20 n.M"])
def test_review_b3_a_lowercase_n_with_a_capital_m_is_not_newton_metres(raw):
    refused(prose(raw, NM20))
    refused(cell("Part | Value", f"Nut | {raw}", "Value", raw, NM20))
    refused(cell("Bolt | Torque (nM)", "Head | 20", "Torque (nM)", "20", NM20))


@pytest.mark.parametrize("raw,quantity", [
    ("max. １２ mm", limit("max", "12", "mm")), ("max. ١٢ mm", limit("max", "12", "mm")),
    ("２０ N·m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
    ("max. 150 N\u2009m", limit("max", "150", "N·m")),  # a space outside ASCII inside the unit
    ("20 N\u00a0m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
])
def test_a_limit_or_sequence_with_other_digits_is_refused(raw, quantity):
    refused(prose(raw, quantity, f"Bolt: {raw}"))


@pytest.mark.parametrize("excerpt,raw,quantity", [
    ("Head bolt: max. 40 N·m, final pass", "max. 40 N·m", limit("max", "40", "N·m")),
    ("Head bolt: 20 N·m + 90°, final pass", "20 N·m + 90°", sequence(("20", "N·m"), ("90", "degree"))),
])
def test_a_stage_word_beside_a_limit_or_sequence_in_prose_is_refused(excerpt, raw, quantity):
    refused(prose(raw, quantity, excerpt))


# --- Review findings, round 2 (Opus, on 7d08ce1) -----------------------------------------------------------------------
# The third blocking finding on the word lists, so the design was simplified again. B1: every text of the source (headers
# included) goes through the one ALLOWED check, on both paths, so a lookalike header cannot hide a stage word. B2: the
# stage words are built from the shared vocabulary (the number words and the turn words of the prose and unit checks), so
# the lists cannot drift apart.

CY_ANGLE = "Аngle"  # Cyrillic A
FW_FINAL = "Ｆｉｎａｌ"  # fullwidth
SEQ = sequence(("20", "N·m"), ("90", "degree"))


@pytest.mark.parametrize("stage", [CY_ANGLE, FW_FINAL, "Ｓｔａｇｅ 2"])
def test_review2_b1_a_lookalike_header_is_refused(stage):
    refused(cell(f"Bolt | Torque (N·m) | {stage}", "Head | 20 | 90", "Torque (N·m)", "20", NM20))
    refused(cell(f"Bolt | Torque | {stage}", "Head | max. 150 N·m | 90", "Torque", "max. 150 N·m", limit("max", "150", "N·m")))
    refused(cell(f"Bolt | Torque | {stage}", "Head | 20 N·m + 90° | 45", "Torque", "20 N·m + 90°", SEQ))


@pytest.mark.parametrize("header", ["Item | Thickness (mm) | Ｎｏｔｅ", "Ítem | Thickness (mm) | Note"])
def test_review2_b1_any_header_outside_the_allowed_set_is_refused(header):
    """Not only beside a torque: the header is a text of the source like any other."""
    refused(cell(header, "Pad | 2 | yes", "Thickness (mm)", "2", {"form": "value", "value": "2", "unit": "mm"}))
    refused(cell(header, "Pad | min. 2 mm | yes", "Thickness (mm)", "min. 2 mm", limit("min", "2", "mm")))


@pytest.mark.parametrize("note", ["tighten 1/4 revolution more", "a quarter more", "half again", "twist through 90",
                                  "3 clicks", "one click", "2 revolutions", "tighten again"])
def test_review2_b2_a_further_stage_in_another_cell_is_refused(note):
    refused(cell("Bolt | Torque (N·m) | Note", f"Head | 40 | {note}", "Torque (N·m)", "40", NM40))
    refused(cell("Bolt | Torque | Note", f"Head | max. 150 N·m | {note}", "Torque", "max. 150 N·m", limit("max", "150", "N·m")))
    refused(cell("Bolt | Torque | Note", f"Head | 20 N·m + 90° | {note}", "Torque", "20 N·m + 90°", SEQ))


@pytest.mark.parametrize("after", [" and afterwards a quarter revolution more", " and tighten again by a quarter",
                                   " and afterwards twist through ninety",
                                   ", twice", ", half again", ", once more", ", tighten again"])
def test_review2_b2_a_further_stage_in_prose_is_refused(after):
    refused(prose("40 N·m", NM40, f"Head bolt: 40 N·m{after}"))
    refused(prose("max. 40 N·m", limit("max", "40", "N·m"), f"Head bolt: max. 40 N·m{after}"))
    refused(prose("20 N·m + 90°", SEQ, f"Head bolt: 20 N·m + 90°{after}"))


@pytest.mark.parametrize("header,excerpt,column,raw,quantity", [
    ("Bolt | Torque (N·m) | Note", "Head | 40 | Replace the bolt", "Torque (N·m)", "40", NM40),
    ("Bolt | Torque (N·m) | Note", "Head | 40 | Clean the threads", "Torque (N·m)", "40", NM40),
    ("Bolt | Torque | Note", "Head | max. 150 N·m | Use new bolts", "Torque", "max. 150 N·m", limit("max", "150", "N·m")),
    ("Part | Thickness (mm) | Note", "Pad | 2 | a quarter of the disc", "Thickness (mm)", "2",
     {"form": "value", "value": "2", "unit": "mm"}),  # a stage word refuses only a torque
])
def test_review2_ordinary_single_stage_rows_stay_accepted(header, excerpt, column, raw, quantity):
    assert parse(cell(header, excerpt, column, raw, quantity)).body.quantity


@pytest.mark.parametrize("excerpt", ["Wheel nut: 40 N·m", "Tighten the wheel nut to 40 N·m", "Head bolt: 40 N·m, use new bolts"])
def test_review2_ordinary_single_stage_prose_stays_accepted(excerpt):
    assert parse(prose("40 N·m", NM40, excerpt)).body.quantity.value == "40"


def test_review2_the_stage_words_are_the_shared_vocabulary():
    """Every turn word and every number word that the prose check knows is a stage word, so the lists cannot drift."""
    from brain.contracts import COUNTED, NUMBER_WORDS, STAGE_WORDS, TURNS, UNIT_WORDS, prose_problem
    for word in TURNS:
        assert STAGE_WORDS.fullmatch(word) and STAGE_WORDS.fullmatch(f"{word}s") and f"{word}s" in UNIT_WORDS
        assert COUNTED.search(f"a {word}") and prose_problem(f"Tighten {{value:1}} {word}") == "unit"
    assert {"revolution", "click", "twist"} <= set(TURNS) and {"quarter", "half"} <= NUMBER_WORDS
    assert all(STAGE_WORDS.fullmatch(word) for word in NUMBER_WORDS)


def test_review2_an_invisible_character_is_outside_the_allowed_set():
    """The separate invisible-character check was folded into the one ALLOWED check, which must therefore hold none."""
    import unicodedata

    from brain.contracts import ALLOWED
    assert not any(unicodedata.category(ch) in ("Cf", "Mn", "Zs") and ch != " " for ch in ALLOWED)
    refused(cell("Bolt | Torque (N·m) | No​te", "Head | 40 | x", "Torque (N·m)", "40", NM40))
    refused(cell("Bolt | Torque | Note", "Head | max. 150 N·m | x​", "Torque", "max. 150 N·m", limit("max", "150", "N·m")))
