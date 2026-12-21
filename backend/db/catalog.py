"""Catalog check for the CARVIS privilege and RLS model (M2 B2b-1; doc 04 "Validation" 1, 10, 13, 15).

:func:`violations` returns violation codes (empty when the catalog is sound). Migration
``0004_identity`` and ``0005_garage`` run it as a post-condition, the tests run it after upgrade and downgrade, and
later packages extend :data:`IDENTITY_TABLES`, :data:`TENANT_TABLES`, :data:`DEFINER_ALLOW_LIST` and
:data:`EXACT_TABLE_PRIVILEGES` when they add tables, definer functions or grants. It reads only catalogs, schema-qualified, and builds
routine signatures (argument types included) from catalog columns rather than ``regprocedure`` or
``oidvectortypes`` output, so the caller's ``search_path`` changes nothing.

Rules (both CARVIS schemas, ``carvis`` and ``carvis_migrations``), from 0003_runtime_roles on. At the two revisions before
it the only violation is a role that a later revision creates:

- every table in ``carvis`` with a ``workspace_id`` column, and every identity table, has row-level
  security enabled **and forced**;
- the CARVIS runtime and definer roles are NOLOGIN, have no elevated attribute (superuser, createdb,
  createrole, replication, BYPASSRLS) and are members of no role;
- they own no object of any class in any database (``pg_shdepend`` owner entries, which include the
  database and schemas), except that a definer owner owns its allow-listed routines and its own
  default ACLs in this database;
- they have no effective ``CREATE`` (PUBLIC and inherited grants included) on either CARVIS schema or
  the database, and hold no grant option on the database or anything in the CARVIS schemas;
- no ACL on a CARVIS schema, relation, column, routine or type grants anything to ``PUBLIC`` or an
  issuer role, and no routine or non-array type has a NULL ACL (NULL means defaults that include
  ``PUBLIC``);
- every ``SECURITY DEFINER`` routine is allow-listed with its exact ACL, has ``search_path`` pinned to exactly
  ``pg_catalog, pg_temp`` and an owner that is not a superuser and owns no relation;
- every allow-listed definer is still ``SECURITY DEFINER`` and owned by its definer owner, and exists
  whenever the identity tables do;
- each definer owner has at most one member: PostgreSQL 16's ADMIN-only grant (no SET, no INHERIT) to
  the migration login named by the caller;
- the listed roles hold exactly the listed privileges on the identity and tenant tables, without grant option,
  no more and no less; ``carvis.uuid_v7()`` has exactly its ACL for the revision present (``carvis_app`` may
  execute it once the garage tables exist, M2 B3a);
- the garage invariant triggers (M2 B3a) exist and are enabled whenever their tables do: the snapshot confirm
  trigger (``BEFORE INSERT`` row) and the snapshot immutability triggers (``BEFORE UPDATE`` and ``BEFORE DELETE``
  row, ``BEFORE TRUNCATE`` statement);
- while ``carvis.conversations`` exists (M2 B4, revision 0007 on), the conversation triggers match
  :data:`CONVERSATION_TRIGGERS` exactly (function, full ``tgtype``, ``UPDATE OF`` columns, the text of ``WHEN``,
  enabled), and the non-internal triggers on the conversation tables and on ``vehicles`` are exactly those plus
  ``vehicles_guard``. (The guards admit a non-owner end only when the cascade's precondition holds in the database,
  re-derived in the guard; they do not rely on trigger depth, which a caller can raise through a trigger on its own
  temporary table, so this rule guards drift rather than authority.) Earlier
  revisions (0005, 0006) have ``vehicles`` without these triggers, so the rule is conditional, like
  :data:`GARAGE_ROUTINE_ACLS`;
- each :data:`HISTORY_TRIGGERS` entry (M2 B6a, revision 0008 on) is checked only while its own table exists, exactly
  as above, and the non-internal triggers on that table are exactly its entries;
- the policies on ``idempotency_keys`` and ``feedback`` (the tables on which a runtime role may DELETE, M2 B6b) and on
  ``evidence_references`` (readable only with its turn, M2 B6a) are exactly :data:`EXACT_POLICIES`: name, command, permissiveness, roles and both expressions. Permissive policies are
  OR-ed, so one more policy could widen a DELETE without changing any other rule. A package that needs another policy
  adds it to the list in the same change;
- who may read a transcript (M2 B5a, decision N-8) is decided by the **revision**, read from the version table, never by
  what is present: at each revision of :data:`BEFORE_N8` the tenant-wide policies, the worker's table grants and the
  invoker cascade are required and ``carvis_cascade`` must not exist; at every other revision, known or not, the
  owner-only policies, the worker's column grants and the cascade role with its one definer function, its policies and
  its grants are required. So a restored old set is a violation, even when it is complete. Both sets are exact, with
  every policy on the tables concerned, because permissive policies are OR-ed. Without a recorded revision the old set
  applies only while no conversation table exists;
- while ``carvis.brain_scopes`` exists (M2 B7a-1, revision 0011 on), every :data:`BRAIN_TABLES` table exists with forced
  RLS (by name: most have no ``workspace_id``), exact privileges, policies and triggers; ``brain_scope_ids`` has its exact
  ACL; :data:`BRAIN_FUNCTIONS` are unchanged; :data:`BRAIN_CONSTRAINTS` (what keeps every real source out, and the two
  partitions apart) are there, validated and unchanged; and ``vehicles`` and ``workspaces`` carry their :data:`SYNTHETIC_TRIGGERS`. Without ``brain_scopes`` any of
  these tables, constraints and triggers is unexpected;
- while ``carvis_resolver`` or a ``carvis.resolve_call`` exists (M2 B5b, revision 0012 on), both do: the role with exactly
  its column grants and its two policies, the function as its one definer routine, executable only by ``carvis_app``;
- while ``carvis_maintenance``, ``carvis.purge_expired`` or ``carvis.audit_events`` exists (M2 B8a, revision 0013 on), all
  three do, with exact grants, policies, triggers and function ACL;
- while any of :data:`BINDING_COLUMNS` exists on ``calls`` (M2 B5c, revision 0014 on), all four do, with
  :data:`BINDING_CONSTRAINTS` validated and unchanged, ``carvis_app`` may supply the nonce's hash and bind, and the resolver
  sees a bound call only for an hour. Without them the resolver's policy and the grants are those before 0014;
- while ``carvis_loader`` or a ``carvis.shop_owner_presence`` exists (M2 B7b-1, revision 0015 on), both do: the role with
  exactly its grants and :data:`LOADER_POLICIES`, owning nothing; and the two deferred :data:`OWNER_TRIGGERS` with their
  function unchanged, which keep an owner in every shop. From then on the policies on ``workspaces`` and ``memberships``
  are exact too. Without them both triggers are unexpected;
- while one of :data:`db.roles.DECISION_ROLES`, of :data:`DECISION_TABLES` or ``carvis.brain_update_plan`` exists (M2 B7a-2,
  revision 0016 on), all of them do: the two deciding roles with exactly their grants, the three functions of
  ``carvis_keeper`` unchanged, and the tables with the columns and constraints of :data:`DECISION_SHAPES`;
- while ``feedback.comment`` exists (M2 B8b, revision 0017 on), its constraint is validated and unchanged, ``carvis_worker``
  cannot read it, and ``carvis_maintenance`` has exactly its grants and policies for comments, webhook results and
  Idempotency-Key rows. Without it they are those before 0017;
- while one of :data:`ERASURE_FUNCTIONS` exists (M2 source removal, revision 0018 on, only together with the decision
  tables), all are ``carvis_keeper``'s definers with their digests unchanged; ``source_documents_synthetic_only`` is gone
  and ``source_documents`` has the shape of :data:`ERASURE_SHAPES`; the four erasable tables carry
  :data:`ERASURE_TRIGGERS` instead of their UPDATE-refusing trigger; and :data:`ERASURE_POLICIES` and
  :data:`ERASURE_TABLE_PRIVILEGES` are added to the exact policies and privileges. Without them all of it is as before 0018;
- while ``carvis_account``, one of its functions or ``users.delete_after`` exists (M2 B8c, revision 0019 on), all of them do:
  the role with exactly its grants and :data:`ACCOUNT_POLICIES`, its four functions and the purge's three of
  ``carvis_maintenance`` with their ACLs and :data:`ACCOUNT_FUNCTIONS` digests, the maintenance role's grants and policies
  for due accounts, the loader's read of members, the constraint on ``delete_after`` and the trigger
  ``memberships_active_owner``. From then on the policies on ``users`` are exact too. Without them the trigger and the
  snapshot guard's purge exception are unexpected;
- at revision 0020 and later (M4-2b; without a recorded revision, while ``users_self_update`` or an UPDATE of ``carvis_app``
  on ``users`` exists, and only together with 0019), ``carvis_app`` may also update ``users.display_name`` and
  ``updated_at``, through :data:`PROFILE_POLICIES` only: its own row while it is active. Before 0020 both are unexpected;
- at revision 0021 and later (M4-8a, ADR-0012; without a recorded revision, while one of :data:`WORK_TABLES` or
  :data:`WORK_FUNCTIONS` exists, and only together with 0019), the three work-order tables exist with exactly
  :data:`WORK_TABLE_PRIVILEGES`, :data:`WORK_POLICIES`, :data:`WORK_TRIGGERS` and the shapes of :data:`WORK_SHAPES`; their
  four functions are unchanged, ``work_orders_assignee()`` is ``carvis_account``'s definer that nobody may execute, and
  ``purge_account`` is 0021's. Before 0021 none of the tables or functions may exist, and ``purge_account`` is 0019's;
- at revision 0023 and later (M4-8c, ADR-0012 "Synthetic shops"; without a recorded revision, while one of
  :data:`FIXTURE_POLICIES` exists, and only together with 0022), ``carvis_loader`` also holds exactly
  :data:`FIXTURE_TABLE_PRIVILEGES` and :data:`FIXTURE_POLICIES` on the five job tables (rows of fixture shops only) and
  may execute ``uuid_v7()``, and each of the five tables carries :data:`FIXTURE_TRIGGERS` (the loader's guard, which
  runs before every other trigger there) with :data:`FIXTURE_FUNCTIONS` unchanged. Before 0023 it holds nothing on
  them, and the guard and its function are unexpected;
- at revision 0024 and later (VC-4a, ADR-0013 M3, M8 and §4; without a recorded revision, while ``voice_sessions`` or one
  of :data:`VOICE_TURN_COLUMNS` exists, and only together with 0023), ``voice_sessions`` and ``audit_events`` have the
  shapes of :data:`VOICE_SHAPES`; ``turns`` has the six delivery columns with :data:`VOICE_CONSTRAINTS` and exactly the
  warning guard of :data:`VOICE_TRIGGERS` (:data:`VOICE_FUNCTIONS` unchanged); and :data:`VOICE_TABLE_PRIVILEGES` and
  :data:`VOICE_POLICIES` replace or add to the entries above (the owner's own sessions and the delivery columns of its own
  turns for ``carvis_app``, expired sessions and the resolved question for ``carvis_maintenance``, and the voice routing
  insert). Before 0024 none of them;
- while ``carvis.feedback`` exists, ``idempotency_keys_operation`` is validated, has the canonical list shape and still
  allows ``create_feedback``, with the resolver also ``create_conversation``, and from 0021 the two work-order
  operations, so a later migration that rewrites the list fails instead of breaking keyed requests.

The policy, constraint, operation and trigger rules compare ``pg_get_expr``, ``pg_get_constraintdef`` and ``pg_get_triggerdef``
text, whose schema qualification follows ``search_path``. They are read with only ``pg_catalog`` on the path, so a
same-named function or operator in another schema can never be rendered like the built-in one; the caller's
``search_path`` is restored afterwards.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import text
from sqlalchemy.engine import Connection

from db.roles import (ACCOUNT_ROLE, APP_ROLE, BOOTSTRAP_ROLE, CASCADE_ROLE, DECISION_ROLES, ISSUER_ROLES, KEEPER_ROLE,
                      LOADER_ROLE, MAINTENANCE_ROLE, METADATA_SCHEMA, OWNER_ROLE, PROVISIONER_ROLE, PUBLISHER_ROLE, RESOLVER_ROLE,
                      REVIEWER_ROLE, SCHEMA, VERSION_TABLE, WORKER_ROLE)

# The revisions before 0010_transcript_isolation, exactly (M2 B5a): the only ones at which a workspace's members may
# read each other's conversations. A revision that is inserted before 0010 joins this list; a later one never does.
BEFORE_N8 = ("0001_baseline", "0002_roles", "0003_runtime_roles", "0004_identity", "0005_garage", "0006_garage_api",
             "0007_conversations", "0008_history", "0009_feedback")

IDENTITY_TABLES = ("users", "workspaces", "memberships")
# Tenant tables with exact privileges (M2 B3a). Every table with workspace_id needs forced RLS regardless.
TENANT_TABLES = ("vehicles", "vehicle_snapshots", "idempotency_keys", "conversations", "calls", "turns",
                 "webhook_events", "evidence_references", "feedback", "audit_events")
# The knowledge tables (M2 B7a-1). They exist together or not at all.
BRAIN_TABLES = ("brain_scopes", "source_documents", "source_rights", "document_revisions", "source_fragments",
                "vocabulary", "evidence_records", "evidence_dependencies")
# The history of decisions about evidence (M2 B7a-2).
DECISION_TABLES = ("brain_updates", "brain_decisions", "brain_ended_documents")
# These roles are NOLOGIN, unprivileged and own nothing, except that a definer owner owns its routines.
CHECKED_ROLES = (APP_ROLE, WORKER_ROLE, BOOTSTRAP_ROLE, PROVISIONER_ROLE)
# 0003_runtime_roles completes the roles and closes the metadata schema: the privilege model starts there.
BEFORE_MODEL = ("0001_baseline", "0002_roles")
# definer owner -> routine signature -> exact ACL entries "grantee=privileges/grantor"
DEFINER_ALLOW_LIST = {
    PROVISIONER_ROLE: {
        f"{SCHEMA}.ensure_principal(pg_catalog.text,pg_catalog.text,pg_catalog.text)": {
            f"{PROVISIONER_ROLE}=X/{PROVISIONER_ROLE}", f"{BOOTSTRAP_ROLE}=X/{PROVISIONER_ROLE}"}},
}
# From 0010 (M2 B5a): the archive cascade. Nobody but its owner may execute it.
N8_DEFINER_ALLOW_LIST = {
    CASCADE_ROLE: {f"{SCHEMA}.vehicles_end_conversations()": {f"{CASCADE_ROLE}=X/{CASCADE_ROLE}"}},
}
# From 0012 (M2 B5b), while ``resolve_call`` or its role exists: the webhook's one read before a tenant context.
RESOLVE_CALL = f"{SCHEMA}.resolve_call(pg_catalog.text)"
RESOLVER_DEFINER_ALLOW_LIST = {
    RESOLVER_ROLE: {RESOLVE_CALL: {f"{RESOLVER_ROLE}=X/{RESOLVER_ROLE}", f"{APP_ROLE}=X/{RESOLVER_ROLE}"}},
}
# From 0013 (M2 B8a), while ``purge_expired``, its role or ``audit_events`` exists: the retention purge.
PURGE_EXPIRED = f"{SCHEMA}.purge_expired()"
RETENTION_DEFINER_ALLOW_LIST = {
    MAINTENANCE_ROLE: {PURGE_EXPIRED: {f"{MAINTENANCE_ROLE}=X/{MAINTENANCE_ROLE}", f"{APP_ROLE}=X/{MAINTENANCE_ROLE}"}},
}
# From 0016 (M2 B7a-2): what checks and records an update. An operator may call the check; the triggers nobody.
DECISION_DEFINER_ALLOW_LIST = {
    KEEPER_ROLE: {
        f"{SCHEMA}.brain_update_plan(pg_catalog.text)": {
            f"{role}=X/{KEEPER_ROLE}" for role in (KEEPER_ROLE, REVIEWER_ROLE, PUBLISHER_ROLE)},
        f"{SCHEMA}.brain_updates_admit()": {f"{KEEPER_ROLE}=X/{KEEPER_ROLE}"},
        f"{SCHEMA}.brain_updates_record()": {f"{KEEPER_ROLE}=X/{KEEPER_ROLE}"},
        f"{SCHEMA}.evidence_records_complete()": {f"{KEEPER_ROLE}=X/{KEEPER_ROLE}"}},
}
# From 0019 (M2 B8c): a user's own account and a shop's owners; and the purge of a due account, beside purge_expired.
ACCOUNT_DEFINER_ALLOW_LIST = {
    ACCOUNT_ROLE: {f"{SCHEMA}.{signature}": {f"{ACCOUNT_ROLE}=X/{ACCOUNT_ROLE}", f"{APP_ROLE}=X/{ACCOUNT_ROLE}"}
                   for signature in ("request_account_deletion()", "restore_account()",
                                     "name_shop_owner(pg_catalog.uuid,pg_catalog.uuid)",
                                     "shop_members(pg_catalog.uuid,pg_catalog.uuid,pg_catalog.int4)")},
}
ACCOUNT_MAINTENANCE_ROUTINES = {
    f"{SCHEMA}.{signature}": {f"{MAINTENANCE_ROLE}=X/{MAINTENANCE_ROLE}", f"{APP_ROLE}=X/{MAINTENANCE_ROLE}"}
    for signature in ("account_due(pg_catalog.uuid)", "purge_account(pg_catalog.uuid)", "forget_identities()")}
# Invoker routines whose ACL is fixed exactly (other invoker routines only need no PUBLIC/issuer entry).
EXACT_ROUTINE_ACLS = {
    f"{SCHEMA}.uuid_v7()": {f"{OWNER_ROLE}=X/{OWNER_ROLE}", f"{PROVISIONER_ROLE}=X/{OWNER_ROLE}"},
}
# From 0005_garage (carvis.vehicles present), carvis_app inserts rows whose id defaults to uuid_v7() (doc 04).
GARAGE_ROUTINE_ACLS = {
    f"{SCHEMA}.uuid_v7()": EXACT_ROUTINE_ACLS[f"{SCHEMA}.uuid_v7()"] | {f"{APP_ROLE}=X/{OWNER_ROLE}"},
}
RETENTION_ROUTINE_ACLS = {
    f"{SCHEMA}.uuid_v7()": GARAGE_ROUTINE_ACLS[f"{SCHEMA}.uuid_v7()"] | {f"{MAINTENANCE_ROLE}=X/{OWNER_ROLE}"},
}
# From 0011_knowledge (carvis.brain_scopes present).
BRAIN_ROUTINE_ACLS = {
    f"{SCHEMA}.brain_scope_ids(pg_catalog.uuid)": {f"{OWNER_ROLE}=X/{OWNER_ROLE}", f"{APP_ROLE}=X/{OWNER_ROLE}"},
}
# From 0015 (M2 B7b-1): the admit triggers call it as the loader.
LOADER_ROUTINE_ACLS = {
    f"{SCHEMA}.brain_text_allowed(pg_catalog.uuid)": {f"{OWNER_ROLE}=X/{OWNER_ROLE}", f"{LOADER_ROLE}=X/{OWNER_ROLE}"},
}
# (table, trigger function, tgtype) that must exist and be enabled while the table exists. tgtype bits
# (PostgreSQL trigger.h): ROW 1, BEFORE 2, INSERT 4, DELETE 8, UPDATE 16, TRUNCATE 32.
REQUIRED_TRIGGERS = (
    ("vehicle_snapshots", "vehicle_snapshots_confirm", "insert", 1 | 2 | 4),
    ("vehicle_snapshots", "vehicle_snapshots_immutable", "update", 1 | 2 | 16),
    ("vehicle_snapshots", "vehicle_snapshots_immutable", "delete", 1 | 2 | 8),
    ("vehicle_snapshots", "vehicle_snapshots_immutable", "truncate", 2 | 32),
)
# M2 B4: (table, trigger, function, exact tgtype, UPDATE OF columns, WHEN as rendered), required while
# carvis.conversations exists (revision 0007 on), compared exactly rather than by bits. tgtype: ROW 1, BEFORE 2, INSERT 4, UPDATE 16.
CONVERSATION_TRIGGERS = (
    ("conversations", "conversations_admit", "conversations_admit", 1 | 2 | 4, (), None),
    ("conversations", "conversations_guard", "conversations_guard", 1 | 2 | 16, (), None),
    ("conversations", "conversations_end_calls", "conversations_end_calls", 1 | 16, ("ended_at",),
     "((old.ended_at IS NULL) AND (new.ended_at IS NOT NULL))"),
    ("calls", "calls_admit", "calls_admit", 1 | 2 | 4, (), None),
    ("calls", "calls_guard", "calls_guard", 1 | 2 | 16, (), None),
    ("turns", "turns_admit", "turns_admit", 1 | 2 | 4, (), None),
    ("webhook_events", "webhook_events_admit", "webhook_events_admit", 1 | 2 | 4, (), None),
    ("vehicles", "vehicles_end_conversations", "vehicles_end_conversations", 1 | 16, ("archived_at",),
     "((old.archived_at IS NULL) AND (new.archived_at IS NOT NULL))"),
)
# While the conversation tables exist, these tables carry exactly the CONVERSATION_TRIGGERS entries plus these.
CONVERSATION_TRIGGER_TABLES = ("conversations", "calls", "turns", "webhook_events", "vehicles")
OTHER_ALLOWED_TRIGGERS = {("vehicles", "vehicles_guard")}
# M2 B6a: the same row shape as CONVERSATION_TRIGGERS. Each entry is required while its own table exists (revision
# 0008 on for evidence_references, 0009 on for feedback), and the non-internal triggers on that table are exactly its
# entries.
HISTORY_TRIGGERS = (
    ("evidence_references", "evidence_references_admit", "evidence_references_admit", 1 | 2 | 4, (), None),
    ("feedback", "feedback_admit", "feedback_admit", 1 | 2 | 4, (), None),
    # M2 B8a: append-only.
    ("audit_events", "audit_events_admit", "audit_events_admit", 1 | 2 | 4, (), None),
    ("audit_events", "audit_events_immutable", "audit_events_immutable", 1 | 2 | 8 | 16, (), None),
    ("audit_events", "audit_events_no_truncate", "audit_events_immutable", 2 | 32, (), None),
    # M2 B7a-1: no Brain row is ever changed, and its checks run at INSERT.
    *((table, f"{table}_immutable", "brain_immutable", 1 | 2 | 8 | 16, (), None)
      for table in (*BRAIN_TABLES, *DECISION_TABLES)),
    *((table, f"{table}_no_truncate", "brain_immutable", 2 | 32, (), None) for table in (*BRAIN_TABLES, *DECISION_TABLES)),
    *((table, f"{table}_admit", f"{table}_admit", 1 | 2 | 4, (), None)
      for table in ("source_rights", "source_fragments", "evidence_records", "evidence_dependencies")),
    ("evidence_records", "evidence_records_link", "evidence_records_link", 1 | 4, (), None),
    ("brain_updates", "brain_updates_admit", "brain_updates_admit", 1 | 2 | 4, (), None),
    ("brain_updates", "brain_updates_record", "brain_updates_record", 1 | 4, (), None),
)
# M2 B7a-2: on an older table, required exactly while brain_updates exists.
DECISION_TRIGGERS = (("evidence_records", "evidence_records_complete", "evidence_records_complete", 1 | 4, (), None),)
# M2 B7a-1 (D-20), the same row shape: on tables that are older than carvis.brain_scopes, required exactly while it
# exists and unexpected without it.
SYNTHETIC_TRIGGERS = (
    ("vehicles", "vehicles_synthetic_identity", "vehicles_synthetic_identity", 1 | 2 | 4 | 16, (), None),
    ("workspaces", "workspaces_synthetic_immutable", "workspaces_synthetic_immutable", 1 | 2 | 16, (), None),
)
WORKSPACE_TRIGGERS = {"workspaces_owner_immutable"}  # M2 B2b-1
_VEHICLE_ATTRIBUTES = ("trim", "engine", "transmission", "drivetrain", "wheel_size", "market", "production_date",
                       "production_plant")
# (role, table) -> set of (privilege, column or "" for table level). Roles not listed for a table
# must hold nothing on it.
EXACT_TABLE_PRIVILEGES: dict[tuple[str, str], set[tuple[str, str]]] = {
    (APP_ROLE, "users"): {("SELECT", "")},
    (APP_ROLE, "workspaces"): {("SELECT", "")},
    (APP_ROLE, "memberships"): {("SELECT", "")},
    (WORKER_ROLE, "users"): {("SELECT", "")},
    (WORKER_ROLE, "workspaces"): {("SELECT", "")},
    (WORKER_ROLE, "memberships"): {("SELECT", "")},
    (PROVISIONER_ROLE, "users"): {("SELECT", c) for c in ("id", "status", "auth_issuer", "auth_subject")}
    | {("INSERT", c) for c in ("auth_issuer", "auth_subject", "email")},
    (PROVISIONER_ROLE, "workspaces"): {("SELECT", c) for c in ("id", "kind", "personal_owner_user_id")}
    | {("INSERT", "")},
    (PROVISIONER_ROLE, "memberships"): {("SELECT", c) for c in ("workspace_id", "user_id", "role")}
    | {("INSERT", "")},
    # M2 B3a. Snapshots: carvis_app supplies only (vehicle_id, vehicle_version); the confirm trigger derives the rest.
    (APP_ROLE, "vehicles"): {("SELECT", "")}
    | {("INSERT", c) for c in ("workspace_id", "vin", "year", "make", "model", *_VEHICLE_ATTRIBUTES,
                               "not_applicable", "source")}
    | {("UPDATE", c) for c in ("vin", "year", "make", "model", *_VEHICLE_ATTRIBUTES, "not_applicable",
                               "archived_at")},
    (WORKER_ROLE, "vehicles"): {("SELECT", "")},
    (APP_ROLE, "vehicle_snapshots"): {("SELECT", "")} | {("INSERT", c) for c in ("vehicle_id", "vehicle_version")},
    (WORKER_ROLE, "vehicle_snapshots"): {("SELECT", "")},
    # M2 B3b. carvis_app inserts the key columns and completes a row; nothing else, no other role.
    (APP_ROLE, "idempotency_keys"): {("SELECT", "")}
    | {("INSERT", c) for c in ("workspace_id", "user_id", "operation", "key", "fingerprint")}
    | {("UPDATE", c) for c in ("status_code", "response")},
    # M2 B4. carvis_app supplies only the parent link and content; the admit triggers derive identity and authority.
    (APP_ROLE, "conversations"): {("SELECT", ""), ("INSERT", "vehicle_snapshot_id")}
    | {("UPDATE", c) for c in ("ended_at", "end_reason", "last_activity_at", "work_component", "work_operation",
                               "work_spec_type", "pending_question", "grounded_turn_id", "visual_hypothesis")},
    (WORKER_ROLE, "conversations"): {("SELECT", c) for c in (
        "id", "workspace_id", "user_id", "vehicle_snapshot_id", "created_at", "last_activity_at", "ended_at",
        "ended_xact", "end_reason", "work_component", "work_operation", "work_spec_type", "grounded_turn_id",
        "state_version")},  # M2 B5a: no pending_question, no visual_hypothesis
    (APP_ROLE, "calls"): {("SELECT", ""), ("INSERT", "conversation_id")}
    | {("UPDATE", c) for c in ("status", "ended_at", "end_reason")},
    (WORKER_ROLE, "calls"): {("SELECT", "")},
    (APP_ROLE, "turns"): {("SELECT", "")}
    | {("INSERT", c) for c in ("call_id", "tool_call_id", "question_text", "answer_text", "outcome", "refusal_reason",
                               "latency_ms")},
    (WORKER_ROLE, "turns"): {("SELECT", c) for c in (
        "id", "workspace_id", "conversation_id", "vehicle_snapshot_id", "call_id", "seq", "tool_call_id", "outcome",
        "refusal_reason", "latency_ms", "created_at", "created_xact")},  # M2 B5a: no question_text, no answer_text
    (APP_ROLE, "webhook_events"): {("SELECT", "")} | {("INSERT", c) for c in ("call_id", "event_key", "response")},
    (WORKER_ROLE, "webhook_events"): {("SELECT", c) for c in (
        "id", "workspace_id", "call_id", "event_key", "received_at")},  # M2 B5a: no response
    # M2 B6a. carvis_app supplies the turn and the recorded evidence triple; the admit trigger derives the rest.
    (APP_ROLE, "evidence_references"): {("SELECT", "")}
    | {("INSERT", c) for c in ("turn_id", "evidence_id", "state_version", "digest")},
    (WORKER_ROLE, "evidence_references"): {("SELECT", "")},
    # M2 B6b. carvis_app supplies the turn and the category, and may delete (its policy: only the user's own reports).
    (APP_ROLE, "feedback"): {("SELECT", ""), ("DELETE", "")} | {("INSERT", c) for c in ("turn_id", "kind")},
    (WORKER_ROLE, "feedback"): {("SELECT", "")},
    # M2 B7a-1. Read only, for carvis_app only. No ``reference`` of a source's rights: it can name a contract or a person.
    **{(APP_ROLE, table): {("SELECT", "")} for table in BRAIN_TABLES if table != "source_rights"},
    (APP_ROLE, "source_rights"): {("SELECT", c) for c in (
        "document_id", "ordinal", "basis", "allow_store", "allow_cloud_parse", "allow_external_model", "allow_excerpt",
        "created_at")},
    # M2 B5a. The archive cascade: no text column.
    (CASCADE_ROLE, "vehicles"): {("SELECT", c) for c in ("id", "workspace_id", "archived_at", "archived_xact")},
    (CASCADE_ROLE, "vehicle_snapshots"): {("SELECT", c) for c in ("id", "workspace_id", "vehicle_id")},
    (CASCADE_ROLE, "conversations"): {("SELECT", c) for c in (
        "id", "workspace_id", "user_id", "vehicle_snapshot_id", "ended_at", "ended_xact")}
    | {("UPDATE", c) for c in ("ended_at", "end_reason")},
    (CASCADE_ROLE, "calls"): {("SELECT", c) for c in ("id", "workspace_id", "conversation_id", "status")}
    | {("UPDATE", c) for c in ("status", "ended_at", "end_reason")},
}
# What the entries above were at the revisions of BEFORE_N8.
BEFORE_N8_TABLE_PRIVILEGES: dict[tuple[str, str], set[tuple[str, str]]] = {
    **{(WORKER_ROLE, table): {("SELECT", "")} for table in ("conversations", "turns", "webhook_events")},
    **{(CASCADE_ROLE, table): set() for table in ("vehicles", "vehicle_snapshots", "conversations", "calls")},
}
# While the resolver exists (M2 B5b): the columns ``resolve_call`` returns, joins and compares.
RESOLVER_TABLE_PRIVILEGES: dict[tuple[str, str], set[tuple[str, str]]] = {
    (RESOLVER_ROLE, "calls"): {("SELECT", c) for c in (
        "id", "workspace_id", "conversation_id", "generation", "vapi_call_id")},
    (RESOLVER_ROLE, "conversations"): {("SELECT", c) for c in ("id", "workspace_id", "user_id")},
}
# While the retention purge exists (M2 B8a). No text column may be read, and nobody reads an audit event.
RETENTION_TABLE_PRIVILEGES: dict[tuple[str, str], set[tuple[str, str]]] = {
    (MAINTENANCE_ROLE, "turns"): {("SELECT", "id"), ("SELECT", "created_at"), ("UPDATE", "question_text"),
                                  ("UPDATE", "answer_text")},
    (MAINTENANCE_ROLE, "audit_events"): {("INSERT", "action"), ("INSERT", "row_count")},
    (APP_ROLE, "audit_events"): {("INSERT", c) for c in ("workspace_id", "action", "target_id", "request_id")},
}
# While a report can hold a comment (M2 B8b): what changes in the entries above.
COMMENT_TABLE_PRIVILEGES: dict[tuple[str, str], set[tuple[str, str]]] = {
    (APP_ROLE, "feedback"): EXACT_TABLE_PRIVILEGES[APP_ROLE, "feedback"] | {("INSERT", "comment")},
    (WORKER_ROLE, "feedback"): {("SELECT", c) for c in (
        "id", "workspace_id", "conversation_id", "turn_id", "user_id", "kind", "created_at")},
    (MAINTENANCE_ROLE, "feedback"): {("SELECT", "id"), ("SELECT", "created_at"), ("UPDATE", "comment")},
    (MAINTENANCE_ROLE, "webhook_events"): {("SELECT", "id"), ("SELECT", "received_at"), ("DELETE", "")},
    (MAINTENANCE_ROLE, "idempotency_keys"): {("SELECT", "ctid"), ("SELECT", "created_at"), ("DELETE", "")},
}
COMMENT_CONSTRAINTS = {
    "feedback_comment_value": "CHECK ((((char_length(comment) >= 1) AND (char_length(comment) <= 500)) AND "
                              "(comment ~ '[^[:space:]]'::text)))",
}
# While the loader exists (M2 B7b-1): it reads every knowledge row and adds to synthetic sources and workspaces.
LOADER_TABLE_PRIVILEGES: dict[tuple[str, str], set[tuple[str, str]]] = {
    (LOADER_ROLE, table): {("SELECT", "")} | {("INSERT", c) for c in columns} for table, columns in {
        "vocabulary": (),
        "source_documents": ("id", "scope_id", "synthetic", "title", "publisher", "doc_type", "provenance"),
        "source_rights": ("document_id", "basis", "reference", "allow_store", "allow_cloud_parse", "allow_external_model",
                          "allow_excerpt"),
        "document_revisions": ("id", "document_id", "label", "sha256", "media_type", "page_count"),
        "source_fragments": ("id", "revision_id", "kind", "page", "section", "locator", "original_text", "parser",
                             "parser_version"),
        "evidence_records": ("id", "scope_id", "content"),
        "evidence_dependencies": ("record_id", "ordinal", "requires_id", "role"),
        "brain_scopes": ("id", "kind", "workspace_id", "synthetic"),
        "workspaces": ("id", "kind", "name", "synthetic"),
        "memberships": ("workspace_id", "user_id", "role"),
    }.items()}
# While decisions can be made (M2 B7a-2). The keeper's UPDATE is only for LOCK TABLE: no policy lets it change a row.
_KEEPER_READS = ("source_documents", "source_rights", "document_revisions", "evidence_records", "evidence_dependencies",
                 *DECISION_TABLES)
DECISION_TABLE_PRIVILEGES: dict[tuple[str, str], set[tuple[str, str]]] = {
    (APP_ROLE, "brain_updates"): {("SELECT", c) for c in ("number", "kind", "head")},
    (APP_ROLE, "brain_decisions"): {("SELECT", "")},
    **{(role, table): {("SELECT", "")} | ({("INSERT", "content")} if table == "brain_updates" else set())
       for role in (REVIEWER_ROLE, PUBLISHER_ROLE) for table in (*BRAIN_TABLES, *DECISION_TABLES)},
    **{(KEEPER_ROLE, table): {("SELECT", "")} for table in _KEEPER_READS},
    (KEEPER_ROLE, "evidence_records"): {("SELECT", ""), ("UPDATE", "")},
    (KEEPER_ROLE, "brain_decisions"): {("SELECT", "")} | {("INSERT", c) for c in (
        "update_number", "record_id", "version", "decision", "reason", "digest")},
    (KEEPER_ROLE, "brain_ended_documents"): {("SELECT", ""), ("INSERT", "")},
}
# While accounts can be deleted (M2 B8c): what changes in the entries above. The purge reads key and filter columns, the
# provider IDs (issuer, subject, Vapi's call ID) and no other text.
ACCOUNT_TABLE_PRIVILEGES: dict[tuple[str, str], set[tuple[str, str]]] = {
    (ACCOUNT_ROLE, "users"): {("SELECT", c) for c in ("id", "status", "delete_after", "email", "display_name")}
    | {("UPDATE", c) for c in ("status", "delete_after", "updated_at")},
    (ACCOUNT_ROLE, "memberships"): {("SELECT", c) for c in ("workspace_id", "user_id", "role")} | {("UPDATE", "role")},
    (ACCOUNT_ROLE, "workspaces"): {("SELECT", c) for c in ("id", "kind", "personal_owner_user_id")},
    (LOADER_ROLE, "users"): {("SELECT", "id"), ("SELECT", "status")},
    (MAINTENANCE_ROLE, "users"): {("SELECT", c) for c in ("id", "status", "delete_after", "auth_issuer", "auth_subject",
                                                          "updated_at")}
    | {("UPDATE", c) for c in ("status", "delete_after", "email", "display_name", "auth_issuer", "auth_subject",
                               "updated_at")},
    (MAINTENANCE_ROLE, "workspaces"): {("SELECT", c) for c in ("id", "kind", "personal_owner_user_id")},
    (MAINTENANCE_ROLE, "conversations"): {("SELECT", "id"), ("SELECT", "user_id"), ("DELETE", "")},
    (MAINTENANCE_ROLE, "calls"): {("SELECT", "id"), ("SELECT", "conversation_id"), ("SELECT", "vapi_call_id"),
                                  ("DELETE", "")},
    (MAINTENANCE_ROLE, "turns"): RETENTION_TABLE_PRIVILEGES[MAINTENANCE_ROLE, "turns"]
    | {("SELECT", "conversation_id"), ("DELETE", "")},
    (MAINTENANCE_ROLE, "evidence_references"): {("SELECT", "conversation_id"), ("DELETE", "")},
    (MAINTENANCE_ROLE, "webhook_events"): COMMENT_TABLE_PRIVILEGES[MAINTENANCE_ROLE, "webhook_events"]
    | {("SELECT", "call_id")},
    (MAINTENANCE_ROLE, "feedback"): COMMENT_TABLE_PRIVILEGES[MAINTENANCE_ROLE, "feedback"]
    | {("SELECT", "user_id"), ("DELETE", "")},
    (MAINTENANCE_ROLE, "idempotency_keys"): COMMENT_TABLE_PRIVILEGES[MAINTENANCE_ROLE, "idempotency_keys"]
    | {("SELECT", "user_id")},
    (MAINTENANCE_ROLE, "vehicles"): {("SELECT", "id"), ("SELECT", "workspace_id"), ("DELETE", "")},
    (MAINTENANCE_ROLE, "vehicle_snapshots"): {("SELECT", "id"), ("SELECT", "workspace_id"), ("DELETE", "")},
}
# From 0020 (M4-2b, PATCH /v1/me): the caller's own display name, on top of the above.
PROFILE_REVISION = "0020_profile_name"
PROFILE_TABLE_PRIVILEGES: dict[tuple[str, str], set[tuple[str, str]]] = {
    (APP_ROLE, "users"): {("SELECT", ""), ("UPDATE", "display_name"), ("UPDATE", "updated_at")},
}
ACCOUNT_CONSTRAINTS = {
    "users_delete_after_shape": "CHECK (((status = 'deleting'::text) = (delete_after IS NOT NULL)))",
}
# While a call can be bound (M2 B5c), on top of the above.
BINDING_COLUMNS = ("bind_nonce_hash", "bind_expires_at", "bound_at", "live_until")
BINDING_PRIVILEGES = {("INSERT", "bind_nonce_hash"), ("UPDATE", "bind_nonce_hash"), ("UPDATE", "vapi_call_id")}
BINDING_CONSTRAINTS = {
    "calls_bind_nonce_hash_value":
        "CHECK ((bind_nonce_hash ~ '^[0123456789abcdef]{64}$'::text))",
    "calls_binding_shape":
        "CHECK ((((vapi_call_id IS NULL) = (bound_at IS NULL)) AND ((status <> 'created'::text) "
        "OR (bound_at IS NULL)) AND ((status <> 'bound'::text) OR ((bound_at IS NOT NULL) AND "
        "(live_until IS NULL))) AND ((status <> 'active'::text) OR ((bound_at IS NOT NULL) AND "
        "(live_until IS NOT NULL))) AND ((live_until IS NULL) OR (bound_at IS NOT NULL)) AND "
        "((bind_nonce_hash IS NULL) OR ((status = 'created'::text) AND (bind_expires_at IS NOT "
        "NULL)))))",
}
# (role, table) -> (other table, privileges): held exactly while the other table exists, on top of the above.
# M2 B6b: deleting a report also deletes its Idempotency-Key row.
CONDITIONAL_TABLE_PRIVILEGES = {(APP_ROLE, "idempotency_keys"): ("feedback", {("DELETE", "")})}
# M2 B6b: the exact policies of the tables on which a runtime role may DELETE, as PostgreSQL 16 renders them.
_TENANT_EXPR = "(workspace_id = ANY ((NULLIF(current_setting('app.workspace_ids'::text, true), ''::text))::uuid[]))"
_USER_EXPR = "(user_id = (NULLIF(current_setting('app.user_id'::text, true), ''::text))::uuid)"
_OWN_EXPR = f"({_TENANT_EXPR} AND {_USER_EXPR})"
_VERIFIED_EXPR = "(NULLIF(current_setting('app.user_id'::text, true), ''::text) IS NOT NULL)"


def _parent_visible(table: str, parent: str, link: str) -> str:
    """A Brain row's parent is visible, as PostgreSQL 16 renders it."""
    return f"(EXISTS ( SELECT 1\n   FROM {SCHEMA}.{parent} p\n  WHERE (p.id = {table}.{link})))"


