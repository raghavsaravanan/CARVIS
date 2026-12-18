# ci-shard: db-1
"""M2 B8b: migration 0017 and its catalog rules (test 21 of the B8 design). Drift is applied by the superuser in a
transaction that is rolled back. Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import pytest

from db.catalog import COMMENT_POLICIES
from db.roles import MAINTENANCE_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, members_of, migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import as_role, violations
from tests.test_b4_migration import add_turn, admin, app, chain, login, people  # noqa: F401
from tests.test_b5a_migration import bodies
from tests.test_b6_migration import schema
from tests.test_b6b_migration import drifts

HEAD = "0017_feedback_comment"
PREVIOUS = "0016_evidence_decisions"
PURGE = "carvis.purge_expired()"
INDEXES = {"feedback_purge_idx", "webhook_events_purge_idx", "idempotency_keys_purge_idx"}


@pytest.fixture
def previous(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    return migrator


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


def owner_and_acl(scratch) -> list:
    return admin(scratch, f"SELECT proowner::regrole::text, proacl::text FROM pg_proc WHERE oid = '{PURGE}'::regprocedure")


def test_round_trip_and_catalog(scratch, previous):
    """0016 → 0017 → 0016 → 0017 as a login that is not a superuser: the same catalog each way, one changed function with its
    old owner and ACL, and no grant left behind."""
    before, code, held = schema(scratch.db_admin), bodies(scratch), owner_and_acl(scratch)
    ok(run_alembic(previous, "upgrade", HEAD))
    after = schema(scratch.db_admin)
    assert violations(scratch.db_admin) == [] and owner_and_acl(scratch) == held
    assert {name for name, body in bodies(scratch).items() if code.get(name) != body} == {PURGE}
    assert set(bodies(scratch)) == set(code)
    assert {(r[0], r[1]) for r in after["policies"] if r not in before["policies"]} == set(COMMENT_POLICIES)
    assert {r[1] for r in after["indexes"] if r not in before["indexes"]} == INDEXES
    assert members_of(scratch.db_admin, MAINTENANCE_ROLE) == [(MIGRATOR, "postgres", True, False, False)]
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and bodies(scratch) == code and violations(scratch.db_admin) == []
    assert owner_and_acl(scratch) == held
    assert admin(scratch, "SELECT count(*) FROM pg_attribute WHERE attname = 'ctid' AND attacl IS NOT NULL") == [(0,)]
    ok(run_alembic(previous, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after


def test_round_trip_as_a_superuser(scratch):
    ok(run_alembic(scratch.db_admin, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    ok(run_alembic(scratch.db_admin, "downgrade", "base"))
    assert admin(scratch, "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'carvis%'") == [(0,)]


def test_a_forced_failure_at_each_step_changes_nothing(scratch, previous):
    def state():
        return schema(scratch.db_admin), bodies(scratch), members_of(scratch.db_admin, MAINTENANCE_ROLE)

    before = state()
    for step in ("column", "policies", "temporary_grant", "function"):
        result = run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert state() == before, step
    ok(run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="production", CARVIS_TEST_FAIL_AT="column"))
    after = state()
    for step in ("temporary_grant", "downgrade_function", "downgrade_column"):
        result = run_alembic(previous, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert state() == after, step
    assert violations(scratch.db_admin) == []


def test_the_upgrade_adopts_nothing(scratch, previous):
    for setup, undo, message in (
            ("ALTER TABLE carvis.feedback ADD COLUMN comment text", "ALTER TABLE carvis.feedback DROP COLUMN comment",
             "comment_constraint:feedback_comment_value"),
            ("CREATE POLICY feedback_purge_read ON carvis.feedback FOR SELECT TO carvis_worker USING (true)",
             "DROP POLICY feedback_purge_read ON carvis.feedback", "unexpected_policy:feedback:feedback_purge_read")):
        _sql(scratch.db_admin, setup)
        before = schema(scratch.db_admin)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0 and message in result.stderr, result.stderr[-600:]
        assert schema(scratch.db_admin) == before
        _sql(scratch.db_admin, undo)
    ok(run_alembic(previous, "upgrade", HEAD))


def test_reports_survive_both_ways_and_a_comment_stops_the_downgrade(scratch, previous, login, people):
    turns = chain(scratch, people)
    old, new = (add_turn(scratch, people, "a", turns["call"], f"t-{n}") for n in range(2))
    app(scratch, people, "a", f"INSERT INTO carvis.feedback (turn_id, kind) VALUES ('{old}', 'missing')", fetch=False)
    rows = "SELECT to_jsonb(f) - 'comment' FROM carvis.feedback f ORDER BY id"
    before = admin(scratch, rows)
    ok(run_alembic(previous, "upgrade", HEAD))
    assert admin(scratch, rows) == before and admin(scratch, "SELECT comment FROM carvis.feedback") == [(None,)]
    app(scratch, people, "a", f"INSERT INTO carvis.feedback (turn_id, kind, comment) VALUES ('{new}', 'missing', 'x')",
        fetch=False)
    before = admin(scratch, rows)
    result = run_alembic(previous, "downgrade", PREVIOUS)
    assert result.returncode != 0 and "feedback holds comments" in result.stderr
    assert violations(scratch.db_admin) == [] and len(admin(scratch, rows)) == 2
    _sql(scratch.db_admin, "UPDATE carvis.feedback SET comment = NULL")
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert admin(scratch, rows) == before
    assert as_role(scratch.db_admin, "carvis_app", [f"SELECT {PURGE}"], {}, fetch=True) == [(0,)]


def test_every_drift_is_reported(scratch, head):
    on_feedback = [f"table_privileges:{MAINTENANCE_ROLE}:feedback"]
    constraint = ["comment_constraint:feedback_comment_value"]
    drop = "ALTER TABLE carvis.feedback DROP CONSTRAINT feedback_comment_value"
    cases = [
        ([], []),
        ([drop], constraint),
        ([drop, "ALTER TABLE carvis.feedback ADD CONSTRAINT feedback_comment_value CHECK (char_length(comment) <= 501)"],
         constraint),
        (["GRANT SELECT ON carvis.feedback TO carvis_worker"], ["table_privileges:carvis_worker:feedback"]),
        (["GRANT SELECT (comment) ON carvis.feedback TO carvis_worker"], ["table_privileges:carvis_worker:feedback"]),
        (["GRANT UPDATE (comment) ON carvis.feedback TO carvis_app"], ["table_privileges:carvis_app:feedback"]),
        (["REVOKE INSERT (comment) ON carvis.feedback FROM carvis_app"], ["table_privileges:carvis_app:feedback"]),
        ([f"GRANT SELECT (comment) ON carvis.feedback TO {MAINTENANCE_ROLE}"], on_feedback),
        ([f"GRANT DELETE ON carvis.feedback TO {MAINTENANCE_ROLE}"], on_feedback),
        ([f"GRANT SELECT (response) ON carvis.webhook_events TO {MAINTENANCE_ROLE}"],
         [f"table_privileges:{MAINTENANCE_ROLE}:webhook_events"]),
        ([f"GRANT SELECT (key) ON carvis.idempotency_keys TO {MAINTENANCE_ROLE}"],
         [f"table_privileges:{MAINTENANCE_ROLE}:idempotency_keys"]),
        ([f"REVOKE SELECT (ctid) ON carvis.idempotency_keys FROM {MAINTENANCE_ROLE}"],
         [f"table_privileges:{MAINTENANCE_ROLE}:idempotency_keys"]),
        ([f"GRANT EXECUTE ON FUNCTION {PURGE} TO carvis_worker"], [f"definer_acl:{PURGE}"]),
        ([f"DROP POLICY {name} ON carvis.{table}" for table, name in COMMENT_POLICIES],
         [f"policy_missing:{table}:{name}" for table, name in COMMENT_POLICIES]),
        ([f"ALTER POLICY {name} ON carvis.{table} USING (true)" for table, name in COMMENT_POLICIES],
         [f"policy:{table}:{name}" for table, name in COMMENT_POLICIES]),
        (["ALTER POLICY feedback_purge_clear ON carvis.feedback WITH CHECK (true)"],
         ["policy:feedback:feedback_purge_clear"]),
    ]
    cases += [([f"CREATE POLICY extra ON carvis.{table} FOR SELECT TO {MAINTENANCE_ROLE} USING (true)"],
               [f"unexpected_policy:{table}:extra"]) for table in ("feedback", "webhook_events", "idempotency_keys")]
    drifts(scratch, cases)
