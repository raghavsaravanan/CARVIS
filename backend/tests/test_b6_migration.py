"""M2 B6a: migration 0008 (evidence references, the release stamp, the history-list index) on real PostgreSQL 16.

Each test names the B6 design's test ID and invariant rows (design sections 1, 10 and 11). Statements run as
``carvis_app`` with a tenant context, as ``carvis_worker``, or as the superuser only where a row says so (the owner
channel: staging a restore collision, disabling a trigger in a rolled-back transaction, seeding a lone row). The
helpers here (``head``, ``turn_in``, ``ref_in``, ``tenant_only_policies``, ``install_n8_stand_in``) are shared with
``test_b6_evidence.py`` and ``test_b6_history.py``. Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import uuid

import psycopg
import pytest

from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import as_role, violations
from tests.test_b3a_garage import garage_catalog
from tests.test_b4_migration import (add_turn, admin, app, chain, ctx, login, people, refused,  # noqa: F401
                                     tenant_connection)

HEAD = "0008_history"
PREVIOUS = "0007_conversations"
TABLE = "evidence_references"
DIGEST = "a" * 64
TENANT_SHAPE = ("(workspace_id = ANY ((NULLIF(current_setting('app.workspace_ids'::text, true), ''::text))"
                "::uuid[]))")


# --- fixtures and helpers (shared with test_b6_evidence.py and test_b6_history.py) -------------------------------

@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


def turn_in(conn, call, tool="t-1", question=None, answer=None, outcome="answered") -> str:
    """A turn inserted on ``conn`` (its transaction stays open)."""
    return str(conn.execute("INSERT INTO carvis.turns (call_id, tool_call_id, question_text, answer_text, outcome) "
                            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                            (call, tool, question, answer, outcome)).fetchone()[0])


def ref_in(conn, turn, evidence=None, version=1, digest=DIGEST) -> None:
    conn.execute("INSERT INTO carvis.evidence_references (turn_id, evidence_id, state_version, digest) "
                 "VALUES (%s, %s, %s, %s)", (turn, str(evidence or uuid.uuid4()), version, digest))


def released_with_refs(scratch, people, who, call, count=1, tool="t-1") -> tuple[str, list[str]]:
    """A turn and ``count`` references written in one tenant transaction (committed)."""
    evidence = [str(uuid.uuid4()) for _ in range(count)]
    with tenant_connection(scratch, people, who) as conn:
        turn = turn_in(conn, call, tool)
        for item in evidence:
            ref_in(conn, turn, item)
    return turn, evidence


def refs(scratch, where="true") -> list[tuple]:
    return admin(scratch, "SELECT turn_id::text, ordinal, evidence_id::text, state_version, workspace_id::text, "
                          f"conversation_id::text FROM carvis.{TABLE} WHERE {where} ORDER BY turn_id, ordinal")


def as_superuser_then_app(scratch, people, who, before: list[str], after) -> None:
    """One transaction: ``before`` as the superuser (the owner channel), then ``after(conn)`` as ``carvis_app`` with
    ``who``'s tenant context."""
    with psycopg.connect(scratch.db_admin) as conn:
        for statement in before:
            conn.execute(statement)
        conn.execute("SET LOCAL ROLE carvis_app")
        for name, value in ctx(people, who).items():
            conn.execute("SELECT set_config(%s, %s, true)", (name, value))
        after(conn)


def app_select_policies(scratch) -> list[tuple]:
    return admin(scratch, "SELECT tablename, policyname, permissive, roles::text, qual FROM pg_policies "
                          "WHERE schemaname = 'carvis' AND tablename IN ('turns', 'conversations', 'calls') "
                          "AND cmd IN ('SELECT', 'ALL') AND 'carvis_app' = ANY(roles) ORDER BY 1, 2")


B4_READ_POLICIES = [(t, f"{t}_tenant_read", "PERMISSIVE", "{carvis_app,carvis_worker}", TENANT_SHAPE)
                    for t in ("calls", "conversations", "turns")]