# (table, policy) -> (command, permissive, roles, USING, WITH CHECK); checked while the table exists.
EXACT_POLICIES = {
    ("idempotency_keys", "idempotency_keys_own_read"): ("SELECT", True, (APP_ROLE,), _OWN_EXPR, None),
    ("idempotency_keys", "idempotency_keys_own_insert"): ("INSERT", True, (APP_ROLE,), None, _OWN_EXPR),
    ("idempotency_keys", "idempotency_keys_own_complete"):
        ("UPDATE", True, (APP_ROLE,), f"({_TENANT_EXPR} AND {_USER_EXPR} AND (status_code IS NULL))", _OWN_EXPR),
    ("idempotency_keys", "idempotency_keys_own_feedback_delete"):
        ("DELETE", True, (APP_ROLE,),
         f"({_TENANT_EXPR} AND {_USER_EXPR} AND (operation = 'create_feedback'::text))", None),
    ("feedback", "feedback_own_read"): ("SELECT", True, (APP_ROLE,), _OWN_EXPR, None),
    ("feedback", "feedback_own_insert"): ("INSERT", True, (APP_ROLE,), None, _OWN_EXPR),
    ("feedback", "feedback_own_delete"): ("DELETE", True, (APP_ROLE,), _OWN_EXPR, None),
    ("feedback", "feedback_tenant_read"): ("SELECT", True, (WORKER_ROLE,), _TENANT_EXPR, None),
    # M2 B6a, exact since B5a: a reference is readable only with its turn.
    ("evidence_references", "evidence_references_tenant_read"):
        ("SELECT", True, (APP_ROLE, WORKER_ROLE),
         f"({_TENANT_EXPR} AND (EXISTS ( SELECT 1\n   FROM {SCHEMA}.turns t\n  WHERE ((t.id = "
         "evidence_references.turn_id) AND (t.workspace_id = evidence_references.workspace_id)))))", None),
    ("evidence_references", "evidence_references_tenant_insert"): ("INSERT", True, (APP_ROLE,), None, _TENANT_EXPR),
    # M2 B7a-1: a global scope or one of the workspaces of the context, for a verified user; a child with its parent.
    ("brain_scopes", "brain_scopes_read"):
        ("SELECT", True, (APP_ROLE,), f"({_VERIFIED_EXPR} AND ((kind = 'global'::text) OR {_TENANT_EXPR}))", None),
    ("vocabulary", "vocabulary_read"): ("SELECT", True, (APP_ROLE,), _VERIFIED_EXPR, None),
    **{(table, f"{table}_read"): ("SELECT", True, (APP_ROLE,), _parent_visible(table, parent, link), None)
       for table, parent, link in (
           ("source_documents", "brain_scopes", "scope_id"), ("source_rights", "source_documents", "document_id"),
           ("document_revisions", "source_documents", "document_id"),
           ("source_fragments", "document_revisions", "revision_id"),
           ("evidence_records", "brain_scopes", "scope_id"), ("evidence_dependencies", "evidence_records", "record_id"))},
}
# M2 B7a-1: (table, constraint) -> ``pg_get_constraintdef``, which also says NOT VALID. ``source_documents_synthetic_only``
# refuses every real source only because the marker it tests is the scope's, and the scope's is its workspace's: three
# constraints together.
_SCOPE_KEY = f"FOREIGN KEY (scope_id, synthetic) REFERENCES {SCHEMA}.brain_scopes(id, synthetic) ON DELETE RESTRICT"
BRAIN_CONSTRAINTS = {
    ("workspaces", "workspaces_synthetic_shop"): "CHECK (((NOT synthetic) OR (kind = 'shop'::text)))",
    ("source_documents", "source_documents_synthetic_only"): "CHECK (synthetic)",
    ("source_documents", "source_documents_scope_fk"): _SCOPE_KEY,
    ("brain_scopes", "brain_scopes_workspace_fk"):
        f"FOREIGN KEY (workspace_id, synthetic) REFERENCES {SCHEMA}.workspaces(id, synthetic) ON DELETE RESTRICT",
    ("brain_scopes", "brain_scopes_shape"):
        "CHECK (\nCASE kind\n    WHEN 'global'::text THEN ((workspace_id IS NULL) AND (NOT synthetic) AND "
        "(id = '00000000-0000-7000-8000-000000000001'::uuid))\n    ELSE (workspace_id IS NOT NULL)\nEND)",
    ("evidence_records", "evidence_records_scope_fk"): _SCOPE_KEY,
    ("evidence_records", "evidence_records_synthetic_make"): "CHECK ((synthetic = (make = 'simmotors'::text)))",
    ("evidence_references", "evidence_references_evidence_fk"):
        f"FOREIGN KEY (evidence_id, digest) REFERENCES {SCHEMA}.evidence_records(id, digest) ON DELETE RESTRICT",
}
# The functions of 0011: SHA-256 of language, definer flag, volatility, settings and body. They decide who sees which
# knowledge and what may be cited, so a changed or a missing one is a violation.
BRAIN_FUNCTIONS = {
    "carvis.brain_immutable()":
        "f4b03eea39050b587c0d3ef74a3c1fb6a776d85574e1c833a92020b7afbecc23",
    "carvis.brain_scope_ids(pg_catalog.uuid)":
        "58c895414a1618bfdcca4a44bd7f335758c5bc3f757999fd2c170c9e35f29e49",
    "carvis.brain_text_allowed(pg_catalog.uuid)":
        "71f771dec56379eb619037c90b9d467a908f813b8561c1ce71ede6c535d50178",
    "carvis.evidence_dependencies_admit()":
        "77d20fb554e63537b2ed534282b0f79ea788302644a864379f9a3ebe3bd5f7f4",
    "carvis.evidence_records_admit()":
        "b3469499b2a1edfc694b07f487c716c1c40653c1077c58a783e779cd2ee12ff0",
    "carvis.evidence_records_link()":
        "eb03d5a1e14c46cf389b07c91d811726ed1dee985b970c6739d0341f92441d01",
    "carvis.evidence_references_admit()":
        "69d7cd584f9c4ffb1cf276407fd5f6ff6d5a1695c842c0717810e838493c1599",
    "carvis.source_fragments_admit()":
        "c4dc0261c7e2201bda462f6f63be8c7e4982feffe3e4c1880db5922b5a0c9076",
    "carvis.source_rights_admit()":
        "cd1e5d5ef1b9ba0214df6cef56136c183221ebe59353b8fc503c7cd834a1d62f",
    "carvis.vehicles_synthetic_identity()":
        "bbc3637d3b4fb6f54cc005b3b0b5a08688dd084ea582916edfbef6844411995f",
    "carvis.workspaces_synthetic_immutable()":
        "37a7bdc685c346d42eae29d93c6cd9e8a31766ed53b9eb682c768d524cacb98e",
}
# Policies of EXACT_POLICIES that also need another table to exist.
CONDITIONAL_POLICIES = {("idempotency_keys", "idempotency_keys_own_feedback_delete"): "feedback"}


