"""M2 B7d: what a question asks for (``brain/questions.py``), without a database.

``data/b7d_questions_*.json`` is the evaluation suite: natural phrasings, written by authors who did not know the list. The
list was tuned on ``open``. Nothing was ever changed for a sentence of ``held``; if one fails, say so before changing the list.
"""
from __future__ import annotations

import json
from dataclasses import fields
from pathlib import Path

import pytest

from brain import questions as q
from brain.questions import COMPONENTS, OPERATIONS, PROPERTIES, Question, Unclear, says_yes, understand

CAR = {"year": 2021, "make": "SimMotors", "model": "Sim One", "attributes": {
    "transmission": {"state": "known", "value": "CVT"}, "drivetrain": {"state": "unknown"}}}
LUGS = Question("specification", "wheel_fastener", "torque", axle="front")
OIL = Question("specification", "engine_oil", "fluid_capacity", "oil_and_filter")


def same(text: str, topic: Question | None = None, **expected) -> None:
    assert understand(text, CAR, topic) == Question(**{"kind": "specification", **expected}), text


def unclear(text: str, reason: str, what: str | None = None, topic: Question | None = None, offer: Question | None = None) -> None:
    found = understand(text, CAR, topic)
    assert isinstance(found, Unclear) and found.reason == reason and found.offer == offer, (text, found)
    assert what is None or found.what == what, (text, found)


# --- The evaluation suite --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, least", [("open", 0.85), ("held", 0.84)])
def test_evaluation(name, least):
    """Zero wrong parts, zero answers to what must be refused, and at least this share understood without a question back."""
    rows = json.loads((Path(__file__).parent / "data" / f"b7d_questions_{name}.json").read_text())
    good = clear = 0
    for row in rows:
        topic = Question(**row["topic"]) if row["topic"] else None
        found = understand(row["say"], CAR, topic)
        if isinstance(row["expect"], str):
            assert isinstance(found, Unclear), (row["say"], found)
            continue
        clear += 1
        good += found == Question(**row["expect"])
        if isinstance(found, Question):
            assert found.component == row["expect"]["component"], (row["say"], found)
    assert good >= least * clear, f"{good} of {clear}"


# --- Nothing that is not listed becomes a part ----------------------------------------------------------------------

PARTS = [" ".join(phrase) for phrase, meaning in q.PHRASES.items() if "component" in meaning]
OTHERS = sorted(q.NOT_COVERED) + ["cooler", "washer", "wrench", "cover", "cap", "socket", "seal", "flange", "stud", "line", "spring"]


@pytest.mark.parametrize("part", PARTS)
def test_a_listed_part_with_an_unlisted_word_is_not_understood_and_not_offered(part):
    """"The oil cooler torque" is not the oil's. Also with the words in the other order."""
    assert isinstance(understand(f"{part} torque", CAR), (Question, Unclear))
    for other in OTHERS:
        for text in (f"torque for the {part} {other}", f"{other} {part} torque"):
            found = understand(text, CAR)
            assert isinstance(found, Unclear) and found.offer is None, (text, found)


def test_the_lists_do_not_contradict_each_other():
    """An ordinary word is never a part that is not covered, another car, or a word of a subject's name alone."""
    alone = {phrase[0] for phrase in q._LIST if len(phrase) == 1}
    assert not alone & (q.NOT_COVERED | q.OTHER_MAKES) and q.ORDINARY <= alone
    assert not q.ORDINARY & {"plug", "manifold", "suspension", "filter", "pan", "intake", "camber", "off", "turn", "part", "size",
                             "kind", "type", "socket", "cost", "price", "brand", "weight", "often", "remove", "cover", "line"}
    for phrase, meaning in q.PHRASES.items():
        assert meaning.get("component", "wheel_fastener") in COMPONENTS and meaning.get("property", "torque") in PROPERTIES, phrase
        assert meaning.get("operation", "general") in OPERATIONS, phrase
        for name, values in q.POSITIONS.items():
            assert meaning.get(name, values[0]) in values, phrase


def test_every_subject_can_be_named():
    said = {meaning["component"] for meaning in q.PHRASES.values() if "component" in meaning}
    assert said == set(COMPONENTS)


# --- Ordinary questions ----------------------------------------------------------------------------------------------

def test_shorthand_plurals_and_filler():
    for text in ("lug nut torque", "uh hey, how tight do the lugs go?", "Torque spec for wheel bolts, please!", "lugnuts ft-lbs",
                 "so my boss told me not to guess, what do the wheel nuts torque to", "the wheel torque"):
        same(text, component="wheel_fastener", property="torque")
    same("how much oil with the filter", component="engine_oil", property="fluid_capacity", operation="oil_and_filter")
    same("oil only, how many quarts of oil", component="engine_oil", property="fluid_capacity", operation="oil_only")
    same("ride height at the back", component="suspension_height", property="dimension", axle="rear")
    same("how high should the front suspension sit", component="suspension_height", property="dimension", axle="front")
    same("walk me through the oil filter", kind="procedure", component="oil_filter")
    same("upper left inner camber bolt torque for the alignment", component="camber_fastener", property="torque",
         operation="alignment", side="left", level="upper", depth="inner")


