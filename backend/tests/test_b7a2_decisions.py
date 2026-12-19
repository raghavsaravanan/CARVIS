# ci-shard: db-11
"""M2 B7a-2: update windows and decisions about evidence, on real PostgreSQL 16 at revision 0016.

Each test names the acceptance case of the accepted protocol (``docs/architecture/13-evidence-protocol.md`` section 8). One
database is migrated for the module and the history in it only grows. The wait of 30 seconds is replaced by a short one,
except in ``test_the_wait_is_real``.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from brain.entries import new_id
from db.roles import LOADER_ROLE, PUBLISHER_ROLE, REVIEWER_ROLE
from tests.test_b1_migrations import _sql, admin_url, scratch_database  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, ok, run_alembic
from tests.test_b7a_knowledge import DOCUMENT, GLOBAL, RIGHTS, add, add_source, as_app, content

HEAD = "0016_evidence_decisions"
ROLES = {"b7_reviewer": (REVIEWER_ROLE,), "b7_publisher": (PUBLISHER_ROLE,), "b7_both": (REVIEWER_ROLE, PUBLISHER_ROLE),
         "b7_none": ()}
REVIEWER, PUBLISHER, BOTH, NONE = ROLES
INSERT = "INSERT INTO carvis.brain_updates (content) VALUES (%s)"
PLAN = "SELECT * FROM carvis.brain_update_plan(%s)"
ADMIT = "carvis.brain_updates_admit()"
CONFIRMED = {"confirmed": ["source", "prose"]}
REASONS = ("suspect_conflict", "incorrect_extraction", "superseded")


class Brain:
    """The history in the database and the operators' logins."""

    def __init__(self, database, urls, world):
        self.url, self.urls, self.world, self.open_connections = database.db_admin, urls, world, {}
        self.admit = self.rows("SELECT pg_get_functiondef(%s::regprocedure)", ADMIT)[0][0]
        assert self.admit.count("pg_sleep(30)") == 1

    def connection(self, login=None):
        """One connection for each login, in autocommit mode; a test that needs two sessions opens its own."""
        if login not in self.open_connections or self.open_connections[login].closed:
            self.open_connections[login] = psycopg.connect(self.urls[login] if login else self.url, autocommit=True)
        return self.open_connections[login]

    def close(self) -> None:
        for conn in self.open_connections.values():
            conn.close()

    def rows(self, statement, *params) -> list:
        return self.connection().execute(statement, params or None).fetchall()

    def wait(self, seconds) -> None:
        self.connection().execute(self.admit.replace("pg_sleep(30)", f"pg_sleep({seconds})"))

    def newest(self) -> tuple:
        rows = self.rows("SELECT number, head, kind FROM carvis.brain_updates ORDER BY number DESC LIMIT 1")
        return rows[0] if rows else (0, "0" * 64, None)

    def text(self, kind, ahead=0, **fields) -> str:
        number, head, _ = self.newest()
        return json.dumps({"schema": "carvis-update/1", "number": number + 1 + ahead, "previous": head, "kind": kind, **fields})

    def send(self, login, text, statement=INSERT) -> None:
        self.connection(login).execute(statement, (text,))

    def open(self, login=REVIEWER) -> None:
        """A window is open afterwards."""
        if self.newest()[2] != "open":
            self.send(login, self.text("open"))

    def apply(self, login, *decisions) -> None:
        self.open()
        self.send(login, self.text("apply", decisions=list(decisions)))

    def source(self, scope="sim") -> dict:
        with psycopg.connect(self.url) as conn:
            return add_source(conn, self.world["scope"][scope], True)

    def record(self, source=None, state="pending", kind="specification", requires=(), scope="sim", **changes) -> str:
        p = {**self.world, "source": {**self.world["source"], **({scope: source} if source else {})}}
        with psycopg.connect(self.url) as conn:
            if scope != "sim":  # ``content`` makes fictional evidence only for the place called "sim"
                p = {"scope": {"sim": p["scope"][scope]}, "source": {"sim": p["source"][scope]}}
            record = add(conn, p, "sim", kind, requires, **changes)
        path = {"pending": (), "verified": ("verify",), "rejected": ("reject",), "published": ("verify", "publish"),
                "quarantined": ("verify", "quarantine"), "withdrawn": ("verify", "withdraw")}[state]
        for decision in path:
            self.apply(PUBLISHER if decision == "publish" else REVIEWER, self.decide(decision, record))
        return record

    def digest(self, record) -> str:
        return self.rows("SELECT digest FROM carvis.evidence_records WHERE id = %s", record)[0][0]

    def decide(self, decision, record, **changes) -> dict:
        extra = {"withdraw": {"reason": "superseded"}, "verify": CONFIRMED, "reapprove": CONFIRMED}.get(decision, {})
        value = {"decision": decision, "record": record, "digest": self.digest(record), **extra, **changes}
        return {k: v for k, v in value.items() if v is not ...}

    def state(self, record) -> tuple:
        """(version, state, reason) of the latest decision."""
        rows = self.rows("SELECT version, state, reason FROM carvis.brain_decisions WHERE record_id = %s "
                         "ORDER BY version DESC LIMIT 1", record)
        return rows[0] if rows else (0, "pending", None)

    def recovery(self, **changes) -> dict:
        records = [{"record": str(i), "digest": d} for i, d in self.rows("SELECT id, digest FROM carvis.evidence_records")]
        ended = [str(i) for i, in self.rows("SELECT document_id FROM carvis.brain_ended_documents")]
        return {"records": records, "ended_documents": ended, "given_up": [], **changes}

    def outcome(self, login, text, statement=INSERT) -> str | None:
        """The constraint name or SQLSTATE of the refusal, or None. Nothing is kept."""
        try:
            with self.connection(login).transaction(force_rollback=True):
                self.connection(login).execute(statement, (text,))
        except psycopg.Error as exc:
            return exc.diag.constraint_name or exc.sqlstate
        return None

    def tries(self, login, *decisions) -> str | None:
        self.open()
        text = self.text("apply", decisions=list(decisions))
        found = self.outcome(login, text)
        assert self.outcome(login, text, PLAN) == found  # the check without the wait says the same
        return found


