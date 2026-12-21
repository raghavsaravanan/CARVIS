# ci-shard: db-9
"""M2 B8c: what an account's deletion does to every column of schema ``carvis`` (B8 design, section 2; section 8, test 1).

``REGISTER`` names each column with its fate when an account is purged, and the reason:

- ``delete``: the row goes with the account (``carvis.purge_account``), as far as the reason says;
- ``empty``: the row stays and the value is set to NULL or overwritten;
- ``keep``: the value stays; the reason says why it no longer leads to the person.

A column that a later migration adds, and the register lacks, fails this test: whoever adds it decides its fate. Same
server requirements as ``test_b1_migrations.py``.
"""
from __future__ import annotations

from tests.test_b1_migrations import _sql, admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b8d_export import head  # noqa: F401

FATES = ("delete", "empty", "keep")


def table(fate: str, reason: str, *columns: str, **exceptions: tuple[str, str]) -> dict[str, tuple[str, str]]:
    out = {column: (fate, reason) for column in columns}
    out.update(exceptions)
    return out


OWN = "the user's own row, deleted by user_id"
UNDER = "inside the user's own conversation, deleted with it"
PERSONAL = "in the user's personal workspace: deleted; in a shop: the shop's, kept for the others who use it"
NO_PERSON = "holds no person: knowledge, sources and their decisions"
POINTER = "an ID that leads only to the emptied users row"

REGISTER: dict[str, dict[str, tuple[str, str]]] = {
    "users": table(
        "keep", "the row stays as a number without a person, so old IDs cannot be reused", "id", "status", "created_at",
        "updated_at", "delete_after",
        email=("empty", "set to NULL by the purge"), display_name=("empty", "set to NULL by the purge"),
        auth_issuer=("empty", "overwritten with 'deleted' 24 hours after the purge, when every old token has expired"),
        auth_subject=("empty", "overwritten with the row's own ID 24 hours after the purge")),
    "workspaces": table(
        "keep", "a personal workspace stays empty of content; a shop is not the user's", "id", "kind", "name",
        "personal_owner_user_id", "created_at", "synthetic", "demonstration"),
    "memberships": table(
        "keep", "points to the emptied row; inactive members are hidden from member lists", "workspace_id", "user_id",
        "role", "created_at"),
    "vehicles": table(
        "delete", PERSONAL, "id", "workspace_id", "vin", "year", "make", "model", "trim", "engine", "transmission",
        "drivetrain", "wheel_size", "market", "production_date", "production_plant", "not_applicable", "source",
        "archived_at", "version", "created_at", "updated_at", "archived_xact"),
    "vehicle_snapshots": table(
        "delete", PERSONAL + "; confirmed_by of a shop's snapshot points to the emptied row", "id", "workspace_id",
        "vehicle_id", "vehicle_version", "schema_version", "config", "config_hash", "source", "confirmed_by",
        "confirmed_at"),
    "conversations": table(
        "delete", OWN + ", in every workspace", "id", "workspace_id", "user_id", "vehicle_snapshot_id", "created_at",
        "last_activity_at", "ended_at", "ended_xact", "end_reason", "work_component", "work_operation", "work_spec_type",
        "pending_question", "grounded_turn_id", "visual_hypothesis", "state_version"),
    "calls": table(
        "delete", UNDER + ", after Vapi's record of it", "id", "workspace_id", "conversation_id", "generation", "status",
        "vapi_call_id", "created_at", "ended_at", "end_reason", "bind_nonce_hash", "bind_expires_at", "bound_at",
        "live_until"),
    "turns": table(
        "delete", UNDER, "id", "workspace_id", "conversation_id", "vehicle_snapshot_id", "call_id", "seq",
        "tool_call_id", "question_text", "answer_text", "outcome", "refusal_reason", "latency_ms", "created_at",
        "created_xact", "resolved_question", "delivery", "delivery_segment", "delivery_segments", "warning",
        "warning_noticed"),
    "voice_sessions": table(
        "delete", UNDER + " (with its call); also deleted at End and 23 hours after its last utterance (VC-4a)", "id",
        "workspace_id", "user_id", "conversation_id", "created_at", "last_activity_at"),
    "evidence_references": table(
        "delete", UNDER, "id", "workspace_id", "conversation_id", "turn_id", "ordinal", "evidence_id", "state_version",
        "digest", "created_at"),
    "webhook_events": table(
        "delete", UNDER + " (a technical copy of its calls)", "id", "workspace_id", "call_id", "event_key", "response",
        "received_at"),
    "feedback": table(
        "delete", OWN + " alone, so also in a workspace the user has left", "id", "workspace_id", "conversation_id",
        "turn_id", "user_id", "kind", "created_at", "comment"),
    "idempotency_keys": table(
        "delete", OWN + " alone (a 24-hour copy of answers)", "workspace_id", "user_id", "operation", "key",
        "fingerprint", "status_code", "response", "created_at"),
    "audit_events": table(
        "keep", "security log for a year, without content; " + POINTER + " or to nothing", "id", "created_at",
        "workspace_id", "actor_user_id", "action", "target_id", "request_id", "row_count",
        # VC-4a: a voice routing event's codes and keys (ADR-0013 M8), no text.
        "turn_id", "intent", "route", "model", "model_version", "schema_result", "grounding_result", "guard_result",
        "fallback", "inherited_slots", "confidence_bucket", "phrase", "outcome", "elapsed_ms"),
    "work_orders": table(
        "keep", "a shop's job, the shop's record (work orders exist only in shops); " + POINTER + " or holds no person",
        "id", "workspace_id", "vehicle_id", "vehicle_snapshot_id", "title", "reference", "status", "created_by",
        "created_at", "started_at", "completed_at", "completed_by", "version",
        completion_summary=("empty", "set to NULL by the purge when the user completed the job (free text)"),
        assignee_user_id=("empty", "set to NULL by the purge: the job returns to the shop's queue")),
    "observations": table(
        "keep", "a shop's job note; " + POINTER, "id", "workspace_id", "work_order_id", "author_user_id", "created_at",
        "acknowledged_by", "acknowledged_at",
        text=("empty", "set to NULL by the purge when the user wrote it (free text)")),
    "work_order_events": table(
        "keep", "the job's append-only history without free text; " + POINTER, "id", "workspace_id", "work_order_id",
        "kind", "actor_user_id", "at", "observation_id"),
    "invitations": table(
        "keep", "a shop's invitation, the shop's record; the token is never stored; " + POINTER + " or to nothing",
        "id", "workspace_id", "role", "token_hash", "created_by", "created_at", "expires_at", "revoked_at",
        "accepted_by", "accepted_at"),
    "vocabulary": table("keep", NO_PERSON, "kind", "key", "label", "created_at"),
    "brain_scopes": table("keep", NO_PERSON + "; a shop's scope is the shop's", "id", "kind", "workspace_id",
                          "synthetic", "created_at"),
    "brain_updates": table("keep", NO_PERSON + "; login is an operator's database login, not a user", "number",
                           "previous", "kind", "content", "head", "login", "created_at", "xact"),
    "brain_decisions": table("keep", NO_PERSON, "record_id", "version", "update_number", "decision", "reason", "digest",
                             "state"),
    "brain_ended_documents": table("keep", NO_PERSON, "document_id", "update_number"),
    "source_documents": table("keep", NO_PERSON, "id", "scope_id", "synthetic", "title", "publisher", "doc_type",
                              "provenance", "created_at"),
    "document_revisions": table("keep", NO_PERSON, "id", "document_id", "label", "sha256", "media_type", "page_count",
                                "created_at"),
    "source_fragments": table("keep", NO_PERSON, "id", "revision_id", "kind", "page", "section", "locator",
                              "original_text", "parser", "parser_version", "created_at"),
    "source_rights": table("keep", NO_PERSON, "document_id", "ordinal", "basis", "reference", "allow_store",
                           "allow_cloud_parse", "allow_external_model", "allow_excerpt", "created_at"),
    "evidence_records": table("keep", NO_PERSON, "id", "scope_id", "content", "synthetic", "digest", "kind",
                              "revision_id", "component", "operation", "property", "axle", "side", "level", "depth",
                              "make", "model", "year_from", "year_to", "procedure_key", "created_at"),
    "evidence_dependencies": table("keep", NO_PERSON, "record_id", "ordinal", "requires_id", "role"),
}

