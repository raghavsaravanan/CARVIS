"""Voice sessions, delivery and warning state on turns, and the routing audit (ADR-0013 M3, M8 and §4; roadmap 15 VC-4a).

Specification: ADR-0013 (§3 "Contextual memory", §4 "Interrupted safety warnings (owner amendment, 2026-12-20)", M8),
``docs/architecture/03-data-model.md`` ("Voice sessions and delivery"), ADR-0009 (turn text 90 days) and doc 04.

1. **turns.** Additive columns, all NULL or false on every existing row:

   - ``resolved_question``: the standalone question the Brain answered (M3). Text under the 90-day rule: the purge clears
     it with the other two texts. Nothing writes it yet (VC-4b's resolver will).
   - ``delivery`` (``complete`` or ``interrupted``) with ``delivery_segment`` of ``delivery_segments`` (1-based): how far
     the readout got, reported by the app. ``turns_delivery_shape`` keeps them together.
   - ``warning``: ``generated``, ``partial``, ``played`` or ``acknowledged`` (the owner's four states), and
     ``warning_noticed``: the reviewed unheard-warning notice was heard in full for the current interruption (only while
     ``partial``, or ``generated`` on a session that is over). The trigger ``turns_warning_guard`` (``BEFORE UPDATE OF
     warning``) admits only NULL → generated, generated → partial, played or acknowledged, partial → played or
     acknowledged and played → acknowledged; acknowledged is final. Only the API's explicit tap writes acknowledged.
     The API checks the same before it writes (409); the trigger is the floor under every role.

   ``carvis_app`` may update only those five delivery columns, only on turns of its own conversations
   (``turns_owner_delivery``). It still cannot change a turn's text, outcome or evidence.
2. **voice_sessions.** One row per voice session, keyed by its call generation (``id`` is the call's ID, and the foreign
   key to ``calls (workspace_id, conversation_id, id)`` cascades, so the account purge, which deletes the user's calls,
   deletes the sessions too). Keys and times only, no text. Owner-only row-level security: ``carvis_app`` reads, adds,
   touches (``last_activity_at``) and deletes only its own rows, and adds one only for its own call that no provider was
   offered. ``carvis_maintenance`` deletes a row 23 hours after its last activity, so the hourly purge removes it within
   24 hours. The API deletes it when the session ends and when the user starts another one. Never exported.
3. **audit_events.** A third action, ``voice_routing`` (M8), with enumeration-only columns: the session (``target_id``,
   a call of the current user, proved by ``audit_events_admit``), ``turn_id`` (a turn of that call), ``intent``,
   ``route``, ``model``, ``model_version``, ``schema_result``, ``grounding_result``, ``guard_result``, ``fallback``,
   ``inherited_slots``, ``confidence_bucket``, ``phrase``, ``outcome`` and ``elapsed_ms``. Every code column must be a
   lower-case identifier (``audit_events_voice_codes``), so no text fits; the other actions leave them NULL. Still
   append-only for every role, and still unreadable by every runtime role. ``carvis_app`` may add ``voice_routing``
   rows (``audit_events_voice_insert``).
4. **purge_expired()** also clears ``resolved_question`` with the turn's text and deletes voice sessions 23 hours after
   their last activity; one audit event holds the sum, as before.

The upgrade refuses unless the catalog is exactly 0023's. The downgrade refuses while a ``voice_routing`` event exists (it
is kept for its year) or a turn holds a resolved question, a delivery or a warning state; voice sessions are dropped.
Test hook: forced failures are honored only when ``CARVIS_ENV`` is ``local``.

Revision ID: 0024_voice_sessions
Revises: 0023_fixture_jobs
Create Date: 2026-12-20
"""

from __future__ import annotations

import importlib.util
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from alembic import op
from sqlalchemy import text

from db.roles import APP_ROLE, ISSUER_ROLES, MAINTENANCE_ROLE, METADATA_SCHEMA, SCHEMA, as_owner, as_role

revision = "0024_voice_sessions"
down_revision = "0023_fixture_jobs"
branch_labels = None
depends_on = None

