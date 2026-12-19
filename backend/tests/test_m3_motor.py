"""M3 MOTOR proof of concept (owner decision 15): ``brain.motor`` maps MOTOR-shaped Specification responses to draft entry
files and signs requests. No database (what needs one is in ``test_m3_motor_load.py``), no network, no MOTOR data: every
response here is an independently written synthetic file under ``tests/fixtures/motor-synthetic``."""
from __future__ import annotations

import ast
import copy
import json
import re
from decimal import Decimal
from pathlib import Path

import pytest

from brain import motor
from brain.contracts import parse
from brain.entries import Draft, Refused, Rights, build, check, new_id
from brain.motor import Refusal, signature, signed_query, to_draft
from brain.sources import Vehicle

BACKEND = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "motor-synthetic"
SPECIFICATIONS, FLUIDS = FIXTURES / "specifications.synthetic.json", FIXTURES / "fluids.synthetic.json"
VEHICLE = Vehicle(make="simmotors", model="sim_one", year_from=2020, year_to=2022)
RIGHTS = Rights(basis="synthetic", reference="Synthetic MOTOR-shaped fixture written for CARVIS", allow_store=True,
                allow_cloud_parse=False, allow_external_model=False, allow_excerpt=True)
VERSION = "sim-content-1"


def mapped(response: bytes | dict = SPECIFICATIONS, vehicle: Vehicle = VEHICLE):
    data = response.read_bytes() if isinstance(response, Path) else (
        response if isinstance(response, bytes) else json.dumps(response, ensure_ascii=False).encode())
    return to_draft(data, vehicle, RIGHTS, content_version=VERSION)


def body(path: Path = SPECIFICATIONS) -> dict:
    return json.loads(path.read_bytes())


def one(record: dict) -> dict:
    return {"Body": [record]}


def first_record() -> dict:
    """Three items: two map, one has an unknown unit."""
    return copy.deepcopy(body()["Body"][0])


def good_record() -> dict:
    record = first_record()
    record["Items"] = record["Items"][:1]
    return record


def reasons(result) -> dict[str, str]:
    return {refusal.locator: refusal.reason for refusal in result.refused}


# --- What maps ---------------------------------------------------------------------------------------------------------

def test_active_items_become_a_draft_that_the_existing_build_and_check_accept():
    result = mapped()
    assert isinstance(result.draft, Draft) and result.draft == Draft.model_validate_json(result.data)
    entry = build(result.draft, result.data, new_id())
    check(entry)
    evidence = {fragment.locator: parse(record.content) for fragment, record in zip(entry.fragments, entry.records)}
    assert set(evidence) == {"900001/1", "900001/2", "900002/4"}
    front = evidence["900001/1"]
    assert front.subject.model_dump(exclude_none=True) == {
        "component": "wheel_fastener", "operation": "installation", "property": "torque", "axle": "front"}
    assert front.applicability.model_dump(exclude_none=True) == {
        "make": "simmotors", "model": "sim_one", "year_from": 2021, "year_to": 2021}
    assert front.body.raw_value == "143" and front.body.quantity.model_dump() == {"form": "value", "value": "143",
                                                                                  "unit": "N·m"}
    assert evidence["900001/2"].body.quantity.unit == "ft-lb"
    plug = evidence["900002/4"]
    assert plug.body.quantity.model_dump() == {"form": "range", "min": "31.5", "max": "34", "unit": "N·m"}
    assert plug.body.notes == ("Fit a new sealing washer.",)
    assert all(e.source.page == 1 and e.unresolved == () for e in evidence.values())
    assert {fragment.page for fragment in entry.fragments} == {1}
    assert entry.document.doc_type == "specification_table" and entry.rights == RIGHTS
    assert entry.revision.label == VERSION and entry.revision.page_count == 1
    # the response's own digest is recorded; the revision is the draft's bytes (a structured source)
    assert motor.response_sha256(SPECIFICATIONS.read_bytes()) in entry.document.provenance


def test_the_same_response_gives_the_same_draft():
    assert mapped().data == mapped().data