def tenant_only_policies(scratch) -> None:
    """Design section 2.4: as the owner, replace every ``carvis_app`` SELECT policy on ``turns``, ``conversations`` and
    ``calls`` with the B4 tenant shape, so the application's owner filter is tested alone. A no-op on B4's head; under
    N-8 (or its stand-in) it removes the user scoping for this scratch database only."""
    for table, name, *_ in app_select_policies(scratch):
        _sql(scratch.db_admin, f"DROP POLICY {name} ON carvis.{table}")
    for table in ("turns", "conversations", "calls"):
        _sql(scratch.db_admin, f"DROP POLICY IF EXISTS {table}_tenant_read ON carvis.{table}",
             f"CREATE POLICY {table}_tenant_read ON carvis.{table} FOR SELECT TO carvis_app, carvis_worker "
             "USING (workspace_id = ANY (nullif(current_setting('app.workspace_ids', true), '')::uuid[]))")
    assert app_select_policies(scratch) == B4_READ_POLICIES


def install_n8_stand_in(scratch) -> None:
    """T-N8-1 scaffolding, never shipped: a user-scoped SELECT policy on ``turns`` for ``carvis_app`` (the turn's
    conversation must be the principal's), standing in for B5's undesigned N-8."""
    _sql(scratch.db_admin, "DROP POLICY turns_tenant_read ON carvis.turns",
         "CREATE POLICY turns_worker_read ON carvis.turns FOR SELECT TO carvis_worker USING "
         "(workspace_id = ANY (nullif(current_setting('app.workspace_ids', true), '')::uuid[]))",
         "CREATE POLICY turns_owner_read ON carvis.turns FOR SELECT TO carvis_app USING "
         "(workspace_id = ANY (nullif(current_setting('app.workspace_ids', true), '')::uuid[]) AND EXISTS "
         "(SELECT 1 FROM carvis.conversations AS c WHERE c.id = turns.conversation_id "
         "AND c.workspace_id = turns.workspace_id "
         "AND c.user_id = nullif(current_setting('app.user_id', true), '')::uuid))")


def schema(url: str) -> dict:
    """The garage catalog plus indexes and every column with its default and column ACL."""
    snapshot = garage_catalog(url)
    snapshot["indexes"] = _sql(url, "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = 'carvis' "
                                    "ORDER BY 1, 2", fetch=True)
    snapshot["columns"] = _sql(url, "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, "
                                    "pg_get_expr(d.adbin, d.adrelid), a.attacl::text FROM pg_attribute a "
                                    "JOIN pg_class c ON c.oid = a.attrelid "
                                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                                    "LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
                                    "WHERE n.nspname = 'carvis' AND c.relkind = 'r' AND a.attnum > 0 "
                                    "AND NOT a.attisdropped ORDER BY 1, 2", fetch=True)
    return snapshot


# --- migration (T-MIG-1 … T-MIG-5, T-EV-MIG-1; I-20, I-31, I-33, I-34) ---------------------------------------

