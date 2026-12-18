"""Technical normalization for operator ingestion (M2 B7b-2; docs/architecture/07-brain.md "Knowledge construction").

Normalization **finds** things; it never rewrites them. Every token keeps its exact span of the source text, and a fragment's
``original_text``, an excerpt and a ``raw_value`` are always cut from the source, never built from a token. Two uses:

- :func:`tokens`: the technical forms of 07 in a line of text: a quantity (a value, a range, a signed tolerance or a limit,
  with its unit), a torque-angle sequence, a trouble code, a thread and a position word. Numbers stay the strings of the
  source (``3.50`` is not ``3.5``); only a Unicode minus becomes ``-``. A number that could be read two ways (a decimal comma,
  a broken decimal, a fraction, a rate, a number glued to a letter) is no quantity at all.
- :func:`blocks`: a page of Markdown as headings, tables (each row with its cells under its own header), numbered steps,
  warnings and other paragraphs, each with the headings above it (its section) and the exact lines it was cut from.

Whether a value may become evidence is decided by the content contract (``brain.contracts``), never here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, NamedTuple

from brain.contracts import table_cells


class Measure(NamedTuple):
    """``numbers``: one for a value or a limit, ``(min, max)`` for a range, ``(lower, upper)`` offsets for a tolerance."""
    form: str
    numbers: tuple[str, ...]
    unit: str
    bound: str | None = None


@dataclass(frozen=True)
class Token:
    kind: str  # quantity, sequence, code, thread, position, word
    start: int
    end: int
    raw: str
    value: Any = None


# --- Tokens --------------------------------------------------------------------------------------------------------

# The canonical unit and how a source writes it. Longest first where one spelling starts another.
UNITS: tuple[tuple[str, str], ...] = (
    ("N·m", r"N\s?[·⋅.\-]?\s?m(?![\w.]\w)|newton[\s-]?met(?:er|re)s?"),
    ("ft-lb", r"(?:ft\.?\s?[·⋅.\-]?\s?lb[sf]?|lb[sf]?\.?\s?[·⋅.\-]?\s?ft|foot[\s-]?pounds?)\.?"),
    ("in-lb", r"(?:in\.?\s?[·⋅.\-]?\s?lb[sf]?|lb[sf]?\.?\s?[·⋅.\-]?\s?in|inch[\s-]?pounds?)\.?"),
    ("°C", r"°\s?C"), ("°F", r"°\s?F"),
    ("degree", r"°|degrees?(?!\s?(?:C|F|celsius|fahrenheit|centigrade|kelvin)\b)"),
    ("Ω", r"[ΩΩ]|ohms?"),
    ("kPa", r"kPa"), ("psi", r"psi"), ("bar", r"bar"), ("V", r"V"),
    ("mm", r"mm"), ("cm", r"cm"), ("mL", r"mL|ml"), ("US qt", r"US\s?qt"), ("Imp qt", r"Imp\s?qt"), ("qt", r"qts?"),
    ("L", r"L|liters?|litres?"),
)
_UNIT = "|".join(f"(?:{pattern})" for _, pattern in UNITS)
# A number that stands alone: not glued to a letter, a digit, a decimal point, a comma, a slash or a broken decimal.
_BARE = r"[+\-−]?(?:\d+(?:\.\d+)?|\.\d+)(?![\d,/]|\.\d|\.\s\d)"
_NUM = rf"(?<![\w.,/·⋅])(?<!\.\s){_BARE}"
# A unit ends there: not "mm/side", "mm per turn" or "mm2".
_END = r"(?![\w/])(?!\s?per\b)"
_VALUE = rf"{_NUM}\s?(?:{_UNIT}){_END}"
_BOUND = r"(?:max(?:imum|\.)?|min(?:imum|\.)?)"


def _group(name: str, pattern: str) -> str:
    return f"(?P<{name}>{pattern})"


_SCAN = re.compile("|".join([
    _group("sequence", rf"{_VALUE}(?:\s?\+\s?{_VALUE})+"),
    _group("pair", rf"\+(?:\d+(?:\.\d+)?)\s?(?:{_UNIT}){_END}\s+[\-−](?:\d+(?:\.\d+)?)\s?(?:{_UNIT}){_END}"),
    _group("plusminus", rf"±\s?(?:\d+(?:\.\d+)?)\s?(?:{_UNIT}){_END}"),
    _group("before", rf"(?<!\w)(?:{_BOUND}|[≤≥])\s?{_BARE}\s?(?:{_UNIT}){_END}"),
    _group("range", rf"{_NUM}\s?[\-–—]\s?{_NUM}\s?(?:{_UNIT}){_END}"),
    _group("value", rf"{_VALUE}(?:\s(?:max(?:imum)?|min(?:imum)?)(?!\w)\.?)?"),
    _group("code", r"(?<!\w)[PBCUpbcu][0-3][0-9A-Fa-f]{3}(?!\w)"),
    _group("thread", r"(?<!\w)M(\d{1,2})(?:\s?[×xX]\s?(\d(?:\.\d{1,2})?))?(?![\w.])"),
    _group("position", r"(?<!\w)(?:front|rear|left|right|upper|lower|inner|outer|LH|RH)(?!\w)"),
]), re.IGNORECASE)
_NUMBER = re.compile(r"[+\-−]?(?:\d+(?:\.\d+)?|\.\d+)")
_POSITIONS = {"lh": "left", "rh": "right"}


def _canonical_unit(text: str) -> str:
    """The unit that ``text`` (one unit, as the source writes it) is."""
    text = text.strip()
    for unit, pattern in UNITS:
        if re.fullmatch(pattern, text, re.IGNORECASE if unit not in ("V", "L", "mL") else 0):
            return unit
    raise ValueError("not a unit")  # unreachable: the scan matched one


def _number(text: str) -> str:
    return text.replace("−", "-")


def _measure(text: str) -> Measure:
    """One value with its unit, and its bound if it has one."""
    bound = None
    match = re.match(rf"\s*(?:(?P<pre>{_BOUND}|[≤≥])\s?)?(?P<n>{_NUMBER.pattern})\s?(?P<u>.*?)"
                     rf"(?:\s(?P<post>max(?:imum)?|min(?:imum)?)\.?)?\s*$", text, re.IGNORECASE)
    assert match is not None
    for word in (match["pre"], match["post"]):
        if word:
            bound = "max" if word.lower().startswith("max") or word == "≤" else "min"
    return Measure("limit" if bound else "value", (_number(match["n"]),), _canonical_unit(match["u"]), bound)


def tokens(text: str) -> list[Token]:
    """The technical forms of ``text`` in order, and every other run of non-space characters as a ``word``."""
    found: list[Token] = []
    at = 0

    def words(until: int) -> None:
        for word in re.finditer(r"\S+", text[at:until]):
            found.append(Token("word", at + word.start(), at + word.end(), word[0]))

    for match in _SCAN.finditer(text):
        kind, raw = match.lastgroup, match[0]
        value: Any
        if kind == "sequence":
            value = tuple(_measure(stage) for stage in re.split(r"\s?\+\s?(?=[\d.])", raw))
        elif kind == "pair":
            upper, lower = (_measure(part) for part in re.split(r"\s+(?=[\-−])", raw, maxsplit=1))
            if upper.unit != lower.unit:
                continue
            value, kind = Measure("tolerance", (lower.numbers[0], upper.numbers[0]), upper.unit), "quantity"
        elif kind == "plusminus":
            one = _measure(raw.lstrip("±"))
            value, kind = Measure("tolerance", ("-" + one.numbers[0], "+" + one.numbers[0]), one.unit), "quantity"
        elif kind in ("before", "value"):
            value, kind = _measure(raw), "quantity"
        elif kind == "range":
            parts = re.fullmatch(rf"({_NUMBER.pattern})\s?[\-–—]\s?({_NUMBER.pattern})\s?(.+)", raw)
            value = Measure("range", (_number(parts[1]), _number(parts[2])), _canonical_unit(parts[3]))
            kind = "quantity"
        elif kind == "code":
            value = raw.upper()
        elif kind == "thread":
            value = (match.group(match.re.groupindex["thread"] + 1), match.group(match.re.groupindex["thread"] + 2))
        else:
            value = _POSITIONS.get(raw.lower(), raw.lower())
        words(match.start())
        found.append(Token(kind, match.start(), match.end(), raw, value))
        at = match.end()
    words(len(text))
    return found


# --- Blocks --------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Row:
    number: int  # the row's place under its header, counting every line
    cells: tuple[str, ...]
    text: str  # the header line, its rule line and this row's line, exactly as on the page


@dataclass(frozen=True)
class Block:
    kind: str  # table, steps, warning, text
    section: tuple[str, ...]
    text: str  # the exact lines of the page
    title: str | None = None  # a table's: the line directly above it
    header: tuple[str, ...] = ()
    rows: tuple[Row, ...] = ()
    steps: tuple[tuple[int, str], ...] = ()
    heading: str | None = None  # the exact line of the nearest heading above it
    line: int = -1  # steps: the line of the page where the list starts


HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
STEP = re.compile(r"^\s*(\d{1,2})[.)]\s+(\S.*?)\s*$")
WARNING = re.compile(r"^\s*(?:\*\*)?(?:WARNING|CAUTION|DANGER)\b", re.IGNORECASE)
RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$")


def _is_row(line: str) -> bool:
    return "|" in line and line.strip() != ""


def blocks(page: str) -> list[Block]:
    """The blocks of one page of Markdown, in order."""
    lines = page.splitlines()
    found: list[Block] = []
    headings: list[tuple[int, str, str]] = []
    paragraph: list[str] = []
    i = 0
    text_ended = -1  # the line after the last paragraph

    def section() -> tuple[str, ...]:
        return tuple(text for _, text, _ in headings)

    def flush() -> None:
        if paragraph:
            text = "\n".join(paragraph)
            found.append(Block("warning" if WARNING.match(paragraph[0]) else "text", section(), text))
            paragraph.clear()
            nonlocal text_ended
            text_ended = i

    while i < len(lines):
        line = lines[i]
        heading = HEADING.match(line)
        if heading:
            flush()
            level = len(heading[1])
            headings[:] = [entry for entry in headings if entry[0] < level] + [(level, heading[2], line)]
            i += 1
        elif _is_row(line) and i + 1 < len(lines) and RULE.match(lines[i + 1]) \
                and len(table_cells(lines[i + 1])) == len(table_cells(line)):
            flush()
            title = None  # a one-line paragraph directly above, or one blank line above
            if found and found[-1].kind == "text" and "\n" not in found[-1].text and text_ended >= i - 1 \
                    and all(not text.strip() for text in lines[text_ended:i]):
                title = found.pop().text.strip()
            header = tuple(table_cells(line))
            end = i + 2
            rows = []
            while end < len(lines) and _is_row(lines[end]):
                cells = tuple(table_cells(lines[end]))
                if len(cells) == len(header):
                    rows.append(Row(end - i - 1, cells, "\n".join((line, lines[i + 1], lines[end]))))
                end += 1
            found.append(Block("table", section(), "\n".join(lines[i:end]), title, header, tuple(rows)))
            i = end
        elif STEP.match(line):
            flush()
            end = i
            while end < len(lines) and STEP.match(lines[end]):
                end += 1
            steps = tuple((int(m[1]), m[2]) for m in map(STEP.match, lines[i:end]))
            found.append(Block("steps", section(), "\n".join(lines[i:end]), steps=steps,
                               heading=headings[-1][2] if headings else None, line=i))
            i = end
        elif not line.strip():
            flush()
            i += 1
        else:
            paragraph.append(line)
            i += 1
    flush()
    return found