def test_source_precision_is_kept():
    record = good_record()
    record["Items"] = [dict(record["Items"][0], Value=None, MinValue=Decimal("30.50"), MaxValue=Decimal("34.0"))]
    data = json.dumps(one(record), default=str).replace('"30.50"', "30.50").replace('"34.0"', "34.0").encode()
    quantity = Draft.model_validate_json(mapped(data).data).records[0].body["quantity"]
    assert (quantity["min"], quantity["max"]) == ("30.50", "34.0")


# --- What is refused and reported ----------------------------------------------------------------------------------------

def test_every_refusal_of_the_fixture_is_reported_by_its_locator():
    assert reasons(mapped()) == {
        "900001/3": motor.UNKNOWN_UNIT,
        "900003/5": motor.INACTIVE,
        "900004/6": motor.QUALIFIER,
        "900005/7": motor.ATTRIBUTE_UNTRANSLATED,
        "900006/8": motor.ATTRIBUTE_INEXPRESSIBLE,
        "900007/9": motor.OTHER_VEHICLE,
        "900008/10": motor.SUBJECT,
    }


def test_fluid_grade_viscosity_and_capacity_are_refused():
    result = mapped(FLUIDS)
    assert result.draft is None and result.data is None
    assert reasons(result) == {"900101/Grade": motor.FLUID_GRADE, "900101/Viscosity": motor.FLUID_GRADE,
                               "900101/Capacity": motor.FLUID_CAPACITY}


def _item(**fields) -> dict:
    record = good_record()
    record["Items"] = [dict(record["Items"][0], **fields)]
    return one(record)


def _record(**fields) -> dict:
    return one(dict(good_record(), **fields))


@pytest.mark.parametrize("response, reason", [
    # units the contract cannot express, as MOTOR's free text may write them
    (_item(UnitOfMeasure="psi"), motor.UNKNOWN_UNIT),
    (_item(UnitOfMeasure="°C"), motor.UNKNOWN_UNIT),
    (_item(UnitOfMeasure="qt"), motor.UNKNOWN_UNIT),
    (_item(UnitOfMeasure="ohms"), motor.UNKNOWN_UNIT),
    (_item(UnitOfMeasure=""), motor.UNKNOWN_UNIT),
    (_item(UnitOfMeasure=None), motor.UNKNOWN_UNIT),
    (_item(UnitOfMeasure="N·m (per side)"), motor.UNKNOWN_UNIT),
    # inactive, and a flag that is not exactly true
    (_record(IsActive=False), motor.INACTIVE),
    (_record(IsActive="true"), motor.MALFORMED),
    (_record(IsActive=None), motor.MALFORMED),
    # qualifiers in any form
    (_record(Qualifiers="Simulated heavy duty"), motor.QUALIFIER),
    (_record(Qualifiers=["Simulated heavy duty"]), motor.QUALIFIER),
    (_record(Qualifiers=[{"Text": "Simulated"}]), motor.QUALIFIER),
    (_record(Qualifiers=7), motor.MALFORMED),
    # attributes: translatable ones without a reviewed table, others never
    *((_record(AttributeMappings=[{"AttributeType": code, "AttributeID": 990301}]), motor.ATTRIBUTE_UNTRANSLATED)
      for code in ("SM", "EN", "TR", "DT", "CO")),
    *((_record(AttributeMappings=[{"AttributeType": code, "AttributeID": 990302}]), motor.ATTRIBUTE_INEXPRESSIBLE)
      for code in ("BS", "BR", "WB", "ZZ")),
    (_record(AttributeMappings=[{"AttributeType": "EN", "AttributeID": 990304},
                                {"AttributeType": "WB", "AttributeID": 990305}]), motor.ATTRIBUTE_INEXPRESSIBLE),
    (_record(AttributeMappings=[{"AttributeType": "EN", "AttributeID": 990306},
                                {"AttributeType": "TR", "AttributeID": 990307}]), motor.ATTRIBUTE_UNTRANSLATED),
    (_record(AttributeMappings=[{"AttributeID": 990303}]), motor.MALFORMED),
    (_record(AttributeMappings={"AttributeType": "EN"}), motor.MALFORMED),
    # another vehicle, never a fallback
    (_record(BaseVehicle={"BaseVehicleID": 990001, "Year": 2019, "MakeName": "SimMotors", "ModelName": "Sim One"}),
     motor.OTHER_VEHICLE),
    (_record(BaseVehicle={"BaseVehicleID": 990001, "Year": 2021, "MakeName": "SimMotorz", "ModelName": "Sim One"}),
     motor.OTHER_VEHICLE),
    (_record(BaseVehicle={"BaseVehicleID": 990001, "Year": "2021", "MakeName": "SimMotors", "ModelName": "Sim One"}),
     motor.MALFORMED),
    (_record(BaseVehicle=None), motor.MALFORMED),
    # a subject that does not resolve whole
    (_record(Taxonomy={"Name": "Wheel nut torque"}), motor.SUBJECT),  # no operation
    (_record(Taxonomy={"Name": "Simulated gizmo installation torque"}), motor.SUBJECT),
    (_record(Position="Sideways"), motor.SUBJECT),
    (_record(Position="Rear", Taxonomy={"Name": "Front wheel nut installation torque"}), motor.SUBJECT),
    (_record(Taxonomy="Wheel nut installation torque"), motor.MALFORMED),
    # values the adapter does not map
    (_item(Value="143 N·m"), motor.VALUE_FORM),
    (_item(Value="1.4e2"), motor.VALUE_FORM),
    (_item(Value=True), motor.VALUE_FORM),
    (_item(Value=None), motor.VALUE_FORM),
    (_item(MinValue="130", MaxValue="150"), motor.VALUE_FORM),  # both a value and a range
    (_item(Value=None, MinValue="130"), motor.VALUE_FORM),  # one bound only
    (_item(Value=None, MaxValue="150"), motor.VALUE_FORM),
    # an explicit plus would turn a range into signed offsets from a nominal (a tolerance)
    (_item(Value=None, MinValue="-5", MaxValue="+5", UnitOfMeasure="degree"), motor.VALUE_FORM),
    (_item(Value="+5"), motor.VALUE_FORM),
    (_item(Notes=5), motor.MALFORMED),
    # text that cannot stand in one Markdown table cell
    (_record(Position="Front | Rear"), motor.TEXT),
    (_record(Taxonomy={"Name": "Wheel nut\ninstallation torque"}), motor.TEXT),
    (_item(Value=None, MinValue="1", MaxValue="2", UnitOfMeasure="N·m|ft-lb"), motor.UNKNOWN_UNIT),
])
def test_each_refusal(response, reason):
    result = mapped(response)
    assert result.draft is None
    assert [r.reason for r in result.refused] == [reason], result.refused


