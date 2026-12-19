# ci-shard: db-7
"""M2 B7e: ``allow_excerpt`` on the answer path, and the coverage manifest and audit report (``python -m brain.coverage``),
on real PostgreSQL 16 at revision 0018.

A right is changed here as a superuser with triggers off: no shipped path changes one, and ``verify``, ``reapprove`` and
``publish`` already refuse a source without the right to excerpts (case 15). What is tested is that serving checks it too.
"""
from __future__ import annotations

import json
import uuid

import psycopg
import pytest
from psycopg.rows import namedtuple_row

from brain import coverage
from tests.test_b1_migrations import admin_url  # noqa: F401
from tests.test_b7a2_decisions import NONE, PUBLISHER, REVIEWER
from tests.test_b7a_knowledge import DOCUMENT, FRAGMENT, GLOBAL, RECORD, REVISION, add_source
from tests.test_b7d_scope import Shelf
from tests.test_b7e_answer_path import Desk, close, delivered
from tests.test_source_removal import brain, empty_database, end, shared  # noqa: F401

LABEL = "Simulated data. "
TORQUE = "lug nut torque for installation"


def excerpts(brain, document, allowed: bool) -> None:  # noqa: F811
    with psycopg.connect(brain.url) as conn:
        conn.execute("SET session_replication_role = replica")
        conn.execute("UPDATE carvis.source_rights SET allow_excerpt = %s WHERE document_id = %s", (allowed, document))


def source(brain, scope, *, synthetic=True, excerpt=True) -> dict:  # noqa: F811
    """A document of the scope with its rights; ``excerpt``: whether they allow excerpts."""
    with psycopg.connect(brain.url) as conn:
        if excerpt:
            return add_source(conn, scope, synthetic)
        document = conn.execute(DOCUMENT, (scope, synthetic)).fetchone()[0]
        conn.execute("INSERT INTO carvis.source_rights (document_id, basis, reference, allow_store, allow_cloud_parse, "
                     "allow_external_model, allow_excerpt) VALUES (%s, %s, 'a contract', true, false, false, false)",
                     (document, "synthetic" if synthetic else "owned"))
        revision = conn.execute(REVISION, (document, "2", "b" * 64)).fetchone()[0]
        return {"document": str(document), "revision_id": str(revision),
                "fragment_ids": [str(conn.execute(FRAGMENT, (revision, "x")).fetchone()[0])]}


# --- allow_excerpt on the answer path ---------------------------------------------------------------------------------

@pytest.fixture
def desk(brain):  # noqa: F811
    close(brain)
    shelf = Shelf(brain)
    shelf.record = shelf.add()
    close(brain)
    yield Desk(shelf)
    close(brain)


def test_a_source_that_no_longer_allows_excerpts_is_not_spoken(desk, brain):  # noqa: F811
    first = desk.run(lambda d: d.ask())
    assert delivered(first) and "103 newton meters" in first.text
    excerpts(brain, desk.shelf.source["document"], False)
    reply = desk.run(lambda d: d.ask())
    assert (reply.status, desk.references()) == ("unverified", [])
    outcome, reason, said, *_ = desk.turn()
    assert (outcome, reason) == ("refused", "unverified") and said == reply.text and "103" not in said
    excerpts(brain, desk.shelf.source["document"], True)
    assert desk.run(lambda d: d.ask()).text == first.text


def test_every_spoken_record_needs_the_right_not_only_the_value(desk, brain):  # noqa: F811
    """A warning that the answer would speak comes from another document; that document's right decides too."""
    shelf = desk.shelf
    other = source(brain, shelf.scope)
    shelf.add(kind="warning", source=other)
    close(brain)
    reply = desk.run(lambda d: d.ask())
    assert delivered(reply) and "Do not reuse a nut" in reply.text
    excerpts(brain, other["document"], False)
    reply = desk.run(lambda d: d.ask())
    assert reply.status == "unverified" and "nut" not in reply.text.replace("lug nut", "") and desk.references() == []


# --- the coverage report ----------------------------------------------------------------------------------------------

@pytest.fixture
def operator(brain, monkeypatch, capsys):  # noqa: F811
    """``operator(*argv, who=, code=)``: the command's output; ``operator.scope(id)``: the JSON report and one scope of it."""
    def run(*argv, who=REVIEWER, code=0):
        monkeypatch.setenv("CARVIS_OPERATOR_DATABASE_URL", brain.urls[who])
        result = coverage.main(list(argv))
        out, err = capsys.readouterr()
        assert result == code, out + err
        return out + err

    def scope(scope_id) -> tuple[dict, dict]:
        found = json.loads(run("--json"))
        return found, next(s for s in found["scopes"] if s["scope"] == str(scope_id))
    run.scope = scope
    return run


