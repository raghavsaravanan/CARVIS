# ci-shard: db-9
"""M2 B7a-1: the knowledge tables and the synthetic partition (D-20) at revision 0011, on real PostgreSQL 16.

Each test names the group of the B7a-1 design that it proves (section 8). One database is migrated for the module. Every
test runs in one transaction that is rolled back, so nothing it writes or drops stays; only the race test commits.

``world`` is the schema exactly as shipped: shops ``ws`` (a, c), ``other`` (b) and the synthetic ``sim`` (a), each with a
scope, and one synthetic source. ``real`` is **not** the shipped schema: inside the test's transaction it drops
``source_documents_synthetic_only``, as the source removal package will, and gives every real scope a source, because the
rules between real scopes cannot be attacked without real rows.
"""
from __future__ import annotations

import json
import uuid

import psycopg
import pytest

from brain.contracts import digest, parse, serialize
from db.catalog import BRAIN_TABLES
from tests.test_b1_migrations import _sql, admin_url, scratch_database  # noqa: F401
from tests.test_b2a_migrations import MIGRATOR, ok, run_alembic
from tests.test_b2a_runtime_login import runtime_login
from tests.test_b2b1_identity import ensure
from tests.test_b2c_v1_postgres import RUNTIME
from tests.test_b7a_contracts import document

HEAD = "0011_knowledge"
GLOBAL = "00000000-0000-7000-8000-000000000001"
RIGHTS = ("INSERT INTO carvis.source_rights (document_id, basis, reference, allow_store, allow_cloud_parse, "
          "allow_external_model, allow_excerpt) VALUES (%s, %s, 'r', %s, false, false, %s)")
REVISION = ("INSERT INTO carvis.document_revisions (document_id, label, sha256, media_type) "
            "VALUES (%s, %s, %s, 'text/plain') RETURNING id")
FRAGMENT = ("INSERT INTO carvis.source_fragments (revision_id, kind, original_text, parser, parser_version) "
            "VALUES (%s, 'text', %s, 'test', '1') RETURNING id")
DOCUMENT = ("INSERT INTO carvis.source_documents (scope_id, synthetic, title, publisher, doc_type, provenance) "
            "VALUES (%s, %s, 'T', 'P', 'service_manual', 'test') RETURNING id")
RECORD = "INSERT INTO carvis.evidence_records (scope_id, content) VALUES (%s, %s)"
CITE = "INSERT INTO carvis.evidence_references (turn_id, evidence_id, state_version, digest) VALUES (%s, %s, 1, %s)"
VEHICLE = "INSERT INTO carvis.vehicles (workspace_id, vin, year, make, model) VALUES (%s, %s, 2020, %s, 'm') RETURNING id"


# --- fixtures and helpers --------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def empty_database(admin_url):  # noqa: F811
    yield from scratch_database(admin_url)  # its own fixture, so a failed setup below still drops it


@pytest.fixture(scope="module")
def prepared(empty_database):
    """The migrated database with users a, b, c, the shops and one synthetic source, committed."""
    database = empty_database
    migrator = database.login(MIGRATOR, "CREATEROLE")
    _sql(database.admin, f"ALTER DATABASE {database.database} OWNER TO {MIGRATOR}")
    ok(run_alembic(migrator, "upgrade", HEAD))
    database.runtime = database.login(RUNTIME)
    assert runtime_login(migrator, "grant", RUNTIME).returncode == 0
    database.world = people_and_shops(database)
    return database


def people_and_shops(database) -> dict:
    p = {who: str(ensure(database.runtime, f"user-{who}")[1][0]) for who in "abc"}
    with psycopg.connect(database.db_admin) as conn:
        for who in "abc":
            p["w" + who] = str(conn.execute("SELECT id FROM carvis.workspaces WHERE personal_owner_user_id = %s",
                                            (p[who],)).fetchone()[0])
        p["scope"], p["source"] = {"global": GLOBAL}, {}
        for name, synthetic, members in (("ws", False, "ac"), ("other", False, "b"), ("sim", True, "a")):
            p[name] = str(uuid.uuid4())
            conn.execute("INSERT INTO carvis.workspaces (id, kind, name, synthetic) VALUES (%s, 'shop', 'S', %s)",
                         (p[name], synthetic))
            for who in members:
                conn.execute("INSERT INTO carvis.memberships VALUES (%s, %s, 'member')", (p[name], p[who]))
            p["scope"][name] = str(conn.execute(
                "INSERT INTO carvis.brain_scopes (kind, workspace_id, synthetic) VALUES ('workspace', %s, %s) "
                "RETURNING id", (p[name], synthetic)).fetchone()[0])
        p["source"]["sim"] = add_source(conn, p["scope"]["sim"], True)
    return p


