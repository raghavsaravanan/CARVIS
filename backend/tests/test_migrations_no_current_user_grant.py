"""No migration may grant a role to, or revoke it from, CURRENT_USER or SESSION_USER.

Supabase's ``supautils`` extension crashes the server process (signal 11) on ``GRANT <role> TO CURRENT_USER``
(rehearsal on supabase/postgres 17.6.1.064, 2026-12-18), which aborted the staging upgrade at 0002. Migrations
name the role explicitly through ``quote_ident(current_user)`` instead. This test reads the source only.
"""

from __future__ import annotations

import re
from pathlib import Path

VERSIONS = Path(__file__).resolve().parents[1] / "migrations" / "versions"
FORBIDDEN = re.compile(r"\b(TO|FROM|GRANTED\s+BY)\s+(CURRENT_USER|SESSION_USER|CURRENT_ROLE)\b", re.IGNORECASE)


def _code_lines(text: str) -> list[tuple[int, str]]:
    """Lines outside docstrings and comments, so the explanation of the rule does not trip it."""
    out, in_doc = [], False
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        quotes = stripped.count('"""')
        if in_doc:
            in_doc = quotes % 2 == 0
            continue
        if stripped.startswith('"""'):
            in_doc = quotes == 1
            continue
        if stripped.startswith("#"):
            continue
        out.append((number, line))
    return out


def test_the_migrations_directory_is_found() -> None:
    assert len(list(VERSIONS.glob("0*.py"))) >= 17


def test_no_migration_grants_to_or_revokes_from_the_session_role() -> None:
    offenders = [
        f"{path.name}:{number}: {line.strip()}"
        for path in sorted(VERSIONS.glob("*.py"))
        for number, line in _code_lines(path.read_text(encoding="utf-8"))
        if FORBIDDEN.search(line)
    ]
    assert offenders == [], "name the role explicitly (see 0002_roles._me):\n" + "\n".join(offenders)


def test_the_check_catches_the_old_form() -> None:
    assert FORBIDDEN.search('    op.execute("GRANT carvis_owner TO CURRENT_USER WITH INHERIT FALSE, SET TRUE")')
    assert FORBIDDEN.search("REVOKE carvis_owner FROM CURRENT_USER GRANTED BY CURRENT_USER")
    assert not FORBIDDEN.search('    op.execute(f"GRANT carvis_owner TO {_me()} WITH INHERIT FALSE, SET TRUE")')
