# ci-shard: db-11
"""M2 B7c: the operators' commands and the register, on real PostgreSQL 16 at revision 0016.

Each test names the acceptance case of the accepted protocol (``docs/architecture/13-evidence-protocol.md`` section 8). The
wait of 30 seconds is replaced by none (``test_b7a2_decisions.py`` proves the real one). Every test starts from the same
database and an empty register; a "restore" puts an earlier copy of the database in the place of the current one.
"""
from __future__ import annotations

import json
import re
import shutil
import uuid

import psycopg
import pytest

from brain import entries, updates
from brain.register import NOTHING, Register, RegisterError, sha256, update_text
from brain.updates import main
from db.roles import LOADER_ROLE, PUBLISHER_ROLE, REVIEWER_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch_database  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, ok, run_alembic
from tests.test_b7a2_decisions import ADMIT, CONFIRMED, HEAD, PUBLISHER, REVIEWER
from tests.test_b7a_knowledge import add_source
from tests.test_b7b_entries import FIRST, SECOND, as_json, dumped, entry_of


LOADER = "b7_loader"


class Killed(BaseException):
    """The command dies here: no handler of the product catches it."""


# --- the register alone ----------------------------------------------------------------------------------------------

def listed(register, *updates_) -> list[bytes]:
    """Add updates given as (kind, number, previous bytes or None)."""
    made = []
    for kind, number, before in updates_:
        data = update_text(kind, number, sha256(before) if before else NOTHING, n=len(made))
        register.add_update(data, len(register.items()))
        made.append(data)
    return made


def test_only_a_recovery_takes_updates_off_the_list(tmp_path):
    register = Register(tmp_path)
    one, = listed(register, ("open", 1, None))
    two, = listed(register, ("apply", 2, one))
    three, = listed(register, ("open", 3, two))
    four, = listed(register, ("apply", 4, three))
    heads = [sha256(u) for u in (one, two, three, four)]
    assert [u.sha256 for u in register.updates()] == heads
    register.add_update(three, 4)  # a recovery from update 2 begins: the same ``open`` again
    assert [u.sha256 for u in register.updates()] == heads  # alone it changes nothing
    last, = listed(register, ("recover", 4, three))
    assert [u.sha256 for u in register.updates()] == [*heads[:3], sha256(last)]
    onto, = listed(register, ("open", 5, last))
    end, = listed(register, ("recover", 6, onto))
    direct, = listed(register, ("recover", 6, onto))  # on an ``open`` that the database kept
    assert [u.number for u in register.updates()] == [1, 2, 3, 4, 5, 6] and register.updates()[-1].sha256 == sha256(direct) != end


@pytest.mark.parametrize("kind, number", [("apply", 2), ("apply", 3), ("open", 3), ("recover", 3)])
def test_an_update_that_follows_nothing_is_an_error(tmp_path, kind, number):
    register = Register(tmp_path)
    one, = listed(register, ("open", 1, None))
    listed(register, ("apply", 2, one))
    listed(register, (kind, number, one if number == 2 else b"x"))
    with pytest.raises(RegisterError, match="does not follow"):
        register.updates()


def test_a_damaged_register_is_noticed(tmp_path):
    register = Register(tmp_path)
    one, = listed(register, ("open", 1, None))
    listed(register, ("apply", 2, one))
    item = register.items()[0]
    path = register.files / f"{item.sha256}.json"
    path.write_bytes(one + b" ")
    with pytest.raises(RegisterError, match="damaged"):
        register.read(item)
    path.unlink()
    with pytest.raises(RegisterError, match="missing"):
        register.read(item)
    entry = register.list / "000001.json"
    good = entry.read_bytes()
    entry.write_bytes(good.replace(b'"place": 1', b'"place": 2'))
    with pytest.raises(RegisterError, match="item 1"):
        register.items()
    entry.write_bytes(b"{")
    with pytest.raises(RegisterError, match="cannot be read"):
        register.items()
    entry.unlink()
    with pytest.raises(RegisterError, match="item 1"):
        register.items()
    register.list.chmod(0)
    try:
        with pytest.raises(RegisterError, match="cannot be read"):
            register.items()
    finally:
        register.list.chmod(0o700)
    with pytest.raises(RegisterError, match="absolute"):
        Register(tmp_path.relative_to(tmp_path.parent))


def test_two_at_once_and_a_wrong_description(tmp_path):
    register = Register(tmp_path)
    data = update_text("open", 1, NOTHING)
    register.add_update(data, 0)
    with pytest.raises(RegisterError, match="another command"):
        register.add_update(update_text("open", 1, NOTHING, x=1), 0)
    assert len(register.items()) == 1 and not list(tmp_path.rglob(".new-*"))
    path = register.list / "000001.json"
    path.write_bytes(path.read_bytes().replace(b'"open"', b'"apply"'))
    with pytest.raises(RegisterError, match="wrongly"):
        register.read(register.items()[0])


# --- fixtures and helpers --------------------------------------------------------------------------------------------