def add_source(conn, scope, synthetic, document_id=None, label="1", sha="a" * 64) -> dict:
    """A document with rights (or a further revision of one), a revision and a fragment."""
    if document_id is None:
        document_id = conn.execute(DOCUMENT, (scope, synthetic)).fetchone()[0]
        conn.execute(RIGHTS, (document_id, "synthetic" if synthetic else "owned", True, True))
    revision = conn.execute(REVISION, (document_id, label, sha)).fetchone()[0]
    return {"document": str(document_id), "revision_id": str(revision),
            "fragment_ids": [str(conn.execute(FRAGMENT, (revision, "x")).fetchone()[0])]}


@pytest.fixture
def world(prepared) -> dict:
    return {**prepared.world, "source": dict(prepared.world["source"])}


@pytest.fixture
def db(prepared):
    with psycopg.connect(prepared.db_admin) as conn:
        yield conn
        conn.rollback()


@pytest.fixture
def real(db, world) -> dict:
    """Not the shipped schema; see the module text."""
    db.execute("ALTER TABLE carvis.source_documents DROP CONSTRAINT source_documents_synthetic_only")
    db.execute("INSERT INTO carvis.vocabulary (kind, key, label) VALUES ('make', 'acme', 'A'), ('model', 'road', 'R')")
    for name in ("global", "ws", "other"):
        world["source"][name] = add_source(db, world["scope"][name], False)
    return world


def content(p, where="sim", kind="specification", requires=(), **changes) -> str:
    """Content that the database accepts. It is not a full contract document: the two halves are tested apart, and
    together in ``test_contract_content_is_stored_as_it_is``."""
    subject = {"component": "wheel_fastener", "operation": "installation"}
    if kind == "specification":
        subject["property"] = "torque"
    sim = where == "sim"
    value = {"schema": "carvis-evidence/1", "kind": kind, "subject": {} if kind == "procedure_step" else subject,
             "applicability": {"make": "simmotors" if sim else "acme", "model": "sim_one" if sim else "road",
                               "year_from": 2020, "year_to": 2021},
             "unresolved": [], "source": {k: v for k, v in p["source"][where].items() if k != "document"},
             "requires": [{"evidence_id": i, "role": r} for i, r in requires] if requires is not None else None,
             "body": {"nonce": uuid.uuid4().hex}}
    if kind in ("procedure", "procedure_step"):
        value["body"]["procedure_key"] = "wheel-installation"
    for path, v in changes.items():
        node, keys = value, path.split("__")
        for key in keys[:-1]:
            node = node[key]
        node[keys[-1]] = v
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def add(conn, p, where="sim", kind="specification", requires=(), text=None, **changes) -> str:
    return str(conn.execute(RECORD + " RETURNING id", (
        p["scope"][where], text or content(p, where, kind, requires, **changes))).fetchone()[0])


def as_app(conn, p, who, workspaces):
    conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.workspace_ids', %s, true)",
                 (p[who] if who else "", "{" + ",".join(workspaces) + "}" if workspaces else ""))
    conn.execute("SET LOCAL ROLE carvis_app")


def refuses(conn, constraint, statement, params=()):
    """The statement fails with that constraint name or SQLSTATE, and only it is undone."""
    with pytest.raises(psycopg.Error) as exc, conn.transaction():
        conn.execute(statement, params)
    assert constraint in (exc.value.diag.constraint_name, exc.value.sqlstate), str(exc.value)


def refuses_copy(conn, constraint, target, *rows):
    with pytest.raises(psycopg.Error) as exc, conn.transaction(), conn.cursor().copy(f"COPY {target} FROM STDIN") as copy:
        for row in rows:
            copy.write_row(row)
    assert exc.value.diag.constraint_name == constraint


def new_turn(conn, p, workspace, make) -> str:
    """As the application role: a vehicle, its snapshot, a conversation, a call and a turn in that workspace."""
    def one(statement, *params):
        return conn.execute(statement + " RETURNING id", params).fetchone()[0]
    car = conn.execute(VEHICLE, (p[workspace], None, make)).fetchone()[0]
    snapshot = one("INSERT INTO carvis.vehicle_snapshots (vehicle_id, vehicle_version) VALUES (%s, 1)", car)
    conversation = one("INSERT INTO carvis.conversations (vehicle_snapshot_id) VALUES (%s)", snapshot)
    call = one("INSERT INTO carvis.calls (conversation_id) VALUES (%s)", conversation)
    return one("INSERT INTO carvis.turns (call_id, tool_call_id, outcome) VALUES (%s, 't', 'answered')", call)


