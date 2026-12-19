# ci-shard: db-9
"""M2 source removal: migration 0018 and its catalog rules. Drift is applied by the superuser in a transaction that is
rolled back. Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import pytest

from db.catalog import ERASURE_POLICIES
from db.roles import KEEPER_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, members_of, migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import violations
from tests.test_b4_migration import admin
from tests.test_b5a_migration import bodies
from tests.test_b6_migration import schema
from tests.test_b6b_migration import drifts

HEAD = "0018_source_removal"
PREVIOUS = "0017_feedback_comment"
NEW_FUNCTIONS = {"carvis.brain_erased(text)", "carvis.brain_erase_guard()", "carvis.brain_source_admit()",
                 "carvis.brain_ended_documents_erase()", "carvis.brain_erase(uuid)"}


@pytest.fixture
def previous(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    return migrator


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


def test_round_trip_and_catalog(scratch, previous):
    """0017 → 0018 → 0017 → 0018 as a login that is not a superuser: the same catalog each way, four new functions owned by
    the keeper, the keeper's policies, and no grant or membership left behind."""
    before, code = schema(scratch.db_admin), bodies(scratch)
    ok(run_alembic(previous, "upgrade", HEAD))
    after = schema(scratch.db_admin)
    assert violations(scratch.db_admin) == []
    assert set(bodies(scratch)) - set(code) == NEW_FUNCTIONS and {n for n, b in code.items() if bodies(scratch)[n] != b} == set()
    assert {(r[0], r[1]) for r in after["policies"] if r not in before["policies"]} == set(ERASURE_POLICIES)
    names = ", ".join(f"'{name}'" for name in NEW_FUNCTIONS)
    assert admin(scratch, f"SELECT DISTINCT proowner::regrole::text FROM pg_proc WHERE oid::regprocedure::text IN ({names})") \
        == [(KEEPER_ROLE,)]
    assert members_of(scratch.db_admin, KEEPER_ROLE) == [(MIGRATOR, "postgres", True, False, False)]
    assert admin(scratch, "SELECT has_schema_privilege('carvis_keeper', 'carvis', 'CREATE')") == [(False,)]
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and bodies(scratch) == code and violations(scratch.db_admin) == []
    ok(run_alembic(previous, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after


def test_round_trip_as_a_superuser(scratch):
    ok(run_alembic(scratch.db_admin, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    ok(run_alembic(scratch.db_admin, "downgrade", "base"))
    assert admin(scratch, "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'carvis%'") == [(0,)]


def test_a_forced_failure_at_each_step_changes_nothing(scratch, previous):
    def state():
        return schema(scratch.db_admin), bodies(scratch), members_of(scratch.db_admin, KEEPER_ROLE)

    before = state()
    for step in ("columns", "policies", "functions", "triggers"):
        result = run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert state() == before, step
    ok(run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="production", CARVIS_TEST_FAIL_AT="columns"))
    after = state()
    for step in ("downgrade_triggers", "downgrade_columns"):
        result = run_alembic(previous, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert state() == after, step
    assert violations(scratch.db_admin) == []


def test_the_upgrade_adopts_nothing(scratch, previous):
    for setup, undo, message in (
            ("CREATE FUNCTION carvis.brain_erased(text) RETURNS text LANGUAGE sql AS 'SELECT $1'",
             "DROP FUNCTION carvis.brain_erased(text)", "brain_erased"),
            ("CREATE POLICY turns_keeper_read ON carvis.turns FOR SELECT TO carvis_keeper USING (true)",
             "DROP POLICY turns_keeper_read ON carvis.turns", "unexpected_policy:turns:turns_keeper_read")):
        _sql(scratch.db_admin, setup)
        before = schema(scratch.db_admin)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0 and message in result.stderr, result.stderr[-600:]
        assert schema(scratch.db_admin) == before
        _sql(scratch.db_admin, undo)
    ok(run_alembic(previous, "upgrade", HEAD))


def _source(scratch, synthetic: bool) -> str:
    """A shop with a scope and one document, as the superuser (the loader cannot add a real one)."""
    import uuid

    shop, scope, document, user = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _sql(scratch.db_admin,
         "BEGIN",
         f"INSERT INTO carvis.users (id, auth_issuer, auth_subject) VALUES ('{user}', 'i', '{user}')",
         f"INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES ('{shop}', 'shop', 'S', {synthetic})",
         f"INSERT INTO carvis.memberships VALUES ('{shop}', '{user}', 'owner')",
         f"INSERT INTO carvis.brain_scopes (id, kind, workspace_id, synthetic) VALUES ('{scope}', 'workspace', '{shop}', "
         f"{synthetic})",
         f"INSERT INTO carvis.source_documents (id, scope_id, synthetic, title, publisher, doc_type, provenance) VALUES "
         f"('{document}', '{scope}', {synthetic}, 'T', 'P', 'service_manual', 'V')",
         f"INSERT INTO carvis.source_rights (document_id, basis, reference, allow_store, allow_cloud_parse, "
         f"allow_external_model, allow_excerpt) VALUES ('{document}', '{'synthetic' if synthetic else 'licensed'}', 'R', "
         "true, false, false, true)",
         "COMMIT")
    return str(document)


def test_a_real_document_is_accepted_and_stops_the_downgrade(scratch, previous):
    """The CHECK is gone with 0018 (and back with 0017): a real source is refused before and accepted after, by the
    schema; the loader's own policies still refuse it (``test_source_removal.py``)."""
    with pytest.raises(Exception, match="source_documents_synthetic_only"):
        _source(scratch, False)
    ok(run_alembic(previous, "upgrade", HEAD))
    _source(scratch, False)
    result = run_alembic(previous, "downgrade", PREVIOUS)
    assert result.returncode != 0 and "Fix forward" in result.stderr
    assert violations(scratch.db_admin) == []


def test_an_erased_document_stops_the_downgrade(scratch, previous):
    ok(run_alembic(previous, "upgrade", HEAD))
    document = _source(scratch, True)
    ok(run_alembic(previous, "downgrade", PREVIOUS))  # a synthetic document that has not ended may go back
    ok(run_alembic(previous, "upgrade", HEAD))
    _sql(scratch.db_admin, "SET session_replication_role = replica; "
         f"INSERT INTO carvis.brain_updates (number, previous, kind, content, head, login, created_at, xact) VALUES "
         f"(1, repeat('0', 64), 'open', '{{}}', repeat('1', 64), 'x', now(), '1'); "
         f"INSERT INTO carvis.brain_ended_documents VALUES ('{document}', 1)")
    result = run_alembic(previous, "downgrade", PREVIOUS)
    assert result.returncode != 0 and "Fix forward" in result.stderr


def test_the_upgrade_erases_a_document_that_ended_before_it(scratch, previous):
    """A right that ended at 0017 left its text; the upgrade erases it (review finding 3)."""
    ok(run_alembic(previous, "upgrade", PREVIOUS))
    document = _source(scratch, True)
    _sql(scratch.db_admin, "SET session_replication_role = replica; "
         f"INSERT INTO carvis.document_revisions (id, document_id, label, sha256, media_type) VALUES "
         f"('{document}', '{document}', 'L', repeat('a', 64), 'application/pdf'); "
         f"INSERT INTO carvis.source_fragments (revision_id, kind, original_text, section, locator, parser, parser_version) "
         f"VALUES ('{document}', 'text', 'Torque 103 N·m', 'S', 'p. 1', 'test', '1'); "
         f"INSERT INTO carvis.brain_updates (number, previous, kind, content, head, login, created_at, xact) VALUES "
         f"(1, repeat('0', 64), 'open', '{{}}', repeat('1', 64), 'x', now(), '1'); "
         f"INSERT INTO carvis.brain_ended_documents VALUES ('{document}', 1)")
    ok(run_alembic(previous, "upgrade", HEAD))
    rows = _sql(scratch.db_admin,
                f"SELECT d.title, d.publisher, d.provenance, v.label, f.original_text, f.section, f.locator "
                f"FROM carvis.source_documents AS d JOIN carvis.document_revisions AS v ON v.document_id = d.id "
                f"JOIN carvis.source_fragments AS f ON f.revision_id = v.id WHERE d.id = '{document}'", fetch=True)
    assert rows == [(None,) * 7]


def test_every_drift_is_reported(scratch, head):
    keeper_on = lambda table: [f"table_privileges:{KEEPER_ROLE}:{table}"]  # noqa: E731
    cases = [
        ([], []),
        (["ALTER TABLE carvis.source_documents ADD CONSTRAINT source_documents_synthetic_only CHECK (synthetic)"],
         ["brain_constraint:source_documents:source_documents_synthetic_only", "decision_table:source_documents"]),
        ([f"GRANT SELECT (answer_text) ON carvis.turns TO {KEEPER_ROLE}"], keeper_on("turns")),
        ([f"GRANT UPDATE (question_text) ON carvis.turns TO {KEEPER_ROLE}"], keeper_on("turns")),
        ([f"GRANT DELETE ON carvis.source_fragments TO {KEEPER_ROLE}"], keeper_on("source_fragments")),
        ([f"GRANT UPDATE (scope_id) ON carvis.source_documents TO {KEEPER_ROLE}"], keeper_on("source_documents")),
        ([f"GRANT SELECT ON carvis.webhook_events TO {KEEPER_ROLE}"],
         [f"table_privileges:{KEEPER_ROLE}:webhook_events", f"unexpected_access:{KEEPER_ROLE}:carvis.webhook_events"]),
        (["DROP POLICY turns_keeper_read ON carvis.turns"], ["policy_missing:turns:turns_keeper_read"]),
        (["ALTER POLICY turns_keeper_erase ON carvis.turns WITH CHECK (true)"], ["policy:turns:turns_keeper_erase"]),
        (["DROP TRIGGER source_fragments_erase ON carvis.source_fragments"],
         ["history_trigger_missing:source_fragments:source_fragments_erase"]),
        (["ALTER TABLE carvis.evidence_records DISABLE TRIGGER evidence_records_not_ended"],
         ["history_trigger:evidence_records:evidence_records_not_ended"]),
        (["DROP TRIGGER brain_ended_documents_erase ON carvis.brain_ended_documents"],
         ["history_trigger_missing:brain_ended_documents:brain_ended_documents_erase"]),
        (["CREATE OR REPLACE FUNCTION carvis.brain_erased(text) RETURNS text LANGUAGE sql IMMUTABLE STRICT SECURITY DEFINER "
          "SET search_path = pg_catalog, pg_temp AS 'SELECT $1'"], ["erasure_function:carvis.brain_erased(pg_catalog.text)"]),
        (["GRANT EXECUTE ON FUNCTION carvis.brain_erased(text) TO carvis_app"],
         ["definer_acl:carvis.brain_erased(pg_catalog.text)"]),
        (["ALTER TABLE carvis.source_fragments ALTER COLUMN parser DROP NOT NULL"], []),  # not a shape this rule owns
    ]
    drifts(scratch, cases)
