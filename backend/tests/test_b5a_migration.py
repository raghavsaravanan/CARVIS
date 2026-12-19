# ci-shard: db-8
"""M2 B5a: migration 0010 (owner-only transcripts, the cascade role) and the revision-decided catalog rules.

Each test names the B5 design's test ID (design sections 4.1 and 10.1). Catalog drift is applied by the superuser in a
transaction that is rolled back. Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine

from db.catalog import BEFORE_MODEL, BEFORE_N8, N8_POLICIES
from db.catalog import violations as check
from db.history import script_directory
from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, members_of, migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import violations
from tests.test_b4_migration import TABLES, admin
from tests.test_b6_migration import schema
from tests.test_b6b_migration import drifts

HEAD = "0010_transcript_isolation"
PREVIOUS = "0009_feedback"
FUNCTION = "carvis.vehicles_end_conversations()"
TENANT = "workspace_id = ANY (nullif(current_setting('app.workspace_ids', true), '')::uuid[])"
VERSION = "UPDATE carvis_migrations.alembic_version SET version_num = '{}'"


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


@pytest.fixture
def previous(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    return migrator


def bodies(scratch) -> dict:
    return dict(admin(scratch, "SELECT p.oid::regprocedure::text, p.prosrc FROM pg_proc p JOIN pg_namespace n "
                               "ON n.oid = p.pronamespace WHERE n.nspname = 'carvis'"))


# --- migration (T-MIG-1 … T-MIG-3) -----------------------------------------------------------------------------------

def test_round_trip_and_catalog(scratch, previous):
    """T-MIG-1: 0009 → 0010 → 0009 → 0010 as a login that is not a superuser: the same catalog each way, no function
    body changed, and only the read policies, the worker's grants and the cascade's owner change."""
    before, code = schema(scratch.db_admin), bodies(scratch)
    assert violations(scratch.db_admin) == []
    ok(run_alembic(previous, "upgrade", HEAD))
    after = schema(scratch.db_admin)
    assert violations(scratch.db_admin) == [] and bodies(scratch) == code
    assert after["triggers"] == before["triggers"] and after["constraints"] == before["constraints"]
    assert after["indexes"] == before["indexes"]
    removed = {(r[0], r[1]) for r in before["policies"] if r not in after["policies"]}
    added = {(r[0], r[1]) for r in after["policies"] if r not in before["policies"]}
    assert removed == {(t, f"{t}_tenant_read") for t in TABLES}
    assert added == {(t, f"{t}_{kind}_read") for t in TABLES for kind in ("owner", "worker")} | {
        (t, f"{t}_cascade_{kind}") for t, kind in (("vehicles", "read"), ("vehicle_snapshots", "read"),
                                                   ("conversations", "read"), ("conversations", "end"),
                                                   ("calls", "read"), ("calls", "end"))}
    assert [r[:3] for r in after["routines"] if r not in before["routines"]] == [(FUNCTION, "carvis_cascade", True)]
    # The migration login keeps only PostgreSQL's automatic ADMIN-only membership; the temporary grant is gone.
    assert members_of(scratch.db_admin, "carvis_cascade") == [(MIGRATOR, "postgres", True, False, False)]
    ok(run_alembic(previous, "downgrade", PREVIOUS))
    assert schema(scratch.db_admin) == before and bodies(scratch) == code
    assert violations(scratch.db_admin) == []
    ok(run_alembic(previous, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after and bodies(scratch) == code


def test_round_trip_as_a_superuser(scratch):
    """T-MIG-1: the superuser path, which needs no temporary membership."""
    ok(run_alembic(scratch.db_admin, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    ok(run_alembic(scratch.db_admin, "downgrade", "base"))
    assert admin(scratch, "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'carvis%'") == [(0,)]


def test_a_forced_failure_at_each_step_changes_nothing(scratch, previous):
    """T-MIG-2, both directions; the hook is ignored outside ``local``."""
    before = schema(scratch.db_admin)
    for step in ("role", "policies", "worker_grants", "temporary_grant", "cascade_function", "cascade_trigger"):
        result = run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == before, step
    ok(run_alembic(previous, "upgrade", HEAD, CARVIS_ENV="production", CARVIS_TEST_FAIL_AT="role"))
    after = schema(scratch.db_admin)
    for step in ("downgrade_cascade", "temporary_grant", "downgrade_policies"):
        result = run_alembic(previous, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
        assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
        assert schema(scratch.db_admin) == after, step


CONVERSATION = ("INSERT INTO carvis.conversations (workspace_id, user_id, vehicle_snapshot_id{}) VALUES "
                "(gen_random_uuid(), gen_random_uuid(), gen_random_uuid(){})")


@pytest.mark.parametrize("statement,named", [
    ("INSERT INTO carvis.turns (workspace_id, conversation_id, vehicle_snapshot_id, call_id, seq, tool_call_id, outcome) "
     "VALUES (gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 1, 't', 'answered')", "turns"),
    ("INSERT INTO carvis.webhook_events (workspace_id, call_id, event_key, response) VALUES (gen_random_uuid(), "
     "gen_random_uuid(), 'e', '{}')", "webhook_events"),
    (CONVERSATION.format(", pending_question", ", 'q'"), "conversations.pending_question"),
    (CONVERSATION.format(", visual_hypothesis", ", '{}'"), "conversations.visual_hypothesis"),
])
def test_downgrade_refuses_while_any_text_exists(scratch, head, statement, named):
    """T-MIG-3: each kind of text alone (inserted with triggers and foreign keys off) refuses the downgrade."""
    _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica", statement, "COMMIT")
    before = schema(scratch.db_admin)
    result = run_alembic(head, "downgrade", PREVIOUS)
    assert result.returncode != 0 and f"Conversation text exists ({named})" in result.stderr
    assert schema(scratch.db_admin) == before


def test_downgrade_allows_conversations_without_text(scratch, head):
    """T-MIG-3: a conversation that holds no text does not stop it."""
    _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica", CONVERSATION.format("", ""), "COMMIT")
    ok(run_alembic(head, "downgrade", PREVIOUS))
    assert admin(scratch, "SELECT count(*) FROM carvis.conversations") == [(1,)]


def test_the_upgrade_stops_at_anything_it_does_not_know(scratch, previous):
    """T-MIG-1, preflight: an existing role, a changed or missing old policy, a policy under a new name and a changed
    cascade function each refuse the upgrade, which changes nothing."""
    body = admin(scratch, f"SELECT pg_get_functiondef('{FUNCTION}'::regprocedure)")[0][0]
    trigger = admin(scratch, "SELECT pg_get_triggerdef(oid) FROM pg_trigger "
                             "WHERE tgname = 'vehicles_end_conversations'")[0][0]
    drop = "DROP TRIGGER vehicles_end_conversations ON carvis.vehicles; "
    read = (f"CREATE POLICY turns_tenant_read ON carvis.turns FOR SELECT TO carvis_app, carvis_worker USING ({TENANT})")
    for setup, undo, message in (
            ("CREATE ROLE carvis_cascade NOLOGIN", "DROP ROLE carvis_cascade", "carvis_cascade already exists"),
            ("ALTER POLICY turns_tenant_read ON carvis.turns USING (true)",
             f"ALTER POLICY turns_tenant_read ON carvis.turns USING ({TENANT})", "policy:turns:turns_tenant_read"),
            ("DROP POLICY turns_tenant_read ON carvis.turns", read, "policy_missing:turns:turns_tenant_read"),
            ("CREATE POLICY calls_owner_read ON carvis.calls FOR SELECT TO carvis_app USING (false)",
             "DROP POLICY calls_owner_read ON carvis.calls", "unexpected_policy:calls:calls_owner_read"),
            (drop + trigger.replace("old.archived_at IS NULL", "old.archived_at IS NOT NULL"), drop + trigger,
             "conversation_trigger:vehicles:vehicles_end_conversations"),
            (body.replace("RETURN NULL;", "RETURN NULL; -- changed"), body, "is not the function of 0007")):
        _sql(scratch.db_admin, setup)
        before = schema(scratch.db_admin)
        result = run_alembic(previous, "upgrade", HEAD)
        assert result.returncode != 0 and message in result.stderr, result.stderr[-600:]
        assert schema(scratch.db_admin) == before
        _sql(scratch.db_admin, undo)
    ok(run_alembic(previous, "upgrade", HEAD))


# --- the catalog (T-CAT-1) ---------------------------------------------------------------------------------------------

def test_the_old_list_is_exactly_the_ancestors_of_0010():
    """T-CAT-1: the closed list is neither longer nor shorter than the history before the N-8 revision."""
    ancestors = {r.revision for r in script_directory().walk_revisions("base", HEAD)} - {HEAD}
    assert len(BEFORE_N8) == len(set(BEFORE_N8)) and set(BEFORE_N8) == ancestors


def test_every_revision_passes_with_its_own_set(scratch, migrator):
    """T-CAT-1: up from 0001 to 0010 and down again."""
    path = [*BEFORE_N8, HEAD]
    for command, revisions in (("upgrade", path), ("downgrade", path[-2::-1])):
        for revision in revisions:
            ok(run_alembic(migrator, command, revision))
            assert violations(scratch.db_admin) == [], (command, revision)


def test_before_the_privilege_model_only_a_later_role_is_reported(scratch, migrator):
    """T-CAT-1: 0001 and 0002 are clean, and a later database does not pass as one of them; from 0003 on every role is
    required."""
    early = ("carvis_bootstrap", "carvis_cascade", "carvis_provisioner")
    for revision in BEFORE_MODEL:
        ok(run_alembic(migrator, "upgrade", revision))
        drifts(scratch, [([], [])] + [([f"CREATE ROLE {r} NOLOGIN"], [f"unexpected_role:{r}"]) for r in early])
    ok(run_alembic(migrator, "upgrade", "0003_runtime_roles"))
    drifts(scratch, [([], []), (["DROP OWNED BY carvis_bootstrap", "DROP ROLE carvis_bootstrap"],
                                ["role_missing:carvis_bootstrap"])])
    ok(run_alembic(migrator, "upgrade", HEAD))
    drifts(scratch, [([VERSION.format(r)], [f"unexpected_role:{name}" for name in early]) for r in BEFORE_MODEL])


OLD_READ = [statement for t in TABLES for statement in (
    f"DROP POLICY {t}_owner_read ON carvis.{t}", f"DROP POLICY {t}_worker_read ON carvis.{t}",
    f"CREATE POLICY {t}_tenant_read ON carvis.{t} FOR SELECT TO carvis_app, carvis_worker USING ({TENANT})")]


def test_the_old_set_is_a_violation_from_0010_on(scratch, head):
    """T-CAT-1: restoring 0007's reads completely, or for one table, is reported at 0010, at an unknown later revision
    and without a recorded revision; the shipped set is clean at all three and a violation at 0009."""
    complete = [f"policy_missing:{t}:{t}_{kind}_read" for t in TABLES for kind in ("owner", "worker")] + [
        f"unexpected_policy:{t}:{t}_tenant_read" for t in TABLES]
    one = [item for item in complete if item.split(":")[1] == "turns"]
    later = ([], [VERSION.format("0099_unknown")], ["DELETE FROM carvis_migrations.alembic_version"],
             ["INSERT INTO carvis_migrations.alembic_version VALUES ('0009_feedback')"])
    drifts(scratch, [case for at in later for case in (
        (at, []), ([*at, *OLD_READ], complete), ([*at, *OLD_READ[6:9]], one))])
    engine = create_engine(scratch.db_admin.replace("postgresql://", "postgresql+psycopg://", 1))
    try:
        with engine.connect() as connection:
            found = check(connection, migration_login=MIGRATOR, revision=PREVIOUS)
    finally:
        engine.dispose()
    assert "unexpected_role:carvis_cascade" in found and f"definer_not_allowed:{FUNCTION}" in found
    assert {f"policy_missing:{t}:{t}_tenant_read" for t in TABLES} <= set(found)


def test_the_old_set_is_required_before_0010(scratch, previous):
    """T-CAT-1: at 0009 an owner-only policy, a missing old one, the cascade role and the worker's column grants are each
    reported, so nothing of the new set is accepted early."""
    drifts(scratch, [
        ([f"ALTER POLICY turns_tenant_read ON carvis.turns USING ({TENANT} AND false)"],
         ["policy:turns:turns_tenant_read"]),
        (["DROP POLICY calls_tenant_read ON carvis.calls"], ["policy_missing:calls:calls_tenant_read"]),
        (["CREATE POLICY extra ON carvis.turns FOR SELECT TO carvis_app USING (true)"], ["unexpected_policy:turns:extra"]),
        (["CREATE ROLE carvis_cascade NOLOGIN"], ["unexpected_role:carvis_cascade"]),
        (["REVOKE SELECT ON carvis.turns FROM carvis_worker", "GRANT SELECT (id) ON carvis.turns TO carvis_worker"],
         ["table_privileges:carvis_worker:turns"]),
        ([VERSION.format(HEAD)], [
            f"definer_not_definer:{FUNCTION}", f"definer_owner:{FUNCTION}",
            "role_missing:carvis_cascade", "schema_privileges:carvis_cascade",
            *(f"unexpected_policy:{t}:{t}_tenant_read" for t in TABLES),
            *(f"policy_missing:{t}:{t}_{kind}_read" for t in TABLES for kind in ("owner", "worker")),
            *(f"policy_missing:{t}" for t in (
                "vehicles:vehicles_cascade_read", "vehicle_snapshots:vehicle_snapshots_cascade_read",
                "conversations:conversations_cascade_read", "conversations:conversations_cascade_end",
                "calls:calls_cascade_read", "calls:calls_cascade_end")),
            *(f"table_privileges:carvis_cascade:{t}" for t in ("vehicles", "vehicle_snapshots", "conversations",
                                                               "calls")),
            *(f"table_privileges:carvis_worker:{t}" for t in ("conversations", "turns", "webhook_events"))]),
    ])


def test_every_policy_drift_is_reported(scratch, head):
    """T-CAT-1: on the four tables and the two garage tables the cascade reads, an extra policy of any command and
    every listed policy dropped, opened, or given to another role; and on evidence_references."""
    cases = []
    for table in (*TABLES, "vehicles", "vehicle_snapshots"):
        for extra in ("FOR SELECT TO carvis_app USING (true)", "FOR ALL TO PUBLIC USING (true)",
                      "FOR DELETE TO carvis_app USING (true)", "AS RESTRICTIVE FOR SELECT TO carvis_app USING (true)"):
            cases.append(([f"CREATE POLICY extra ON carvis.{table} {extra}"], [f"unexpected_policy:{table}:extra"]))
    for (table, name), (_, _, roles, using, _) in N8_POLICIES.items():
        on, changed = f"{name} ON carvis.{table}", [f"policy:{table}:{name}"]
        cases += [([f"DROP POLICY {on}"], [f"policy_missing:{table}:{name}"]),
                  ([f"ALTER POLICY {on} TO PUBLIC"], changed),
                  ([f"ALTER POLICY {on} {'USING' if using else 'WITH CHECK'} (true)"], changed)]
    for table in TABLES:  # one condition fewer: the tenant alone, as in 0007
        cases.append(([f"ALTER POLICY {table}_owner_read ON carvis.{table} USING ({TENANT})"],
                      [f"policy:{table}:{table}_owner_read"]))
    turn = "EXISTS (SELECT 1 FROM carvis.turns t WHERE t.id = evidence_references.turn_id{})"
    for using in (TENANT, f"{TENANT} AND {turn.format('')}", "true"):  # evidence references follow the turn
        cases.append(([f"ALTER POLICY evidence_references_tenant_read ON carvis.evidence_references USING ({using})"],
                      ["policy:evidence_references:evidence_references_tenant_read"]))
    cases += [(["ALTER POLICY evidence_references_tenant_read ON carvis.evidence_references TO PUBLIC"],
               ["policy:evidence_references:evidence_references_tenant_read"]),
              (["ALTER POLICY evidence_references_tenant_insert ON carvis.evidence_references WITH CHECK (true)"],
               ["policy:evidence_references:evidence_references_tenant_insert"]),
              (["CREATE POLICY extra ON carvis.evidence_references FOR SELECT TO carvis_app USING (true)"],
               ["unexpected_policy:evidence_references:extra"]),
              (["DROP POLICY evidence_references_tenant_insert ON carvis.evidence_references"],
               ["policy_missing:evidence_references:evidence_references_tenant_insert"])]
    cases.append((["ALTER POLICY vehicles_cascade_read ON carvis.vehicles USING (archived_at IS NOT NULL)"],
                  ["policy:vehicles:vehicles_cascade_read"]))
    drifts(scratch, cases)


def test_the_condition_of_a_cascade_trigger_is_compared(scratch, head):
    """T-CAT-1: a trigger of the right shape whose WHEN never holds would stop the cascade; its text is checked."""
    cases = []
    for table, name in (("vehicles", "vehicles_end_conversations"), ("conversations", "conversations_end_calls")):
        shipped = admin(scratch, f"SELECT pg_get_triggerdef(oid) FROM pg_trigger WHERE tgname = '{name}'")[0][0]
        drop = f"DROP TRIGGER {name} ON carvis.{table}"
        for old, new in (("IS NULL", "IS NOT NULL"), (" AND ", " OR "), ("new.", "old.")):
            assert old in shipped
            cases.append(([drop, shipped.replace(old, new)], [f"conversation_trigger:{table}:{name}"]))
        cases.append(([drop, shipped], []))
    drifts(scratch, cases)


def test_every_drift_of_the_worker_and_the_cascade_role_is_reported(scratch, head):
    """T-CAT-1: the worker's text columns; the cascade role's attributes, memberships, ownership, grants and policies;
    and its function's owner, mode, search_path and ACL."""
    invoker = f"ALTER FUNCTION {FUNCTION} SECURITY INVOKER"
    drifts(scratch, [
        (["GRANT SELECT ON carvis.turns TO carvis_worker"], ["table_privileges:carvis_worker:turns"]),
        (["GRANT SELECT (pending_question) ON carvis.conversations TO carvis_worker"],
         ["table_privileges:carvis_worker:conversations"]),
        (["GRANT SELECT (response) ON carvis.webhook_events TO carvis_worker"],
         ["table_privileges:carvis_worker:webhook_events"]),
        (["GRANT SELECT (pending_question) ON carvis.conversations TO carvis_cascade"],
         ["table_privileges:carvis_cascade:conversations"]),
        (["GRANT SELECT ON carvis.turns TO carvis_cascade"],
         ["table_privileges:carvis_cascade:turns", "unexpected_access:carvis_cascade:carvis.turns"]),
        (["REVOKE UPDATE (end_reason) ON carvis.calls FROM carvis_cascade"], ["table_privileges:carvis_cascade:calls"]),
        (["CREATE POLICY extra ON carvis.users FOR SELECT TO carvis_cascade USING (true)"],
         ["unexpected_access:carvis_cascade:carvis.users", "unexpected_policy:users:extra"]),  # exact since M2 B8c
        (["GRANT SELECT ON carvis_migrations.alembic_version TO carvis_cascade"],
         ["unexpected_access:carvis_cascade:carvis_migrations.alembic_version"]),
        (["REVOKE USAGE ON SCHEMA carvis FROM carvis_cascade"], ["schema_privileges:carvis_cascade"]),
        (["GRANT USAGE ON SCHEMA carvis_migrations TO carvis_cascade"], ["schema_privileges:carvis_cascade"]),
        (["GRANT CREATE ON SCHEMA carvis TO carvis_cascade"],
         ["role_create:carvis_cascade:carvis", "schema_privileges:carvis_cascade"]),
        (["ALTER ROLE carvis_cascade BYPASSRLS"], ["role_attribute:carvis_cascade:rolbypassrls"]),
        (["ALTER ROLE carvis_cascade LOGIN"], ["role_attribute:carvis_cascade:rolcanlogin"]),
        (["GRANT carvis_worker TO carvis_cascade"], ["role_member_of_another:carvis_cascade"]),
        (["GRANT carvis_cascade TO carvis_app"],
         ["definer_owner_member:carvis_cascade:carvis_app", "definer_owner_members:carvis_cascade",
          "role_member_of_another:carvis_app"]),
        (["CREATE TABLE public.owned (id int)", "ALTER TABLE public.owned OWNER TO carvis_cascade"],
         [f"definer_owner:{FUNCTION}", "role_owns:carvis_cascade:pg_class"]),
        ([f"GRANT EXECUTE ON FUNCTION {FUNCTION} TO carvis_app"], [f"definer_acl:{FUNCTION}"]),
        ([f"ALTER FUNCTION {FUNCTION} SET search_path = carvis"], [f"definer_search_path:{FUNCTION}"]),
        ([invoker], [f"definer_not_definer:{FUNCTION}"]),
        ([f"ALTER FUNCTION {FUNCTION} OWNER TO carvis_provisioner"],
         [f"definer_acl:{FUNCTION}", f"definer_owner:{FUNCTION}",
          f"role_owns:carvis_provisioner:pg_proc:{FUNCTION}"]),
        (["DROP TRIGGER vehicles_end_conversations ON carvis.vehicles", f"DROP FUNCTION {FUNCTION}"],
         ["conversation_trigger_missing:vehicles:vehicles_end_conversations", f"definer_missing:{FUNCTION}"]),
    ])