# --- scopes and the synthetic partition (T-SC, T-SYN) ----------------------------------------------------------------

def test_one_global_scope(db):
    insert = "INSERT INTO carvis.brain_scopes (id, kind, synthetic) VALUES (%s, 'global', %s)"
    refuses(db, "brain_scopes_shape", insert, (str(uuid.uuid4()), False))
    refuses(db, "brain_scopes_shape", insert, (GLOBAL, True))
    refuses(db, "brain_scopes_pkey", insert, (GLOBAL, False))
    refuses(db, "brain_scopes_shape", "INSERT INTO carvis.brain_scopes (kind, synthetic) VALUES ('workspace', false)")


def test_a_scope_has_the_marker_of_its_workspace(db, world):
    insert = "INSERT INTO carvis.brain_scopes (kind, workspace_id, synthetic) VALUES ('workspace', %s, %s)"
    refuses(db, "brain_scopes_workspace_fk", insert, (world["wa"], True))
    refuses(db, "brain_scopes_workspace_key", insert, (world["ws"], False))
    db.execute(insert, (world["wa"], False))


def test_the_synthetic_marker_is_permanent(db, world):
    for workspace, value in ((world["sim"], False), (world["other"], True)):
        refuses(db, "workspaces_synthetic_immutable", "UPDATE carvis.workspaces SET synthetic = %s WHERE id = %s",
                (value, workspace))
    refuses(db, "workspaces_synthetic_shop", "INSERT INTO carvis.workspaces (id, kind, personal_owner_user_id, name, "
            "synthetic) VALUES (gen_random_uuid(), 'personal', gen_random_uuid(), 'x', true)")
    refuses(db, "workspaces_synthetic_immutable", "UPDATE carvis.workspaces SET id = gen_random_uuid() WHERE id = %s",
            (world["wb"],))
    db.execute("UPDATE carvis.workspaces SET name = 'New name' WHERE id = %s", (world["sim"],))


@pytest.mark.parametrize("vin,make", [("JF1VA1C60H9800001", "simmotors"), (None, "Subaru"), (None, "simmotors ")])
def test_a_real_car_cannot_enter_a_synthetic_workspace(db, world, vin, make):
    """At creation and by a later edit, as the application role. An ordinary workspace is unaffected."""
    as_app(db, world, "a", [world["sim"], world["ws"]])
    refuses(db, "vehicles_synthetic_identity", VEHICLE, (world["sim"], vin, make))
    car = db.execute(VEHICLE, (world["sim"], None, "SimMotors")).fetchone()[0]
    refuses(db, "vehicles_synthetic_identity", "UPDATE carvis.vehicles SET vin = %s, make = %s WHERE id = %s",
            (vin, make, car))
    db.execute(VEHICLE, (world["ws"], vin, make))


def test_scopes_of_a_workspace(db, world):
    """Real: global and its own. Synthetic: its own only. Not a member, or no user: nothing."""
    def scopes(workspace):
        return {str(row[0]) for row in db.execute("SELECT carvis.brain_scope_ids(%s)", (workspace,))}
    as_app(db, world, "a", [world["ws"], world["sim"], world["wa"]])
    assert scopes(world["ws"]) == {GLOBAL, world["scope"]["ws"]} and scopes(world["sim"]) == {world["scope"]["sim"]}
    assert scopes(world["wa"]) == {GLOBAL} and scopes(world["other"]) == set()
    as_app(db, world, None, [])
    assert scopes(world["ws"]) == set()


# --- no real source (T-REAL) -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("where", ["global", "ws"])
def test_nothing_of_a_real_source_is_accepted(db, world, where):
    """Not even its registration, whose title could hold its words; whichever marker is supplied, by each statement."""
    scope, columns = world["scope"][where], "(scope_id, synthetic, title, publisher, doc_type, provenance)"
    for marker, constraint in ((False, "source_documents_synthetic_only"), (True, "source_documents_scope_fk"),
                               (None, "23502")):
        refuses(db, constraint, DOCUMENT, (scope, marker))
        refuses(db, constraint, "MERGE INTO carvis.source_documents d USING (SELECT 1) x ON false WHEN NOT MATCHED THEN "
                f"INSERT {columns} VALUES (%s, %s, 'U', 'P', 'service_manual', 't')", (scope, marker))
        if marker is not None:
            refuses_copy(db, constraint, f"carvis.source_documents {columns}",
                         (scope, marker, "U", "P", "service_manual", "t"))
    # Without a document of its own a real scope stays empty: the synthetic source is in another scope.
    refuses(db, "evidence_records_source_scope", RECORD, (scope, content(world)))
    for basis in ("owned", "licensed", "permission", "public_domain"):
        refuses(db, "source_rights_basis_partition", RIGHTS, (world["source"]["sim"]["document"], basis, True, True))


