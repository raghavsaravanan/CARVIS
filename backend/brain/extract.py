"""Typed pending extraction (M2 B7b-2; docs/architecture/07-brain.md "Knowledge construction", roadmap CAR-043).

A pages file and its registration become a ``carvis-draft/1`` draft, the file that ``python -m brain.entries build`` turns
into an entry file. There is no state in a draft: whatever it holds loads ``pending`` and is inert until a reviewer and a
publisher decide (13 §6). Deterministic, no model, and nothing is guessed:

- **Specifications**: one per table cell whose column header names a property. Component, operation and positions come from
  the headings above the table, its title, the row's label and the column's header; each of them must resolve whole on
  the reviewed list (``brain.terms``), and none may disagree. A variant that the row names is put in ``unresolved``. A
  row that another column qualifies (a position, a condition, a note) is left out: only variant, unit and value columns
  may stand beside the value. Every page's tables are read before any step is linked.
- **Procedures**: one per numbered list under a heading that names a component and an operation. Steps must be numbered
  1..n without a gap, and the last list of a page with no heading after it is left out when the next page has a list
  before its first heading or a first list that does not start at 1, so a procedure is never cut at a page. ``procedure_key`` is ``<the heading's words>-p<page>``: the same for the same
  revision, and two lists with the same key are both left out. A step's one quantity becomes ``{value:1}`` and requires the
  one extracted specification of the procedure's component with the same quantity (and no other position); none, or
  several, leaves the procedure out. Warnings under the same heading are required by it. Tools and prerequisites are not
  extracted (the reviewer adds them; the report says so).
- **Warnings**: one per ``WARNING:``/``CAUTION:``/``DANGER:`` paragraph whose headings name a component.

Each record then goes through the loader's own checks (``entries.build``): one that fails is left out with everything that
requires it. The **report** names each place left out (page, block, row, column numbers) and the rule, never content.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from brain import contracts, entries
from brain.contracts import Limit, Range, Sequence, Stage, Tolerance, Value, prose_problem
from brain.normalize import HEADING, Block, Row, blocks, tokens
from brain.sources import Pages, Registration
from brain.terms import Unresolved, merge, resolve

POSITION_KEYS = ("axle", "side", "level", "depth")
WARNING_LABEL = re.compile(r"^\s*(?:\*\*)?(?:WARNING|CAUTION|DANGER)(?:\*\*)?\s*[:\-–—]\s*(?:\*\*)?\s*", re.I)
_FROM_MEASURE = {"value": lambda m: Value(form="value", value=m.numbers[0], unit=m.unit),
                 "range": lambda m: Range(form="range", min=m.numbers[0], max=m.numbers[1], unit=m.unit),
                 "tolerance": lambda m: Tolerance(form="tolerance", lower=m.numbers[0], upper=m.numbers[1], unit=m.unit),
                 "limit": lambda m: Limit(form="limit", bound=m.bound, value=m.numbers[0], unit=m.unit)}


@dataclass
class Result:
    draft: dict[str, Any]
    report: list[str] = field(default_factory=list)


def _quantity(token: Any) -> Any:
    """The contract's quantity of a normalized token, or None if the contract has no such form or unit."""
    try:
        if token.kind == "sequence":
            return Sequence(form="sequence", stages=tuple(Stage(value=m.numbers[0], unit=m.unit) for m in token.value))
        return _FROM_MEASURE[token.value.form](token.value)
    except (ValueError, KeyError):
        return None


def _slug(text: str) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", text.lower()))[:80] or "untitled"


def _section(block: Block) -> str:
    return " / ".join(block.section)[:300]


class _Builder:
    def __init__(self, registration: Registration):
        self.vehicle = registration.vehicle.model_dump()
        self.fragments: dict[str, dict[str, Any]] = {}
        self.records: dict[str, dict[str, Any]] = {}
        self.report: list[str] = []

    def fragment(self, name: str, kind: str, page: int, block: Block, text: str, locator: str | None = None) -> str:
        self.fragments[name] = {"name": name, "kind": kind, "page": page, "section": _section(block) or None,
                                "locator": locator, "original_text": text}
        return name

    def record(self, name: str, kind: str, subject: dict[str, str], source: dict[str, Any], body: dict[str, Any],
               requires: list[dict[str, Any]] | None = None, unresolved: tuple[str, ...] = ()) -> None:
        self.records[name] = {"name": name, "kind": kind, "subject": subject, "applicability": dict(self.vehicle),
                              "unresolved": list(unresolved), "source": source, "requires": requires or [], "body": body}

    def context(self, block: Block) -> dict[str, str]:
        return merge(*(resolve(heading) for heading in block.section))


