# ci-shard: db-9
"""M2 B7b-1: the role ``carvis_loader``, loading, the synthetic workspace and the owner of every shop, on
real PostgreSQL 16. Each test names the group of the design that it proves (section 6).

``prepared`` is one migrated database for the module: users a, b, c, the real shop ``ws`` of a and the synthetic ``sim`` of a
(both made once), and an operator's login. A loaded entry file has new IDs each time, so tests that commit do not meet. The
migration is tested in ``test_b7b_loader_migration.py``.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid

import psycopg
import pytest

from brain.contracts import digest, parse
from brain.entries import Entry, load, main, new_id, read
from db.catalog import BRAIN_TABLES, LOADER_TABLE_PRIVILEGES
from db.roles import LOADER_ROLE
from tests.test_b1_migrations import BACKEND, PASSWORD, _sql, admin_url, scratch_database  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, ok, run_alembic
from tests.test_b2a_runtime_login import runtime_login
from tests.test_b2b1_identity import ensure, violations
from tests.test_b2c_v1_postgres import RUNTIME
from tests.test_b4_migration import admin
from tests.test_b7a_knowledge import DOCUMENT, GLOBAL, RECORD, RIGHTS, add_source, as_app, content, refuses
from tests.test_b7b_entries import FIRST, SECOND, as_json, dumped, edited, entry_of

HEAD = "0015_knowledge_loader"
OPERATOR = "b1_other"
URL = "CARVIS_LOADER_DATABASE_URL"
ROWS = 1 + 1 + 1 + 4 + 8  # the first draft: document, rights, revision, fragments, records
OFF = "SET LOCAL session_replication_role = replica"


# --- fixtures and helpers --------------------------------------------------------------------------------------------

def operator_login(database) -> str:
    url = database.login(OPERATOR)
    _sql(database.db_admin, f"GRANT {LOADER_ROLE} TO {OPERATOR} WITH INHERIT FALSE, SET TRUE")
    return url


@pytest.fixture(scope="module")
def empty_database(admin_url):  # noqa: F811
    yield from scratch_database(admin_url)


@pytest.fixture(scope="module")
def prepared(empty_database, tmp_path_factory):
    database = empty_database
    migrator_url = database.login(MIGRATOR, "CREATEROLE")
    _sql(database.admin, f"ALTER DATABASE {database.database} OWNER TO {MIGRATOR}")
    ok(run_alembic(migrator_url, "upgrade", HEAD))
    database.migrator, database.runtime = migrator_url, database.login(RUNTIME)
    assert runtime_login(migrator_url, "grant", RUNTIME).returncode == 0
    p = {who: str(ensure(database.runtime, f"user-{who}")[1][0]) for who in "abc"}
    p |= {"w" + who: str(admin(database, "SELECT id FROM carvis.workspaces WHERE personal_owner_user_id = "
                                         f"'{p[who]}'")[0][0]) for who in "abc"}
    database.loader = operator_login(database)
    path = tmp_path_factory.mktemp("b7b") / "sim.json"
    for argv in (("workspace", path, "--new", "--name", "Simulation", "--owner", p["a"]), ("workspace", path)):
        assert command(database.loader, *argv).returncode == 0
    database.workspace = path
    file = json.loads(path.read_bytes())
    with psycopg.connect(database.db_admin) as conn:
        p["ws"], p["scope"] = new_shop(conn, p["a"]), {"global": GLOBAL, "sim": file["scope_id"]}
        p["sim"], p["source"] = file["workspace_id"], {}
        p["scope"]["ws"] = str(conn.execute("INSERT INTO carvis.brain_scopes (kind, workspace_id, synthetic) VALUES "
                                            "('workspace', %s, false) RETURNING id", (p["ws"],)).fetchone()[0])
    database.world = p
    return database


def command(url: str, *argv) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("CARVIS_")} | {URL: url}
    result = subprocess.run([sys.executable, "-m", "brain.entries", *map(str, argv)], cwd=BACKEND, env=env,
                            capture_output=True, text=True, timeout=60)
    assert PASSWORD not in result.stdout + result.stderr
    return result


def new_shop(conn, *owners, role="owner", synthetic=False) -> str:
    shop = str(new_id())
    conn.execute("INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES (%s, 'shop', 'S', %s)", (shop, synthetic))
    for user in owners:
        conn.execute("INSERT INTO carvis.memberships (workspace_id, user_id, role) VALUES (%s, %s, %s)", (shop, user, role))
    return shop


@pytest.fixture
def world(prepared) -> dict:
    return {**prepared.world, "source": {}}


@pytest.fixture
def db(prepared):
    with psycopg.connect(prepared.db_admin) as conn:
        yield conn
        conn.rollback()


@pytest.fixture
def loader(prepared, monkeypatch):
    """In this process ``load`` and ``main`` connect as the operator."""
    monkeypatch.setenv(URL, prepared.loader)
    return prepared


@pytest.fixture
def sim(world) -> Entry:
    """A new entry file of the fixture in the synthetic scope."""
    return entry_of(scope=uuid.UUID(world["scope"]["sim"]))


def stored(database) -> dict[str, set[str]]:
    """Every knowledge row, and every workspace and membership, without the time of its insert."""
    return {table: {str(row[0]) for row in admin(database, f"SELECT to_jsonb(t) - 'created_at' FROM carvis.{table} t")}
            for table in (*BRAIN_TABLES, "workspaces", "memberships")}


def refused_file(tmp_path, capsys, value, command_name="load") -> str:
    path = tmp_path / f"{uuid.uuid4().hex}.json"
    path.write_bytes(dumped(value))
    assert main([command_name, str(path)]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "Wheel nut" not in err and PASSWORD not in err, err
    return err


def waiting(database, count: int) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if admin(database, "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND "
                           "wait_event_type = 'Lock'")[0][0] == count:
            return
        time.sleep(0.02)
    raise AssertionError(f"not {count} blocked transactions")


# --- loading (T-ENT) ---------------------------------------------------------------------------------------------------

def test_the_fixture_loads_once(prepared, world, tmp_path):
    """T-ENT-1: the commands, as an operator runs them, with a login that is a member of the loader only. Every record reads
    back with the digest of its file, and a second load changes nothing."""
    assert admin(prepared, "SELECT r.rolname, a.inherit_option, a.admin_option FROM pg_auth_members a JOIN pg_roles r ON "
                           f"r.oid = a.roleid JOIN pg_roles m ON m.oid = a.member WHERE m.rolname = '{OPERATOR}'") == [
        (LOADER_ROLE, False, False)]
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    scope = ("--scope", world["scope"]["sim"])
    assert command("", "build", FIRST, first, *scope).returncode == 0  # no database
    assert command("", "build", SECOND, second, *scope, "--document", first).returncode == 0
    before = stored(prepared)
    for path, added, there in ((first, ROWS, 0), (first, 0, ROWS), (second, 4, 2), (second, 0, 6)):
        result = command(prepared.loader, "load", path)
        assert (result.returncode, result.stdout) == (0, f"rows added: {added}, already there: {there}\n"), result.stderr
        after = stored(prepared)
        assert (after == before) is (added == 0)
        before = after
    entries = [read(path, Entry)[0] for path in (first, second)]
    for entry in entries:
        rows = admin(prepared, "SELECT id::text, content, digest, synthetic FROM carvis.evidence_records WHERE revision_id = "
                               f"'{entry.revision.id}'")
        assert {row[0]: row[1] for row in rows} == {str(r.id): r.content for r in entry.records}
        assert all(row[2] == digest(row[1]) and row[3] and parse(row[1]) for row in rows)
    assert admin(prepared, "SELECT ordinal, basis FROM carvis.source_rights WHERE document_id = "
                           f"'{entries[0].document.id}'") == [(1, "synthetic")]
    assert admin(prepared, "SELECT count(*) FROM carvis.evidence_dependencies d JOIN carvis.evidence_records r ON r.id = "
                           f"d.record_id WHERE r.revision_id = '{entries[0].revision.id}'") == [(5,)]


def test_what_the_database_refuses_is_named_and_nothing_stays(loader, world, sim, tmp_path, capsys):
    """T-ENT-2: an unknown key, a scope that is real or does not exist, and the one fault that only the stored rows show."""
    before, good = stored(loader), as_json(sim)
    records = [json.loads(record["content"]) for record in good["records"]]
    trim = next(i for i, record in enumerate(records) if "trim" in record["applicability"])
    unknown = edited(records[trim], "applicability.trim", "sim_other")
    cases = [
        (edited(good, f"records.{trim}.content", json.dumps(unknown, sort_keys=True, ensure_ascii=False, separators=(",", ":"))),
         f"evidence_records {good['records'][trim]['id']}: evidence_records_vocabulary"),
        *((edited(good, "document.scope_id", scope), f"source_documents {good['document']['id']}: 42501")
          for scope in (world["scope"]["ws"], GLOBAL, str(new_id()))),
    ]
    for value, message in cases:
        assert message in refused_file(tmp_path, capsys, value)
        assert stored(loader) == before
    # Changed content is another record, with the digest of what it says: the digest is never taken from a file.
    changed = edited(records[trim], "source.row", 9)
    good["records"][trim]["content"] = json.dumps(changed, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    load(Entry.model_validate_json(json.dumps(good)))
    assert admin(loader, f"SELECT digest FROM carvis.evidence_records WHERE id = '{good['records'][trim]['id']}'") == [
        (digest(good["records"][trim]["content"]),)]


@pytest.mark.parametrize("table", [t for t in BRAIN_TABLES if t not in ("brain_scopes", "vocabulary")])
def test_a_failure_at_any_table_adds_nothing(loader, sim, tmp_path, capsys, table):
    """T-ENT-3."""
    before = stored(loader)
    _sql(loader.db_admin, f"ALTER TABLE carvis.{table} ADD CONSTRAINT forced CHECK (false) NOT VALID")
    try:
        assert "forced" in refused_file(tmp_path, capsys, as_json(sim))
        assert stored(loader) == before
    finally:
        _sql(loader.db_admin, f"ALTER TABLE carvis.{table} DROP CONSTRAINT forced")
    assert load(sim)[True] == ROWS


def test_lost_rows_come_back_with_the_same_ids_and_digests(loader, sim):
    """T-ENT-3: rows are lost with everything that refers to them (a foreign key lets nothing else happen); the rights,
    which nothing refers to, also alone."""
    load(sim)
    whole = stored(loader)
    document, revision = sim.document.id, sim.revision.id
    records = f"SELECT id FROM carvis.evidence_records WHERE revision_id = '{revision}'"
    losses = {
        "source_rights": f"document_id = '{document}'",
        "evidence_dependencies": f"record_id IN ({records})", "evidence_records": f"revision_id = '{revision}'",
        "source_fragments": f"revision_id = '{revision}'", "document_revisions": f"id = '{revision}'",
        "source_documents": f"id = '{document}'"}
    order = list(losses)
    for count in range(1, len(order) + 1):
        tables = order[:count]
        _sql(loader.db_admin, "BEGIN", OFF, *(f"DELETE FROM carvis.{t} WHERE {losses[t]}" for t in tables), "COMMIT")
        assert stored(loader) != whole
        done = load(sim)
        assert stored(loader) == whole, tables
        assert done[True] + done[False] == ROWS and (tables == order) is (done[False] == 0)


def test_a_row_that_differs_refuses_the_whole_file(loader, sim, tmp_path, capsys):
    """T-ENT-3: the same ID with other content, and the same unique value under another ID, in each table."""
    load(sim)
    before, good = stored(loader), as_json(sim)
    new = lambda: str(new_id())  # noqa: E731
    differs, held = "the stored row differs", "holds one of its unique values"
    for path, value, message in (
            ("document.title", "Another", f"source_documents {good['document']['id']}: {differs}"),
            ("revision.label", "9", f"document_revisions {good['revision']['id']}: {differs}"),
            ("revision.page_count", ..., differs),
            ("fragments.0.locator", "Another", f"source_fragments {good['fragments'][0]['id']}: {differs}"),
            ("rights.reference", "Another", f"source_rights {good['document']['id']}: the stored rights differ"),
            *((f"rights.{name}", not good["rights"][name], "the stored rights differ")
              for name in ("allow_cloud_parse", "allow_external_model", "allow_excerpt"))):
        assert message in refused_file(tmp_path, capsys, edited(good, path, value))
    last = len(good["records"]) - 1
    assert held in refused_file(tmp_path, capsys, edited(good, f"records.{last}.id", new()))
    other = entry_of(scope=sim.document.scope_id)  # the same draft again: the same label and bytes
    value = as_json(other) | {"document": good["document"]}
    assert f"document_revisions {other.revision.id}: a row" in refused_file(tmp_path, capsys, value)
    changed = json.loads(good["records"][last]["content"])
    changed["body"]["title"] = "Another"
    text = json.dumps(changed, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    assert f"evidence_records {good['records'][last]['id']}: {differs}" in refused_file(
        tmp_path, capsys, edited(good, f"records.{last}.content", text))
    assert stored(loader) == before
    # A later rights decision, which this command does not know, refuses the file too.
    with psycopg.connect(loader.db_admin) as conn:
        conn.execute(RIGHTS, (sim.document.id, "synthetic", True, False))
    assert "the stored rights differ" in refused_file(tmp_path, capsys, good)


@pytest.mark.parametrize("loss", ["nothing", "rights", "everything"])
def test_two_loads_at_once_run_one_after_the_other(loader, sim, loss):
    """T-ENT-3, design review finding 2: without the lock both would find no rights row, and one would fail. Both are first
    held at the lock, so they start together."""
    if loss != "everything":
        load(sim)
    if loss == "rights":
        _sql(loader.db_admin, "BEGIN", OFF, f"DELETE FROM carvis.source_rights WHERE document_id = '{sim.document.id}'", "COMMIT")
    results: list = []

    def run():
        try:
            results.append(load(sim)[True])
        except Exception as error:  # noqa: BLE001 - shown by the assertion below
            results.append(error)
    threads = [threading.Thread(target=run) for _ in range(2)]
    with psycopg.connect(loader.db_admin) as holder:
        holder.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"carvis.entries:{sim.document.id}",))
        for thread in threads:
            thread.start()
        waiting(loader, 2)
    for thread in threads:
        thread.join(30)
    assert sorted(results) == [0, {"nothing": 0, "rights": 1, "everything": ROWS}[loss]], results
    assert admin(loader, f"SELECT count(*) FROM carvis.source_rights WHERE document_id = '{sim.document.id}'") == [(1,)]


def test_a_load_waits_five_seconds_and_no_longer(loader, sim, tmp_path, capsys):
    with psycopg.connect(loader.db_admin) as holder:
        holder.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"carvis.entries:{sim.document.id}",))
        started = time.monotonic()
        assert "database: 55P03" in refused_file(tmp_path, capsys, as_json(sim))
    assert 4 < time.monotonic() - started < 10


def test_a_login_that_is_no_loader_is_refused(prepared, sim, tmp_path):
    path = tmp_path / "e.json"
    path.write_bytes(dumped(as_json(sim)))
    for url in (prepared.runtime, prepared.migrator):
        result = command(url, "load", path)
        assert result.returncode == 1 and "database: 42501" in result.stderr
    assert command("postgresql://nobody:x@127.0.0.1:1/none", "load", path).returncode == 2


# --- the synthetic workspace --------------------------------------------------------------------------------------------

def test_the_workspace_command(loader, world, tmp_path, capsys):
    """Scope, members and workspace together; again: nothing; after a loss: the same IDs; a difference refuses."""
    path = tmp_path / "w.json"
    assert main(["workspace", str(path), "--new", "--name", "Second", "--owner", world["a"], "--member", world["b"]]) == 0
    value = json.loads(path.read_bytes())
    workspace, before = value["workspace_id"], stored(loader)
    capsys.readouterr()

    def create() -> str:
        capsys.readouterr()
        assert main(["workspace", str(path)]) == 0
        return capsys.readouterr().out
    stranger = edited(value, "members.1.user_id", str(new_id()))
    assert "memberships_user_id_fkey" in refused_file(tmp_path, capsys, stranger, "workspace") and stored(loader) == before
    assert create() == "rows added: 4, already there: 0\n" and create() == "rows added: 0, already there: 4\n"
    whole = stored(loader)
    assert admin(loader, f"SELECT kind, synthetic, name FROM carvis.workspaces WHERE id = '{workspace}'") == [
        ("shop", True, "Second")]
    assert violations(loader.db_admin) == []
    _sql(loader.db_admin, "BEGIN", OFF, f"DELETE FROM carvis.memberships WHERE workspace_id = '{workspace}'",
         f"DELETE FROM carvis.brain_scopes WHERE workspace_id = '{workspace}'", "COMMIT")
    assert create() == "rows added: 3, already there: 1\n" and stored(loader) == whole
    for field, new, message in (("name", "Third", "the stored row differs"), ("members.1.role", "admin", "the stored row differs"),
                                ("scope_id", str(new_id()), "holds one of its unique values"),
                                ("workspace_id", world["ws"], f"workspaces {world['ws']}: a row with another ID, or one that"),
                                ("workspace_id", world["sim"], "the stored row differs")):
        assert message in refused_file(tmp_path, capsys, edited(value, field, new), "workspace")
    assert stored(loader) == whole


# --- the role (T-ROLE-1) ------------------------------------------------------------------------------------------------

def test_the_loader_holds_exactly_the_listed_rights(db):
    """Every table of the schema, whatever a later revision adds."""
    tables = [row[0] for row in db.execute("SELECT relname FROM pg_class WHERE relnamespace = 'carvis'::regnamespace AND "
                                           "relkind IN ('r', 'p', 'v', 'm')").fetchall()]
    assert set(tables) > {"users", "vehicles", "conversations", "turns", "workspaces"}
    for table in tables:
        listed = {verb for verb, _ in LOADER_TABLE_PRIVILEGES.get((LOADER_ROLE, table), ())}
        held = {verb for verb in ("SELECT", "INSERT", "UPDATE", "REFERENCES") if db.execute(
            "SELECT has_any_column_privilege(%s, %s, %s)", (LOADER_ROLE, f"carvis.{table}", verb)).fetchone()[0]}
        held |= {verb for verb in ("DELETE", "TRUNCATE", "TRIGGER") if db.execute(
            "SELECT has_table_privilege(%s, %s, %s)", (LOADER_ROLE, f"carvis.{table}", verb)).fetchone()[0]}
        assert held == listed and listed <= {"SELECT", "INSERT"}, table
    assert db.execute("SELECT array_agg(p.proname::text ORDER BY 1) FROM pg_proc p WHERE pronamespace = 'carvis'::regnamespace "
                      "AND has_function_privilege(%s, p.oid, 'EXECUTE')", (LOADER_ROLE,)).fetchone()[0] == ["brain_text_allowed"]


def test_the_loader_adds_nothing_outside_a_synthetic_workspace(db, world):
    """Real scopes, workspaces and their members, and columns that are not its to give."""
    db.execute(f"SET LOCAL ROLE {LOADER_ROLE}")
    shop = "INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES (%s, %s, 'S', %s)"
    scope = "INSERT INTO carvis.brain_scopes (id, kind, workspace_id, synthetic) VALUES (%s, %s, %s, %s)"
    source = DOCUMENT.replace("(scope_id,", "(id, scope_id,").replace("(%s, %s, 'T'", "(%s, %s, %s, 'T'")
    member = "INSERT INTO carvis.memberships (workspace_id, user_id, role) VALUES (%s, %s, 'owner')"
    for statement, params in (
            (shop, (new_id(), "shop", False)), (shop, (new_id(), "personal", True)),
            (scope, (new_id(), "workspace", world["wa"], False)), (scope, (new_id(), "global", None, False)),
            (member, (world["ws"], world["b"])), (member, (world["wb"], world["a"])), (member, (new_id(), world["a"])),
            *((source, (new_id(), world["scope"][where], marker)) for where in ("ws", "global") for marker in (False, True)),
            (source, (new_id(), new_id(), True)),
            ("INSERT INTO carvis.vocabulary (kind, key, label) VALUES ('tool', 'hammer', 'H')", ()),
            ("INSERT INTO carvis.workspaces (id, kind, name, synthetic, created_at) VALUES (%s, 'shop', 'S', true, now())",
             (new_id(),)),
            ("INSERT INTO carvis.evidence_records (scope_id, content, digest) VALUES (%s, '{}', 'x')",
             (world["scope"]["sim"],))):
        refuses(db, "42501", statement, params)
    db.execute(source, (new_id(), world["scope"]["sim"], True))  # so the statement itself is good
    refuses(db, "brain_scopes_workspace_fk", scope, (new_id(), "workspace", world["wb"], True))
    seen = {str(row[0]) for row in db.execute("SELECT id FROM carvis.workspaces").fetchall()}
    assert world["sim"] in seen and not seen & {world["ws"], world["wa"], world["wb"], world["wc"]}
    assert {str(row[0]) for row in db.execute("SELECT workspace_id FROM carvis.memberships").fetchall()} <= seen
    for table in ("workspaces", "memberships", *BRAIN_TABLES):
        refuses(db, "42501", f"DELETE FROM carvis.{table}")
        refuses(db, "42501", f"TRUNCATE carvis.{table}")
    for statement in ("UPDATE carvis.memberships SET role = 'owner'", "UPDATE carvis.workspaces SET name = 'x'",
                      "UPDATE carvis.evidence_records SET content = 'x'", "SELECT 1 FROM carvis.users",
                      "SELECT 1 FROM carvis.vehicles", "SELECT 1 FROM carvis.conversations", "SELECT 1 FROM carvis.turns",
                      "SELECT carvis.uuid_v7()", "SELECT 1 FROM carvis_migrations.alembic_version",
                      "CREATE TABLE carvis.t (a int)"):
        refuses(db, "42501", statement)


@pytest.mark.parametrize("where", ["ws", "global"])
def test_a_real_source_is_out_of_reach_when_real_sources_exist(db, world, where):
    """Design review finding 1. Not the shipped schema: as the source removal package will, the test drops
    ``source_documents_synthetic_only`` and adds a real source. Each statement passes for the superuser, so what refuses the
    loader is its own policy."""
    db.execute("ALTER TABLE carvis.source_documents DROP CONSTRAINT source_documents_synthetic_only")
    db.execute("INSERT INTO carvis.vocabulary (kind, key, label) VALUES ('make', 'acme', 'A'), ('model', 'road', 'R')")
    real = world["source"][where] = add_source(db, world["scope"][where], False)
    scope = world["scope"][where]
    value = db.execute(RECORD + " RETURNING id", (scope, content(world, where))).fetchone()[0]
    procedure = db.execute(RECORD + " RETURNING id", (
        scope, content(world, where, "procedure", [(str(value), "value")]))).fetchone()[0]
    db.execute(OFF)
    db.execute("DELETE FROM carvis.evidence_dependencies WHERE record_id = %s", (procedure,))
    db.execute("SET LOCAL session_replication_role = origin")
    given = "INSERT INTO carvis.{} ({}) VALUES ({})"
    statements = [
        (given.format("source_documents", "id, scope_id, synthetic, title, publisher, doc_type, provenance",
                      "%s, %s, false, 'T', 'P', 'service_manual', 't'"), (new_id(), scope)),
        (RIGHTS, (real["document"], "owned", True, True)),
        (given.format("document_revisions", "id, document_id, label, sha256, media_type", "%s, %s, '2', %s, 'text/plain'"),
         (new_id(), real["document"], "b" * 64)),
        (given.format("source_fragments", "id, revision_id, kind, original_text, parser, parser_version",
                      "%s, %s, 'text', 'x', 't', '1'"), (new_id(), real["revision_id"])),
        (given.format("evidence_records", "id, scope_id, content", "%s, %s, %s"), (new_id(), scope, content(world, where))),
        (given.format("evidence_dependencies", "record_id, ordinal, requires_id, role", "%s, 1, %s, 'value'"),
         (procedure, value))]
    for statement, params in statements:
        with db.transaction(force_rollback=True):
            db.execute(statement, params)
    db.execute(f"SET LOCAL ROLE {LOADER_ROLE}")
    assert db.execute("SELECT count(*) FROM carvis.source_documents WHERE id = %s", (real["document"],)).fetchone() == (1,)
    for statement, params in statements:
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"), db.transaction():
            db.execute(statement, params)


def test_a_dependency_is_only_what_its_record_says(db, world):
    """The loader's right to insert one is the trigger's, which accepts no other row."""
    world["source"]["sim"] = add_source(db, world["scope"]["sim"], True)
    one, two = (db.execute(RECORD + " RETURNING id", (world["scope"]["sim"], content(world))).fetchone()[0] for _ in "12")
    db.execute(f"SET LOCAL ROLE {LOADER_ROLE}")
    refuses(db, "evidence_dependencies_derived", "INSERT INTO carvis.evidence_dependencies (record_id, ordinal, requires_id, "
            "role) VALUES (%s, 1, %s, 'value')", (one, two))


def test_no_server_login_can_load(prepared):
    """``runtime_login``, which readiness runs too, refuses a login that is a member of the loader, in any form."""
    result = runtime_login(prepared.migrator, "grant", OPERATOR)
    assert result.returncode == 1 and "unexpected_membership" in result.stderr
    assert runtime_login(prepared.migrator, "check", RUNTIME).returncode == 0
    try:
        for option in ("INHERIT FALSE, SET TRUE", "INHERIT TRUE, SET FALSE"):
            _sql(prepared.db_admin, f"GRANT {LOADER_ROLE} TO {RUNTIME} WITH {option}")
            result = runtime_login(prepared.migrator, "check", RUNTIME)
            assert result.returncode == 1 and "unexpected_membership" in result.stderr
    finally:
        _sql(prepared.db_admin, f"REVOKE {LOADER_ROLE} FROM {RUNTIME}")
    assert runtime_login(prepared.migrator, "check", RUNTIME).returncode == 0


# --- isolation (T-ISO) ----------------------------------------------------------------------------------------------------

def test_loaded_rows_stay_in_the_synthetic_workspace(loader, world, sim, db):
    load(sim)
    tables = [table for table in BRAIN_TABLES if table not in ("vocabulary", "brain_scopes")]

    def seen(who, workspaces) -> set[int]:
        with db.transaction(force_rollback=True):
            as_app(db, world, who, workspaces)
            scopes = {str(row[0]) for row in db.execute("SELECT id FROM carvis.brain_scopes").fetchall()}
            assert (world["scope"]["sim"] in scopes) is (world["sim"] in workspaces)
            for workspace in (world["ws"], world["sim"]):
                given = {str(row[0]) for row in db.execute("SELECT carvis.brain_scope_ids(%s)", (workspace,)).fetchall()}
                assert given == (set() if workspace not in workspaces else {world["scope"]["sim"]}
                                 if workspace == world["sim"] else {GLOBAL, world["scope"]["ws"]})
            return {db.execute(f"SELECT count({'ordinal' if t in ('source_rights', 'evidence_dependencies') else 'id'}) "
                               f"FROM carvis.{t}").fetchone()[0] for t in tables}
    assert 0 not in seen("a", [world["sim"], world["ws"], world["wa"]])
    assert seen("a", [world["ws"], world["wa"]]) == {0}
    assert seen("b", [world["wb"]]) == {0}


# --- every shop has an owner (T-OWN-1) ------------------------------------------------------------------------------------

def commits(conn) -> None:
    """The check runs at the commit; here its result comes inside the test's own transaction."""
    with conn.transaction():
        conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
        conn.execute("SET CONSTRAINTS ALL DEFERRED")