@pytest.fixture(scope="module")
def empty_database(admin_url):  # noqa: F811
    yield from scratch_database(admin_url)


@pytest.fixture(scope="module")
def shared(empty_database):
    database = empty_database
    migrator = database.login(MIGRATOR, "CREATEROLE")
    _sql(database.admin, f"ALTER DATABASE {database.database} OWNER TO {MIGRATOR}")
    ok(run_alembic(migrator, "upgrade", HEAD))
    urls = {}
    for login, roles in ROLES.items():
        urls[login] = database.login(login)
        for role in roles:  # as the migration login does it for an operator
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


# --- the history and the window (case 7) -----------------------------------------------------------------------------

def test_one_history(brain):
    """The first update has number 1 and 64 zeros; the head is the SHA-256 of exactly what was sent; the login and the
    kind are the database's; an empty ``apply`` closes a window."""
    if brain.newest()[0] == 0:
        assert brain.outcome(REVIEWER, brain.text("open").replace("0" * 64, "1" * 64)) == "brain_updates_chain"
    brain.open()
    number, head, _ = brain.newest()
    text = "  " + brain.text("apply", decisions=[])
    brain.send(PUBLISHER, text)
    row = brain.rows("SELECT number, previous, kind, content, head, login, created_at <= now() "
                     "FROM carvis.brain_updates ORDER BY number DESC LIMIT 1")[0]
    assert row == (number + 1, head, "apply", text, hashlib.sha256(text.encode()).hexdigest(), PUBLISHER, True)
    chain = brain.rows("SELECT number, previous, head FROM carvis.brain_updates ORDER BY number")
    assert [n for n, *_ in chain] == list(range(1, len(chain) + 1))
    assert [p for _, p, _ in chain] == ["0" * 64, *(h for *_, h in chain[:-1])]


def test_case_7_only_in_a_committed_window(brain):
    brain.apply(REVIEWER)  # closed
    applied = brain.text("apply", decisions=[])
    assert brain.outcome(REVIEWER, applied) == brain.outcome(REVIEWER, applied, PLAN) == "brain_updates_window"
    assert brain.outcome(REVIEWER, brain.text("recover", **brain.recovery())) == "brain_updates_window"
    opened = brain.text("open")
    following = json.dumps({"schema": "carvis-update/1", "number": json.loads(opened)["number"] + 1,
                            "previous": hashlib.sha256(opened.encode()).hexdigest(), "kind": "apply", "decisions": []})
    with psycopg.connect(brain.urls[REVIEWER]) as conn:  # in the transaction of its ``open``, also behind a savepoint
        conn.execute("SAVEPOINT s")
        conn.execute(INSERT, (opened,))
        conn.execute("RELEASE SAVEPOINT s")
        for statement in (INSERT, PLAN):
            with pytest.raises(psycopg.Error) as exc, conn.transaction():
                conn.execute(statement, (following,))
            assert exc.value.diag.constraint_name == "brain_updates_window"
        assert brain.outcome(REVIEWER, following) == "brain_updates_chain"  # nobody else sees that ``open``
        conn.commit()
    assert brain.outcome(REVIEWER, following) is None
    brain.send(REVIEWER, following)
    assert brain.outcome(REVIEWER, following) == brain.outcome(REVIEWER, following, PLAN) == "brain_updates_chain"  # again


@pytest.mark.parametrize("field, value", [
    ("number", 0), ("number", 10 ** 6), ("number", "text"), ("number", None), ("previous", "0" * 64), ("previous", None),
    ("schema", "carvis-update/2"), ("kind", "close"), ("kind", None), ("decisions", {}), ("decisions", ...), ("extra", 1)])