def test_stage_s_is_simulated_and_never_coverage(brain, operator):  # noqa: F811
    shelf = Shelf(brain)
    shelf.add()
    close(brain)
    found, mine = operator.scope(shelf.scope)
    assert (mine["synthetic"], mine["stage"], mine["covered"]) == (True, "simulated — not coverage", [])
    assert mine["simulated"] == [{"vehicle": {"make": "simmotors", "model": "sim_one", "year_from": 2020, "year_to": 2022},
                                  "kind": "specification", "subject": {"component": "wheel_fastener",
                                                                       "operation": "installation", "property": "torque"},
                                  "records": 1}]
    synthetic = [s for s in found["scopes"] if s["synthetic"]]
    assert found["covered_subjects"] == sum(len(s["covered"]) for s in found["scopes"] if not s["synthetic"])
    assert found["simulated_subjects"] == sum(len(s["simulated"]) for s in synthetic) >= 1
    text = operator()
    assert f"scope {shelf.scope} (workspace, workspace {shelf.shop}) — STAGE S: SIMULATED — NOT COVERAGE" in text
    block = text.split(f"scope {shelf.scope}")[1].split("\nscope ")[0]
    assert "simulated (not coverage):" in block and "  covered:" not in block


def test_real_published_evidence_is_coverage(brain, operator):  # noqa: F811
    """A real source in the global scope, published by the two logins: its subject is covered, and counted."""
    with psycopg.connect(brain.url) as conn:
        conn.execute("INSERT INTO carvis.vocabulary (kind, key, label) VALUES ('make', 'acme', 'Acme'), "
                     "('model', 'roadster', 'Roadster') ON CONFLICT DO NOTHING")
    real = source(brain, GLOBAL, synthetic=False)
    shelf = Shelf(brain)
    content = shelf.text(source=real).replace('"simmotors"', '"acme"').replace('"sim_one"', '"roadster"')
    with psycopg.connect(brain.url) as conn:
        record = str(conn.execute(RECORD + " RETURNING id", (GLOBAL, content)).fetchone()[0])
    before = json.loads(operator("--json"))["covered_subjects"]
    brain.apply(REVIEWER, brain.decide("verify", record))
    brain.apply(PUBLISHER, brain.decide("publish", record))
    close(brain)
    found, mine = operator.scope(GLOBAL)
    assert (mine["synthetic"], mine["stage"], mine["simulated"]) == (False, "real", [])
    assert {"vehicle": {"make": "acme", "model": "roadster", "year_from": 2020, "year_to": 2022}, "kind": "specification",
            "subject": {"component": "wheel_fastener", "operation": "installation", "property": "torque"},
            "records": 1} in mine["covered"]
    assert found["covered_subjects"] == before + 1
    assert next(s for s in mine["sources"] if s["document"] == real["document"])["basis"] == "owned"


