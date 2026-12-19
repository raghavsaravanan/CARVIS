# ci-shard: db-10
"""M2 source removal: the erasure of an ended document, on real PostgreSQL 16 at revision 0018.

Decisions are made by the operators' logins of ``test_b7a2_decisions.py`` and questions asked through the answer transaction
of ``test_b7e_answer_path.py``. The wait of 30 seconds is replaced by none. The operators' commands and the register are in
``test_source_removal_commands.py``.
"""
from __future__ import annotations

import json
import uuid

import psycopg
import pytest

from tests.test_b1_migrations import _sql, admin_url, scratch_database  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, ok, run_alembic
from tests.test_b7a2_decisions import PUBLISHER, REVIEWER, ROLES, Brain
from tests.test_b7a_knowledge import FRAGMENT, GLOBAL, REVISION, add_source, refuses
from tests.test_b7d_scope import Shelf
from tests.test_b7e_answer_path import Desk, close

HEAD = "0018_source_removal"
ERASED_KEYS = {"schema", "kind", "subject", "applicability", "unresolved", "requires", "source"}
QUESTION = "lug nut torque for installation"


@pytest.fixture(scope="module")
def empty_database(admin_url):  # noqa: F811
    yield from scratch_database(admin_url)


@pytest.fixture(scope="module")
def shared(empty_database):
    """As ``test_b7a2_decisions.shared``, at 0018."""
    database = empty_database
    migrator = database.login(MIGRATOR, "CREATEROLE")
    _sql(database.admin, f"ALTER DATABASE {database.database} OWNER TO {MIGRATOR}")
    ok(run_alembic(migrator, "upgrade", HEAD))
    urls = {}
    for login, roles in ROLES.items():
        urls[login] = database.login(login)
        for role in roles:
            _sql(migrator, f"GRANT {role} TO {login} WITH INHERIT TRUE, SET FALSE")
    p = {"scope": {"global": GLOBAL}, "source": {}}
    with psycopg.connect(database.db_admin) as conn:
        for who in "ab":
            p[who] = str(uuid.uuid4())
            conn.execute("INSERT INTO carvis.users (id, auth_issuer, auth_subject) VALUES (%s, 'i', %s)", (p[who], who))
        for shop, owner in (("sim", "a"), ("sim2", "b")):
            p[shop] = str(uuid.uuid4())
            conn.execute("INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES (%s, 'shop', 'S', true)", (p[shop],))
            conn.execute("INSERT INTO carvis.memberships VALUES (%s, %s, 'owner')", (p[shop], p[owner]))
            p["scope"][shop] = str(conn.execute("INSERT INTO carvis.brain_scopes (kind, workspace_id, synthetic) VALUES "
                                                "('workspace', %s, true) RETURNING id", (p[shop],)).fetchone()[0])
            p["source"][shop] = add_source(conn, p["scope"][shop], True)
    brain = Brain(database, {**urls, MIGRATOR: migrator}, p)
    yield brain
    brain.close()


@pytest.fixture
def brain(shared):
    shared.wait(0)
    yield shared
    shared.wait(0)


def end(brain, document) -> None:  # noqa: F811
    brain.apply(REVIEWER, {"decision": "end_rights", "document": str(document)})


def source(shelf, section=None) -> dict:
    """Another document in the shelf's scope; its second fragment has a section and a locator."""
    with psycopg.connect(shelf.brain.url) as conn:
        made = add_source(conn, shelf.scope, True)
        if section:
            made["fragment_ids"].append(str(conn.execute(
                "INSERT INTO carvis.source_fragments (revision_id, kind, original_text, section, locator, parser, parser_version) "
                "VALUES (%s, 'text', 'Torque the wheel nut to 103 N·m', %s, 'p. 7', 'test', '1') RETURNING id",
                (made["revision_id"], section)).fetchone()[0]))
    return made


def text_of(brain, document) -> dict:  # noqa: F811
    """Everything of a document that can hold its words, and what must stay."""
    rows = brain.rows
    return {
        "document": rows("SELECT title, publisher, provenance FROM carvis.source_documents WHERE id = %s", document),
        "labels": rows("SELECT label FROM carvis.document_revisions WHERE document_id = %s", document),
        "fragments": rows("SELECT f.original_text, f.section, f.locator FROM carvis.source_fragments AS f "
                          "JOIN carvis.document_revisions AS v ON v.id = f.revision_id WHERE v.document_id = %s "
                          "ORDER BY f.id", document),
        "records": rows("SELECT r.id, r.content, r.procedure_key FROM carvis.evidence_records AS r "
                        "JOIN carvis.document_revisions AS v ON v.id = r.revision_id WHERE v.document_id = %s ORDER BY r.id",
                        document)}