def test_case_7_wrong_numbers_heads_and_forms(brain, field, value):
    brain.open()
    update = json.loads(brain.text("apply", decisions=[]))
    good = json.dumps(update)
    assert brain.outcome(REVIEWER, good) is None
    update[field] = str(update["number"]) if value == "text" else value
    text = json.dumps({k: v for k, v in update.items() if v is not ...})
    assert brain.outcome(REVIEWER, text) == (
        "brain_updates_chain" if value in (0, 10 ** 6, "0" * 64) else "brain_updates_form")


@pytest.mark.parametrize("text", ["", "[]", "x", "{}", None, '{"a": 1, "a": 1}'])
def test_content_is_one_object(brain, text):
    assert brain.outcome(REVIEWER, text) == "brain_updates_form"


def test_keys_are_unique_and_the_size_is_limited(brain):
    brain.open()
    record = brain.record()
    text = brain.text("apply", decisions=[brain.decide("reject", record)])
    assert brain.outcome(REVIEWER, text) is None
    assert brain.outcome(REVIEWER, text.replace('"decision": "reject"', '"decision": "verify", "decision": "reject"')) == (
        "brain_updates_form")
    assert brain.outcome(REVIEWER, text + " " * (4 * 1024 * 1024 - len(text))) is None
    assert brain.outcome(REVIEWER, text + " " * (4 * 1024 * 1024 - len(text) + 1)) == "brain_updates_form"


@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_an_old_snapshot_is_refused(brain, isolation):
    with psycopg.connect(brain.urls[REVIEWER]) as conn:
        conn.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        with pytest.raises(psycopg.Error) as exc:
            conn.execute(INSERT, (brain.text("open"),))
    assert exc.value.sqlstate == "25000"


def test_case_7_two_at_the_same_time(brain):
    record = brain.record(state="verified")
    brain.open()
    brain.wait(1)
    texts = [brain.text("apply", decisions=[brain.decide(d, record)]) for d in ("quarantine", "withdraw")]
    with ThreadPoolExecutor(2) as pool:
        tries = [pool.submit(brain.send, login, text) for login, text in zip((REVIEWER, BOTH), texts)]
        errors = [t.exception(timeout=30) for t in tries]
    assert [type(e) for e in errors if e] == [psycopg.errors.UniqueViolation]
    assert brain.state(record)[:2] == (2, "quarantined" if errors[0] is None else "withdrawn")


def test_the_wait_is_real(brain):
    """Case 7: at least 30 s between the visible ``open`` and the commit, with the function exactly as shipped; an ``open``
    does not wait."""
    brain.apply(REVIEWER)
    brain.wait(30)
    assert brain.rows("SELECT pg_get_functiondef(%s::regprocedure)", ADMIT)[0][0] == brain.admit
    start = time.monotonic()
    brain.open()
    opened = time.monotonic()
    brain.send(REVIEWER, brain.text("apply", decisions=[]))
    assert opened - start < 10 and 30 <= time.monotonic() - opened < 60


def test_everything_is_checked_again_after_the_wait(brain):
    """The reviewer loses the role during the wait."""
    brain.open()
    before = brain.newest()
    brain.wait(2)
    text = brain.text("apply", decisions=[])
    with ThreadPoolExecutor(1) as pool:
        sending = pool.submit(brain.send, REVIEWER, text)
        time.sleep(0.7)
        _sql(brain.urls[MIGRATOR], f"REVOKE {REVIEWER_ROLE} FROM {REVIEWER}")
        try:
            with pytest.raises(psycopg.Error) as exc:
                sending.result(timeout=30)
        finally:
            _sql(brain.urls[MIGRATOR], f"GRANT {REVIEWER_ROLE} TO {REVIEWER} WITH INHERIT TRUE, SET FALSE")
    assert exc.value.diag.constraint_name == "brain_updates_role" and brain.newest() == before


# --- who may decide what, and from which state (cases 13 and 14) ------------------------------------------------------

FROM = {"verify": ("pending", "rejected"), "reject": ("pending", "quarantined"), "publish": ("verified",),
        "withdraw": ("verified", "published", "quarantined", "withdrawn"), "quarantine": ("verified", "published"),
        "reapprove": ("quarantined", "withdrawn")}
TO = {"verify": "verified", "reject": "rejected", "publish": "published", "withdraw": "withdrawn",
      "quarantine": "quarantined", "reapprove": "verified"}


@pytest.mark.parametrize("state", ["pending", "verified", "rejected", "published", "quarantined", "withdrawn"])
def test_case_13_transitions(brain, state):
    """Each decision from each state, by each login."""
    record = brain.record(state=state)
    version = brain.state(record)[0]
    for decision, allowed in FROM.items():
        for login, may in ((REVIEWER, decision != "publish"), (PUBLISHER, decision in ("publish", "quarantine"))):
            expected = "brain_updates_role" if not may else None if state in allowed else "brain_decisions_transition"
            assert brain.tries(login, brain.decide(decision, record)) == expected, (decision, login)
        assert brain.tries(NONE, brain.decide(decision, record)) == "42501"
        if state in allowed:
            login = PUBLISHER if decision == "publish" else REVIEWER
            with psycopg.connect(brain.urls[login]) as conn:
                conn.execute(INSERT, (brain.text("apply", decisions=[brain.decide(decision, record)]),))
                assert conn.execute("SELECT version, decision, state, reason, digest FROM carvis.brain_decisions "
                                    "WHERE record_id = %s ORDER BY version DESC LIMIT 1", (record,)).fetchone() == (
                    version + 1, decision, TO[decision], "superseded" if decision == "withdraw" else None, brain.digest(record))
                conn.rollback()
    assert brain.state(record)[0] == version


