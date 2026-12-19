"""``db.roles.as_owner`` and ``as_role`` never hide the error of a statement inside them.

A failing statement aborts the transaction; the ``RESET ROLE`` that followed in a ``finally`` then failed with
``InFailedSqlTransaction`` and replaced the real error (PostgreSQL 17's ``cannot set privileges of multirange types`` in
0003 was invisible). ``SET LOCAL`` ends with the transaction, so after an error the reset may fail quietly; on success it
must still run, so Alembic writes its version table as the login.
"""
from __future__ import annotations

import pytest

from db import roles


class Aborted(Exception):
    """Stands for psycopg's InFailedSqlTransaction."""


class Connection:
    def __init__(self, fail_on: str | None = None):
        self.statements: list[str] = []
        self.fail_on, self.aborted = fail_on, False

    def execute(self, statement):
        sql = str(statement)
        self.statements.append(sql)
        if self.aborted:
            raise Aborted(sql)
        if sql == self.fail_on:
            self.aborted = True
            raise ZeroDivisionError(sql)


@pytest.mark.parametrize("switch", [roles.as_owner, lambda c: roles.as_role(c, "carvis_reviewer")])
def test_the_error_inside_surfaces_not_the_failed_reset(switch):
    connection = Connection(fail_on="SELECT 1/0")
    with pytest.raises(ZeroDivisionError):
        with switch(connection):
            connection.execute("SELECT 1/0")
    assert connection.statements[-1] == "RESET ROLE"  # tried, and its failure kept quiet


@pytest.mark.parametrize("switch", [roles.as_owner, lambda c: roles.as_role(c, "carvis_reviewer")])
def test_a_python_error_inside_still_resets_the_role(switch):
    connection = Connection()
    with pytest.raises(KeyError):
        with switch(connection):
            raise KeyError("x")
    assert connection.statements[-1] == "RESET ROLE"


@pytest.mark.parametrize("switch", [roles.as_owner, lambda c: roles.as_role(c, "carvis_reviewer")])
def test_success_resets_the_role_and_a_failing_reset_is_not_hidden(switch):
    connection = Connection()
    with switch(connection):
        connection.execute("SELECT 1")
    assert connection.statements[0].startswith("SET LOCAL ROLE") and connection.statements[-1] == "RESET ROLE"
    connection = Connection(fail_on="RESET ROLE")
    with pytest.raises(ZeroDivisionError):
        with switch(connection):
            pass