# --- Tables ------------------------------------------------------------------------------------------------------------

def _row_label_column(block: Block) -> int | None:
    """The column that names the row's part: the first, unless its header names a variant (then the row is a variant's)."""
    first = re.sub(contracts.LABEL_ENDINGS, "", " ".join(re.split(r"[\s_]+", block.header[0].lower().strip())))
    return None if first in contracts.VARIANT_LABELS else 0


def _neutral(header: str) -> bool:
    """A column whose cell may stand beside a value: a variant (the contract puts it in ``unresolved``), a unit (the
    contract compares it) or another value. Any other column (a position, a condition, a note) qualifies the row."""
    label = re.sub(contracts.LABEL_ENDINGS, "", " ".join(re.split(r"[\s_]+", header.lower().strip())))
    if label in contracts.VARIANT_LABELS or {"unit", "units"} & set(re.findall(r"[a-z]+", header.lower())):
        return True
    try:
        return "property" in resolve(header)
    except Unresolved:
        return False


def _variants(source: dict[str, Any]) -> tuple[str, ...]:
    probe = contracts.Source(revision_id=UUID(int=1), fragment_ids=(UUID(int=2),), **source)
    return tuple(sorted(contracts.variants(probe)))


def _table(builder: _Builder, page: int, index: int, block: Block) -> None:
    place = f"page {page}, block {index}"
    if not block.section:
        builder.report.append(f"{place}: a table without a heading")
        return
    label = _row_label_column(block)
    for column, header in enumerate(block.header):
        if column == label:
            continue
        try:
            meaning = resolve(header)
        except Unresolved:
            continue  # not a value column: a variant, a unit or a note column; the contract checks what it says
        if "property" not in meaning:
            continue
        for row in block.rows:
            _cell(builder, page, index, block, row, column, place)


def _cell(builder: _Builder, page: int, index: int, block: Block, row: Row, column: int, place: str) -> None:
    where = f"{place}, row {row.number}, column {column + 1}"
    raw = row.cells[column]
    if raw.lower() in contracts.NOT_GIVEN:
        return
    label = _row_label_column(block)
    try:
        texts = [*block.section, *([block.title] if block.title else []),
                 *([row.cells[label]] if label is not None else []), block.header[column]]
        meaning = merge(*(resolve(text) for text in texts))
    except Unresolved as error:
        builder.report.append(f"{where}: {error}")
        return
    if not {"component", "operation", "property"} <= set(meaning):
        builder.report.append(f"{where}: no component, operation and property")
        return
    for other, cell in enumerate(row.cells):
        if other not in (column, label) and cell.lower() not in contracts.NOT_GIVEN and not _neutral(block.header[other]):
            builder.report.append(f"{where}: column {other + 1} says something about the row that is not extracted")
            return
    lines = row.text.splitlines()
    source = {"page": page, "section": _section(block), "table": block.title, "row": row.number, "excerpt": lines[-1],
              "header": lines[0], "value_column": block.header[column]}
    try:
        quantity = contracts.read_quantity(raw, contracts.outside_unit(contracts.Source(
            revision_id=UUID(int=1), fragment_ids=(UUID(int=2),), **source), raw))
        unresolved = _variants(source)
    except ValueError:
        builder.report.append(f"{where}: the value is not in a known form")
        return
    if quantity is None:
        builder.report.append(f"{where}: the value is not in a known form")
        return
    name = f"p{page}-b{index}-r{row.number}"
    builder.fragment(name, "row", page, block, row.text, block.title)
    builder.record(f"{name}-c{column + 1}", "specification", meaning, {"fragments": [name], **source},
                   {"raw_value": raw, "quantity": quantity.model_dump(mode="json")}, unresolved=unresolved)


# --- Procedures and warnings ---------------------------------------------------------------------------------------------

def _warning(builder: _Builder, page: int, index: int, block: Block) -> str | None:
    where = f"page {page}, block {index}"
    text = WARNING_LABEL.sub("", block.text, count=1)
    try:
        component = builder.context(block).get("component")
    except Unresolved as error:
        builder.report.append(f"{where}: {error}")
        return None
    if component is None or prose_problem(text) or not text.strip():
        builder.report.append(f"{where}: a warning without its component, or with a quantity")
        return None
    name = f"p{page}-b{index}"
    builder.fragment(name, "warning", page, block, block.text)
    builder.record(f"{name}-warning", "warning", {"component": component},
                   {"fragments": [name], "page": page, "section": _section(block), "excerpt": block.text}, {"text": text})
    return f"{name}-warning"