def test_case_13_the_kinds_of_update(brain):
    source = brain.source()
    end = {"decision": "end_rights", "document": source["document"]}
    assert brain.tries(REVIEWER, end) is None and brain.tries(PUBLISHER, end) == "brain_updates_role"
    recover = brain.text("recover", **brain.recovery())
    assert brain.outcome(REVIEWER, recover) is None and brain.outcome(PUBLISHER, recover) == "brain_updates_role"
    for login, found in ((REVIEWER, None), (PUBLISHER, None), (NONE, "42501"), (MIGRATOR, "42501")):
        assert brain.outcome(login, brain.text("open")) == found
        assert brain.outcome(login, brain.text("apply", decisions=[])) == found


def test_case_14_a_role_counts_only_with_its_rights(brain):
    """The migration login created the roles and may grant them, but is no reviewer; nor is a member WITHOUT INHERIT, even
    with the right to insert."""
    admin = f"SELECT pg_has_role('{MIGRATOR}', '{REVIEWER_ROLE}', 'MEMBER WITH ADMIN OPTION')"
    assert brain.rows(admin) == [(True,)]
    text = brain.text("open")
    for grant in ("", f"GRANT {REVIEWER_ROLE} TO {NONE} WITH INHERIT FALSE, SET TRUE"):
        if grant:
            _sql(brain.urls[MIGRATOR], grant)
        try:
            with psycopg.connect(brain.url) as conn:
                login = NONE if grant else MIGRATOR
                conn.execute("GRANT USAGE ON SCHEMA carvis TO " + login)
                conn.execute("GRANT INSERT (content) ON carvis.brain_updates TO " + login)
                conn.execute(f"CREATE POLICY t ON carvis.brain_updates FOR INSERT TO {login} WITH CHECK (true)")
                conn.execute(f"SET SESSION AUTHORIZATION {login}")
                with pytest.raises(psycopg.Error) as exc:
                    conn.execute(INSERT, (text,))
                assert exc.value.diag.constraint_name == "brain_updates_role"
        finally:
            if grant:
                _sql(brain.urls[MIGRATOR], f"REVOKE {REVIEWER_ROLE} FROM {NONE}")


def test_case_13_copy_and_merge(brain):
    """The same trigger, however the row comes. PostgreSQL has no COPY into a table with row security, so an operator has
    none; a superuser's COPY, which passes that, still meets the trigger."""
    record = brain.record()
    brain.open()
    for decision, found in (("verify", None), ("publish", "brain_updates_role")):
        text = brain.text("apply", decisions=[brain.decide(decision, record)])
        assert brain.outcome(REVIEWER, text, "MERGE INTO carvis.brain_updates u USING (SELECT %s::text AS t) s ON false "
                                             "WHEN NOT MATCHED THEN INSERT (content) VALUES (s.t)") == found
        for url, code in ((brain.urls[REVIEWER], "0A000"), (brain.url, None if found is None else "23514")):
            with psycopg.connect(url) as conn:
                try:
                    with conn.cursor().copy("COPY carvis.brain_updates (content) FROM STDIN") as copy:
                        copy.write_row((text,))
                    assert code is None and conn.execute("SELECT count(*) FROM carvis.brain_decisions WHERE record_id = %s",
                                                         (record,)).fetchone() == (1,)
                except psycopg.Error as exc:
                    assert exc.sqlstate == code
                conn.rollback()