def test_the_contract_itself_refuses_what_the_adapter_lets_through():
    """The adapter never second-guesses ``carvis-evidence/1``: a reversed range or a limit word reaches the contract, which
    refuses it, and the reason names the contract's rule, never the value."""
    for response in (_item(Value=None, MinValue="150", MaxValue="130"),
                     _item(Value=None, MinValue="-130", MaxValue="-150", UnitOfMeasure="degree")):
        result = mapped(response)
        assert result.draft is None and len(result.refused) == 1
        assert result.refused[0].reason.startswith("contract: ")
        assert "150" not in result.refused[0].reason and "130" not in result.refused[0].reason


def test_a_refused_item_does_not_take_its_neighbours_with_it():
    record = first_record()
    result = mapped(one(record))
    assert [fragment.locator for fragment in result.draft.fragments] == ["900001/1", "900001/2"]
    assert reasons(result) == {"900001/3": motor.UNKNOWN_UNIT}


def test_a_locator_twice_is_refused_every_time():
    """Which of two answers for one locator is right is unknown, so neither enters the draft (review N-1)."""
    record = first_record()
    result = mapped({"Body": [record, record]})
    assert result.draft is None
    assert sorted((r.locator, r.reason) for r in result.refused) == sorted(
        [(f"900001/{n}", motor.DUPLICATE) for n in (1, 2, 3)] * 2)


def test_a_conflicting_duplicate_item_takes_out_the_first_too():
    record = good_record()
    record["Items"] = [record["Items"][0], dict(record["Items"][0], Value="99")]
    result = mapped(one(record))
    assert result.draft is None
    assert [(r.locator, r.reason) for r in result.refused] == [("900001/1", motor.DUPLICATE)] * 2


