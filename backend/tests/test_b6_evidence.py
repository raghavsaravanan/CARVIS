# ci-shard: db-2
"""M2 B6a: the evidence-reference rules of migration 0008 on real PostgreSQL 16 (the release rule, links, other DML
paths, the N-8 composition and the indexes).

Split from ``test_b6_migration.py`` (same helpers) to balance the CI database shards. Each test names the B6 design's
test ID and invariant rows. Statements run as ``carvis_app`` with a tenant context, as ``carvis_worker``, or as the
superuser only where a row says so (the owner channel). Same server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

import types
import uuid

import psycopg
import pytest

from conversation_store import store as cs
from tests.test_b1_migrations import admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b4_migration import (add_turn, admin, app, chain, login, people, refused,  # noqa: F401
                                     tenant_connection)
from tests.test_b6_migration import (B4_READ_POLICIES, DIGEST, TABLE, app_select_policies,  # noqa: F401
                                     as_superuser_then_app, ref_in, refs,
                                     released_with_refs, tenant_only_policies, turn_in)

HEAD = "0010_transcript_isolation"


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    return migrator


# --- the release rule (T-EV-2, T-EV-3, T-EV-4, T-EV-10; I-21, I-22, I-32) -----------------------------------------

def test_references_in_the_turns_transaction_inside_savepoints_are_admitted(scratch, people):
    """T-EV-2a (I-21; S-3, S-6): the turn in one SAVEPOINT and its reference in another, same top-level transaction:
    admitted, with every link and the time derived."""
    c = chain(scratch, people, "a")
    with tenant_connection(scratch, people, "a") as conn:
        with conn.transaction():
            turn = turn_in(conn, c["call"])
        with conn.transaction():
            ref_in(conn, turn, version=0)
        stamp = conn.execute("SELECT created_xact = pg_current_xact_id(), created_at = now() FROM carvis.turns "
                             "WHERE id = %s", (turn,)).fetchone()
    assert stamp == (True, True)
    rows = refs(scratch)
    assert [(r[0], r[1], r[3], r[4], r[5]) for r in rows] == [(turn, 1, 0, people["wa"], c["conversation"])]


def test_a_later_transaction_cannot_append_a_reference(scratch, people):
    """T-EV-2b (I-21, I-22): the turn's owner, in a later transaction, is refused (55000 same_release)."""
    c = chain(scratch, people, "a")
    turn, _ = released_with_refs(scratch, people, "a", c["call"])
    with pytest.raises(psycopg.Error) as exc:
        with tenant_connection(scratch, people, "a") as conn:
            ref_in(conn, turn)
    assert refused(exc) == ("55000", "evidence_references_same_release")
    assert len(refs(scratch)) == 1


def test_a_restore_collision_on_the_stamp_is_refused_by_the_time(scratch, people):
    """T-EV-2d (I-21; F-1): the owner gives an old turn the current transaction's stamp (as a logical restore could
    let a session reach); the time witness still refuses."""
    c = chain(scratch, people, "a")
    old = add_turn(scratch, people, "a", c["call"])

    with pytest.raises(psycopg.Error) as exc:
        as_superuser_then_app(scratch, people, "a", [
            f"UPDATE carvis.turns SET created_xact = pg_current_xact_id() WHERE id = '{old}'"],
            lambda conn: ref_in(conn, old))
    assert refused(exc) == ("55000", "evidence_references_same_release")


def test_a_null_stamp_with_the_current_time_is_refused(scratch, people):
    """T-EV-2e (I-21): in the turn's own transaction the owner clears its stamp; ``created_at = now()`` alone does not
    admit (the NULL comparison is not a match)."""
    c = chain(scratch, people, "a")

    def steps(conn):
        turn = turn_in(conn, c["call"])
        conn.execute("RESET ROLE")
        conn.execute("UPDATE carvis.turns SET created_xact = NULL WHERE id = %s", (turn,))
        conn.execute("SET LOCAL ROLE carvis_app")
        assert conn.execute("SELECT created_at = now() FROM carvis.turns WHERE id = %s", (turn,)).fetchone() == (True,)
        ref_in(conn, turn)

    with pytest.raises(psycopg.Error) as exc:
        as_superuser_then_app(scratch, people, "a", [], steps)
    assert refused(exc) == ("55000", "evidence_references_same_release")