def test_round_trip_and_catalog(scratch, migrator):
    """T-MIG-1 (I-31, I-33, I-34; S-16): 0007 → 0008 → 0007 → 0008, catalog clean and schema identical each way; the
    FK target and both indexes exist; B4 objects change only by the stamp column and the list index."""
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    before = schema(scratch.db_admin)
    ok(run_alembic(migrator, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []
    after = schema(scratch.db_admin)
    assert [r for r in after["triggers"] if r[0] != TABLE] == before["triggers"]
    assert [r for r in after["triggers"] if r[0] == TABLE] == [(TABLE, "evidence_references_admit", 7, "O")]
    assert [r for r in after["routines"] if TABLE not in r[0]] == before["routines"]
    assert [r for r in after["policies"] if r[0] != TABLE] == before["policies"]
    assert [r for r in after["constraints"] if not r[0].endswith(TABLE)] == before["constraints"]
    new_columns = [r for r in after["columns"] if r not in before["columns"]]
    assert [r for r in new_columns if r[0] != TABLE] == [
        ("turns", "created_xact", "xid8", False, "pg_current_xact_id()", None)]
    new_indexes = {r[1] for r in after["indexes"]} - {r[1] for r in before["indexes"]}
    assert new_indexes == {"conversations_workspace_user_id_idx", "evidence_references_pkey",
                           "evidence_references_turn_id_evidence_id_key", "evidence_references_turn_id_ordinal_key",
                           "evidence_references_workspace_turn_idx"}
    assert ("turns", "turns_workspace_id_conversation_id_id_key",
            "UNIQUE (workspace_id, conversation_id, id)") in [(r[0].split(".")[-1], r[1], r[2])
                                                              for r in after["constraints"]]
    ok(run_alembic(migrator, "downgrade", PREVIOUS))
    assert violations(scratch.db_admin) == []
    assert schema(scratch.db_admin) == before
    ok(run_alembic(migrator, "upgrade", HEAD))
    assert schema(scratch.db_admin) == after


def test_downgrade_refuses_with_a_reference(scratch, head):
    """T-MIG-2 (I-33): one evidence_references row (inserted with triggers and keys off) refuses the downgrade, which
    changes nothing."""
    _sql(scratch.db_admin, "BEGIN", "SET LOCAL session_replication_role = replica",
         f"INSERT INTO carvis.{TABLE} (workspace_id, conversation_id, turn_id, ordinal, evidence_id, state_version, "
         f"digest) VALUES (gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 1, gen_random_uuid(), 0, "
         f"'{DIGEST}')", "COMMIT")
    before = schema(scratch.db_admin)
    result = run_alembic(head, "downgrade", PREVIOUS)
    assert result.returncode != 0 and f"{TABLE} contains rows" in result.stderr
    assert schema(scratch.db_admin) == before


@pytest.mark.parametrize("step", ["tables", "triggers", "policies"])
def test_forced_failure_leaves_0007_intact(scratch, migrator, step):
    """T-MIG-3 (I-33)."""
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    before = schema(scratch.db_admin)
    result = run_alembic(migrator, "upgrade", HEAD, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT=step)
    assert result.returncode != 0 and f"forced failure at {step}" in result.stderr
    assert schema(scratch.db_admin) == before
    assert admin(scratch, "SELECT version_num FROM carvis_migrations.alembic_version") == [(PREVIOUS,)]


def test_forced_failure_in_downgrade_leaves_0008_intact(scratch, head):
    """T-MIG-3 (I-33), downgrade side; the hook is ignored outside local."""
    before = schema(scratch.db_admin)
    result = run_alembic(head, "downgrade", PREVIOUS, CARVIS_ENV="local", CARVIS_TEST_FAIL_AT="downgrade_drop")
    assert result.returncode != 0 and "forced failure at downgrade_drop" in result.stderr
    assert schema(scratch.db_admin) == before
    ok(run_alembic(head, "downgrade", PREVIOUS, CARVIS_ENV="production", CARVIS_TEST_FAIL_AT="downgrade_drop"))


def test_every_revision_passes_the_head_catalog_from_base(scratch, migrator):
    """T-MIG-4 (I-31): base → 0004 → … → 0008, each migration's own postconditions run with the head catalog, and the
    check is empty at every revision (the history trigger rule is conditional on its table)."""
    for revision in ("0004_identity", "0005_garage", "0006_garage_api", PREVIOUS, HEAD):
        ok(run_alembic(migrator, "upgrade", revision))
        assert violations(scratch.db_admin) == [], revision


def test_downgrades_to_0006_pass_their_postconditions(scratch, head):
    """T-MIG-5 (I-31): 0008 → 0007 → 0006, empty catalog check after each, then back to 0008."""
    for revision in (PREVIOUS, "0006_garage_api"):
        ok(run_alembic(head, "downgrade", revision))
        assert violations(scratch.db_admin) == [], revision
    ok(run_alembic(head, "upgrade", HEAD))
    assert violations(scratch.db_admin) == []


@pytest.mark.parametrize("ddl,message", [
    ("CREATE TABLE carvis.evidence_records (id int)", "carvis.evidence_records exists"),
    ("CREATE TABLE carvis.evidence_references (id int)", "carvis.evidence_references already exists"),
    ("CREATE DOMAIN carvis.evidence_references AS int", "A type named carvis.evidence_references already exists"),
    ("CREATE FUNCTION carvis.evidence_references_admit() RETURNS int LANGUAGE sql AS 'SELECT 1'",
     "carvis.evidence_references_admit() already exists"),
    ("ALTER TABLE carvis.turns ADD COLUMN created_xact xid8", "carvis.turns.created_xact already exists"),
])
def test_preflight_refuses_without_modification(scratch, migrator, ddl, message):
    """T-EV-MIG-1 (I-20; design section 2.5): the backstop refuses when an evidence schema has merged first, and the
    preflight never adopts an existing object."""
    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    _sql(scratch.db_admin, "SET ROLE carvis_owner", ddl, "RESET ROLE")
    before = schema(scratch.db_admin)
    result = run_alembic(migrator, "upgrade", HEAD)
    assert result.returncode != 0 and message in result.stderr
    assert schema(scratch.db_admin) == before


def test_evidence_id_has_no_foreign_key(scratch, head):
    """T-EV-MIG-1 (I-20): the only foreign key is the composite turn link; ``evidence_id`` has none."""
    assert admin(scratch, "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                          f"WHERE conrelid = 'carvis.{TABLE}'::regclass AND contype = 'f'") == [
        ("evidence_references_turn_fk", "FOREIGN KEY (workspace_id, conversation_id, turn_id) REFERENCES "
                                        "carvis.turns(workspace_id, conversation_id, id) ON DELETE RESTRICT")]


def test_a_turn_written_before_0008_never_receives_a_reference(scratch, migrator):
    """T-EV-2c (I-21; S-1): a turn inserted at 0007 keeps a NULL stamp after the upgrade and is refused."""
    from tests.test_b2a_runtime_login import RUNTIME, runtime_login
    from tests.test_b2b1_identity import ensure

    ok(run_alembic(migrator, "upgrade", PREVIOUS))
    login_url = scratch.login(RUNTIME)
    assert runtime_login(migrator, "grant", RUNTIME).returncode == 0
    p = {who: str(ensure(login_url, f"user-{who}")[1][0]) for who in "a"}
    p["wa"] = str(admin(scratch, f"SELECT id FROM carvis.workspaces WHERE personal_owner_user_id = '{p['a']}'")[0][0])
    p["ws"] = p["wa"]
    c = chain(scratch, p, "a", workspace=p["wa"])
    old = add_turn(scratch, p, "a", c["call"])
    ok(run_alembic(migrator, "upgrade", HEAD))
    assert admin(scratch, f"SELECT created_xact FROM carvis.turns WHERE id = '{old}'") == [(None,)]
    with pytest.raises(psycopg.Error) as exc:
        with psycopg.connect(scratch.db_admin) as conn:
            conn.execute("SET LOCAL ROLE carvis_app")
            conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                         (p["a"], "{" + p["wa"] + "}"))
            ref_in(conn, old)
    assert refused(exc) == ("55000", "evidence_references_same_release")


# --- privileges, RLS and the catalog (T-RLS-1 … T-RLS-3; I-22, I-30, I-31) ---------------------------------------

def test_exact_privileges_forced_rls_and_no_public_acl(scratch, migrator):
    """T-RLS-1 (I-22, I-30; S-12): with issuer roles present the head catalog is clean; RLS enabled and forced; no
    runtime role may update, delete, truncate, reference or trigger; the admit function and row type are not PUBLIC."""
    _sql(scratch.admin, "CREATE ROLE anon NOLOGIN", "CREATE ROLE authenticated NOLOGIN",
         "CREATE ROLE service_role NOLOGIN")
    # A hosted-platform style default ACL (as Supabase installs): every new table is granted to the issuer roles unless
    # the migration revokes it. Removed again before the catalog check, which reports default ACLs themselves.
    default_acl = ("ALTER DEFAULT PRIVILEGES FOR ROLE carvis_owner IN SCHEMA carvis {} SELECT, UPDATE, DELETE ON TABLES "
                   "{} anon, authenticated, service_role")
    try:
        ok(run_alembic(migrator, "upgrade", PREVIOUS))  # carvis_owner exists from here on
        _sql(scratch.db_admin, default_acl.format("GRANT", "TO"))
        ok(run_alembic(migrator, "upgrade", HEAD))
        _sql(scratch.db_admin, default_acl.format("REVOKE", "FROM"))
        assert violations(scratch.db_admin) == []
        assert admin(scratch, "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                              f"WHERE oid = 'carvis.{TABLE}'::regclass") == [(True, True)]
        for role in ("carvis_app", "carvis_worker", "carvis_bootstrap", "carvis_provisioner", "anon",
                     "authenticated", "service_role"):
            for privilege in ("UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
                assert admin(scratch, f"SELECT has_table_privilege('{role}', 'carvis.{TABLE}', '{privilege}')") == \
                    [(False,)], (role, privilege)
            assert admin(scratch, f"SELECT has_function_privilege('{role}', 'carvis.evidence_references_admit()', "
                                  "'EXECUTE')") == [(False,)], role
        for role in ("anon", "authenticated", "service_role", "carvis_bootstrap", "carvis_provisioner"):
            assert admin(scratch, f"SELECT has_table_privilege('{role}', 'carvis.{TABLE}', 'SELECT')") == [(False,)]
            assert admin(scratch, f"SELECT has_type_privilege('{role}', 'carvis.{TABLE}', 'USAGE')") == [(False,)]
        # The stamp column carries no ACL of its own: nobody may name it in INSERT or UPDATE.
        assert admin(scratch, "SELECT attacl FROM pg_attribute WHERE attrelid = 'carvis.turns'::regclass "
                              "AND attname = 'created_xact'") == [(None,)]
    finally:
        for role in ("anon", "authenticated", "service_role"):
            _sql(scratch.db_admin, f"DROP OWNED BY {role}")
            _sql(scratch.admin, f"DROP ROLE IF EXISTS {role}")


def test_policies_are_tenant_and_turn_visibility(scratch, head):
    """T-RLS-1 (I-30; S-9): SELECT is the tenant shape AND an EXISTS over turns (visibility follows the turn); INSERT
    is the tenant WITH CHECK; nothing else."""
    rows = admin(scratch, "SELECT policyname, roles::text, cmd, qual, with_check FROM pg_policies "
                          f"WHERE schemaname = 'carvis' AND tablename = '{TABLE}' ORDER BY 1")
    assert [r[:3] for r in rows] == [(f"{TABLE}_tenant_insert", "{carvis_app}", "INSERT"),
                                     (f"{TABLE}_tenant_read", "{carvis_app,carvis_worker}", "SELECT")]
    assert rows[0][3:] == (None, TENANT_SHAPE)
    read = rows[1][3]
    assert rows[1][4] is None and read.startswith("(" + TENANT_SHAPE + " AND (EXISTS ( SELECT 1")
    assert "FROM carvis.turns t" in read and "(t.id = evidence_references.turn_id)" in read
    assert "(t.workspace_id = evidence_references.workspace_id)" in read


def _recreate(trigger_ddl: str) -> list[str]:
    return ["SET ROLE carvis_owner", f"DROP TRIGGER evidence_references_admit ON carvis.{TABLE}", trigger_ddl,
            "RESET ROLE"]


@pytest.mark.parametrize("setup,code", [
    ([f"ALTER TABLE carvis.{TABLE} DISABLE TRIGGER evidence_references_admit"],
     f"history_trigger:{TABLE}:evidence_references_admit"),
    ([f"ALTER TABLE carvis.{TABLE} ENABLE REPLICA TRIGGER evidence_references_admit"],
     f"history_trigger:{TABLE}:evidence_references_admit"),
    (_recreate(f"CREATE TRIGGER evidence_references_admit AFTER INSERT ON carvis.{TABLE} FOR EACH ROW "
               "EXECUTE FUNCTION carvis.evidence_references_admit()"),
     f"history_trigger:{TABLE}:evidence_references_admit"),
    (_recreate(f"CREATE TRIGGER evidence_references_admit BEFORE INSERT OR UPDATE ON carvis.{TABLE} FOR EACH ROW "
               "EXECUTE FUNCTION carvis.evidence_references_admit()"),
     f"history_trigger:{TABLE}:evidence_references_admit"),
    (["SET ROLE carvis_owner", f"DROP TRIGGER evidence_references_admit ON carvis.{TABLE}", "RESET ROLE"],
     f"history_trigger_missing:{TABLE}:evidence_references_admit"),
    ([f"GRANT UPDATE (state_version) ON carvis.{TABLE} TO carvis_app"], f"table_privileges:carvis_app:{TABLE}"),
    ([f"GRANT DELETE ON carvis.{TABLE} TO carvis_app"], f"table_privileges:carvis_app:{TABLE}"),
    ([f"GRANT INSERT (ordinal) ON carvis.{TABLE} TO carvis_app"], f"table_privileges:carvis_app:{TABLE}"),
    ([f"GRANT INSERT (turn_id) ON carvis.{TABLE} TO carvis_worker"], f"table_privileges:carvis_worker:{TABLE}"),
    (["GRANT INSERT (created_xact) ON carvis.turns TO carvis_app"], "table_privileges:carvis_app:turns"),
    ([f"ALTER TABLE carvis.{TABLE} NO FORCE ROW LEVEL SECURITY"], f"rls_not_forced:{TABLE}"),
])
def test_catalog_detects_history_drift(scratch, head, setup, code):
    """T-RLS-1 (I-31): each drift on a scratch copy is reported."""
    _sql(scratch.db_admin, *setup)
    assert code in violations(scratch.db_admin)


def test_catalog_detects_an_extra_trigger(scratch, head):
    """T-RLS-1 (I-31): the non-internal triggers on evidence_references are exactly the listed one."""
    _sql(scratch.db_admin, "SET ROLE carvis_owner",
         "CREATE FUNCTION carvis.b6_extra() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN RETURN NULL; END$$",
         f"CREATE TRIGGER b6_extra AFTER INSERT ON carvis.{TABLE} FOR EACH ROW EXECUTE FUNCTION carvis.b6_extra()",
         "REVOKE ALL ON FUNCTION carvis.b6_extra() FROM PUBLIC", "RESET ROLE")
    assert f"unexpected_trigger:{TABLE}:b6_extra" in violations(scratch.db_admin)


@pytest.mark.parametrize("role", ["carvis_app", "carvis_worker"])
def test_no_context_means_no_rows_and_inserts_fail(scratch, people, role):
    """T-RLS-2 (I-30): no context, no rows; no principal refuses (42501); a principal without workspaces sees no
    turn (23503)."""
    c = chain(scratch, people, "a")
    turn, _ = released_with_refs(scratch, people, "a", c["call"])
    assert as_role(scratch.db_admin, role, [f"SELECT * FROM carvis.{TABLE}"], fetch=True) == []
    with pytest.raises(psycopg.Error) as exc:
        as_role(scratch.db_admin, "carvis_app", [f"INSERT INTO carvis.{TABLE} (turn_id, evidence_id, state_version, "
                                                 f"digest) VALUES ('{turn}', gen_random_uuid(), 1, '{DIGEST}')"])
    assert refused(exc) == ("42501", "evidence_references_principal")
    with pytest.raises(psycopg.Error) as exc:
        as_role(scratch.db_admin, "carvis_app", [f"INSERT INTO carvis.{TABLE} (turn_id, evidence_id, state_version, "
                                                 f"digest) VALUES ('{turn}', gen_random_uuid(), 1, '{DIGEST}')"],
                {"app.user_id": people["a"]})
    assert refused(exc) == ("23503", "evidence_references_turn_visible")


@pytest.mark.parametrize("whose", ["other_tenant", "co_member"])
def test_another_users_turn_is_refused_like_a_missing_one(scratch, people, whose):
    """T-EV-5, T-RLS-3 (I-03, I-24, I-30; S-4, S-5): a reference for another workspace's turn, or a shared-workspace
    co-member's turn, is refused by the admit trigger (23503 ``turn_visible``, never the FK, never the same-release
    check) exactly like a missing turn; the other workspace's references are invisible; no principal is 42501."""
    owner, workspace = ("b", None) if whose == "other_tenant" else ("c", people["ws"])
    c = chain(scratch, people, owner, workspace=workspace)
    turn, _ = released_with_refs(scratch, people, owner, c["call"])
    visible = app(scratch, people, "a", f"SELECT count(*) FROM carvis.{TABLE}")[0][0]
    assert visible == (0 if whose == "other_tenant" else 1)
    outcomes = []
    for target in (turn, str(uuid.uuid4())):
        with pytest.raises(psycopg.Error) as exc:
            app(scratch, people, "a", f"INSERT INTO carvis.{TABLE} (turn_id, evidence_id, state_version, digest) "
                                      f"VALUES ('{target}', gen_random_uuid(), 1, '{DIGEST}')", fetch=False)
        outcomes.append((refused(exc), str(exc.value).replace(target, "<id>")))
    assert outcomes[0] == outcomes[1] and outcomes[0][0] == ("23503", "evidence_references_turn_visible")
    with pytest.raises(psycopg.Error) as exc:
        as_role(scratch.db_admin, "carvis_app", [f"INSERT INTO carvis.{TABLE} (turn_id, evidence_id, state_version, "
                                                 f"digest) VALUES ('{turn}', gen_random_uuid(), 1, '{DIGEST}')"],
                {"app.workspace_ids": ctx(people, "a")["app.workspace_ids"]})
    assert refused(exc) == ("42501", "evidence_references_principal")
    assert len(refs(scratch)) == 1