def test_a_synthetic_source_reaches_a_citation(db, world):
    """The whole path on the shipped schema, and not into a turn of a real workspace."""
    spec = add(db, world)
    text = content(world, "sim", "procedure", [(spec, "value")])
    procedure = add(db, world, text=text)
    as_app(db, world, "a", [world["ws"], world["sim"]])
    assert db.execute(CITE, (new_turn(db, world, "sim", "SimMotors"), procedure, digest(text))).rowcount == 1
    refuses(db, "evidence_references_evidence_visible", CITE,
            (new_turn(db, world, "ws", "Acme"), procedure, digest(text)))


# --- evidence content (T-EV, T-CT) -----------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["specification", "procedure", "procedure_step", "warning"])
def test_contract_content_is_stored_as_it_is(db, world, kind):
    """The text that Python wrote is stored byte for byte, has the same digest in both, and reads back."""
    db.execute("INSERT INTO carvis.vocabulary (kind, key, label) VALUES ('tool', 'torque_wrench', 'Torque wrench')")
    value = document(kind)
    value["source"] |= {k: v for k, v in world["source"]["sim"].items() if k != "document"}
    target = {"procedure": ("procedure_step", {"body__procedure_key": "wheel"}),
              "procedure_step": ("specification", {})}.get(kind)
    if target:
        value["requires"][0]["evidence_id"] = add(db, world, kind=target[0], **target[1])
    text = serialize(parse(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))))
    record = add(db, world, text=text)
    assert db.execute("SELECT content, digest, kind FROM carvis.evidence_records WHERE id = %s", (record,)).fetchone() \
        == (text, digest(text), kind)
    assert parse(text).kind == kind


def test_derived_columns_cannot_be_supplied(db, world):
    text = content(world, subject__axle="front")
    row = db.execute("INSERT INTO carvis.evidence_records (scope_id, content, synthetic, digest, kind, component, axle, "
                     "created_at) VALUES (%s, %s, false, 'x', 'warning', 'oil_filter', 'rear', '2000-01-01') "
                     "RETURNING synthetic, digest, kind, component, axle, created_at = now()",
                     (world["scope"]["sim"], text)).fetchone()
    assert row == (True, digest(text), "specification", "wheel_fastener", "front", True)


@pytest.mark.parametrize("constraint,change", [
    ("evidence_records_content_schema", {"schema": "carvis-evidence/2"}),
    ("evidence_records_content_schema", {"requires": None}),
    ("evidence_records_content_schema", {"body": []}),
    ("evidence_records_content_schema", {"unresolved": None}),
    ("evidence_records_content_schema", {"requires": [(GLOBAL, "value")] * 65}),
    ("evidence_records_vocabulary", {"subject__component": "nothing"}),
    *(("evidence_records_vocabulary", {f"applicability__{name}": "nothing"})
      for name in ("trim", "engine", "transmission", "drivetrain", "wheel_size", "market", "production_plant")),
    ("evidence_records_subject", {"subject__operation": None}),
    ("evidence_records_subject", {"subject__property": None}),
    ("evidence_records_axle_value", {"subject__axle": "middle"}),
    ("evidence_records_side_value", {"subject__side": "middle"}),
    ("evidence_records_level_value", {"subject__level": "middle"}),
    ("evidence_records_depth_value", {"subject__depth": "middle"}),
    ("23502", {"applicability__year_to": None}), ("23502", {"applicability__make": None}),
    ("23502", {"applicability__model": None}), ("23502", {"source": None}), ("23502", {"kind": None}),
    ("evidence_records_years", {"applicability__year_to": 2019}),
    ("evidence_records_years", {"applicability__year_from": 1899}),
    ("evidence_records_source_scope", {"source__fragment_ids": []}),
    ("evidence_records_source_scope", {"source__fragment_ids": None}),
    ("evidence_records_source_scope", {"source__fragment_ids": [GLOBAL]}),
    ("evidence_records_source_scope", {"source__revision_id": GLOBAL}),
    ("evidence_records_kind_value", {"kind": "alias"}),
    ("evidence_records_synthetic_make", {"applicability__make": "acme"}),
])
def test_malformed_content_is_refused(db, world, constraint, change):
    db.execute("INSERT INTO carvis.vocabulary (kind, key, label) VALUES ('make', 'acme', 'Acme')")
    refuses(db, constraint, RECORD, (world["scope"]["sim"], content(world, **change)))


