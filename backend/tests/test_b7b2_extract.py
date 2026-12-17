"""M2 B7b-2: typed pending extraction into the draft files that B7b-1 loads. No database and no network; what needs the
database is in ``test_b7b2_ingest_load.py``. Every source here is invented."""
from __future__ import annotations

import json

import pytest

from brain import entries
from brain.entries import Draft, Refused, build, new_id
from brain.extract import _drop, dumps, extract
from brain.sources import LlamaParseAdapter, Transcript, parse, register
from tests.test_b7b2_sources import DOCUMENT, ORIGINAL, VEHICLE, VERSION, Recorded, no_network, rights  # noqa: F401


def recorded():
    registration = register(ORIGINAL, "application/pdf", DOCUMENT, rights(True), VEHICLE)
    return registration, parse(registration, ORIGINAL, LlamaParseAdapter(VERSION, lambda: Recorded()))


def of(*pages: str):
    """A transcript of these pages (numbered from 1) and its extraction."""
    text = "".join(f"<!-- page {n} -->\n{page}\n" for n, page in enumerate(pages, 1)).encode()
    registration = register(text, "text/markdown", DOCUMENT, rights(False), VEHICLE)
    return extract(registration, parse(registration, text, Transcript()), "1")


def records(result) -> dict:
    return {record["name"]: record for record in result.draft["records"]}


def test_the_recorded_manual_becomes_typed_pending_records():
    result = extract(*recorded(), "1")
    found = records(result)
    assert {name: record["kind"] for name, record in found.items()} == {
        "p12-b1-r1-c2": "specification", "p12-b1-r1-c3": "specification", "p12-b2-warning": "warning",
        "p12-b3-step1": "procedure_step", "p12-b3-step2": "procedure_step", "p12-b3-step3": "procedure_step",
        "p12-b3-procedure": "procedure", "p13-b1-r1-c2": "specification", "p13-b2-r1-c2": "specification"}
    front = found["p12-b1-r1-c2"]
    assert front["subject"] == {"component": "wheel_fastener", "operation": "installation", "property": "torque",
                                "axle": "front"}
    assert front["body"] == {"raw_value": "143", "quantity": {"form": "value", "value": "143", "unit": "N·m"}}
    assert front["source"]["excerpt"] == "| Wheel nut | 143 | 151 |" and front["source"]["row"] == 1
    assert found["p12-b1-r1-c3"]["subject"]["axle"] == "rear"
    # the parser extensions: a sequence and a limit, read back exactly
    assert found["p13-b1-r1-c2"]["body"]["quantity"] == {
        "form": "sequence", "stages": [{"value": "20", "unit": "N·m"}, {"value": "90", "unit": "degree"}]}
    height = found["p13-b2-r1-c2"]
    assert height["body"]["quantity"] == {"form": "limit", "bound": "max", "value": "760", "unit": "mm"}
    # the row is the Sim Sport's: the variant is unresolved, never guessed and never left out
    assert height["unresolved"] == ["trim"] and "trim" not in height["applicability"]
    assert height["applicability"] == VEHICLE and front["applicability"] == VEHICLE
    # CAR-043: a typed procedure with its ordered steps, its warning and its value
    procedure = found["p12-b3-procedure"]
    assert procedure["subject"] == {"component": "wheel_fastener", "operation": "installation", "axle": "front"}
    assert procedure["body"] == {"procedure_key": "front-wheel-nut-installation-p12", "title": "Front wheel nut installation",
                                 "step_count": 3}
    assert procedure["requires"] == [{"record": f"p12-b3-step{n}", "role": "step"} for n in (1, 2, 3)] + [
        {"record": "p12-b2-warning", "role": "warning"}]
    step = found["p12-b3-step3"]
    assert step["body"]["text"] == "Lower the car, then tighten the wheel nuts in a star pattern to {value:1} with a torque wrench."
    assert step["requires"] == [{"record": "p12-b1-r1-c2", "role": "value"}]
    assert {record["body"].get("procedure_key") for record in found.values() if record["kind"] == "procedure_step"} == {
        "front-wheel-nut-installation-p12"}
    # what was left out, by place and rule
    assert "page 12, block 1, row 2, column 2: a word that is not on the reviewed list" in result.report  # "Wheel hub nut"
    assert "page 13, block 3: a figure is not extracted" in result.report
    assert "page 12, block 3: tools and prerequisites are not extracted; the reviewer adds them" in result.report
    assert not any(word in line for line in result.report for word in ("Wheel", "143", "Sim", "hub"))