@pytest.mark.parametrize("record", [7, None, "record", [], {"ApplicationID": True, "Items": []},
                                    dict(good_record(), Items=[]), dict(good_record(), Items=None),
                                    dict(good_record(), ApplicationID="9 0"),
                                    dict(good_record(), Items=[{"SpecificationID": None, "Value": "1"}])])
def test_a_record_in_another_shape_is_refused(record):
    result = mapped(one(record))
    assert result.draft is None and [r.reason for r in result.refused] == [motor.MALFORMED]


@pytest.mark.parametrize("data", [b"", b"not json", b'{"Body": [], "Body": []}', b"[]", b'{"Header": {}}',
                                  b'{"Body": {}}', "﻿{}".encode(), b"\xff\xfe"])
def test_a_response_in_another_shape_is_refused_whole(data):
    with pytest.raises(Refused) as caught:
        mapped(data)
    assert "Body" not in str(caught.value) or "response" in str(caught.value)


def test_a_response_too_large_is_refused_before_it_is_read():
    with pytest.raises(Refused, match="larger"):
        mapped(b" " * (motor.MAX_RESPONSE_BYTES + 1))


def test_reasons_and_locators_never_repeat_content():
    result = mapped()
    text = json.dumps([[r.locator, r.reason] for r in result.refused])
    for word in ("Simulated", "alloy", "kPa", "Sim Two", "widget", "SIMGRADE", "151", "688"):
        assert word not in text


def test_only_a_synthetic_basis_exists_so_a_licensed_response_cannot_be_drafted():
    """Contract gap 1: ``Rights.basis`` is ``synthetic`` only. A licensed basis is a reviewed widening, not done here."""
    with pytest.raises(Exception):
        Rights.model_validate({**RIGHTS.model_dump(), "basis": "licensed"})


def test_a_real_looking_make_still_drafts_here_and_is_left_to_the_loader():
    """``to_draft`` adds no make rule of its own: the database's synthetic rules refuse it (``test_m3_motor_load.py``)."""
    record = good_record()
    record["BaseVehicle"] = {"BaseVehicleID": 990009, "Year": 2021, "MakeName": "Toyota", "ModelName": "Corolla"}
    result = mapped(one(record), Vehicle(make="toyota", model="corolla", year_from=2021, year_to=2021))
    entry = build(result.draft, result.data, new_id())
    assert {parse(r.content).applicability.make for r in entry.records} == {"toyota"}


# --- The request signer --------------------------------------------------------------------------------------------------

PUBLIC, PRIVATE = "sim-public-key-not-real", "sim-private-key-not-real"  # invented; never a published key


def test_the_signature_is_hmac_sha256_of_the_four_lines_in_base64():
    # printf 'sim-public-key-not-real\nGET\n1798761600\n/v1/Simulated/Path' \
    #   | openssl dgst -sha256 -hmac 'sim-private-key-not-real' -binary | base64
    assert signature(PUBLIC, PRIVATE, "GET", 1798761600, "/v1/Simulated/Path") == \
        "njU1uG+HPNzRcyFAiRoUWxaVF9M2R0F6I0qKdEF+FBk="


def test_the_signed_query_names_the_scheme_key_signature_and_time():
    query = signed_query(PUBLIC, PRIVATE, "GET", 1798761600, "/v1/Simulated/Path")
    assert query == {"Scheme": "Shared", "ApiKey": PUBLIC, "Sig": "njU1uG+HPNzRcyFAiRoUWxaVF9M2R0F6I0qKdEF+FBk=",
                     "XDate": "1798761600"}
    assert PRIVATE not in json.dumps(query)


def test_each_input_changes_the_signature():
    base = (PUBLIC, PRIVATE, "GET", 1798761600, "/v1/Simulated/Path")
    variants = [("sim-public-key-other", *base[1:]), (PUBLIC, "sim-private-other", *base[2:]),
                (*base[:2], "POST", *base[3:]), (*base[:3], 1798761601, base[4]), (*base[:4], "/v1/Simulated/path")]
    signatures = {signature(*base), *(signature(*variant) for variant in variants)}
    assert len(signatures) == 6