def test_case_13_nobody_writes_around_the_trigger(brain):
    """Derived columns cannot be supplied; the two tables of results take nothing from anybody; no server role can do
    anything; and nothing is ever changed or removed."""
    record, document = brain.record(state="verified"), brain.source()["document"]
    number = brain.newest()[0]
    decision = ("INSERT INTO carvis.brain_decisions (update_number, record_id, version, decision, digest) VALUES "
                f"({number}, '{record}', 9, 'publish', '{brain.digest(record)}')")
    ended = f"INSERT INTO carvis.brain_ended_documents VALUES ('{document}', {number})"
    content = brain.text("open").replace("'", "''")
    supplied = [f"INSERT INTO carvis.brain_updates (content, {column}) VALUES ('{content}', {value})" for column, value in (
        ("number", 1), ("login", "'x'"), ("head", "'x'"), ("xact", "'1'"), ("created_at", "now()"), ("kind", "'open'"))]
    plain = f"INSERT INTO carvis.brain_updates (content) VALUES ('{content}')"
    call = "SELECT * FROM carvis.brain_update_plan('x')"
    changes = [f"{verb} carvis.{table}{rest}" for table, column in (
        ("brain_updates", "kind"), ("brain_decisions", "reason"), ("brain_ended_documents", "update_number"))
        for verb, rest in (("UPDATE", f" SET {column} = {column}"), ("DELETE FROM", ""), ("TRUNCATE", " CASCADE"))]

    def found(login, statement):
        with psycopg.connect(brain.urls.get(login, brain.url)) as conn:
            if login not in brain.urls:
                conn.execute(f"SET ROLE {login}")
            with pytest.raises(psycopg.Error) as exc:
                conn.execute(statement)
            return exc.value.sqlstate
    for login in (REVIEWER, PUBLISHER, BOTH):
        assert {found(login, s) for s in (decision, ended, *supplied, *changes)} == {"42501"}
    for role in ("carvis_app", "carvis_worker", LOADER_ROLE, NONE, MIGRATOR, "carvis_bootstrap"):
        assert {found(role, s) for s in (decision, ended, plain, call, *changes)} == {"42501"}, role
    assert found("carvis_owner", decision) == found("carvis_owner", plain) == "42501"  # forced row security
    with psycopg.connect(brain.url) as conn:  # not even a superuser, while the triggers are on
        conn.execute("INSERT INTO carvis.brain_ended_documents VALUES (%s, %s)", (document, number))
        for statement in changes:
            with pytest.raises(psycopg.Error) as exc, conn.transaction():
                conn.execute(statement)
            assert exc.value.diag.constraint_name == "brain_immutable", statement
        conn.rollback()


def test_case_14_reviewer_and_publisher_are_two_logins(brain):
    """By login, about the latest review: who reviewed first may publish what another login reviewed again."""
    record = brain.record()
    brain.apply(BOTH, brain.decide("verify", record))
    assert brain.tries(BOTH, brain.decide("publish", record)) == "brain_decisions_two_logins"
    assert brain.tries(PUBLISHER, brain.decide("publish", record)) is None
    brain.apply(REVIEWER, brain.decide("withdraw", record))
    brain.apply(REVIEWER, brain.decide("reapprove", record))
    assert brain.tries(BOTH, brain.decide("publish", record)) is None


def test_case_14_reasons(brain):
    record = brain.record(state="published")
    for reason in REASONS:
        assert brain.tries(REVIEWER, brain.decide("withdraw", record, reason=reason)) is None
    for reason in ("rights", "other", "", None, 1):
        assert brain.tries(REVIEWER, brain.decide("withdraw", record, reason=reason)) == "brain_decisions_reason"
    assert brain.tries(REVIEWER, brain.decide("withdraw", record, reason=...)) == "brain_decisions_form"
    assert brain.tries(REVIEWER, brain.decide("quarantine", record, reason="superseded")) == "brain_decisions_form"


def test_what_a_decision_names(brain):
    one, two = brain.record(), brain.record()
    verify = brain.decide("verify", one)
    for changes, found in (
            ({"confirmed": ["source"]}, "brain_decisions_confirmed"), ({"confirmed": True}, "brain_decisions_confirmed"),
            ({"confirmed": ...}, "brain_decisions_form"), ({"digest": brain.digest(two)}, "brain_decisions_record"),
            ({"digest": None}, "brain_decisions_record"), ({"record": str(uuid.uuid4())}, "brain_decisions_record"),
            ({"record": one.upper()}, "brain_decisions_form"), ({"record": 1}, "brain_decisions_form"),
            ({"record": ...}, "brain_decisions_form"), ({"decision": "recover"}, "brain_decisions_form"),
            ({"decision": ...}, "brain_decisions_form"), ({"document": one}, "brain_decisions_form")):
        assert brain.tries(REVIEWER, {k: v for k, v in {**verify, **changes}.items() if v is not ...}) == found, changes
    assert brain.tries(REVIEWER, "verify") == brain.tries(REVIEWER, None) == "brain_decisions_form"
    assert brain.tries(REVIEWER, verify, brain.decide("reject", one)) == "brain_decisions_once"
    assert brain.tries(REVIEWER, verify, brain.decide("reject", two)) is None
    assert brain.tries(REVIEWER, verify, brain.decide("publish", two)) == "brain_updates_role"  # all or nothing


def test_an_unresolved_record_is_not_verified(brain):
    record = brain.record(unresolved=["which bolt"])
    assert brain.tries(REVIEWER, brain.decide("verify", record)) == "brain_decisions_unresolved"
    assert brain.tries(REVIEWER, brain.decide("reject", record)) is None
    brain.open()  # a recovery puts it into quarantine, from where it is not approved again either
    brain.send(REVIEWER, brain.text("recover", **brain.recovery()))
    assert brain.state(record)[1] == "quarantined"
    assert brain.tries(REVIEWER, brain.decide("reapprove", record)) == "brain_decisions_unresolved"


def test_reapprove_needs_the_confirmations(brain):
    record = brain.record(state="withdrawn")
    for confirmed in (["source"], ["prose", "source"], True):
        assert brain.tries(REVIEWER, brain.decide("reapprove", record, confirmed=confirmed)) == "brain_decisions_confirmed"
    assert brain.tries(REVIEWER, brain.decide("reapprove", record, confirmed=...)) == "brain_decisions_form"
    assert brain.tries(REVIEWER, brain.decide("reapprove", record)) is None