class Desk:
    """One register, the database, and two people."""

    def __init__(self, database, urls, scope, folder, monkeypatch, capsys):
        self.database, self.urls, self.scope, self.folder = database, urls, scope, folder
        self.env, self.capsys, self.copies, self.files = monkeypatch, capsys, 0, 0
        self.env.setenv("CARVIS_BRAIN_REGISTER", str(folder / "register"))
        self.env.setenv("CARVIS_LOADER_DATABASE_URL", urls[LOADER])
        (folder / "register").mkdir()

    @property
    def register(self) -> Register:
        return Register(self.folder / "register")

    def run(self, *argv, who=REVIEWER, code=0) -> str:
        self.env.setenv("CARVIS_OPERATOR_DATABASE_URL", self.urls[who])
        result = main([str(a) for a in argv])
        out, err = self.capsys.readouterr()
        assert result == code, out + err
        return out + err

    def rows(self, statement, *params) -> list:
        with psycopg.connect(self.database.db_admin, autocommit=True) as conn:
            return conn.execute(statement, params or None).fetchall()

    def file(self, value) -> object:
        self.files += 1
        path = self.folder / f"f{self.files}.json"
        path.write_bytes(value if isinstance(value, bytes) else dumped(value))
        return path

    def load(self, entry) -> dict:
        """Load it; the records' IDs by their place in the file."""
        value = as_json(entry)
        self.run("load", self.file(value))
        return [record["id"] for record in value["records"]]

    def decide(self, *decisions) -> list[dict]:
        digests = {str(i): d for i, d in self.rows("SELECT id, digest FROM carvis.evidence_records")}
        return [{"decision": d, "document": of} if d == "end_rights" else {
            "decision": d, "record": of, "digest": digests[of],
            **(CONFIRMED if d in ("verify", "reapprove") else {"reason": "superseded"} if d == "withdraw" else {})}
            for d, of in decisions]

    def prepare(self, *decisions, who=REVIEWER):
        path = self.folder / f"update-{uuid.uuid4().hex}.json"
        self.run("prepare", self.file({"schema": "carvis-decisions/1", "decisions": self.decide(*decisions)}), path, who=who)
        return path

    def window(self, *decisions, who=REVIEWER, finish=True) -> str:
        """A whole window; the pin."""
        path = self.prepare(*decisions, who=who)
        self.run("open", who=who)
        pin = re.search(r"CARVIS_BRAIN_PIN=([0-9a-f]{64})", self.run("apply", path, who=who))[1]
        if finish:
            self.run("finish", "--pin", pin, who=who)
        return pin

    def states(self) -> dict:
        return {str(i): (v, s, r) for i, v, s, r in self.rows(
            "SELECT DISTINCT ON (record_id) record_id, version, state, reason FROM carvis.brain_decisions "
            "ORDER BY record_id, version DESC")}

    def head(self) -> tuple:
        rows = self.rows("SELECT number, kind, head FROM carvis.brain_updates ORDER BY number DESC LIMIT 1")
        return rows[0] if rows else (0, None, NOTHING)

    def backup(self) -> str:
        self.copies += 1
        name = f"{self.database.database}_c{self.copies}"
        _sql(self.database.admin, f"DROP DATABASE IF EXISTS {name}", f"CREATE DATABASE {name} TEMPLATE {self.database.database}")
        return name

    def restore(self, name) -> None:
        current = self.database.database
        _sql(self.database.admin, f"DROP DATABASE {current} WITH (FORCE)", f"CREATE DATABASE {current} TEMPLATE {name}")


@pytest.fixture(scope="module")
def empty_database(admin_url):  # noqa: F811
    yield from scratch_database(admin_url)


