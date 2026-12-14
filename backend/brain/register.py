"""The register: the list of every entry file and every update of the evidence, outside the database and outside Git
(M2 B7c; docs/architecture/13-evidence-protocol.md sections 6 and 7).

One private folder, shared by the operators and backed up::

    files/<SHA-256>.json   the exact bytes of an entry file or an update
    list/000007.json       the seventh item of the list: what it is, and the SHA-256 of its file
    list/000007.done       this update was reported as done

Nothing is ever changed or removed. An item is written completely and then linked under its number, which fails if the number
is taken. So of two commands at once, only one gets its update onto the list.

**The history that counts** (:meth:`Register.updates`) is the chain of updates, each naming the head before it. Only a
``recover`` takes updates off it: it follows an ``open`` that stands directly on an older head, and everything after that head
is given up. An ``open`` on an older head counts only together with its ``recover``.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

NOTHING = "0" * 64  # the head before the first update
REGISTER_ENV = "CARVIS_BRAIN_REGISTER"


class RegisterError(RuntimeError):
    """The register is incomplete, damaged or refuses. Names files and numbers, never content."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def update_text(kind: str, number: int, previous: str, **fields: Any) -> bytes:
    """The bytes of an update: always the same for the same content, so the head of an ``open`` is known before it exists."""
    return json.dumps({"schema": "carvis-update/1", "kind": kind, "number": number, "previous": previous, **fields},
                      sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()


@dataclass(frozen=True)
class Item:
    """One item of the list. ``kind``, ``number`` and ``previous`` are of an update, ``document`` of an entry file."""
    place: int
    type: str
    sha256: str
    kind: str | None = None
    number: int | None = None
    previous: str | None = None
    document: str | None = None

    @property
    def name(self) -> str:
        return f"update {self.number} ({self.kind})" if self.type == "update" else f"entry file {self.sha256[:12]}"


class Register:
    def __init__(self, folder: Path):
        self.files, self.list = folder / "files", folder / "list"
        if not folder.is_absolute() or not folder.is_dir():
            raise RegisterError("the register's folder must be an absolute path to a folder that exists")
        for path in (self.files, self.list):
            path.mkdir(mode=0o700, exist_ok=True)

    # --- reading

    def items(self) -> list[Item]:
        """The whole list. A gap or an unreadable item is an error: nobody can say what stood there."""
        found = []
        for place, path in enumerate(sorted(self.list.glob("*.json")), 1):
            try:
                item = Item(**json.loads(path.read_bytes()))
            except (OSError, ValueError, TypeError):
                raise RegisterError(f"item {path.name} of the list cannot be read") from None
            if path.name != f"{place:06}.json" or item.place != place or item.type not in ("update", "entry"):
                raise RegisterError(f"item {place} of the list is missing or damaged")
            found.append(item)
        return found

    def read(self, item: Item) -> bytes:
        """The bytes that the item was listed with."""
        try:
            data = (self.files / f"{item.sha256}.json").read_bytes()
        except OSError:
            raise RegisterError(f"the file of {item.name} is missing") from None
        if sha256(data) != item.sha256:
            raise RegisterError(f"the file of {item.name} is damaged")
        if item.type == "update":
            value = json.loads(data)
            if (value["kind"], value["number"], value["previous"]) != (item.kind, item.number, item.previous):
                raise RegisterError(f"the list describes {item.name} wrongly")
        return data

    def updates(self) -> list[Item]:
        """The history that counts (see the module text)."""
        chain: list[Item] = []
        aside: dict[str, Item] = {}  # an ``open`` on an older head, until its ``recover``
        for item in self.items():
            if item.type != "update":
                continue
            heads = [NOTHING, *(u.sha256 for u in chain)]
            if item.previous == heads[-1] and item.number == len(chain) + 1:
                chain.append(item)
            elif item.kind == "open" and item.previous in heads and item.number == heads.index(item.previous) + 1:
                aside[item.sha256] = item
            elif item.kind == "recover" and item.previous in heads and item.number == heads.index(item.previous) + 1:
                chain = [*chain[:item.number - 1], item]
            elif item.kind == "recover" and item.previous in aside and item.number == aside[item.previous].number + 1:
                chain = [*chain[:item.number - 2], aside[item.previous], item]
            else:
                raise RegisterError(f"{item.name} at place {item.place} does not follow any update of the list")
        return chain

    def is_done(self, item: Item) -> bool:
        return (self.list / f"{item.place:06}.done").exists()

    # --- writing

    def _write(self, path: Path, data: bytes) -> bool:
        """All of the file under this name, or nothing. False if the name is taken."""
        handle, name = tempfile.mkstemp(dir=path.parent, prefix=".new-")
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            try:
                os.link(name, path)
            except FileExistsError:
                return False
        finally:
            os.unlink(name)
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
        return True

    def _add(self, after: int, data: bytes, **description: Any) -> Item:
        item = Item(place=after + 1, sha256=sha256(data), **description)
        if not self._write(self.files / f"{item.sha256}.json", data):
            self.read(item)  # the same bytes are there from a command that was stopped, or the file is damaged
        text = json.dumps({key: value for key, value in vars(item).items() if value is not None}, sort_keys=True)
        if not self._write(self.list / f"{item.place:06}.json", text.encode()):
            raise RegisterError("another command added to the list at the same time; look again with `check`")
        return item

    def add_update(self, data: bytes, after: int) -> Item:
        """``after``: how long the list was when the update was made. If it is longer now, nothing is added."""
        value = json.loads(data)
        return self._add(after, data, type="update", kind=value["kind"], number=value["number"], previous=value["previous"])

    def add_entry(self, data: bytes, document: UUID, after: int) -> Item:
        return self._add(after, data, type="entry", document=str(document))

    def mark_done(self, item: Item) -> None:
        self._write(self.list / f"{item.place:06}.done", b"")


def from_environment() -> Register:
    folder = os.getenv(REGISTER_ENV)
    if not folder:
        raise RegisterError(f"{REGISTER_ENV} is not set")
    return Register(Path(folder))