def _writes(table: str, update: bool) -> dict:
    """0005's and 0007's INSERT and UPDATE policies, the same at every revision."""
    policies = {(table, f"{table}_tenant_insert"): ("INSERT", True, (APP_ROLE,), None, _TENANT_EXPR)}
    if update:
        policies[table, f"{table}_tenant_update"] = ("UPDATE", True, (APP_ROLE,), _TENANT_EXPR, _TENANT_EXPR)
    return policies


def _tenant_read(table: str) -> dict:
    return {(table, f"{table}_tenant_read"): ("SELECT", True, (APP_ROLE, WORKER_ROLE), _TENANT_EXPR, None)}


def _under(table: str, parent: str, link: str) -> str:
    """``table``'s parent row is visible, as PostgreSQL 16 renders it."""
    return (f"(EXISTS ( SELECT 1\n   FROM {SCHEMA}.{parent} parent\n"
            f"  WHERE ((parent.id = {table}.{link}) AND (parent.workspace_id = {table}.workspace_id))))")


_WRITES = {**_writes("conversations", True), **_writes("calls", True), **_writes("turns", False),
           **_writes("webhook_events", False)}
_SNAPSHOT_VISIBLE = _under("conversations", "vehicle_snapshots", "vehicle_snapshot_id")
_CONVERSATION_VISIBLE = _under("calls", "conversations", "conversation_id")
# M2 B5a: every policy on the conversation tables at the revisions of BEFORE_N8 ...
BEFORE_N8_POLICIES = {**_WRITES, **{key: value for table in ("conversations", "calls", "turns", "webhook_events")
                                    for key, value in _tenant_read(table).items()}}
# ... and from 0010 on, with the garage tables that the cascade role also reads.
N8_POLICIES = {
    **_WRITES,
    ("conversations", "conversations_owner_read"): ("SELECT", True, (APP_ROLE,), _OWN_EXPR, None),
    ("calls", "calls_owner_read"):
        ("SELECT", True, (APP_ROLE,), f"({_TENANT_EXPR} AND {_CONVERSATION_VISIBLE})", None),
    ("turns", "turns_owner_read"):
        ("SELECT", True, (APP_ROLE,),
         f"({_TENANT_EXPR} AND {_under('turns', 'conversations', 'conversation_id')})", None),
    ("webhook_events", "webhook_events_owner_read"):
        ("SELECT", True, (APP_ROLE,), f"({_TENANT_EXPR} AND {_under('webhook_events', 'calls', 'call_id')})", None),
    **{(table, f"{table}_worker_read"): ("SELECT", True, (WORKER_ROLE,), _TENANT_EXPR, None)
       for table in ("conversations", "calls", "turns", "webhook_events")},
    **_tenant_read("vehicles"), **_writes("vehicles", True),
    **_tenant_read("vehicle_snapshots"), **_writes("vehicle_snapshots", False),
    ("vehicles", "vehicles_cascade_read"):
        ("SELECT", True, (CASCADE_ROLE,),
         "((archived_xact = pg_current_xact_id_if_assigned()) AND (archived_at = now()))", None),
    ("vehicle_snapshots", "vehicle_snapshots_cascade_read"):
        ("SELECT", True, (CASCADE_ROLE,), _under("vehicle_snapshots", "vehicles", "vehicle_id"), None),
    ("conversations", "conversations_cascade_read"): ("SELECT", True, (CASCADE_ROLE,), _SNAPSHOT_VISIBLE, None),
    ("conversations", "conversations_cascade_end"): ("UPDATE", True, (CASCADE_ROLE,), _SNAPSHOT_VISIBLE, None),
    ("calls", "calls_cascade_read"): ("SELECT", True, (CASCADE_ROLE,), _CONVERSATION_VISIBLE, None),
    ("calls", "calls_cascade_end"): ("UPDATE", True, (CASCADE_ROLE,), _CONVERSATION_VISIBLE, None),
}
# M2 B5b: bound calls that are open, and open conversations, for the resolver alone.
RESOLVER_POLICIES = {
    ("calls", "calls_resolver_read"):
        ("SELECT", True, (RESOLVER_ROLE,),
         "((status = ANY (ARRAY['bound'::text, 'active'::text])) AND (vapi_call_id IS NOT NULL))", None),
    ("conversations", "conversations_resolver_read"): ("SELECT", True, (RESOLVER_ROLE,), "(ended_at IS NULL)", None),
}
# M2 B5c: from 0014 on the resolver sees a bound call only during the hour after its bind.
BINDING_POLICIES = {
    ("calls", "calls_resolver_read"):
        ("SELECT", True, (RESOLVER_ROLE,),
        "((status = ANY (ARRAY['bound'::text, 'active'::text])) AND (vapi_call_id IS NOT NULL) "
        "AND (bound_at > (clock_timestamp() - '01:00:00'::interval)))", None),
}
# M2 B8a: turns older than 2112 hours, for the purge alone; and who may add which audit event.
_DUE = "(created_at < (now() - '2112:00:00'::interval))"
RETENTION_POLICIES = {
    ("turns", "turns_purge_read"): ("SELECT", True, (MAINTENANCE_ROLE,), _DUE, None),
    ("turns", "turns_purge_clear"):
        ("UPDATE", True, (MAINTENANCE_ROLE,), f"({_DUE} AND ((question_text IS NOT NULL) OR (answer_text IS NOT NULL)))",
         "((question_text IS NULL) AND (answer_text IS NULL))"),
    ("audit_events", "audit_events_conflict_insert"):
        ("INSERT", True, (APP_ROLE,), None, f"((action = 'call_bind_conflict'::text) AND {_TENANT_EXPR})"),
    ("audit_events", "audit_events_purge_insert"):
        ("INSERT", True, (MAINTENANCE_ROLE,), None, "(action = 'retention_purge'::text)"),
}
# M2 B8b: comments older than 2112 hours, webhook results older than 14 days and keys older than a day, for the purge alone.
_EVENT_DUE = "(received_at < (now() - '336:00:00'::interval))"
_KEY_DUE = "(created_at < (now() - '24:00:00'::interval))"
COMMENT_POLICIES = {
    ("feedback", "feedback_purge_read"): ("SELECT", True, (MAINTENANCE_ROLE,), _DUE, None),
    ("feedback", "feedback_purge_clear"):
        ("UPDATE", True, (MAINTENANCE_ROLE,), f"({_DUE} AND (comment IS NOT NULL))", "(comment IS NULL)"),
    ("webhook_events", "webhook_events_purge_read"): ("SELECT", True, (MAINTENANCE_ROLE,), _EVENT_DUE, None),
    ("webhook_events", "webhook_events_purge_delete"): ("DELETE", True, (MAINTENANCE_ROLE,), _EVENT_DUE, None),
    ("idempotency_keys", "idempotency_keys_purge_read"): ("SELECT", True, (MAINTENANCE_ROLE,), _KEY_DUE, None),
    ("idempotency_keys", "idempotency_keys_purge_delete"): ("DELETE", True, (MAINTENANCE_ROLE,), _KEY_DUE, None),
}
# M2 B7b-1: the loader's policies, and the ones of 0004 on the two tables that were not exact before.
_BOOT_USER = "(NULLIF(current_setting('app.bootstrap_user_id'::text, true), ''::text))::uuid"
_PERSONAL = f"((kind = 'personal'::text) AND (personal_owner_user_id = {_BOOT_USER}))"
_BOOT_PRINCIPAL = ("((auth_issuer = NULLIF(current_setting('app.bootstrap_issuer'::text, true), ''::text)) AND "
                   "(auth_subject = NULLIF(current_setting('app.bootstrap_subject'::text, true), ''::text)))")


def _synthetic_parent(table: str, parent: str, link: str) -> str:
    """A row's parent is synthetic, as PostgreSQL 16 renders it."""
    return f"(EXISTS ( SELECT 1\n   FROM {SCHEMA}.{parent} p\n  WHERE ((p.id = {table}.{link}) AND p.synthetic)))"


_LOADER_INSERTS = {
    "brain_scopes": "(synthetic AND (kind = 'workspace'::text))",
    "workspaces": "(synthetic AND (kind = 'shop'::text))",
    "source_fragments":
        f"(EXISTS ( SELECT 1\n   FROM ({SCHEMA}.document_revisions r\n     JOIN {SCHEMA}.source_documents p "
        "ON ((p.id = r.document_id)))\n  WHERE ((r.id = source_fragments.revision_id) AND p.synthetic)))",
    **{table: _synthetic_parent(table, parent, link) for table, parent, link in (
        ("source_documents", "brain_scopes", "scope_id"), ("source_rights", "source_documents", "document_id"),
        ("document_revisions", "source_documents", "document_id"), ("evidence_records", "brain_scopes", "scope_id"),
        ("evidence_dependencies", "evidence_records", "record_id"), ("memberships", "workspaces", "workspace_id"))},
}
LOADER_POLICIES = {
    **{(table, f"{table}_loader_read"): ("SELECT", True, (LOADER_ROLE,), "true", None) for table in BRAIN_TABLES},
    **{(table, f"{table}_loader_read"): ("SELECT", True, (LOADER_ROLE,), _LOADER_INSERTS[table], None)
       for table in ("workspaces", "memberships")},
    **{(table, f"{table}_loader_insert"): ("INSERT", True, (LOADER_ROLE,), None, check)
       for table, check in _LOADER_INSERTS.items()},
    ("workspaces", "workspaces_member"):
        ("SELECT", True, (APP_ROLE, WORKER_ROLE), _TENANT_EXPR.replace("workspace_id", "id", 1), None),
    ("workspaces", "workspaces_provision_read"): ("SELECT", True, (PROVISIONER_ROLE,), _PERSONAL, None),
    ("workspaces", "workspaces_provision_insert"): ("INSERT", True, (PROVISIONER_ROLE,), None, _PERSONAL),
    ("memberships", "memberships_self"): ("SELECT", True, (APP_ROLE, WORKER_ROLE), _USER_EXPR, None),
    ("memberships", "memberships_provision_read"):
        ("SELECT", True, (PROVISIONER_ROLE,), f"(user_id = {_BOOT_USER})", None),
    ("memberships", "memberships_provision_insert"):
        ("INSERT", True, (PROVISIONER_ROLE,), None,
         f"((user_id = {_BOOT_USER}) AND (role = 'owner'::text) AND (workspace_id = ( SELECT w.id\n"
         f"   FROM {SCHEMA}.workspaces w\n  WHERE ((w.kind = 'personal'::text) AND (w.personal_owner_user_id = "
         f"{_BOOT_USER})))))"),
}
# M2 B8c, as PostgreSQL 16 renders them. ``_user_due`` is the purge's "due": being deleted, the date an hour past.