@pytest.fixture(scope="module")
def start(empty_database):
    """The database that every test starts from: two people and one synthetic shop."""
    database = empty_database
    migrator = database.login(MIGRATOR, "CREATEROLE")
    _sql(database.admin, f"ALTER DATABASE {database.database} OWNER TO {MIGRATOR}")
    ok(run_alembic(migrator, "upgrade", HEAD))
    urls = {REVIEWER: database.login(REVIEWER), PUBLISHER: database.login(PUBLISHER), LOADER: database.login(LOADER)}
    _sql(migrator, f"GRANT {REVIEWER_ROLE} TO {REVIEWER} WITH INHERIT TRUE, SET FALSE",
         f"GRANT {PUBLISHER_ROLE} TO {PUBLISHER} WITH INHERIT TRUE, SET FALSE",
         f"GRANT {LOADER_ROLE} TO {LOADER} WITH INHERIT FALSE, SET TRUE")  # a login that loads decides nothing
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
    for (name,) in _sql(database.admin, f"SELECT datname FROM pg_database WHERE datname LIKE '{database.database}\\_%'", fetch=True):
        _sql(database.admin, f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
def desk(start, tmp_path, monkeypatch, capsys):
    database, urls, scope, clean = start
    desk = Desk(database, urls, scope, tmp_path, monkeypatch, capsys)
    desk.restore(clean)
    return desk


# --- ordinary windows ------------------------------------------------------------------------------------------------

def test_from_an_entry_file_to_a_published_record(desk):
    """load, review, two windows and one pin; what each command says."""
    assert "no update yet" in desk.run("check") and "there is no update yet" in desk.run("pin", code=1)
    records = desk.load(entry_of(scope=desk.scope))
    sheet = desk.run("review", records[0])
    assert "Wheel nut | 143 | 151" in sheet and "state    pending, version 0" in sheet and "digest" in sheet
    assert len(re.findall("^=== ", desk.run("review"), re.M)) == len(records)
    first = desk.window(*(("verify", r) for r in records), finish=False)
    assert "(not reported as done)" in desk.run("check")
    pin = desk.window(*(("publish", r) for r in records), who=PUBLISHER)
    assert pin != first and desk.run("pin").strip() == f"deploy CARVIS_BRAIN_PIN={pin}"
    assert desk.head() == (4, "apply", pin)
    assert set(desk.states().values()) == {(2, "published", None)}
    out = desk.run("check")
    assert f"CARVIS_BRAIN_PIN={pin}" in out and "PROBLEM" not in out and "not reported" not in out
    assert "nothing waits for a decision" in desk.run("review")


def test_what_stands_beside_a_procedure(desk):
    """A warning on the same component and a step of the same procedure that the procedure does not require."""
    value = as_json(entry_of(scope=desk.scope))
    procedure = next(r for r in value["records"] if json.loads(r["content"])["kind"] == "procedure")
    content = json.loads(procedure["content"])
    left = [q["evidence_id"] for q in content["requires"] if q["role"] == "warning"] + [
        next(q["evidence_id"] for q in content["requires"] if q["role"] == "step")]
    content["requires"] = [q for q in content["requires"] if q["evidence_id"] not in left]
    content["body"]["step_count"] = 2
    procedure["content"] = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    desk.run("load", desk.file(value))
    sheet = desk.run("review", procedure["id"])
    kinds = {r["id"]: json.loads(r["content"]) for r in value["records"]}
    same = kinds[left[0]]["subject"]["component"] == content["subject"]["component"]
    assert (f"NOT REQUIRED, warning on the same component: {left[0]}" in sheet) == same
    assert f"NOT REQUIRED, step of the same procedure: {left[1]}" in sheet


def test_a_window_is_refused_out_of_turn(desk):
    records = desk.load(entry_of(scope=desk.scope))
    path = desk.prepare(("verify", records[0]))
    assert "run `open` first" in desk.run("apply", path, code=1)
    desk.run("open", who=PUBLISHER)
    assert "is there already" in desk.run("open")
    assert "a window is open" in desk.run("check") and "a window is open" in desk.run("pin", code=1)
    other = desk.prepare(("reject", records[0]))  # made while the window is open
    desk.run("apply", path)
    assert "no window is open" in desk.run("apply", other, code=1)
    desk.run("open")
    assert "run `prepare` again" in desk.run("apply", other, code=1)
    assert len(desk.register.updates()) == desk.head()[0] == 3


def test_what_the_database_refuses_never_gets_onto_the_list(desk):
    """Also what one login may not do."""
    records = desk.load(entry_of(scope=desk.scope))
    path = desk.prepare(("publish", records[0]), who=PUBLISHER)
    desk.run("open")
    assert "brain_decisions_transition" in desk.run("apply", path, who=PUBLISHER, code=1)
    assert "brain_updates_role" in desk.run("apply", path, code=1)
    assert [u.kind for u in desk.register.updates()] == ["open"]
    desk.run("check")


def test_prepare_refuses_what_nobody_can_decide(desk):
    records = desk.load(entry_of(scope=desk.scope))
    good = desk.decide(("verify", records[0]))[0]
    for draft, message in (
            ({"schema": "carvis-decisions/1"}, "not a carvis-decisions/1"), (b'{"a": 1, "a": 2}', "unique keys"), (b"[]", "JSON object"),
            ({"schema": "carvis-decisions/1", "decisions": ["x"]}, "decision 1 is not"),
            ({"schema": "carvis-decisions/1", "decisions": [{"decision": ["verify"]}]}, "decision 1 is not"),
            ({"schema": "carvis-decisions/1", "decisions": [good, {**good, "digest": "0" * 64}]}, "decision 2 names no record")):
        assert message in desk.run("prepare", desk.file(draft), desk.folder / "out.json", code=1)
    with psycopg.connect(desk.database.db_admin) as conn:  # it stands in the database, but no longer passes the contract
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("UPDATE carvis.evidence_records SET content = content || ' ' WHERE id = %s", (records[0],))
    draft = desk.file({"schema": "carvis-decisions/1", "decisions": [good]})
    assert "canonical form" in desk.run("prepare", draft, desk.folder / "out.json", code=1)
    assert not (desk.folder / "out.json").exists()


def test_configuration(desk, monkeypatch):
    monkeypatch.delenv("CARVIS_BRAIN_REGISTER")
    assert "CARVIS_BRAIN_REGISTER is not set" in desk.run("check", code=1)
    monkeypatch.setenv("CARVIS_BRAIN_REGISTER", str(desk.folder / "absent"))
    assert "a folder that exists" in desk.run("check", code=1)
    monkeypatch.setenv("CARVIS_BRAIN_REGISTER", str(desk.folder / "register"))
    monkeypatch.delenv("CARVIS_OPERATOR_DATABASE_URL")
    assert main(["check"]) == 2
    with pytest.raises(SystemExit):
        main(["recover", "x"])  # not without saying that the pin is removed


# --- a command that dies (case 9) ------------------------------------------------------------------------------------

def killing(desk, at):
    """Die before or after the ``at``-th of the steps that change something. Returns what to undo and whether it died."""
    patch, count = pytest.MonkeyPatch(), [0]

    def steps(owner, name):
        real = getattr(owner, name)

        def step(*args, **kwargs):
            for part in (lambda: None, lambda: real(*args, **kwargs)):
                value = part()
                count[0] += 1
                if count[0] == at:
                    raise Killed
            return value
        patch.setattr(owner, name, step)
    steps(Register, "_write")
    steps(updates, "_insert")
    steps(entries, "load")
    return patch


def test_case_9_a_command_killed_at_every_step(desk):
    """Then ``replay`` and the rest of the work: the same heads and states as without the accident, no update twice, and
    never "done" before ``finish``."""
    value = as_json(entry_of(scope=desk.scope))
    file, first = desk.file(value), value["records"][0]["id"]
    clean = desk.backup()

    def work(tolerant=False):
        """Everything from the load to the end, each step only if it is not done yet."""
        if not tolerant or not desk.rows("SELECT 1 FROM carvis.evidence_records"):
            desk.run("load", file)
        if desk.head()[0] < 1:
            desk.run("open")
        if desk.head()[0] < 2:
            desk.run("apply", desk.prepare(("verify", first)))
        pin = re.search("=([0-9a-f]{64})", desk.run("pin"))[1]
        if not desk.register.is_done(desk.register.updates()[-1]):
            desk.run("finish", "--pin", pin)
        return pin
    pin = work()
    states, at = desk.states(), 0
    while True:
        at += 1
        desk.restore(clean)
        shutil.rmtree(desk.folder / "register")
        (desk.folder / "register").mkdir()
        patch = killing(desk, at)
        try:
            work()
            died = False
        except Killed:
            died = True
            desk.capsys.readouterr()
        finally:
            patch.undo()
        if not died:
            break
        desk.run("replay")
        assert work(tolerant=True) == pin and desk.states() == states
        assert len(desk.rows("SELECT 1 FROM carvis.brain_updates")) == 2
        assert "PROBLEM" not in desk.run("check")
    assert at > 20  # load: 3 steps, open: 3, apply: 3, finish: 1; each before and after


def test_case_9_done_is_said_only_by_finish(desk):
    records = desk.load(entry_of(scope=desk.scope))
    pin = desk.window(("verify", records[0]), finish=False)
    item = desk.register.updates()[-1]
    assert not desk.register.is_done(item) and "is not the pin" in desk.run("finish", "--pin", NOTHING, code=1)
    desk.run("finish", "--pin", pin)
    assert desk.register.is_done(item)


def test_case_9_killed_after_the_commit_and_then_restored(desk):
    """The withdrawal was in force, its operator never heard so, and the database went back to before it."""
    records = desk.load(entry_of(scope=desk.scope))
    desk.window(("verify", records[0]))
    desk.run("open")
    path, copy = desk.prepare(("withdraw", records[0])), desk.backup()
    patch = killing(desk, 6)  # right after the insert: two files, then the insert, each before and after
    with pytest.raises(Killed):
        desk.run("apply", path)
    patch.undo()
    assert desk.states()[records[0]] == (2, "withdrawn", "superseded")
    head = desk.head()
    desk.restore(copy)
    assert "PROBLEM the database lacks update 4 (apply)" in desk.run("check", code=1)
    for command in (["pin"], ["open"], ["apply", path], ["finish", "--pin", head[2]]):
        assert "run `replay`" in desk.run(*command, code=1)
    desk.run("replay")
    assert desk.head() == head and desk.states()[records[0]] == (2, "withdrawn", "superseded")


# --- a database that was set back (cases 10, 10a, 11) ----------------------------------------------------------------

def test_case_10_and_11_set_back_by_every_number_of_updates(desk):
    """Each copy of a history with two people, an ended document and a file that was loaded after the copy: the commands
    refuse, ``replay`` gives the same heads, versions and states, and a window works again."""
    copies = [desk.backup()]
    first = entry_of(scope=desk.scope)
    records = desk.load(first)
    copies.append(desk.backup())
    path = desk.prepare(*(("verify", r) for r in records))
    desk.run("open")
    copies.append(desk.backup())  # in the middle of a window
    desk.run("apply", path)
    copies.append(desk.backup())
    desk.window(*(("publish", r) for r in records), who=PUBLISHER)
    later = desk.load(entry_of(SECOND, scope=desk.scope, earlier=first))
    copies.append(desk.backup())
    desk.window(("verify", later[0]), ("withdraw", records[0]))
    desk.window(("end_rights", str(first.document.id)))
    desk.run("open", who=PUBLISHER)  # a stop alone
    head, states = desk.head(), desk.states()
    assert head[:2] == (9, "open")
    for copy in copies:
        desk.restore(copy)
        assert "the database lacks update" in desk.run("check", code=1)
        for command in (["pin"], ["open"], ["prepare", desk.file({}), desk.folder / "no"], ["finish", "--pin", NOTHING]):
            assert "run `replay`" in desk.run(*command, code=1)
        out = desk.run("replay", code=1 if copies.index(copy) < 4 else 0)
        if "stopped at" in out:  # the publisher goes on where the reviewer may not, and the reviewer ends it
            assert "brain_updates_role" in out
            desk.run("replay", who=PUBLISHER, code=1)
            desk.run("replay")
        assert desk.head() == head and desk.states() == states and "nothing is missing" in desk.run("replay")
    assert "a window is open" in desk.run("check")
    desk.run("apply", desk.prepare())  # an ordinary end of the window
    assert "PROBLEM" not in desk.run("check")


def test_case_10a_unknown_to_the_operators(desk):
    """A stop, and then a restore that nobody mentions: the next command finds it, whatever it is."""
    records = desk.load(entry_of(scope=desk.scope))
    desk.window(("verify", records[0]))
    copy = desk.backup()
    desk.run("open")
    desk.restore(copy)
    assert "lacks update 3 (open)" in desk.run("open", code=1)
    desk.run("replay")
    assert desk.head()[:2] == (3, "open")


def test_another_database_is_never_changed(desk, start):
    """Its newest update is not in the register."""
    records = desk.load(entry_of(scope=desk.scope))
    desk.window(("verify", records[0]))
    shutil.rmtree(desk.folder / "register")
    (desk.folder / "register").mkdir()
    head = desk.head()
    for command in (["check"], ["open"], ["replay"], ["pin"], ["recover", desk.file({}), "--pin-removed"]):
        assert "is not in the register" in desk.run(*command, code=1)
    assert desk.head() == head


# --- when replay cannot (case 12) ------------------------------------------------------------------------------------

def given_up(desk, *records, **extra):
    return desk.file({"schema": "carvis-given-up/1", "given_up": [{"record": r, "reason": "gone"} for r in records], **extra})


@pytest.mark.parametrize("window_open", [False, True])
def test_case_12_an_entry_file_is_lost(desk, window_open):
    """``replay`` stops at the first update that needs it. ``recover`` accounts for every record, and afterwards also
    ``replay`` over that recovery gives the same history."""
    kept = desk.load(entry_of(scope=desk.scope))
    desk.window(*(("verify", r) for r in kept))
    if window_open:
        desk.run("open")
    copy = desk.backup()
    lost_entry = entry_of(scope=desk.scope)
    lost = desk.load(lost_entry)
    desk.window(("verify", lost[0]), ("verify", lost[1]))
    entry_item = [i for i in desk.register.items() if i.type == "entry"][1]
    file = desk.register.files / f"{entry_item.sha256}.json"
    desk.restore(copy)
    bytes_ = file.read_bytes()
    file.unlink()
    out = desk.run("replay", code=1)
    assert "the file of" in out and "brain_decisions_record" in out
    lost = lost[:2]
    assert f"given up: {lost[1]}" in desk.run("recover", given_up(desk, lost[0]), "--pin-removed", code=1)
    assert f"but not lost: {kept[0]}" in desk.run("recover", given_up(desk, *lost, kept[0]), "--pin-removed", code=1)
    assert "only a reviewer" in desk.run("recover", given_up(desk, *lost), "--pin-removed", who=PUBLISHER, code=1)
    assert "not a carvis-given-up/1" in desk.run("recover", given_up(desk, *lost, x=1), "--pin-removed", code=1)
    desk.run("recover", given_up(desk, *lost), "--pin-removed")
    states = desk.states()
    assert set(states) == set(kept) and {s[1:] for s in states.values()} == {("quarantined", None)}
    assert "nothing is missing" in desk.run("recover", given_up(desk, *lost), "--pin-removed", code=1)
    out = desk.run("check")  # the recovery accounted for the file
    assert "PROBLEM" not in out and "lost before the last recovery: entry file" in out
    file.write_bytes(bytes_)  # a better copy of the register turns up
    desk.run("load", file)
    desk.window(("reapprove", kept[0]), ("verify", lost[0]))
    head, states = desk.head(), desk.states()
    desk.restore(copy)
    desk.run("replay")
    assert desk.head() == head and desk.states() == states
    assert "PROBLEM" not in desk.run("check")


def test_case_12_a_second_recovery_counts_a_renewed_decision(desk):
    """Codex review r1, finding 1: given up once, entered and verified again, and lost again. The other
    record was given up and not decided about since, so it is not named a second time."""
    empty = desk.backup()
    value = as_json(entry_of(scope=desk.scope))
    desk.run("load", desk.file(value))
    record, other = (value["records"][n]["id"] for n in (0, 1))
    desk.window(("verify", record), ("verify", other))
    desk.restore(empty)
    desk.run("recover", given_up(desk, record, other), "--pin-removed")
    recovered = desk.backup()
    desk.run("load", desk.file(value))
    desk.window(("verify", record))
    desk.restore(recovered)
    assert f"nor given up: {record}" in desk.run("recover", given_up(desk), "--pin-removed", code=1)
    desk.run("recover", given_up(desk, record), "--pin-removed")


def test_case_12_a_recovery_that_never_arrived_is_not_forgotten(desk):
    """Claude review r1, finding F2: what it gave up has to be given up again by the one that replaces it."""
    empty = desk.backup()
    record = desk.load(entry_of(scope=desk.scope))[0]
    desk.window(("verify", record))
    (desk.register.files / f"{desk.register.items()[0].sha256}.json").unlink()
    desk.restore(empty)
    real = updates._insert

    def dies(connection, item, data):
        if item.kind == "recover":
            raise Killed
        real(connection, item, data)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(updates, "_insert", dies)
        with pytest.raises(Killed):
            desk.run("recover", given_up(desk, record), "--pin-removed")
    assert desk.register.updates()[-1].kind == "recover"
    assert f"nor given up: {record}" in desk.run("recover", given_up(desk), "--pin-removed", code=1)
    desk.run("recover", given_up(desk, record), "--pin-removed")
    last = json.loads(desk.register.read(desk.register.updates()[-1]))
    assert last["given_up"] == [{"record": record, "reason": "gone"}] and "PROBLEM" not in desk.run("check")


def test_case_12_a_file_lost_after_the_recovery_is_still_needed(desk):
    """Claude review r2, finding G1: the records of one file were there at the recovery, those of the other were loaded again
    after it. ``check`` and a stopped ``replay`` say that a file is missing, not that it was given up."""
    empty = desk.backup()
    kept = desk.load(entry_of(scope=desk.scope))
    desk.window(("verify", kept[0]))
    copy = desk.backup()
    for number in (2, 3):
        desk.load(entry_of(scope=desk.scope))
    again, gone = (json.loads(desk.register.read(i)) for i in [i for i in desk.register.items() if i.type == "entry"][1:])
    lost = [value["records"][0]["id"] for value in (again, gone)]
    desk.window(*(("verify", record) for record in lost))
    desk.restore(copy)
    first, second, third = (desk.register.files / f"{i.sha256}.json" for i in desk.register.items() if i.type == "entry")
    third.unlink()
    desk.run("recover", given_up(desk, *lost), "--pin-removed")
    out = desk.run("check", code=1)  # the second file can be loaded again
    assert out.count("lost before the last recovery") == 1 and out.count("PROBLEM") == 1 and "lacks rows" in out
    kept_bytes, again_bytes = first.read_bytes(), second.read_bytes()
    first.unlink()
    out = desk.run("check", code=1)
    assert out.count("PROBLEM the file of entry file") == 2 and "lost before" not in out and "CARVIS_BRAIN_PIN" not in out
    after = desk.backup()
    desk.restore(empty)
    out = desk.run("replay", code=1)
    assert "stopped at" in out and first.name[:12] in out and "lost before" not in out
    desk.restore(after)
    first.write_bytes(kept_bytes)
    desk.run("load", second)
    second.unlink()
    assert "lost before" not in desk.run("check", code=1)  # its rows are there
    second.write_bytes(again_bytes)
    desk.window(("verify", lost[0]))
    second.unlink()
    desk.restore(after)
    out = desk.run("replay", code=1)  # a later update names it
    assert second.name[:12] in out and "lost before" not in out
    second.write_bytes(again_bytes)
    out = desk.run("replay", who=PUBLISHER, code=1)  # who cannot verify, and is told about the third file
    assert "stopped at" in out and f"lost before the last recovery: entry file {third.name[:12]}" in out
    desk.run("replay")
    assert "PROBLEM" not in desk.run("check")
    third.write_bytes(b"{}")
    assert "is damaged" in desk.run("check", code=1)
    third.unlink()
    done = desk.backup()
    desk.load(entry_of(scope=desk.scope))
    (desk.register.files / f"{desk.register.items()[-1].sha256}.json").unlink()
    desk.restore(done)
    assert "not loaded" in desk.run("replay", code=1)  # lost after the recovery


def test_case_12_given_up_although_the_file_is_there(desk):
    """The reviewer decides that all its records no longer count: then their rows are not missing."""
    empty = desk.backup()
    records = desk.load(entry_of(scope=desk.scope))
    desk.window(*(("verify", r) for r in records))
    desk.restore(empty)
    desk.run("recover", given_up(desk, *records), "--pin-removed")
    assert desk.rows("SELECT 1 FROM carvis.evidence_records") == [] and "PROBLEM" not in desk.run("check")


def test_case_12_replay_says_that_a_file_is_missing(desk):
    """Codex review r1, finding 2: also if no update needs the file."""
    empty = desk.backup()
    desk.load(entry_of(scope=desk.scope))
    kept = desk.load(entry_of(scope=desk.scope))
    (desk.register.files / f"{desk.register.items()[0].sha256}.json").unlink()
    desk.restore(empty)
    out = desk.run("replay", code=1)
    assert "not loaded" in out and "is missing" in out and "added entry file" in out
    assert len(desk.rows("SELECT 1 FROM carvis.evidence_records WHERE id = %s", kept[0])) == 1


def test_one_writing_command_at_a_time(desk):
    """Codex review r1, finding 3: so a load cannot be listed before an ``end_rights`` and inserted after it."""
    file = desk.file(as_json(entry_of(scope=desk.scope)))
    with psycopg.connect(desk.urls[PUBLISHER], autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(hashtextextended('carvis.brain.updates', 0))")
        for command in (["open"], ["apply", file], ["load", file], ["replay"], ["recover", file, "--pin-removed"]):
            assert "another command is writing" in desk.run(*command, code=1)
        assert desk.register.items() == []
        for command in (["check"], ["review"]):
            desk.run(*command)
    desk.run("load", file)


def test_a_recovery_that_the_database_refuses_is_not_listed(desk):
    empty = desk.backup()
    record = desk.load(entry_of(scope=desk.scope))[0]
    desk.window(("verify", record))
    desk.restore(empty)
    desk.run("recover", desk.file({"schema": "carvis-given-up/1", "given_up": [{"record": record, "reason": 5}]}),
             "--pin-removed", code=1)
    assert [item.kind for item in desk.register.items() if item.type == "update"] == ["open", "apply", "open"]


def test_a_malformed_decision_is_refused_by_the_database_first(desk):
    """Claude review r2, finding G2: an update file made by hand ends in a refusal and is not listed."""
    desk.load(entry_of(scope=desk.scope))
    desk.run("open")
    number, _, head = desk.head()
    for decision in ({}, {"decision": "end_rights"}, "end_rights", {"decision": ["end_rights"]}):
        file = desk.file(update_text("apply", number + 1, head, decisions=[decision]))
        assert "Traceback" not in desk.run("apply", file, code=1)
    assert len(desk.register.updates()) == 1


def test_case_15_a_right_ends_only_after_a_load_that_died(desk, monkeypatch):
    """Otherwise ``replay`` would load the file before the end of the right, and its records would end in another state."""
    first, real = entry_of(scope=desk.scope), entries.load
    desk.load(first)
    empty = desk.backup()

    def dies(entry, keep=True):
        if keep:
            raise Killed
        return real(entry, keep)
    with monkeypatch.context() as patch:
        patch.setattr(entries, "load", dies)
        with pytest.raises(Killed):
            desk.run("load", desk.file(as_json(entry_of(SECOND, scope=desk.scope, earlier=first))))
    path = desk.prepare(("end_rights", str(first.document.id)))
    desk.run("open")
    assert "whose document this update ends; run `replay`" in desk.run("apply", path, code=1)
    desk.run("replay")
    desk.run("apply", path)
    states = desk.states()
    desk.restore(empty)
    desk.run("replay")
    assert desk.states() == states and set(states.values()) == {(1, "withdrawn", "rights")}


def test_case_12_a_recovery_killed_at_every_step(desk):
    kept = desk.load(entry_of(scope=desk.scope))
    desk.window(("verify", kept[0]))
    copy = desk.backup()
    lost = desk.load(entry_of(scope=desk.scope))
    desk.window(("verify", lost[0]))
    item = [i for i in desk.register.items() if i.type == "entry"][1]
    (desk.register.files / f"{item.sha256}.json").unlink()
    file = given_up(desk, lost[0])
    saved = desk.folder / "saved"
    shutil.copytree(desk.folder / "register", saved)
    at = 0
    while True:
        at += 1
        desk.restore(copy)
        shutil.rmtree(desk.folder / "register")
        shutil.copytree(saved, desk.folder / "register")
        patch = killing(desk, at)
        try:
            desk.run("recover", file, "--pin-removed")
            died = False
        except Killed:
            died = True
            desk.capsys.readouterr()
        finally:
            patch.undo()
        if not died:
            break
        if desk.head()[1] != "recover":
            assert "PROBLEM" in desk.run("check", code=1) and "run `" in desk.run("pin", code=1)
            if desk.register.updates()[-1].kind == "recover":
                desk.run("replay")
            else:
                desk.run("recover", file, "--pin-removed")
        assert desk.states()[kept[0]] == (2, "quarantined", None) and desk.head()[:2] == (4, "recover")
        assert [u.kind for u in desk.register.updates()] == ["open", "apply", "open", "recover"]
        assert "PROBLEM" not in desk.run("check")
    assert at > 10


def test_case_12_an_update_file_is_lost(desk):
    """Nobody can say what it decided: nothing goes on until the register has it again."""
    records = desk.load(entry_of(scope=desk.scope))
    copy = desk.backup()
    desk.window(("verify", records[0]))
    item = desk.register.updates()[1]
    file = desk.register.files / f"{item.sha256}.json"
    data = file.read_bytes()
    desk.restore(copy)
    file.unlink()
    for command in (["replay"], ["recover", given_up(desk), "--pin-removed"]):
        assert "the file of update 2 (apply) is missing" in desk.run(*command, code=1)
    assert "PROBLEM the file of update 2 (apply) is missing" in desk.run("check", code=1)
    file.write_bytes(data)
    desk.run("replay")
    assert "PROBLEM" not in desk.run("check")


def test_case_15_the_end_of_a_right_is_itself_lost(desk):
    """With ``replay`` and with ``recover``; and its file is not loaded by hand afterwards."""
    first = entry_of(scope=desk.scope)
    records = desk.load(first)
    desk.window(("verify", records[0]))
    copy = desk.backup()
    other = desk.load(entry_of(scope=desk.scope))
    desk.window(("verify", other[0]))
    desk.window(("end_rights", str(first.document.id)))
    desk.restore(copy)
    assert "the right to this document has ended" in desk.run("load", desk.file(as_json(first)), code=1)
    item = [i for i in desk.register.items() if i.type == "entry"][1]
    (desk.register.files / f"{item.sha256}.json").unlink()
    desk.run("replay", code=1)
    desk.run("recover", given_up(desk, other[0]), "--pin-removed")
    assert desk.states()[records[0]] == (2, "withdrawn", "rights")
    assert "the right to this document has ended" in desk.run("load", desk.file(as_json(first)), code=1)
    path = desk.prepare(("reapprove", records[0]))
    desk.run("open")
    assert "brain_decisions_ended" in desk.run("apply", path, code=1)


def test_a_file_is_loaded_by_hand_only_in_its_turn(desk):
    """While updates are missing: one that stands before them, but none that is new or stands after them."""
    first = as_json(entry_of(scope=desk.scope))
    clean = desk.backup()
    desk.run("load", desk.file(first))
    desk.window(("verify", first["records"][0]["id"]))
    second = as_json(entry_of(scope=desk.scope))
    desk.run("load", desk.file(second))
    desk.restore(clean)
    for value in (second, as_json(entry_of(scope=desk.scope))):
        assert "run `replay`" in desk.run("load", desk.file(value), code=1)
    count = len(desk.register.items())
    desk.run("load", desk.file(first))
    assert len(desk.register.items()) == count
    desk.run("replay")
    assert "PROBLEM" not in desk.run("check")


def test_a_file_that_the_database_refuses_is_not_registered(desk):
    value = as_json(entry_of(scope=uuid.UUID(str(entries.new_id()))))
    assert "refused" in desk.run("load", desk.file(value), code=1) and desk.register.items() == []
    assert desk.rows("SELECT count(*) FROM carvis.source_documents") == [(0,)]


# --- changed rows (case 30) ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("statement, found", [
    ("UPDATE carvis.evidence_records SET content = content || ' ' WHERE id = %(r)s", "record {r}: content differs"),
    ("UPDATE carvis.evidence_records SET digest = repeat('0', 64) WHERE id = %(r)s", "record {r}: digest differs"),
    ("UPDATE carvis.evidence_records SET axle = NULL WHERE id = %(r)s", "record {r}: axle differs"),
    ("UPDATE carvis.evidence_records SET year_to = 2022 WHERE id = %(r)s", "record {r}: year_to differs"),
    ("DELETE FROM carvis.evidence_dependencies WHERE record_id = %(p)s AND ordinal = 1", "record {p}: requirements differs"),
    ("UPDATE carvis.evidence_dependencies SET role = 'value' WHERE record_id = %(p)s AND ordinal = 1",
     "record {p}: requirements differs"),
    ("UPDATE carvis.brain_decisions SET decision = 'reject' WHERE record_id = %(r)s", "the decision about record {r} differs"),
    ("DELETE FROM carvis.brain_decisions WHERE record_id = %(r)s", "the decision about record {r} differs"),
    ("INSERT INTO carvis.brain_decisions (record_id, version, update_number, decision, digest) SELECT id, 1, 2, 'verify', digest "
     "FROM carvis.evidence_records WHERE id = %(p)s", "the decision about record {p} differs"),
    ("INSERT INTO carvis.brain_ended_documents SELECT id, 2 FROM carvis.source_documents", "documents whose right has ended"),
    ("UPDATE carvis.brain_updates SET content = content || ' ' WHERE number = 1", "update 1 does not fit"),
    ("UPDATE carvis.brain_updates SET content = '[1]' WHERE number = 1", "not that of an update"),
    ("UPDATE carvis.brain_updates SET kind = 'recover' WHERE number = 2", "update 2 does not fit"),
    ("DELETE FROM carvis.evidence_records WHERE id = %(p)s", "lacks rows of entry file")])