def _procedure(builder: _Builder, page: int, index: int, block: Block, heading: str, warnings: list[str],
               keys: dict[str, int]) -> None:
    where = f"page {page}, block {index}"
    numbers = [number for number, _ in block.steps]
    if numbers != list(range(1, len(numbers) + 1)):
        builder.report.append(f"{where}: the steps are not numbered 1 to {len(numbers)}")
        return
    try:
        meaning = builder.context(block)
    except Unresolved as error:
        builder.report.append(f"{where}: {error}")
        return
    if not {"component", "operation"} <= set(meaning) or "property" in meaning:
        builder.report.append(f"{where}: the heading names no component and operation, or a property")
        return
    key = f"{_slug(heading)}-p{page}"
    if keys[key] > 1:
        builder.report.append(f"{where}: two procedures with the same key on one page")
        return
    if prose_problem(heading):
        builder.report.append(f"{where}: the heading holds a quantity")
        return
    subject = {name: meaning[name] for name in ("component", "operation", *POSITION_KEYS) if name in meaning}
    heading_fragment = builder.fragment(f"p{page}-b{index}-heading", "text", page, block, block.heading or heading)
    steps_fragment = f"p{page}-b{index}"
    staged: list[tuple[str, dict[str, Any], dict[str, Any], list[dict[str, Any]]]] = []
    lines = block.text.splitlines()
    for (number, text), line in zip(block.steps, lines):
        found = [token for token in tokens(text) if token.kind in ("quantity", "sequence")]
        requires: list[dict[str, Any]] = []
        if found:
            if len(found) > 1:
                builder.report.append(f"{where}, step {number}: more than one quantity")
                return
            target = _value_record(builder, subject, _quantity(found[0]))
            if target is None:
                builder.report.append(f"{where}, step {number}: no single specification of this component has its value")
                return
            text = text[:found[0].start] + "{value:1}" + text[found[0].end:]
            requires = [{"record": target, "role": "value"}]
        if prose_problem(text):
            builder.report.append(f"{where}, step {number}: a quantity that is not a value")
            return
        staged.append((f"{steps_fragment}-step{number}", {"fragments": [steps_fragment], "page": page,
                       "section": _section(block), "excerpt": line.strip()},
                       {"procedure_key": key, "number": number, "text": text}, requires))
    builder.fragment(steps_fragment, "text", page, block, block.text)
    for name, source, body, requires in staged:
        builder.record(name, "procedure_step", {}, source, body, requires)
    builder.record(f"{steps_fragment}-procedure", "procedure", subject,
                   {"fragments": [heading_fragment, steps_fragment], "page": page, "section": _section(block),
                    "excerpt": heading},
                   {"procedure_key": key, "title": heading, "step_count": len(staged)},
                   [*({"record": name, "role": "step"} for name, *_ in staged),
                    *({"record": name, "role": "warning"} for name in warnings)])
    builder.report.append(f"{where}: tools and prerequisites are not extracted; the reviewer adds them")


def _value_record(builder: _Builder, subject: dict[str, str], quantity: Any) -> str | None:
    if quantity is None:
        return None
    found = [name for name, record in builder.records.items() if record["kind"] == "specification"
             and record["subject"].get("component") == subject["component"]
             and all(record["subject"].get(key) in (None, subject.get(key)) for key in POSITION_KEYS)
             and record["body"]["quantity"] == quantity.model_dump(mode="json")]
    return found[0] if len(found) == 1 else None


# --- The draft -------------------------------------------------------------------------------------------------------------

def _drop(draft: dict[str, Any], name: str) -> list[str]:
    """Remove a record and everything that requires it, and every fragment no longer used. The names removed."""
    gone, queue = [], [name]
    while queue:
        current = queue.pop()
        if current in gone:
            continue
        gone.append(current)
        queue += [r["name"] for r in draft["records"] if any(q["record"] == current for q in r.get("requires", []))]
    draft["records"] = [r for r in draft["records"] if r["name"] not in gone]
    used = {f for r in draft["records"] for f in r["source"]["fragments"]}
    draft["fragments"] = [f for f in draft["fragments"] if f["name"] in used]
    return gone


