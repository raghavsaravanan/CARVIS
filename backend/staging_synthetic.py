"""Invented, labeled records for the staging search store (M2 B10, staging plan gap 7; call 3 of the live test).

    QDRANT_URL=... QDRANT_API_KEY=... python -m staging_synthetic --collection carvis_specs_v2_staging

Writes the records of :data:`SYNTHETIC_TABLE`, an invented capacity table for an invented vehicle (2030 Carvis Testbed),
into the staging collection, marks them reviewed with a label that says they are invented, and then runs the same
acceptance check as an activation (``migrate_v2.validate_collection``): two answers, a vehicle that is not on file and
a value that is not on file. Prints the report.

Kept out of every other collection:

- the collection's name must start with ``carvis_specs_v2_staging``; never the legacy collection or one behind an alias;
- the collection may hold synthetic records only, so they are never mixed with reviewed evidence;
- every record carries ``parser_version`` :data:`SYNTHETIC_PARSER`, and ``migrate_v2.activate`` refuses a collection that
  holds one, so they can never be served through the active alias;
- the records belong to the staging shop :data:`SHOP` only.

The values are invented and appear in no manual. Nothing here decides what a real record may say.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from contextlib import closing

from qdrant_v2 import all_points, assert_staging, configure, open_client, upsert_records
from spec_extract import extract_records
from spec_schema import SpecRecord, Vehicle, evidence_errors

COLLECTION_PREFIX = "carvis_specs_v2_staging"
SHOP = "shop_staging_synthetic"  # CARVIS_DEFAULT_SHOP_ID of staging (staging plan, A7)
SYNTHETIC_PARSER = "carvis-synthetic-staging-1"
SOURCE_FILE = "carvis-synthetic-staging.md"
DOCUMENT_REF = "carvis-synthetic-staging"
REVIEWER = "synthetic staging fixture (invented values, not a source review)"
REVIEWED_AT = "2026-12-17T00:00:00Z"
VEHICLE = Vehicle(shop_id=SHOP, year="2030", make="carvis", model="testbed")
SYNTHETIC_TABLE = """## SPECIFICATIONS > SYNTHETIC CAPACITY (INVENTED VALUES, NOT FROM ANY MANUAL)
| Model | Item | Unit | Value |
| --- | --- | --- | --- |
| Engine oil | When replacing engine oil and oil filter | L (US qt, Imp qt) | 7.7 (8.1, 6.8) |
| Engine oil | When replacing engine oil only | L (US qt, Imp qt) | 7.3 (7.7, 6.4) |
"""
DOCUMENT_HASH = hashlib.sha256(SYNTHETIC_TABLE.encode()).hexdigest()


def is_synthetic(payload: dict) -> bool:
    return payload.get("parser_version") == SYNTHETIC_PARSER


def records() -> list[SpecRecord]:
    """The invented table's records, each marked reviewed with the synthetic label."""
    extracted = extract_records([{"page": 1, "markdown": SYNTHETIC_TABLE, "table_row_offsets": {"1": 1}}], VEHICLE,
                                document_ref=DOCUMENT_REF, source_file=SOURCE_FILE, document_hash=DOCUMENT_HASH,
                                parser_version=SYNTHETIC_PARSER)
    out = []
    for record in extracted:
        if evidence_errors(record, require_review=False):
            raise ValueError("a synthetic record fails the evidence rules")
        record.verification_status = "verified"
        record.verified_by = REVIEWER
        record.verified_at = REVIEWED_AT
        record.verification_digest = record.evidence_digest()
        out.append(record)
    if len(out) != 2:
        raise ValueError("the synthetic table must give exactly two records")
    return out


def _expected(value: str, operation: str) -> dict:
    return {"component": "engine_oil", "operation": operation, "spec_type": "fluid_capacity", "unit": "L",
            "numeric_value": value, "source_document_hash": DOCUMENT_HASH, "source_file": SOURCE_FILE,
            "source_page": 1, "transmission": None}


def acceptance_suite() -> list[dict]:
    """Call 3's questions: a known value, the other known value, another car, and a value that is not on file."""
    vehicle = VEHICLE.model_dump()
    return [
        {"name": "oil and filter", "query": "engine oil capacity with filter", "vehicle": vehicle,
         "expected": _expected("7.7", "oil_and_filter")},
        {"name": "oil only", "query": "engine oil capacity without filter", "vehicle": vehicle,
         "expected": _expected("7.3", "oil_only")},
        {"name": "another car", "query": "engine oil capacity with filter", "vehicle": {**vehicle, "year": "2029"},
         "refusal": "unavailable"},
        {"name": "not on file", "query": "engine oil capacity at overhaul", "vehicle": vehicle, "refusal": "unavailable"},
    ]


def assert_synthetic_collection(client, collection: str) -> None:
    if not collection.startswith(COLLECTION_PREFIX):
        raise ValueError(f"Synthetic records go only into a collection named {COLLECTION_PREFIX}…")
    assert_staging(client, collection)
    if client.collection_exists(collection) and not all(is_synthetic(p.payload or {})
                                                        for p in all_points(client, collection)):
        raise ValueError("The collection holds records that are not synthetic; nothing was written")


def load(client, embedder, collection: str, *, require_indexes: bool = True) -> dict:
    """Write the records (idempotent: point IDs are deterministic) and return the acceptance report. Only a test's
    in-memory Qdrant, which keeps no payload index, passes ``require_indexes=False``."""
    from migrate_v2 import validate_collection

    assert_synthetic_collection(client, collection)
    configure(client, collection)
    upsert_records(client, embedder, records(), collection)
    return validate_collection(client, embedder, collection, acceptance_suite(), require_indexes=require_indexes)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--collection", required=True)
    args = parser.parse_args()
    from fastembed import TextEmbedding

    from spec_schema import EMBEDDING_MODEL

    with closing(open_client()) as client:
        report = load(client, TextEmbedding(model_name=EMBEDDING_MODEL), args.collection)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