def test_the_draft_is_what_the_loader_builds_and_holds_no_state():
    result = extract(*recorded(), "1")
    data = dumps(result.draft)
    entry = build(Draft.model_validate_json(data), data, new_id())
    entries.check(entry)
    assert entry.revision.sha256 == register(ORIGINAL, "application/pdf", DOCUMENT, rights(True), VEHICLE).sha256
    assert entry.revision.media_type == "application/pdf"
    assert {fragment.parser for fragment in entry.fragments} == {"llamaparse"}
    text = data.decode()
    for word in ("verified", "published", "decision", "state", "reviewer"):
        assert f'"{word}"' not in text  # nothing in a draft can decide; the loader writes pending rows only


def test_the_same_pages_give_the_same_draft():
    assert dumps(extract(*recorded(), "1").draft) == dumps(extract(*recorded(), "1").draft)


TABLE = """# Wheels

## Tightening torques for installation

| Fastener | Front axle torque (N·m) |
|---|---|
| {label} | 143 |
"""


@pytest.mark.parametrize("label", ["Wheel nut, snug", "Wheel hub nut", "Replacement wheel nut", "Wheel nut (first pass)"])
def test_a_row_label_off_the_list_leaves_the_value_out(label):
    with pytest.raises(Refused, match="nothing could be extracted"):
        of(TABLE.format(label=label))


@pytest.mark.parametrize("section", ["2.5L V6 engine", "Wheels for the turbo", "Tightening torques for removal"])
def test_a_heading_off_the_list_leaves_the_value_out(section):
    with pytest.raises(Refused):
        of(TABLE.format(label="Wheel nut").replace("# Wheels", f"# {section}"))


def test_texts_that_disagree_leave_the_value_out():
    with pytest.raises(Refused):
        of(TABLE.format(label="Wheel nut").replace("# Wheels", "# Rear wheels"))
    with pytest.raises(Refused):
        of(TABLE.format(label="Wheel nut").replace("Tightening torques for installation", "Oil drain plug torques for installation"))


def test_a_table_value_reads_in_the_contract_or_is_left_out():
    for cell in ("143 ± 5", "< 150 N·m", "about 143", "1,43"):
        with pytest.raises(Refused):
            of(TABLE.format(label="Wheel nut").replace("| 143 |", f"| {cell} |"))


PROCEDURE = """# Wheels

## Tightening torques for installation

| Fastener | Front axle torque (N·m) | Rear axle torque (N·m) |
|---|---|---|
| Wheel nut | 143 | 151 |

## Front wheel nut installation

WARNING: Support the car on stands before you remove a wheel.

{steps}
"""
STEPS = "1. Place the wheel on the hub.\n2. Tighten the wheel nuts to 143 N·m."


def procedures(result) -> list[str]:
    return [name for name, record in records(result).items() if record["kind"] in ("procedure", "procedure_step")]


def test_a_procedure_with_its_steps():
    result = of(PROCEDURE.format(steps=STEPS))
    assert procedures(result) == ["p1-b3-step1", "p1-b3-step2", "p1-b3-procedure"]


@pytest.mark.parametrize("steps,reason", [
    ("1. Place the wheel on the hub.\n3. Tighten the wheel nuts to 143 N·m.", "not numbered 1 to 2"),
    ("2. Place the wheel on the hub.\n3. Tighten the wheel nuts.", "not numbered 1 to 2"),
    ("1. Place the wheel on the hub.\n2. Tighten the wheel nuts to 150 N·m.", "no single specification"),
    ("1. Place the wheel on the hub.\n2. Tighten the wheel nuts to 143 N·m, then 151 N·m.", "more than one quantity"),
    ("1. Place the wheel on the hub.\n2. Tighten the wheel nuts to 143 N·m twice.", "a quantity that is not a value"),
    ("1. Place the wheel on the hub.\n2. Tighten the wheel nuts to 143 ft-lb.", "no single specification"),
])
def test_a_procedure_that_cannot_be_complete_is_left_out(steps, reason):
    result = of(PROCEDURE.format(steps=steps))
    assert procedures(result) == []
    assert any(reason in line for line in result.report)


