# ci-shard: db-11
"""M2 B10, staging plan gaps 3 and 8: the nightly backup, the restore without superuser rights, and the retention alert.

Real PostgreSQL and the real ``pg_dump``, ``pg_restore`` and ``psql`` (CI's runner has them). Only ``age`` and ``rclone``
are stubs here: the stub "encrypts" by adding a header, so a test can tell what left the machine. The real tools were
rehearsed locally (PR record).

The restore test is the staging-is-lost case: back up, drop the database and every CARVIS role, migrate a new database
as a non-superuser CREATEROLE login, restore, and compare every row.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import psycopg
import pytest

from tests.test_b1_migrations import PASSWORD, _drop_cluster_objects, _sql, _url, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, migrator, ok, run_alembic  # noqa: F401
from tests.test_b2b1_identity import violations
from tests.test_b2b1_identity import ensure
from tests.test_b4_migration import admin, archive, chain, login  # noqa: F401
from tests.test_b6_migration import schema

OPS = Path(__file__).resolve().parents[1] / "ops" / "staging"
READER = "b10_backup_reader"
SEEDED = {"brain_scopes", "vocabulary"}  # the tables the migrations fill themselves (restore-begin.sql)
RECIPIENT = "age1stubrecipient"

AGE_STUB = """#!/bin/sh
# test stub: age --encrypt --recipient R --output OUT IN
set -eu
[ "$1" = --encrypt ] && [ "$2" = --recipient ] && [ "$4" = --output ]
{ printf 'STUB-AGE %s\\n' "$3"; cat "$6"; } > "$5"
"""
RCLONE_STUB = """#!/bin/sh
# test stub: rclone copyto --s3-no-check-bucket SRC DST
set -eu
[ -z "${STUB_RCLONE_FAIL:-}" ] || exit 7
[ "$1" = copyto ]
mkdir -p "$(dirname "$4")"
cp "$3" "$4"
"""


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", "head"))
    return migrator


@pytest.fixture
def people(scratch, login):
    """As B4's fixture, with the shop and its owner in one transaction (0015 requires an owner at commit)."""
    out = {who: str(ensure(login, f"user-{who}")[1][0]) for who in "abc"}
    for who in "abc":
        out["w" + who] = str(admin(scratch, "SELECT id FROM carvis.workspaces "
                                            f"WHERE personal_owner_user_id = '{out[who]}'")[0][0])
    with psycopg.connect(scratch.db_admin) as conn:
        out["ws"] = str(conn.execute("INSERT INTO carvis.workspaces (kind, name) VALUES ('shop', 'Shop') "
                                     "RETURNING id").fetchone()[0])
        conn.execute("INSERT INTO carvis.memberships VALUES (%s, %s, 'owner'), (%s, %s, 'member')",
                     (out["ws"], out["a"], out["ws"], out["c"]))
    return out


@pytest.fixture
def stubs(tmp_path) -> dict:
    directory = tmp_path / "stubs"
    directory.mkdir()
    for name, body in (("age", AGE_STUB), ("rclone", RCLONE_STUB)):
        (directory / name).write_text(body)
        (directory / name).chmod(0o755)
    return {"PATH": f"{directory}{os.pathsep}{os.environ['PATH']}"}


def run(script: str, *args: str, **env: str) -> subprocess.CompletedProcess:
    base = {k: v for k, v in os.environ.items() if not k.startswith(("CARVIS_", "BACKUP_", "RESTORE_", "AGE_"))}
    result = subprocess.run(["sh", str(OPS / script), *args], env={**base, **env}, capture_output=True, text=True,
                            timeout=180)
    assert PASSWORD not in result.stdout + result.stderr, "a credential reached the output"
    return result


def reader(scratch) -> str:
    """The backup login of the plan (A6): reads every row, changes none, is no superuser."""
    _sql(scratch.admin, f"DROP ROLE IF EXISTS {READER}")
    url = scratch.login(READER, "BYPASSRLS")
    _sql(scratch.admin, f"GRANT pg_read_all_data TO {READER}")
    return url