def _user_due(column: str, indent: int = 0) -> str:
    return (f"(EXISTS ( SELECT 1\n{' ' * (3 + indent)}FROM {SCHEMA}.users u\n{' ' * (2 + indent)}WHERE ((u.id = {column}) "
            "AND (u.status = 'deleting'::text) AND (u.delete_after < (now() - '01:00:00'::interval)))))")


def _under_due(source: str, condition: str) -> str:
    return f"(EXISTS ( SELECT 1\n   FROM {source}\n  WHERE ({condition} AND {{due}})))"


_ACCOUNT_ROWS = {
    **{table: _user_due(f"{table}.user_id") for table in ("conversations", "feedback", "idempotency_keys")},
    **{table: _under_due(f"{SCHEMA}.conversations c", f"(c.id = {table}.conversation_id)").format(
        due=_user_due("c.user_id", 8)) for table in ("calls", "turns", "evidence_references")},
    "webhook_events": _under_due(f"({SCHEMA}.calls k\n     JOIN {SCHEMA}.conversations c ON ((c.id = k.conversation_id)))",
                                 "(k.id = webhook_events.call_id)").format(due=_user_due("c.user_id", 8)),
    **{table: _under_due(f"{SCHEMA}.workspaces w",
                         f"(w.id = {table}.workspace_id) AND (w.kind = 'personal'::text)").format(
        due=_user_due("w.personal_owner_user_id", 8)) for table in ("vehicles", "vehicle_snapshots")},
}
_USER_DUE_OR_DELETED = ("(((status = 'deleting'::text) AND (delete_after < (now() - '01:00:00'::interval))) OR "
                        "(status = 'deleted'::text))")
# 0004's policies on carvis.users, exact from N8 on, so a policy planted on users before 0019 is reported too.
USERS_POLICIES = {
    ("users", "users_self"): ("SELECT", True, (APP_ROLE, WORKER_ROLE), _USER_EXPR.replace("user_id", "id", 1), None),
    ("users", "users_provision_read"): ("SELECT", True, (PROVISIONER_ROLE,), _BOOT_PRINCIPAL, None),
    ("users", "users_provision_insert"): ("INSERT", True, (PROVISIONER_ROLE,), None, _BOOT_PRINCIPAL),
}
ACCOUNT_POLICIES = {
    ("users", "users_account_read"):
        ("SELECT", True, (ACCOUNT_ROLE,),
         f"({_USER_EXPR.replace('user_id', 'id', 1)} OR (EXISTS ( SELECT 1\n   FROM {SCHEMA}.memberships m\n  WHERE "
         f"((m.user_id = users.id) AND {_TENANT_EXPR.replace('workspace_id', 'm.workspace_id', 1)}))))", None),
    ("users", "users_account_update"):
        ("UPDATE", True, (ACCOUNT_ROLE,), _USER_EXPR.replace("user_id", "id", 1), _USER_EXPR.replace("user_id", "id", 1)),
    ("memberships", "memberships_account_read"): ("SELECT", True, (ACCOUNT_ROLE,), f"({_USER_EXPR} OR {_TENANT_EXPR})", None),
    ("memberships", "memberships_account_promote"):
        ("UPDATE", True, (ACCOUNT_ROLE,), _TENANT_EXPR, f"((role = 'owner'::text) AND {_TENANT_EXPR})"),
    ("workspaces", "workspaces_account_read"):
        ("SELECT", True, (ACCOUNT_ROLE,), _TENANT_EXPR.replace("workspace_id", "id", 1), None),
    ("users", "users_loader_read"):
        ("SELECT", True, (LOADER_ROLE,), f"(EXISTS ( SELECT 1\n   FROM {SCHEMA}.memberships m\n  WHERE (m.user_id = users.id)))",
         None),
    ("users", "users_account_purge_read"): ("SELECT", True, (MAINTENANCE_ROLE,), _USER_DUE_OR_DELETED, None),
    ("users", "users_account_purge_update"):
        ("UPDATE", True, (MAINTENANCE_ROLE,), _USER_DUE_OR_DELETED,
         "((status = 'deleted'::text) AND (delete_after IS NULL) AND (email IS NULL) AND (display_name IS NULL))"),
    ("workspaces", "workspaces_account_purge_read"):
        ("SELECT", True, (MAINTENANCE_ROLE,),
         f"((kind = 'personal'::text) AND {_user_due('workspaces.personal_owner_user_id')})", None),
    **{(table, f"{table}_account_purge_read"): ("SELECT", True, (MAINTENANCE_ROLE,), rows, None)
       for table, rows in _ACCOUNT_ROWS.items()},
    **{(table, f"{table}_account_purge_delete"): ("DELETE", True, (MAINTENANCE_ROLE,), rows, None)
       for table, rows in _ACCOUNT_ROWS.items()},
}
_OWN_ACTIVE_ROW = f"({_USER_EXPR.replace('user_id', 'id', 1)} AND (status = 'active'::text))"
PROFILE_POLICIES = {
    ("users", "users_self_update"): ("UPDATE", True, (APP_ROLE,), _OWN_ACTIVE_ROW, _OWN_ACTIVE_ROW),
}
# As BRAIN_FUNCTIONS: the seven functions of 0019, the new trigger function and 0019's snapshot guard.
ACCOUNT_FUNCTIONS = {
    f"{SCHEMA}.request_account_deletion()": "6f09210d9c6c1157b20ccb11dde1ff3a72aae39a6bd54bada3fea03b501e300f",
    f"{SCHEMA}.restore_account()": "c642908ebadec00cb6a438c73b46b17e77656c9bd2fff8356626a691972062e3",
    f"{SCHEMA}.name_shop_owner(pg_catalog.uuid,pg_catalog.uuid)":
        "30d505aadddd91c8cd1529b7ddcc8500b4faf9601231128b5096341c3608cc50",
    f"{SCHEMA}.shop_members(pg_catalog.uuid,pg_catalog.uuid,pg_catalog.int4)":
        "a8b51001715bf326be692effee3e66321ee1fb4c546fe3170456007eb6c174af",
    f"{SCHEMA}.account_due(pg_catalog.uuid)": "dfb0af16f053319b2572a7e414831ec210a87d1525b27d8c9dcecddf781bb9a1",
    f"{SCHEMA}.purge_account(pg_catalog.uuid)": "f483d4844b7fcd304175c47f00e8e222025324fdc592d7bcf2ca8dd7ce79e58a",
    f"{SCHEMA}.forget_identities()": "e862306de00c5e3d7ce16ca67fb998b133a6bc321df140f1ef2d94c6871ad048",
    f"{SCHEMA}.memberships_active_owner()": "0e9af6f4b6c282cf1edf3c865ffa0f46b6a9c66c625effbcb70bf07e65a661d6",
    f"{SCHEMA}.vehicle_snapshots_immutable()": "43f8c8a8d24a53ebf159b34d6ee07e3456dba9f7a13b2f602f24d7930ff05f45",
}
# The snapshot guard of 0005, which refuses every UPDATE and DELETE, as ACCOUNT_FUNCTIONS digests it.
SNAPSHOT_GUARD_0005 = "73f9245e31e9bee233376f0c29c4be57350eff4991f7528b2ba0b6e3ab0b1ec6"
ACTIVE_OWNER_TRIGGER = (f"CREATE TRIGGER memberships_active_owner AFTER INSERT ON {SCHEMA}.memberships FOR EACH ROW "
                        f"EXECUTE FUNCTION {SCHEMA}.memberships_active_owner()")
# From 0021 (M4-8a, ADR-0012): shop work orders, their activity log and observations. Every expression as PostgreSQL 16
# renders it; ``_manager`` is the caller's own owner or admin membership of the row's shop.
WORK_REVISION = "0021_work_orders"
WORK_TABLES = ("work_orders", "observations", "work_order_events")
WORK_OPERATIONS = ("create_work_order", "create_observation")
WORK_DEFINER = f"{SCHEMA}.work_orders_assignee()"
WORK_DEFINER_ALLOW_LIST = {ACCOUNT_ROLE: {WORK_DEFINER: {f"{ACCOUNT_ROLE}=X/{ACCOUNT_ROLE}"}}}
WORK_TABLE_PRIVILEGES: dict[tuple[str, str], set[tuple[str, str]]] = {
    (APP_ROLE, "work_orders"): {("SELECT", "")}
    | {("INSERT", c) for c in ("workspace_id", "vehicle_id", "title", "reference", "assignee_user_id", "created_by")}
    | {("UPDATE", c) for c in ("status", "vehicle_snapshot_id", "assignee_user_id", "completion_summary")},
    (APP_ROLE, "observations"): {("SELECT", ""), ("UPDATE", "acknowledged_by")}
    | {("INSERT", c) for c in ("workspace_id", "work_order_id", "author_user_id", "text")},
    (APP_ROLE, "work_order_events"): {("INSERT", c) for c in (
        "workspace_id", "work_order_id", "kind", "actor_user_id", "observation_id")},
    (MAINTENANCE_ROLE, "work_orders"): {("SELECT", "completed_by"), ("SELECT", "assignee_user_id"),
                                        ("UPDATE", "completion_summary"), ("UPDATE", "assignee_user_id")},
    (MAINTENANCE_ROLE, "observations"): {("SELECT", "author_user_id"), ("UPDATE", "text")},
}
_ME = "(NULLIF(current_setting('app.user_id'::text, true), ''::text))::uuid"


def _manager(table: str) -> str:
    return (f"(EXISTS ( SELECT 1\n   FROM {SCHEMA}.memberships m\n  WHERE ((m.workspace_id = {table}.workspace_id) "
            f"AND (m.user_id = {_ME}) AND (m.role = ANY (ARRAY['owner'::text, 'admin'::text])))))")


def _visible_work_order(table: str, condition: str = "") -> str:
    return (f"(EXISTS ( SELECT 1\n   FROM {SCHEMA}.work_orders w\n  WHERE ((w.id = {table}.work_order_id) "
            f"AND (w.workspace_id = {table}.workspace_id){condition})))")


_ASSIGNEE_IS_ME = f"(assignee_user_id = {_ME})"
WORK_POLICIES = {
    ("work_orders", "work_orders_read"):
        ("SELECT", True, (APP_ROLE,), f"({_TENANT_EXPR} AND ({_ASSIGNEE_IS_ME} OR {_manager('work_orders')}))", None),
    ("work_orders", "work_orders_insert"):
        ("INSERT", True, (APP_ROLE,), None,
         f"({_TENANT_EXPR} AND (created_by = {_ME}) AND ({_manager('work_orders')} OR ({_ASSIGNEE_IS_ME} AND "
         "(status = 'scheduled'::text))))"),
    ("work_orders", "work_orders_manager_update"):
        ("UPDATE", True, (APP_ROLE,), f"({_TENANT_EXPR} AND {_manager('work_orders')})", None),
    ("work_orders", "work_orders_assignee_update"):
        ("UPDATE", True, (APP_ROLE,), f"({_TENANT_EXPR} AND {_ASSIGNEE_IS_ME})",
         f"({_ASSIGNEE_IS_ME} AND ((status <> 'cancelled'::text) OR ((created_by = {_ME}) AND (started_at IS NULL))))"),
    ("observations", "observations_read"): ("SELECT", True, (APP_ROLE,), _visible_work_order("observations"), None),
    ("observations", "observations_insert"):
        ("INSERT", True, (APP_ROLE,), None,
         f"((author_user_id = {_ME}) AND (text IS NOT NULL) AND " + _visible_work_order(
             "observations", f" AND (w.status = 'in_progress'::text) AND (w.assignee_user_id = {_ME})") + ")"),
    ("observations", "observations_acknowledge"):
        ("UPDATE", True, (APP_ROLE,), f"((acknowledged_by IS NULL) AND {_manager('observations')})",
         f"((acknowledged_by = {_ME}) AND {_manager('observations')})"),
    ("work_order_events", "work_order_events_insert"):
        ("INSERT", True, (APP_ROLE,), None,
         f"((actor_user_id = {_ME}) AND {_visible_work_order('work_order_events')})"),
    ("observations", "observations_account_purge_read"):
        ("SELECT", True, (MAINTENANCE_ROLE,), _user_due("observations.author_user_id"), None),
    ("observations", "observations_account_purge_clear"):
        ("UPDATE", True, (MAINTENANCE_ROLE,), _user_due("observations.author_user_id"), "(text IS NULL)"),
    ("work_orders", "work_orders_account_purge_read"):
        ("SELECT", True, (MAINTENANCE_ROLE,),
         f"({_user_due('work_orders.completed_by')} OR {_user_due('work_orders.assignee_user_id')} OR "
         "(assignee_user_id IS NULL))", None),
    ("work_orders", "work_orders_account_purge_summary"):
        ("UPDATE", True, (MAINTENANCE_ROLE,), _user_due("work_orders.completed_by"), "(completion_summary IS NULL)"),
    ("work_orders", "work_orders_account_purge_unassign"):
        ("UPDATE", True, (MAINTENANCE_ROLE,), _user_due("work_orders.assignee_user_id"), "(assignee_user_id IS NULL)"),
}
# The same row shape as CONVERSATION_TRIGGERS; exactly these on the three tables. tgtype: ROW 1, BEFORE 2, INSERT 4,
# DELETE 8, UPDATE 16, TRUNCATE 32.
WORK_TRIGGERS = (
    ("work_orders", "work_orders_assignee", "work_orders_assignee", 1 | 2 | 4 | 16, ("assignee_user_id",), None),
    ("work_orders", "work_orders_guard", "work_orders_guard", 1 | 2 | 4 | 16, (), None),
    ("observations", "observations_acknowledge", "observations_acknowledge", 1 | 2 | 16, (), None),
    ("work_order_events", "work_order_events_immutable", "work_order_events_immutable", 1 | 2 | 8 | 16, (), None),
    ("work_order_events", "work_order_events_no_truncate", "work_order_events_immutable", 2 | 32, (), None),
)
# As BRAIN_FUNCTIONS and DECISION_SHAPES.
WORK_FUNCTIONS = {
    f"{SCHEMA}.work_orders_guard()": "c105a5e1a3d260a727e2c0765c38839d9608b19b20d7282911f81c21f07a5c96",
    WORK_DEFINER: "d763fcf8dc3c42a3d75dec11e2f56bb01f5a5cf62fa165d3e3a3d530e752db04",
    f"{SCHEMA}.observations_acknowledge()": "e1620a3949fa58b39582d3938dd063d3eae669ee54b2fd7d29937871ed12abb0",
    f"{SCHEMA}.work_order_events_immutable()": "702326b640671644fefe7eb4fb94153a4d1ed2d7abbd01e0b51ddb69641a96b1",
}
WORK_SHAPES = {
    "work_orders": "550a81ec4997edee24205708269c3008307d307c1cfae7ea81ebf6387a51566c",
    "observations": "a0eeb982306422a034b1a68de8325d289c9ea0a1821a53cc0039c8842b4a4d2a",
    "work_order_events": "c94e3bc471b7b332defbe1fbd0bccad4321846559600070143b1248dafdcc510",
}
# 0021's purge_account: 0019's, and before emptying the user its observation text, its summaries and its assignments.
WORK_ACCOUNT_FUNCTIONS = {
    f"{SCHEMA}.purge_account(pg_catalog.uuid)": "94addc838d57d5ffcb85585aa8c53f7c0f7c03d3632e04459a2ef0c0cb61b944"}
# From 0022 (M4-8b, ADR-0012): shop creation, demonstration shops and invitations. Expressions as PostgreSQL 16 renders
# them.
SHOP_REVISION = "0022_shops_invitations"
SHOP_TABLES = ("invitations",)
SHOP_OPERATION = "create_shop"
SHOP_DEFINERS = (f"{SCHEMA}.create_shop(pg_catalog.text,pg_catalog.bool)", f"{SCHEMA}.accept_invitation(pg_catalog.text)")
SHOP_DEFINER_ALLOW_LIST = {
    ACCOUNT_ROLE: {signature: {f"{ACCOUNT_ROLE}=X/{ACCOUNT_ROLE}", f"{APP_ROLE}=X/{ACCOUNT_ROLE}"}
                   for signature in SHOP_DEFINERS}}
SHOP_TABLE_PRIVILEGES: dict[tuple[str, str], set[tuple[str, str]]] = {
    # No token_hash for the application: the token is shown once and only its hash is stored.
    (APP_ROLE, "invitations"): {("SELECT", c) for c in (
        "id", "workspace_id", "role", "created_by", "created_at", "expires_at", "revoked_at", "accepted_by",
        "accepted_at")} | {("INSERT", c) for c in ("workspace_id", "token_hash", "created_by")} | {("UPDATE", "revoked_at")},
    (ACCOUNT_ROLE, "invitations"): {("SELECT", c) for c in (
        "id", "workspace_id", "token_hash", "expires_at", "revoked_at", "accepted_by")} | {("UPDATE", "accepted_by")},
    (ACCOUNT_ROLE, "workspaces"): ACCOUNT_TABLE_PRIVILEGES[ACCOUNT_ROLE, "workspaces"]
    | {("SELECT", "synthetic"), ("SELECT", "demonstration")}
    | {("INSERT", c) for c in ("id", "kind", "name", "synthetic", "demonstration")},
    (ACCOUNT_ROLE, "memberships"): ACCOUNT_TABLE_PRIVILEGES[ACCOUNT_ROLE, "memberships"]
    | {("INSERT", c) for c in ("workspace_id", "user_id", "role")},
}
_ONE_INVITATION = "(token_hash = NULLIF(current_setting('app.invitation_hash'::text, true), ''::text))"
_WORKSPACES_EXPR = "((NULLIF(current_setting('app.workspace_ids'::text, true), ''::text))::uuid[])"


def _fixture_shop(table: str) -> str:
    """The row's workspace is a fixture shop: synthetic and not a demonstration shop."""
    return (f"(EXISTS ( SELECT 1\n   FROM {SCHEMA}.workspaces p\n  WHERE ((p.id = {table}.workspace_id) AND p.synthetic "
            "AND (NOT p.demonstration))))")


