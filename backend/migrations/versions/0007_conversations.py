"""Durable conversations, calls, turns and webhook_events with forced RLS (M2 B4).

Specification: ``docs/architecture/03-data-model.md`` (field dictionary, "Vehicle context rules"),
``04-identity-tenancy-rls.md`` (tenant policy shape, "Function privileges"), ``06-vapi-ingress.md`` (dedupe and the
release rule), ``12-m2-roadmap.md`` (B4 row and its B3b carry-forwards), ADR-0001, ADR-0003 and the B4 design note.

B4 is non-serving: nothing at runtime writes these tables until B5 wires the store (``backend/conversation_store``).

**Invariants enforced in the database, for every DML path and every role subject to RLS:**

- A conversation is created only from a visible snapshot whose vehicle is not archived and is still at the snapshot's
  version (``conversations_admit``), for the verified principal in ``app.user_id`` (never a supplied ``user_id``), and
  creating one ends the user's other open conversations and their calls in the same transaction (a per-user advisory
  lock serializes creates; the partial unique index ``conversations_one_open_per_user`` is the structural backstop).
- ``conversations_guard``: an ended conversation is terminal; identity and the snapshot are immutable; every update
  needs the conversation's owner, except the archive cascade: a non-owner may only end it, with ``vehicle_archived``,
  when its vehicle was archived by the same transaction. ``vehicles_guard`` (replaced here) stamps
  ``vehicles.archived_xact := pg_current_xact_id()`` on archive and clears it on restore; the guard admits the
  non-owner end only when that stamp equals the current top-level transaction ID (a SAVEPOINT archive matches; a
  rolled-back one rolls its stamp back). Never inferred from trigger depth, which a caller can raise with a trigger on
  its own temporary table. Ending clears the derived state and bumps
  ``state_version``.
- Ending a conversation ends its open calls (``conversations_end_calls``); archiving a vehicle ends the open
  conversations on its snapshots (``vehicles_end_conversations``), both in the same transaction.
- A call is created only on an open, owned conversation of a current, non-archived vehicle and supersedes the open call
  (``calls_admit``); ``calls_guard`` keeps ended calls terminal and allows only the owner's end, or a non-owner end
  with ``conversation_ended`` when the call's conversation was ended by the same transaction
  (``conversations.ended_xact``, stamped only by ``conversations_guard``).
- Every refusal whose condition can involve a NULL is written fail closed (``IF NOT COALESCE(<allow>, false)``), and
  every row lookup a later check depends on refuses when nothing is found (class sweep r3).
- A turn or a webhook event is admitted only while its call is the conversation's open call, the conversation is
  open and owned, and the vehicle is not archived and still at the snapshot's version, checked under row locks taken in
  the global order vehicle → conversation → call (``turns_admit``, ``webhook_events_admit``).
- Every admit and cascade trigger refuses unless the transaction is READ COMMITTED (the invariants rely on per-statement
  snapshots and on re-checking locked rows).

Refusals use SQLSTATE 23503 (not visible), 42501 (principal, owner) or 55000 (state), never 23514, so the archive route
cannot mistake a cascade refusal for a vehicle attribute error. Each carries a constraint name.

Downgrade refuses (fails closed) while any of the four tables has rows, counted as ``carvis_owner`` with forced RLS
lifted inside the transaction, as in 0005. Test hook: forced failures are honored only when ``CARVIS_ENV`` is
``local``.

Revision ID: 0007_conversations
Revises: 0006_garage_api
Create Date: 2026-12-10
"""

from __future__ import annotations

import os

from alembic import op
from sqlalchemy import text

from db.roles import APP_ROLE, ISSUER_ROLES, METADATA_SCHEMA, SCHEMA, WORKER_ROLE, as_owner

revision = "0007_conversations"
down_revision = "0006_garage_api"
branch_labels = None
depends_on = None

S = SCHEMA
TABLES = ("conversations", "calls", "turns", "webhook_events")
ROUTINES = ("conversations_admit()", "conversations_guard()", "conversations_end_calls()", "calls_admit()",
            "calls_guard()", "turns_admit()", "webhook_events_admit()", "vehicles_end_conversations()")
FAIL_STEPS = ("tables", "triggers", "policies", "downgrade_drop")
WORKSPACES = "nullif(pg_catalog.current_setting('app.workspace_ids', true), '')::pg_catalog.uuid[]"
USER = "nullif(pg_catalog.current_setting('app.user_id', true), '')::pg_catalog.uuid"
TENANT = f"workspace_id = ANY({WORKSPACES})"
OPEN_CALL = "('created', 'bound', 'active')"
# Explicit character lists, no bracket ranges (POSIX ranges can be collation dependent).
CODE_CHARACTERS = "abcdefghijklmnopqrstuvwxyz0123456789_"
REASON_CHARACTERS = "abcdefghijklmnopqrstuvwxyz_"
DERIVED = ("work_component", "work_operation", "work_spec_type", "pending_question", "grounded_turn_id",
           "visual_hypothesis")
CONVERSATION_INSERT_COLUMNS = ("vehicle_snapshot_id",)
CONVERSATION_UPDATE_COLUMNS = ("ended_at", "end_reason", "last_activity_at", *DERIVED)
CALL_INSERT_COLUMNS = ("conversation_id",)
CALL_UPDATE_COLUMNS = ("status", "ended_at", "end_reason")
TURN_INSERT_COLUMNS = ("call_id", "tool_call_id", "question_text", "answer_text", "outcome", "refusal_reason",
                       "latency_ms")
EVENT_INSERT_COLUMNS = ("call_id", "event_key", "response")


class ConversationsMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().execute(text(sql))


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise ConversationsMigrationError(f"forced failure at {step} (test hook)")


def _issuer_roles() -> list[str]:
    return [r[0] for r in op.get_bind().execute(
        text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]


def _revoke_public_and_issuers(statement: str) -> None:
    """``statement`` contains ``{grantee}``; applied to PUBLIC and each existing issuer role."""
    for grantee in ("PUBLIC", *_issuer_roles()):
        _exec(statement.format(grantee=grantee))


# --- Preflight ----------------------------------------------------------------------------------

def _preflight() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise ConversationsMigrationError("Revision 0006_garage_api must be the current revision.")
    # Catalog joins, not to_regclass/to_regprocedure: those need USAGE on the schema, which the migration login lacks.
    for name in TABLES:
        if _scalar("SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n "
                   "ON n.oid = c.relnamespace WHERE n.nspname = :s AND c.relname = :n", s=S, n=name):
            raise ConversationsMigrationError(f"{S}.{name} already exists; refusing to adopt it.")
        if _scalar("SELECT count(*) FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n "
                   "ON n.oid = t.typnamespace WHERE n.nspname = :s AND t.typname = :n", s=S, n=name):
            raise ConversationsMigrationError(f"A type named {S}.{name} already exists; refusing to adopt it.")
    if _scalar("SELECT count(*) FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
               "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = :s "
               "AND c.relname = 'vehicles' AND a.attname = 'archived_xact' AND NOT a.attisdropped", s=S):
        raise ConversationsMigrationError(f"{S}.vehicles.archived_xact already exists; refusing to adopt it.")
    for routine in ROUTINES:
        if _scalar("SELECT count(*) FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n "
                   "ON n.oid = p.pronamespace WHERE n.nspname = :s AND p.proname = :n",
                   s=S, n=routine.split("(")[0]):
            raise ConversationsMigrationError(f"{S}.{routine} already exists; refusing to adopt it.")


# --- Tables ---------------------------------------------------------------------------------------

def _code_column(table: str, name: str) -> str:
    return (f"{name} text NULL CONSTRAINT {table}_{name}_value "
            f"CHECK ({name} ~ '^[{CODE_CHARACTERS}]{{1,64}}$')")


def _derived_cleared() -> str:
    return " AND ".join(f"{name} IS NULL" for name in DERIVED)


def _no_control(column: str) -> str:
    return f"char_length({column}) BETWEEN 1 AND 128 AND {column} !~ '[[:cntrl:]]'"


TABLE_DDL = [
    # The archive stamp (additive, nullable): the top-level transaction that archived the vehicle, written only by
    # vehicles_guard (no role is granted the column), cleared on restore. NULL for archives before 0007.
    f"ALTER TABLE {S}.vehicles ADD COLUMN archived_xact pg_catalog.xid8 NULL",
    f"""CREATE TABLE {S}.conversations (
        id uuid PRIMARY KEY DEFAULT {S}.uuid_v7(),
        workspace_id uuid NOT NULL REFERENCES {S}.workspaces (id) ON DELETE RESTRICT,
        user_id uuid NOT NULL REFERENCES {S}.users (id) ON DELETE RESTRICT,
        vehicle_snapshot_id uuid NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        last_activity_at timestamptz NOT NULL DEFAULT now(),
        ended_at timestamptz NULL,
        -- The end stamp: the top-level transaction that ended the conversation, written only by conversations_guard.
        ended_xact pg_catalog.xid8 NULL,
        end_reason text NULL CONSTRAINT conversations_end_reason_value
            CHECK (end_reason IN ('superseded', 'vehicle_archived', 'user')),
        {_code_column("conversations", "work_component")},
        {_code_column("conversations", "work_operation")},
        {_code_column("conversations", "work_spec_type")},
        pending_question text NULL CONSTRAINT conversations_pending_question_value
            CHECK (char_length(pending_question) BETWEEN 1 AND 2000),
        grounded_turn_id uuid NULL,
        visual_hypothesis jsonb NULL CONSTRAINT conversations_visual_hypothesis_value
            CHECK (jsonb_typeof(visual_hypothesis) = 'object' AND octet_length(visual_hypothesis::text) <= 4096),
        state_version integer NOT NULL DEFAULT 0 CONSTRAINT conversations_state_version_value
            CHECK (state_version >= 0),
        CONSTRAINT conversations_ended_has_reason CHECK ((ended_at IS NULL) = (end_reason IS NULL)),
        CONSTRAINT conversations_ended_has_no_state CHECK (ended_at IS NULL OR ({_derived_cleared()})),
        CONSTRAINT conversations_snapshot_fk FOREIGN KEY (workspace_id, vehicle_snapshot_id)
            REFERENCES {S}.vehicle_snapshots (workspace_id, id) ON DELETE RESTRICT,
        CONSTRAINT conversations_workspace_id_id_key UNIQUE (workspace_id, id),
        CONSTRAINT conversations_workspace_id_id_snapshot_key UNIQUE (workspace_id, id, vehicle_snapshot_id))""",
    f"CREATE UNIQUE INDEX conversations_one_open_per_user ON {S}.conversations (user_id) WHERE ended_at IS NULL",
    f"CREATE INDEX conversations_workspace_activity_idx ON {S}.conversations (workspace_id, last_activity_at DESC)",
    f"CREATE INDEX conversations_workspace_user_activity_idx ON {S}.conversations "
    "(workspace_id, user_id, last_activity_at DESC)",
    f"CREATE INDEX conversations_open_snapshot_idx ON {S}.conversations (workspace_id, vehicle_snapshot_id) "
    "WHERE ended_at IS NULL",
    f"""CREATE TABLE {S}.calls (
        id uuid PRIMARY KEY DEFAULT {S}.uuid_v7(),
        workspace_id uuid NOT NULL,
        conversation_id uuid NOT NULL,
        generation integer NOT NULL CONSTRAINT calls_generation_value CHECK (generation >= 1),
        status text NOT NULL CONSTRAINT calls_status_value
            CHECK (status IN ('created', 'bound', 'active', 'ended', 'failed')),
        vapi_call_id text NULL CONSTRAINT calls_vapi_call_id_value CHECK (char_length(vapi_call_id) BETWEEN 1 AND 128),
        created_at timestamptz NOT NULL DEFAULT now(),
        ended_at timestamptz NULL,
        end_reason text NULL CONSTRAINT calls_end_reason_value
            CHECK (end_reason IN ('superseded', 'conversation_ended', 'app', 'provider')),
        CONSTRAINT calls_ended_state CHECK ((status IN ('ended', 'failed')) = (ended_at IS NOT NULL)),
        CONSTRAINT calls_ended_has_reason CHECK ((ended_at IS NULL) = (end_reason IS NULL)),
        CONSTRAINT calls_conversation_fk FOREIGN KEY (workspace_id, conversation_id)
            REFERENCES {S}.conversations (workspace_id, id) ON DELETE RESTRICT,
        CONSTRAINT calls_vapi_call_id_key UNIQUE (vapi_call_id),
        CONSTRAINT calls_conversation_id_generation_key UNIQUE (conversation_id, generation),
        CONSTRAINT calls_workspace_id_id_key UNIQUE (workspace_id, id),
        CONSTRAINT calls_workspace_id_conversation_id_id_key UNIQUE (workspace_id, conversation_id, id))""",
    f"CREATE UNIQUE INDEX calls_one_open_per_conversation ON {S}.calls (conversation_id) "
    f"WHERE status IN {OPEN_CALL}",
    f"""CREATE TABLE {S}.turns (
        id uuid PRIMARY KEY DEFAULT {S}.uuid_v7(),
        workspace_id uuid NOT NULL,
        conversation_id uuid NOT NULL,
        vehicle_snapshot_id uuid NOT NULL,
        call_id uuid NOT NULL,
        seq integer NOT NULL CONSTRAINT turns_seq_value CHECK (seq >= 1),
        tool_call_id text NOT NULL CONSTRAINT turns_tool_call_id_value CHECK ({_no_control("tool_call_id")}),
        question_text text NULL CONSTRAINT turns_question_text_value
            CHECK (char_length(question_text) BETWEEN 1 AND 2000),
        answer_text text NULL CONSTRAINT turns_answer_text_value CHECK (char_length(answer_text) BETWEEN 1 AND 8000),
        outcome text NOT NULL CONSTRAINT turns_outcome_value
            CHECK (outcome IN ('answered', 'refused', 'clarification', 'error')),
        refusal_reason text NULL CONSTRAINT turns_refusal_reason_value
            CHECK (refusal_reason ~ '^[{REASON_CHARACTERS}]{{1,64}}$'),
        latency_ms integer NULL CONSTRAINT turns_latency_ms_value CHECK (latency_ms >= 0),
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT turns_answered_has_no_refusal CHECK (outcome <> 'answered' OR refusal_reason IS NULL),
        CONSTRAINT turns_conversation_snapshot_fk FOREIGN KEY (workspace_id, conversation_id, vehicle_snapshot_id)
            REFERENCES {S}.conversations (workspace_id, id, vehicle_snapshot_id) ON DELETE RESTRICT,
        CONSTRAINT turns_call_fk FOREIGN KEY (workspace_id, conversation_id, call_id)
            REFERENCES {S}.calls (workspace_id, conversation_id, id) ON DELETE RESTRICT,
        CONSTRAINT turns_call_id_seq_key UNIQUE (call_id, seq),
        CONSTRAINT turns_call_id_tool_call_id_key UNIQUE (call_id, tool_call_id),
        CONSTRAINT turns_workspace_id_conversation_id_id_key UNIQUE (workspace_id, conversation_id, id))""",
    f"CREATE INDEX turns_workspace_conversation_idx ON {S}.turns (workspace_id, conversation_id, created_at)",
    # The grounded answer belongs to the same conversation and workspace. MATCH SIMPLE on purpose: NULL means "no
    # grounded answer"; when it is set the other two columns are NOT NULL, so the whole key is checked.
    f"""ALTER TABLE {S}.conversations ADD CONSTRAINT conversations_grounded_turn_fk
        FOREIGN KEY (workspace_id, id, grounded_turn_id)
        REFERENCES {S}.turns (workspace_id, conversation_id, id) ON DELETE RESTRICT""",
    f"""CREATE TABLE {S}.webhook_events (
        id uuid PRIMARY KEY DEFAULT {S}.uuid_v7(),
        workspace_id uuid NOT NULL,
        call_id uuid NOT NULL,
        event_key text NOT NULL CONSTRAINT webhook_events_event_key_value CHECK ({_no_control("event_key")}),
        response jsonb NOT NULL CONSTRAINT webhook_events_response_value
            CHECK (jsonb_typeof(response) = 'object' AND octet_length(response::text) <= 65536),
        received_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT webhook_events_call_fk FOREIGN KEY (workspace_id, call_id)
            REFERENCES {S}.calls (workspace_id, id) ON DELETE RESTRICT,
        CONSTRAINT webhook_events_call_id_event_key_key UNIQUE (call_id, event_key))""",
    f"CREATE INDEX webhook_events_workspace_received_idx ON {S}.webhook_events (workspace_id, received_at)",
]

# --- Trigger functions ----------------------------------------------------------------------------

HEADER = "RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$"


def _read_committed(name: str) -> str:
    return f"""
  IF NOT COALESCE(pg_catalog.current_setting('transaction_isolation') = 'read committed', false) THEN
    RAISE EXCEPTION USING ERRCODE = '55000', CONSTRAINT = '{name}_read_committed',
      MESSAGE = '{name} refused: READ COMMITTED isolation is required';
  END IF;"""


def _principal(name: str) -> str:
    return f"""
  v_user := {USER};
  IF v_user IS NULL THEN
    RAISE EXCEPTION USING ERRCODE = '42501', CONSTRAINT = '{name}_principal',
      MESSAGE = '{name} refused: no verified principal';
  END IF;"""


def _refuse(code: str, name: str, message: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', CONSTRAINT = '{name}', MESSAGE = '{message}';"


CONVERSATIONS_ADMIT = f"""
CREATE FUNCTION {S}.conversations_admit() {HEADER}
DECLARE
  v_user pg_catalog.uuid;
  v_snapshot record;
  v_vehicle record;
BEGIN
  {_read_committed("conversations")}
  {_principal("conversations")}
  -- One create at a time per user, so the other open conversations below are all seen (READ COMMITTED).
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('carvis.conversation:' || v_user::pg_catalog.text, 0));
  -- The snapshot as the invoking role (RLS applies): another workspace's snapshot is refused like a missing one,
  -- before any foreign-key check (which would bypass RLS).
  SELECT s.id, s.workspace_id, s.vehicle_id, s.vehicle_version INTO v_snapshot
    FROM {S}.vehicle_snapshots AS s WHERE s.id = NEW.vehicle_snapshot_id;
  IF NOT FOUND THEN
    {_refuse("23503", "conversations_snapshot_visible", "conversation refused: snapshot not found")}
  END IF;
  SELECT v.archived_at, v.version INTO v_vehicle FROM {S}.vehicles AS v
    WHERE v.id = v_snapshot.vehicle_id AND v.workspace_id = v_snapshot.workspace_id FOR SHARE;
  IF NOT FOUND THEN
    {_refuse("23503", "conversations_snapshot_visible", "conversation refused: snapshot not found")}
  END IF;
  IF v_vehicle.archived_at IS NOT NULL THEN
    {_refuse("55000", "conversations_vehicle_not_archived", "conversation refused: vehicle is archived")}
  END IF;
  IF NOT COALESCE(v_vehicle.version = v_snapshot.vehicle_version, false) THEN
    {_refuse("55000", "conversations_snapshot_current", "conversation refused: snapshot is not current")}
  END IF;
  -- N3: the user's other open conversations (every workspace in the context) end in this transaction; their calls
  -- end through conversations_end_calls.
  UPDATE {S}.conversations AS c SET ended_at = pg_catalog.now(), end_reason = 'superseded'
    WHERE c.user_id = v_user AND c.ended_at IS NULL;
  NEW.id := {S}.uuid_v7();
  NEW.workspace_id := v_snapshot.workspace_id;
  NEW.user_id := v_user;
  NEW.vehicle_snapshot_id := v_snapshot.id;
  NEW.created_at := pg_catalog.now();
  NEW.last_activity_at := pg_catalog.now();
  NEW.ended_at := NULL;
  NEW.ended_xact := NULL;
  NEW.end_reason := NULL;
  {" ".join(f"NEW.{name} := NULL;" for name in DERIVED)}
  NEW.state_version := 0;
  RETURN NEW;
END
$fn$"""

CONVERSATIONS_GUARD = f"""
CREATE FUNCTION {S}.conversations_guard() {HEADER}
DECLARE
  v_user pg_catalog.uuid := {USER};
  v_archived pg_catalog.timestamptz;
  v_archived_xact pg_catalog.xid8;
BEGIN
  -- 1. An ended conversation is terminal for every role (nothing reopens it).
  IF OLD.ended_at IS NOT NULL THEN
    {_refuse("55000", "conversations_ended_is_terminal", "conversation refused: an ended conversation is terminal")}
  END IF;
  -- 2. Identity and the snapshot binding never change.
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id
     OR NEW.user_id IS DISTINCT FROM OLD.user_id OR NEW.vehicle_snapshot_id IS DISTINCT FROM OLD.vehicle_snapshot_id
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    {_refuse("55000", "conversations_identity_immutable", "conversation refused: identity columns are immutable")}
  END IF;
  -- 3. The end transition: nothing else may change; the owner may end for any reason (a switch ends only the
  --    caller's own conversations). A non-owner end is admitted only as the archive cascade: reason vehicle_archived
  --    and the conversation's vehicle archived *by this transaction* (vehicles.archived_xact, stamped by vehicles_guard,
  --    equals pg_current_xact_id(); an archive done out of band, which ended nothing, never lets a member end a
  --    co-member's conversation, and a missing or NULL stamp refuses). The vehicle is read
  --    without a lock: on the cascade path this transaction already holds it, and any other caller is refused at once
  --    rather than waiting on the vehicle while holding the conversation (lock order: vehicle, then conversation).
  --    Trigger depth is no authority: a caller can raise it with a trigger on its own temporary table. The clearing
  --    below is the guard's own work and is never checked against the owner.
  IF NEW.ended_at IS NOT NULL THEN
    IF (pg_catalog.to_jsonb(NEW) - ARRAY['ended_at', 'end_reason', 'ended_xact']::pg_catalog.text[])
       IS DISTINCT FROM (pg_catalog.to_jsonb(OLD) - ARRAY['ended_at', 'end_reason', 'ended_xact']::pg_catalog.text[])
    THEN
      {_refuse("55000", "conversations_end_only", "conversation refused: ending changes nothing else")}
    END IF;
    IF NOT COALESCE(OLD.user_id = v_user, false) THEN
      IF NEW.end_reason IS DISTINCT FROM 'vehicle_archived' THEN
        {_refuse("42501", "conversations_owner_only", "conversation refused: only its owner may change it")}
      END IF;
      SELECT v.archived_at, v.archived_xact INTO v_archived, v_archived_xact FROM {S}.vehicle_snapshots AS s
        JOIN {S}.vehicles AS v ON v.id = s.vehicle_id AND v.workspace_id = s.workspace_id
        WHERE s.id = OLD.vehicle_snapshot_id AND s.workspace_id = OLD.workspace_id;
      IF NOT COALESCE(v_archived IS NOT NULL AND v_archived_xact = pg_catalog.pg_current_xact_id(), false) THEN
        {_refuse("42501", "conversations_owner_only", "conversation refused: only its owner may change it")}
      END IF;
    END IF;
    NEW.ended_at := pg_catalog.now();
    NEW.ended_xact := pg_catalog.pg_current_xact_id();
    {" ".join(f"NEW.{name} := NULL;" for name in DERIVED)}
    NEW.state_version := OLD.state_version + 1;
    RETURN NEW;
  END IF;
  -- 4. Any other update (derived state, activity): the owner only. The end stamp is never taken from the caller.
  IF NOT COALESCE(OLD.user_id = v_user, false) THEN
    {_refuse("42501", "conversations_owner_only", "conversation refused: only its owner may change it")}
  END IF;
  IF NEW.end_reason IS DISTINCT FROM OLD.end_reason THEN
    {_refuse("55000", "conversations_end_only", "conversation refused: an end reason needs an end")}
  END IF;
  NEW.ended_xact := OLD.ended_xact;
  IF {" OR ".join(f"NEW.{name} IS DISTINCT FROM OLD.{name}" for name in DERIVED)} THEN
    NEW.state_version := OLD.state_version + 1;
  ELSE
    NEW.state_version := OLD.state_version;
  END IF;
  RETURN NEW;
END
$fn$"""

CONVERSATIONS_END_CALLS = f"""
CREATE FUNCTION {S}.conversations_end_calls() {HEADER}
BEGIN
  {_read_committed("conversations")}
  UPDATE {S}.calls AS k SET status = 'ended', ended_at = pg_catalog.now(), end_reason = 'conversation_ended'
    WHERE k.conversation_id = NEW.id AND k.workspace_id = NEW.workspace_id AND k.status IN {OPEN_CALL};
  RETURN NULL;
END
$fn$"""

CALLS_ADMIT = f"""
CREATE FUNCTION {S}.calls_admit() {HEADER}
DECLARE
  v_user pg_catalog.uuid;
  v_conversation record;
  v_snapshot record;
  v_vehicle record;
  v_ended pg_catalog.timestamptz;
BEGIN
  {_read_committed("calls")}
  {_principal("calls")}
  -- Another user's conversation is refused exactly like an invisible one.
  SELECT c.id, c.workspace_id, c.user_id, c.vehicle_snapshot_id INTO v_conversation
    FROM {S}.conversations AS c WHERE c.id = NEW.conversation_id;
  IF NOT FOUND OR NOT COALESCE(v_conversation.user_id = v_user, false) THEN
    {_refuse("23503", "calls_conversation_visible", "call refused: conversation not found")}
  END IF;
  SELECT s.vehicle_id, s.vehicle_version INTO v_snapshot FROM {S}.vehicle_snapshots AS s
    WHERE s.id = v_conversation.vehicle_snapshot_id AND s.workspace_id = v_conversation.workspace_id;
  -- Lock order: vehicle, then conversation (section 4 of the design).
  SELECT v.archived_at, v.version INTO v_vehicle FROM {S}.vehicles AS v
    WHERE v.id = v_snapshot.vehicle_id AND v.workspace_id = v_conversation.workspace_id FOR SHARE;
  IF NOT FOUND THEN
    {_refuse("23503", "calls_conversation_visible", "call refused: conversation not found")}
  END IF;
  SELECT c.ended_at INTO v_ended FROM {S}.conversations AS c WHERE c.id = v_conversation.id FOR NO KEY UPDATE;
  IF NOT FOUND OR v_ended IS NOT NULL THEN
    {_refuse("55000", "calls_conversation_open", "call refused: the conversation has ended")}
  END IF;
  IF v_vehicle.archived_at IS NOT NULL THEN
    {_refuse("55000", "calls_vehicle_not_archived", "call refused: vehicle is archived")}
  END IF;
  IF NOT COALESCE(v_vehicle.version = v_snapshot.vehicle_version, false) THEN
    {_refuse("55000", "calls_snapshot_current", "call refused: snapshot is not current")}
  END IF;
  -- A new call supersedes the open one in the same transaction; generations are never reused.
  UPDATE {S}.calls AS k SET status = 'ended', ended_at = pg_catalog.now(), end_reason = 'superseded'
    WHERE k.conversation_id = v_conversation.id AND k.status IN {OPEN_CALL};
  NEW.generation := COALESCE((SELECT pg_catalog.max(k.generation) FROM {S}.calls AS k
                              WHERE k.conversation_id = v_conversation.id), 0) + 1;
  NEW.id := {S}.uuid_v7();
  NEW.workspace_id := v_conversation.workspace_id;
  NEW.conversation_id := v_conversation.id;
  NEW.status := 'created';
  NEW.vapi_call_id := NULL;
  NEW.created_at := pg_catalog.now();
  NEW.ended_at := NULL;
  NEW.end_reason := NULL;
  RETURN NEW;
END
$fn$"""

CALLS_GUARD = f"""
CREATE FUNCTION {S}.calls_guard() {HEADER}
DECLARE
  v_user pg_catalog.uuid := {USER};
  v_owner pg_catalog.uuid;
  v_conversation_ended pg_catalog.timestamptz;
  v_conversation_ended_xact pg_catalog.xid8;
BEGIN
  -- 1. Ended and failed calls are terminal.
  IF OLD.status IN ('ended', 'failed') THEN
    {_refuse("55000", "calls_ended_is_terminal", "call refused: an ended call is terminal")}
  END IF;
  -- 2. Identity, generation and the provider binding never change in B4.
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id
     OR NEW.conversation_id IS DISTINCT FROM OLD.conversation_id OR NEW.generation IS DISTINCT FROM OLD.generation
     OR NEW.vapi_call_id IS DISTINCT FROM OLD.vapi_call_id OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    {_refuse("55000", "calls_identity_immutable", "call refused: identity columns are immutable")}
  END IF;
  -- 3. In B4 the only transition is open -> ended or failed, changing nothing else.
  IF NOT COALESCE(NEW.status IN ('ended', 'failed'), false)
     OR (pg_catalog.to_jsonb(NEW) - ARRAY['status', 'ended_at', 'end_reason']::pg_catalog.text[])
        IS DISTINCT FROM (pg_catalog.to_jsonb(OLD) - ARRAY['status', 'ended_at', 'end_reason']::pg_catalog.text[]) THEN
    {_refuse("55000", "calls_end_only", "call refused: only ending a call is allowed")}
  END IF;
  -- 4. The owner rule on every update. A non-owner end is admitted only as the conversation-end cascade: status
  --    ended, reason conversation_ended, and the call's conversation ended *by this transaction* (conversations.ended_xact,
  --    stamped by conversations_guard, equals pg_current_xact_id(); a call left open on a conversation ended elsewhere
  --    is never ended by a member, and a NULL stamp or owner refuses). No lock is
  --    needed: on the cascade path this transaction holds the conversation, and any other caller is refused at once.
  --    Trigger depth is no authority.
  SELECT c.user_id, c.ended_at, c.ended_xact INTO v_owner, v_conversation_ended, v_conversation_ended_xact
    FROM {S}.conversations AS c
    WHERE c.id = OLD.conversation_id AND c.workspace_id = OLD.workspace_id;
  IF NOT COALESCE(v_owner = v_user
                  OR (NEW.status = 'ended' AND NEW.end_reason = 'conversation_ended' AND v_conversation_ended IS NOT NULL
                      AND v_conversation_ended_xact = pg_catalog.pg_current_xact_id()), false) THEN
    {_refuse("42501", "calls_owner_only", "call refused: only its owner may change it")}
  END IF;
  NEW.ended_at := pg_catalog.now();
  RETURN NEW;
END
$fn$"""


def _release_admit(table: str, noun: str) -> str:
    """``turns_admit`` and ``webhook_events_admit``: the release rule, under locks in the global order."""
    derive = (f"""
  NEW.id := {S}.uuid_v7();
  NEW.workspace_id := v_call.workspace_id;
  NEW.conversation_id := v_call.conversation_id;
  NEW.vehicle_snapshot_id := v_conversation.vehicle_snapshot_id;
  NEW.seq := COALESCE((SELECT pg_catalog.max(t.seq) FROM {S}.turns AS t WHERE t.call_id = v_call.id), 0) + 1;
  NEW.created_at := pg_catalog.now();""" if table == "turns" else f"""
  NEW.id := {S}.uuid_v7();
  NEW.workspace_id := v_call.workspace_id;
  NEW.received_at := pg_catalog.now();""")
    return f"""
CREATE FUNCTION {S}.{table}_admit() {HEADER}
DECLARE
  v_user pg_catalog.uuid;
  v_call record;
  v_conversation record;
  v_snapshot record;
  v_vehicle record;
  v_ended pg_catalog.timestamptz;
  v_status pg_catalog.text;
BEGIN
  {_read_committed(table)}
  {_principal(table)}
  SELECT k.id, k.workspace_id, k.conversation_id INTO v_call FROM {S}.calls AS k WHERE k.id = NEW.call_id;
  IF NOT FOUND THEN
    {_refuse("23503", f"{table}_call_visible", f"{noun} refused: call not found")}
  END IF;
  SELECT c.user_id, c.vehicle_snapshot_id INTO v_conversation FROM {S}.conversations AS c
    WHERE c.id = v_call.conversation_id AND c.workspace_id = v_call.workspace_id;
  IF NOT FOUND OR NOT COALESCE(v_conversation.user_id = v_user, false) THEN
    {_refuse("23503", f"{table}_call_visible", f"{noun} refused: call not found")}
  END IF;
  SELECT s.vehicle_id, s.vehicle_version INTO v_snapshot FROM {S}.vehicle_snapshots AS s
    WHERE s.id = v_conversation.vehicle_snapshot_id AND s.workspace_id = v_call.workspace_id;
  -- Global lock order: vehicle (serializes with archive and edits), conversation (keeps the order with a switch, so
  -- the release's later update of the conversation cannot deadlock), call (serializes with ending the call and the
  -- sequence number; the foreign key's KEY SHARE alone would not).
  SELECT v.archived_at, v.version INTO v_vehicle FROM {S}.vehicles AS v
    WHERE v.id = v_snapshot.vehicle_id AND v.workspace_id = v_call.workspace_id FOR SHARE;
  IF NOT FOUND THEN
    {_refuse("23503", f"{table}_call_visible", f"{noun} refused: call not found")}
  END IF;
  SELECT c.ended_at INTO v_ended FROM {S}.conversations AS c WHERE c.id = v_call.conversation_id FOR NO KEY UPDATE;
  IF NOT FOUND THEN
    v_ended := pg_catalog.now();  -- a conversation that cannot be locked is treated as ended (fail closed)
  END IF;
  SELECT k.status INTO v_status FROM {S}.calls AS k WHERE k.id = v_call.id FOR NO KEY UPDATE;
  IF v_ended IS NOT NULL THEN
    {_refuse("55000", f"{table}_conversation_open", f"{noun} refused: the conversation has ended")}
  END IF;
  IF NOT COALESCE(v_status IN {OPEN_CALL}, false) THEN
    {_refuse("55000", f"{table}_call_current", f"{noun} refused: the call is not current")}
  END IF;
  IF v_vehicle.archived_at IS NOT NULL THEN
    {_refuse("55000", f"{table}_vehicle_not_archived", f"{noun} refused: vehicle is archived")}
  END IF;
  IF NOT COALESCE(v_vehicle.version = v_snapshot.vehicle_version, false) THEN
    {_refuse("55000", f"{table}_snapshot_current", f"{noun} refused: snapshot is not current")}
  END IF;
  {derive}
  RETURN NEW;
END
$fn$"""


TURNS_ADMIT = _release_admit("turns", "turn")
WEBHOOK_EVENTS_ADMIT = _release_admit("webhook_events", "event")

VEHICLES_END_CONVERSATIONS = f"""
CREATE FUNCTION {S}.vehicles_end_conversations() {HEADER}
BEGIN
  {_read_committed("vehicles")}
  -- (a) Archiving ends the vehicle's open conversations (every member's visible to the archiving caller) and, through
  -- conversations_end_calls, their calls, in the archive transaction.
  UPDATE {S}.conversations AS c SET ended_at = pg_catalog.now(), end_reason = 'vehicle_archived'
    WHERE c.ended_at IS NULL AND c.workspace_id = NEW.workspace_id
      AND c.vehicle_snapshot_id IN (SELECT s.id FROM {S}.vehicle_snapshots AS s
                                    WHERE s.workspace_id = NEW.workspace_id AND s.vehicle_id = NEW.id);
  RETURN NULL;
END
$fn$"""

# vehicles_guard (0006) with the archive stamp: set to the current top-level transaction on archive, cleared on restore,
# and otherwise kept from OLD, so the caller's value is never taken (no role is granted the column either). The restore
# comparison ignores the stamp like version and updated_at. Downgrade puts the 0006 body back.
VEHICLES_GUARD = f"""
CREATE OR REPLACE FUNCTION {S}.vehicles_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  IF OLD.archived_at IS NOT NULL THEN
    -- The only update an archived vehicle accepts is the restore: archived_at cleared, nothing else changed.
    IF NEW.archived_at IS NULL
       AND (pg_catalog.to_jsonb(NEW) - ARRAY['archived_at', 'archived_xact', 'version', 'updated_at']::pg_catalog.text[])
         = (pg_catalog.to_jsonb(OLD) - ARRAY['archived_at', 'archived_xact', 'version', 'updated_at']::pg_catalog.text[])
    THEN
      NEW.version := OLD.version + 1;
      NEW.updated_at := pg_catalog.now();
      NEW.archived_xact := NULL;
      RETURN NEW;
    END IF;
    RAISE EXCEPTION USING ERRCODE = '55000', CONSTRAINT = 'vehicles_archived_is_terminal',
      MESSAGE = 'vehicle refused: an archived vehicle can only be restored';
  END IF;
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id
     OR NEW.source IS DISTINCT FROM OLD.source OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'vehicles_identity_immutable',
      MESSAGE = 'vehicle refused: identity columns are immutable';
  END IF;
  -- Every update, archiving included, is exactly one new version; the caller's values are ignored.
  NEW.version := OLD.version + 1;
  NEW.updated_at := pg_catalog.now();
  NEW.archived_xact := OLD.archived_xact;
  IF NEW.archived_at IS NOT NULL THEN
    NEW.archived_at := pg_catalog.now();
    NEW.archived_xact := pg_catalog.pg_current_xact_id();
  END IF;
  RETURN NEW;
END
$fn$"""


def _previous_vehicles_guard() -> str:
    """The 0006 body of vehicles_guard, read from that revision so the downgrade restores it exactly."""
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("garage_api_0006", Path(__file__).with_name("0006_garage_api.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.RESTORABLE_GUARD


TRIGGERS = [
    VEHICLES_GUARD,
    CONVERSATIONS_ADMIT,
    f"CREATE TRIGGER conversations_admit BEFORE INSERT ON {S}.conversations "
    f"FOR EACH ROW EXECUTE FUNCTION {S}.conversations_admit()",
    CONVERSATIONS_GUARD,
    f"CREATE TRIGGER conversations_guard BEFORE UPDATE ON {S}.conversations "
    f"FOR EACH ROW EXECUTE FUNCTION {S}.conversations_guard()",
    CONVERSATIONS_END_CALLS,
    f"CREATE TRIGGER conversations_end_calls AFTER UPDATE OF ended_at ON {S}.conversations FOR EACH ROW "
    f"WHEN (OLD.ended_at IS NULL AND NEW.ended_at IS NOT NULL) EXECUTE FUNCTION {S}.conversations_end_calls()",
    CALLS_ADMIT,
    f"CREATE TRIGGER calls_admit BEFORE INSERT ON {S}.calls FOR EACH ROW EXECUTE FUNCTION {S}.calls_admit()",
    CALLS_GUARD,
    f"CREATE TRIGGER calls_guard BEFORE UPDATE ON {S}.calls FOR EACH ROW EXECUTE FUNCTION {S}.calls_guard()",
    TURNS_ADMIT,
    f"CREATE TRIGGER turns_admit BEFORE INSERT ON {S}.turns FOR EACH ROW EXECUTE FUNCTION {S}.turns_admit()",
    WEBHOOK_EVENTS_ADMIT,
    f"CREATE TRIGGER webhook_events_admit BEFORE INSERT ON {S}.webhook_events "
    f"FOR EACH ROW EXECUTE FUNCTION {S}.webhook_events_admit()",
    VEHICLES_END_CONVERSATIONS,
    f"CREATE TRIGGER vehicles_end_conversations AFTER UPDATE OF archived_at ON {S}.vehicles FOR EACH ROW "
    f"WHEN (OLD.archived_at IS NULL AND NEW.archived_at IS NOT NULL) "
    f"EXECUTE FUNCTION {S}.vehicles_end_conversations()",
]


def _policies(table: str, update: bool) -> list[str]:
    statements = [
        f"CREATE POLICY {table}_tenant_read ON {S}.{table} FOR SELECT TO {APP_ROLE}, {WORKER_ROLE} USING ({TENANT})",
        f"CREATE POLICY {table}_tenant_insert ON {S}.{table} FOR INSERT TO {APP_ROLE} WITH CHECK ({TENANT})",
    ]
    if update:
        statements.append(f"CREATE POLICY {table}_tenant_update ON {S}.{table} FOR UPDATE TO {APP_ROLE} "
                          f"USING ({TENANT}) WITH CHECK ({TENANT})")
    return statements


POLICIES = [*_policies("conversations", True), *_policies("calls", True), *_policies("turns", False),
            *_policies("webhook_events", False)]

GRANTS = [
    *(f"GRANT SELECT ON {S}.{t} TO {APP_ROLE}, {WORKER_ROLE}" for t in TABLES),
    f"GRANT INSERT ({', '.join(CONVERSATION_INSERT_COLUMNS)}) ON {S}.conversations TO {APP_ROLE}",
    f"GRANT UPDATE ({', '.join(CONVERSATION_UPDATE_COLUMNS)}) ON {S}.conversations TO {APP_ROLE}",
    f"GRANT INSERT ({', '.join(CALL_INSERT_COLUMNS)}) ON {S}.calls TO {APP_ROLE}",
    f"GRANT UPDATE ({', '.join(CALL_UPDATE_COLUMNS)}) ON {S}.calls TO {APP_ROLE}",
    f"GRANT INSERT ({', '.join(TURN_INSERT_COLUMNS)}) ON {S}.turns TO {APP_ROLE}",
    f"GRANT INSERT ({', '.join(EVENT_INSERT_COLUMNS)}) ON {S}.webhook_events TO {APP_ROLE}",
]


def upgrade() -> None:
    _preflight()
    with as_owner(op.get_bind()):
        for statement in TABLE_DDL:
            _exec(statement)
        _maybe_fail("tables")
        for statement in TRIGGERS:
            _exec(statement)
        for routine in ROUTINES:
            _revoke_public_and_issuers(f"REVOKE ALL ON FUNCTION {S}.{routine} FROM {{grantee}}")
        _maybe_fail("triggers")
        for table in TABLES:
            _exec(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
            _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
            _revoke_public_and_issuers(f"REVOKE ALL ON TABLE {S}.{table} FROM {{grantee}}")
            # A table's row type has a NULL ACL, which grants PUBLIC USAGE.
            _revoke_public_and_issuers(f"REVOKE ALL ON TYPE {S}.{table} FROM {{grantee}}")
        for statement in POLICIES + GRANTS:
            _exec(statement)
        _maybe_fail("policies")
    _postconditions()


def _postconditions() -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"))
    if found:
        raise ConversationsMigrationError("Catalog check failed: " + ", ".join(found))


def _rows_present() -> list[str]:
    """Tables with rows, counted as carvis_owner with forced RLS lifted for this transaction only."""
    present = []
    with as_owner(op.get_bind()):
        for table in TABLES:
            _exec(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
            if _scalar(f"SELECT count(*) FROM {S}.{table}"):
                present.append(table)
            _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
    return present


def downgrade() -> None:
    present = _rows_present()
    if present:
        raise ConversationsMigrationError("Conversation tables contain rows (" + ", ".join(present) + "); refusing "
                                          "to drop them (doc 08: no data-destroying DDL without a preflight and a "
                                          "verified backup).")
    with as_owner(op.get_bind()):
        _exec(f"DROP TRIGGER vehicles_end_conversations ON {S}.vehicles")
        _exec(f"DROP FUNCTION {S}.vehicles_end_conversations()")
        _maybe_fail("downgrade_drop")
        _exec(f"ALTER TABLE {S}.conversations DROP CONSTRAINT conversations_grounded_turn_fk")
        for table in reversed(TABLES):
            _exec(f"DROP TABLE {S}.{table}")
        for routine in ROUTINES:
            if routine != "vehicles_end_conversations()":
                _exec(f"DROP FUNCTION {S}.{routine}")
        # The 0006 guard first (it does not reference the stamp), then the stamp column (derived data only).
        _exec(_previous_vehicles_guard())
        _exec(f"ALTER TABLE {S}.vehicles DROP COLUMN archived_xact")
    _postconditions()