def test_subject_fields_of_each_kind(db, world):
    """Required, optional and forbidden fields."""
    for kind, change in (("procedure", {"subject__property": "torque"}), ("procedure", {"subject__operation": None}),
                         ("warning", {"subject__property": "torque"}), ("warning", {"subject__component": None}),
                         ("procedure_step", {"subject__component": "oil_filter"}),
                         ("procedure_step", {"subject__axle": "front"}),
                         *(("specification", {f"subject__{name}": None}) for name in ("component", "operation", "property"))):
        refuses(db, "evidence_records_subject", RECORD, (world["scope"]["sim"], content(world, "sim", kind, **change)))
    add(db, world, kind="warning", subject__operation=None)
    add(db, world, kind="procedure", subject__axle="rear", subject__side="left", subject__depth="inner")


@pytest.mark.parametrize("text", [None, "[]", "x", '{"a":1,"a":2}', '{"a":{"b":1,"b":2}}', json.dumps({"a": "x" * 33000})])
def test_content_is_one_bounded_object_with_unique_keys(db, world, text):
    refuses(db, "evidence_records_content_form", RECORD, (world["scope"]["sim"], text))


def test_the_same_content_is_stored_once_in_a_scope(db, world):
    text = content(world)
    add(db, world, text=text)
    refuses(db, "evidence_records_content_key", RECORD, (world["scope"]["sim"], text))


def test_a_tool_is_a_vocabulary_key(db, world):
    """Free text with a quantity cannot hide in the tool list."""
    db.execute("INSERT INTO carvis.vocabulary (kind, key, label) VALUES ('tool', 'torque_wrench', 'Torque wrench')")
    for tools in (["torque wrench set to 55 N.m"], ["torque_wrench", "oil_filter"], [None], [["torque_wrench"]]):
        refuses(db, "evidence_records_vocabulary", RECORD,
                (world["scope"]["sim"], content(world, "sim", "procedure", body__tools=tools)))
    for tools in ([], None, ["torque_wrench"]):
        add(db, world, kind="procedure", body__tools=tools)


@pytest.mark.parametrize("kind,key,accepted", [
    ("component", "suspension_height_front", False), ("component", "rear.differential", False),
    ("property", "left-torque", False), ("operation", "inner", False), ("component", "Bad", False),
    ("component", "a__b", False), ("component", "x" * 101, False), ("colour", "red", False),
    ("component", "frontal_cover", True), ("trim", "front_runner", True)])
def test_a_place_is_never_part_of_a_key(db, kind, key, accepted):
    """One fact has one subject: the place is an axis, so a key that contains one is refused."""
    statement = "INSERT INTO carvis.vocabulary (kind, key, label) VALUES (%s, %s, 'x')"
    if accepted:
        db.execute(statement, (kind, key))
    else:
        refuses(db, "23514", statement, (kind, key))


# --- dependencies and immutability (T-DEP, T-IM) ---------------------------------------------------------------------

@pytest.mark.parametrize("kind,role,target,accepted", [
    ("procedure", "step", "procedure_step", True), ("procedure", "step", "specification", False),
    ("procedure", "value", "specification", True), ("procedure", "value", "warning", False),
    ("procedure", "warning", "warning", True), ("procedure", "warning", "specification", False),
    ("procedure", "prerequisite", "procedure", True), ("procedure", "prerequisite", "warning", False),
    ("procedure", "other", "warning", False), ("procedure", None, "warning", False),
    ("procedure_step", "value", "specification", True), ("procedure_step", "prerequisite", "specification", False),
    ("warning", "value", "specification", True), ("warning", "warning", "warning", False),
    ("specification", "value", "specification", False)])
def test_roles_match_kinds(db, world, kind, role, target, accepted):
    subject = add(db, world, kind=target)
    if accepted:
        add(db, world, kind=kind, requires=[(subject, role)])
    else:
        refuses(db, "evidence_records_requires", RECORD,
                (world["scope"]["sim"], content(world, "sim", kind, [(subject, role)])))


def test_a_requirement_exists_already_and_is_named_once(db, world):
    spec, scope = add(db, world), world["scope"]["sim"]
    refuses(db, "evidence_records_requires", RECORD, (scope, content(world, "sim", "procedure", [(GLOBAL, "value")])))
    twice = json.loads(content(world, "sim", "procedure", [(spec, "value"), (spec, "value")]))
    twice["requires"][1]["when"] = "always"
    refuses(db, "evidence_dependencies_once", RECORD, (scope, json.dumps(twice)))
    add(db, world, kind="procedure", requires=[(spec, "value"), (spec, "prerequisite")])