def test_what_is_missing_or_said_twice():
    unclear("what's the torque", "missing", "component")
    unclear("the oil filter", "missing", "property")
    unclear("engine torque", "missing", "component", LUGS)
    unclear("hello", "missing", "component", LUGS)
    unclear("front and rear lug nut torque", "several", "axle")
    unclear("lug nut and drain plug torque", "several", "component")
    unclear("lug nut specs and steps", "several", "kind")
    unclear("oil filter bolts torque", "word", "bolts")


def test_another_car():
    for text in ("lug nut torque on a honda", "2019 sim one lug nut torque", "lug nut torque for the sim two", "6mt drain plug torque",
                 "awd ride height", "twenty nineteen sim one lug torque", "two thousand nineteen lug torque", "two thousand lug torque",
                 "nineteen ninety eight lug torque", "two thousand and twenty two lug torque"):
        unclear(text, "vehicle")
    for text in ("2021 SimMotors Sim One lug nut torque", "lug nut torque on the cvt sim one", "twenty twenty one sim one lug torque",
                 "two thousand twenty one lug torque", "two thousand and twenty one lug torque", "the sim one's lug torque"):
        same(text, component="wheel_fastener", property="torque")
    for text in ("sim one touring lug nut torque", "sim one plus lug nut torque", "lug torque sim one hot"):
        unclear(text, "word")  # perhaps another variant: named, and nothing offered


def test_an_amount_in_the_question_is_not_part_of_it():
    for text in ("is it eighty or a hundred foot pounds on the lugs", "80 ft lbs on the lugs?", "lugs, twenty five newton meters"):
        same(text, component="wheel_fastener", property="torque")
    unclear("lug nut five torque", "word", "five")


def test_what_is_not_asked():
    for text in ("not the front", "instead of the front the rear lug torque", "lug nut torque, not the drain plug",
                 "i don't need the front"):
        unclear(text, "not", topic=LUGS)
    same("no, the rear", LUGS, component="wheel_fastener", property="torque", axle="rear")
    for text in ("not sure about the lug nut torque", "i don't know the lug nut torque", "can't remember the lug nut torque"):
        same(text, component="wheel_fastener", property="torque")
    same("don't want to mess it up, so what is the lug nut torque", component="wheel_fastener", property="torque")
    same("not touching the filter, how much oil", component="engine_oil", property="fluid_capacity", operation="oil_only")


# --- Follow-ups ------------------------------------------------------------------------------------------------------

def test_follow_ups():
    same("and the rear", LUGS, component="wheel_fastener", property="torque", axle="rear")
    same("what about the left side", LUGS, component="wheel_fastener", property="torque", axle="front", side="left")
    same("and without the filter", OIL, component="engine_oil", property="fluid_capacity", operation="oil_only")
    same("and the drain plug", LUGS, component="oil_drain_plug", property="torque")  # another part: no position of the last one
    same("how do i do it", LUGS, kind="procedure", component="wheel_fastener", axle="front")
    same("and the torque", Question("procedure", "oil_filter", operation="installation"), component="oil_filter", property="torque",
         operation="installation")
    for text in ("and the rear", "what about the left side"):  # the caller dropped the topic: another call or vehicle
        unclear(text, "missing", "component")


def test_what_a_follow_up_keeps_and_what_it_does_not():
    same("the left lug nuts", LUGS, component="wheel_fastener", property="torque", axle="front", side="left")
    same("the oil, how much", component="engine_oil", property="fluid_capacity")
    height = Question("specification", "suspension_height", "tolerance", axle="rear")
    same("and the height", height, component="suspension_height", property="dimension", axle="rear")
    plug = Question("specification", "oil_drain_plug", "torque")
    for text, topic in (("and the wheel", plug), ("what about the height", LUGS), ("and the engine", LUGS),
                        ("what torque for the wheels at the inspection", None)):
        unclear(text, "missing", "component", topic)