@pytest.fixture
def drop_reader(scratch):
    yield
    _sql(scratch.admin, f"DROP ROLE IF EXISTS {READER}")


def tables(url: str) -> list[str]:
    return [r[0] for r in _sql(url, "SELECT relname FROM pg_class WHERE relnamespace = 'carvis'::regnamespace "
                                    "AND relkind = 'r' ORDER BY 1", fetch=True)]


def contents(url: str) -> dict[str, list]:
    """Every row of every table, as the superuser sees it, transaction stamps (xid8) shown only as present or not."""
    stamps = {(r[0], r[1]) for r in _sql(url, "SELECT c.relname, a.attname FROM pg_attribute a JOIN pg_class c "
                                              "ON c.oid = a.attrelid WHERE c.relnamespace = 'carvis'::regnamespace "
                                              "AND a.atttypid = 'xid8'::regtype AND NOT a.attisdropped", fetch=True)}
    out = {}
    for table in tables(url):
        rows = [r[0] for r in _sql(url, f"SELECT to_jsonb(t) FROM carvis.{table} t", fetch=True)]
        for row in rows:
            for name in [c for t, c in stamps if t == table]:
                row[name] = row[name] is not None
        out[table] = sorted(json.dumps(row, sort_keys=True) for row in rows)
    return out


def xid8_values(url: str) -> set[str]:
    values = set()
    for table, column in _sql(url, "SELECT c.relname, a.attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
                                   "WHERE c.relnamespace = 'carvis'::regnamespace AND a.atttypid = 'xid8'::regtype "
                                   "AND NOT a.attisdropped", fetch=True):
        values |= {r[0] for r in _sql(url, f"SELECT {column}::text FROM carvis.{table} WHERE {column} IS NOT NULL",
                                      fetch=True)}
    return values


def state(url: str) -> str:
    """The state that the restore suspends, read by the restore's own query."""
    query = (OPS / "restore-state.sql").read_text().split("SELECT", 1)[1].rsplit(" AS state", 1)[0]
    return _sql(url, "SELECT" + query, fetch=True)[0][0]


def seed(scratch, people) -> None:
    """Rows in most tables, both transaction stamps set, and the two tables that reference each other filled."""
    first = chain(scratch, people)
    chain(scratch, people, "b")
    archive(scratch, people, "a", first["vehicle"])  # vehicles.archived_xact, conversations.ended_xact
    other = chain(scratch, people, "c", people["ws"])
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        turn = conn.execute(
            "INSERT INTO carvis.turns (id, workspace_id, conversation_id, call_id, vehicle_snapshot_id, seq, tool_call_id,"
            " question_text, answer_text, outcome) SELECT gen_random_uuid(), k.workspace_id, k.conversation_id, k.id,"
            " c.vehicle_snapshot_id, 1, 'tool-1', 'q', 'a', 'answered' FROM carvis.calls k JOIN carvis.conversations c"
            f" ON c.id = k.conversation_id WHERE k.id = '{other['call']}' RETURNING id").fetchone()[0]
        conn.execute(f"UPDATE carvis.conversations SET grounded_turn_id = '{turn}' WHERE id = '{other['conversation']}'")
    with psycopg.connect(scratch.db_admin) as conn:  # one complete purge pass: an audit event with 0
        conn.execute("SET LOCAL ROLE carvis_app")
        assert conn.execute("SELECT carvis.purge_expired()").fetchone() == (0,)


def backup(scratch, stubs, target: Path, **env) -> subprocess.CompletedProcess:
    return run("backup.sh", CARVIS_ENV="local", BACKUP_DATABASE_URL=reader(scratch), AGE_RECIPIENT=RECIPIENT,
               BACKUP_TARGET=str(target), **{**stubs, **env})


def decrypted(target: Path, tmp_path: Path) -> Path:
    [stored] = list(target.iterdir())
    header, body = stored.read_bytes().split(b"\n", 1)
    assert header == b"STUB-AGE " + RECIPIENT.encode() and stored.name.endswith(".dump.age")
    plain = tmp_path / stored.name.removesuffix(".age")
    plain.write_bytes(body)
    return plain