SHOP_POLICIES = {
    ("invitations", "invitations_manager_read"):
        ("SELECT", True, (APP_ROLE,), f"({_TENANT_EXPR} AND {_manager('invitations')})", None),
    ("invitations", "invitations_manager_insert"):
        ("INSERT", True, (APP_ROLE,), None, f"({_TENANT_EXPR} AND (created_by = {_ME}) AND {_manager('invitations')})"),
    ("invitations", "invitations_manager_revoke"):
        ("UPDATE", True, (APP_ROLE,),
         f"({_TENANT_EXPR} AND {_manager('invitations')} AND (revoked_at IS NULL) AND (accepted_by IS NULL))",
         f"({_TENANT_EXPR} AND {_manager('invitations')})"),
    ("invitations", "invitations_account_read"): ("SELECT", True, (ACCOUNT_ROLE,), _ONE_INVITATION, None),
    ("invitations", "invitations_account_accept"):
        ("UPDATE", True, (ACCOUNT_ROLE,), _ONE_INVITATION, f"({_ONE_INVITATION} AND (accepted_by = {_ME}))"),
    ("workspaces", "workspaces_account_create"):
        ("INSERT", True, (ACCOUNT_ROLE,), None,
         f"((kind = 'shop'::text) AND (demonstration = synthetic) AND (id = ANY {_WORKSPACES_EXPR}))"),
    ("memberships", "memberships_account_join"):
        ("INSERT", True, (ACCOUNT_ROLE,), None,
         f"((user_id = {_ME}) AND {_TENANT_EXPR} AND (((role = 'owner'::text) AND (NOT (EXISTS ( SELECT 1\n"
         f"   FROM {SCHEMA}.memberships o\n  WHERE (o.workspace_id = memberships.workspace_id))))) OR "
         f"((role = 'member'::text) AND (EXISTS ( SELECT 1\n   FROM {SCHEMA}.invitations i\n"
         f"  WHERE ((i.workspace_id = memberships.workspace_id) AND (i.accepted_by = {_ME})))))))"),
    # carvis_loader: 0015's policies narrowed to fixture shops; a real Brain scope stays readable as before.
    ("workspaces", "workspaces_loader_read"):
        ("SELECT", True, (LOADER_ROLE,), "(synthetic AND (kind = 'shop'::text) AND (NOT demonstration))", None),
    ("workspaces", "workspaces_loader_insert"):
        ("INSERT", True, (LOADER_ROLE,), None, "(synthetic AND (kind = 'shop'::text) AND (NOT demonstration))"),
    ("memberships", "memberships_loader_read"): ("SELECT", True, (LOADER_ROLE,), _fixture_shop("memberships"), None),
    ("memberships", "memberships_loader_insert"): ("INSERT", True, (LOADER_ROLE,), None, _fixture_shop("memberships")),
    ("brain_scopes", "brain_scopes_loader_read"):
        ("SELECT", True, (LOADER_ROLE,), f"((NOT synthetic) OR {_fixture_shop('brain_scopes')})", None),
    ("brain_scopes", "brain_scopes_loader_insert"):
        ("INSERT", True, (LOADER_ROLE,), None,
         f"(synthetic AND (kind = 'workspace'::text) AND {_fixture_shop('brain_scopes')})"),
}
SHOP_TRIGGERS = (("invitations", "invitations_guard", "invitations_guard", 1 | 2 | 4 | 16, (), None),)
SHOP_FUNCTIONS = {
    f"{SCHEMA}.invitations_guard()": "24300c96014b6d9669fb7985973092b93a81aa2caff3adab29ec07ea029e9dd0",
    SHOP_DEFINERS[0]: "f80f7727c395efe1801c3826658fb0d4aed4eb552a27d6edcef18af736b0017c",
    SHOP_DEFINERS[1]: "2689d60952a409b089758f9b383f975a0b704b29c8e6ec3c6fbc2160d8d531a4",
}
# 0011's guard, which from 0022 also keeps ``demonstration`` (replaces its BRAIN_FUNCTIONS entry).
SHOP_SYNTHETIC_GUARD = {
    "carvis.workspaces_synthetic_immutable()": "890ba6e87633345e2c9545c53217b9815ce49cff7a6586addb3b75bee29167a6"}
SHOP_SHAPES = {"invitations": "3bc09f7755ada5b9b416e8c8bcb8a77e5d9fc5c96dc34e70eb3542721ede1696"}
SHOP_CONSTRAINTS = {"workspaces_demonstration_synthetic": "CHECK (((NOT demonstration) OR synthetic))"}
SHOP_ROUTINE_ACLS = {  # create_shop names the new shop
    f"{SCHEMA}.uuid_v7()": RETENTION_ROUTINE_ACLS[f"{SCHEMA}.uuid_v7()"] | {f"{ACCOUNT_ROLE}=X/{OWNER_ROLE}"},
}
# From 0023 (M4-8c, ADR-0012 "Synthetic shops"): the loader reads and adds a fixture shop's vehicles, snapshots, work
# orders, observations and events, and nothing elsewhere. Expressions as PostgreSQL 16 renders them.
FIXTURE_REVISION = "0023_fixture_jobs"
FIXTURE_TABLES = ("vehicles", "vehicle_snapshots", "work_orders", "observations", "work_order_events")
_WORK_ORDER_COLUMNS = ("id", "workspace_id", "vehicle_id", "vehicle_snapshot_id", "title", "reference",
                       "assignee_user_id", "status", "created_by", "created_at", "started_at", "completed_at",
                       "completed_by", "completion_summary")
_OBSERVATION_COLUMNS = ("id", "workspace_id", "work_order_id", "author_user_id", "text", "created_at", "acknowledged_by",
                        "acknowledged_at")
_EVENT_COLUMNS = ("id", "workspace_id", "work_order_id", "kind", "actor_user_id", "at", "observation_id")
FIXTURE_TABLE_PRIVILEGES: dict[tuple[str, str], set[tuple[str, str]]] = {
    # SELECT of the whole vehicle and UPDATE of a column: vehicle_snapshots_confirm locks the vehicle FOR SHARE.
    (LOADER_ROLE, "vehicles"): {("SELECT", ""), ("UPDATE", "version")} | {("INSERT", c) for c in (
        "id", "workspace_id", "year", "make", "model", "trim", "engine", "transmission", "drivetrain", "not_applicable")},
    (LOADER_ROLE, "vehicle_snapshots"): {("SELECT", c) for c in ("id", "workspace_id", "vehicle_id", "confirmed_at")}
    | {("INSERT", "vehicle_id"), ("INSERT", "vehicle_version")},
    **{(LOADER_ROLE, table): {(verb, c) for verb in ("SELECT", "INSERT") for c in columns} for table, columns in (
        ("work_orders", _WORK_ORDER_COLUMNS), ("observations", _OBSERVATION_COLUMNS),
        ("work_order_events", _EVENT_COLUMNS))},
}
_LOADED_WORK_ORDER = (
    f"({_fixture_shop('work_orders')} AND ((vehicle_snapshot_id IS NULL) OR (EXISTS ( SELECT 1\n"
    f"   FROM {SCHEMA}.vehicle_snapshots s\n  WHERE ((s.id = work_orders.vehicle_snapshot_id) AND "
    "(s.vehicle_id = work_orders.vehicle_id))))) AND (created_at <= COALESCE(started_at, created_at)) AND "
    "(COALESCE(started_at, created_at) <= COALESCE(completed_at, started_at, created_at)) AND "
    "(COALESCE(completed_at, started_at, created_at) <= now()))")
FIXTURE_POLICIES = {
    **{(table, f"{table}_loader_read"): ("SELECT", True, (LOADER_ROLE,), _fixture_shop(table), None)
       for table in FIXTURE_TABLES},
    **{(table, f"{table}_loader_insert"): ("INSERT", True, (LOADER_ROLE,), None, _fixture_shop(table))
       for table in FIXTURE_TABLES if table != "work_orders"},
    ("work_orders", "work_orders_loader_insert"): ("INSERT", True, (LOADER_ROLE,), None, _LOADED_WORK_ORDER),
    ("vehicles", "vehicles_loader_lock"): ("UPDATE", True, (LOADER_ROLE,), _fixture_shop("vehicles"), "false"),
}
FIXTURE_ROUTINE_ACLS = {  # a snapshot's ID
    f"{SCHEMA}.uuid_v7()": SHOP_ROUTINE_ACLS[f"{SCHEMA}.uuid_v7()"] | {f"{LOADER_ROLE}=X/{OWNER_ROLE}"},
}
# The guard of 0023: before every other row trigger (name order) and the insert policy, it refuses a loader row whose
# shop is not a fixture shop, so no other trigger can answer for a real or demonstration shop. Same row shape as
# CONVERSATION_TRIGGERS; tgtype ROW 1, BEFORE 2, INSERT 4.
FIXTURE_GUARD = f"{SCHEMA}.loader_fixture_only()"
FIXTURE_TRIGGERS = tuple((table, "loader_fixture_only", "loader_fixture_only", 1 | 2 | 4, (), None)
                         for table in FIXTURE_TABLES)
FIXTURE_FUNCTIONS = {FIXTURE_GUARD: "19854dd2728871235e3bae2c80d389c6d97428fa43b80035b5a9f23524e40d22"}  # as BRAIN_FUNCTIONS
# From 0024 (VC-4a, ADR-0013 M3, M8 and §4): voice sessions, the delivery and warning state of a turn, and the routing
# audit. Expressions as PostgreSQL renders them.
VOICE_REVISION = "0024_voice_sessions"
VOICE_TABLES = ("voice_sessions",)
VOICE_TURN_COLUMNS = ("resolved_question", "delivery", "delivery_segment", "delivery_segments", "warning",
                      "warning_noticed")
_DELIVERY_COLUMNS = VOICE_TURN_COLUMNS[1:]
VOICE_AUDIT_COLUMNS = ("turn_id", "intent", "route", "model", "model_version", "schema_result", "grounding_result",
                       "guard_result", "fallback", "inherited_slots", "confidence_bucket", "phrase", "outcome", "elapsed_ms")
VOICE_TABLE_PRIVILEGES: dict[tuple[str, str], set[tuple[str, str]]] = {
    (APP_ROLE, "voice_sessions"): {("SELECT", ""), ("DELETE", ""), ("UPDATE", "last_activity_at")}
    | {("INSERT", c) for c in ("id", "workspace_id", "user_id", "conversation_id")},
    (MAINTENANCE_ROLE, "voice_sessions"): {("SELECT", "id"), ("SELECT", "last_activity_at"), ("DELETE", "")},
    # The app may change only how a turn was delivered, never its text, outcome or evidence.
    (APP_ROLE, "turns"): EXACT_TABLE_PRIVILEGES[APP_ROLE, "turns"] | {("UPDATE", c) for c in _DELIVERY_COLUMNS},
    (MAINTENANCE_ROLE, "turns"): ACCOUNT_TABLE_PRIVILEGES[MAINTENANCE_ROLE, "turns"] | {("UPDATE", "resolved_question")},
    (APP_ROLE, "audit_events"): RETENTION_TABLE_PRIVILEGES[APP_ROLE, "audit_events"]
    | {("INSERT", c) for c in VOICE_AUDIT_COLUMNS},
}
_OWN_SESSION = f"({_TENANT_EXPR} AND {_USER_EXPR})"
_SESSION_DUE = "(last_activity_at < (now() - '23:00:00'::interval))"
_OWN_TURN = (f"({_TENANT_EXPR} AND (EXISTS ( SELECT 1\n   FROM {SCHEMA}.conversations parent\n  WHERE ((parent.id = "
             "turns.conversation_id) AND (parent.workspace_id = turns.workspace_id) AND (parent.user_id = "
             "(NULLIF(current_setting('app.user_id'::text, true), ''::text))::uuid)))))")
VOICE_POLICIES = {
    ("voice_sessions", "voice_sessions_owner_read"): ("SELECT", True, (APP_ROLE,), _OWN_SESSION, None),
    ("voice_sessions", "voice_sessions_owner_insert"):
        ("INSERT", True, (APP_ROLE,), None,
         f"({_TENANT_EXPR} AND {_USER_EXPR} AND (EXISTS ( SELECT 1\n   FROM ({SCHEMA}.calls k\n     JOIN {SCHEMA}.conversations c "
         "ON (((c.id = k.conversation_id) AND (c.workspace_id = k.workspace_id))))\n  WHERE ((k.id = voice_sessions.id) "
         "AND (k.workspace_id = voice_sessions.workspace_id) AND (k.conversation_id = voice_sessions.conversation_id) "
         "AND (c.user_id = voice_sessions.user_id) AND (k.vapi_call_id IS NULL) AND (k.bind_nonce_hash IS NULL)))))"),
    ("voice_sessions", "voice_sessions_owner_touch"): ("UPDATE", True, (APP_ROLE,), _OWN_SESSION, _OWN_SESSION),
    ("voice_sessions", "voice_sessions_owner_delete"): ("DELETE", True, (APP_ROLE,), _OWN_SESSION, None),
    ("voice_sessions", "voice_sessions_purge_read"): ("SELECT", True, (MAINTENANCE_ROLE,), _SESSION_DUE, None),
    ("voice_sessions", "voice_sessions_purge_delete"): ("DELETE", True, (MAINTENANCE_ROLE,), _SESSION_DUE, None),
    ("turns", "turns_owner_delivery"): ("UPDATE", True, (APP_ROLE,), _OWN_TURN, _OWN_TURN),
    # Replaces 0013's: the resolved question is turn text too (cleared at 88 days).
    ("turns", "turns_purge_clear"):
        ("UPDATE", True, (MAINTENANCE_ROLE,),
         "((created_at < (now() - '2112:00:00'::interval)) AND ((question_text IS NOT NULL) OR (answer_text IS NOT NULL) "
         "OR (resolved_question IS NOT NULL)))",
         "((question_text IS NULL) AND (answer_text IS NULL) AND (resolved_question IS NULL))"),
    ("audit_events", "audit_events_voice_insert"):
        ("INSERT", True, (APP_ROLE,), None, f"((action = 'voice_routing'::text) AND {_TENANT_EXPR})"),
}
# The same row shape as CONVERSATION_TRIGGERS; tgtype ROW 1, BEFORE 2, UPDATE 16, only UPDATE OF warning.
VOICE_TRIGGERS = (("turns", "turns_warning_guard", "turns_warning_guard", 1 | 2 | 16, ("warning",), None),)
VOICE_FUNCTIONS = {f"{SCHEMA}.turns_warning_guard()": "569da38768814445d1cadcf09ce044f1f7f9702d63ba07cf277d0bb6f8961a4b"}
# The two older functions 0024 replaces, pinned from 0024 on: the purge also clears resolved_question and deletes voice
# sessions; the admit trigger proves a voice_routing row's call and turn.
VOICE_REPLACED_FUNCTIONS = {
    f"{SCHEMA}.purge_expired()": "d78def4bd367402e9d48a12105b8d4a330ac969a474e4df95a43757ed8d82aa2",
    f"{SCHEMA}.audit_events_admit()": "984999c3be0f8832c19413b6cab5d0f9c018777c305fa6802e1c17a5705bb233"}
# As DECISION_SHAPES: the new table, and audit_events with its voice columns and the constraints that keep text out.
VOICE_SHAPES = {"voice_sessions": "a7a82813865fdd213cf027c120cca888a71df6ac6384da2e217a6f2c5de7b6d1",
                "audit_events": "5f48d65a080eb53e29e6c33b7ff6968b070be18e5afdbb4b7bd055d7f364627c"}
VOICE_CONSTRAINTS = {
    "turns_resolved_question_value": "CHECK ((((char_length(resolved_question) >= 1) AND (char_length(resolved_question) "
                                     "<= 2000)) AND (resolved_question ~ '[^[:space:]]'::text)))",
    "turns_delivery_value": "CHECK ((delivery = ANY (ARRAY['complete'::text, 'interrupted'::text])))",
    "turns_delivery_shape": "CHECK (\nCASE delivery\n    WHEN 'complete'::text THEN (((delivery_segments >= 1) AND "
                            "(delivery_segments <= 1000)) AND (delivery_segment = delivery_segments))\n    WHEN "
                            "'interrupted'::text THEN (((delivery_segments >= 1) AND (delivery_segments <= 1000)) AND "
                            "((delivery_segment >= 1) AND (delivery_segment <= delivery_segments)))\n    ELSE "
                            "((delivery_segment IS NULL) AND (delivery_segments IS NULL))\nEND)",
    "turns_warning_value": "CHECK ((warning = ANY (ARRAY['generated'::text, 'partial'::text, 'played'::text, "
                           "'acknowledged'::text])))",
    "turns_warning_noticed": "CHECK (((NOT warning_noticed) OR (warning = ANY (ARRAY['generated'::text, "
                             "'partial'::text]))))",
}
_VOICE_TRIGGER_KEYS = {entry[:2] for entry in VOICE_TRIGGERS}
# M2 B7a-2: the application sees the newest head, and the decisions about the records that it sees.
DECISION_POLICIES = {
    ("brain_updates", "brain_updates_read"): ("SELECT", True, (APP_ROLE,), _VERIFIED_EXPR, None),
    ("brain_decisions", "brain_decisions_read"):
        ("SELECT", True, (APP_ROLE,), _parent_visible("brain_decisions", "evidence_records", "record_id"), None),
    **{(table, f"{table}_decider_read"): ("SELECT", True, (PUBLISHER_ROLE, REVIEWER_ROLE), "true", None)
       for table in (*BRAIN_TABLES, *DECISION_TABLES)},
    ("brain_updates", "brain_updates_decider_insert"):
        ("INSERT", True, (PUBLISHER_ROLE, REVIEWER_ROLE), None, "true"),
    **{(table, f"{table}_keeper_read"): ("SELECT", True, (KEEPER_ROLE,), "true", None) for table in _KEEPER_READS},
    **{(table, f"{table}_keeper_insert"): ("INSERT", True, (KEEPER_ROLE,), None, "true")
       for table in DECISION_TABLES[1:]},
}
# As BRAIN_FUNCTIONS, for 0016; and SHA-256 over every column (type, NOT NULL, default or generation expression) and
# constraint of a table, as PostgreSQL 16 renders them.
DECISION_FUNCTIONS = {
    f"{SCHEMA}.brain_update_plan(pg_catalog.text)": "900bcf9888addc0f7f5c7173f683da029bf5bfb9b404e31cd2884e222966cdbf",
    f"{SCHEMA}.brain_updates_admit()": "01e10eddaf3607dc470e93a8c3d8d121b944378927efbbd5614e20edb177f1c5",
    f"{SCHEMA}.evidence_records_complete()": "b365d771c07b1c13f04fa9ff048f128c93ba45db8c0097aa71dc10a6c43fad5b",
    f"{SCHEMA}.brain_updates_record()": "a5c7479b49769e08815c85041757c27d5eb4e87dc62969396a4a3397a1fcd9f9",
}
DECISION_SHAPES = {
    "brain_updates": "8a5a48914864bc35dea475ae4a6d5d3ebaed6ca31af13e11cfbfc26a07bfb9e2",
    "brain_decisions": "9752938b953020bb8f493448a0a4ad06ce376e512e9e32bdd2341c731b738d31",
    "brain_ended_documents": "75f907a1aa964b57b930c986eee7602758848de3aeb6b704941319c8a3d8df36",
    "source_rights": "d6461d92ea2d8d1c9349b183f88964be8e03de1165105b25ce9ed92f1724fdfd",  # with ``source_rights_one_row``
    "source_documents": "7c2ec268907c5c02801fdc3d9097512ffd91742199e432940f1ced2167905a2d",  # with ``source_documents_rights``
}
# From 0018 (M2 source removal), while one of its functions exists: the erasure of an ended document. Nobody may execute
# them; the triggers call them.
ERASED_CONTENT = f"{SCHEMA}.brain_erased(pg_catalog.text)"
ERASURE_FUNCTIONS = (ERASED_CONTENT, f"{SCHEMA}.brain_erase_guard()", f"{SCHEMA}.brain_source_admit()",
                     f"{SCHEMA}.brain_ended_documents_erase()", f"{SCHEMA}.brain_erase(pg_catalog.uuid)")
