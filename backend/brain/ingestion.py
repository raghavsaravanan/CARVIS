"""Operator ingestion: from an original document to a draft (M2 B7b-2; docs/architecture/07-brain.md "Knowledge
construction"). No database; nothing here decides about evidence.

Usage (from ``backend/``)::

    python -m brain.ingestion register ORIGINAL REGISTRATION --media-type TYPE --document FILE --rights FILE --vehicle FILE
    python -m brain.ingestion parse REGISTRATION ORIGINAL PAGES --parser transcript|llamaparse [--parser-version V]
    python -m brain.ingestion extract REGISTRATION PAGES DRAFT --label LABEL [--report FILE]

then ``python -m brain.entries build DRAFT ENTRY --scope ID`` and ``python -m brain.updates load ENTRY`` as for any draft.

- ``register`` comes first: it records the original's SHA-256 and its rights before the original goes anywhere.
- ``parse`` refuses before a parser runs unless the original is the registered one and its rights permit that parser
  (``brain.sources.permit``). ``llamaparse`` sends the original to LlamaParse: it needs ``LLAMA_CLOUD_API_KEY``, a pinned
  ``--parser-version``, and rights with ``allow_cloud_parse`` and ``allow_external_model``. ``transcript`` reads an
  operator's Markdown transcription locally.
- ``extract`` writes the draft and prints the places it left out, by number and rule.

Every output file is new (never over an existing one). Output names numbers, rules and parsers, never content.
Exit status: 0 done, 1 refused, 2 usage or configuration error.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from brain.entries import Refused, UsageError, read
from brain.extract import dumps, extract
from brain.sources import LlamaParseAdapter, Pages, Parser, Registration, Transcript, parse, read_original, register


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_bytes())
    except OSError as error:
        raise UsageError(f"An input file cannot be read ({type(error).__name__}).") from None
    except ValueError:
        raise Refused("an input file is not JSON") from None


def _write_new(path: Path, data: bytes) -> None:
    try:
        with open(path, "xb") as file:
            file.write(data)
    except OSError as error:
        raise UsageError(f"The output file cannot be written ({type(error).__name__}).") from None


def _model(value: BaseModel) -> bytes:
    return (value.model_dump_json(by_alias=True, indent=2) + "\n").encode()


def _parser(name: str, version: str | None) -> Parser:
    if name == "transcript":
        if version is not None:
            raise UsageError("--parser-version is only for llamaparse.")
        return Transcript()
    if version is None:
        raise UsageError("llamaparse needs a pinned --parser-version.")
    return LlamaParseAdapter(version)


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m brain.ingestion")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("register", help="record an original and its rights before it goes anywhere")
    command.add_argument("original", type=Path)
    command.add_argument("registration", type=Path)
    command.add_argument("--media-type", required=True, choices=("application/pdf", "text/markdown"))
    for name in ("document", "rights", "vehicle"):
        command.add_argument(f"--{name}", type=Path, required=True)
    command = commands.add_parser("parse", help="parse a registered original into pages, if its rights permit the parser")
    command.add_argument("registration", type=Path)
    command.add_argument("original", type=Path)
    command.add_argument("pages", type=Path)
    command.add_argument("--parser", required=True, choices=("transcript", "llamaparse"))
    command.add_argument("--parser-version")
    command = commands.add_parser("extract", help="extract typed pending records into a draft")
    command.add_argument("registration", type=Path)
    command.add_argument("pages", type=Path)
    command.add_argument("draft", type=Path)
    command.add_argument("--label", required=True)
    command.add_argument("--report", type=Path)
    return parser.parse_args(argv)


def run(argv: list[str] | None = None) -> str:
    arguments = _arguments(argv)
    if arguments.command == "register":
        registration = register(read_original(arguments.original), arguments.media_type, _json(arguments.document),
                                _json(arguments.rights), _json(arguments.vehicle))
        _write_new(arguments.registration, _model(registration))
        return f"registered {registration.sha256}"
    registration = read(arguments.registration, Registration)[0]
    if arguments.command == "parse":
        parser = _parser(arguments.parser, arguments.parser_version)
        pages = parse(registration, read_original(arguments.original), parser)
        _write_new(arguments.pages, _model(pages))
        return f"pages: {len(pages.pages)}, parser {pages.parser}"
    result = extract(registration, read(arguments.pages, Pages)[0], arguments.label)
    _write_new(arguments.draft, dumps(result.draft))
    report = "\n".join(result.report)
    if arguments.report:
        _write_new(arguments.report, (report + "\n").encode())
    return f"records: {len(result.draft['records'])}, left out or noted: {len(result.report)}" + (
        f"\n{report}" if report and not arguments.report else "")


def main(argv: list[str] | None = None) -> int:
    try:
        print(run(argv))
    except (Refused, UsageError) as error:
        print(f"refused: {error}" if isinstance(error, Refused) else str(error), file=sys.stderr)
        return 1 if isinstance(error, Refused) else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
