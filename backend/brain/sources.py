"""Source registration before transmission, and the parser behind one gate (M2 B7b-2; docs/architecture/07-brain.md
"Knowledge construction").

- A **registration** (``carvis-source/1``) is written once, before an original goes anywhere: the SHA-256 and media type of
  the original, its document and rights exactly as the draft will carry them (``brain.entries``: only a synthetic source,
  every permission explicit), and the vehicle that the operator says the document is for.
- :func:`parse` runs :func:`permit` first, and only then builds or calls a parser: the bytes must be the registered ones, the
  parser must read their media type, and a parser that sends them to a third party (``cloud``) needs the right
  ``allow_cloud_parse``; one that may run a model over them (``external_model``) also needs ``allow_external_model``.
  The bytes that were checked are the bytes that are parsed (no second read of the file).
- The result is a **pages file** (``carvis-pages/1``): which parser read which original, and each page's text.

A parser is anything with ``name``, ``version``, ``cloud``, ``media_types`` and ``parse(data) -> [(page, markdown)]``. Two
exist: :class:`Transcript` (an operator's Markdown, local) and :class:`LlamaParseAdapter` (the LlamaParse service, the 07
baseline for digital PDFs). LlamaParse counts as an external model: its parsing modes beyond a plain text dump may run a
language model over the pages, so it needs both permissions. Extraction itself (``brain.extract``) uses no model.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Annotated, Any, Callable, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from brain.contracts import Key
from brain.entries import Refused, Rights, Source, UsageError, _problem

MAX_ORIGINAL_BYTES = 200 * 1024 * 1024
MAX_PAGE_CHARS = 200_000
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
MediaType = Literal["application/pdf", "text/markdown"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Vehicle(_Model):
    """What the operator says the document is for. Every record starts from it; a variant is never added to it."""
    make: Key
    model: Key
    year_from: int = Field(ge=1900, le=2100)
    year_to: int = Field(ge=1900, le=2100)

    @model_validator(mode="after")
    def _ordered(self):
        if self.year_from > self.year_to:
            raise ValueError("reversed years")
        return self


class Registration(_Model):
    schema_: Literal["carvis-source/1"] = Field(alias="schema")
    sha256: Sha256
    media_type: MediaType
    document: Source
    rights: Rights
    vehicle: Vehicle


class Page(_Model):
    number: int = Field(ge=1, le=100000)
    markdown: Annotated[str, StringConstraints(min_length=1, max_length=MAX_PAGE_CHARS, pattern=r"^[^\x00]*$")]


class Pages(_Model):
    schema_: Literal["carvis-pages/1"] = Field(alias="schema")
    source_sha256: Sha256
    parser: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    parser_version: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    cloud: bool
    pages: tuple[Page, ...] = Field(min_length=1, max_length=5000)

    @model_validator(mode="after")
    def _ordered(self):
        numbers = [page.number for page in self.pages]
        if numbers != sorted(set(numbers)):
            raise ValueError("pages out of order or twice")
        return self


class ParserError(RuntimeError):
    """The parser failed or answered in a shape that is not understood. Names the rule, never content."""


class Parser(Protocol):
    name: str
    version: str
    cloud: bool
    external_model: bool
    media_types: frozenset[str]

    def parse(self, data: bytes) -> list[tuple[int, str]]: ...


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def register(data: bytes, media_type: str, document: dict[str, Any], rights: dict[str, Any],
             vehicle: dict[str, Any]) -> Registration:
    try:
        return Registration.model_validate({"schema": "carvis-source/1", "sha256": sha256(data), "media_type": media_type,
                                            "document": document, "rights": rights, "vehicle": vehicle})
    except ValidationError as error:
        raise Refused(f"not a valid registration: {_problem(error)}") from None


def permit(registration: Registration, data: bytes, parser: Parser) -> None:
    """Raise unless these bytes may be given to this parser. Runs before the parser does anything."""
    if sha256(data) != registration.sha256:
        raise Refused("the original is not the registered one")
    if registration.media_type not in parser.media_types:
        raise Refused(f"the parser {parser.name} does not read {registration.media_type}")
    if parser.cloud and registration.rights.allow_cloud_parse is not True:
        raise Refused(f"the source's rights do not permit a cloud parser ({parser.name})")
    if parser.external_model and registration.rights.allow_external_model is not True:
        raise Refused(f"the source's rights do not permit an external model ({parser.name})")


def read_original(path: Path) -> bytes:
    try:
        with open(path, "rb") as file:
            data = file.read(MAX_ORIGINAL_BYTES + 1)
    except OSError as error:
        raise UsageError(f"The original cannot be read ({type(error).__name__}).") from None
    if len(data) > MAX_ORIGINAL_BYTES:
        raise Refused("the original is larger than 200 MB")
    return data


def parse(registration: Registration, data: bytes, parser: Parser) -> Pages:
    permit(registration, data, parser)
    try:
        pages = parser.parse(data)
    except ParserError as error:
        raise Refused(f"parser {parser.name}: {error}") from None
    try:
        return Pages.model_validate({
            "schema": "carvis-pages/1", "source_sha256": registration.sha256, "parser": parser.name,
            "parser_version": parser.version, "cloud": parser.cloud,
            "pages": tuple({"number": number, "markdown": markdown} for number, markdown in pages)})
    except ValidationError as error:
        raise Refused(f"parser {parser.name}: {_problem(error)}") from None


# --- Parsers ---------------------------------------------------------------------------------------------------------

PAGE_MARK = re.compile(r"^<!-- page ([1-9][0-9]{0,4}) -->[ \t]*$", re.M)


class Transcript:
    """An operator's exact Markdown transcription, each page after a line ``<!-- page N -->``. Local: nothing is sent."""

    name, version, cloud, external_model, media_types = "transcript", "1", False, False, frozenset({"text/markdown"})

    def parse(self, data: bytes) -> list[tuple[int, str]]:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ParserError("the transcript is not UTF-8") from None
        marks = list(PAGE_MARK.finditer(text))
        if not marks or text[:marks[0].start()].strip():
            raise ParserError("the transcript does not start with a page mark")
        ends = [mark.start() for mark in marks[1:]] + [len(text)]
        return [(int(mark[1]), text[mark.end():end].strip("\n")) for mark, end in zip(marks, ends)]