def test_a_value_of_two_specifications_is_not_linked():
    page = PROCEDURE.format(steps=STEPS).replace(
        "| Fastener | Front axle torque (N·m) | Rear axle torque (N·m) |\n|---|---|---|\n| Wheel nut | 143 | 151 |",
        "| Fastener | Torque (N·m) |\n|---|---|\n| Wheel nut | 143 |\n| Lug nut | 143 |").replace(
        "## Front wheel nut installation", "## Wheel nut installation")
    assert len([r for r in records(of(page)).values() if r["kind"] == "specification"]) == 2
    result = of(page)
    assert procedures(result) == [] and any("no single specification" in line for line in result.report)


def test_a_procedure_cut_at_a_page_is_left_out():
    """Design review finding 4: steps 1-2 on one page and 3 on the next are never a complete procedure of two steps."""
    first = PROCEDURE.format(steps=STEPS)
    result = of(first, "3. Lower the car.\n\n## Other\n\nText.")
    assert procedures(result) == []
    assert "page 1, block 3: the steps may continue on the next page" in result.report
    assert "page 2, block 1: the steps may have begun on the page before" in result.report


def test_two_procedures_with_one_key_are_left_out():
    page = PROCEDURE.format(steps=STEPS) + "\n## Front wheel nut installation\n\n1. Check the nuts.\n"
    result = of(page)
    assert procedures(result) == [] and sum("same key" in line for line in result.report) == 2


def test_a_procedure_keeps_its_key_on_another_extraction_and_another_page():
    one = of(PROCEDURE.format(steps=STEPS))
    two = of("# Intro\n\nText.\n", PROCEDURE.format(steps=STEPS))
    key = lambda result: {r["body"]["procedure_key"] for r in records(result).values() if r["kind"] == "procedure"}  # noqa: E731
    assert key(one) == key(of(PROCEDURE.format(steps=STEPS))) == {"front-wheel-nut-installation-p1"}
    assert key(two) == {"front-wheel-nut-installation-p2"}


def test_a_heading_without_a_component_gives_no_procedure_or_warning():
    page = PROCEDURE.format(steps=STEPS).replace("## Front wheel nut installation", "## Installation")
    result = of(page)
    assert procedures(result) == [] and not [r for r in records(result).values() if r["kind"] == "warning"]


def test_pages_of_another_original_are_refused():
    registration, pages = recorded()
    other = register(ORIGINAL + b"x", "application/pdf", DOCUMENT, rights(True), VEHICLE)
    with pytest.raises(Refused, match="not of the registered original"):
        extract(other, pages, "1")


def test_leaving_a_record_out_takes_what_requires_it():
    draft = extract(*recorded(), "1").draft
    gone = _drop(draft, "p12-b1-r1-c2")
    assert set(gone) == {"p12-b1-r1-c2", "p12-b3-step3", "p12-b3-procedure"}
    assert "p12-b3-step1" in {r["name"] for r in draft["records"]}  # a step alone is inert: pending, required by nothing
    used = {f for r in draft["records"] for f in r["source"]["fragments"]}
    assert {f["name"] for f in draft["fragments"]} == used


def test_a_record_the_loader_refuses_is_left_out_and_reported(monkeypatch):
    real = entries.build

    def strict(draft, data, scope, earlier=None):
        if any(r.name == "p13-b1-r1-c2" for r in draft.records):
            raise Refused("record p13-b1-r1-c2: a rule of the loader")
        return real(draft, data, scope, earlier)
    monkeypatch.setattr(entries, "build", strict)
    result = extract(*recorded(), "1")
    assert "p13-b1-r1-c2" not in records(result)
    assert "record p13-b1-r1-c2: left out (a rule of the loader)" in result.report
    json.dumps(result.draft)


def test_a_step_value_of_another_position_is_not_linked():
    """The front procedure's 151 N·m is the rear's value: never linked, so the procedure is left out."""
    result = of(PROCEDURE.format(steps="1. Place the wheel on the hub.\n2. Tighten the wheel nuts to 151 N·m."))
    assert procedures(result) == [] and any("no single specification" in line for line in result.report)


def test_a_value_needs_its_operation():
    with pytest.raises(Refused):
        of(TABLE.format(label="Wheel nut").replace("Tightening torques for installation", "Tightening torques"))


# --- Code review findings (one Opus pass on b2ae162) ------------------------------------------------------------------

