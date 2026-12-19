"""No migration may grant a role to, or revoke it from, CURRENT_USER or SESSION_USER.

Supabase's ``supautils`` extension crashes the server process (signal 11) on ``GRANT <role> TO CURRENT_USER``
(rehearsal on supabase/postgres 17.6.1.064, 2026-12-18), which aborted the staging upgrade at 0002. Migrations
name the role explicitly through ``quote_ident(current_user)`` instead. This test reads the source only: every string
constant of the migrations, ``migrations/env.py`` and ``backend/db`` except docstrings, so a statement split over lines
or following a multi-line string is still seen (comments are not part of the syntax tree).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
VERSIONS = BACKEND / "migrations" / "versions"
FORBIDDEN = re.compile(r"\b(TO|FROM|GRANTED\s+BY)\s+(CURRENT_USER|SESSION_USER|CURRENT_ROLE)\b", re.IGNORECASE)


def scanned() -> list[Path]:
    return [*sorted(VERSIONS.glob("*.py")), BACKEND / "migrations" / "env.py", *sorted((BACKEND / "db").glob("*.py"))]


def _docstrings(tree: ast.Module) -> set[int]:
    """The ids of the docstring nodes: the first statement of a module, class or function, if it is a string."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                found.add(id(first.value))
    return found


def offenders(paths: list[Path]) -> list[str]:
    found = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        docstrings = _docstrings(tree)
        strings = sorted((node.lineno, node.value) for node in ast.walk(tree)
                         if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings)
        for line, value in strings:
            match = FORBIDDEN.search(value)
            if match:
                found.append(f"{path.name}:{line}: {' '.join(match.group(0).split())}")
    return found


def test_the_scanned_files_are_found() -> None:
    paths = scanned()
    assert len(list(VERSIONS.glob("0*.py"))) >= 17
    assert all(path.is_file() for path in paths) and (BACKEND / "db" / "roles.py") in paths


def test_no_migration_grants_to_or_revokes_from_the_session_role() -> None:
    assert offenders(scanned()) == [], "name the role explicitly (see 0002_roles._me):\n" + "\n".join(offenders(scanned()))


def test_the_check_catches_the_old_form() -> None:
    assert FORBIDDEN.search('    op.execute("GRANT carvis_owner TO CURRENT_USER WITH INHERIT FALSE, SET TRUE")')
    assert FORBIDDEN.search("REVOKE carvis_owner FROM CURRENT_USER GRANTED BY CURRENT_USER")
    assert not FORBIDDEN.search('    op.execute(f"GRANT carvis_owner TO {_me()} WITH INHERIT FALSE, SET TRUE")')


def test_an_offender_after_a_multi_line_constant_is_found(tmp_path: Path) -> None:
    """The line-based scanner missed this: the closing quotes of a multi-line constant hid the code after it."""
    source = tmp_path / "0099_example.py"
    source.write_text('''"""Docstring: GRANT x TO CURRENT_USER is explained here and not flagged."""
CHECK = """
SELECT 1
"""


def upgrade():
    """Also a docstring: REVOKE x FROM SESSION_USER."""
    # A comment: GRANT x TO CURRENT_USER
    op.execute("GRANT carvis_owner TO CURRENT_USER")
    op.execute(f"REVOKE {role} FROM "
               "current_role")
    op.execute("""GRANT carvis_owner TO
        SESSION_USER""")
''', encoding="utf-8")
    assert offenders([source]) == ["0099_example.py:10: TO CURRENT_USER", "0099_example.py:11: FROM current_role",
                                   "0099_example.py:13: TO SESSION_USER"]