def kept_of(brain, document) -> dict:  # noqa: F811
    rows = brain.rows
    return {
        "documents": rows("SELECT to_jsonb(d) - ARRAY['title', 'publisher', 'provenance'] FROM carvis.source_documents AS d "
                          "WHERE id = %s", document),
        "rights": rows("SELECT to_jsonb(r) FROM carvis.source_rights AS r WHERE document_id = %s", document),
        "revisions": rows("SELECT to_jsonb(v) - 'label' FROM carvis.document_revisions AS v WHERE document_id = %s", document),
        "fragments": rows("SELECT to_jsonb(f) - ARRAY['original_text', 'section', 'locator'] FROM carvis.source_fragments AS f "
                          "JOIN carvis.document_revisions AS v ON v.id = f.revision_id WHERE v.document_id = %s ORDER BY f.id",
                          document),
        "records": rows("SELECT to_jsonb(r) - ARRAY['content', 'procedure_key'] FROM carvis.evidence_records AS r "
                        "JOIN carvis.document_revisions AS v ON v.id = r.revision_id WHERE v.document_id = %s ORDER BY r.id",
                        document),
        "links": rows("SELECT x.* FROM carvis.evidence_dependencies AS x JOIN carvis.evidence_records AS r ON r.id = x.record_id "
                      "JOIN carvis.document_revisions AS v ON v.id = r.revision_id WHERE v.document_id = %s "
                      "ORDER BY 1, 2", document),
        "citations": rows("SELECT e.* FROM carvis.evidence_references AS e ORDER BY e.id")}


def assert_erased(brain, document) -> None:  # noqa: F811
    found = text_of(brain, document)
    assert found["document"] == [(None, None, None)] and set(found["labels"]) == {(None,)}
    assert found["fragments"] and set(found["fragments"]) == {(None, None, None)}
    for _, content, key in found["records"]:
        value = json.loads(content)
        assert set(value) == ERASED_KEYS and value["schema"] == "carvis-erased/1"
        assert set(value["source"]) == {"revision_id", "fragment_ids"}
        assert all(set(r) == {"evidence_id", "role"} for r in value["requires"])
        assert "Wheel" not in content and "N·m" not in content and "Fit" not in content
        assert key is None or (key.startswith("erased:") and "wheels" not in key)


# --- the erasure ------------------------------------------------------------------------------------------------------

def test_end_rights_erases_every_place_and_keeps_the_rest(brain):
    """The document's text, its records' words (pending ones too), the procedure key and every answer that cites a record
    of it go; IDs, digests, derived columns, dependencies, decisions, citations and the rights row stay."""
    close(brain)
    shelf = Shelf(brain)
    a = source(shelf, section="Wheels")
    spec = shelf.add(source=a)
    step = shelf.add("pending", kind="procedure_step", source=a)
    shelf.add("pending", kind="procedure", source=a, requires=[(str(step), "step")])
    shelf.add("verified", kind="warning", source=a, requires=[(str(spec), "value")], body={"text": "Not above {value:1}"})
    close(brain)
    elsewhere = Shelf(brain)  # an answer in another shop, from another document
    elsewhere.add()
    close(brain)
    here, there = Desk(shelf), Desk(elsewhere)
    assert here.run(lambda d: d.ask()).status == "answered" and there.run(lambda d: d.ask()).status == "answered"
    kept, other = kept_of(brain, a["document"]), text_of(brain, elsewhere.source["document"])
    answer_there = there.turn()
    decisions = brain.rows("SELECT * FROM carvis.brain_decisions ORDER BY record_id, version")

    end(brain, a["document"])
    assert_erased(brain, a["document"])
    assert kept_of(brain, a["document"]) == kept
    keys = {key for _, _, key in text_of(brain, a["document"])["records"] if key}
    assert len(keys) == 1  # still one procedure of one revision
    after = brain.rows("SELECT * FROM carvis.brain_decisions ORDER BY record_id, version")
    assert set(decisions) <= set(after)
    assert {(state, reason) for _, state, reason in (brain.state(str(r)) for r, _, _ in text_of(brain, a["document"])["records"])} \
        == {("withdrawn", "rights")}
    outcome, refusal, answer, question, _ = here.turn()
    assert (outcome, answer, question) == ("answered", None, QUESTION)
    assert there.turn() == answer_there and text_of(brain, elsewhere.source["document"]) == other
    close(brain)
    assert here.run(lambda d: d.ask()).status == "unsupported"


