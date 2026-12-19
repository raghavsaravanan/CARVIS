# ci-shard: db-11
"""M2 source removal: the operators' commands and the register (``brain.updates``, ``brain.register``) at revision 0018, on
real PostgreSQL 16. Built on ``test_b7c_updates.py``: one register per test, and a "restore" puts an earlier copy of the
database in the place of the current one.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

import psycopg
import pytest

from brain import entries, updates
from brain.entries import Refused
from db.roles import LOADER_ROLE, PUBLISHER_ROLE, REVIEWER_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch_database  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, ok, run_alembic
from tests.test_b7a2_decisions import ADMIT, PUBLISHER, REVIEWER
from tests.test_b7b_entries import as_json, entry_of
from tests.test_b7c_updates import LOADER, Desk

HEAD = "0018_source_removal"


@pytest.fixture(scope="module")
def empty_database(admin_url):  # noqa: F811
    yield from scratch_database(admin_url)


@pytest.fixture(scope="module")
def start(empty_database):
    """As ``test_b7c_updates.start``, at 0018."""
    database = empty_database
    migrator = database.login(MIGRATOR, "CREATEROLE")
    _sql(database.admin, f"ALTER DATABASE {database.database} OWNER TO {MIGRATOR}")
    ok(run_alembic(migrator, "upgrade", HEAD))
    urls = {REVIEWER: database.login(REVIEWER), PUBLISHER: database.login(PUBLISHER), LOADER: database.login(LOADER)}
    _sql(migrator, f"GRANT {REVIEWER_ROLE} TO {REVIEWER} WITH INHERIT TRUE, SET FALSE",
         f"GRANT {PUBLISHER_ROLE} TO {PUBLISHER} WITH INHERIT TRUE, SET FALSE",
         f"GRANT {LOADER_ROLE} TO {LOADER} WITH INHERIT FALSE, SET TRUE")
    with psycopg.connect(database.db_admin) as conn:
        admit = conn.execute("SELECT pg_get_functiondef(%s::regprocedure)", (ADMIT,)).fetchone()[0]
        conn.execute(admit.replace("pg_sleep(30)", "pg_sleep(0)"))
        user, shop = uuid.uuid4(), uuid.uuid4()
        conn.execute("INSERT INTO carvis.users (id, auth_issuer, auth_subject) VALUES (%s, 'i', 's')", (user,))
        conn.execute("INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES (%s, 'shop', 'S', true)", (shop,))
        conn.execute("INSERT INTO carvis.memberships VALUES (%s, %s, 'owner')", (shop, user))
        scope = entries.new_id()
        conn.execute("INSERT INTO carvis.brain_scopes (id, kind, workspace_id, synthetic) VALUES (%s, 'workspace', %s, true)",
                     (scope, shop))
    clean = f"{database.database}_clean"
    _sql(database.admin, f"CREATE DATABASE {clean} TEMPLATE {database.database}")
    yield database, urls, scope, clean
    for (name,) in _sql(database.admin, f"SELECT datname FROM pg_database WHERE datname LIKE '{database.database}\\_%'",
                        fetch=True):
        _sql(database.admin, f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
def desk(start, tmp_path, monkeypatch, capsys):
    database, urls, scope, clean = start
    desk = Desk(database, urls, scope, tmp_path, monkeypatch, capsys)
    desk.restore(clean)
    return desk


def loaded(desk, entry=None) -> tuple[str, list[str]]:
    entry = entry or entry_of(scope=desk.scope)
    desk.entry = entry
    return str(entry.document.id), desk.load(entry)


def fragments(desk, document) -> list:
    return desk.rows("SELECT f.original_text FROM carvis.source_fragments AS f JOIN carvis.document_revisions AS v "
                     "ON v.id = f.revision_id WHERE v.document_id = %s", document)


def test_a_restore_from_before_the_end_is_erased_again_by_replay(desk):
    document, records = loaded(desk)
    desk.window(*(("verify", r) for r in records))
    copy = desk.backup()
    desk.window(("end_rights", document))
    assert set(fragments(desk, document)) == {(None,)} and "PROBLEM" not in desk.run("check")
    desk.restore(copy)
    assert None not in {t for t, in fragments(desk, document)}  # the text is back, but no pin fits
    assert "the database lacks update" in desk.run("check", code=1)
    assert "lacks" in desk.run("pin", code=1)
    desk.run("replay")
    assert set(fragments(desk, document)) == {(None,)}
    assert "PROBLEM" not in desk.run("check")


def test_the_register_keeps_the_file_until_no_backup_needs_it(desk, monkeypatch):
    document, records = loaded(desk)
    before_end = desk.backup()
    desk.window(("end_rights", document))
    item = next(i for i in desk.register.items() if i.type == "entry")
    path = desk.register.files / f"{item.sha256}.json"
    assert "waits until" in desk.run("erase") and path.exists() and "PROBLEM" not in desk.run("check")
    later = updates._now() + timedelta(days=updates.BACKUP_DAYS + 1, minutes=1)
    monkeypatch.setattr(updates, "_now", lambda: later)
    assert "run `erase`" in desk.run("check", code=1)
    monkeypatch.setenv(updates.BACKUP_DAYS_ENV, "30")  # a longer life of the backups: it waits again
    assert "waits until" in desk.run("erase") and path.exists()
    monkeypatch.setenv(updates.BACKUP_DAYS_ENV, "x")
    assert "CARVIS_BACKUP_DAYS" in desk.run("erase", code=2)
    monkeypatch.delenv(updates.BACKUP_DAYS_ENV)
    assert f"erased {item.name}" in desk.run("erase")
    assert not path.exists() and desk.register.is_erased(item) and "nothing to erase" in desk.run("erase")
    out = desk.run("check")
    assert "PROBLEM" not in out and "nothing is missing" in desk.run("replay")
    assert "erased: the right to it has ended" in desk.run("review", records[0])
    with pytest.raises(Exception, match="was erased"):
        desk.register.read(item)
    # The database restored from before the end: the rows are there, so replay needs no file, and erases again.
    desk.restore(before_end)
    desk.run("replay")
    assert set(fragments(desk, document)) == {(None,)} and "PROBLEM" not in desk.run("check")
    assert "the right to this document has ended" in desk.run("load", desk.file(as_json(desk.entry)), code=1)


def test_the_register_keeps_the_file_while_the_database_holds_text(desk, monkeypatch):
    """Past the wait, a file still stays while the database holds text of its document (it is the proof of what to erase)."""
    document, _ = loaded(desk)
    desk.window(("end_rights", document))
    item = next(i for i in desk.register.items() if i.type == "entry")
    with psycopg.connect(desk.database.db_admin) as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("UPDATE carvis.source_documents SET title = 'T' WHERE id = %s", (document,))
    later = updates._now() + timedelta(days=updates.BACKUP_DAYS + 1, minutes=1)
    monkeypatch.setattr(updates, "_now", lambda: later)
    assert "waits until" in desk.run("erase")
    assert (desk.register.files / f"{item.sha256}.json").exists() and not desk.register.is_erased(item)


def test_the_database_refuses_an_ended_document_without_the_register(desk):
    document, _ = loaded(desk)
    desk.window(("end_rights", document))
    with pytest.raises(Refused, match="the stored row differs|brain_source_ended"):
        entries.load(desk.entry)


def test_check_finds_text_that_stayed_and_a_changed_erased_record(desk):
    document, records = loaded(desk)
    desk.window(("end_rights", document))
    with psycopg.connect(desk.database.db_admin) as conn:
        conn.execute("SET LOCAL session_replication_role = replica")  # the guard is off: only a superuser can do this
        conn.execute("UPDATE carvis.evidence_records SET year_to = year_to + 1 WHERE id = %s", (records[0],))
        conn.execute("UPDATE carvis.source_documents SET title = 'T' WHERE id = %s", (document,))
    out = desk.run("check", code=1)
    assert f"record {records[0]}: year_to differs from the erased content" in out
    assert f"still holds text of document {document}" in out


def test_a_recovery_ends_the_right_again_and_erases(desk):
    """Case 12 and 15 with the erasure: after a restore, ``recover`` names every document whose right ended according to the
    register, and the text that came back with the restore goes."""
    document, records = loaded(desk)
    copy = desk.backup()
    desk.window(("end_rights", document))
    desk.restore(copy)
    assert None not in {t for t, in fragments(desk, document)}
    desk.run("recover", desk.file({"schema": "carvis-given-up/1", "given_up": []}), "--pin-removed")
    assert set(fragments(desk, document)) == {(None,)}
    assert {s for _, s, _ in desk.states().values()} == {"withdrawn"}
    assert "PROBLEM" not in desk.run("check")