# --- requirements (case 15a) -----------------------------------------------------------------------------------------

def test_case_15a_what_a_published_record_requires_is_published(brain):
    """Directly and through another record; the update itself counts, and what it takes away too."""
    value = brain.record(state="verified")
    warning = brain.record(kind="warning", requires=[(value, "value")], state="verified")
    procedure = brain.record(kind="procedure", requires=[(warning, "warning")], state="verified")
    publish = {r: brain.decide("publish", r) for r in (value, warning, procedure)}
    assert brain.tries(PUBLISHER, publish[procedure], publish[warning]) == "brain_decisions_requires"
    assert brain.tries(PUBLISHER, publish[procedure], publish[value]) == "brain_decisions_requires"
    assert brain.tries(PUBLISHER, *publish.values()) is None
    brain.apply(PUBLISHER, publish[value], publish[warning])
    assert brain.tries(PUBLISHER, publish[procedure]) is None
    assert brain.tries(PUBLISHER, publish[procedure], brain.decide("quarantine", value)) == "brain_decisions_requires"
    end = {"decision": "end_rights", "document": brain.world["source"]["sim"]["document"]}
    assert brain.tries(BOTH, publish[procedure], end) == "brain_decisions_ended"
    brain.apply(REVIEWER, brain.decide("withdraw", value))  # nothing keeps a value from being withdrawn
    assert brain.state(warning)[1] == "published"
    assert brain.tries(PUBLISHER, publish[procedure]) == "brain_decisions_requires"


def test_case_15a_a_requirement_from_an_ending_source(brain):
    source = brain.source()
    value = brain.record(source, "published")
    warning = brain.record(kind="warning", requires=[(value, "value")], state="verified")
    end = {"decision": "end_rights", "document": source["document"]}
    assert brain.tries(PUBLISHER, brain.decide("publish", warning)) is None
    _sql(brain.urls[MIGRATOR], f"GRANT {REVIEWER_ROLE} TO {PUBLISHER} WITH INHERIT TRUE, SET FALSE")
    try:
        assert brain.tries(PUBLISHER, brain.decide("publish", warning), end) == "brain_decisions_requires"
    finally:
        _sql(brain.urls[MIGRATOR], f"REVOKE {REVIEWER_ROLE} FROM {PUBLISHER}")


# --- rights (case 15) ------------------------------------------------------------------------------------------------

def test_case_15_one_rights_row(brain):
    document = brain.source()["document"]
    with psycopg.connect(brain.url) as conn, pytest.raises(psycopg.errors.UniqueViolation) as exc:
        conn.execute(RIGHTS, (document, "synthetic", True, True))
    assert exc.value.diag.constraint_name == "source_rights_one_row"
    with psycopg.connect(brain.url) as conn:  # and none is refused at the commit
        conn.execute(DOCUMENT.replace(" RETURNING id", ""), (brain.world["scope"]["sim"], True))
        with pytest.raises(psycopg.errors.ForeignKeyViolation) as exc:
            conn.commit()
    assert exc.value.diag.constraint_name == "source_documents_rights"


def loaded(conn, brain, source) -> str:
    """A record as the loader adds it, with its ID."""
    p = {**brain.world, "source": {**brain.world["source"], "sim": source}}
    return str(conn.execute("INSERT INTO carvis.evidence_records (id, scope_id, content) VALUES (%s, %s, %s) RETURNING id",
                            (new_id(), p["scope"]["sim"], content(p, "sim", "specification", ()))).fetchone()[0])


@pytest.mark.parametrize("kind", ["end_rights", "recover"])
def test_case_12_and_15_a_record_added_after_the_update_in_its_transaction(brain, kind):
    """By a login that both decides and loads (a person may have both roles): the commit is refused."""
    source = brain.source()
    _sql(brain.urls[MIGRATOR], f"GRANT {LOADER_ROLE} TO {REVIEWER} WITH INHERIT FALSE, SET TRUE")
    try:
        brain.open()
        text = brain.text("recover", **brain.recovery()) if kind == "recover" else brain.text(
            "apply", decisions=[{"decision": "end_rights", "document": source["document"]}])
        before = brain.newest()
        for early in (False, True):  # also when the deferred checks are made to run before the record exists
            with psycopg.connect(brain.urls[REVIEWER]) as conn:
                conn.execute(INSERT, (text,))
                if early:
                    conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
                conn.execute(f"SET LOCAL ROLE {LOADER_ROLE}")
                with pytest.raises(psycopg.Error) as exc:
                    loaded(conn, brain, source)
                    conn.commit()
            assert exc.value.diag.constraint_name == "evidence_records_complete" and brain.newest() == before
        with psycopg.connect(brain.urls[REVIEWER]) as conn:  # before the update it is named, and the commit goes through
            conn.execute(f"SET LOCAL ROLE {LOADER_ROLE}")
            record = loaded(conn, brain, source)
            conn.execute("RESET ROLE")
            conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
            if kind == "recover":  # with the record that only this transaction sees
                mine = {"record": record, "digest": conn.execute("SELECT digest FROM carvis.evidence_records WHERE id = %s",
                                                                 (record,)).fetchone()[0]}
                text = brain.text("recover", **brain.recovery(records=[*brain.recovery()["records"], mine]))
            conn.execute(INSERT, (text,))
        assert brain.state(record)[1] == ("quarantined" if kind == "recover" else "withdrawn")
    finally:
        _sql(brain.urls[MIGRATOR], f"REVOKE {LOADER_ROLE} FROM {REVIEWER}")