def lose_staging(scratch) -> str:
    """Staging is gone: its database and every CARVIS role. A new database of the same name, owned by a new migration
    login (non-superuser, CREATEROLE, as Supabase's), migrated to head. Returns that login's URL."""
    _sql(scratch.admin, f"DROP DATABASE {scratch.database} WITH (FORCE)")
    _sql(scratch.admin, f"DROP ROLE IF EXISTS {READER}")
    _drop_cluster_objects(scratch.admin)
    _sql(scratch.admin, f"CREATE DATABASE {scratch.database}")
    url = scratch.login(MIGRATOR, "CREATEROLE")
    _sql(scratch.admin, f"ALTER DATABASE {scratch.database} OWNER TO {MIGRATOR}")
    ok(run_alembic(url, "upgrade", "head"))
    return url


# --- backup and restore (gap 3) ----------------------------------------------------------------------------------------

def test_the_migrations_fill_only_the_tables_the_restore_empties_first(scratch, head):
    filled = {t for t in tables(scratch.db_admin) if admin(scratch, f"SELECT count(*) FROM carvis.{t}")[0][0]}
    assert filled == SEEDED
    begin = (OPS / "restore-begin.sql").read_text()
    assert "NOT IN ('brain_scopes', 'vocabulary')" in begin
    assert all(f"DELETE FROM carvis.{t};" in begin for t in SEEDED)


def test_backup_then_restore_into_a_new_database_without_superuser_rights(scratch, head, people, stubs, tmp_path,
                                                                           drop_reader):
    seed(scratch, people)
    before = contents(scratch.db_admin)
    assert all(before[t] for t in ("users", "workspaces", "memberships", "vehicles", "vehicle_snapshots",
                                   "conversations", "calls", "turns", "audit_events", "vocabulary", "brain_scopes"))
    assert any('"grounded_turn_id": null' not in row for row in before["conversations"])
    stamps = xid8_values(scratch.db_admin)
    assert len(stamps) >= 2 and "0" not in stamps

    target = tmp_path / "remote"
    stored = backup(scratch, stubs, target, TMPDIR=str(tmp_path))
    assert stored.returncode == 0, stored.stderr
    assert stored.stdout.startswith("backup stored: carvis-") and stored.stdout.strip().endswith(".dump.age")
    assert not [p for p in tmp_path.iterdir() if p.name.startswith("carvis-backup.")], "the plain dump was left behind"
    dump = decrypted(target, tmp_path)

    migration_login = lose_staging(scratch)
    fresh = schema(scratch.db_admin)
    fresh_state = state(scratch.db_admin)
    restored = run("restore.sh", str(dump), CARVIS_ENV="local", RESTORE_DATABASE_URL=migration_login)
    assert restored.returncode == 0, restored.stderr
    assert "restored at revision" in restored.stdout and "turns: 1" in restored.stdout

    assert contents(scratch.db_admin) == before
    assert xid8_values(scratch.db_admin) == {"0"}, "a restored stamp could equal a later transaction's ID"
    assert schema(scratch.db_admin) == fresh and state(scratch.db_admin) == fresh_state
    assert violations(scratch.db_admin) == []


def restore_refused(scratch, migration_login, dump, **env) -> subprocess.CompletedProcess:
    before, rows = state(scratch.db_admin), contents(scratch.db_admin)
    result = run("restore.sh", str(dump), CARVIS_ENV="local", RESTORE_DATABASE_URL=migration_login, **env)
    assert result.returncode != 0
    assert state(scratch.db_admin) == before and contents(scratch.db_admin) == rows, "a refused restore changed something"
    return result


@pytest.fixture
def dump_and_target(scratch, head, people, stubs, tmp_path, drop_reader):
    seed(scratch, people)
    assert backup(scratch, stubs, tmp_path / "remote").returncode == 0
    dump = decrypted(tmp_path / "remote", tmp_path)
    return dump, lose_staging(scratch)