def test_the_current_time_on_an_old_stamp_is_refused_by_the_stamp(scratch, people):
    """T-EV-2f (I-21): the owner sets an old turn's ``created_at`` to this transaction's ``now()`` (a later transaction
    with the same start time cannot be staged otherwise); the stamp witness refuses."""
    c = chain(scratch, people, "a")
    old = add_turn(scratch, people, "a", c["call"])
    assert admin(scratch, f"SELECT created_xact IS NOT NULL FROM carvis.turns WHERE id = '{old}'") == [(True,)]

    with pytest.raises(psycopg.Error) as exc:
        as_superuser_then_app(scratch, people, "a", [
            f"UPDATE carvis.turns SET created_at = now() WHERE id = '{old}'"], lambda conn: ref_in(conn, old))
    assert refused(exc) == ("55000", "evidence_references_same_release")


def test_ordinals_are_derived_in_insertion_order(scratch, people):
    """T-EV-3 (I-21, I-24; S-8): three references get ordinals 1, 2, 3 in the order given; every derived column is
    refused when supplied."""
    c = chain(scratch, people, "a")
    turn, evidence = released_with_refs(scratch, people, "a", c["call"], count=3)
    assert [(r[1], r[2]) for r in refs(scratch)] == [(1, evidence[0]), (2, evidence[1]), (3, evidence[2])]
    for column, value in (("ordinal", "1"), ("id", "gen_random_uuid()"), ("workspace_id", f"'{people['wa']}'"),
                          ("conversation_id", f"'{c['conversation']}'"), ("created_at", "now()")):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app(scratch, people, "a", f"INSERT INTO carvis.{TABLE} (turn_id, evidence_id, state_version, digest, "
                                      f"{column}) VALUES ('{turn}', gen_random_uuid(), 1, '{DIGEST}', {value})",
                fetch=False)