ERASURE_DEFINER_ALLOW_LIST = {KEEPER_ROLE: {signature: {f"{KEEPER_ROLE}=X/{KEEPER_ROLE}"} for signature in ERASURE_FUNCTIONS}}
ERASABLE_TABLES = ("source_documents", "document_revisions", "source_fragments", "evidence_records")
# The rows of these four tables are still never deleted; an UPDATE meets the erasure guard, an INSERT the ended check.
ERASURE_TRIGGERS = (
    *((table, f"{table}_immutable", "brain_immutable", 1 | 2 | 8, (), None) for table in ERASABLE_TABLES),
    *((table, f"{table}_erase", "brain_erase_guard", 1 | 2 | 16, (), None) for table in ERASABLE_TABLES),
    *((table, f"{table}_not_ended", "brain_source_admit", 1 | 2 | 4, (), None) for table in ERASABLE_TABLES),
    ("brain_ended_documents", "brain_ended_documents_erase", "brain_ended_documents_erase", 1 | 4, (), None),
)
# The keeper erases: it must see and may change every row of what it erases (the function also checks this at run time).
ERASURE_POLICIES = {
    **{(table, f"{table}_keeper_erase"): ("UPDATE", True, (KEEPER_ROLE,), "true", "true") for table in ERASABLE_TABLES},
    **{(table, f"{table}_keeper_read"): ("SELECT", True, (KEEPER_ROLE,), "true", None)
       for table in ("source_fragments", "evidence_references", "turns")},
    ("turns", "turns_keeper_erase"): ("UPDATE", True, (KEEPER_ROLE,), "true", "(answer_text IS NULL)"),
}
ERASURE_TABLE_PRIVILEGES: dict[tuple[str, str], set[tuple[str, str]]] = {
    (KEEPER_ROLE, "source_documents"): {("SELECT", "")} | {("UPDATE", c) for c in ("title", "publisher", "provenance")},
    (KEEPER_ROLE, "document_revisions"): {("SELECT", ""), ("UPDATE", "label")},
    (KEEPER_ROLE, "source_fragments"): {("SELECT", "")} | {("UPDATE", c) for c in ("original_text", "section", "locator")},
    (KEEPER_ROLE, "evidence_references"): {("SELECT", "turn_id"), ("SELECT", "evidence_id")},
    (KEEPER_ROLE, "turns"): {("SELECT", "id"), ("UPDATE", "answer_text")},
}
# Without ``source_documents_synthetic_only``, and with the erasable columns NULL-able (as DECISION_SHAPES).
ERASURE_SHAPES = {"source_documents": "c0d13e9d51e34ec7072f3507a4cc56a9902aab1059e91b3a226370d1b886cde3"}
# As BRAIN_FUNCTIONS, for 0018.
ERASURE_FUNCTION_DIGESTS = {
    ERASED_CONTENT: "13f199135edd7c92621036f97cd63787de8160cfd2578f0e6fb74930953e5bb6",
    f"{SCHEMA}.brain_erase_guard()": "5c21ebd775d58e38d0deabdfc698133949343b9caa5c0a6872bff31ce8dd924c",
    f"{SCHEMA}.brain_source_admit()": "00bfd226d4afc8a0cf64e6d733f46df2147c3ce6ea9e4ad7a5c8ee6d6411d542",
    f"{SCHEMA}.brain_ended_documents_erase()": "3603a0c0f9a70d9fa94b480e198a225a71c59c9eba833fb79f40a1566ce2acf3",
    f"{SCHEMA}.brain_erase(pg_catalog.uuid)": "b0cebc4e1ddd48c57d1d0cd775a3c836f17d811ecb2d81653252343bd526e27d",
}
# table -> ``pg_get_triggerdef`` of its deferred owner check, and the one function (as in BRAIN_FUNCTIONS).
OWNER_TRIGGERS = {
    "workspaces": f"CREATE CONSTRAINT TRIGGER workspaces_owner_presence AFTER INSERT ON {SCHEMA}.workspaces DEFERRABLE "
                  "INITIALLY DEFERRED FOR EACH ROW WHEN ((new.kind = 'shop'::text)) EXECUTE FUNCTION "
                  f"{SCHEMA}.shop_owner_presence()",
    "memberships": f"CREATE CONSTRAINT TRIGGER memberships_owner_presence AFTER DELETE OR UPDATE ON {SCHEMA}.memberships "
                   f"DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION {SCHEMA}.shop_owner_presence()",
}
OWNER_FUNCTIONS = {
    f"{SCHEMA}.shop_owner_presence()": "e012a72c8e86f9b62430bbcfffb2125d96e8fb39020218b5def549d3e5f07a0f",
}
_POLICY_COMMANDS = {"*": "ALL", "r": "SELECT", "a": "INSERT", "w": "UPDATE", "d": "DELETE"}
OPERATION_CHECK = "idempotency_keys_operation"
_OPERATION_VALUE = re.compile(r"'([a-z0-9_]+)'::text")
ELEVATED = ("rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls", "rolcanlogin")
NOT_ARRAY = ("NOT (t.typelem <> 0 AND t.typsubscript = "
             "'pg_catalog.array_subscript_handler'::pg_catalog.regproc)")
# The only accepted definer search_path: catalogs first, pg_temp last, nothing caller-writable.
PINNED_SEARCH_PATH = "search_path=pg_catalog, pg_temp"
# Routine signature as "schema.name(schema.type,...)", every part read from the catalogs, so the
# caller's search_path changes nothing (``regprocedure`` output and ``oidvectortypes`` both drop a
# schema that is on the path).
SIGNATURE = ("n.nspname || '.' || p.proname || '(' || COALESCE(("
             "SELECT pg_catalog.string_agg(tn.nspname || '.' || t.typname, ',' ORDER BY a.ord) "
             "FROM pg_catalog.unnest(p.proargtypes::pg_catalog.oid[]) WITH ORDINALITY AS a(typ, ord) "
             "JOIN pg_catalog.pg_type t ON t.oid = a.typ JOIN pg_catalog.pg_namespace tn ON tn.oid = t.typnamespace"
             "), '') || ')'")
PRIVILEGE_NAMES = {"SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"}


def _rows(connection: Connection, sql: str, **params) -> list:
    return list(connection.execute(text(sql), params).all())


@contextmanager
def _catalog_search_path(connection: Connection) -> Iterator[None]:
    """Only ``pg_catalog`` on the path while expressions are rendered (transaction-local), then the caller's path. On
    an error the transaction is aborted, which restores the path by itself."""
    previous = _rows(connection, "SELECT pg_catalog.current_setting('search_path')")[0][0]
    _rows(connection, "SELECT pg_catalog.set_config('search_path', 'pg_catalog, pg_temp', true)")
    yield
    _rows(connection, "SELECT pg_catalog.set_config('search_path', :p, true)", p=previous)


def operation_check_definition(connection: Connection) -> str | None:
    """``pg_get_constraintdef`` of ``idempotency_keys_operation``, or None if it does not exist."""
    with _catalog_search_path(connection):
        rows = _rows(connection, """
            SELECT pg_catalog.pg_get_constraintdef(k.oid) FROM pg_catalog.pg_constraint k
            JOIN pg_catalog.pg_class c ON c.oid = k.conrelid JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = 'idempotency_keys' AND k.conname = :name AND k.contype = 'c'""",
                     schema=SCHEMA, name=OPERATION_CHECK)
    return rows[0][0] if rows else None


def operation_check_values(definition: str | None) -> list[str] | None:
    """The operations the CHECK allows, in order; None unless the definition is exactly the canonical rendering of
    ``CHECK (operation IN (...))`` (so a ``NOT VALID`` or any other condition is refused, never half-read)."""
    if definition is None:
        return None
    values = _OPERATION_VALUE.findall(definition)
    canonical = "CHECK ((operation = ANY (ARRAY[" + ", ".join(f"'{v}'::text" for v in values) + "])))"
    return values if values and definition == canonical else None


def _revisions(connection: Connection, revision: str | None) -> set[str]:
    """The revision a migration passes, or the recorded one; empty when none is recorded."""
    if revision is not None:
        return {revision}
    # Catalog joins, not to_regclass: that needs USAGE on the schema.
    if not _tables(connection, [VERSION_TABLE], schema=METADATA_SCHEMA):
        return set()
    return {row[0] for row in _rows(connection, f"SELECT version_num FROM {METADATA_SCHEMA}.{VERSION_TABLE}")}


def _transcripts_are_isolated(connection: Connection, revisions: set[str]) -> bool:
    """Whether 0010's read model is required: at every revision that is not in :data:`BEFORE_N8` (see the module text)."""
    if revisions:
        return not revisions <= set(BEFORE_N8)
    return bool(_tables(connection, ["conversations", "calls", "turns", "webhook_events"]))


def _tables(connection: Connection, names: Iterable[str], schema: str = SCHEMA) -> set[str]:
    return {row[0] for row in _rows(connection, """
            SELECT c.relname FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = ANY(:tables) AND c.relkind = 'r'""",
                                    schema=schema, tables=list(names))}