def test_a_failure_at_the_end_changes_nothing(scratch, dump_and_target):
    dump, migration_login = dump_and_target
    result = restore_refused(scratch, migration_login, dump, CARVIS_TEST_FAIL_AT="end")
    assert "forced failure" in result.stderr and "nothing was changed" in result.stderr
    result = restore_refused(scratch, migration_login, "/nonexistent")
    assert "is not a file" in result.stderr


def test_a_database_that_holds_data_is_refused(scratch, dump_and_target):
    dump, migration_login = dump_and_target
    first = run("restore.sh", str(dump), CARVIS_ENV="local", RESTORE_DATABASE_URL=migration_login)
    assert first.returncode == 0, first.stderr
    result = restore_refused(scratch, migration_login, dump)
    assert "already holds data" in result.stderr


def test_another_revision_is_refused(scratch, dump_and_target):
    dump, migration_login = dump_and_target
    ok(run_alembic(migration_login, "downgrade", "-1"))
    result = restore_refused(scratch, migration_login, dump)
    assert "Migrate it to" in result.stderr


def test_a_file_that_is_not_a_dump_is_refused(scratch, dump_and_target, tmp_path):
    _, migration_login = dump_and_target
    other = tmp_path / "not-a-dump"
    other.write_text("hello")
    assert "cannot be read" in restore_refused(scratch, migration_login, other).stderr


@pytest.mark.parametrize("url", ["postgresql://u@db.example/postgres", "postgresql://u@db.example/postgres?sslmode=require",
                                 "postgresql://u@db.example/postgres?sslmode=verify-full&sslmode=disable",
                                 "postgresql://u@db.example/postgres?sslmode=verify-fullx",
                                 # Review B1: what libpq uses, not the text. A percent-encoded name, a later duplicate,
                                 # the key=value form, or a service that brings its own sslmode.
                                 "postgresql://u@db.example/postgres?sslmode=verify-full&ssl%6Dode=disable",
                                 "postgresql://u@db.example/postgres?sslmode=verify-full&%73slmode=disable",
                                 "host=db.example dbname=d sslmode=verify-full sslmode = disable",
                                 "host=db.example sslmode=verify-full",
                                 "postgresql://u@db.example/postgres?service=x&sslmode=verify-full",
                                 "postgresql://u@db.example/postgres?sslmode=verify-full&x=a%20b",
                                 "postgresql://u@db.example/postgres?sslmode=verify-full#x",
                                 "postgresql://u@db.example/postgres?sslmode=verify-full&sslmode=verify-full"])
@pytest.mark.parametrize("script,setting", [("backup.sh", "BACKUP_DATABASE_URL"), ("retention-check.sh", "BACKUP_DATABASE_URL"),
                                            ("restore.sh", "RESTORE_DATABASE_URL")])
def test_outside_local_every_script_requires_verified_tls(tmp_path, script, setting, url):
    dump = tmp_path / "x.dump"
    dump.write_text("x")
    result = run(script, *([str(dump)] if script == "restore.sh" else []), **{setting: url, "AGE_RECIPIENT": RECIPIENT,
                                                                             "BACKUP_TARGET": str(tmp_path)})
    assert result.returncode == 1 and "sslmode" in result.stderr and "db.example" not in result.stderr


@pytest.mark.parametrize("missing", ["BACKUP_DATABASE_URL", "AGE_RECIPIENT", "BACKUP_TARGET"])
def test_backup_needs_every_setting(tmp_path, missing):
    env = {"BACKUP_DATABASE_URL": "postgresql://u@h/d?sslmode=verify-full", "AGE_RECIPIENT": RECIPIENT,
           "BACKUP_TARGET": str(tmp_path), "CARVIS_ENV": "local"}
    del env[missing]
    result = run("backup.sh", **env)
    assert result.returncode == 1 and f"{missing} is not set" in result.stderr


def test_a_failed_upload_fails_the_backup_and_leaves_no_plain_dump(scratch, head, stubs, tmp_path, drop_reader):
    result = backup(scratch, stubs, tmp_path / "remote", TMPDIR=str(tmp_path), STUB_RCLONE_FAIL="1")
    assert result.returncode == 1 and "upload" in result.stderr and "backup stored" not in result.stdout
    assert not [p for p in tmp_path.iterdir() if p.name.startswith("carvis-backup.")]