def test_counts_sources_and_gaps(brain, operator):  # noqa: F811
    shelf = Shelf(brain)
    shelf.add()                                  # published: the one subject listed
    shelf.add("pending", axle="rear")            # a subject with only a pending record
    shelf.add("quarantined", side="left")        # one with only a quarantined record
    shelf.add("rejected", axle="front")          # set aside: no gap
    shelf.add("withdrawn", level="upper")        # set aside: no gap
    suspect = shelf.add("verified", depth="inner")
    brain.apply(REVIEWER, brain.decide("withdraw", str(suspect), reason="suspect_conflict"))
    step = shelf.add("pending", kind="procedure_step")
    procedure = shelf.add("pending", kind="procedure", requires=[(step, "step")], body={"step_count": 2})
    ended = source(brain, shelf.scope)
    shelf.add(source=ended, axle="front", side="right")
    closed = source(brain, shelf.scope, excerpt=False)
    shelf.add("pending", source=closed, level="lower")
    end(brain, ended["document"])
    close(brain)

    _, mine = operator.scope(shelf.scope)
    assert mine["counts"] == {"pending": 4, "verified": 0, "rejected": 1, "published": 1, "quarantined": 1, "suspect": 1,
                              "withdrawn": 1, "erased": 1, "total": 10}
    assert [c["subject"] for c in mine["simulated"]] == [
        {"component": "wheel_fastener", "operation": "installation", "property": "torque"}]
    gaps = {(g["gap"], json.dumps(g.get("subject"), sort_keys=True)): g for g in mine["gaps"]}
    spec = {"component": "wheel_fastener", "operation": "installation", "property": "torque"}
    for position, states in (({"axle": "rear"}, {"pending": 1}), ({"side": "left"}, {"quarantined": 1}),
                             ({"depth": "inner"}, {"suspect": 1}), ({"level": "lower"}, {"pending": 1})):
        assert gaps.pop(("not_published", json.dumps({**spec, **position}, sort_keys=True)))["states"] == states
    job = json.dumps({"component": "wheel_fastener", "operation": "installation"}, sort_keys=True)
    assert gaps.pop(("not_published", job))["states"] == {"pending": 1}
    steps = gaps.pop(("procedure_steps", job))
    assert (steps["record"], steps["missing"], steps["unpublished"], steps["step_count"]) == (str(procedure), [2], [], 2)
    assert gaps == {}  # no gap for what is rejected, withdrawn or erased

    sources = {s["document"]: s for s in mine["sources"]}
    assert sources[shelf.source["document"]]["rights"] == "in force"
    assert (sources[shelf.source["document"]]["basis"], sources[shelf.source["document"]]["allow_excerpt"]) == ("synthetic", True)
    assert sources[closed["document"]]["allow_excerpt"] is False
    gone = sources[ended["document"]]
    assert gone["title"] == "(erased)" and gone["revisions"][0]["label"] == "(erased)"
    assert gone["rights"]["ended_by_update"] == brain.rows(
        "SELECT update_number FROM carvis.brain_ended_documents WHERE document_id = %s", ended["document"])[0][0]

    text = operator()
    block = text.split(f"scope {shelf.scope}")[1].split("\nscope ")[0]
    assert "excerpts NOT allowed" in block and "rights ended by update" in block
    assert f"procedure steps: {procedure} (pending)" in block and "missing 2" in block
    assert ("not published: simmotors sim_one 2020-2022: specification wheel_fastener installation torque (rear) — pending 1"
            in block)
    for words in ("Wheel nut torque", "Fit the wheel", "a contract"):  # no source text, no rights reference
        assert words not in text


def test_a_published_procedure_whose_step_is_quarantined(brain, operator):  # noqa: F811
    shelf = Shelf(brain)
    step = shelf.add(kind="procedure_step")
    procedure = shelf.add(kind="procedure", requires=[(step, "step")])
    _, mine = operator.scope(shelf.scope)
    assert [c["kind"] for c in mine["simulated"]] == ["procedure"] and mine["gaps"] == []
    brain.apply(REVIEWER, brain.decide("quarantine", str(step)))
    close(brain)
    _, mine = operator.scope(shelf.scope)
    assert mine["simulated"] == [] and [(g["gap"], g["record"], g["unpublished"]) for g in mine["gaps"]] == [
        ("procedure_steps", str(procedure), [1])]


def test_an_unreadable_record_is_a_gap(brain, operator):  # noqa: F811
    shelf = Shelf(brain)
    record = shelf.add()
    close(brain)
    with psycopg.connect(brain.url) as conn:
        conn.execute("SET session_replication_role = replica")
        conn.execute("UPDATE carvis.evidence_records SET content = replace(content, '103', '130') WHERE id = %s", (record,))
    _, mine = operator.scope(shelf.scope)
    assert mine["simulated"] == [] and mine["gaps"] == [
        {"gap": "unreadable", "record": str(record), "state": "published", "kind": "specification"}]


def test_read_only_and_only_for_the_operators(brain, operator):  # noqa: F811
    assert operator(who=PUBLISHER).startswith("CARVIS Brain coverage report")
    assert operator(who=NONE, code=1).startswith("refused: database: 42501")
    with psycopg.connect(brain.urls[REVIEWER], autocommit=True, row_factory=namedtuple_row) as conn:
        coverage.report(conn)
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            conn.execute("INSERT INTO carvis.brain_updates (content) VALUES ('{}')")


def test_without_a_database_url_it_is_a_usage_error(monkeypatch, capsys):
    monkeypatch.delenv("CARVIS_OPERATOR_DATABASE_URL", raising=False)
    assert coverage.main([]) == 2
    assert "CARVIS_OPERATOR_DATABASE_URL" in capsys.readouterr().err