def extract(registration: Registration, pages: Pages, label: str) -> Result:
    if pages.source_sha256 != registration.sha256:
        raise entries.Refused("the pages are not of the registered original")
    builder = _Builder(registration)
    parsed = [(page.number, blocks(page.markdown)) for page in pages.pages]
    keys: dict[str, int] = {}
    for number, found in parsed:
        for block in found:
            if block.kind == "steps" and block.section:
                key = f"{_slug(block.section[-1])}-p{number}"
                keys[key] = keys.get(key, 0) + 1
    for number, found in parsed:  # every page's specifications first, so that a step sees all of them
        for index, block in enumerate(found, 1):
            if block.kind == "table":
                _table(builder, number, index, block)
            elif block.kind == "text" and block.text.lstrip().startswith("!["):
                builder.report.append(f"page {number}, block {index}: a figure is not extracted")
    cut = _cut_at_pages(pages, parsed)
    for number, found in parsed:
        warnings: dict[tuple[str, ...], list[str]] = {}
        for index, block in enumerate(found, 1):
            if block.kind == "warning" and (name := _warning(builder, number, index, block)):
                warnings.setdefault(block.section, []).append(name)
        for index, block in enumerate(found, 1):
            if block.kind != "steps":
                continue
            if (number, index) in cut:
                builder.report.append(f"page {number}, block {index}: {cut[number, index]}")
                continue
            if not block.section:
                builder.report.append(f"page {number}, block {index}: steps without a heading")
                continue
            _procedure(builder, number, index, block, block.section[-1], warnings.get(block.section, []), keys)
    draft = {"schema": "carvis-draft/1", "document": registration.document.model_dump(),
             "rights": registration.rights.model_dump(),
             "revision": {"label": label, "parser": pages.parser, "parser_version": pages.parser_version,
                          "original": {"sha256": registration.sha256, "media_type": registration.media_type}},
             "fragments": list(builder.fragments.values()), "records": list(builder.records.values())}
    for fragment in draft["fragments"]:
        if fragment["locator"] is None:
            del fragment["locator"]
        if fragment["section"] is None:
            del fragment["section"]
    for record in draft["records"]:
        for name in [k for k, v in record["source"].items() if v is None]:
            del record["source"][name]
    _drop_unused(draft)
    _validate(draft, builder.report)
    return Result(draft, builder.report)


def _cut_at_pages(pages: Pages, parsed: list[tuple[int, list[Block]]]) -> dict[tuple[int, int], str]:
    """The lists that a page break may cut, whatever stands between the parts (a footer, a running header, the heading
    again). The last list of a page is **open** if no heading follows it on that page. The next page **continues** it if a
    list stands there before any heading, or if its first list does not start at 1. Then both are left out."""
    cut: dict[tuple[int, int], str] = {}
    headings = [[n for n, line in enumerate(page.markdown.splitlines()) if HEADING.match(line)] for page in pages.pages]
    for at in range(len(parsed) - 1):
        (number, found), (following_number, following) = parsed[at], parsed[at + 1]
        lists = [(index, block) for index, block in enumerate(found, 1) if block.kind == "steps"]
        if not lists or any(line > lists[-1][1].line for line in headings[at]):
            continue
        first_heading = min(headings[at + 1], default=float("inf"))
        later = [(index, block) for index, block in enumerate(following, 1) if block.kind == "steps"]
        continuing = [(index, block) for index, block in later if block.line < first_heading]
        if later and later[0][1].steps[0][0] != 1:
            continuing.append(later[0])
        if continuing:
            cut[number, lists[-1][0]] = "the steps may continue on the next page"
            for index, _ in continuing:
                cut[following_number, index] = "the steps may have begun on the page before"
    return cut


def _drop_unused(draft: dict[str, Any]) -> None:
    used = {f for r in draft["records"] for f in r["source"]["fragments"]}
    draft["fragments"] = [f for f in draft["fragments"] if f["name"] in used]


def _validate(draft: dict[str, Any], report: list[str]) -> None:
    """Leave out every record that the loader's own checks refuse, with what requires it, until the draft builds."""
    while draft["records"]:
        data = dumps(draft)
        try:
            entries.build(entries.Draft.model_validate_json(data), data, entries.new_id())
            return
        except entries.Refused as error:
            found = re.match(r"record (\S+): (.*)$", str(error))
            if found is None or not any(r["name"] == found[1] for r in draft["records"]):
                raise
            for name in _drop(draft, found[1]):
                report.append(f"record {name}: left out ({found[2] if name == found[1] else 'it requires a record left out'})")
    raise entries.Refused("nothing could be extracted")


def dumps(draft: dict[str, Any]) -> bytes:
    """The draft's bytes: the same pages give the same bytes."""
    return (json.dumps(draft, ensure_ascii=False, indent=2) + "\n").encode()
