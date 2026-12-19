"""The caller's own display name (M4-2b, ``PATCH /v1/me``).

Specification: ``docs/architecture/05-api-v1.md`` (``PATCH /v1/me``), ``04-identity-tenancy-rls.md`` and
``03-data-model.md``.

1. **Grant.** ``carvis_app`` may update ``users.display_name`` and ``users.updated_at``, nothing else of ``users``.
2. **Policy ``users_self_update``.** Only the row of ``app.user_id``, and only while it is ``active``: an account being
   deleted, or deleted, keeps its name as it is. The route refuses such a caller first (401); this is the second layer.

No new role, table or function. The length and trimming are the route's (1 to 80 characters); 0004's CHECK
(at most 200) stays. The downgrade loses nothing: the column is older than this revision. Test hook: forced failures are
honored only when ``CARVIS_ENV`` is ``local``.

Revision ID: 0020_profile_name
Revises: 0019_account_deletion
Create Date: 2026-12-19
"""

from __future__ import annotations

import os

from alembic import op
from sqlalchemy import text

from db.roles import APP_ROLE, METADATA_SCHEMA, SCHEMA, as_owner

revision = "0020_profile_name"
down_revision = "0019_account_deletion"
branch_labels = None
depends_on = None

S = SCHEMA
FAIL_STEPS = ("grant", "downgrade_grant")
USER = "NULLIF(pg_catalog.current_setting('app.user_id', true), '')::uuid"
OWN_ACTIVE_ROW = f"id = {USER} AND status = 'active'"
GRANT = f"UPDATE (display_name, updated_at) ON {S}.users"
POLICIES = {("users", "users_self_update"): f"FOR UPDATE TO {APP_ROLE} USING ({OWN_ACTIVE_ROW}) "
                                            f"WITH CHECK ({OWN_ACTIVE_ROW})"}


class ProfileMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().exec_driver_sql(sql)


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise ProfileMigrationError(f"forced failure at {step} (test hook)")


def _check_catalog(target: str, message: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise ProfileMigrationError(f"{message}: " + ", ".join(found))


def upgrade() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise ProfileMigrationError(f"Revision {down_revision} must be the current revision.")
    # Also refuses the grant or the policy of this revision when it is already there.
    _check_catalog(down_revision, f"The catalog is not that of {down_revision}; stop and review it before migrating")
    with as_owner(op.get_bind()):
        _exec(f"GRANT {GRANT} TO {APP_ROLE}")
        _maybe_fail("grant")
        for (table, name), rule in POLICIES.items():
            _exec(f"CREATE POLICY {name} ON {S}.{table} {rule}")
    _check_catalog(revision, "Catalog check failed")


def downgrade() -> None:
    with as_owner(op.get_bind()):
        for table, name in POLICIES:
            _exec(f"DROP POLICY {name} ON {S}.{table}")
        _exec(f"REVOKE {GRANT} FROM {APP_ROLE}")
        _maybe_fail("downgrade_grant")
    _check_catalog(down_revision, "Catalog check failed")