def ownerless(conn, *statements) -> None:
    with pytest.raises(psycopg.Error) as error, conn.transaction():
        for statement, params in statements:
            conn.execute(statement, params)  # none of them is refused by itself
        commits(conn)
    assert (error.value.sqlstate, error.value.diag.constraint_name) == ("23514", "shop_owner_presence")


LEAVE = "DELETE FROM carvis.memberships WHERE workspace_id = %s AND user_id = %s"
DEMOTE = "UPDATE carvis.memberships SET role = 'admin' WHERE workspace_id = %s AND user_id = %s"


def test_a_shop_without_an_owner_is_refused_at_commit(prepared, db, world):
    a, b = world["a"], world["b"]
    for role in (None, "admin", "member"):
        with pytest.raises(psycopg.Error) as error, psycopg.connect(prepared.db_admin) as conn:
            shop = new_shop(conn, *([a] if role else []), role=role)
        assert error.value.diag.constraint_name == "shop_owner_presence"
        assert admin(prepared, f"SELECT count(*) FROM carvis.workspaces WHERE id = '{shop}'") == [(0,)]
    shop = new_shop(db, a)
    commits(db)
    ownerless(db, (LEAVE, (shop, a)))
    ownerless(db, (DEMOTE, (shop, a)))
    ownerless(db, ("UPDATE carvis.memberships SET workspace_id = %s WHERE workspace_id = %s", (new_shop(db, b), shop)))
    # Replaced within one transaction, in either order; then another owner leaves.
    db.execute(LEAVE, (shop, a))
    db.execute("INSERT INTO carvis.memberships (workspace_id, user_id, role) VALUES (%s, %s, 'owner')", (shop, b))
    commits(db)
    db.execute("INSERT INTO carvis.memberships (workspace_id, user_id, role) VALUES (%s, %s, 'owner')", (shop, a))
    db.execute(DEMOTE, (shop, b))
    commits(db)
    db.execute(LEAVE, (shop, b))
    commits(db)
    # The shop itself goes, with its members.
    db.execute("DELETE FROM carvis.memberships WHERE workspace_id = %s", (shop,))
    db.execute("DELETE FROM carvis.workspaces WHERE id = %s", (shop,))
    commits(db)