# The prototype's instruction (backend/ingest.py), so that both read a manual the same way.
PARSE_PROMPT = (
    "Transcribe the manual faithfully as Markdown, preserving all numerical values, "
    "units, table columns, variant headers, ordered steps, warnings and footnotes. "
    "Do not synthesize torque tables, infer missing cells, convert units, or fill missing values."
)
API_KEY_ENV = "LLAMA_CLOUD_API_KEY"


def _llamaparse_client(version: str, timeout: int) -> Any:
    """The real client. Needs the key, and imports the package only here."""
    key = (os.getenv(API_KEY_ENV) or "").strip()
    if not key:
        raise ParserError(f"{API_KEY_ENV} is not set")
    from llama_parse import LlamaParse

    return LlamaParse(api_key=key, result_type="markdown", language="en", version=version, system_prompt=PARSE_PROMPT,
                      do_not_cache=True, invalidate_cache=True, ignore_errors=False, max_timeout=timeout)


def pages_of(results: Any) -> list[tuple[int, str]]:
    """The pages of an ``aget_json`` answer. Anything unexpected is refused: a provenance that is not the parser's is never
    made up."""
    if not isinstance(results, list) or not results:
        raise ParserError("no result")
    pages: list[tuple[int, str]] = []
    for result in results:
        if not isinstance(result, dict) or not isinstance(result.get("pages"), list):
            raise ParserError("a result without pages")
        for page in result["pages"]:
            if not isinstance(page, dict) or page.get("success") is False:
                raise ParserError("a page failed")
            number, markdown = page.get("page"), page.get("md")
            if type(number) is not int or number < 1 or not isinstance(markdown, str) or not markdown.strip():
                raise ParserError("a page without its number or text")
            pages.append((number, markdown))
    if not pages or len({number for number, _ in pages}) != len(pages):
        raise ParserError("no pages, or a page twice")
    return sorted(pages)


class LlamaParseAdapter:
    """LlamaParse, the 07 baseline for digital PDFs. ``client`` makes the client; tests give a recorded one."""

    name, cloud, external_model, media_types = "llamaparse", True, True, frozenset({"application/pdf"})

    def __init__(self, version: str, client: Callable[[], Any] | None = None, timeout: int = 600):
        """``version``: the service's parser version, pinned by the operator (never "latest")."""
        if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._-]{0,30}", version) or version.lower() == "latest":
            raise UsageError("A LlamaParse version must be pinned.")
        try:
            from importlib.metadata import version as installed

            package = installed("llama-parse")
        except Exception:  # noqa: BLE001 - only names the version
            package = "unknown"
        # The whole configuration: the package, the service's version and the instruction it was given.
        self.version = f"llama-parse {package}; {version}; markdown; prompt {sha256(PARSE_PROMPT.encode())[:12]}"
        self._client = client or (lambda: _llamaparse_client(version, timeout))
        self._timeout = timeout

    def parse(self, data: bytes) -> list[tuple[int, str]]:
        client = self._client()
        with tempfile.TemporaryDirectory() as folder:  # the checked bytes, never the operator's file again
            path = Path(folder) / "source.pdf"
            path.write_bytes(data)
            try:
                results = asyncio.run(asyncio.wait_for(client.aget_json(str(path)), self._timeout))
            except ParserError:
                raise
            except Exception as error:  # noqa: BLE001 - a provider failure; its message may hold content
                raise ParserError(f"the service failed ({type(error).__name__})") from None
        return pages_of(results)