def violations(connection: Connection, migration_login: str | None = None, revision: str | None = None) -> list[str]:
    """``migration_login`` is the only role allowed to hold the PostgreSQL 16 automatic ADMIN-only
    membership in a definer owner (doc 04); ``None`` allows no member at all. ``revision`` is for a migration, which
    passes the one it is going to; everybody else leaves it out, and the recorded one is read (so the caller needs
    SELECT on the version table; without it this raises)."""
    revisions = _revisions(connection, revision)
    isolated = _transcripts_are_isolated(connection, revisions)
    if revisions and revisions <= set(BEFORE_MODEL):  # no model to check yet, only that nothing of it is there
        return [f"unexpected_role:{row[0]}" for row in _rows(
            connection, "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1",
            r=[BOOTSTRAP_ROLE, PROVISIONER_ROLE, CASCADE_ROLE, RESOLVER_ROLE, MAINTENANCE_ROLE, LOADER_ROLE,
               *DECISION_ROLES, ACCOUNT_ROLE])]
    resolver = isolated and _any_of(connection, RESOLVER_ROLE, "resolve_call")
    retention = isolated and _any_of(connection, MAINTENANCE_ROLE, "purge_expired", "audit_events")
    loader = isolated and _any_of(connection, LOADER_ROLE, "shop_owner_presence")
    decisions = isolated and (any(_any_of(connection, role, "brain_update_plan") for role in DECISION_ROLES)
                              or bool(_tables(connection, DECISION_TABLES)))
    account = isolated and (_any_of(connection, ACCOUNT_ROLE, "request_account_deletion")
                            or bool(_columns(connection, "users", ("delete_after",))))
    profile = account and _profile(connection, revisions)
    work = profile and _work(connection, revisions)
    shops = work and _shops(connection, revisions)
    fixtures = shops and _fixtures(connection, revisions)
    voice = fixtures and _voice(connection, revisions)
    erasure = decisions and bool(_rows(
        connection, "SELECT 1 FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = :schema AND p.proname = ANY(:f)", schema=SCHEMA,
        f=[signature.split(".", 1)[1].split("(")[0] for signature in ERASURE_FUNCTIONS]))
    # The definer owners, the loader and the deciding roles, whose whole access is checked below, and the roles that must
    # exist.
    limited_roles = tuple(role for role, there in (
        (CASCADE_ROLE, isolated), (RESOLVER_ROLE, resolver), (MAINTENANCE_ROLE, retention),
        (LOADER_ROLE, loader), *((role, decisions) for role in DECISION_ROLES), (ACCOUNT_ROLE, account)) if there)
    checked_roles = (*CHECKED_ROLES, *limited_roles)
    definer_owners = {**DEFINER_ALLOW_LIST, **(N8_DEFINER_ALLOW_LIST if isolated else {}),
                      **(RESOLVER_DEFINER_ALLOW_LIST if resolver else {}),
                      **(RETENTION_DEFINER_ALLOW_LIST if retention else {}),
                      **(DECISION_DEFINER_ALLOW_LIST if decisions else {}),
                      **(ACCOUNT_DEFINER_ALLOW_LIST if account else {})}
    if erasure:
        definer_owners[KEEPER_ROLE] = {**definer_owners[KEEPER_ROLE], **ERASURE_DEFINER_ALLOW_LIST[KEEPER_ROLE]}
    if account:
        definer_owners[MAINTENANCE_ROLE] = {**definer_owners.get(MAINTENANCE_ROLE, {}), **ACCOUNT_MAINTENANCE_ROUTINES}
    if work:
        definer_owners[ACCOUNT_ROLE] = {**definer_owners[ACCOUNT_ROLE], **WORK_DEFINER_ALLOW_LIST[ACCOUNT_ROLE]}
    if shops:
        definer_owners[ACCOUNT_ROLE] = {**definer_owners[ACCOUNT_ROLE], **SHOP_DEFINER_ALLOW_LIST[ACCOUNT_ROLE]}
    definers = {signature: (owner, acl) for owner, routines in definer_owners.items()
                for signature, acl in routines.items()}
    found: list[str] = []
    if not isolated:
        found.extend(f"unexpected_role:{row[0]}" for row in _rows(
            connection, "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r)",
            r=[CASCADE_ROLE, RESOLVER_ROLE, MAINTENANCE_ROLE, LOADER_ROLE, *DECISION_ROLES, ACCOUNT_ROLE]))
    schemas = [SCHEMA, METADATA_SCHEMA]
    issuers = list(ISSUER_ROLES)

    # RLS enabled and forced.
    for name, enabled, forced in _rows(connection, """
            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
            FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relkind IN ('r', 'p')
              AND (c.relname = ANY(:identity) OR EXISTS (
                   SELECT 1 FROM pg_catalog.pg_attribute a WHERE a.attrelid = c.oid
                   AND a.attname = 'workspace_id' AND NOT a.attisdropped))""",
                                       schema=SCHEMA, identity=[*IDENTITY_TABLES, *BRAIN_TABLES, *DECISION_TABLES]):
        if not (enabled and forced):
            found.append(f"rls_not_forced:{name}")

    # Role attributes, memberships held and ownership.
    for role in checked_roles:
        rows = _rows(connection, f"SELECT {', '.join(ELEVATED)} FROM pg_catalog.pg_roles WHERE rolname = :r", r=role)
        if not rows:
            found.append(f"role_missing:{role}")
            continue
        for attribute, value in zip(ELEVATED, rows[0]):
            if value:
                found.append(f"role_attribute:{role}:{attribute}")
        if _rows(connection, "SELECT 1 FROM pg_catalog.pg_auth_members m JOIN pg_catalog.pg_roles r "
                             "ON r.oid = m.member WHERE r.rolname = :r", r=role):
            found.append(f"role_member_of_another:{role}")
    # Ownership of any object class in any database, from pg_shdepend owner entries (deptype 'o'),
    # which PostgreSQL records for every object owned by a non-pinned role: relations, types,
    # routines, schemas, default ACLs, the database itself (dbid 0) and the rest. A definer owner may
    # own its allow-listed routines and its own default ACLs (0003) in this database; nothing else.
    for role in checked_roles:
        for catalog, here, signature in _rows(connection, f"""
                SELECT (SELECT k.relname FROM pg_catalog.pg_class k WHERE k.oid = d.classid),
                       d.dbid = (SELECT db.oid FROM pg_catalog.pg_database db
                                 WHERE db.datname = pg_catalog.current_database()),
                       (SELECT {SIGNATURE} FROM pg_catalog.pg_proc p
                        JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                        WHERE d.classid = 'pg_catalog.pg_proc'::pg_catalog.regclass AND p.oid = d.objid)
                FROM pg_catalog.pg_shdepend d JOIN pg_catalog.pg_roles r ON r.oid = d.refobjid
                WHERE d.refclassid = 'pg_catalog.pg_authid'::pg_catalog.regclass AND d.deptype = 'o'
                  AND r.rolname = :r""", r=role):
            if role in definer_owners and here and (
                    catalog == "pg_default_acl" or (catalog == "pg_proc" and signature in definer_owners[role])):
                continue
            found.append(f"role_owns:{role}:{catalog}" + (f":{signature}" if here and signature else ""))

    # Effective CREATE (PUBLIC and inherited grants included) on both CARVIS schemas and the database. A missing role is
    # already reported, and has_*_privilege raises for one.
    for role in checked_roles:
        if f"role_missing:{role}" in found:
            continue
        for schema in schemas:
            if _rows(connection, "SELECT 1 WHERE pg_catalog.has_schema_privilege(:r, :s, 'CREATE')", r=role, s=schema):
                found.append(f"role_create:{role}:{schema}")
        if _rows(connection, "SELECT 1 WHERE pg_catalog.has_database_privilege(:r, "
                             "pg_catalog.current_database(), 'CREATE')", r=role):
            found.append(f"role_create:{role}:database")

    # Grant options held by a checked role on anything in the CARVIS schemas or on the database.
    option_queries = {
        "database": "SELECT d.datname FROM pg_catalog.pg_database d, pg_catalog.aclexplode(d.datacl) a "
                    "WHERE d.datname = pg_catalog.current_database() AND a.grantee = :g AND a.is_grantable",
        "schema": "SELECT n.nspname FROM pg_catalog.pg_namespace n, pg_catalog.aclexplode(n.nspacl) a "
                  "WHERE n.nspname = ANY(:schemas) AND a.grantee = :g AND a.is_grantable",
        "relation": "SELECT n.nspname || '.' || c.relname FROM pg_catalog.pg_class c "
                    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace, pg_catalog.aclexplode(c.relacl) a "
                    "WHERE n.nspname = ANY(:schemas) AND a.grantee = :g AND a.is_grantable",
        "column": "SELECT n.nspname || '.' || c.relname || '.' || t.attname FROM pg_catalog.pg_attribute t "
                  "JOIN pg_catalog.pg_class c ON c.oid = t.attrelid JOIN pg_catalog.pg_namespace n "
                  "ON n.oid = c.relnamespace, pg_catalog.aclexplode(t.attacl) a "
                  "WHERE n.nspname = ANY(:schemas) AND a.grantee = :g AND a.is_grantable",
        "routine": f"SELECT {SIGNATURE} FROM pg_catalog.pg_proc p "
                   "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace, pg_catalog.aclexplode(p.proacl) a "
                   "WHERE n.nspname = ANY(:schemas) AND a.grantee = :g AND a.is_grantable",
        "type": "SELECT n.nspname || '.' || t.typname FROM pg_catalog.pg_type t "
                "JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace, pg_catalog.aclexplode(t.typacl) a "
                "WHERE n.nspname = ANY(:schemas) AND a.grantee = :g AND a.is_grantable",
    }
    for role in checked_roles:
        oid = _rows(connection, "SELECT oid FROM pg_catalog.pg_roles WHERE rolname = :r", r=role)
        if not oid:
            continue
        for kind, sql in option_queries.items():
            for (name,) in _rows(connection, sql, g=oid[0][0], schemas=schemas):
                found.append(f"grant_option:{kind}:{role}:{name}")

    # PUBLIC or issuer entries anywhere in the CARVIS schemas; NULL ACLs on routines and types.
    grantees = """(SELECT 0::oid UNION ALL SELECT oid FROM pg_catalog.pg_roles WHERE rolname = ANY(:issuers))"""
    acl_queries = {
        "schema": "SELECT n.nspname FROM pg_catalog.pg_namespace n, pg_catalog.aclexplode(n.nspacl) a "
                  f"WHERE n.nspname = ANY(:schemas) AND a.grantee IN {grantees}",
        "relation": "SELECT n.nspname || '.' || c.relname FROM pg_catalog.pg_class c "
                    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace, pg_catalog.aclexplode(c.relacl) a "
                    f"WHERE n.nspname = ANY(:schemas) AND a.grantee IN {grantees}",
        "column": "SELECT n.nspname || '.' || c.relname || '.' || t.attname FROM pg_catalog.pg_attribute t "
                  "JOIN pg_catalog.pg_class c ON c.oid = t.attrelid JOIN pg_catalog.pg_namespace n "
                  "ON n.oid = c.relnamespace, pg_catalog.aclexplode(t.attacl) a "
                  f"WHERE n.nspname = ANY(:schemas) AND a.grantee IN {grantees}",
        "routine": f"SELECT {SIGNATURE} FROM pg_catalog.pg_proc p "
                   "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace, pg_catalog.aclexplode(p.proacl) a "
                   f"WHERE n.nspname = ANY(:schemas) AND a.grantee IN {grantees}",
        "type": "SELECT n.nspname || '.' || t.typname FROM pg_catalog.pg_type t "
                "JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace, pg_catalog.aclexplode(t.typacl) a "
                f"WHERE n.nspname = ANY(:schemas) AND a.grantee IN {grantees}",
        "routine_null_acl": f"SELECT {SIGNATURE} FROM pg_catalog.pg_proc p "
                            "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
                            "WHERE n.nspname = ANY(:schemas) AND p.proacl IS NULL",
        "type_null_acl": "SELECT n.nspname || '.' || t.typname FROM pg_catalog.pg_type t "
                         "JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace "
                         f"WHERE n.nspname = ANY(:schemas) AND {NOT_ARRAY} AND t.typacl IS NULL",
    }
    for kind, sql in acl_queries.items():
        for (name,) in _rows(connection, sql, schemas=schemas, issuers=issuers):
            found.append(f"public_or_issuer_{kind}:{name}")

    # SECURITY DEFINER routines.
    for signature, config, owner, owner_super, acl in _rows(connection, f"""
            SELECT {SIGNATURE}, p.proconfig, r.rolname, r.rolsuper,
                   ARRAY(SELECT pg_catalog.unnest(p.proacl)::text ORDER BY 1)
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
            JOIN pg_catalog.pg_roles r ON r.oid = p.proowner
            WHERE n.nspname = ANY(:schemas) AND p.prosecdef""", schemas=schemas):
        if signature not in definers:
            found.append(f"definer_not_allowed:{signature}")
            continue
        if set(acl or []) != definers[signature][1]:
            found.append(f"definer_acl:{signature}")
        if PINNED_SEARCH_PATH not in (config or []):
            found.append(f"definer_search_path:{signature}")
        if owner_super or _rows(connection, "SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_roles r "
                                            "ON r.oid = c.relowner WHERE r.rolname = :r", r=owner):
            found.append(f"definer_owner:{signature}")
    # Allow-listed definers must stay SECURITY DEFINER and owned by their own definer owner, and must exist
    # whenever the identity tables do (the provisioning path and the archive cascade depend on them).
    allow_listed = {row[0]: row[1:] for row in _rows(connection, f"""
            SELECT {SIGNATURE}, p.prosecdef, r.rolname
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
            JOIN pg_catalog.pg_roles r ON r.oid = p.proowner WHERE n.nspname = ANY(:schemas)""", schemas=schemas)
                    if row[0] in definers}
    tables_present = bool(_rows(connection, """
            SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = ANY(:tables)""", schema=SCHEMA, tables=list(IDENTITY_TABLES)))
    for signature, (definer_owner, _) in definers.items():
        if signature not in allow_listed:
            if tables_present:
                found.append(f"definer_missing:{signature}")
            continue
        secdef, owner = allow_listed[signature]
        if not secdef:
            found.append(f"definer_not_definer:{signature}")
        if owner != definer_owner:
            found.append(f"definer_owner:{signature}")
    garage_present = bool(_rows(connection, """
            SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = 'vehicles' AND c.relkind = 'r'""", schema=SCHEMA))
    brain = _tables(connection, BRAIN_TABLES)
    routine_acls = {**EXACT_ROUTINE_ACLS, **(GARAGE_ROUTINE_ACLS if garage_present else {}),
                    **(BRAIN_ROUTINE_ACLS if "brain_scopes" in brain else {}),
                    **(RETENTION_ROUTINE_ACLS if retention else {}),
                    **(LOADER_ROUTINE_ACLS if loader else {}),
                    **(SHOP_ROUTINE_ACLS if shops else {}),
                    **(FIXTURE_ROUTINE_ACLS if fixtures else {})}
    for signature, expected in routine_acls.items():
        # Matched through the catalog (to_regprocedure needs USAGE on the schema).
        rows = _rows(connection, "SELECT ARRAY(SELECT pg_catalog.unnest(p.proacl)::text ORDER BY 1) "
                                 "FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
                                 f"WHERE n.nspname = ANY(:schemas) AND {SIGNATURE} = :s",
                     s=signature, schemas=schemas)
        if rows and set(rows[0][0] or []) != expected:
            found.append(f"routine_acl:{signature}")

    # Definer owners: only the migration login's ADMIN-only member.
    for role in definer_owners:
        members = _rows(connection, """
                SELECT mr.rolname, m.admin_option, m.inherit_option, m.set_option
                FROM pg_catalog.pg_auth_members m JOIN pg_catalog.pg_roles r ON r.oid = m.roleid
                JOIN pg_catalog.pg_roles mr ON mr.oid = m.member WHERE r.rolname = :r""", r=role)
        # Doc 04: the sole permanent member is the migration login's PostgreSQL 16 automatic grant,
        # which is ADMIN-only. Any other member, or any other option, could grant itself SET on the
        # definer owner.
        if len(members) > 1:
            found.append(f"definer_owner_members:{role}")
        for member, admin, inherit, can_set in members:
            if member != migration_login or inherit or can_set or not admin:
                found.append(f"definer_owner_member:{role}:{member}")

    # Garage invariant triggers: present and enabled ('O' origin or 'A' always; never 'D' disabled or 'R'
    # replica-only) whenever their table exists. Matched by table, function and exact event/timing/level bits.
    for table, function, event, tgtype in REQUIRED_TRIGGERS:
        if not _rows(connection, """
                SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = :schema AND c.relname = :t AND c.relkind = 'r'""", schema=SCHEMA, t=table):
            continue
        if not _rows(connection, """
                SELECT 1 FROM pg_catalog.pg_trigger g JOIN pg_catalog.pg_class c ON c.oid = g.tgrelid
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace JOIN pg_catalog.pg_proc p ON p.oid = g.tgfoid
                JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
                WHERE n.nspname = :schema AND c.relname = :t AND pn.nspname = :schema AND p.proname = :f
                  AND NOT g.tgisinternal AND g.tgenabled IN ('O', 'A') AND (g.tgtype & 63) & :bits = :bits
                  AND (g.tgtype & 1) = (:bits & 1)""",
                     schema=SCHEMA, t=table, f=function, bits=tgtype):
            found.append(f"required_trigger:{table}:{event}")

    # Conversation triggers (M2 B4): exact, and the only non-internal triggers on their tables, while the
    # conversation tables exist (revision 0007 on).
    found.extend(_conversation_trigger_violations(connection))
    found.extend(_brain_violations(connection, brain, erasure, shops))
    found.extend(_owner_violations(connection, loader))
    if decisions:
        found.extend(_decision_violations(connection, erasure))
    binding = _columns(connection, "calls", BINDING_COLUMNS)
    found.extend(f"binding_column_missing:{column}" for column in set(BINDING_COLUMNS) - binding if binding)
    found.extend(_constraint_violations(connection, "calls", "binding", BINDING_CONSTRAINTS, bool(binding)))
    commented = bool(_columns(connection, "feedback", ("comment",)))
    found.extend(_constraint_violations(connection, "feedback", "comment", COMMENT_CONSTRAINTS, commented))
    found.extend(_account_violations(connection, account, work))
    found.extend(_work_violations(connection, work))
    found.extend(_constraint_violations(connection, "workspaces", "shop", SHOP_CONSTRAINTS, shops))
    found.extend(_shop_violations(connection, shops))
    found.extend(_fixture_violations(connection, fixtures))
    found.extend(_voice_violations(connection, voice))
    # History triggers (M2 B6a): exact and exclusive on each of their tables, while that table exists.
    found.extend(_history_trigger_violations(
        connection, (*(DECISION_TRIGGERS if decisions else ()), *(ERASURE_TRIGGERS if erasure else ()))))

    # Exact privileges on the identity and tenant tables.
    present = _tables(connection, [*IDENTITY_TABLES, *TENANT_TABLES, *DECISION_TABLES, *WORK_TABLES, *SHOP_TABLES,
                                   *VOICE_TABLES]) | brain
    found.extend(_policy_violations(connection, present, {**EXACT_POLICIES,
                                                          **(N8_POLICIES if isolated else BEFORE_N8_POLICIES),
                                                          **(USERS_POLICIES if isolated else {}),
                                                          **(RESOLVER_POLICIES if resolver else {}),
                                                          **(BINDING_POLICIES if resolver and binding else {}),
                                                          **(RETENTION_POLICIES if retention else {}),
                                                          **(COMMENT_POLICIES if commented else {}),
                                                          **(LOADER_POLICIES if loader else {}),
                                                          **(DECISION_POLICIES if decisions else {}),
                                                          **(ERASURE_POLICIES if erasure else {}),
                                                          **(ACCOUNT_POLICIES if account else {}),
                                                          **(PROFILE_POLICIES if profile else {}),
                                                          **(WORK_POLICIES if work else {}),
                                                          **(SHOP_POLICIES if shops else {}),
                                                          **(FIXTURE_POLICIES if fixtures else {}),
                                                          **(VOICE_POLICIES if voice else {})}))
    if retention and "audit_events" not in present:
        found.append("audit_events_missing")
    privileges = {**EXACT_TABLE_PRIVILEGES, **({} if isolated else BEFORE_N8_TABLE_PRIVILEGES),
                  **(RESOLVER_TABLE_PRIVILEGES if resolver else {}),
                  **(RETENTION_TABLE_PRIVILEGES if retention else {}),
                  **(COMMENT_TABLE_PRIVILEGES if commented else {}),
                  **(LOADER_TABLE_PRIVILEGES if loader else {}),
                  **(DECISION_TABLE_PRIVILEGES if decisions else {}),
                  **(ERASURE_TABLE_PRIVILEGES if erasure else {}),
                  **(ACCOUNT_TABLE_PRIVILEGES if account else {}),
                  **(PROFILE_TABLE_PRIVILEGES if profile else {}),
                  **(WORK_TABLE_PRIVILEGES if work else {}),
                  **(SHOP_TABLE_PRIVILEGES if shops else {}),
                  **(FIXTURE_TABLE_PRIVILEGES if fixtures else {}),
                  **(VOICE_TABLE_PRIVILEGES if voice else {})}
    for role in limited_roles:
        found.extend(_definer_role_violations(connection, role, {table for r, table in privileges if r == role}))
    required = ({"create_feedback"} if "feedback" in present else set()) | (
        {"create_conversation"} if resolver else set()) | (set(WORK_OPERATIONS) if work else set()) | (
        {SHOP_OPERATION} if shops else set())
    if not required <= set(operation_check_values(operation_check_definition(connection)) or []):
        found.append(f"operation_check:{OPERATION_CHECK}")
    for table in sorted(present):
        held: dict[str, set[tuple[str, str]]] = {}
        for grantee, privilege, column, grantable in _rows(connection, """
                SELECT r.rolname, a.privilege_type, '', a.is_grantable FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace, pg_catalog.aclexplode(c.relacl) a
                JOIN pg_catalog.pg_roles r ON r.oid = a.grantee
                WHERE n.nspname = :schema AND c.relname = :t
                UNION ALL
                SELECT r.rolname, a.privilege_type, t.attname, a.is_grantable FROM pg_catalog.pg_attribute t
                JOIN pg_catalog.pg_class c ON c.oid = t.attrelid JOIN pg_catalog.pg_namespace n
                ON n.oid = c.relnamespace, pg_catalog.aclexplode(t.attacl) a
                JOIN pg_catalog.pg_roles r ON r.oid = a.grantee
                WHERE n.nspname = :schema AND c.relname = :t""", schema=SCHEMA, t=table):
            if grantee == OWNER_ROLE:
                continue
            # A grant option is extra authority: it never matches the (non-grantable) allow-list.
            held.setdefault(grantee, set()).add((f"{privilege} WITH GRANT OPTION" if grantable else privilege, column))
        for role in set(held) | {r for r, t in privileges if t == table}:
            expected = privileges.get((role, table), set())
            other, extra = CONDITIONAL_TABLE_PRIVILEGES.get((role, table), (None, set()))
            if other in present:
                expected = expected | extra
            if binding and (role, table) == (APP_ROLE, "calls"):
                expected = expected | BINDING_PRIVILEGES
            if held.get(role, set()) != expected:
                found.append(f"table_privileges:{role}:{table}")
    return sorted(set(found))


def _profile(connection: Connection, revisions: set[str]) -> bool:
    """Whether 0020's display-name grant and policy are required: by the revision when one is known (revision IDs begin with
    their four-digit number, so they sort), else while either is there."""
    if revisions:
        return all(revision >= PROFILE_REVISION for revision in revisions)
    return bool(_rows(connection, "SELECT 1 FROM pg_catalog.pg_policy p JOIN pg_catalog.pg_class c ON c.oid = p.polrelid "
                                  "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                                  "WHERE n.nspname = :schema AND c.relname = 'users' AND p.polname = 'users_self_update'",
                      schema=SCHEMA)
                or _rows(connection, "SELECT 1 WHERE pg_catalog.has_table_privilege(:r, :t, 'UPDATE') "
                                     "OR pg_catalog.has_any_column_privilege(:r, :t, 'UPDATE')",
                         r=APP_ROLE, t=f"{SCHEMA}.users"))


def _work(connection: Connection, revisions: set[str]) -> bool:
    """Whether 0021's work orders are required: by the revision when one is known, else while a table or function of it
    is there."""
    if revisions:
        return all(revision >= WORK_REVISION for revision in revisions)
    return bool(_tables(connection, WORK_TABLES) or set(_function_digests(connection)) & set(WORK_FUNCTIONS))


def _work_violations(connection: Connection, shipped: bool) -> list[str]:
    """M4-8a: the three tables with their shapes and exactly their triggers, and the four functions unchanged; before 0021
    none of them."""
    tables, functions = _tables(connection, WORK_TABLES), _function_digests(connection)
    if not shipped:
        return [f"work_table_unexpected:{table}" for table in sorted(tables)] + [
            f"work_function_unexpected:{signature}" for signature in sorted(set(functions) & set(WORK_FUNCTIONS))]
    found = [f"work_table_missing:{table}" for table in sorted(set(WORK_TABLES) - tables)]
    shapes = _table_shapes(connection, WORK_TABLES)
    found += [f"work_table:{table}" for table, shape in WORK_SHAPES.items() if table in tables and shapes.get(table) != shape]
    found += [f"work_function:{signature}" for signature, body in WORK_FUNCTIONS.items() if functions.get(signature) != body]
    present = _trigger_rows(connection, sorted(tables))
    expected = {(table, name): (SCHEMA, function, tgtype, when, columns)
                for table, name, function, tgtype, columns, when in WORK_TRIGGERS if table in tables}
    for key, want in sorted(expected.items()):
        actual = present.get(key)
        if actual is None:
            found.append(f"work_trigger_missing:{key[0]}:{key[1]}")
        elif (actual[0], actual[1], actual[2], actual[4], actual[5]) != want or actual[3] not in ("O", "A"):
            found.append(f"work_trigger:{key[0]}:{key[1]}")
    return found + [f"unexpected_trigger:{table}:{name}" for table, name in sorted(set(present) - set(expected))
                    if (table, name) not in _FIXTURE_TRIGGER_KEYS]  # _fixture_violations has them


def _shops(connection: Connection, revisions: set[str]) -> bool:
    """Whether 0022's shops and invitations are required: by the revision when one is known, else while the table, the
    marker or a function of it is there."""
    if revisions:
        return all(revision >= SHOP_REVISION for revision in revisions)
    return bool(_tables(connection, SHOP_TABLES) or _columns(connection, "workspaces", ("demonstration",))
                or set(_function_digests(connection)) & set(SHOP_FUNCTIONS))


def _fixtures(connection: Connection, revisions: set[str]) -> bool:
    """Whether 0023's loader access to fixture job data is required: by the revision when one is known, else while one of
    its policies is there."""
    if revisions:
        return all(revision >= FIXTURE_REVISION for revision in revisions)
    return bool(_rows(connection, "SELECT 1 FROM pg_catalog.pg_policy p JOIN pg_catalog.pg_class c ON c.oid = p.polrelid "
                                  "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                                  "WHERE n.nspname = :schema AND p.polname = ANY(:names)", schema=SCHEMA,
                      names=[name for _, name in FIXTURE_POLICIES]))


_FIXTURE_TRIGGER_KEYS = {entry[:2] for entry in FIXTURE_TRIGGERS}


def _fixture_violations(connection: Connection, shipped: bool) -> list[str]:
    """M4-8c: the loader's guard on each of the five tables, exact and enabled, and its function unchanged; before 0023
    neither of them."""
    functions = _function_digests(connection)
    present = {key: row for key, row in _trigger_rows(connection, list(FIXTURE_TABLES)).items()
               if key in _FIXTURE_TRIGGER_KEYS}
    if not shipped:
        return [f"fixture_function_unexpected:{signature}" for signature in sorted(set(functions) & set(FIXTURE_FUNCTIONS))
                ] + [f"unexpected_trigger:{table}:{name}" for table, name in sorted(present)]
    found = [f"fixture_function:{signature}" for signature, body in FIXTURE_FUNCTIONS.items()
             if functions.get(signature) != body]
    for table, name, function, tgtype, columns, when in FIXTURE_TRIGGERS:
        actual = present.get((table, name))
        if actual is None:
            found.append(f"fixture_trigger_missing:{table}:{name}")
        elif (actual[0], actual[1], actual[2], actual[4], actual[5]) != (SCHEMA, function, tgtype, when, columns) \
                or actual[3] not in ("O", "A"):
            found.append(f"fixture_trigger:{table}:{name}")
    return found


def _voice(connection: Connection, revisions: set[str]) -> bool:
    """Whether 0024's voice sessions, turn delivery and voice audit are required: by the revision when one is known, else
    while the table or a turn column of it is there."""
    if revisions:
        return all(revision >= VOICE_REVISION for revision in revisions)
    return bool(_tables(connection, VOICE_TABLES) or _columns(connection, "turns", VOICE_TURN_COLUMNS))


def _voice_violations(connection: Connection, shipped: bool) -> list[str]:
    """VC-4a: the table and audit_events with their shapes, the six turn columns with their constraints, and the warning
    guard on turns, exact and enabled, with its function unchanged; before 0024 none of them."""
    tables, functions = _tables(connection, VOICE_TABLES), _function_digests(connection)
    columns = _columns(connection, "turns", VOICE_TURN_COLUMNS)
    present = {key: row for key, row in _trigger_rows(connection, ["turns"]).items() if key in _VOICE_TRIGGER_KEYS}
    found = _constraint_violations(connection, "turns", "voice", VOICE_CONSTRAINTS, shipped)
    if not shipped:
        return found + [f"voice_table_unexpected:{table}" for table in sorted(tables)] + [
            f"voice_column_unexpected:turns.{column}" for column in sorted(columns)] + [
            f"voice_function_unexpected:{signature}" for signature in sorted(set(functions) & set(VOICE_FUNCTIONS))] + [
            f"unexpected_trigger:{table}:{name}" for table, name in sorted(present)]
    found += [f"voice_table_missing:{table}" for table in sorted(set(VOICE_TABLES) - tables)]
    found += [f"voice_column_missing:turns.{column}" for column in VOICE_TURN_COLUMNS if column not in columns]
    shapes = _table_shapes(connection, VOICE_SHAPES)
    found += [f"voice_table:{table}" for table, shape in VOICE_SHAPES.items() if shapes.get(table) != shape]
    found += [f"voice_function:{signature}" for signature, body in (VOICE_FUNCTIONS | VOICE_REPLACED_FUNCTIONS).items()
              if functions.get(signature) != body]
    for table, name, function, tgtype, trigger_columns, when in VOICE_TRIGGERS:
        actual = present.get((table, name))
        if actual is None:
            found.append(f"voice_trigger_missing:{table}:{name}")
        elif (actual[0], actual[1], actual[2], actual[4], actual[5]) != (SCHEMA, function, tgtype, when, trigger_columns) \
                or actual[3] not in ("O", "A"):
            found.append(f"voice_trigger:{table}:{name}")
    return found