def test_dependencies_are_exactly_the_entries_of_their_record(db, world):
    """No extra, later or repeated edge, by INSERT, COPY or MERGE."""
    a, b = add(db, world), add(db, world)
    record = add(db, world, kind="procedure", requires=[(a, "value"), (b, "prerequisite")])
    assert db.execute("SELECT ordinal, requires_id::text, role FROM carvis.evidence_dependencies WHERE record_id = %s "
                      "ORDER BY 1", (record,)).fetchall() == [(1, a, "value"), (2, b, "prerequisite")]
    columns = "(record_id, ordinal, requires_id, role)"
    insert = f"INSERT INTO carvis.evidence_dependencies {columns} VALUES (%s, %s, %s, %s)"
    refuses(db, "evidence_dependencies_pkey", insert, (record, 1, a, "value"))
    for row in ((record, 3, a, "value"), (record, 0, a, "value"), (record, 1, b, "value"), (record, 2, b, "value")):
        refuses(db, "evidence_dependencies_derived", insert, row)
        refuses_copy(db, "evidence_dependencies_derived", f"carvis.evidence_dependencies {columns}", row)
        refuses(db, "evidence_dependencies_derived", "MERGE INTO carvis.evidence_dependencies d USING (SELECT 1) x ON "
                f"false WHEN NOT MATCHED THEN INSERT {columns} VALUES (%s, %s, %s, %s)", row)


def test_steps_of_two_procedures_cannot_be_combined(db, world):
    """Another procedure of the same revision, another revision of the document, another document; all in one scope."""
    scope = world["scope"]["sim"]
    good = add(db, world, kind="procedure_step")
    others = [{"body__procedure_key": "wheel-removal"}]
    for source in (add_source(db, scope, True, world["source"]["sim"]["document"], "2", "b" * 64),
                   add_source(db, scope, True)):
        others.append({"source": {k: v for k, v in source.items() if k != "document"}})
    for change in others:
        bad = add(db, world, kind="procedure_step", **change)
        refuses(db, "evidence_records_one_procedure", RECORD,
                (scope, content(world, "sim", "procedure", [(good, "step"), (bad, "step")])))
        add(db, world, kind="procedure", requires=[(bad, "step")], **change)  # accepted with its own procedure


def test_a_procedure_and_its_steps_are_named(db, world):
    for kind in ("procedure", "procedure_step"):
        for key, constraint in ((None, "evidence_records_procedure"), ("", "evidence_records_procedure_key_value"),
                                ("x" * 101, "evidence_records_procedure_key_value")):
            refuses(db, constraint, RECORD,
                    (world["scope"]["sim"], content(world, "sim", kind, body__procedure_key=key)))
    other = add(db, world, body__procedure_key="wheel-installation")  # not derived for another kind
    assert db.execute("SELECT procedure_key FROM carvis.evidence_records WHERE id = %s", (other,)).fetchone() == (None,)


@pytest.mark.parametrize("table", BRAIN_TABLES)
def test_rows_never_change(db, world, table):
    """By any role: the superuser here, and the owner through ``SET ROLE`` with forced RLS lifted."""
    add(db, world, kind="procedure", requires=[(add(db, world), "value")])
    column = db.execute("SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum = 1",
                        (f"carvis.{table}",)).fetchone()[0]
    for role in (None, "carvis_owner"):
        if role:
            db.execute("GRANT USAGE ON SCHEMA carvis TO carvis_owner")
            db.execute(f"ALTER TABLE carvis.{table} NO FORCE ROW LEVEL SECURITY")
            db.execute(f"SET LOCAL ROLE {role}")
        for statement in (f"UPDATE carvis.{table} SET {column} = {column}", f"DELETE FROM carvis.{table}",
                          f"TRUNCATE carvis.{table} CASCADE"):
            refuses(db, "brain_immutable", statement)


# --- rights (T-RT) ---------------------------------------------------------------------------------------------------

def test_text_needs_a_right_to_store(db, world):
    """No rights row, then rights that never allowed storing, then rights that do."""
    document_id = db.execute(DOCUMENT, (world["scope"]["sim"], True)).fetchone()[0]
    revision = db.execute(REVISION, (document_id, "1", "c" * 64)).fetchone()[0]
    refuses(db, "source_fragments_storage_right", FRAGMENT, (revision, "x"))
    db.execute(RIGHTS, (document_id, "synthetic", False, False))
    refuses(db, "source_fragments_storage_right", FRAGMENT, (revision, "x"))
    for _ in range(2):
        db.execute(RIGHTS, (document_id, "synthetic", True, True))
    refuses(db, "23502", FRAGMENT, (revision, None))
    db.execute(FRAGMENT, (revision, "x"))