@pytest.mark.parametrize("commits", ["during the wait", "after the wait"])
def test_case_15_a_load_under_way(brain, commits):
    """A record whose load began before the right ended is withdrawn with the others."""
    source = brain.source()
    brain.open()
    text = brain.text("apply", decisions=[{"decision": "end_rights", "document": source["document"]}])
    brain.wait(1)
    with ThreadPoolExecutor(1) as pool, psycopg.connect(brain.url) as load:
        record = add(load, {**brain.world, "source": {"sim": source}})
        sending = pool.submit(brain.send, REVIEWER, text)
        time.sleep(0.4 if commits == "during the wait" else 2.5)
        assert not sending.done()
        load.commit()
        sending.result(timeout=30)
    assert brain.state(record) == (1, "withdrawn", "rights")


def test_case_15_excerpts(brain):
    """Without the right to an excerpt a record is neither verified nor approved again nor published."""
    source = brain.source()
    record = brain.record(source, "verified")
    withdrawn = brain.record(source, "withdrawn")
    with psycopg.connect(brain.url, autocommit=True) as conn:  # no shipped path changes a right; the rule is tested alone
        def allow(store, excerpt):
            with conn.transaction():
                conn.execute("SET LOCAL session_replication_role = replica")
                conn.execute("UPDATE carvis.source_rights SET allow_store = %s, allow_excerpt = %s WHERE document_id = %s",
                             (store, excerpt, source["document"]))
        pending = brain.record(source)
        for store, excerpt in ((True, False), (False, True)):
            allow(store, excerpt)
            for login, decision in ((REVIEWER, brain.decide("verify", pending)), (REVIEWER, brain.decide("reapprove", withdrawn)),
                                    (PUBLISHER, brain.decide("publish", record))):
                assert brain.tries(login, decision) == "brain_decisions_rights", (store, excerpt)
            assert brain.tries(REVIEWER, brain.decide("withdraw", record)) is None
        allow(True, True)
        assert brain.tries(PUBLISHER, brain.decide("publish", record)) is None


def test_case_15_an_ended_right_stays_ended(brain):
    """With records in every state and with none; then nothing more can be decided about them, or about one loaded later."""
    source, empty = brain.source(), brain.source()["document"]
    records = [brain.record(source, state) for state in ("pending", "verified", "rejected", "published", "quarantined",
                                                         "withdrawn")]
    other = brain.record(state="verified")
    end = {"decision": "end_rights", "document": source["document"]}
    assert brain.tries(REVIEWER, end, brain.decide("reject", records[0])) == "brain_decisions_ended"
    assert brain.tries(REVIEWER, end, end) == "brain_decisions_once"
    assert brain.tries(REVIEWER, {**end, "document": str(uuid.uuid4())}) == "brain_decisions_document"
    versions = {r: brain.state(r)[0] for r in records}
    brain.apply(REVIEWER, end, {**end, "document": empty}, brain.decide("withdraw", other))
    assert {r: brain.state(r) for r in records} == {r: (v + 1, "withdrawn", "rights") for r, v in versions.items()}
    assert brain.state(other) == (2, "withdrawn", "superseded")
    assert brain.tries(REVIEWER, end) == brain.tries(REVIEWER, {**end, "document": empty}) == "brain_decisions_document"
    late = brain.record(source)
    for record in (*records, late):
        for decision in FROM:
            login = PUBLISHER if decision == "publish" else REVIEWER
            assert brain.tries(login, brain.decide(decision, record)) == "brain_decisions_ended"
    assert brain.state(late)[1] == "pending"


# --- recovery (case 12, the database's part) -------------------------------------------------------------------------