S = SCHEMA
FAIL_STEPS = ("turns", "sessions", "audit", "temporary_grant", "function", "downgrade_function", "downgrade_tables")
ME = "nullif(pg_catalog.current_setting('app.user_id', true), '')::pg_catalog.uuid"
WORKSPACES = "nullif(pg_catalog.current_setting('app.workspace_ids', true), '')::pg_catalog.uuid[]"
TEXT_DUE = "created_at < pg_catalog.now() - interval '2112 hours'"
SESSION_DUE = "last_activity_at < pg_catalog.now() - interval '23 hours'"
CODE = "'^[a-z0-9_]{1,64}$'"

# --- 1. turns ------------------------------------------------------------------------------------------------------

TURN_COLUMNS = ("resolved_question", "delivery", "delivery_segment", "delivery_segments", "warning", "warning_noticed")
DELIVERY_COLUMNS = ("delivery", "delivery_segment", "delivery_segments", "warning", "warning_noticed")
ADD_TURN_COLUMNS = f"""ALTER TABLE {S}.turns
    ADD COLUMN resolved_question text NULL CONSTRAINT turns_resolved_question_value
        CHECK (char_length(resolved_question) BETWEEN 1 AND 2000 AND resolved_question ~ '[^[:space:]]'),
    ADD COLUMN delivery text NULL CONSTRAINT turns_delivery_value CHECK (delivery IN ('complete', 'interrupted')),
    ADD COLUMN delivery_segment integer NULL,
    ADD COLUMN delivery_segments integer NULL,
    ADD COLUMN warning text NULL CONSTRAINT turns_warning_value
        CHECK (warning IN ('generated', 'partial', 'played', 'acknowledged')),
    ADD COLUMN warning_noticed boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT turns_delivery_shape CHECK (CASE delivery
        WHEN 'complete' THEN delivery_segments BETWEEN 1 AND 1000 AND delivery_segment = delivery_segments
        WHEN 'interrupted' THEN delivery_segments BETWEEN 1 AND 1000 AND delivery_segment BETWEEN 1 AND delivery_segments
        ELSE delivery_segment IS NULL AND delivery_segments IS NULL END),
    ADD CONSTRAINT turns_warning_noticed CHECK (NOT warning_noticed OR warning IN ('generated', 'partial'))"""
OWN_TURN = (f"workspace_id = ANY ({WORKSPACES}) AND EXISTS (SELECT 1 FROM {S}.conversations AS parent "
            f"WHERE parent.id = turns.conversation_id AND parent.workspace_id = turns.workspace_id AND parent.user_id = {ME})")
GUARD_NAME = "turns_warning_guard"
GUARD = f"""CREATE FUNCTION {S}.{GUARD_NAME}() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  IF NEW.warning IS NOT DISTINCT FROM OLD.warning
     OR (OLD.warning IS NULL AND NEW.warning = 'generated')
     OR (OLD.warning = 'generated' AND NEW.warning IN ('partial', 'played', 'acknowledged'))
     OR (OLD.warning = 'partial' AND NEW.warning IN ('played', 'acknowledged'))
     OR (OLD.warning = 'played' AND NEW.warning = 'acknowledged') THEN
    RETURN NEW;
  END IF;
  RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'turns_warning_transition',
    MESSAGE = 'this warning state cannot follow the current one';
END
$fn$"""
GUARD_TRIGGER = (f"CREATE TRIGGER {GUARD_NAME} BEFORE UPDATE OF warning ON {S}.turns FOR EACH ROW "
                 f"EXECUTE FUNCTION {S}.{GUARD_NAME}()")
# 0013's purge policy, and this revision's: the resolved question is turn text too.
PURGE_CLEAR_0013 = (f"CREATE POLICY turns_purge_clear ON {S}.turns FOR UPDATE TO {MAINTENANCE_ROLE} "
                    f"USING ({TEXT_DUE} AND (question_text IS NOT NULL OR answer_text IS NOT NULL)) "
                    "WITH CHECK (question_text IS NULL AND answer_text IS NULL)")
PURGE_CLEAR = (f"CREATE POLICY turns_purge_clear ON {S}.turns FOR UPDATE TO {MAINTENANCE_ROLE} "
               f"USING ({TEXT_DUE} AND (question_text IS NOT NULL OR answer_text IS NOT NULL "
               "OR resolved_question IS NOT NULL)) "
               "WITH CHECK (question_text IS NULL AND answer_text IS NULL AND resolved_question IS NULL)")

