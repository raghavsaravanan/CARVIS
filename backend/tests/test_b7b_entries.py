"""M2 B7b-1: drafts and entry files (T-ENT-1 and T-ENT-2 of the design's section 6). No database; what needs one is in
``test_b7b_loader.py``."""
from __future__ import annotations

import copy
import json
import re
import time
import uuid
from pathlib import Path

import pytest

from brain import entries
from brain.contracts import digest, parse
from brain.entries import Draft, Entry, Refused, _has_row, _has_table_row, _holds, build, check, main, new_id, read

FIXTURES = Path(entries.__file__).parent / "fixtures"
FIRST, SECOND = FIXTURES / "sim-one.draft.json", FIXTURES / "sim-one-2.draft.json"
SCOPE = new_id()
CONTENT = "Wheel nut"  # words of the fixture that no output may repeat


def dumped(value) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode()


def entry_of(draft=FIRST, scope=SCOPE, earlier=None) -> Entry:
    value, data = read(draft, Draft)
    return build(value, data, scope, earlier)


def as_json(entry) -> dict:
    return json.loads(entry.model_dump_json(by_alias=True, exclude_none=True))


def edited(value: dict, path: str, new) -> dict:
    """A copy with one field set (``...`` removes it); a number in the dotted path indexes a list."""
    result = node = copy.deepcopy(value)
    *parents, last = [int(key) if key.isdigit() else key for key in path.split(".")]
    for key in parents:
        node = node[key]
    if new is ...:
        del node[last]
    else:
        node[last] = new
    return result


@pytest.fixture
def files(tmp_path):
    """Write a value (or bytes) to a new file."""
    def write(value) -> Path:
        path = tmp_path / f"{uuid.uuid4().hex}.json"
        path.write_bytes(value if isinstance(value, bytes) else dumped(value))
        return path
    return write


def refused(capsys, *argv, code=1) -> str:
    assert main([str(a) for a in argv]) == code
    out, err = capsys.readouterr()
    assert out == "" and CONTENT not in err and not re.search(r"\b143\b", err), err
    return err


# --- build -----------------------------------------------------------------------------------------------------------

def test_the_fixture_builds_and_its_file_is_what_load_reads(tmp_path, capsys):
    """Every record is the canonical content of the contract, a requirement stands before what needs it, and the draft's
    bytes are the revision."""
    path = tmp_path / "entry.json"
    assert main(["build", str(FIRST), str(path), "--scope", str(SCOPE)]) == 0
    assert CONTENT not in capsys.readouterr().out
    entry, _ = read(path, Entry)
    check(entry)
    assert entry.document.synthetic and entry.document.scope_id == SCOPE and "simulated" in entry.document.title
    assert entry.revision.sha256 == digest(FIRST.read_text(encoding="utf-8"))
    contents = [parse(record.content) for record in entry.records]
    assert sorted(c.kind for c in contents) == ["procedure", *["procedure_step"] * 3, *["specification"] * 3, "warning"]
    assert {c.applicability.make for c in contents} == {"simmotors"}
    assert contents[-1].kind == "procedure" and contents[-1].body.step_count == 3 and len(contents[-1].requires) == 4
    # Again: new IDs everywhere, and never over a file that exists.
    assert entry_of().document.id != entry.document.id
    before = path.read_bytes()
    assert main(["build", str(FIRST), str(path), "--scope", str(SCOPE)]) == 2 and path.read_bytes() == before


def test_a_second_revision_is_of_the_same_document(files, tmp_path, capsys):
    first = entry_of()
    path = files(as_json(first))
    second = entry_of(SECOND, earlier=first)
    assert (second.document, second.rights) == (first.document, first.rights) and second.revision.id != first.revision.id

    def torque(entry):
        return {(c.subject.axle, c.body.quantity.value) for c in (parse(r.content) for r in entry.records)
                if c.subject.property == "torque"}
    assert torque(first) == {("front", "143"), ("rear", "151")} and torque(second) == {("front", "137"), ("rear", "151")}
    out = tmp_path / "second.json"
    assert "not from both" in refused(capsys, "build", SECOND, out, "--scope", SCOPE)
    assert "not from both" in refused(capsys, "build", FIRST, out, "--scope", SCOPE, "--document", path)
    assert "another scope" in refused(capsys, "build", SECOND, out, "--scope", new_id(), "--document", path)
    assert "document.scope_id: not a UUID version 7" in refused(capsys, "build", FIRST, out, "--scope", uuid.uuid4())
    assert not out.exists()