def test_a_record_needs_a_right_to_store(db, world):
    """The record's own check, with a fragment that exists although the right does not (its trigger is off)."""
    document_id = db.execute(DOCUMENT, (world["scope"]["sim"], True)).fetchone()[0]
    revision = db.execute(REVISION, (document_id, "1", "c" * 64)).fetchone()[0]
    db.execute("SET LOCAL session_replication_role = replica")
    fragment = db.execute(FRAGMENT, (revision, "x")).fetchone()[0]
    db.execute("SET LOCAL session_replication_role = origin")
    text = content(world, source={"revision_id": str(revision), "fragment_ids": [str(fragment)]})
    refuses(db, "evidence_records_storage_right", RECORD, (world["scope"]["sim"], text))
    db.execute(RIGHTS, (document_id, "synthetic", True, True))
    db.execute(RECORD, (world["scope"]["sim"], text))


def test_the_end_of_storage_is_refused(db, world):
    """Later, in one statement and by COPY: removing a source is a package of its own. Other permissions may end."""
    source = world["source"]["sim"]["document"]
    for excerpt in (True, False):
        refuses(db, "source_rights_storage_kept", RIGHTS, (source, "synthetic", False, excerpt))
    db.execute(RIGHTS, (source, "synthetic", True, False))
    fresh = db.execute(DOCUMENT, (world["scope"]["sim"], True)).fetchone()[0]
    columns = "(document_id, basis, reference, allow_store, allow_cloud_parse, allow_external_model, allow_excerpt)"
    values = "(%s, 'synthetic', 'r', {}, false, false, true)"
    refuses(db, "source_rights_storage_kept", f"INSERT INTO carvis.source_rights {columns} VALUES "
            f"{values.format('true')}, {values.format('false')}", (fresh, fresh))
    refuses_copy(db, "source_rights_storage_kept", f"carvis.source_rights {columns}",
                 (fresh, "synthetic", "r", True, False, False, True), (fresh, "synthetic", "r", False, False, False, True))


@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ", "SERIALIZABLE"])
def test_the_end_of_storage_is_refused_in_a_race(prepared, world, isolation):
    """One writer gives the right; another, with an older snapshot, writes a row without it. This test commits."""
    with psycopg.connect(prepared.db_admin) as first, psycopg.connect(prepared.db_admin) as late:
        document_id = first.execute(DOCUMENT, (world["scope"]["sim"], True)).fetchone()[0]
        first.commit()
        late.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        late.execute("SELECT count(*) FROM carvis.source_rights").fetchone()
        first.execute(RIGHTS, (document_id, "synthetic", True, True))
        first.commit()
        with pytest.raises(psycopg.Error) as exc:
            late.execute(RIGHTS, (document_id, "synthetic", False, True))
        assert exc.value.diag.constraint_name == (
            "source_rights_storage_kept" if isolation == "READ COMMITTED" else "source_rights_pkey")


def test_rights_rows_are_ordered_and_complete(db, world):
    """``ordinal`` and ``created_at`` are derived, also for two rows in one transaction; no permission has a default."""
    document_id = db.execute(DOCUMENT, (world["scope"]["sim"], True)).fetchone()[0]
    insert = ("INSERT INTO carvis.source_rights (document_id, ordinal, basis, reference, allow_store, allow_cloud_parse, "
              "allow_external_model, allow_excerpt, created_at) VALUES (%s, 99, 'synthetic', 'r', true, true, false, true, "
              "'2000-01-01') RETURNING ordinal, created_at = now()")
    assert [db.execute(insert, (document_id,)).fetchone() for _ in range(2)] == [(1, True), (2, True)]
    permissions = ("allow_store", "allow_cloud_parse", "allow_external_model", "allow_excerpt")
    for missing in permissions:
        given = [name for name in permissions if name != missing]
        refuses(db, "23502", f"INSERT INTO carvis.source_rights (document_id, basis, reference, {', '.join(given)}) "
                "VALUES (%s, 'synthetic', 'r', true, true, true)", (document_id,))


# --- between real scopes (T-SC, T-RLS, T-FK), on the schema after source removal -------------------------------------

