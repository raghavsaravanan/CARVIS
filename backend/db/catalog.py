"""Catalog check for the CARVIS privilege and RLS model (M2 B2b-1; doc 04 "Validation" 1, 10, 13, 15).

:func:`violations` returns violation codes (empty when the catalog is sound). Migration
``0004_identity`` and ``0005_garage`` run it as a post-condition, the tests run it after upgrade and downgrade, and
later packages extend :data:`IDENTITY_TABLES`, :data:`TENANT_TABLES`, :data:`DEFINER_ALLOW_LIST` and
:data:`EXACT_TABLE_PRIVILEGES` when they add tables, definer functions or grants. It reads only catalogs, schema-qualified, and builds
routine signatures (argument types included) from catalog columns rather than ``regprocedure`` or
``oidvectortypes`` output, so the caller's ``search_path`` changes nothing.

Rules (both CARVIS schemas, ``carvis`` and ``carvis_migrations``):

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
  :data:`CONVERSATION_TRIGGERS` exactly (function, full ``tgtype``, ``UPDATE OF`` columns, presence of ``WHEN``,
  enabled), and the non-internal triggers on the conversation tables and on ``vehicles`` are exactly those plus
  ``vehicles_guard``. (The guards admit a non-owner end only when the cascade's precondition holds in the database,
  re-derived in the guard; they do not rely on trigger depth, which a caller can raise through a trigger on its own
  temporary table, so this rule guards drift rather than authority.) Earlier
  revisions (0005, 0006) have ``vehicles`` without these triggers, so the rule is conditional, like
  :data:`GARAGE_ROUTINE_ACLS`;
- each :data:`HISTORY_TRIGGERS` entry (M2 B6a, revision 0008 on) is checked only while its own table exists, exactly
  as above, and the non-internal triggers on that table are exactly its entries;
- the policies on ``idempotency_keys`` and ``feedback`` (the tables on which a runtime role may DELETE, M2 B6b) are
  exactly :data:`EXACT_POLICIES`: name, command, permissiveness, roles and both expressions. Permissive policies are
  OR-ed, so one more policy could widen a DELETE without changing any other rule. A package that needs another policy
  adds it to the list in the same change;
- while ``carvis.feedback`` exists, ``idempotency_keys_operation`` is validated, has the canonical list shape and still
  allows ``create_feedback``, so a later migration that rewrites the list fails instead of breaking keyed feedback.

The last two rules compare ``pg_get_expr`` and ``pg_get_constraintdef`` text, whose schema qualification follows
``search_path``. They are read with only ``pg_catalog`` on the path, so a same-named function or operator in another
schema can never be rendered like the built-in one; the caller's ``search_path`` is restored afterwards.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import text
from sqlalchemy.engine import Connection

from db.roles import (APP_ROLE, BOOTSTRAP_ROLE, ISSUER_ROLES, METADATA_SCHEMA, OWNER_ROLE, PROVISIONER_ROLE, SCHEMA,
                      WORKER_ROLE)

IDENTITY_TABLES = ("users", "workspaces", "memberships")
# Tenant tables with exact privileges (M2 B3a). Every table with workspace_id needs forced RLS regardless.
TENANT_TABLES = ("vehicles", "vehicle_snapshots", "idempotency_keys", "conversations", "calls", "turns",
                 "webhook_events", "evidence_references", "feedback")
CHECKED_ROLES = (APP_ROLE, WORKER_ROLE, BOOTSTRAP_ROLE, PROVISIONER_ROLE)
NON_OWNING_ROLES = (APP_ROLE, WORKER_ROLE, BOOTSTRAP_ROLE, PROVISIONER_ROLE)
DEFINER_OWNERS = (PROVISIONER_ROLE,)
# routine signature -> exact ACL entries "grantee=privileges/grantor"
DEFINER_ALLOW_LIST = {
    f"{SCHEMA}.ensure_principal(pg_catalog.text,pg_catalog.text,pg_catalog.text)": {
        f"{PROVISIONER_ROLE}=X/{PROVISIONER_ROLE}", f"{BOOTSTRAP_ROLE}=X/{PROVISIONER_ROLE}"},
}
# Invoker routines whose ACL is fixed exactly (other invoker routines only need no PUBLIC/issuer entry).
EXACT_ROUTINE_ACLS = {
    f"{SCHEMA}.uuid_v7()": {f"{OWNER_ROLE}=X/{OWNER_ROLE}", f"{PROVISIONER_ROLE}=X/{OWNER_ROLE}"},
}
# From 0005_garage (carvis.vehicles present), carvis_app inserts rows whose id defaults to uuid_v7() (doc 04).
GARAGE_ROUTINE_ACLS = {
    f"{SCHEMA}.uuid_v7()": EXACT_ROUTINE_ACLS[f"{SCHEMA}.uuid_v7()"] | {f"{APP_ROLE}=X/{OWNER_ROLE}"},
}
# (table, trigger function, tgtype) that must exist and be enabled while the table exists. tgtype bits
# (PostgreSQL trigger.h): ROW 1, BEFORE 2, INSERT 4, DELETE 8, UPDATE 16, TRUNCATE 32.
REQUIRED_TRIGGERS = (
    ("vehicle_snapshots", "vehicle_snapshots_confirm", "insert", 1 | 2 | 4),
    ("vehicle_snapshots", "vehicle_snapshots_immutable", "update", 1 | 2 | 16),
    ("vehicle_snapshots", "vehicle_snapshots_immutable", "delete", 1 | 2 | 8),
    ("vehicle_snapshots", "vehicle_snapshots_immutable", "truncate", 2 | 32),
)
# M2 B4: (table, trigger, function, exact tgtype, UPDATE OF columns, has WHEN), required while carvis.conversations
# exists (revision 0007 on), compared exactly rather than by bits. tgtype: ROW 1, BEFORE 2, INSERT 4, UPDATE 16.
CONVERSATION_TRIGGERS = (
    ("conversations", "conversations_admit", "conversations_admit", 1 | 2 | 4, (), False),
    ("conversations", "conversations_guard", "conversations_guard", 1 | 2 | 16, (), False),
    ("conversations", "conversations_end_calls", "conversations_end_calls", 1 | 16, ("ended_at",), True),
    ("calls", "calls_admit", "calls_admit", 1 | 2 | 4, (), False),
    ("calls", "calls_guard", "calls_guard", 1 | 2 | 16, (), False),
    ("turns", "turns_admit", "turns_admit", 1 | 2 | 4, (), False),
    ("webhook_events", "webhook_events_admit", "webhook_events_admit", 1 | 2 | 4, (), False),
    ("vehicles", "vehicles_end_conversations", "vehicles_end_conversations", 1 | 16, ("archived_at",), True),
)
# While the conversation tables exist, these tables carry exactly the CONVERSATION_TRIGGERS entries plus these.
CONVERSATION_TRIGGER_TABLES = ("conversations", "calls", "turns", "webhook_events", "vehicles")
OTHER_ALLOWED_TRIGGERS = {("vehicles", "vehicles_guard")}
# M2 B6a: the same row shape as CONVERSATION_TRIGGERS. Each entry is required while its own table exists (revision
# 0008 on for evidence_references, 0009 on for feedback), and the non-internal triggers on that table are exactly its
# entries.
HISTORY_TRIGGERS = (
    ("evidence_references", "evidence_references_admit", "evidence_references_admit", 1 | 2 | 4, (), False),
    ("feedback", "feedback_admit", "feedback_admit", 1 | 2 | 4, (), False),
)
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
    (WORKER_ROLE, "conversations"): {("SELECT", "")},
    (APP_ROLE, "calls"): {("SELECT", ""), ("INSERT", "conversation_id")}
    | {("UPDATE", c) for c in ("status", "ended_at", "end_reason")},
    (WORKER_ROLE, "calls"): {("SELECT", "")},
    (APP_ROLE, "turns"): {("SELECT", "")}
    | {("INSERT", c) for c in ("call_id", "tool_call_id", "question_text", "answer_text", "outcome", "refusal_reason",
                               "latency_ms")},
    (WORKER_ROLE, "turns"): {("SELECT", "")},
    (APP_ROLE, "webhook_events"): {("SELECT", "")} | {("INSERT", c) for c in ("call_id", "event_key", "response")},
    (WORKER_ROLE, "webhook_events"): {("SELECT", "")},
    # M2 B6a. carvis_app supplies the turn and the recorded evidence triple; the admit trigger derives the rest.
    (APP_ROLE, "evidence_references"): {("SELECT", "")}
    | {("INSERT", c) for c in ("turn_id", "evidence_id", "state_version", "digest")},
    (WORKER_ROLE, "evidence_references"): {("SELECT", "")},
    # M2 B6b. carvis_app supplies the turn and the category, and may delete (its policy: only the user's own reports).
    (APP_ROLE, "feedback"): {("SELECT", ""), ("DELETE", "")} | {("INSERT", c) for c in ("turn_id", "kind")},
    (WORKER_ROLE, "feedback"): {("SELECT", "")},
}
# (role, table) -> (other table, privileges): held exactly while the other table exists, on top of the above.
# M2 B6b: deleting a report also deletes its Idempotency-Key row.
CONDITIONAL_TABLE_PRIVILEGES = {(APP_ROLE, "idempotency_keys"): ("feedback", {("DELETE", "")})}
# M2 B6b: the exact policies of the tables on which a runtime role may DELETE, as PostgreSQL 16 renders them.
_TENANT_EXPR = "(workspace_id = ANY ((NULLIF(current_setting('app.workspace_ids'::text, true), ''::text))::uuid[]))"
_USER_EXPR = "(user_id = (NULLIF(current_setting('app.user_id'::text, true), ''::text))::uuid)"
_OWN_EXPR = f"({_TENANT_EXPR} AND {_USER_EXPR})"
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
}
# Policies of EXACT_POLICIES that also need another table to exist.
CONDITIONAL_POLICIES = {("idempotency_keys", "idempotency_keys_own_feedback_delete"): "feedback"}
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


def violations(connection: Connection, migration_login: str | None = None) -> list[str]:
    """``migration_login`` is the only role allowed to hold the PostgreSQL 16 automatic ADMIN-only
    membership in a definer owner (doc 04); ``None`` allows no member at all."""
    found: list[str] = []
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
                                       schema=SCHEMA, identity=list(IDENTITY_TABLES)):
        if not (enabled and forced):
            found.append(f"rls_not_forced:{name}")

    # Role attributes, memberships held and ownership.
    for role in CHECKED_ROLES:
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
    for role in NON_OWNING_ROLES:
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
            if role in DEFINER_OWNERS and here and (
                    catalog == "pg_default_acl" or (catalog == "pg_proc" and signature in DEFINER_ALLOW_LIST)):
                continue
            found.append(f"role_owns:{role}:{catalog}" + (f":{signature}" if here and signature else ""))

    # Effective CREATE (PUBLIC and inherited grants included) on both CARVIS schemas and the database.
    for role in CHECKED_ROLES:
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
    for role in CHECKED_ROLES:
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
        expected = DEFINER_ALLOW_LIST.get(signature)
        if expected is None:
            found.append(f"definer_not_allowed:{signature}")
            continue
        if set(acl or []) != expected:
            found.append(f"definer_acl:{signature}")
        if PINNED_SEARCH_PATH not in (config or []):
            found.append(f"definer_search_path:{signature}")
        if owner_super or _rows(connection, "SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_roles r "
                                            "ON r.oid = c.relowner WHERE r.rolname = :r", r=owner):
            found.append(f"definer_owner:{signature}")
    # Allow-listed definers must stay SECURITY DEFINER and owned by a definer owner, and must exist
    # whenever the identity tables do (the provisioning path depends on them).
    allow_listed = {row[0]: row[1:] for row in _rows(connection, f"""
            SELECT {SIGNATURE}, p.prosecdef, r.rolname
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
            JOIN pg_catalog.pg_roles r ON r.oid = p.proowner WHERE n.nspname = ANY(:schemas)""", schemas=schemas)
                    if row[0] in DEFINER_ALLOW_LIST}
    tables_present = bool(_rows(connection, """
            SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = ANY(:tables)""", schema=SCHEMA, tables=list(IDENTITY_TABLES)))
    for signature in DEFINER_ALLOW_LIST:
        if signature not in allow_listed:
            if tables_present:
                found.append(f"definer_missing:{signature}")
            continue
        secdef, owner = allow_listed[signature]
        if not secdef:
            found.append(f"definer_not_definer:{signature}")
        if owner not in DEFINER_OWNERS:
            found.append(f"definer_owner:{signature}")
    garage_present = bool(_rows(connection, """
            SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = 'vehicles' AND c.relkind = 'r'""", schema=SCHEMA))
    routine_acls = {**EXACT_ROUTINE_ACLS, **(GARAGE_ROUTINE_ACLS if garage_present else {})}
    for signature, expected in routine_acls.items():
        # Matched through the catalog (to_regprocedure needs USAGE on the schema).
        rows = _rows(connection, "SELECT ARRAY(SELECT pg_catalog.unnest(p.proacl)::text ORDER BY 1) "
                                 "FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
                                 f"WHERE n.nspname = ANY(:schemas) AND {SIGNATURE} = :s",
                     s=signature, schemas=schemas)
        if rows and set(rows[0][0] or []) != expected:
            found.append(f"routine_acl:{signature}")

    # Definer owners: only the migration login's ADMIN-only member.
    for role in DEFINER_OWNERS:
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
    # History triggers (M2 B6a): exact and exclusive on each of their tables, while that table exists.
    found.extend(_history_trigger_violations(connection))

    # Exact privileges on the identity and tenant tables.
    present = {row[0] for row in _rows(connection, """
            SELECT c.relname FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = ANY(:tables) AND c.relkind = 'r'""",
                                       schema=SCHEMA, tables=[*IDENTITY_TABLES, *TENANT_TABLES])}
    found.extend(_policy_violations(connection, present))
    if "feedback" in present and "create_feedback" not in (
            operation_check_values(operation_check_definition(connection)) or []):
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
        for role in set(held) | {r for r, t in EXACT_TABLE_PRIVILEGES if t == table}:
            expected = EXACT_TABLE_PRIVILEGES.get((role, table), set())
            other, extra = CONDITIONAL_TABLE_PRIVILEGES.get((role, table), (None, set()))
            if other in present:
                expected = expected | extra
            if held.get(role, set()) != expected:
                found.append(f"table_privileges:{role}:{table}")
    return sorted(set(found))


def _policy_violations(connection: Connection, present: set[str]) -> list[str]:
    """Every policy on the :data:`EXACT_POLICIES` tables that exist, compared in full (M2 B6b)."""
    tables = sorted({table for table, _ in EXACT_POLICIES} & present)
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
    expected = {key: value for key, value in EXACT_POLICIES.items()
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
    present = {}
    for table, name, schema, function, tgtype, enabled, has_when, columns in _rows(connection, """
            SELECT c.relname, g.tgname, pn.nspname, p.proname, g.tgtype::pg_catalog.int4, g.tgenabled,
                   g.tgqual IS NOT NULL,
                   ARRAY(SELECT a.attname::pg_catalog.text
                         FROM pg_catalog.unnest(g.tgattr::pg_catalog.int2[]) WITH ORDINALITY AS k(num, ord)
                         JOIN pg_catalog.pg_attribute a ON a.attrelid = g.tgrelid AND a.attnum = k.num
                         ORDER BY k.ord)
            FROM pg_catalog.pg_trigger g JOIN pg_catalog.pg_class c ON c.oid = g.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace JOIN pg_catalog.pg_proc p ON p.oid = g.tgfoid
            JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
            WHERE n.nspname = :schema AND c.relname = ANY(:tables) AND NOT g.tgisinternal""",
            schema=SCHEMA, tables=list(CONVERSATION_TRIGGER_TABLES)):
        present[(table, name)] = (schema, function, tgtype, enabled, has_when, tuple(columns or ()))
    expected = {(table, name): (SCHEMA, function, tgtype, has_when, columns)
                for table, name, function, tgtype, columns, has_when in CONVERSATION_TRIGGERS}
    for key, (schema, function, tgtype, has_when, columns) in expected.items():
        actual = present.get(key)
        if actual is None:
            found.append(f"conversation_trigger_missing:{key[0]}:{key[1]}")
            continue
        a_schema, a_function, a_tgtype, a_enabled, a_when, a_columns = actual
        if (a_schema, a_function, a_tgtype, a_when, a_columns) != (schema, function, tgtype, has_when, columns) \
                or a_enabled not in ("O", "A"):
            found.append(f"conversation_trigger:{key[0]}:{key[1]}")
    for key in sorted(set(present) - set(expected) - OTHER_ALLOWED_TRIGGERS):
        found.append(f"unexpected_trigger:{key[0]}:{key[1]}")
    return found


def _trigger_rows(connection: Connection, tables: list[str]) -> dict:
    present = {}
    for table, name, schema, function, tgtype, enabled, has_when, columns in _rows(connection, """
            SELECT c.relname, g.tgname, pn.nspname, p.proname, g.tgtype::pg_catalog.int4, g.tgenabled,
                   g.tgqual IS NOT NULL,
                   ARRAY(SELECT a.attname::pg_catalog.text
                         FROM pg_catalog.unnest(g.tgattr::pg_catalog.int2[]) WITH ORDINALITY AS k(num, ord)
                         JOIN pg_catalog.pg_attribute a ON a.attrelid = g.tgrelid AND a.attnum = k.num
                         ORDER BY k.ord)
            FROM pg_catalog.pg_trigger g JOIN pg_catalog.pg_class c ON c.oid = g.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace JOIN pg_catalog.pg_proc p ON p.oid = g.tgfoid
            JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
            WHERE n.nspname = :schema AND c.relname = ANY(:tables) AND NOT g.tgisinternal""",
            schema=SCHEMA, tables=tables):
        present[(table, name)] = (schema, function, tgtype, enabled, has_when, tuple(columns or ()))
    return present


def _history_trigger_violations(connection: Connection) -> list[str]:
    tables = sorted({entry[0] for entry in HISTORY_TRIGGERS})
    existing = {row[0] for row in _rows(connection, """
            SELECT c.relname FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema AND c.relname = ANY(:tables) AND c.relkind = 'r'""",
                                        schema=SCHEMA, tables=tables)}
    if not existing:
        return []
    found: list[str] = []
    present = _trigger_rows(connection, sorted(existing))
    expected = {(table, name): (SCHEMA, function, tgtype, has_when, columns)
                for table, name, function, tgtype, columns, has_when in HISTORY_TRIGGERS if table in existing}
    for key, (schema, function, tgtype, has_when, columns) in sorted(expected.items()):
        actual = present.get(key)
        if actual is None:
            found.append(f"history_trigger_missing:{key[0]}:{key[1]}")
            continue
        a_schema, a_function, a_tgtype, a_enabled, a_when, a_columns = actual
        if (a_schema, a_function, a_tgtype, a_when, a_columns) != (schema, function, tgtype, has_when, columns) \
                or a_enabled not in ("O", "A"):
            found.append(f"history_trigger:{key[0]}:{key[1]}")
    for key in sorted(set(present) - set(expected)):
        found.append(f"unexpected_trigger:{key[0]}:{key[1]}")
    return found