# The records of the fixture by position: 0 and 1 torque, 2 ride height, 3 procedure, 4 to 6 steps, 7 warning.
@pytest.mark.parametrize("path,value,message", [
    ("schema", "carvis-draft/2", "schema: literal_error"),
    ("note", CONTENT, "the top level: extra_forbidden"),
    ("records.0.note", CONTENT, "records.0: extra_forbidden"),
    ("records.0.body.note", CONTENT, "record wheel-torque-front: the top level: extra_forbidden"),
    ("records.4.requires", [{"record": "wheel-installation", "role": "value"}], "records in a cycle: step-1, wheel-installation"),
    ("records.4.requires", [{"record": "step-1", "role": "value"}], "records in a cycle: step-1"),
    ("records.4.requires", [{"record": "nothing", "role": "value"}], "record step-1: unknown record nothing"),
    ("records.0.source.fragments", ["nothing"], "record wheel-torque-front: unknown fragment nothing"),
    ("records.0.source.revision_id", str(SCOPE), "record wheel-torque-front: source: an ID"),
    ("records.0.source.fragment_ids", [], "record wheel-torque-front: source: an ID"),
    ("records.1.name", "wheel-torque-front", "record wheel-torque-front: the name is used twice"),
    ("fragments.1.name", "torque-table", "fragment torque-table: the name is used twice"),
    ("fragments.2.original_text", "Other words", "record step-"),
    ("fragments.0.page", 11, "its excerpt is not in a fragment of its page"),
    ("records.7.source.excerpt", "Support the car on stand", "record stands: its excerpt is not in a fragment"),
    ("records.2.source.fragments", ["torque-table"], "record ride-height-sport: its excerpt is not in a fragment"),
    ("records.0.body.raw_value", "144", "the value is not the cell of its column"),
    ("records.4.body.text", f"{CONTENT} 143", "prose holds a quantity"),
    ("records.6.requires", [], "a placeholder names no required value"),
    ("records.2.applicability.trim", ..., "the source names a variant that the record leaves out"),
    ("rights.allow_excerpt", ..., "rights.allow_excerpt: missing"),
    ("rights.allow_store", False, "rights.allow_store: literal_error"),
    ("rights.basis", "owned", "rights.basis: literal_error"),
    ("document.title", "x" * 301, "document.title: string_too_long"),
    ("document.title", "a\0b", "document.title: string_pattern_mismatch"),
    ("records", [], "records: too_short"),
])
def test_each_fault_in_a_draft_is_refused(files, tmp_path, capsys, path, value, message):
    """T-ENT-2. The message names a place and a rule, never content, and no file is written."""
    out = tmp_path / "entry.json"
    draft = files(edited(json.loads(FIRST.read_bytes()), path, value))
    assert message in refused(capsys, "build", draft, out, "--scope", SCOPE) and not out.exists()


def test_a_header_and_every_fragment_must_be_used(files, tmp_path, capsys):
    draft = json.loads(FIRST.read_bytes())
    header = draft["records"][2]["source"]["header"]
    draft["fragments"][1]["original_text"] = "Sim Sport | 731"
    assert header and "ride-height-sport: its header is not" in refused(
        capsys, "build", files(draft), tmp_path / "e", "--scope", SCOPE)
    draft = json.loads(FIRST.read_bytes())
    draft["fragments"].append({"name": "left-over", "kind": "text", "original_text": "x"})
    assert "fragment left-over: no record uses it" in refused(
        capsys, "build", files(draft), tmp_path / "e", "--scope", SCOPE)


