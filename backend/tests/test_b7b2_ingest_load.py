# ci-shard: db-1
"""M2 B7b-2 on real PostgreSQL 16: an extracted draft loads through the B7b-1 loader, as ``carvis_loader``, and every record
it adds is ``pending`` (no decision about it exists) and inert. Loading it again changes nothing."""
from __future__ import annotations

import json

import pytest

from brain.contracts import digest
from brain.entries import Draft, Entry, build, read
from brain.extract import dumps, extract
from tests.test_b1_migrations import _sql, admin_url, scratch_database  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, ok, run_alembic
from tests.test_b2a_runtime_login import runtime_login
from tests.test_b2b1_identity import ensure
from tests.test_b2c_v1_postgres import RUNTIME
from tests.test_b4_migration import admin
from tests.test_b7b2_extract import recorded
from tests.test_b7b_loader import command, operator_login

HEAD = "0016_evidence_decisions"


@pytest.fixture(scope="module")
def database(admin_url, tmp_path_factory):  # noqa: F811
    for database in scratch_database(admin_url):
        migrator_url = database.login(MIGRATOR, "CREATEROLE")
        _sql(database.admin, f"ALTER DATABASE {database.database} OWNER TO {MIGRATOR}")
        ok(run_alembic(migrator_url, "upgrade", HEAD))
        database.runtime = database.login(RUNTIME)
        assert runtime_login(migrator_url, "grant", RUNTIME).returncode == 0
        owner = str(ensure(database.runtime, "user-ingest")[1][0])
        database.loader = operator_login(database)
        path = tmp_path_factory.mktemp("b7b2") / "sim.json"
        for argv in (("workspace", path, "--new", "--name", "Simulation", "--owner", owner), ("workspace", path)):
            assert command(database.loader, *argv).returncode == 0
        database.scope = json.loads(path.read_bytes())["scope_id"]
        yield database


def test_an_extracted_draft_loads_pending_once(database, tmp_path):
    draft_path, entry_path = tmp_path / "draft.json", tmp_path / "entry.json"
    data = dumps(extract(*recorded(), "1").draft)
    draft_path.write_bytes(data)
    assert command("", "build", draft_path, entry_path, "--scope", database.scope).returncode == 0  # no database
    entry = read(entry_path, Entry)[0]
    rows = 1 + 1 + 1 + len(entry.fragments) + len(entry.records)
    for added, there in ((rows, 0), (0, rows)):
        result = command(database.loader, "load", entry_path)
        assert (result.returncode, result.stdout) == (0, f"rows added: {added}, already there: {there}\n"), result.stderr
    stored = admin(database, "SELECT id::text, content, digest, synthetic FROM carvis.evidence_records WHERE revision_id = "
                             f"'{entry.revision.id}'")
    assert {row[0]: row[1] for row in stored} == {str(record.id): record.content for record in entry.records}
    assert all(row[2] == digest(row[1]) and row[3] for row in stored)
    # pending: nothing has decided about any of them
    assert admin(database, "SELECT count(*) FROM carvis.brain_decisions d JOIN carvis.evidence_records r ON r.id = "
                           f"d.record_id WHERE r.revision_id = '{entry.revision.id}'") == [(0,)]
    assert admin(database, "SELECT sha256, media_type FROM carvis.document_revisions WHERE id = "
                           f"'{entry.revision.id}'") == [(entry.revision.sha256, "application/pdf")]
    assert admin(database, "SELECT DISTINCT parser FROM carvis.source_fragments WHERE revision_id = "
                           f"'{entry.revision.id}'") == [("llamaparse",)]
    # the procedure's key is stored with its steps, so a step it does not name is found by it (13 §3)
    keys = admin(database, "SELECT DISTINCT content::jsonb #>> '{body,procedure_key}' FROM carvis.evidence_records WHERE "
                           f"revision_id = '{entry.revision.id}' AND kind IN ('procedure', 'procedure_step')")
    assert keys == [("front-wheel-nut-installation-p12",)]
    build(Draft.model_validate_json(data), data, entry.document.scope_id)  # the draft still builds: nothing was changed