COLUMNS = """SELECT a.attrelid::pg_catalog.regclass::text, a.attname FROM pg_catalog.pg_attribute a
  JOIN pg_catalog.pg_class c ON c.oid = a.attrelid JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = 'carvis' AND c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped"""
PURGE_POLICIES = """SELECT c.relname FROM pg_catalog.pg_policy p JOIN pg_catalog.pg_class c ON c.oid = p.polrelid
  WHERE p.polname = c.relname || '_account_purge_delete'"""


def test_every_column_has_a_fate_and_a_reason(scratch, head):
    actual = {(t.removeprefix("carvis."), column) for t, column in _sql(scratch.db_admin, COLUMNS, fetch=True)}
    registered = {(t, column) for t, columns in REGISTER.items() for column in columns}
    assert sorted(actual - registered) == [], "a column without a fate: add it to REGISTER"
    assert sorted(registered - actual) == [], "a registered column that does not exist"
    for name, columns in REGISTER.items():
        for column, (fate, reason) in columns.items():
            assert fate in FATES and len(reason) > 10, (name, column)


def test_the_purge_deletes_exactly_from_the_tables_registered_as_deleted(scratch, head):
    deleted = {name for name, columns in REGISTER.items() if any(f == "delete" for f, _ in columns.values())}
    assert all(all(f == "delete" for f, _ in REGISTER[name].values()) for name in deleted)
    policies = {row[0] for row in _sql(scratch.db_admin, PURGE_POLICIES, fetch=True)}
    # voice_sessions goes with its call through the foreign key's ON DELETE CASCADE, so it has no purge policy (VC-4a).
    assert policies == deleted - {"voice_sessions"}