@pytest.mark.parametrize("fragment,quoted,holds", [
    ("Nut:  120\n N·m, dry", "Nut: 120 N·m", True), ("a 120 N·m.", "120 N·m", True), ("(120 N·m)", "120 N·m", True),
    ("Nut: 120 N·m", "20 N·m", False), ("Nut: 1.20 mm", "20 mm", False), ("Nut: -20 mm", "20 mm", False),
    ("10–20 mm", "20 mm", False), ("Nut: 12.5", "Nut: 12", False), ("Nut: 125", "Nut: 12", False),
    ("Part | Width (mm)\nNut | 143\nN·m | ft-lb", "Nut | 143 N·m", False), ("Part | Width (mm)\nNut | 143\nN·m | ft-lb", "143 N·m", False),
    ("Part | Torque\nNut | 143 N·m", "143 N·m", True), ("A | B\nTighten to 20 N·m\n± 5 N·m when dry.", "20 N·m", False),
    ("wheel nuts", "wheel nut", False), ("Nut: 120 N·m", "nut: 120 N·m", False), ("120 N.m", "120 N·m", False),
    *((source, "20 mm", False) for source in (
        "Gap: 1 20 mm", "Gap: 1\u2009020 mm", "Gap: 1'20 mm", "Gap: - 20 mm", "Gap: 10 - 20 mm", "Gap: 10\u201020 mm", "Gap: 10/20 mm",
        "Gap: ≤20 mm", "Gap: ≤ 20 mm", "Gap: <20 mm", "Gap: ~20 mm", "Gap: ± (20 mm)", "Gap: 20 mm ± 5 mm", "Gap: 20 mm +5", "Gap: 20 mm - 25 mm",
        "Gap: 20 mm-25 mm", "Gap: 20 mm/m", "Gap: 20 mm / m", "Gap: 20 mm 5")),
    ("without filter: 1/2 L", "2 L", False), ("with: 1 1/2 L", "1/2 L", False), ("a | 1/20 | b", "20", False), ("a | ≤20 | b", "20", False),
    ("Oil: 4 ½ L", "Oil: 4", False), ("Gap: 1½ 20 mm", "20 mm", False), ("Gap: 20 mm ²", "20 mm", False),
    ("120 N.m ± 5", "120 N.m", False), ("88 lb ft ± 5", "88 lb ft", False), ("88 lb ft (±5)", "88 lb ft", False),
    ("88 lb. ft. (±5)", "88 lb. ft.", False), ("88 lb. ft. (±5)", "88 lb. ft", False), ("120 N·m., ±5", "120 N·m.", False), ("88 lb. ft. (119 N·m)", "88 lb. ft.", True),
    ("4 US qt 6 oz", "4 US qt", False), ("88 lb ft (119 N·m)", "88 lb ft", True), ("Nut: 120 N·m. ± 5", "Nut: 120 N·m.", False),
    *((source, "20 mm", True) for source in (
        "20 mm", "Gap: 20 mm", "a | 20 mm | b", "Gap 20 mm (0.8 in)", "0.8 in (20 mm)", "Gap 20 mm, cold", "Gap 20 mm – cold",
        "≤ 20 mm, later 20 mm", "Gap max. 20 mm", "Gap 10 to 20 mm")),  # the last two: a limit in words is the reviewer's
    ("3. Tighten to 20 N·m. 4. Lower the car.", "3. Tighten to 20 N·m.", True), ("Front wheel 1. Lower the car.", "Front wheel", True),
    ("Lift it. 2. Lower the car.", "2. Lower the car.", True), (" ", " ", False),
])
def test_an_excerpt_is_whole_words_of_its_fragment(fragment, quoted, holds):
    """Cut inside a number it would state another value."""
    assert _holds(fragment, quoted) is holds


@pytest.mark.parametrize("fragment,row,holds", [
    ("Item | Torque (ft-lb)\nPan bolt | 106 in-lb", "Pan bolt | 106", False), ("Item | Capacity (L)\nOil | 4 ½", "Oil | 4", False),
    ("a | 1 | 2", "a | 1", False), ("a | 1 | 2", "1 | 2", False), ("a | 1\n2 | b", "1 2", False), ("x a | 1", "a | 1", False),
    ("1 | 20\n2 | 30", "1 | 20", True), ("10 mm bolt | 20\n12 mm bolt | 30", "12 mm bolt | 30", True),
    ("| Pan  bolt|106 |", "Pan bolt | 106", True),
])
def test_a_table_row_is_quoted_whole(fragment, row, holds):
    """A cell that lost its own unit would get the header's."""
    assert _has_row(fragment, row) is holds
    table = json.loads(FIRST.read_bytes())
    table["fragments"][0]["original_text"] = table["fragments"][0]["original_text"].replace("| 143 |", "| 143 ft-lb |")
    with pytest.raises(Refused, match="excerpt is not"):
        build(Draft.model_validate_json(dumped(table)), b"", SCOPE)


HEADER, ROW = "Fastener | Torque (N·m)", "Wheel nut | 143"