def test_a_login_that_cannot_bypass_row_security_cannot_back_up(scratch, head, people, stubs, tmp_path, drop_reader):
    seed(scratch, people)
    _sql(scratch.admin, f"DROP ROLE IF EXISTS {READER}")
    url = scratch.login(READER)
    _sql(scratch.admin, f"GRANT pg_read_all_data TO {READER}")
    result = run("backup.sh", CARVIS_ENV="local", BACKUP_DATABASE_URL=url, AGE_RECIPIENT=RECIPIENT,
                 BACKUP_TARGET=str(tmp_path / "remote"), **stubs)
    assert result.returncode == 1 and not (tmp_path / "remote").exists()


# --- the retention alert (gap 8) ---------------------------------------------------------------------------------------

def event(scratch, hours: float, count: int = 0) -> None:
    """A retention_purge event ``hours`` old (the admit trigger sets the time, so it is off for this insert)."""
    with psycopg.connect(scratch.db_admin) as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("INSERT INTO carvis.audit_events (id, created_at, action, row_count) VALUES "
                     f"(gen_random_uuid(), now() - {hours} * interval '1 hour', 'retention_purge', {count})")


def check(url: str) -> subprocess.CompletedProcess:
    return run("retention-check.sh", CARVIS_ENV="local", BACKUP_DATABASE_URL=url)


def test_the_alert_fires_without_a_complete_pass_in_three_hours(scratch, head, drop_reader):
    url = reader(scratch)
    result = check(url)
    assert result.returncode == 1 and "no complete retention pass" in result.stderr  # never ran
    event(scratch, 3.1)
    event(scratch, 0.1, count=5)  # a batch that cleared rows is not the end of a pass
    assert check(url).returncode == 1
    event(scratch, 2.9)
    result = check(url)
    assert result.returncode == 0 and result.stdout.strip() == "retention ok"


def test_the_alert_fires_when_the_server_completes_a_pass_and_then_stops(scratch, head, people, drop_reader):
    url = reader(scratch)
    seed(scratch, people)  # one real pass through carvis.purge_expired()
    assert check(url).returncode == 0
    with psycopg.connect(scratch.db_admin) as conn:  # the same events, four hours older
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("UPDATE carvis.audit_events SET created_at = created_at - interval '4 hours'")
    assert check(url).returncode == 1


def test_the_alert_fires_when_the_check_cannot_read(scratch, head, drop_reader):
    event(scratch, 0.1)
    _sql(scratch.admin, f"DROP ROLE IF EXISTS {READER}")
    url = scratch.login(READER)  # no BYPASSRLS: forced row security would hide every event
    _sql(scratch.admin, f"GRANT pg_read_all_data TO {READER}")
    result = check(url)
    assert result.returncode == 1 and "could not read" in result.stderr


def test_the_alert_fires_on_a_database_without_the_audit_table(scratch, migrator, drop_reader):
    ok(run_alembic(migrator, "upgrade", "0012_conversation_start"))
    result = check(reader(scratch))
    assert result.returncode == 1 and "could not read" in result.stderr


@pytest.mark.parametrize("hour,backs_up", [("09", True), ("10", False)])
@pytest.mark.parametrize("retention_ok", [True, False])
def test_the_hourly_job_runs_the_backup_at_its_hour_and_reports_any_failure(scratch, head, stubs, tmp_path,
                                                                            drop_reader, hour, backs_up, retention_ok):
    if retention_ok:
        event(scratch, 0.5)
    result = run("cron.sh", CARVIS_ENV="local", CARVIS_CRON_HOUR=hour, BACKUP_DATABASE_URL=reader(scratch),
                 AGE_RECIPIENT=RECIPIENT, BACKUP_TARGET=str(tmp_path / "remote"), **stubs)
    assert ("backup stored" in result.stdout) == backs_up
    assert (tmp_path / "remote").exists() == backs_up
    assert result.returncode == (0 if retention_ok else 1)