def test_withdraw_first(brain):
    """Erasure refuses while a record of the document is not withdrawn, and a Brain row of a live document is never
    changed, also not by the superuser."""
    close(brain)
    shelf = Shelf(brain)
    record = shelf.add()
    number = brain.newest()[0]
    with psycopg.connect(brain.url) as conn:
        refuses(conn, "brain_erase_withdrawn", "INSERT INTO carvis.brain_ended_documents VALUES (%s, %s)",
                (shelf.source["document"], number))
        refuses(conn, "brain_immutable", "UPDATE carvis.source_fragments SET original_text = NULL WHERE id = %s",
                (shelf.source["fragment_ids"][0],))
        refuses(conn, "brain_immutable", "UPDATE carvis.evidence_records SET content = carvis.brain_erased(content) "
                                         "WHERE id = %s", (record,))
    assert text_of(brain, shelf.source["document"])["fragments"] == [("x", None, None)]


def test_the_guard_admits_only_the_erasure(brain):
    close(brain)
    shelf = Shelf(brain)
    record = shelf.add("pending", kind="procedure_step")
    end(brain, shelf.source["document"])
    fragment, document = shelf.source["fragment_ids"][0], shelf.source["document"]
    with psycopg.connect(brain.url) as conn:
        for statement, params in (
                ("UPDATE carvis.source_fragments SET original_text = 'x' WHERE id = %s", fragment),
                ("UPDATE carvis.source_fragments SET page = 2 WHERE id = %s", fragment),
                ("UPDATE carvis.source_documents SET title = 'T' WHERE id = %s", document),
                ("UPDATE carvis.source_documents SET doc_type = 'specification_table' WHERE id = %s", document),
                ("UPDATE carvis.document_revisions SET label = '2' WHERE document_id = %s", document),
                ("UPDATE carvis.evidence_records SET procedure_key = 'wheels' WHERE id = %s", record),
                ("UPDATE carvis.evidence_records SET year_to = 2023 WHERE id = %s", record),
                ("UPDATE carvis.evidence_records SET content = '{}' WHERE id = %s", record),
                ("DELETE FROM carvis.source_fragments WHERE id = %s", fragment),
                ("DELETE FROM carvis.evidence_records WHERE id = %s", record)):
            refuses(conn, "brain_immutable", statement, (params,))
        refuses(conn, "brain_immutable", "TRUNCATE carvis.source_fragments CASCADE")
        # The same erased row again changes nothing, and is admitted.
        conn.execute("UPDATE carvis.source_fragments SET original_text = NULL WHERE id = %s", (fragment,))
        conn.execute("UPDATE carvis.evidence_records SET content = content WHERE id = %s", (record,))
        conn.rollback()
    for login in (REVIEWER, PUBLISHER):  # no deciding login may change a row itself
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            brain.connection(login).execute("UPDATE carvis.source_fragments SET original_text = NULL WHERE id = %s", (fragment,))
    assert_erased(brain, document)


def test_an_ended_document_is_never_stored_again(brain):
    close(brain)
    shelf = Shelf(brain)
    shelf.add("pending")
    document, revision = shelf.source["document"], shelf.source["revision_id"]
    end(brain, document)
    lost = str(uuid.uuid4())  # a document that a recovery lost: only its end is known
    with psycopg.connect(brain.url, autocommit=True) as conn:
        conn.execute("INSERT INTO carvis.brain_ended_documents VALUES (%s, %s)", (lost, brain.newest()[0]))
    with psycopg.connect(brain.url) as conn:
        refuses(conn, "brain_source_ended", FRAGMENT, (revision, "y"))
        refuses(conn, "brain_source_ended", REVISION, (document, "2", "b" * 64))
        refuses(conn, "brain_source_ended", "INSERT INTO carvis.evidence_records (scope_id, content) VALUES (%s, %s)",
                (shelf.scope, shelf.text()))
        refuses(conn, "brain_source_ended", "INSERT INTO carvis.source_documents (id, scope_id, synthetic, title, publisher, "
                                            "doc_type, provenance) VALUES (%s, %s, true, 'T', 'P', 'service_manual', 't')",
                (lost, shelf.scope))
        live = Shelf(brain).source  # and a source row comes with its text
        refuses(conn, "brain_source_text", FRAGMENT, (live["revision_id"], None))
        refuses(conn, "brain_source_text", REVISION, (live["document"], None, "c" * 64))
        refuses(conn, "brain_source_text", "INSERT INTO carvis.source_documents (scope_id, synthetic, title, publisher, "
                                           "doc_type, provenance) VALUES (%s, true, NULL, 'P', 'service_manual', 't')",
                (shelf.scope,))


