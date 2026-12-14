"""Binding a call to its Vapi call, and what "current call" means (M2 B5c).

Specification: the B5 design note (sections 4.3, 6.3 and 6.5; it calls this migration 0013),
``docs/architecture/06-vapi-ingress.md`` (factors F1 and F3) and ADR-0005. No row changes.

1. **Four columns on ``calls``.** ``bind_nonce_hash`` is the only one a caller supplies, at insert. The triggers set the
   other three: ``bind_expires_at`` (60 s after the insert), ``bound_at``, and ``live_until``, which says until when the
   last provider answer "this call is live" counts: 60 s, and never past an hour after the bind.
2. **``calls_guard``** admits two more changes, by the conversation's owner while it is open: ``created`` to ``bound``, once,
   with the nonce alive; and ``bound`` or ``active`` to ``active``, which only moves ``live_until``. The database cannot ask
   Vapi. It trusts its callers, the bind route and the webhook, to write ``active`` after a check and never otherwise.
3. **Current call.** ``turns_admit`` and ``webhook_events_admit`` accept an ``active`` call whose ``live_until`` has not
   passed, or a ``created`` one, which no provider knows. A ``bound`` call is never current. The store's statements use
   the same condition (``conversation_store.store.CURRENT_CALL``).
4. **The resolver** finds a bound call only during the hour after its bind.

The functions are 0007's with the edits below; a piece of text that is not there exactly once stops the migration.
The upgrade refuses a call that already has a Vapi ID or a bound status: no runtime path could write one. The downgrade
refuses while any call has been bound. Test hook: forced failures are honored only when ``CARVIS_ENV`` is ``local``.

Revision ID: 0014_call_bind
Revises: 0013_retention
Create Date: 2026-12-13
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

from alembic import op
from sqlalchemy import text

from db.roles import APP_ROLE, METADATA_SCHEMA, RESOLVER_ROLE, SCHEMA, as_owner

revision = "0014_call_bind"
down_revision = "0013_retention"
branch_labels = None
depends_on = None

S = SCHEMA
FAIL_STEPS = ("columns", "functions", "policy", "downgrade_functions", "downgrade_columns")
NONCE_LIFE = "interval '60 seconds'"
LEASE = "interval '60 seconds'"
MAX_CALL = "interval '1 hour'"

COLUMNS = (
    # An explicit character list: POSIX ranges can be collation dependent.
    "bind_nonce_hash text NULL CONSTRAINT calls_bind_nonce_hash_value "
    "CHECK (bind_nonce_hash ~ '^[0123456789abcdef]{64}$')",
    "bind_expires_at timestamptz NULL",
    "bound_at timestamptz NULL",
    "live_until timestamptz NULL",
)
# A Vapi ID and the time of the bind come together, never on a created call; a nonce only waits on a created call.
BINDING_SHAPE = """CHECK (
    (vapi_call_id IS NULL) = (bound_at IS NULL)
    AND (status <> 'created' OR bound_at IS NULL)
    AND (status <> 'bound' OR (bound_at IS NOT NULL AND live_until IS NULL))
    AND (status <> 'active' OR (bound_at IS NOT NULL AND live_until IS NOT NULL))
    AND (live_until IS NULL OR bound_at IS NOT NULL)
    AND (bind_nonce_hash IS NULL OR (status = 'created' AND bind_expires_at IS NOT NULL)))"""

RESOLVER_0012 = "status IN ('bound', 'active') AND vapi_call_id IS NOT NULL"
RESOLVER = f"{RESOLVER_0012} AND bound_at > pg_catalog.clock_timestamp() - {MAX_CALL}"


class CallBindMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


# --- The functions: 0007's, edited ----------------------------------------------------------------

def _functions_0007() -> dict[str, str]:
    spec = importlib.util.spec_from_file_location("conversations_0007", Path(__file__).with_name("0007_conversations.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return {name: source.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1) for name, source in (
        ("calls_admit", module.CALLS_ADMIT), ("calls_guard", module.CALLS_GUARD),
        ("turns_admit", module.TURNS_ADMIT), ("webhook_events_admit", module.WEBHOOK_EVENTS_ADMIT))}


def _edited(source: str, *edits: tuple[str, str]) -> str:
    for old, new in edits:
        if source.count(old) != 1:
            raise CallBindMigrationError("A trigger function of 0007 is not the one this revision edits.")
        source = source.replace(old, new)
    return source


ADMIT_DERIVES = f"""NEW.vapi_call_id := NULL;
  NEW.bound_at := NULL;
  NEW.live_until := NULL;
  NEW.bind_expires_at := CASE WHEN NEW.bind_nonce_hash IS NOT NULL
                              THEN pg_catalog.clock_timestamp() + {NONCE_LIFE} END;"""

GUARD_BINDS = f"""-- 1a. The bind, and a provider answer that the bound call is live. Only the conversation's owner, while it is open.
  --     The row may differ in the named columns only; the times are this function's.
  IF NEW.status IN ('bound', 'active') THEN
    SELECT c.user_id, c.ended_at INTO v_owner, v_conversation_ended FROM {S}.conversations AS c
      WHERE c.id = OLD.conversation_id AND c.workspace_id = OLD.workspace_id;
    IF NOT COALESCE(v_owner = v_user, false) THEN
      RAISE EXCEPTION USING ERRCODE = '42501', CONSTRAINT = 'calls_owner_only',
        MESSAGE = 'call refused: only its owner may change it';
    END IF;
    IF v_conversation_ended IS NOT NULL THEN
      RAISE EXCEPTION USING ERRCODE = '55000', CONSTRAINT = 'calls_conversation_open',
        MESSAGE = 'call refused: the conversation has ended';
    END IF;
    IF OLD.status = 'created' AND NEW.status = 'bound'
       AND OLD.vapi_call_id IS NULL AND NEW.vapi_call_id IS NOT NULL
       AND OLD.bind_nonce_hash IS NOT NULL AND NEW.bind_nonce_hash IS NULL
       AND OLD.bind_expires_at > pg_catalog.clock_timestamp()
       AND (pg_catalog.to_jsonb(NEW) - ARRAY['status', 'vapi_call_id', 'bind_nonce_hash']::pg_catalog.text[])
         = (pg_catalog.to_jsonb(OLD) - ARRAY['status', 'vapi_call_id', 'bind_nonce_hash']::pg_catalog.text[]) THEN
      NEW.bound_at := pg_catalog.clock_timestamp();
      RETURN NEW;
    END IF;
    IF OLD.status IN ('bound', 'active') AND NEW.status = 'active'
       AND OLD.bound_at > pg_catalog.clock_timestamp() - {MAX_CALL}
       AND (pg_catalog.to_jsonb(NEW) - 'status') = (pg_catalog.to_jsonb(OLD) - 'status') THEN
      NEW.live_until := LEAST(pg_catalog.clock_timestamp() + {LEASE}, OLD.bound_at + {MAX_CALL});
      RETURN NEW;
    END IF;
    RAISE EXCEPTION USING ERRCODE = '55000', CONSTRAINT = 'calls_bind_once',
      MESSAGE = 'call refused: a call is bound once, and only to one provider call';
  END IF;
  -- 2. Identity, generation and the provider binding never change otherwise."""


def _functions() -> dict[str, str]:
    """The four functions of this revision. A created call is current without a provider check: it has no Vapi ID, so no
    webhook can reach it."""
    functions = _functions_0007()
    functions["calls_admit"] = _edited(functions["calls_admit"], ("NEW.vapi_call_id := NULL;", ADMIT_DERIVES))
    functions["calls_guard"] = _edited(
        functions["calls_guard"],
        ("-- 2. Identity, generation and the provider binding never change in B4.", GUARD_BINDS),
        ("-- 3. In B4 the only transition is open -> ended or failed, changing nothing else.",
         "-- 3. The only other transition is open -> ended or failed, changing nothing else."),
        ("  NEW.ended_at := pg_catalog.now();", "  NEW.ended_at := pg_catalog.now();\n  NEW.bind_nonce_hash := NULL;"))
    for name in ("turns_admit", "webhook_events_admit"):
        functions[name] = _edited(
            functions[name],
            ("  v_status pg_catalog.text;\n", "  v_status pg_catalog.text;\n  v_live_until pg_catalog.timestamptz;\n"),
            ("SELECT k.status INTO v_status", "SELECT k.status, k.live_until INTO v_status, v_live_until"),
            ("IF NOT COALESCE(v_status IN ('created', 'bound', 'active'), false) THEN",
             "IF NOT COALESCE(v_status = 'created' OR (v_status = 'active' AND v_live_until > pg_catalog.clock_timestamp()),"
             " false) THEN"))
    return functions


# --- Helpers --------------------------------------------------------------------------------------

def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().exec_driver_sql(sql)


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise CallBindMigrationError(f"forced failure at {step} (test hook)")


def _check_catalog(target: str, message: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise CallBindMigrationError(f"{message}: " + ", ".join(found))


def _refuse_calls(condition: str, message: str) -> None:
    """Counted as the owner with forced row security lifted. The ALTER holds an ACCESS EXCLUSIVE lock to the end, so no call
    can be added or bound after the count."""
    with as_owner(op.get_bind()):
        _exec(f"ALTER TABLE {S}.calls NO FORCE ROW LEVEL SECURITY")
        present = _scalar(f"SELECT count(*) FROM {S}.calls WHERE {condition}")
        _exec(f"ALTER TABLE {S}.calls FORCE ROW LEVEL SECURITY")
    if present:
        raise CallBindMigrationError(message)


# --- Upgrade and downgrade ------------------------------------------------------------------------

def upgrade() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise CallBindMigrationError(f"Revision {down_revision} must be the current revision.")
    _check_catalog(down_revision, f"The catalog is not that of {down_revision}; stop and review it before migrating")
    _refuse_calls("vapi_call_id IS NOT NULL OR status IN ('bound', 'active')",
                  "A call is already bound, which no runtime path could do; stop and review it.")
    with as_owner(op.get_bind()):
        _exec(f"ALTER TABLE {S}.calls " + ", ".join(f"ADD COLUMN {column}" for column in COLUMNS)
              + f", ADD CONSTRAINT calls_binding_shape {BINDING_SHAPE}")
        _maybe_fail("columns")
        for source in _functions().values():
            _exec(source)
        _maybe_fail("functions")
        _exec(f"GRANT INSERT (bind_nonce_hash), UPDATE (vapi_call_id, bind_nonce_hash) ON {S}.calls TO {APP_ROLE}")
        _exec(f"ALTER POLICY calls_resolver_read ON {S}.calls TO {RESOLVER_ROLE} USING ({RESOLVER})")
        _maybe_fail("policy")
    _check_catalog(revision, "Catalog check failed")


def downgrade() -> None:
    _refuse_calls("bound_at IS NOT NULL", "A call has been bound; its binding would be lost. Fix forward instead.")
    with as_owner(op.get_bind()):
        _exec(f"ALTER POLICY calls_resolver_read ON {S}.calls TO {RESOLVER_ROLE} USING ({RESOLVER_0012})")
        _exec(f"REVOKE INSERT (bind_nonce_hash), UPDATE (vapi_call_id, bind_nonce_hash) ON {S}.calls FROM {APP_ROLE}")
        for source in _functions_0007().values():
            _exec(source)
        _maybe_fail("downgrade_functions")
        _exec(f"ALTER TABLE {S}.calls DROP CONSTRAINT calls_binding_shape, "
              + ", ".join(f"DROP COLUMN {column.split()[0]}" for column in COLUMNS))
        _maybe_fail("downgrade_columns")
    _check_catalog(down_revision, "Catalog check failed")