# --- 2. voice_sessions ---------------------------------------------------------------------------------------------

SESSIONS = f"""CREATE TABLE {S}.voice_sessions (
    id uuid PRIMARY KEY,
    workspace_id uuid NOT NULL,
    user_id uuid NOT NULL,
    conversation_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    last_activity_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
    CONSTRAINT voice_sessions_call FOREIGN KEY (workspace_id, conversation_id, id)
        REFERENCES {S}.calls (workspace_id, conversation_id, id) ON DELETE CASCADE)"""
OWN_SESSION = f"workspace_id = ANY ({WORKSPACES}) AND user_id = {ME}"
# The caller's own call, which no provider was offered (a voice session's generation, as api_v1.voice_sessions).
OWN_CALL = (f"EXISTS (SELECT 1 FROM {S}.calls AS k JOIN {S}.conversations AS c ON c.id = k.conversation_id "
            "AND c.workspace_id = k.workspace_id WHERE k.id = voice_sessions.id "
            "AND k.workspace_id = voice_sessions.workspace_id AND k.conversation_id = voice_sessions.conversation_id "
            "AND c.user_id = voice_sessions.user_id AND k.vapi_call_id IS NULL AND k.bind_nonce_hash IS NULL)")
SESSION_POLICIES = {
    "voice_sessions_owner_read": f"FOR SELECT TO {APP_ROLE} USING ({OWN_SESSION})",
    "voice_sessions_owner_insert": f"FOR INSERT TO {APP_ROLE} WITH CHECK ({OWN_SESSION} AND {OWN_CALL})",
    "voice_sessions_owner_touch": f"FOR UPDATE TO {APP_ROLE} USING ({OWN_SESSION}) WITH CHECK ({OWN_SESSION})",
    "voice_sessions_owner_delete": f"FOR DELETE TO {APP_ROLE} USING ({OWN_SESSION})",
    "voice_sessions_purge_read": f"FOR SELECT TO {MAINTENANCE_ROLE} USING ({SESSION_DUE})",
    "voice_sessions_purge_delete": f"FOR DELETE TO {MAINTENANCE_ROLE} USING ({SESSION_DUE})",
}
SESSION_GRANTS = {APP_ROLE: "SELECT, INSERT (id, workspace_id, user_id, conversation_id), UPDATE (last_activity_at), DELETE",
                  MAINTENANCE_ROLE: "SELECT (id, last_activity_at), DELETE"}
SESSION_INDEXES = {"voice_sessions_purge_idx": "voice_sessions (last_activity_at)",
                   "voice_sessions_user_idx": "voice_sessions (user_id)",
                   # Session start lists the caller's unresolved warnings: few rows, so a partial index.
                   "turns_warning_unresolved_idx": "turns (call_id) WHERE warning IN ('generated', 'partial')"}

# --- 3. audit_events -----------------------------------------------------------------------------------------------

CODES = ("intent", "route", "model", "model_version", "schema_result", "grounding_result", "guard_result",
         "confidence_bucket", "phrase", "outcome")
