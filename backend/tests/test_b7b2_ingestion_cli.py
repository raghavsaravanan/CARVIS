"""M2 B7b-2: the operator commands, from an original to an entry file. No database and no network."""
from __future__ import annotations

import json

import pytest

from brain import entries, sources
from brain.ingestion import main
from tests.test_b7b2_sources import DOCUMENT, ORIGINAL, VEHICLE, VERSION, Recorded, no_network, rights  # noqa: F401


@pytest.fixture
def operator(tmp_path):
    def write(name, value):
        path = tmp_path / name
        path.write_bytes(value if isinstance(value, bytes) else json.dumps(value).encode())
        return path
    return write


def ok(capsys, *argv) -> str:
    assert main([str(a) for a in argv]) == 0, capsys.readouterr().err
    return capsys.readouterr().out


def refused(capsys, *argv, code=1) -> str:
    assert main([str(a) for a in argv]) == code
    return capsys.readouterr().err


def registered(operator, capsys, tmp_path, cloud=True, media="application/pdf", original=ORIGINAL):
    path = operator("original", original)
    ok(capsys, "register", path, tmp_path / "registration.json", "--media-type", media, "--document",
       operator("document.json", DOCUMENT), "--rights", operator("rights.json", rights(cloud)), "--vehicle",
       operator("vehicle.json", VEHICLE))
    return path, tmp_path / "registration.json"


def test_from_an_original_to_an_entry_file(operator, capsys, tmp_path, monkeypatch):
    original, registration = registered(operator, capsys, tmp_path)
    monkeypatch.setattr(sources, "_llamaparse_client", lambda version, timeout: Recorded())
    out = ok(capsys, "parse", registration, original, tmp_path / "pages.json", "--parser", "llamaparse", "--parser-version",
             VERSION)
    assert out == "pages: 2, parser llamaparse\n"
    out = ok(capsys, "extract", registration, tmp_path / "pages.json", tmp_path / "draft.json", "--label", "1")
    assert out.startswith("records: 9, left out or noted: ")
    assert "Wheel" not in out and "143" not in out
    scope = entries.new_id()
    assert entries.main(["build", str(tmp_path / "draft.json"), str(tmp_path / "entry.json"), "--scope", str(scope)]) == 0
    entry = entries.read(tmp_path / "entry.json", entries.Entry)[0]
    assert entry.revision.sha256 == sources.sha256(ORIGINAL) and len(entry.records) == 9


def test_without_permission_nothing_is_parsed_or_written(operator, capsys, tmp_path, monkeypatch):
    original, registration = registered(operator, capsys, tmp_path, cloud=False)
    calls = []
    monkeypatch.setattr(sources, "_llamaparse_client", lambda *a: calls.append(a))
    err = refused(capsys, "parse", registration, original, tmp_path / "pages.json", "--parser", "llamaparse",
                  "--parser-version", VERSION)
    assert "do not permit a cloud parser" in err and calls == [] and not (tmp_path / "pages.json").exists()
    original.write_bytes(ORIGINAL + b"changed")
    err = refused(capsys, "parse", registration, original, tmp_path / "pages.json", "--parser", "llamaparse",
                  "--parser-version", VERSION)
    assert "not the registered one" in err and calls == []


def test_a_local_transcript(operator, capsys, tmp_path):
    text = "<!-- page 1 -->\n# Wheels\n\n## Tightening torques for installation\n\n| Fastener | Front axle torque (N·m) |\n" \
           "|---|---|\n| Wheel nut | 143 |\n"
    original, registration = registered(operator, capsys, tmp_path, cloud=False, media="text/markdown",
                                        original=text.encode())
    ok(capsys, "parse", registration, original, tmp_path / "pages.json", "--parser", "transcript")
    ok(capsys, "extract", registration, tmp_path / "pages.json", tmp_path / "draft.json", "--label", "1", "--report",
       tmp_path / "report.txt")
    assert [r["name"] for r in json.loads((tmp_path / "draft.json").read_text())["records"]] == ["p1-b1-r1-c2"]


def test_usage_and_files_are_never_overwritten(operator, capsys, tmp_path):
    original, registration = registered(operator, capsys, tmp_path, cloud=False, media="text/markdown",
                                        original=b"<!-- page 1 -->\nx\n")
    assert "pinned --parser-version" in refused(capsys, "parse", registration, original, tmp_path / "p.json", "--parser",
                                                "llamaparse", code=2)
    assert "only for llamaparse" in refused(capsys, "parse", registration, original, tmp_path / "p.json", "--parser",
                                            "transcript", "--parser-version", "1", code=2)
    err = refused(capsys, "register", original, registration, "--media-type", "text/markdown", "--document",
                  operator("d.json", DOCUMENT), "--rights", operator("r.json", rights(False)), "--vehicle",
                  operator("v.json", VEHICLE), code=2)
    assert "cannot be written" in err  # the registration exists: written once
    assert "cannot be read" in refused(capsys, "parse", registration, tmp_path / "missing", tmp_path / "p.json", "--parser",
                                       "transcript", code=2)
    assert "rights" in refused(capsys, "register", original, tmp_path / "new.json", "--media-type", "text/markdown",
                               "--document", operator("d2.json", DOCUMENT), "--rights",
                               operator("r2.json", {**rights(False), "basis": "licensed"}), "--vehicle",
                               operator("v2.json", VEHICLE))