# --- covered means servable (review NB-1) and a document without a rights row (NB-3) ----------------------------------

JOB = {"component": "wheel_fastener", "operation": "installation"}


def altered(brain, statement, *params) -> None:  # noqa: F811
    with psycopg.connect(brain.url) as conn:
        conn.execute("SET session_replication_role = replica")
        conn.execute(statement, params)


def unreadable(brain, record) -> None:  # noqa: F811
    altered(brain, "UPDATE carvis.evidence_records SET content = replace(content, '\"Wheels\"', '\"Wheel\"') WHERE id = %s",
            record)


def servable(operator, scope) -> tuple[list, list]:
    """The kinds listed as (simulated) coverage, and the not_servable gaps as (record, [(requirement, role, reason)])."""
    _, mine = operator.scope(scope)
    return sorted(c["kind"] for c in mine["simulated"]), [
        (g["record"], [(b["record"], b["role"], b["reason"]) for b in g["because"]])
        for g in mine["gaps"] if g["gap"] == "not_servable"]


@pytest.mark.parametrize("role, kind, change, reason", [
    ("value", "specification", "quarantine", "not published (quarantined)"),
    ("warning", "warning", "suspect", "not published (suspect)"),
    ("prerequisite", "specification", "unreadable", "unreadable")])
def test_a_procedure_whose_requirement_cannot_be_spoken_is_not_covered(brain, operator, role, kind, change, reason):  # noqa: F811
    shelf = Shelf(brain)
    step = shelf.add(kind="procedure_step")
    needed = shelf.add(kind=kind, **({"axle": "rear"} if kind == "specification" else {}))
    procedure = shelf.add(kind="procedure", requires=[(step, "step"), (needed, role)])
    close(brain)
    assert servable(operator, shelf.scope) == (sorted(["procedure", kind]), [])
    if change == "quarantine":
        brain.apply(REVIEWER, brain.decide("quarantine", str(needed)))
    elif change == "suspect":
        brain.apply(REVIEWER, brain.decide("withdraw", str(needed), reason="suspect_conflict"))
    else:
        unreadable(brain, needed)
    close(brain)
    kinds, gaps = servable(operator, shelf.scope)
    assert "procedure" not in kinds
    assert (str(procedure), [(str(needed), role, reason)]) in gaps


def test_a_procedure_with_an_unreadable_published_step_is_not_covered(brain, operator):  # noqa: F811
    shelf = Shelf(brain)
    step = shelf.add(kind="procedure_step")
    procedure = shelf.add(kind="procedure", requires=[(step, "step")])
    close(brain)
    assert servable(operator, shelf.scope) == (["procedure"], [])
    unreadable(brain, step)
    kinds, gaps = servable(operator, shelf.scope)
    assert kinds == [] and gaps == [(str(procedure), [(str(step), "step", "unreadable")])]


def test_a_published_record_whose_source_does_not_allow_excerpts_is_not_covered(brain, operator):  # noqa: F811
    shelf = Shelf(brain)
    record = shelf.add()
    close(brain)
    assert servable(operator, shelf.scope) == (["specification"], [])
    excerpts(brain, shelf.source["document"], False)
    assert servable(operator, shelf.scope) == ([], [(str(record), [(str(record), None, "excerpts not allowed")])])
    assert "not servable: " in operator() and "itself " + str(record) + " excerpts not allowed" in operator()


def test_a_document_without_a_rights_row_is_neither_spoken_nor_covered(desk, brain, operator):  # noqa: F811
    """Unreachable through the schema (0016's deferred foreign key from a document to its rights row); forced here as a
    superuser with triggers off, so that both readers' fallback is shown to fail closed."""
    assert delivered(desk.run(lambda d: d.ask()))
    shelf = desk.shelf
    altered(brain, "DELETE FROM carvis.source_rights WHERE document_id = %s", shelf.source["document"])
    reply = desk.run(lambda d: d.ask())
    assert (reply.status, desk.references()) == ("unverified", [])
    _, mine = operator.scope(shelf.scope)
    source = next(s for s in mine["sources"] if s["document"] == shelf.source["document"])
    assert (source["basis"], source["allow_excerpt"], mine["simulated"]) == (None, False, [])
    assert [(g["gap"], g["record"]) for g in mine["gaps"]] == [("not_servable", str(shelf.record))]