@pytest.mark.parametrize("arguments", [
    ("", PRIVATE, "GET", 1, "/v1/x"), (PUBLIC, "", "GET", 1, "/v1/x"), (PUBLIC + "\n", PRIVATE, "GET", 1, "/v1/x"),
    (PUBLIC, PRIVATE + "\n", "GET", 1, "/v1/x"), (PUBLIC, PRIVATE, "get", 1, "/v1/x"), (PUBLIC, PRIVATE, "G\nET", 1, "/v1/x"),
    (PUBLIC, PRIVATE, "GET", -1, "/v1/x"), (PUBLIC, PRIVATE, "GET", True, "/v1/x"), (PUBLIC, PRIVATE, "GET", 1.0, "/v1/x"),
    (PUBLIC, PRIVATE, "GET", "1", "/v1/x"), (PUBLIC, PRIVATE, "GET", 1, "v1/x"), (PUBLIC, PRIVATE, "GET", 1, "/v1/x\n"),
    (PUBLIC, PRIVATE, "GET", 1, "/v1/ x"), (PUBLIC, PRIVATE, "GET", 1, "https://example.invalid/v1/x"),
    (PUBLIC, PRIVATE, "GET", 1, "//example.invalid/v1/x"), (PUBLIC, PRIVATE, "GET", 1, ""),
])
def test_the_signer_refuses_inputs_it_cannot_sign_unambiguously(arguments):
    with pytest.raises(ValueError) as caught:
        signature(*arguments)
    assert PRIVATE not in str(caught.value) and PUBLIC not in str(caught.value)


# --- Boundaries ----------------------------------------------------------------------------------------------------------

def test_nothing_outside_the_tests_imports_the_adapter():
    """Nothing is wired into a runtime path: only tests and the owner-gated sandbox script (``ops/motor_sandbox.py``, which
    nothing imports) use ``brain.motor``."""
    users = []
    for path in BACKEND.rglob("*.py"):
        if "tests" in path.relative_to(BACKEND).parts or ".venv" in path.parts or path.name == "motor.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, (ast.Import, ast.ImportFrom)) else []
            module = getattr(node, "module", None) or ""
            if "brain.motor" in (module, *names) or (module == "brain" and "motor" in names):
                users.append(str(path))
    assert users == [str(BACKEND / "ops" / "motor_sandbox.py")]
    for path in BACKEND.rglob("*.py"):
        if "tests" not in path.relative_to(BACKEND).parts and ".venv" not in path.parts:
            imports = [node for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                       if isinstance(node, (ast.Import, ast.ImportFrom))]
            assert not any("motor_sandbox" in (getattr(node, "module", None) or "")
                           or any("motor_sandbox" in alias.name for alias in node.names) for node in imports), path


def test_the_adapter_has_no_network_path_and_no_url():
    source = (BACKEND / "brain" / "motor.py").read_text(encoding="utf-8")
    imported = {alias.name.split(".")[0] for node in ast.walk(ast.parse(source))
                for alias in getattr(node, "names", []) if isinstance(node, (ast.Import, ast.ImportFrom))}
    imported |= {(node.module or "").split(".")[0] for node in ast.walk(ast.parse(source))
                 if isinstance(node, ast.ImportFrom)}
    assert not imported & {"socket", "urllib", "http", "httpx", "requests", "aiohttp", "ssl", "subprocess", "os"}
    assert not re.search(r"https?://|api\.motor|motor\.com", source, re.I)
    assert "__main__" not in source


def test_the_fixtures_are_synthetic_and_name_only_the_fictional_make():
    assert "synthetic" in (FIXTURES / "README.md").read_text(encoding="utf-8").lower()
    for path in FIXTURES.glob("*.json"):
        assert ".synthetic." in path.name
        for record in json.loads(path.read_bytes())["Body"]:
            assert record["BaseVehicle"]["MakeName"] == "SimMotors"
            assert int(record["ApplicationID"]) >= 900000


def test_refusal_is_a_plain_value():
    assert Refusal("1/2", motor.INACTIVE) == Refusal("1/2", motor.INACTIVE)