@pytest.mark.parametrize("first,second", [(LEAVE, LEAVE), (DEMOTE, DEMOTE), (LEAVE, DEMOTE)])
@pytest.mark.parametrize("end", ["commit", "rollback"])
def test_two_transactions_cannot_remove_the_last_two_owners(prepared, world, first, second, end):
    """Design review finding 3: neither sees the other's change, so the second waits for the first and counts again."""
    with psycopg.connect(prepared.db_admin) as conn:
        shop = new_shop(conn, world["a"], world["b"])
    one, two = psycopg.connect(prepared.db_admin), psycopg.connect(prepared.db_admin)
    result: list = []
    try:
        one.execute(first, (shop, world["a"]))
        two.execute(second, (shop, world["b"]))
        one.execute("SET CONSTRAINTS ALL IMMEDIATE")  # its check passes: b still looks like an owner

        def commit():
            try:
                two.commit()
                result.append(None)
            except psycopg.Error as error:
                result.append(error.diag.constraint_name)
        thread = threading.Thread(target=commit)
        thread.start()
        waiting(prepared, 1)
        getattr(one, end)()
        thread.join(20)
    finally:
        one.close()
        two.close()
    assert result == (["shop_owner_presence"] if end == "commit" else [None])
    left = admin(prepared, f"SELECT user_id::text FROM carvis.memberships WHERE workspace_id = '{shop}' AND role = 'owner'")
    assert left == [(world["b" if end == "commit" else "a"],)]