@pytest.mark.parametrize("drift", [
    "ALTER POLICY source_fragments_keeper_read ON carvis.source_fragments USING (page IS NOT NULL)",
    "ALTER POLICY turns_keeper_erase ON carvis.turns USING (outcome = 'answered')",
    "CREATE POLICY narrow ON carvis.turns AS RESTRICTIVE FOR SELECT TO carvis_keeper USING (outcome = 'answered')",
    "CREATE POLICY narrow ON carvis.evidence_records AS RESTRICTIVE FOR ALL TO PUBLIC USING (true)",
    "DROP POLICY evidence_references_keeper_read ON carvis.evidence_references",
    # A policy reaches the keeper through a role it is a member of, too.
    "CREATE ROLE sr_narrow NOLOGIN; GRANT sr_narrow TO carvis_keeper; "
    "CREATE POLICY narrow ON carvis.turns AS RESTRICTIVE FOR UPDATE TO sr_narrow USING (false)"])
def test_the_erasing_role_sees_every_row_or_refuses(brain, drift):
    close(brain)
    shelf = Shelf(brain)
    shelf.add()
    before = text_of(brain, shelf.source["document"])
    undo = {"ALTER POLICY source_fragments_keeper_read": "ALTER POLICY source_fragments_keeper_read ON carvis.source_fragments "
                                                        "USING (true)",
            "ALTER POLICY turns_keeper_erase": "ALTER POLICY turns_keeper_erase ON carvis.turns USING (true)",
            "CREATE POLICY narrow ON carvis.turns": "DROP POLICY narrow ON carvis.turns",
            "CREATE POLICY narrow ON carvis.evidence_records": "DROP POLICY narrow ON carvis.evidence_records",
            "CREATE ROLE sr_narrow": "DROP POLICY narrow ON carvis.turns; DROP ROLE sr_narrow",
            "DROP POLICY": "CREATE POLICY evidence_references_keeper_read ON carvis.evidence_references FOR SELECT "
                           "TO carvis_keeper USING (true)"}
    brain.connection().execute(drift)
    try:
        brain.open()
        found = brain.outcome(REVIEWER, brain.text("apply", decisions=[
            {"decision": "end_rights", "document": shelf.source["document"]}]))
    finally:
        brain.connection().execute(next(v for k, v in undo.items() if drift.startswith(k)))
    assert found == "brain_erase_sight"
    assert text_of(brain, shelf.source["document"]) == before


def _without_erasure(brain, document) -> None:  # noqa: F811
    """End the right with the erasure switched off, so the state before it can be asked about."""
    brain.connection().execute("ALTER TABLE carvis.brain_ended_documents DISABLE TRIGGER brain_ended_documents_erase")
    try:
        end(brain, document)
    finally:
        brain.connection().execute("ALTER TABLE carvis.brain_ended_documents ENABLE TRIGGER brain_ended_documents_erase")


@pytest.mark.parametrize("case, expected", [
    ("removed beside a published value", "answered"),
    ("a quarantined record of another document", "unverified"),
    ("a warning that requires a value of the ended document", "incomplete")])
def test_erasure_changes_no_outcome(brain, case, expected):
    """What blocks before the erasure blocks after it, and what is answered stays answered, word for word: the erasure changes
    no state, no class and no column that finds a record."""
    close(brain)
    shelf = Shelf(brain)
    ended = source(shelf)
    removed = shelf.add(source=ended, value=90) if case != "a warning that requires a value of the ended document" else None
    if case == "removed beside a published value":
        shelf.add()
    elif case == "a quarantined record of another document":
        shelf.add()
        shelf.add("quarantined", value=103, axle="front")
    else:
        value = shelf.add(source=ended, value=103, axle="front")
        shelf.add()
        shelf.add(kind="warning", requires=[(str(value), "value")], body={"text": "Not above {value:1}"})
    _without_erasure(brain, ended["document"])
    assert removed is None or brain.state(str(removed))[1:] == ("withdrawn", "rights")
    before = Desk(shelf).run(lambda d: d.ask())
    brain.rows("SELECT carvis.brain_erase(%s)", ended["document"])
    assert_erased(brain, ended["document"])
    after = Desk(shelf).run(lambda d: d.ask())
    assert (before.status, before.text) == (after.status, after.text) and after.status == expected, case