def test_evidence_stays_in_its_scope(db, real):
    """Source, fragment and requirement of another scope; a fictional record in a real scope and the reverse."""
    for where, source in (("ws", "other"), ("ws", "global"), ("global", "ws")):
        text = json.loads(content(real, where))
        text["source"] = json.loads(content(real, source))["source"]
        refuses(db, "evidence_records_source_scope", RECORD, (real["scope"][where], json.dumps(text)))
        own = json.loads(content(real, where))  # only the fragment is foreign
        own["source"]["fragment_ids"] = text["source"]["fragment_ids"]
        refuses(db, "evidence_records_source_scope", RECORD, (real["scope"][where], json.dumps(own)))
    foreign = add(db, real, "other")
    refuses(db, "evidence_records_requires", RECORD,
            (real["scope"]["ws"], content(real, "ws", "procedure", [(foreign, "value")])))
    for where, make in (("ws", "simmotors"), ("sim", "acme")):
        refuses(db, "evidence_records_synthetic_make", RECORD,
                (real["scope"][where], content(real, where, applicability__make=make)))


def test_rights_basis_of_each_partition(db, real):
    refuses(db, "source_rights_basis_partition", RIGHTS, (real["source"]["ws"]["document"], "synthetic", True, True))
    refuses(db, "source_rights_basis_partition", RIGHTS, (real["source"]["sim"]["document"], "owned", True, True))
    db.execute(RIGHTS, (real["source"]["ws"]["document"], "licensed", True, True))


def counts(db) -> dict:
    return {table: db.execute(f"SELECT count({'ordinal' if table == 'source_rights' else '*'}) FROM carvis.{table}")
            .fetchone()[0] for table in BRAIN_TABLES}


def test_row_visibility(db, real):
    """The global scope and the member's shops, at every level; nothing without a user; nothing writable."""
    for where in real["scope"]:
        add(db, real, where, "procedure", [(add(db, real, where), "value")])
    as_app(db, real, "b", [real["other"], real["wb"]])
    seen = counts(db)
    assert seen.pop("vocabulary") > 0
    assert seen == {"brain_scopes": 2, "source_documents": 2, "source_rights": 2, "document_revisions": 2,
                    "source_fragments": 2, "evidence_records": 4, "evidence_dependencies": 2}
    for who, workspaces in ((None, []), (None, [real["other"]])):
        as_app(db, real, who, workspaces)
        assert set(counts(db).values()) == {0}
    as_app(db, real, "b", [real["other"]])
    refuses(db, "42501", "SELECT reference FROM carvis.source_rights")
    for table in BRAIN_TABLES:
        for statement in (f"INSERT INTO carvis.{table} DEFAULT VALUES", f"DELETE FROM carvis.{table}",
                          f"TRUNCATE carvis.{table}"):
            refuses(db, "42501", statement)
    for role in ("carvis_worker", "carvis_bootstrap", "carvis_provisioner", "carvis_cascade"):
        db.execute("RESET ROLE")
        db.execute(f"SET LOCAL ROLE {role}")
        for table in BRAIN_TABLES:
            refuses(db, "42501", f"SELECT 1 FROM carvis.{table}")


def test_citations_stay_in_the_scopes_of_the_turn(db, real):
    """One error for an unknown record, another digest, another shop's, synthetic in real and real in synthetic."""
    ids = {}
    for where in real["scope"]:
        text = content(real, where)
        ids[where] = (add(db, real, where, text=text), digest(text))
    for workspace, make, allowed in (("ws", "Acme", {"ws", "global"}), ("sim", "SimMotors", {"sim"}),
                                     ("wa", "Acme", {"global"})):
        as_app(db, real, "a", [real["ws"], real["sim"], real["wa"]])
        turn = new_turn(db, real, workspace, make)
        errors = set()
        wrong = [(str(uuid.uuid4()), "a" * 64), (ids[min(allowed)][0], "b" * 64),
                 *(pair for where, pair in ids.items() if where not in allowed)]
        for pair in wrong:
            with pytest.raises(psycopg.Error) as exc, db.transaction():
                db.execute(CITE, (turn, *pair))
            errors.add((exc.value.sqlstate, exc.value.diag.constraint_name, exc.value.diag.message_primary,
                        exc.value.diag.message_detail))
        assert len(errors) == 1 and errors.pop()[:2] == ("23503", "evidence_references_evidence_visible")
        for where in allowed:
            db.execute(CITE, (turn, *ids[where]))


def test_the_turn_is_checked_before_the_evidence(db, world):
    """A turn that is not the caller's is refused as before, also with evidence that exists."""
    text = content(world)
    record = add(db, world, text=text)
    as_app(db, world, "a", [world["sim"]])
    turn = new_turn(db, world, "sim", "SimMotors")
    as_app(db, world, "b", [world["other"]])
    with pytest.raises(psycopg.Error) as exc, db.transaction():
        db.execute(CITE, (turn, record, digest(text)))
    assert exc.value.diag.constraint_name != "evidence_references_evidence_visible"