@pytest.mark.parametrize("first,second", [
    (PROCEDURE.format(steps=STEPS) + "\nSynthetic manual, page footer\n", "3. Lower the car.\n"),  # a footer
    (PROCEDURE.format(steps=STEPS), "Synthetic manual, running header\n\n3. Lower the car.\n"),  # a running header
    (PROCEDURE.format(steps=STEPS), "## Front wheel nut installation\n\n3. Lower the car.\n"),  # the heading repeated
    (PROCEDURE.format(steps=STEPS) + "\nSynthetic manual, page footer\n",
     "Running header\n\n3. Lower the car.\n\n## Other\n\n1. Something else.\n"),
])
def test_a_procedure_cut_at_a_page_is_left_out_whatever_stands_between(first, second):
    """Finding 1: a header or footer line between the two parts never makes the first part a complete procedure."""
    result = of(first, second)
    assert [n for n in procedures(result) if n.startswith("p1-")] == []
    assert any("the steps may continue on the next page" in line for line in result.report)


def test_a_new_procedure_on_the_next_page_does_not_cut_the_last_one():
    second = "## Rear wheel nut installation\n\n1. Place the wheel on the hub.\n"
    result = of(PROCEDURE.format(steps=STEPS) + "\nSynthetic manual, page footer\n", second)
    assert "p1-b3-procedure" in procedures(result)


@pytest.mark.parametrize("header,cells", [
    ("| Fastener | Axle | Torque (N·m) |", ("| Wheel nut | Front | 143 |", "| Wheel nut | Rear | 151 |")),
    ("| Fastener | Condition | Torque (N·m) |", ("| Wheel nut | new | 143 |", "| Wheel nut | reused | 151 |")),
    ("| Fastener | Torque (N·m) | Note |", ("| Wheel nut | 143 | front |", "| Wheel nut | 151 | rear |")),
])
def test_a_row_that_another_column_qualifies_is_left_out(header, cells):
    """Finding 2: what another column says about the row (a position, a condition, a note) is never dropped."""
    page = f"# Wheels\n\n## Tightening torques for installation\n\n{header}\n|---|---|---|\n" + "\n".join(cells) + "\n"
    with pytest.raises(Refused, match="nothing could be extracted"):
        of(page)


def test_variant_and_unit_columns_still_allow_the_row():
    page = ("# Wheels\n\n## Tightening torques for installation\n\n| Fastener | Trim | Torque | Unit |\n|---|---|---|---|\n"
            "| Wheel nut | Sim Sport | 143 | N·m |\n")
    (record,) = records(of(page)).values()
    assert record["unresolved"] == ["trim"] and record["body"]["quantity"]["unit"] == "N·m"


SPORT = "# Wheels\n\n## Tightening torques for installation\n\n| Fastener | Trim | Torque (N·m) |\n|---|---|---|\n" \
        "| Wheel nut | Sim Sport | 143 |\n"
GENERIC = PROCEDURE.format(steps=STEPS).replace(
    "| Fastener | Front axle torque (N·m) | Rear axle torque (N·m) |\n|---|---|---|\n| Wheel nut | 143 | 151 |",
    "| Fastener | Torque (N·m) |\n|---|---|\n| Wheel nut | 143 |").replace(
    "## Front wheel nut installation", "## Wheel nut installation")


@pytest.mark.parametrize("pages", [(GENERIC, SPORT), (SPORT, GENERIC)])
def test_a_step_value_is_linked_over_every_page_whatever_their_order(pages):
    """Finding 3: a specification on a later page counts as much as one on an earlier page."""
    result = of(*pages)
    assert procedures(result) == [] and any("no single specification" in line for line in result.report)


def test_a_list_before_the_next_pages_first_heading_continues_the_last_one():
    """Even numbered from 1 again: a list on the next page that no heading introduces may be the rest of the procedure."""
    result = of(PROCEDURE.format(steps=STEPS), "Running header\n\n1. Lower the car.\n")
    assert [n for n in procedures(result) if n.startswith("p1-")] == []


def test_a_heading_after_the_last_list_closes_it():
    first = PROCEDURE.format(steps=STEPS) + "\n## Notes\n\nText.\n"
    result = of(first, "Running header\n\n3. Something else.\n")
    assert "p1-b3-procedure" in procedures(result)