def _shop_violations(connection: Connection, shipped: bool) -> list[str]:
    """M4-8b: the invitations table with its shape and exactly its trigger, the marker, and the three functions
    unchanged; before 0022 none of them."""
    tables, functions = _tables(connection, SHOP_TABLES), _function_digests(connection)
    marker = _columns(connection, "workspaces", ("demonstration",))
    if not shipped:
        return [f"shop_table_unexpected:{table}" for table in sorted(tables)] + [
            "shop_column_unexpected:workspaces.demonstration" for _ in marker] + [
            f"shop_function_unexpected:{signature}" for signature in sorted(set(functions) & set(SHOP_FUNCTIONS))]
    found = [f"shop_table_missing:{table}" for table in sorted(set(SHOP_TABLES) - tables)]
    found += [] if marker else ["shop_column_missing:workspaces.demonstration"]
    shapes = _table_shapes(connection, SHOP_TABLES)
    found += [f"shop_table:{table}" for table, shape in SHOP_SHAPES.items() if table in tables and shapes.get(table) != shape]
    found += [f"shop_function:{signature}" for signature, body in SHOP_FUNCTIONS.items() if functions.get(signature) != body]
    present = _trigger_rows(connection, sorted(tables))
    expected = {(table, name): (SCHEMA, function, tgtype, when, columns)
                for table, name, function, tgtype, columns, when in SHOP_TRIGGERS if table in tables}
    for key, want in sorted(expected.items()):
        actual = present.get(key)
        if actual is None:
            found.append(f"shop_trigger_missing:{key[0]}:{key[1]}")
        elif (actual[0], actual[1], actual[2], actual[4], actual[5]) != want or actual[3] not in ("O", "A"):
            found.append(f"shop_trigger:{key[0]}:{key[1]}")
    return found + [f"unexpected_trigger:{table}:{name}" for table, name in sorted(set(present) - set(expected))]


def _any_of(connection: Connection, role: str, function: str, table: str | None = None) -> bool:
    """Whether a role, a ``carvis`` function of this name (any signature) or a table exists; then all of them must."""
    return bool(_rows(connection, "SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = :r", r=role) or _rows(
        connection, "SELECT 1 FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = :schema AND p.proname = :f", schema=SCHEMA, f=function)
                or (table and _tables(connection, [table])))


def _definer_role_violations(connection: Connection, role: str, allowed: set[str]) -> list[str]:
    """A limited role (``carvis_cascade``, ``carvis_resolver``, ``carvis_maintenance``, ``carvis_loader``, the
    :data:`DECISION_ROLES`) has USAGE on ``carvis`` and nothing else on either schema, and no privilege on or policy for any relation but
    ``allowed``."""
    where = "WHERE n.nspname = ANY(:schemas) AND r.rolname = :role"
    parameters = {"schemas": [SCHEMA, METADATA_SCHEMA], "role": role}
    held = {tuple(row) for row in _rows(connection, "SELECT n.nspname, a.privilege_type FROM pg_catalog.pg_namespace n, "
                                        "pg_catalog.aclexplode(n.nspacl) a, pg_catalog.pg_roles r "
                                        f"{where} AND r.oid = a.grantee", **parameters)}
    found = [] if held == {(SCHEMA, "USAGE")} else [f"schema_privileges:{role}"]
    for schema, table in _rows(connection, f"""
            SELECT n.nspname, c.relname FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace, pg_catalog.pg_roles r
            {where} AND (
                EXISTS (SELECT 1 FROM pg_catalog.aclexplode(c.relacl) a WHERE a.grantee = r.oid)
                OR EXISTS (SELECT 1 FROM pg_catalog.pg_attribute t, pg_catalog.aclexplode(t.attacl) a
                           WHERE t.attrelid = c.oid AND a.grantee = r.oid)
                OR EXISTS (SELECT 1 FROM pg_catalog.pg_policy p
                           WHERE p.polrelid = c.oid AND r.oid = ANY(p.polroles)))""", **parameters):
        if schema != SCHEMA or table not in allowed:
            found.append(f"unexpected_access:{role}:{schema}.{table}")
    return found


def _policy_violations(connection: Connection, present: set[str], policies: dict) -> list[str]:
    """Every policy on the tables of ``policies`` that exist, compared in full (M2 B6b, B5a)."""
    tables = sorted({table for table, _ in policies} & present)
    if not tables:
        return []
    with _catalog_search_path(connection):
        rows = _rows(connection, """
            SELECT c.relname, p.polname, p.polcmd::pg_catalog.text, p.polpermissive,
                   ARRAY(SELECT CASE WHEN o.oid = 0 THEN 'PUBLIC' ELSE r.rolname::pg_catalog.text END
                         FROM pg_catalog.unnest(p.polroles) AS o(oid)
                         LEFT JOIN pg_catalog.pg_roles r ON r.oid = o.oid ORDER BY 1),
                   pg_catalog.pg_get_expr(p.polqual, p.polrelid), pg_catalog.pg_get_expr(p.polwithcheck, p.polrelid)
            FROM pg_catalog.pg_policy p JOIN pg_catalog.pg_class c ON c.oid = p.polrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = ANY(:tables)""", schema=SCHEMA, tables=tables)
    actual = {(table, name): (_POLICY_COMMANDS.get(command, command), permissive, tuple(roles), using, check)
              for table, name, command, permissive, roles, using, check in rows}
    expected = {key: value for key, value in policies.items()
                if key[0] in present and CONDITIONAL_POLICIES.get(key, key[0]) in present}
    found = [f"policy_missing:{table}:{name}" for table, name in set(expected) - set(actual)]
    found += [f"unexpected_policy:{table}:{name}" for table, name in set(actual) - set(expected)]
    found += [f"policy:{table}:{name}" for table, name in set(actual) & set(expected)
              if actual[table, name] != expected[table, name]]
    return found


def _conversation_trigger_violations(connection: Connection) -> list[str]:
    if not _rows(connection, """
            SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = 'conversations' AND c.relkind = 'r'""", schema=SCHEMA):
        return []
    found: list[str] = []
    present = _trigger_rows(connection, list(CONVERSATION_TRIGGER_TABLES))
    expected = {(table, name): (SCHEMA, function, tgtype, when, columns)
                for table, name, function, tgtype, columns, when in CONVERSATION_TRIGGERS}
    for key, (schema, function, tgtype, when, columns) in expected.items():
        actual = present.get(key)
        if actual is None:
            found.append(f"conversation_trigger_missing:{key[0]}:{key[1]}")
            continue
        a_schema, a_function, a_tgtype, a_enabled, a_when, a_columns = actual
        if (a_schema, a_function, a_tgtype, a_when, a_columns) != (schema, function, tgtype, when, columns) \
                or a_enabled not in ("O", "A"):
            found.append(f"conversation_trigger:{key[0]}:{key[1]}")
    # The synthetic triggers have their own rule (_brain_violations), which also runs without conversation tables.
    # So have the synthetic triggers (_brain_violations, which also runs without conversation tables), the loader's
    # guard (_fixture_violations) and the warning guard on turns (_voice_violations).
    for key in sorted(set(present) - set(expected) - OTHER_ALLOWED_TRIGGERS - {t[:2] for t in SYNTHETIC_TRIGGERS}
                      - _FIXTURE_TRIGGER_KEYS - _VOICE_TRIGGER_KEYS):
        found.append(f"unexpected_trigger:{key[0]}:{key[1]}")
    return found


def _brain_violations(connection: Connection, brain: set[str], erasure: bool = False, shops: bool = False) -> list[str]:
    """What M2 B7a-1 added outside the per-table rules: the set of tables, the constraints that keep real sources out
    and the partitions apart, and the triggers on two older tables."""
    shipped = "brain_scopes" in brain
    found = [f"brain_table_missing:{table}" for table in set(BRAIN_TABLES) - brain] if shipped else [
        f"brain_table_unexpected:{table}" for table in brain]
    triggers = _trigger_rows(connection, ["vehicles", "workspaces"])
    expected = {(table, name): (SCHEMA, function, tgtype, when, columns)
                for table, name, function, tgtype, columns, when in SYNTHETIC_TRIGGERS}
    for key, want in expected.items():
        if key not in triggers:
            if shipped:
                found.append(f"synthetic_trigger_missing:{key[0]}:{key[1]}")
            continue
        schema, function, tgtype, enabled, when, columns = triggers[key]
        if not shipped:
            found.append(f"unexpected_trigger:{key[0]}:{key[1]}")
        elif (schema, function, tgtype, when, columns) != want or enabled not in ("O", "A"):
            found.append(f"synthetic_trigger:{key[0]}:{key[1]}")
    found += [f"unexpected_trigger:{table}:{name}" for table, name in set(triggers) - set(expected)
              if table == "workspaces" and name not in WORKSPACE_TRIGGERS | {"workspaces_owner_presence"}]
    with _catalog_search_path(connection):
        definitions = {(row[0], row[1]): row[2] for row in _rows(connection, """
            SELECT c.relname, k.conname, pg_catalog.pg_get_constraintdef(k.oid) FROM pg_catalog.pg_constraint k
            JOIN pg_catalog.pg_class c ON c.oid = k.conrelid JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND k.conname = ANY(:names)""",
                                                                  schema=SCHEMA, names=[n for _, n in BRAIN_CONSTRAINTS])}
    # 0018 (source removal) drops the CHECK that refused every real source.
    lifted = {("source_documents", "source_documents_synthetic_only")} if erasure else set()
    found += [f"brain_constraint:{table}:{name}" for (table, name), definition in BRAIN_CONSTRAINTS.items()
              if definitions.get((table, name)) != (definition if shipped and (table, name) not in lifted else None)]
    if shipped:
        functions = _function_digests(connection)
        expected = {**BRAIN_FUNCTIONS, **(SHOP_SYNTHETIC_GUARD if shops else {})}  # from 0022 the guard is 0022's
        found += [f"brain_function:{signature}" for signature, body in expected.items()
                  if functions.get(signature) != body]
    return found


def _function_digests(connection: Connection) -> dict[str, str]:
    """signature -> SHA-256 of language, definer flag, volatility, settings and body."""
    return {row[0]: row[1] for row in _rows(connection, f"""
        SELECT {SIGNATURE}, pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.concat_ws('|',
               l.lanname, p.prosecdef, p.provolatile, pg_catalog.array_to_string(p.proconfig, ','), p.prosrc), 'UTF8')),
               'hex')
        FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
        JOIN pg_catalog.pg_language l ON l.oid = p.prolang WHERE n.nspname = :schema""", schema=SCHEMA)}


def _owner_violations(connection: Connection, shipped: bool) -> list[str]:
    """M2 B7b-1: both owner triggers, deferred and enabled, with their function; none of them without the loader."""
    with _catalog_search_path(connection):
        triggers = {row[0]: row[1:] for row in _rows(connection, """
            SELECT c.relname, g.tgenabled, pg_catalog.pg_get_triggerdef(g.oid)
            FROM pg_catalog.pg_trigger g JOIN pg_catalog.pg_class c ON c.oid = g.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND g.tgname = c.relname || '_owner_presence'""", schema=SCHEMA)}
    if not shipped:
        return [f"unexpected_trigger:{table}:{table}_owner_presence" for table in triggers]
    found = [f"owner_trigger:{table}" for table, definition in OWNER_TRIGGERS.items()
             if table not in triggers or triggers[table][0] not in ("O", "A") or triggers[table][1] != definition]
    functions = _function_digests(connection)
    return found + [f"owner_function:{signature}" for signature, body in OWNER_FUNCTIONS.items()
                    if functions.get(signature) != body]


def _account_violations(connection: Connection, shipped: bool, work: bool = False) -> list[str]:
    """M2 B8c: the trigger that keeps an active owner over a new member, the functions of 0019 unchanged, the date's
    constraint; without 0019 none of them, and the snapshot guard of 0005."""
    with _catalog_search_path(connection):
        triggers = {row[0]: row[1:] for row in _rows(connection, """
            SELECT g.tgname, g.tgenabled, pg_catalog.pg_get_triggerdef(g.oid)
            FROM pg_catalog.pg_trigger g JOIN pg_catalog.pg_class c ON c.oid = g.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = 'memberships' AND g.tgname = 'memberships_active_owner'""",
                                                     schema=SCHEMA)}
    found = _constraint_violations(connection, "users", "account", ACCOUNT_CONSTRAINTS, shipped)
    functions = _function_digests(connection)
    if not shipped:
        found += [f"unexpected_trigger:memberships:{name}" for name in triggers]
        guard = f"{SCHEMA}.vehicle_snapshots_immutable()"
        if guard in functions and functions[guard] != SNAPSHOT_GUARD_0005:
            found.append(f"account_function:{guard}")
        return found
    trigger = triggers.get("memberships_active_owner")
    if trigger is None or trigger[0] not in ("O", "A") or trigger[1] != ACTIVE_OWNER_TRIGGER:
        found.append("account_trigger:memberships:memberships_active_owner")
    expected = {**ACCOUNT_FUNCTIONS, **(WORK_ACCOUNT_FUNCTIONS if work else {})}  # from 0021 the purge is 0021's
    return found + [f"account_function:{signature}" for signature, body in expected.items()
                    if functions.get(signature) != body]


def _table_shapes(connection: Connection, tables: Iterable[str]) -> dict[str, str]:
    """table -> SHA-256 over its columns and constraints, in name order."""
    with _catalog_search_path(connection):
        rows = _rows(connection, """
            SELECT c.relname, pg_catalog.concat_ws('|', a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod),
                   a.attnotnull, a.attgenerated, a.attidentity, pg_catalog.pg_get_expr(e.adbin, e.adrelid))
            FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
            LEFT JOIN pg_catalog.pg_attrdef e ON e.adrelid = c.oid AND e.adnum = a.attnum
            WHERE n.nspname = :schema AND c.relname = ANY(:tables)
            UNION ALL SELECT c.relname, k.conname || '|' || pg_catalog.pg_get_constraintdef(k.oid)
            FROM pg_catalog.pg_constraint k JOIN pg_catalog.pg_class c ON c.oid = k.conrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = ANY(:tables)""", schema=SCHEMA, tables=list(tables))
    lines: dict[str, list[str]] = {}
    for table, line in rows:
        lines.setdefault(table, []).append(line)
    return {table: hashlib.sha256("\n".join(sorted(found)).encode()).hexdigest() for table, found in lines.items()}


def _decision_violations(connection: Connection, erasure: bool = False) -> list[str]:
    """M2 B7a-2: the tables and functions of 0016, unchanged; from 0018 the shape of ``source_documents`` is its own."""
    expected = {**DECISION_SHAPES, **(ERASURE_SHAPES if erasure else {})}
    shapes, functions = _table_shapes(connection, expected), _function_digests(connection)
    return [f"erasure_function:{signature}" for signature, body in (ERASURE_FUNCTION_DIGESTS if erasure else {}).items()
            if functions.get(signature) != body] + [
        f"decision_table:{table}" for table, shape in expected.items() if shapes.get(table) != shape] + [
        f"decision_function:{signature}" for signature, body in DECISION_FUNCTIONS.items() if functions.get(signature) != body]


def _columns(connection: Connection, table: str, names: Iterable[str]) -> set[str]:
    return {row[0] for row in _rows(connection, """
            SELECT a.attname FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = :table AND a.attname = ANY(:columns) AND NOT a.attisdropped""",
                                    schema=SCHEMA, table=table, columns=list(names))}


def _constraint_violations(connection: Connection, table: str, kind: str, constraints: dict, shipped: bool) -> list[str]:
    """The constraints that came with a table's later columns (M2 B5c, B8b), exactly while those are there."""
    with _catalog_search_path(connection):
        definitions = dict(_rows(connection, """
            SELECT k.conname, pg_catalog.pg_get_constraintdef(k.oid) FROM pg_catalog.pg_constraint k
            JOIN pg_catalog.pg_class c ON c.oid = k.conrelid JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = :table AND k.conname = ANY(:names)""",
                                 schema=SCHEMA, table=table, names=list(constraints)))
    return [f"{kind}_constraint:{name}" for name, definition in constraints.items()
            if definitions.get(name) != (definition if shipped else None)]


def _trigger_rows(connection: Connection, tables: list[str]) -> dict:
    """Every non-internal trigger on ``tables``: (table, name) -> function, tgtype, enabled, WHEN text and columns."""
    with _catalog_search_path(connection):
        rows = _rows(connection, r"""
            SELECT c.relname, g.tgname, pn.nspname, p.proname, g.tgtype::pg_catalog.int4, g.tgenabled,
                   CASE WHEN g.tgqual IS NOT NULL THEN pg_catalog.substring(
                       pg_catalog.pg_get_triggerdef(g.oid), ' WHEN \((.*)\) EXECUTE FUNCTION ') END,
                   ARRAY(SELECT a.attname::pg_catalog.text
                         FROM pg_catalog.unnest(g.tgattr::pg_catalog.int2[]) WITH ORDINALITY AS k(num, ord)
                         JOIN pg_catalog.pg_attribute a ON a.attrelid = g.tgrelid AND a.attnum = k.num
                         ORDER BY k.ord)
            FROM pg_catalog.pg_trigger g JOIN pg_catalog.pg_class c ON c.oid = g.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace JOIN pg_catalog.pg_proc p ON p.oid = g.tgfoid
            JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
            WHERE n.nspname = :schema AND c.relname = ANY(:tables) AND NOT g.tgisinternal""",
                     schema=SCHEMA, tables=tables)
    return {(table, name): (schema, function, tgtype, enabled, when, tuple(columns or ()))
            for table, name, schema, function, tgtype, enabled, when, columns in rows}


def _history_trigger_violations(connection: Connection, more: tuple = ()) -> list[str]:
    tables = sorted({entry[0] for entry in HISTORY_TRIGGERS})
    existing = {row[0] for row in _rows(connection, """
            SELECT c.relname FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = ANY(:tables) AND c.relkind = 'r'""",
                                        schema=SCHEMA, tables=tables)}
    if not existing:
        return []
    found: list[str] = []
    present = _trigger_rows(connection, sorted(existing))
    expected = {(table, name): (SCHEMA, function, tgtype, when, columns)
                for table, name, function, tgtype, columns, when in (*HISTORY_TRIGGERS, *more) if table in existing}
    for key, (schema, function, tgtype, when, columns) in sorted(expected.items()):
        actual = present.get(key)
        if actual is None:
            found.append(f"history_trigger_missing:{key[0]}:{key[1]}")
            continue
        a_schema, a_function, a_tgtype, a_enabled, a_when, a_columns = actual
        if (a_schema, a_function, a_tgtype, a_when, a_columns) != (schema, function, tgtype, when, columns) \
                or a_enabled not in ("O", "A"):
            found.append(f"history_trigger:{key[0]}:{key[1]}")
    for key in sorted(set(present) - set(expected)):
        found.append(f"unexpected_trigger:{key[0]}:{key[1]}")
    return found