VOICE_COLUMNS = ("turn_id", *CODES[:7], "fallback", "inherited_slots", *CODES[7:], "elapsed_ms")
ADD_AUDIT_COLUMNS = f"""ALTER TABLE {S}.audit_events
    DROP CONSTRAINT audit_events_action,
    DROP CONSTRAINT audit_events_shape,
    ADD COLUMN turn_id uuid NULL,
    ADD COLUMN intent text NULL,
    ADD COLUMN route text NULL,
    ADD COLUMN model text NULL,
    ADD COLUMN model_version text NULL,
    ADD COLUMN schema_result text NULL,
    ADD COLUMN grounding_result text NULL,
    ADD COLUMN guard_result text NULL,
    ADD COLUMN fallback boolean NULL,
    ADD COLUMN inherited_slots text[] NULL,
    ADD COLUMN confidence_bucket text NULL,
    ADD COLUMN phrase text NULL,
    ADD COLUMN outcome text NULL,
    ADD COLUMN elapsed_ms integer NULL,
    ADD CONSTRAINT audit_events_action
        CHECK (action IN ('call_bind_conflict', 'retention_purge', 'voice_routing')),
    ADD CONSTRAINT audit_events_voice_codes CHECK ({' AND '.join(f'{c} ~ {CODE}' for c in CODES)}
        AND pg_catalog.cardinality(inherited_slots) <= 16 AND pg_catalog.array_position(inherited_slots, NULL) IS NULL
        AND pg_catalog.array_to_string(inherited_slots, ',') ~ '^([a-z_]{{1,32}}(,[a-z_]{{1,32}})*)?$'),
    ADD CONSTRAINT audit_events_shape CHECK (CASE action
        WHEN 'call_bind_conflict' THEN workspace_id IS NOT NULL AND actor_user_id IS NOT NULL AND target_id IS NOT NULL
            AND row_count IS NULL AND pg_catalog.num_nonnulls({', '.join(VOICE_COLUMNS)}) = 0
        WHEN 'retention_purge' THEN row_count IS NOT NULL AND row_count >= 0 AND workspace_id IS NULL
            AND actor_user_id IS NULL AND target_id IS NULL AND request_id IS NULL
            AND pg_catalog.num_nonnulls({', '.join(VOICE_COLUMNS)}) = 0
        WHEN 'voice_routing' THEN workspace_id IS NOT NULL AND actor_user_id IS NOT NULL AND target_id IS NOT NULL
            AND row_count IS NULL AND pg_catalog.num_nonnulls({', '.join(c for c in VOICE_COLUMNS if c not in (
                'turn_id', 'phrase'))}) = {len(VOICE_COLUMNS) - 2} AND elapsed_ms >= 0
        ELSE false END)"""
AUDIT_GRANT = f"INSERT ({', '.join(VOICE_COLUMNS)})"
# 0013's admit trigger, extended: a voice routing event names a call of the current user, as a conflict does, and its turn
# (if any) is on that call. Runs as the caller, so row-level security hides every other user's call and turn.
AUDIT_ADMIT = f"""CREATE OR REPLACE FUNCTION {S}.audit_events_admit() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  NEW.id := {S}.uuid_v7();
  NEW.created_at := pg_catalog.now();
  NEW.actor_user_id := NULL;
  IF NEW.action IN ('call_bind_conflict', 'voice_routing') THEN
    NEW.actor_user_id := nullif(pg_catalog.current_setting('app.user_id', true), '')::pg_catalog.uuid;
    IF NOT EXISTS (
        SELECT 1 FROM {S}.calls AS k
        JOIN {S}.conversations AS c ON c.id = k.conversation_id AND c.workspace_id = k.workspace_id
        WHERE k.id = NEW.target_id AND k.workspace_id = NEW.workspace_id AND c.user_id = NEW.actor_user_id) THEN
      RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'audit_events_own_call',
        MESSAGE = 'the event must name a call of the current user';
    END IF;
    IF NEW.turn_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM {S}.turns AS t WHERE t.id = NEW.turn_id AND t.call_id = NEW.target_id
        AND t.workspace_id = NEW.workspace_id) THEN
      RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'audit_events_own_turn',
        MESSAGE = 'the event must name a turn of its call';
    END IF;
  END IF;
  RETURN NEW;
END
$fn$"""
VOICE_INSERT = (f"CREATE POLICY audit_events_voice_insert ON {S}.audit_events FOR INSERT TO {APP_ROLE} "
                f"WITH CHECK (action = 'voice_routing' AND workspace_id = ANY ({WORKSPACES}))")


class VoiceSessionsMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _module(name: str):
    spec = importlib.util.spec_from_file_location(f"migration_{name}", Path(__file__).with_name(f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _purge(with_voice: bool) -> str:
    """0017's purge, or this revision's: the resolved question cleared with the turn's text, and expired sessions deleted."""
    previous = _module("0017_feedback_comment")
    if not with_voice:
        return previous.PURGE_EXPIRED
    return f"""CREATE OR REPLACE FUNCTION {S}.purge_expired() RETURNS integer
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE v_cleared integer := 0; v_rows integer;
BEGIN
  {previous._clear("turns", "question_text = NULL, answer_text = NULL, resolved_question = NULL")}
  {previous._clear("feedback", "comment = NULL")}
  {previous._delete("webhook_events", "id", previous.EVENT_DUE)}
  {previous._delete("idempotency_keys", "ctid", previous.KEY_DUE)}
  {previous._delete("voice_sessions", "id", SESSION_DUE)}
  INSERT INTO {S}.audit_events (action, row_count) VALUES ('retention_purge', v_cleared);
  RETURN v_cleared;
END
$fn$"""


def _admit_0013() -> str:
    return _module("0013_retention").AUDIT_ADMIT.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


def _me() -> str:
    """The current role as a quoted name (as 0017: ``GRANT ... TO CURRENT_USER`` crashes Supabase's ``supautils``)."""
    return op.get_bind().execute(text("SELECT pg_catalog.quote_ident(current_user)")).scalar_one()


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().exec_driver_sql(sql)


def _close(what: str) -> None:
    """No PUBLIC and no issuer role on a new object: ``FUNCTION f()``, ``TABLE t`` or ``TYPE t``."""
    issuers = [row[0] for row in op.get_bind().execute(
        text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]
    for grantee in ("PUBLIC", *issuers):
        _exec(f"REVOKE ALL ON {what} FROM {grantee}")


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise VoiceSessionsMigrationError(f"forced failure at {step} (test hook)")


def _check_catalog(target: str, message: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise VoiceSessionsMigrationError(f"{message}: " + ", ".join(found))


@contextmanager
def _as_maintenance() -> Iterator[None]:
    """Run as ``carvis_maintenance`` with CREATE on the schema, both for this transaction only (doc 04; as 0017)."""
    with as_owner(op.get_bind()):
        _exec(f"GRANT CREATE ON SCHEMA {S} TO {MAINTENANCE_ROLE}")
    superuser = _scalar("SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = current_user")
    if not superuser:
        _exec(f"GRANT {MAINTENANCE_ROLE} TO {_me()} WITH INHERIT FALSE, SET TRUE")
    with as_role(op.get_bind(), MAINTENANCE_ROLE):
        yield
    _maybe_fail("temporary_grant")
    # Revoked only after success; on failure the transaction rollback removes both grants too.
    if not superuser:
        _exec(f"REVOKE {MAINTENANCE_ROLE} FROM {_me()} GRANTED BY {_me()}")
    with as_owner(op.get_bind()):
        _exec(f"REVOKE CREATE ON SCHEMA {S} FROM {MAINTENANCE_ROLE}")


# --- Upgrade --------------------------------------------------------------------------------------

def upgrade() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise VoiceSessionsMigrationError(f"Revision {down_revision} must be the current revision.")
    # Also refuses a voice_sessions table, a turn column, a policy or the guard of this revision that is already there.
    _check_catalog(down_revision, f"The catalog is not that of {down_revision}; stop and review it before migrating")
    with as_owner(op.get_bind()):
        _exec(ADD_TURN_COLUMNS)
        _exec(f"GRANT UPDATE ({', '.join(DELIVERY_COLUMNS)}) ON {S}.turns TO {APP_ROLE}")
        _exec(f"CREATE POLICY turns_owner_delivery ON {S}.turns FOR UPDATE TO {APP_ROLE} USING ({OWN_TURN}) "
              f"WITH CHECK ({OWN_TURN})")
        _exec(GUARD)
        _close(f"FUNCTION {S}.{GUARD_NAME}()")
        _exec(GUARD_TRIGGER)
        _exec(f"GRANT UPDATE (resolved_question) ON {S}.turns TO {MAINTENANCE_ROLE}")
        _exec(f"DROP POLICY turns_purge_clear ON {S}.turns")
        _exec(PURGE_CLEAR)
        _maybe_fail("turns")

        _exec(SESSIONS)
        for what in (f"TABLE {S}.voice_sessions", f"TYPE {S}.voice_sessions"):  # a row type's NULL ACL grants PUBLIC
            _close(what)
        _exec(f"ALTER TABLE {S}.voice_sessions ENABLE ROW LEVEL SECURITY")
        _exec(f"ALTER TABLE {S}.voice_sessions FORCE ROW LEVEL SECURITY")
        for role, privileges in SESSION_GRANTS.items():
            _exec(f"GRANT {privileges} ON {S}.voice_sessions TO {role}")
        for name, rule in SESSION_POLICIES.items():
            _exec(f"CREATE POLICY {name} ON {S}.voice_sessions {rule}")
        for name, target in SESSION_INDEXES.items():
            _exec(f"CREATE INDEX {name} ON {S}.{target}")
        _maybe_fail("sessions")

        _exec(ADD_AUDIT_COLUMNS)
        _exec(AUDIT_ADMIT)
        _exec(f"GRANT {AUDIT_GRANT} ON {S}.audit_events TO {APP_ROLE}")
        _exec(VOICE_INSERT)
        _maybe_fail("audit")
    with _as_maintenance():
        _exec(_purge(with_voice=True))  # keeps the owner and the ACL
    _maybe_fail("function")
    _check_catalog(revision, "Catalog check failed")


# --- Downgrade ------------------------------------------------------------------------------------

def _present() -> list[str]:
    """What a downgrade would lose, counted as the owner with forced row security lifted. The ALTER holds an ACCESS
    EXCLUSIVE lock to the end, so nothing can be added after the count."""
    counts = {"voice routing audit events": f"SELECT count(*) FROM {S}.audit_events WHERE action = 'voice_routing'",
              "turns with a resolved question, a delivery or a warning state":
                  f"SELECT count(*) FROM {S}.turns WHERE resolved_question IS NOT NULL OR delivery IS NOT NULL "
                  "OR warning IS NOT NULL"}
    with as_owner(op.get_bind()):
        for table in ("turns", "audit_events"):
            _exec(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
        present = [name for name, sql in counts.items() if _scalar(sql)]
        for table in ("turns", "audit_events"):
            _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
    return present


def downgrade() -> None:
    present = _present()
    if present:
        raise VoiceSessionsMigrationError("Rows exist (" + ", ".join(present) + "); an audit event is kept for its year "
                                          "and a turn's delivery would be lost. Fix forward instead.")
    with _as_maintenance():
        _exec(_purge(with_voice=False))
    _maybe_fail("downgrade_function")
    with as_owner(op.get_bind()):
        _exec(f"DROP POLICY audit_events_voice_insert ON {S}.audit_events")
        _exec(f"REVOKE {AUDIT_GRANT} ON {S}.audit_events FROM {APP_ROLE}")
        _exec(_admit_0013())
        _exec(f"ALTER TABLE {S}.audit_events DROP CONSTRAINT audit_events_shape, DROP CONSTRAINT audit_events_action, "
              "DROP CONSTRAINT audit_events_voice_codes, "
              + ", ".join(f"DROP COLUMN {column}" for column in VOICE_COLUMNS) + ", "
              "ADD CONSTRAINT audit_events_action CHECK (action IN ('call_bind_conflict', 'retention_purge')), "
              "ADD CONSTRAINT audit_events_shape CHECK (CASE action "
              "WHEN 'call_bind_conflict' THEN workspace_id IS NOT NULL AND actor_user_id IS NOT NULL "
              "AND target_id IS NOT NULL AND row_count IS NULL "
              "WHEN 'retention_purge' THEN row_count IS NOT NULL AND row_count >= 0 AND workspace_id IS NULL "
              "AND actor_user_id IS NULL AND target_id IS NULL AND request_id IS NULL ELSE false END)")
        _exec(f"DROP TABLE {S}.voice_sessions")
        _exec(f"DROP POLICY turns_purge_clear ON {S}.turns")
        _exec(PURGE_CLEAR_0013)
        _exec(f"REVOKE UPDATE (resolved_question) ON {S}.turns FROM {MAINTENANCE_ROLE}")
        _exec(f"DROP TRIGGER {GUARD_NAME} ON {S}.turns")
        _exec(f"DROP FUNCTION {S}.{GUARD_NAME}()")
        _exec(f"DROP POLICY turns_owner_delivery ON {S}.turns")
        _exec(f"REVOKE UPDATE ({', '.join(DELIVERY_COLUMNS)}) ON {S}.turns FROM {APP_ROLE}")
        _exec(f"ALTER TABLE {S}.turns DROP CONSTRAINT turns_warning_noticed, DROP CONSTRAINT turns_delivery_shape, "
              + ", ".join(f"DROP COLUMN {column}" for column in TURN_COLUMNS))
        _maybe_fail("downgrade_tables")
    _check_catalog(down_revision, "Catalog check failed")
