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
    ("+24 mm -12 mm (+0.94 in -0.47 in)", None, {"form": "tolerance", "lower": "-12", "upper": "+24", "unit": "mm"}),
    ("120", "Torque (N·m)", {"form": "value", "value": "120", "unit": "N·m"}),
])
def test_each_form_that_the_parser_reads(raw, header, quantity):
    value = document("specification", raw_value=raw, quantity=quantity)
    value["source"]["excerpt"] = f"Wheel nut | {raw}"
    if header:
        value["source"]["header"] = header
    assert parse(text(value)).body.quantity.model_dump() == quantity


@pytest.mark.parametrize("raw,quantity", [
    ("120 N·m", {"form": "value", "value": "121", "unit": "N·m"}),
    ("120 N·m", {"form": "value", "value": "120", "unit": "ft-lb"}),
    ("120", {"form": "value", "value": "120", "unit": "N·m"}),  # no unit anywhere in the source
    ("10-12 mm", {"form": "value", "value": "10", "unit": "mm"}),
    ("10-12 mm", {"form": "tolerance", "lower": "10", "upper": "12", "unit": "mm"}),
    ("12-10 mm", {"form": "range", "min": "12", "max": "10", "unit": "mm"}),
    ("max. 12 mm", {"form": "limit", "bound": "max", "value": "12", "unit": "mm"}),  # until B7b extends the parser
    ("20 N·m + 90 degrees", {"form": "sequence", "stages": [{"value": "20", "unit": "N·m"},
                                                          {"value": "90", "unit": "degree"}]}),
])
def test_a_quantity_that_does_not_read_back_is_refused(raw, quantity):
    value = document("specification", raw_value=raw, quantity=quantity)
    value["source"]["excerpt"] = f"Wheel nut | {raw}"
    refused(text(value))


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