def test_a_load_that_does_not_match_the_dump_count_changes_nothing(scratch, dump_and_target, tmp_path):
    """The count check inside the transaction: a load with one row fewer than the dump says is rolled back."""
    dump, migration_login = dump_and_target
    data = tmp_path / "data.sql"
    subprocess.run(["pg_restore", "--data-only", "--schema=carvis", f"--file={data}", str(dump)], check=True)
    lines = data.read_text().splitlines(keepends=True)
    counts, table = {}, None
    for line in lines:
        if line.startswith("COPY carvis."):
            table = line.split()[1].removeprefix("carvis.")
            counts[table] = 0
        elif line.rstrip("\n") == "\\.":
            table = None
        elif table:
            counts[table] += 1
    assert counts["audit_events"] >= 1
    start = next(i for i, line in enumerate(lines) if line.startswith("COPY carvis.audit_events "))
    del lines[start + 1]  # one event less than the dump holds; nothing references an event
    data.write_text("".join(lines))
    before, rows = state(scratch.db_admin), contents(scratch.db_admin)
    expected = json.dumps(counts)
    result = subprocess.run(["psql", "--no-psqlrc", "-q", "-v", "ON_ERROR_STOP=1", "--single-transaction",
                             "-v", f"expected={expected}", f"--dbname={migration_login}",
                             f"--file={OPS / 'restore-begin.sql'}", f"--file={data}", f"--file={OPS / 'restore-end.sql'}"],
                            capture_output=True, text=True, timeout=120)
    assert result.returncode != 0 and "does not hold the rows of the dump" in result.stderr
    assert state(scratch.db_admin) == before and contents(scratch.db_admin) == rows


def test_a_load_that_changes_row_security_is_rolled_back(scratch, dump_and_target, tmp_path):
    """The final comparison: a load that leaves any table's row security, trigger or key timing changed is refused,
    even where putting the suspended switches back would not notice it."""
    dump, migration_login = dump_and_target
    data = tmp_path / "data.sql"
    subprocess.run(["pg_restore", "--data-only", "--schema=carvis", f"--file={data}", str(dump)], check=True)
    data.write_text(data.read_text() + "\nALTER TABLE carvis.users DISABLE ROW LEVEL SECURITY;\n")
    restore = (OPS / "restore.sh").read_text()
    assert "--file=\"$here/restore-begin.sql\" --file=\"$work/data.sql\" --file=\"$here/restore-end.sql\"" in restore
    before, rows = state(scratch.db_admin), contents(scratch.db_admin)
    counts = {t: len(r) for t, r in contents(scratch.db_admin).items()}
    lines, table = data.read_text().splitlines(), None
    for line in lines:
        if line.startswith("COPY carvis."):
            table = line.split()[1].removeprefix("carvis.")
            counts[table] = 0
        elif line == "\\.":
            table = None
        elif table:
            counts[table] += 1
    result = subprocess.run(["psql", "--no-psqlrc", "-q", "-v", "ON_ERROR_STOP=1", "--single-transaction",
                             "-v", f"expected={json.dumps(counts)}", f"--dbname={migration_login}",
                             f"--file={OPS / 'restore-begin.sql'}", f"--file={data}", f"--file={OPS / 'restore-end.sql'}"],
                            capture_output=True, text=True, timeout=120)
    assert result.returncode != 0 and "differ from before" in result.stderr
    assert state(scratch.db_admin) == before and contents(scratch.db_admin) == rows


@pytest.mark.parametrize("url", ["postgresql://u:p%40ss@db.example:5432/postgres?sslmode=verify-full",
                                 "postgres://u@db.example/postgres?sslrootcert=/etc/secrets/ca.crt&sslmode=verify-full",
                                 "postgresql://u@db.example/postgres?sslmode=verify-full&sslrootcert=/etc/secrets/ca.crt"])
def test_a_plain_verified_url_passes_the_tls_rule(url):
    result = subprocess.run(["sh", "-c", '. "$1/common.sh"; require_verified_tls X "$2" && echo ACCEPTED', "_", str(OPS),
                             url], capture_output=True, text=True, env={"PATH": os.environ["PATH"]})
    assert result.stdout.strip() == "ACCEPTED", result.stderr