@pytest.mark.parametrize("fragment,holds", [
    (f"{HEADER}\n{ROW}", True), (f"| {HEADER} |\n| --- | :-: |\n| {ROW} |", True), (f"{HEADER}\n{ROW}\nPan bolt | 20", True),
    (f"Fastener | Width (mm)\n{ROW}", False), (f"{ROW}\n{HEADER}", False), (HEADER, False), ("", False),
    *((f"{HEADER}\n{between}\n{ROW}", False) for between in (
        "Pan bolt | 20", "Fastener | Width (mm)", "Part | 17", "Part | -", "In in-lb | ", "", "Torques in in-lb", "---", "--- | --- | ---", "--- | ---\n--- | ---")),
    (f"--- | ---\n{HEADER}\n{ROW}", False),
    (f"Widths | (mm)\n{HEADER}\n{ROW}", False),
])
def test_a_row_belongs_to_the_header_directly_above_it(fragment, holds):
    assert _has_table_row(fragment, HEADER, ROW) is holds


@pytest.mark.parametrize("between,accepted", [
    ("--- | --- | ---", True), ("---", False), ("--- | --- | ---\n--- | --- | ---", False),
])
def test_only_one_rule_line_as_wide_as_the_header_stands_above_a_row(between, accepted):
    draft = json.loads(FIRST.read_bytes())
    table = draft["fragments"][0]
    header, row = table["original_text"].splitlines()
    table["original_text"] = f"{header}\n{between}\n{row}"
    if accepted:
        build(Draft.model_validate_json(dumped(draft)), b"", SCOPE)
    else:
        with pytest.raises(Refused, match="its row is not directly under its header"):
            build(Draft.model_validate_json(dumped(draft)), b"", SCOPE)


@pytest.mark.parametrize("header,between,row", [
    (None, "Part | Front width (mm) | Rear width (mm)", None),
    (None, "Torque in in-lb | | ", None),
    ("Fastener | Front axle torque | Rear axle torque", "Part | Rear axle torque | Front axle torque", "Wheel nut | 143 N·m | 151 N·m"),
])
def test_a_row_does_not_get_the_header_of_the_table_above_it(header, between, row):
    """No empty line marks the second table. The last case would exchange the axles."""
    draft = json.loads(FIRST.read_bytes())
    table = draft["fragments"][0]
    old_header, old_row = table["original_text"].splitlines()
    for record, value, column in zip(draft["records"], ("143", "151"), (1, 2)):
        if header:
            record["source"].update(header=header, excerpt=row, value_column=header.split(" | ")[column])
            record["body"]["raw_value"] = f"{value} N·m"
    table["original_text"] = f"{header or old_header}\n{row or old_row}"
    build(Draft.model_validate_json(dumped(draft)), b"", SCOPE)
    table["original_text"] = f"{header or old_header}\nPan bolt | 20 N·m | 20 N·m\n{between}\n{row or old_row}"
    with pytest.raises(Refused, match="its row is not directly under its header"):
        build(Draft.model_validate_json(dumped(draft)), b"", SCOPE)


@pytest.mark.parametrize("page", [12, None])
def test_a_row_does_not_get_the_unit_of_another_fragment(page):
    """Both lines are cited, word for word, but the row's own table is in mm. The right table is on another page."""
    draft = json.loads(FIRST.read_bytes())
    table = draft["fragments"][0]
    header, row = table["original_text"].splitlines()
    draft["fragments"].append({**table, "name": "other-page", "page": 13})
    table["original_text"] = f"{header}\nPan bolt | 20 | 20"
    draft["fragments"].append({**table, "name": "width-table", "page": page,
                               "original_text": f"Fastener | Front width (mm) | Rear width (mm)\n{row}"})
    for record in draft["records"][:2]:
        record["source"]["fragments"] += ["width-table", "other-page"]
    with pytest.raises(Refused, match="its row is not directly under its header"):
        build(Draft.model_validate_json(dumped(draft)), b"", SCOPE)


# --- entry files -----------------------------------------------------------------------------------------------------

