"""Suspension (ride) height: nominal by axle and wheel size, tolerance as its own record.

SYNTHETIC: an invented car of the reserved make `simmotors` and an invented document.
Front 612/655 mm, Rear -71/-6 mm, tolerance +36/-17 mm, on wheel sizes 41 and 43 inch.
"""
from __future__ import annotations

import pytest
from qdrant_client import QdrantClient

from qdrant_v2 import configure, upsert_records
from spec_extract import extract_records
from spec_retrieval import SpecificationRefusal, format_records, lookup, normalize_request, ungrounded_numbers
from spec_schema import SpecRecord, Vehicle, evidence_errors, parse_quantity

COLLECTION = "carvis_specs_v2_ride"
VEHICLE = Vehicle(shop_id="shop_demo", year="2020", make="simmotors", model="qzx")
BASE = "FRONT SUSPENSION > Simulated Wheel Alignment > INSPECTION > 8. SUSPENSION HEIGHT"
PAGE = {"page": 57, "markdown": (
    "Note: Simulated data (invented for tests), park the model car on the blue mat, and remove the toy roof box.\n\n"
    f"## {BASE} > Suspension height specification mm (in)\n\n"
    "| Model | Front | Rear | Unit |\n| --- | --- | --- | --- |\n"
    "| 41-inch model | 612 (24.09) | -71 (-2.80) | mm (in) |\n"
    "| 43-inch model | 655 (25.79) | -6 (-0.24) | mm (in) |\n\n"
    f"## {BASE} > Suspension height tolerance\n\n"
    "| Item | Value | Unit |\n| --- | --- | --- |\n"
    "| Suspension height tolerance | +36 mm -17 mm (+1.42 in -0.67 in) | mm (in) |\n")}


class Embeddings:
    def embed(self, texts):
        for _ in texts:
            yield [1.0] + [0.0] * 383


def records() -> list[SpecRecord]:
    out = extract_records([PAGE], VEHICLE, document_ref="sim-suspension", source_file="SIM-CHASSIS-SHEET.pdf",
                          document_hash="b" * 64, parser_version="test-source-transcription")
    specs = [r for r in out if r.record_kind == "specification"]
    for record in specs:
        assert not evidence_errors(record, require_review=False)
        record.verification_status = "verified"
        record.verified_by = "test-fixture-review"
        record.verified_at = "2026-11-08T00:00:00Z"
        record.verification_digest = record.evidence_digest()
    return specs


@pytest.fixture
def db():
    client = QdrantClient(":memory:")
    try:
        configure(client, COLLECTION)
        upsert_records(client, Embeddings(), records(), COLLECTION)
        yield client
    finally:
        client.close()


def ask(db, query, **variants):
    vehicle = VEHICLE.model_copy(update=variants)
    return lookup(db, Embeddings(), COLLECTION, query, vehicle)


def test_tolerance_is_parsed_as_signed_offsets_not_a_range_of_magnitudes():
    assert parse_quantity("+36 mm -17 mm (+1.42 in -0.67 in)", "mm (in)") == {
        "value_min": "-17", "value_max": "+36", "unit": "mm"}


def test_negative_nominal_keeps_its_sign():
    assert parse_quantity("-71 (-2.80)", "mm (in)") == {"numeric_value": "-71", "unit": "mm"}


def test_tolerance_is_a_separate_record_from_every_nominal_height():
    specs = records()
    tolerance = [r for r in specs if r.spec_type == "tolerance"]
    nominal = [r for r in specs if r.spec_type == "dimension"]
    assert len(tolerance) == 1 and len(nominal) == 4
    assert tolerance[0].numeric_value is None
    assert all(r.value_min is None for r in nominal)
    assert {r.point_id() for r in tolerance}.isdisjoint(r.point_id() for r in nominal)


def test_tolerance_answer_speaks_both_signs_and_units(db):
    result = ask(db, "what is the ride height tolerance")
    assert [r.spec_type for r in result.records] == ["tolerance"]
    assert "plus 36 millimeters, minus 17 millimeters" in result.answer
    assert "plus 1.42 inches, minus 0.67 inches" in result.answer
    assert result.sources[0]["source_page"] == 57
    assert not ungrounded_numbers(result.answer, result.records)


def test_tolerance_applies_to_either_axle_and_needs_no_wheel_size(db):
    assert ask(db, "ride height tolerance at the rear").records[0].component == "suspension_height"
    assert ask(db, "front ride height tolerance").records[0].value_max == "+36"


def test_nominal_requires_an_axle():
    with pytest.raises(SpecificationRefusal) as refused:
        normalize_request("what is the ride height")
    assert refused.value.code == "clarification"


def test_nominal_requires_a_wheel_size(db):
    with pytest.raises(SpecificationRefusal) as refused:
        ask(db, "what is the rear ride height")
    assert refused.value.code == "clarification"
    assert "wheel size" in str(refused.value)


@pytest.mark.parametrize("query,wheel,value,spoken", [
    ("front ride height", "41-inch", "612", "612 millimeters (24.09 inches)"),
    ("rear ride height", "41-inch", "-71", "minus 71 millimeters (minus 2.80 inches)"),
    ("front ride height", "43-inch", "655", "655 millimeters (25.79 inches)"),
    ("rear ride height", "43-inch", "-6", "minus 6 millimeters (minus 0.24 inches)"),
])
def test_nominal_selects_axle_and_wheel_size(db, query, wheel, value, spoken):
    result = ask(db, query, wheel_size=wheel)
    assert [r.numeric_value for r in result.records] == [value]
    assert spoken in result.answer
    assert not ungrounded_numbers(result.answer, result.records)


def test_wheel_size_in_the_question_is_honored(db):
    assert ask(db, "rear ride height on the 43 inch model").records[0].numeric_value == "-6"


def test_question_contradicting_confirmed_wheel_size_is_refused(db):
    with pytest.raises(SpecificationRefusal) as refused:
        ask(db, "front ride height on the 43 inch model", wheel_size="41-inch")
    assert refused.value.code == "ambiguous"


def test_confirmed_transmission_does_not_hide_records_that_apply_to_all_transmissions(db):
    assert ask(db, "ride height tolerance", transmission="6mt").records[0].value_max == "+36"


def test_a_record_for_another_variant_stays_excluded(db):
    with pytest.raises(SpecificationRefusal):
        ask(db, "front ride height", wheel_size="47-inch")


def test_spoken_text_with_an_invented_number_is_detected():
    specs = [r for r in records() if r.spec_type == "tolerance"]
    assert ungrounded_numbers(format_records(specs) + " Torque it to 99.", specs) == ["99"]


def test_wheel_size_field_does_not_change_existing_review_signatures():
    record = SpecRecord(shop_id="s", year="2020", make="simmotors", model="qzx", document_ref="d",
                        source_excerpt="x", source_document_hash="a" * 64, parser_version="p", search_text="x")
    dumped = record.model_dump()
    assert dumped["wheel_size"] is None
    legacy = {k: v for k, v in dumped.items()
              if k not in ("wheel_size", "verification_status", "verified_by", "verified_at", "verification_digest")}
    from spec_schema import digest
    assert record.evidence_digest() == digest(legacy)
