# ci-shard: db-2
"""M3 MOTOR proof of concept on real PostgreSQL 16: a draft of ``brain.motor`` loads pending through the existing loader
when it names the fictional make, and the existing synthetic rules refuse a real-looking make, keeping nothing. The
adapter adds no make rule of its own. Every response is a synthetic file of ``tests/fixtures/motor-synthetic``."""
from __future__ import annotations

import json
import uuid

from brain.entries import build
from brain.motor import to_draft
from brain.sources import Vehicle
from tests.test_b1_migrations import admin_url, scratch_database  # noqa: F401
from tests.test_b4_migration import admin
from tests.test_b7b2_ingest_load import database  # noqa: F401 - the migrated database with a synthetic workspace
from tests.test_b7b_loader import command
from tests.test_m3_motor import RIGHTS, SPECIFICATIONS, VEHICLE, good_record, one


def entry_file(tmp_path, response: bytes, vehicle: Vehicle, scope: str):
    mapped = to_draft(response, vehicle, RIGHTS, content_version="sim-content-1")
    entry = build(mapped.draft, mapped.data, uuid.UUID(scope))
    path = tmp_path / "entry.json"
    path.write_text(entry.model_dump_json(by_alias=True, exclude_none=True), encoding="utf-8")
    return entry, path


def rows(database, entry) -> list:  # noqa: F811
    return admin(database, f"SELECT count(*) FROM carvis.evidence_records WHERE revision_id = '{entry.revision.id}'")


def test_the_fictional_make_loads_pending(database, tmp_path):  # noqa: F811
    entry, path = entry_file(tmp_path, SPECIFICATIONS.read_bytes(), VEHICLE, database.scope)
    result = command(database.loader, "load", path)
    assert result.returncode == 0, result.stderr
    assert rows(database, entry) == [(len(entry.records),)]
    assert admin(database, "SELECT count(*) FROM carvis.brain_decisions d JOIN carvis.evidence_records r ON r.id = "
                           f"d.record_id WHERE r.revision_id = '{entry.revision.id}'") == [(0,)]


def test_a_real_looking_make_is_refused_by_the_existing_synthetic_rules(database, tmp_path):  # noqa: F811
    record = good_record()
    record["BaseVehicle"] = {"BaseVehicleID": 990009, "Year": 2021, "MakeName": "Toyota", "ModelName": "Corolla"}
    entry, path = entry_file(tmp_path, json.dumps(one(record)).encode(),
                             Vehicle(make="toyota", model="corolla", year_from=2021, year_to=2021), database.scope)
    result = command(database.loader, "load", path)
    assert result.returncode == 1
    assert result.stderr.startswith("refused: evidence_records ") and (
        "evidence_records_vocabulary" in result.stderr or "evidence_records_synthetic_make" in result.stderr), result.stderr
    assert "Toyota" not in result.stderr + result.stdout and "toyota" not in result.stderr + result.stdout
    assert rows(database, entry) == [(0,)]
    assert admin(database, f"SELECT count(*) FROM carvis.source_documents WHERE id = '{entry.document.id}'") == [(0,)]