@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_another_isolation_level_is_refused(prepared, world, level):
    """It would count what was there when the transaction began."""
    with pytest.raises(psycopg.Error) as error, psycopg.connect(prepared.db_admin) as conn:
        conn.execute(f"SET TRANSACTION ISOLATION LEVEL {level}")
        new_shop(conn, world["a"])
    assert (error.value.sqlstate, error.value.diag.constraint_name) == ("25000", "shop_owner_presence")


def test_a_caller_that_cannot_see_the_shop_is_refused(db, world):
    """The check runs under the caller's row policies. Not the shipped grants: here ``carvis_app`` may delete members."""
    shop = new_shop(db, world["a"], world["b"])
    commits(db)
    db.execute("GRANT DELETE ON carvis.memberships TO carvis_app")
    db.execute("CREATE POLICY t ON carvis.memberships FOR DELETE TO carvis_app USING (true)")
    for workspaces in ([], [shop]):  # unseen; seen, but b's ownership is not
        with db.transaction(force_rollback=True):
            as_app(db, world, "a", workspaces)
            ownerless(db, (LEAVE, (shop, world["a"])))


def test_personal_workspaces_are_as_before(prepared, db, world):
    """A new user gets one, also with the trigger there; the rule for shops does not speak about them."""
    user = ensure(prepared.runtime, f"user-{uuid.uuid4()}")[1][0]
    workspace = db.execute("SELECT id FROM carvis.workspaces WHERE personal_owner_user_id = %s", (user,)).fetchone()[0]
    db.execute("DELETE FROM carvis.memberships WHERE workspace_id = %s", (workspace,))
    commits(db)