def test_each_fault_in_an_entry_file_is_refused(files, capsys):
    """T-ENT-2: ``load`` runs every check again, before it needs a database."""
    good = as_json(entry_of())
    record = json.loads(good["records"][0]["content"])

    def content(path, value):
        return json.dumps(edited(record, path, value), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    last = good["records"][-1]
    cases = [
        (edited(good, "schema", "carvis-entry/2"), "schema: literal_error"),
        (edited(good, "note", CONTENT), "the top level: extra_forbidden"),
        (edited(good, "revision.created_at", "2020"), "revision: extra_forbidden"),
        (edited(good, "records.0.digest", "0" * 64), "records.0: extra_forbidden"),
        (edited(good, "records.0.id", str(uuid.uuid4())), "records.0.id: not a UUID version 7"),
        (edited(good, "records.0.id", CONTENT), "records.0.id: uuid_parsing"),
        (edited(good, "records.1.id", good["records"][0]["id"]), "an ID is used twice"),
        (edited(good, "document.synthetic", False), "document.synthetic: literal_error"),
        (edited(good, "rights.basis", "owned"), "rights.basis: literal_error"),
        (edited(good, "records.0.content", content("body.quantity.value", "144")), "not valid carvis-evidence/1"),
        (edited(good, "records.0.content", json.dumps(record)), "not in its canonical form"),
        (edited(good, "records.0.content", content("source.revision_id", str(new_id()))), "its source is not in this file"),
        (edited(good, "records.0.content", content("source.fragment_ids", [str(new_id())])), "its source is not in this file"),
        (edited(good, "records.0.content", content("source.page", 13)), "not in a fragment of its page"),
        (edited(good, "records", [last, *good["records"][:-1]]), "does not stand before it"),
        (edited(good, "records", good["records"][:1]), "no record uses it"),
        (edited(good, "records.0", ...), "does not stand before it"),
        (b'{"schema": 1, "schema": "carvis-entry/1"}', "unique keys"), (b"\xff", "not JSON"), (b"[", "not JSON"),
        (b"[" * 100_000, "not JSON"), (b"[]", "the top level: model_type"),
        (b" " * (20 * 1024 * 1024 + 1), "larger than 20 MB"),
    ]
    for value, message in cases:
        assert message in refused(capsys, "load", files(value)), message


def test_configuration_and_usage_errors(files, tmp_path, capsys, monkeypatch):
    good = files(as_json(entry_of()))
    for url in (None, "", "mysql://u:secret@h/d"):
        monkeypatch.delenv("CARVIS_LOADER_DATABASE_URL", raising=False)
        if url is not None:
            monkeypatch.setenv("CARVIS_LOADER_DATABASE_URL", url)
        error = refused(capsys, "load", good, code=2)
        assert "CARVIS_LOADER_DATABASE_URL" in error and "secret" not in error
    refused(capsys, "load", tmp_path / "missing.json", code=2)
    for argv in (["workspace", "f", "--new"], ["workspace", "f", "--new", "--name", "n"], ["workspace", "f", "--name", "n"],
                 ["workspace", "f", "--member", str(new_id())], ["build", "a", "b"], ["build", "a", "b", "--scope", "x"], []):
        with pytest.raises(SystemExit) as error:
            main(argv)
        assert error.value.code == 2


def test_a_workspace_file(files, tmp_path, capsys):
    """``--new`` gives new IDs; a file without an owner, or with one user twice, is refused."""
    path, owner, member = tmp_path / "w.json", new_id(), new_id()
    argv = ["workspace", str(path), "--new", "--name", "Simulation", "--owner", str(owner), "--member", str(member)]
    assert main(argv) == 0 and main(argv) == 2
    value = json.loads(path.read_bytes())
    assert value["members"] == [{"user_id": str(owner), "role": "owner"}, {"user_id": str(member), "role": "member"}]
    assert uuid.UUID(value["workspace_id"]).version == uuid.UUID(value["scope_id"]).version == 7
    capsys.readouterr()
    for path_, new, message in (("members.0.role", "member", "no owner"), ("members", [], "no owner"),
                                ("members.1.user_id", str(owner), "a user is named twice"),
                                ("members.0.role", "boss", "literal_error"), ("kind", "personal", "extra_forbidden"),
                                ("schema", "carvis-entry/1", "literal_error")):
        assert message in refused(capsys, "workspace", files(edited(value, path_, new)))
    assert "named twice" in refused(capsys, "workspace", tmp_path / "x", "--new", "--name", "n", "--owner", owner,
                                    "--member", owner)


def test_new_ids_are_version_7_and_carry_the_time():
    before = time.time_ns() // 1_000_000
    ids = [new_id() for _ in range(1000)]
    assert len(set(ids)) == 1000 and {(i.version, i.variant) for i in ids} == {(7, uuid.RFC_4122)}
    assert all(before <= i.int >> 80 <= time.time_ns() // 1_000_000 for i in ids)


def test_check_is_what_build_runs(monkeypatch):
    """``build`` cannot write what ``load`` would refuse."""
    def no(*_):
        raise Refused("checked")
    monkeypatch.setattr(entries, "check", no)
    with pytest.raises(Refused, match="checked"):
        entry_of()