def test_case_12_a_recovery_is_complete(brain):
    source, lost = brain.source(), str(uuid.uuid4())
    ended, kept = brain.record(source, "published"), [brain.record(state=s) for s in ("pending", "published", "withdrawn")]
    kept.append(brain.record(scope="sim2"))
    brain.apply(REVIEWER, {"decision": "end_rights", "document": source["document"]})
    late, gone = brain.record(source), str(uuid.uuid4())
    brain.open()
    full = brain.recovery()
    full["ended_documents"].append(gone)  # lost with its document, known from the register

    def tries(**changes):
        text = brain.text("recover", **{**full, **changes})
        found = brain.outcome(REVIEWER, text)
        assert brain.outcome(REVIEWER, text, PLAN) == found
        return found
    others = [r for r in full["records"] if r["record"] != kept[-1]]
    assert tries(records=others) == "brain_updates_recover_records"  # one of another shop
    assert tries(records=[*full["records"], {"record": lost, "digest": "0" * 64}]) == "brain_updates_recover_records"
    assert tries(records=[*others, {"record": kept[-1], "digest": "0" * 64}]) == "brain_updates_recover_records"
    assert tries(ended_documents=[gone]) == "brain_updates_recover_documents"
    given = {"record": lost, "reason": "its source is gone"}
    assert tries(given_up=[given]) is None
    assert tries(given_up=[{**given, "record": kept[0]}]) == "brain_updates_form"  # named as there and as given up
    assert tries(records=others, given_up=[{**given, "record": kept[-1]}]) == "brain_updates_recover_records"
    for changes in ({"given_up": [{"record": lost}]}, {"given_up": [{**given, "reason": ""}]}, {"given_up": [given, given]},
                    {"given_up": [{**given, "reason": "x" * 501}]}, {"given_up": [{**given, "x": 1}]},
                    {"given_up": [lost]}, {"given_up": [{**given, "record": "x"}]},
                    {"records": [*full["records"], full["records"][0]]}, {"ended_documents": ["x"]},
                    {"ended_documents": [gone, gone]}, {"ended_documents": [None]}, {"ended_documents": {}}):
        assert tries(**changes) == "brain_updates_form", changes
    assert tries(records=[*others, kept[-1]]) == "brain_updates_recover_records"  # not an ID with a digest
    versions = {r["record"]: brain.state(r["record"])[0] for r in full["records"]}
    brain.send(REVIEWER, brain.text("recover", **{**full, "given_up": [given]}))
    assert {r: brain.state(r)[0] for r in versions} == {r: v + 1 for r, v in versions.items()}
    assert {brain.state(r)[1:] for r in kept} == {("quarantined", None)}
    assert brain.state(ended)[1:] == brain.state(late)[1:] == ("withdrawn", "rights")
    assert set(brain.recovery()["ended_documents"]) == set(full["ended_documents"])
    # Then the review, and an ordinary window.
    assert brain.tries(REVIEWER, brain.decide("reapprove", ended)) == "brain_decisions_ended"
    brain.apply(REVIEWER, brain.decide("reapprove", kept[1]), brain.decide("reject", kept[0]))
    brain.apply(PUBLISHER, brain.decide("publish", kept[1]))
    assert brain.state(kept[1])[1] == "published"


@pytest.mark.parametrize("commits", ["during the wait", "after the wait"])
def test_case_12_a_load_under_way(brain, commits):
    """A load that started before the recovery is seen by it, whether it commits during its wait or holds it up."""
    brain.open()
    before = brain.newest()
    text = brain.text("recover", **brain.recovery())
    brain.wait(1)
    with ThreadPoolExecutor(1) as pool, psycopg.connect(brain.url) as load:
        add(load, brain.world)
        sending = pool.submit(brain.send, REVIEWER, text)
        time.sleep(0.4 if commits == "during the wait" else 2.5)
        assert not sending.done()
        load.commit()
        with pytest.raises(psycopg.Error) as exc:
            sending.result(timeout=30)
    assert exc.value.diag.constraint_name == "brain_updates_recover_records" and brain.newest() == before
    brain.wait(0)
    with psycopg.connect(brain.urls[REVIEWER]) as conn, psycopg.connect(brain.url) as load:  # and the other way round
        conn.execute(INSERT, (brain.text("recover", **brain.recovery()),))
        load.execute("SET LOCAL lock_timeout = '300ms'")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            add(load, brain.world)
        conn.rollback()


# --- what the application sees ---------------------------------------------------------------------------------------

def test_the_application_reads_heads_and_the_decisions_of_its_shop(brain):
    mine, other = brain.record(state="published"), brain.record(scope="sim2", state="published")
    with psycopg.connect(brain.url) as conn:
        as_app(conn, brain.world, "a", [brain.world["sim"]])
        assert conn.execute("SELECT number, head, kind FROM carvis.brain_updates ORDER BY number DESC LIMIT 1"
                            ).fetchone() == brain.newest()
        read = "SELECT state FROM carvis.brain_decisions WHERE record_id = %s ORDER BY version DESC LIMIT 1"
        assert conn.execute(read, (mine,)).fetchone() == ("published",) and conn.execute(read, (other,)).fetchone() is None
        for hidden in ("SELECT content FROM carvis.brain_updates", "SELECT login FROM carvis.brain_updates",
                       "SELECT * FROM carvis.brain_ended_documents"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                conn.execute(hidden)
        conn.rollback()
        as_app(conn, brain.world, None, [])
        assert conn.execute("SELECT count(*) FROM carvis.brain_updates").fetchone() == (0,)
    for login in (REVIEWER, PUBLISHER):  # every record of every scope, without any context
        with psycopg.connect(brain.urls[login]) as conn:
            assert conn.execute("SELECT count(*) FROM carvis.evidence_records WHERE id = ANY(%s)",
                                ([mine, other],)).fetchone() == (2,)