@pytest.mark.parametrize("role", ["carvis_app", "carvis_worker"])
def test_references_cannot_be_changed_or_removed(scratch, people, role):
    """T-EV-4 (I-22): UPDATE, DELETE and TRUNCATE are denied to the runtime roles."""
    c = chain(scratch, people, "a")
    released_with_refs(scratch, people, "a", c["call"])
    for statement in (f"UPDATE carvis.{TABLE} SET state_version = 9", f"DELETE FROM carvis.{TABLE}",
                      f"TRUNCATE carvis.{TABLE}"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app(scratch, people, "a", statement, fetch=False, role=role)
    assert [r[3] for r in refs(scratch)] == [1]


WITNESS_STATEMENTS = (
    "INSERT INTO carvis.turns (call_id, tool_call_id, outcome, created_xact) VALUES ('{call}', 'x', 'answered', "
    "pg_current_xact_id())",
    "INSERT INTO carvis.turns (call_id, tool_call_id, outcome, created_at) VALUES ('{call}', 'x', 'answered', now())",
    "MERGE INTO carvis.turns AS t USING (SELECT '{call}'::uuid AS v) AS s ON false WHEN NOT MATCHED THEN "
    "INSERT (call_id, tool_call_id, outcome, created_xact) VALUES (s.v, 'm', 'error', pg_current_xact_id())",
    "MERGE INTO carvis.turns AS t USING (SELECT '{call}'::uuid AS v) AS s ON false WHEN NOT MATCHED THEN "
    "INSERT (call_id, tool_call_id, outcome, created_at) VALUES (s.v, 'm', 'error', now())",
    "UPDATE carvis.turns SET created_xact = pg_current_xact_id()",
    "UPDATE carvis.turns SET created_at = now()",
)


def test_the_witnesses_are_never_caller_supplied(scratch, people):
    """T-EV-10 (I-32; S-2): naming either witness in INSERT, MERGE or UPDATE is denied to carvis_app (each statement
    alone, in its own savepoint)."""
    c = chain(scratch, people, "a")
    add_turn(scratch, people, "a", c["call"])
    with tenant_connection(scratch, people, "a") as conn:
        for statement in WITNESS_STATEMENTS:
            with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                conn.execute(statement.format(call=c["call"]))
        conn.rollback()


def test_database_bounds_map_to_invalid_input(scratch, people):
    """T-EV-9 (I-29), second layer: in the turn's own transaction, each CHECK refuses (23514 ``*_value``) and the store
    maps it to ``invalid_input``; the 33rd reference breaks the ordinal bound."""
    c = chain(scratch, people, "a")
    caught = []
    with tenant_connection(scratch, people, "a") as conn:
        turn = turn_in(conn, c["call"])
        for version, digest in ((1, "A" * 64), (1, "a" * 63), (1, "g" * 64), (-1, DIGEST)):
            with pytest.raises(psycopg.errors.CheckViolation) as exc, conn.transaction():
                ref_in(conn, turn, version=version, digest=digest)
            caught.append(exc.value)
        for _ in range(32):
            ref_in(conn, turn)
        with pytest.raises(psycopg.errors.CheckViolation) as exc, conn.transaction():
            ref_in(conn, turn)
        caught.append(exc.value)
        conn.rollback()
    assert [e.diag.constraint_name for e in caught] == [
        f"{TABLE}_digest_value", f"{TABLE}_digest_value", f"{TABLE}_digest_value", f"{TABLE}_state_version_value",
        f"{TABLE}_ordinal_value"]
    assert {cs._refusal(types.SimpleNamespace(orig=e)) for e in caught} == {cs.INVALID_INPUT}


# --- links (T-EV-FK-1, T-EV-FK-2; I-23) ---------------------------------------------------------------------------

def test_composite_link_rejects_a_component_pointing_elsewhere(scratch, people):
    """T-EV-FK-1 (I-23; S-4): with the admit trigger disabled (rolled back), a reference whose workspace,
    conversation or turn points elsewhere is a foreign-key violation; the consistent control row is accepted."""
    a = chain(scratch, people, "a")
    turn = add_turn(scratch, people, "a", a["call"])
    other = chain(scratch, people, "a")  # supersedes a's first conversation, after its turn
    other_turn = add_turn(scratch, people, "a", other["call"])
    b = chain(scratch, people, "b")
    rows = [(people["wa"], a["conversation"], turn),        # control
            (people["wb"], a["conversation"], turn), (people["wa"], other["conversation"], turn),
            (people["wa"], a["conversation"], other_turn), (people["wa"], b["conversation"], turn)]
    statement = (f"INSERT INTO carvis.{TABLE} (workspace_id, conversation_id, turn_id, ordinal, evidence_id, "
                 "state_version, digest) VALUES (%s, %s, %s, %s, gen_random_uuid(), 1, %s)")
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute(f"ALTER TABLE carvis.{TABLE} DISABLE TRIGGER evidence_references_admit")
        for ordinal, row in enumerate(rows, start=1):
            if ordinal == 1:
                with conn.transaction():
                    conn.execute(statement, (*row, ordinal, DIGEST))
                continue
            with pytest.raises(psycopg.errors.ForeignKeyViolation) as exc, conn.transaction():
                conn.execute(statement, (*row, ordinal, DIGEST))
            assert exc.value.diag.constraint_name == f"{TABLE}_turn_fk"
        conn.rollback()
    assert refs(scratch) == []


def test_link_and_value_columns_are_not_null(scratch, people):
    """T-EV-FK-2 (I-23): MATCH SIMPLE would skip a key with a NULL, so every link column is NOT NULL (23502), as are
    the recorded values; each column is tried alone, with the admit trigger disabled (rolled back)."""
    a = chain(scratch, people, "a")
    turn = add_turn(scratch, people, "a", a["call"])
    columns = ("workspace_id", "conversation_id", "turn_id", "evidence_id", "state_version", "digest", "ordinal")
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute(f"ALTER TABLE carvis.{TABLE} DISABLE TRIGGER evidence_references_admit")
        for column in columns:
            values = {"workspace_id": people["wa"], "conversation_id": a["conversation"], "turn_id": turn,
                      "ordinal": 1, "evidence_id": str(uuid.uuid4()), "state_version": 1, "digest": DIGEST}
            values[column] = None
            with pytest.raises(psycopg.errors.NotNullViolation) as exc, conn.transaction():
                conn.execute(f"INSERT INTO carvis.{TABLE} ({', '.join(values)}) "
                             f"VALUES ({', '.join(['%s'] * len(values))})", tuple(values.values()))
            assert exc.value.diag.column_name == column
        conn.rollback()


# --- other DML paths (T-ISO-5; I-30; S-10, S-17) -------------------------------------------------------------------

def test_merge_and_on_conflict_go_through_the_admit_trigger(scratch, people):
    """T-ISO-5 (S-10, S-17): MERGE and INSERT … ON CONFLICT DO NOTHING fire the admit trigger: refused for an old turn,
    admitted (with derived ordinals) in the turn's own transaction."""
    c = chain(scratch, people, "a")
    old = add_turn(scratch, people, "a", c["call"])
    merge = (f"MERGE INTO carvis.{TABLE} AS t USING (SELECT %s::uuid AS v) AS s ON false WHEN NOT MATCHED THEN "
             f"INSERT (turn_id, evidence_id, state_version, digest) VALUES (s.v, gen_random_uuid(), 1, '{DIGEST}')")
    on_conflict = (f"INSERT INTO carvis.{TABLE} (turn_id, evidence_id, state_version, digest) "
                   f"VALUES (%s, gen_random_uuid(), 1, '{DIGEST}') ON CONFLICT DO NOTHING")
    for statement in (merge, on_conflict):
        with pytest.raises(psycopg.Error) as exc:
            with tenant_connection(scratch, people, "a") as conn:
                conn.execute(statement, (old,))
        assert refused(exc) == ("55000", "evidence_references_same_release")
    with tenant_connection(scratch, people, "a") as conn:
        turn = turn_in(conn, c["call"], "t-2")
        conn.execute(merge, (turn,))
        conn.execute(on_conflict, (turn,))
    assert [(r[0], r[1]) for r in refs(scratch)] == [(turn, 1), (turn, 2)]


def test_copy_from_is_refused(scratch, people):
    """T-ISO-5 (S-10): COPY FROM is refused for a role subject to row-level security."""
    c = chain(scratch, people, "a")
    turn = add_turn(scratch, people, "a", c["call"])
    with tenant_connection(scratch, people, "a") as conn:
        with pytest.raises(psycopg.errors.FeatureNotSupported, match="row-level security"):
            with conn.cursor().copy(f"COPY carvis.{TABLE} (turn_id, evidence_id, state_version, digest) "
                                    "FROM STDIN") as copy:
                copy.write_row((turn, str(uuid.uuid4()), 1, DIGEST))


# --- composition with N-8 (T-N8-1, database part; I-30; S-9) -------------------------------------------------------

def test_reference_visibility_follows_turn_visibility(scratch, people):
    """T-N8-1 (section 2.4; S-9): under the owner-only turn policy (M2 B5a) co-member a's direct SELECT returns none of
    c's shared-workspace references, while c, the owner, and carvis_worker still read them; under B4's workspace-wide
    policy a sees them. No change to evidence_references was needed."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    released_with_refs(scratch, people, "c", c["call"], count=2)
    statement = f"SELECT count(*) FROM carvis.{TABLE}"
    assert app(scratch, people, "a", statement) == [(0,)]
    assert app(scratch, people, "a", "SELECT count(*) FROM carvis.turns") == [(0,)]
    assert app(scratch, people, "c", statement) == [(2,)]
    assert app(scratch, people, "a", statement, role="carvis_worker") == [(2,)]
    tenant_only_policies(scratch)
    assert app(scratch, people, "a", statement) == [(2,)]


def test_tenant_only_policies_restores_the_b4_read_shape(scratch, people):
    """Section 2.4 (the T-ISO-2 helper): it removes the user scoping of N-8 (M2 B5a), so co-member a can read c's turns
    directly again."""
    c = chain(scratch, people, "c", workspace=people["ws"])
    add_turn(scratch, people, "c", c["call"])
    assert app_select_policies(scratch) != B4_READ_POLICIES
    assert app(scratch, people, "a", "SELECT count(*) FROM carvis.turns") == [(0,)]
    tenant_only_policies(scratch)
    assert app_select_policies(scratch) == B4_READ_POLICIES
    assert app(scratch, people, "a", "SELECT count(*) FROM carvis.turns") == [(1,)]


# --- index (T-IDX-1; I-36) ----------------------------------------------------------------------------------------

def test_history_reads_use_workspace_leading_indexes(scratch, people):
    """T-IDX-1 (I-36; doc 04 Validation 9): the list statement uses the new (workspace, user, id) index; the reference
    read can use the workspace-leading reference index."""
    from api_v1 import history

    chain(scratch, people, "a")
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL enable_seqscan = off")
        # This file's store predates the synthetic marker (0011); the index choice does not depend on that subquery.
        statement = history.LIST_CONVERSATIONS.replace(history._SIMULATED.format(alias="c"), "false AS simulated")
        assert "w.synthetic" not in statement
        listed = " ".join(r[0] for r in conn.execute(
            "EXPLAIN " + statement.replace(":ws", f"'{people['wa']}'").replace(
                ":u", f"'{people['a']}'").replace(":rows", "26")).fetchall())
        references = " ".join(r[0] for r in conn.execute(
            f"EXPLAIN SELECT ordinal FROM carvis.{TABLE} WHERE workspace_id = '{people['wa']}' "
            f"AND turn_id = '{uuid.uuid4()}' ORDER BY ordinal").fetchall())
    assert "conversations_workspace_user_id_idx" in listed, listed
    assert "evidence_references_" in references, references