def test_another_part_takes_only_a_property_that_it_has():
    """"Ride height up front" after a procedure is the height, not a procedure, and the oil has no torque."""
    steps = Question("procedure", "wheel_fastener", operation="installation")
    for topic in (steps, OIL, LUGS):
        same("ride height up front", topic, component="suspension_height", property="dimension", axle="front")
    tolerance = Question("specification", "wheel_fastener", "tolerance")
    same("and the ride height", tolerance, component="suspension_height", property="tolerance")
    unclear("and the engine oil", "missing", "property", LUGS)
    unclear("and the drain plug", "missing", "property", OIL)
    same("and the drain plug", steps, kind="procedure", component="oil_drain_plug")
    same("and the engine oil", steps, kind="procedure", component="engine_oil")
    height = Question("specification", "suspension_height", "dimension", axle="rear")
    same("and the lug nuts", height, component="wheel_fastener", property="dimension")
    same("and the lug nuts", Question("specification", "suspension_height", "tolerance"), component="wheel_fastener",
         property="tolerance")


def test_a_follow_up_says_something_new():
    unclear("when do i change the oil", "missing", "property", OIL)
    unclear("and the flange", "word", "flange", LUGS)
    unclear("and the flange torque", "word", "flange", LUGS)  # no offer either: its part would be that of the last question


# --- Offers ----------------------------------------------------------------------------------------------------------

def test_an_offer_is_made_and_never_answered():
    lugs = Question("specification", "wheel_fastener", "torque")
    unclear("the froobly thing, lug nut torque", "word", "froobly", offer=lugs)
    unclear("whel nut torque", "word", "whel")  # too short to be a slip
    unclear("lug nut torqeu", "word", "torqeu", offer=lugs)
    unclear("caliper and lug nut torque", "not_covered", "caliper")
    proposal = {"component": "wheel_fastener", "property": "torque"}
    found = understand("the gizmo torque", CAR, None, proposal)
    assert found == Unclear("word", "gizmo", lugs)
    for change in ({"component": "caliper"}, {"property": "colour"}, {"operation": "painting"}, {"component": None}):
        assert understand("the gizmo torque", CAR, None, {**proposal, **change}).offer is None
    for text in ("caliper torque", "honda lug nut torque", "front and rear lug nut torque"):
        assert understand(text, CAR, None, proposal).offer is None
    assert understand("drain plug torque", CAR, None, proposal).component == "oil_drain_plug"  # what was said, not proposed


def test_a_part_that_is_not_covered_in_a_story():
    """An offer needs both: the rest of the sentence and the voice model name the same question."""
    lugs, text = Question("specification", "wheel_fastener", "torque"), "the tire is on, what is the lug nut torque"
    for proposal, offer in (({"component": "wheel_fastener", "property": "torque"}, lugs), (None, None),
                            ({"component": "oil_drain_plug", "property": "torque"}, None),
                            ({"component": "wheel_fastener", "property": "dimension"}, None)):
        assert understand(text, CAR, None, proposal) == Unclear("not_covered", "tire", offer)


def test_two_things_at_once():
    unclear("what's the ride height and the tolerance on it", "several", "property")
    same("ride height tolerance", component="suspension_height", property="tolerance")
    same("and the tolerance", LUGS, component="wheel_fastener", property="tolerance", axle="front")
    unclear("the oil is out, what is the drain plug torque", "several", "component",
            offer=Question("specification", "oil_drain_plug", "torque"))
    unclear("how much oil and the drain plug torque", "several")


def test_no_offer_when_it_would_be_a_guess(monkeypatch):
    unclear("what do we got for torque on the filter, the oil one", "word", "filter")  # half of a listed name
    unclear("lug nut torque for the m 8", "word", "m")
    unclear("lug nut torque 42", "word", "42")
    unclear("the froobly caliper, lug nut torque", "not_covered", "caliper")  # the part is named, not the other word
    unclear("the oil and the drain plug dimension", "several", "component")
    monkeypatch.setattr(q, "_near", lambda word: {"front", "rear"})
    unclear("frear, lug nut torque", "word", "frear")


def test_yes():
    for text in ("yes", "Yeah.", "that's right", "yes, please"):
        assert says_yes(text)
    for text in ("", "no", "yes but the rear", "yes lug nuts", "not yes"):
        assert not says_yes(text)


def test_every_question_can_be_spoken():
    assert LUGS.spoken() == "the front wheel fastener torque"
    assert Question("procedure", "oil_filter", operation="installation").spoken() == "the oil filter procedure for installation"
    for component in COMPONENTS:
        for name in PROPERTIES:
            for operation in (None, *OPERATIONS):
                assert COMPONENTS[component] in Question("specification", component, name, operation).spoken()


def test_attributes_have_their_own_terms():
    assert q.attribute_code("transmission", "6-speed manual") == "6mt" and q.attribute_code("drivetrain", "AWD") == "awd"
    assert q.attribute_code("trim", "CVT") is None and q.attribute_code("transmission", "Lineartronic") is None
    assert [f.name for f in fields(Question)][4:] == list(q.POSITIONS)