def test_case_30_check_names_a_changed_row(desk, statement, found):
    value = as_json(entry_of(scope=desk.scope))
    desk.run("load", desk.file(value))
    ids = {"r": value["records"][0]["id"],
           "p": next(r["id"] for r in value["records"] if json.loads(r["content"])["kind"] == "procedure")}
    desk.window(("verify", ids["r"]))
    assert "PROBLEM" not in desk.run("check")
    with psycopg.connect(desk.database.db_admin) as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(statement, ids)
    out = desk.run("check", code=1)
    assert found.format(**ids) in out, out


def test_check_accepts_every_kind_of_update(desk):
    """Ended rights with a record that was never decided and one that was loaded later, and a recovery."""
    first = entry_of(scope=desk.scope)
    records = desk.load(first)
    desk.window(("verify", records[0]), ("reject", records[1]))
    desk.window(("end_rights", str(first.document.id)))
    with psycopg.connect(desk.database.db_admin) as conn:
        add_source(conn, desk.scope, True)
    copy = desk.backup()
    desk.load(entry_of(scope=desk.scope))
    desk.run("check")
    entries.load(entry_of(SECOND, scope=desk.scope, earlier=first))  # into the ended document, around the commands
    assert "PROBLEM" not in desk.run("check")
    desk.restore(copy)
    out = desk.run("check", code=1)
    assert re.findall("PROBLEM (.*)", out) == [f"the database lacks rows of {desk.register.items()[-1].name}"]
    desk.run("replay")
    desk.run("check")
