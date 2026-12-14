"""Decisions about evidence, made only in an update window (M2 B7a-2).

Specification: the accepted evidence protocol D-13, ``docs/architecture/13-evidence-protocol.md`` section 6.1.

1. **One append-only history.** A row of ``brain_updates`` is one update: the exact text of its file and the SHA-256 over it
   (the head). The text names its number and the head before it, so one head stands for the whole history.
2. **The trigger writes the rest.** ``brain_decisions`` and ``brain_ended_documents`` are filled from the text of the update,
   in the same statement, by functions of ``carvis_keeper``. Nobody else can write them.
3. **Complete at the commit.** Deferred triggers on ``brain_updates`` and ``evidence_records`` check that every record of a
   document that an update of this transaction ends, and after a ``recover`` every record, has a decision of that update.
   Whichever fires last sees the last record, also after ``SET CONSTRAINTS ... IMMEDIATE``.
4. **The window.** ``apply`` and ``recover`` need a committed ``open`` as the newest update. The trigger sees it and then
   sleeps 30 seconds, longer than any answer lives. Everything is checked again after the wait.
5. **Who decides** is the database login (``session_user``), which must have the rights of ``carvis_reviewer`` or
   ``carvis_publisher`` (a membership WITH INHERIT TRUE).
6. **Exactly one rights row for each document**, at the commit that adds the document.

The upgrade stops if a document has none or two. The downgrade refuses while any update exists. Test hook: forced
failures are honored only when ``CARVIS_ENV`` is ``local``.

Revision ID: 0016_evidence_decisions
Revises: 0015_knowledge_loader
Create Date: 2026-12-13
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from alembic import op
from sqlalchemy import text

from db.roles import (APP_ROLE, DECISION_ROLES, ISSUER_ROLES, KEEPER_ROLE, MARKER_0016, METADATA_SCHEMA, OWNER_ROLE, PUBLISHER_ROLE,
                      REVIEWER_ROLE, SCHEMA, as_owner, as_role)

revision = "0016_evidence_decisions"
down_revision = "0015_knowledge_loader"
branch_labels = None
depends_on = None

S = SCHEMA
NEW_ROLES = DECISION_ROLES
DECIDING = (REVIEWER_ROLE, PUBLISHER_ROLE)
TABLES = ("brain_updates", "brain_decisions", "brain_ended_documents")
KNOWLEDGE = ("brain_scopes", "source_documents", "source_rights", "document_revisions", "source_fragments", "vocabulary",
             "evidence_records", "evidence_dependencies")
KEEPER_READS = ("source_documents", "source_rights", "document_revisions", "evidence_records", "evidence_dependencies")
FAIL_STEPS = ("roles", "tables", "policies", "functions", "triggers", "downgrade_functions", "downgrade_tables")

TABLE_DDL = (
    f"""CREATE TABLE {S}.brain_updates (
  number integer PRIMARY KEY CONSTRAINT brain_updates_number_value CHECK (number >= 1),
  previous text NOT NULL CONSTRAINT brain_updates_previous_key UNIQUE,
  kind text NOT NULL CONSTRAINT brain_updates_kind_value CHECK (kind IN ('open', 'apply', 'recover')),
  content text NOT NULL,
  -- Everything but content is derived from it, or set, by brain_updates_admit.
  head text NOT NULL CONSTRAINT brain_updates_head_key UNIQUE,
  login text NOT NULL,
  created_at timestamptz NOT NULL,
  xact xid8 NOT NULL
)""",
    f"""CREATE TABLE {S}.brain_decisions (
  record_id uuid NOT NULL,
  version integer NOT NULL CONSTRAINT brain_decisions_version_value CHECK (version >= 1),
  update_number integer NOT NULL REFERENCES {S}.brain_updates (number) ON DELETE RESTRICT,
  decision text NOT NULL,
  reason text NULL,
  digest text NOT NULL,
  state text NOT NULL GENERATED ALWAYS AS (CASE decision
    WHEN 'verify' THEN 'verified' WHEN 'reapprove' THEN 'verified' WHEN 'reject' THEN 'rejected'
    WHEN 'publish' THEN 'published' WHEN 'quarantine' THEN 'quarantined' WHEN 'withdraw' THEN 'withdrawn'
    WHEN 'end_rights' THEN 'withdrawn' WHEN 'recover' THEN CASE WHEN reason IS NULL THEN 'quarantined' ELSE 'withdrawn' END
    END) STORED,
  PRIMARY KEY (record_id, version),
  CONSTRAINT brain_decisions_once UNIQUE (update_number, record_id),
  CONSTRAINT brain_decisions_record_fk FOREIGN KEY (record_id, digest)
    REFERENCES {S}.evidence_records (id, digest) ON DELETE RESTRICT,
  CONSTRAINT brain_decisions_reason CHECK (CASE decision
    WHEN 'withdraw' THEN COALESCE(reason IN ('suspect_conflict', 'incorrect_extraction', 'superseded'), false)
    WHEN 'end_rights' THEN COALESCE(reason = 'rights', false)
    WHEN 'recover' THEN COALESCE(reason = 'rights', true)
    ELSE reason IS NULL END)
)""",
    # No foreign key to the document: a recovery may name one that the database has lost.
    f"""CREATE TABLE {S}.brain_ended_documents (
  document_id uuid PRIMARY KEY,
  update_number integer NOT NULL REFERENCES {S}.brain_updates (number) ON DELETE RESTRICT
)""",
    f"ALTER TABLE {S}.source_rights ADD CONSTRAINT source_rights_one_row UNIQUE (document_id)",
    f"ALTER TABLE {S}.source_documents ADD CONSTRAINT source_documents_rights FOREIGN KEY (id) "
    f"REFERENCES {S}.source_rights (document_id) DEFERRABLE INITIALLY DEFERRED",
)

_UUID = "^[0123456789abcdef]{8}(-[0123456789abcdef]{4}){3}-[0123456789abcdef]{12}$"
PLAN = f"{S}.brain_update_plan(text)"
ADMIT = f"{S}.brain_updates_admit()"
RECORD = f"{S}.brain_updates_record()"
COMPLETE = f"{S}.brain_updates_complete()"


def _refuse(name: str, message: str, code: str = "23514") -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', CONSTRAINT = '{name}', MESSAGE = 'update refused: {message}';"


# The decisions that an update makes, or a refusal. The two triggers use it, and an operator calls it to check a file
# without adding it. VOLATILE, so each statement sees what is committed by then.
FUNCTIONS = {PLAN: f"""CREATE FUNCTION {S}.brain_update_plan(p_content text)
RETURNS TABLE (record_id uuid, version integer, decision text, reason text, digest text)
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
#variable_conflict use_column
DECLARE
  c jsonb; d jsonb; v_kind text; v_keys text[]; v_decision text; v_last record; v_target record; v_document uuid;
  v_own boolean; v_reviewer boolean; v_publisher boolean;
  v_ending uuid[] := ARRAY[]::uuid[]; v_named uuid[] := ARRAY[]::uuid[]; v_published uuid[] := ARRAY[]::uuid[];
BEGIN
  -- 1. The form: exactly the fields of its kind.
  IF p_content IS NULL OR pg_catalog.octet_length(p_content) > 4194304
     OR NOT COALESCE(p_content IS JSON OBJECT WITH UNIQUE KEYS, false) THEN
    {_refuse("brain_updates_form", "not one JSON object with unique keys of at most 4 MB")}
  END IF;
  c := p_content::jsonb;
  v_kind := c ->> 'kind';
  v_keys := CASE v_kind WHEN 'open' THEN ARRAY['kind', 'number', 'previous', 'schema']
                        WHEN 'apply' THEN ARRAY['decisions', 'kind', 'number', 'previous', 'schema']
                        WHEN 'recover' THEN ARRAY['ended_documents', 'given_up', 'kind', 'number', 'previous', 'records',
                                                  'schema'] END;
  IF v_keys IS NULL OR c ->> 'schema' IS DISTINCT FROM 'carvis-update/1'
     OR pg_catalog.jsonb_typeof(c -> 'number') IS DISTINCT FROM 'number'
     OR pg_catalog.jsonb_typeof(c -> 'previous') IS DISTINCT FROM 'string'
     OR ARRAY(SELECT k FROM pg_catalog.jsonb_object_keys(c) AS k ORDER BY k COLLATE "C") <> v_keys
     OR EXISTS (SELECT 1 FROM pg_catalog.jsonb_each(c) AS f(key, value)
                WHERE f.key IN ('decisions', 'ended_documents', 'given_up', 'records')
                  AND pg_catalog.jsonb_typeof(f.value) <> 'array') THEN
    {_refuse("brain_updates_form", "it does not follow carvis-update/1")}
  END IF;

  -- 2. Who: the login itself must have the rights of the role.
  v_reviewer := pg_catalog.pg_has_role(session_user, '{REVIEWER_ROLE}', 'USAGE');
  v_publisher := pg_catalog.pg_has_role(session_user, '{PUBLISHER_ROLE}', 'USAGE');
  IF NOT (v_reviewer OR (v_publisher AND v_kind <> 'recover')) THEN
    {_refuse("brain_updates_role", "this login may not make it", "42501")}
  END IF;

  -- 3. Its place: the next number after the newest update, whose head it names. Not counted is this update itself, once
  -- it is added. "apply" and "recover" need an "open" that another, committed transaction added.
  SELECT u.number, u.kind, u.head, COALESCE(u.xact = pg_catalog.pg_current_xact_id_if_assigned(), false) AS own INTO v_last
    FROM {S}.brain_updates AS u
    WHERE NOT (COALESCE(u.xact = pg_catalog.pg_current_xact_id_if_assigned(), false)
               AND u.head = pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(p_content, 'UTF8')), 'hex'))
    ORDER BY u.number DESC LIMIT 1;
  IF c ->> 'number' IS DISTINCT FROM (COALESCE(v_last.number, 0) + 1)::text
     OR c ->> 'previous' IS DISTINCT FROM COALESCE(v_last.head, pg_catalog.repeat('0', 64)) THEN
    {_refuse("brain_updates_chain", "it does not follow the newest update")}
  END IF;
  IF v_kind = 'open' THEN
    RETURN;
  END IF;
  IF v_last.kind IS DISTINCT FROM 'open' OR v_last.own THEN
    {_refuse("brain_updates_window", "no open window", "55000")}
  END IF;

  -- 4. "recover": every record there is, and every ended document. Nothing is named twice, so what is given up is gone.
  IF v_kind = 'recover' THEN
    IF EXISTS (SELECT 1 FROM pg_catalog.jsonb_array_elements(c -> 'given_up') AS e(value)
                  WHERE pg_catalog.jsonb_typeof(e.value) <> 'object'
                     OR COALESCE(e.value ->> 'record', '') !~ '{_UUID}'
                     OR pg_catalog.jsonb_typeof(e.value -> 'reason') IS DISTINCT FROM 'string'
                     OR pg_catalog.char_length(e.value ->> 'reason') NOT BETWEEN 1 AND 500
                     OR (e.value - ARRAY['record', 'reason']) <> '{{}}')
       OR EXISTS (SELECT 1 FROM pg_catalog.jsonb_array_elements(c -> 'ended_documents') AS e(value)
                  WHERE COALESCE(e.value #>> '{{}}', '') !~ '{_UUID}')
       OR EXISTS (SELECT 1 FROM (
            SELECT 'r', e.value ->> 'record' FROM pg_catalog.jsonb_array_elements(c -> 'records') AS e(value)
            UNION ALL SELECT 'r', e.value ->> 'record' FROM pg_catalog.jsonb_array_elements(c -> 'given_up') AS e(value)
            UNION ALL SELECT 'd', e.value FROM pg_catalog.jsonb_array_elements_text(c -> 'ended_documents') AS e(value)
          ) AS n(kind, id) GROUP BY n.kind, n.id HAVING pg_catalog.count(*) > 1) THEN
      {_refuse("brain_updates_form", "an entry of the recovery is malformed or named twice")}
    END IF;
    IF EXISTS (SELECT pg_catalog.jsonb_build_object('record', r.id, 'digest', r.digest) FROM {S}.evidence_records AS r
               EXCEPT SELECT e.value FROM pg_catalog.jsonb_array_elements(c -> 'records') AS e(value))
       OR EXISTS (SELECT e.value FROM pg_catalog.jsonb_array_elements(c -> 'records') AS e(value)
                  EXCEPT SELECT pg_catalog.jsonb_build_object('record', r.id, 'digest', r.digest)
                  FROM {S}.evidence_records AS r) THEN
      {_refuse("brain_updates_recover_records", "a recovery names every record there is, with its digest, and no other")}
    END IF;
    v_ending := ARRAY(SELECT e.value::uuid FROM pg_catalog.jsonb_array_elements_text(c -> 'ended_documents') AS e(value));
    IF EXISTS (SELECT 1 FROM {S}.brain_ended_documents AS x WHERE x.document_id <> ALL (v_ending)) THEN
      {_refuse("brain_updates_recover_documents", "a recovery names every document whose right has ended")}
    END IF;
    RETURN QUERY SELECT r.id, COALESCE((SELECT pg_catalog.max(b.version) FROM {S}.brain_decisions AS b
                                        WHERE b.record_id = r.id), 0) + 1,
                        'recover'::text, CASE WHEN v.document_id = ANY (v_ending) THEN 'rights'::text END, r.digest
      FROM {S}.evidence_records AS r JOIN {S}.document_revisions AS v ON v.id = r.revision_id;
    RETURN;
  END IF;

  -- 5. "apply": first what it ends and names, which the single decisions are then checked against.
  FOR d IN SELECT e.value FROM pg_catalog.jsonb_array_elements(c -> 'decisions') AS e(value) LOOP
    v_decision := CASE WHEN pg_catalog.jsonb_typeof(d) = 'object' THEN d ->> 'decision' END;
    v_keys := CASE WHEN v_decision = 'end_rights' THEN ARRAY['decision', 'document']
                   WHEN v_decision = 'withdraw' THEN ARRAY['decision', 'digest', 'reason', 'record']
                   WHEN v_decision IN ('verify', 'reapprove') THEN ARRAY['confirmed', 'decision', 'digest', 'record']
                   WHEN v_decision IN ('reject', 'publish', 'quarantine') THEN ARRAY['decision', 'digest', 'record'] END;
    IF v_keys IS NULL OR ARRAY(SELECT k FROM pg_catalog.jsonb_object_keys(d) AS k ORDER BY k COLLATE "C") <> v_keys
       OR COALESCE(d ->> 'record', d ->> 'document', '') !~ '{_UUID}' THEN
      {_refuse("brain_decisions_form", "a decision has missing, unknown or malformed fields")}
    END IF;
    -- What the reviewer confirms: the text is that of the source, and it states no number outside a placeholder.
    IF v_decision IN ('verify', 'reapprove') AND d -> 'confirmed' <> '["source", "prose"]' THEN
      {_refuse("brain_decisions_confirmed", "the reviewer has not confirmed the source and the prose")}
    END IF;
    IF v_decision = 'withdraw' AND NOT COALESCE(
         d ->> 'reason' IN ('suspect_conflict', 'incorrect_extraction', 'superseded'), false) THEN
      {_refuse("brain_decisions_reason", "a withdrawal has one of three reasons")}
    END IF;
    IF NOT (CASE v_decision WHEN 'publish' THEN v_publisher WHEN 'quarantine' THEN true ELSE v_reviewer END) THEN
      {_refuse("brain_updates_role", "this login may not make it", "42501")}
    END IF;
    IF v_decision = 'end_rights' THEN
      v_ending := v_ending || (d ->> 'document')::uuid;
    ELSE
      v_named := v_named || (d ->> 'record')::uuid;
      IF v_decision = 'publish' THEN
        v_published := v_published || (d ->> 'record')::uuid;
      END IF;
    END IF;
  END LOOP;
  IF (SELECT pg_catalog.count(*) <> pg_catalog.count(DISTINCT n.id) FROM pg_catalog.unnest(v_named) AS n(id))
     OR (SELECT pg_catalog.count(*) <> pg_catalog.count(DISTINCT n.id) FROM pg_catalog.unnest(v_ending) AS n(id)) THEN
    {_refuse("brain_decisions_once", "a record or a document is named twice")}
  END IF;

  -- 6. Each decision against the latest one about its record.
  FOR d IN SELECT e.value FROM pg_catalog.jsonb_array_elements(c -> 'decisions') AS e(value) LOOP
    v_decision := d ->> 'decision';
    IF v_decision = 'end_rights' THEN
      v_document := (d ->> 'document')::uuid;
      IF NOT EXISTS (SELECT 1 FROM {S}.source_documents AS x WHERE x.id = v_document)
         OR EXISTS (SELECT 1 FROM {S}.brain_ended_documents AS x WHERE x.document_id = v_document) THEN
        {_refuse("brain_decisions_document", "the document is unknown or its right has ended already")}
      END IF;
      RETURN QUERY SELECT r.id, COALESCE((SELECT pg_catalog.max(b.version) FROM {S}.brain_decisions AS b
                                          WHERE b.record_id = r.id), 0) + 1, v_decision, 'rights'::text, r.digest
        FROM {S}.evidence_records AS r JOIN {S}.document_revisions AS v ON v.id = r.revision_id
        WHERE v.document_id = v_document;
      CONTINUE;
    END IF;
    SELECT r.id, r.digest, r.content, v.document_id, COALESCE(b.version, 0) AS version,
           COALESCE(b.state, 'pending') AS state, u.login INTO v_target
      FROM {S}.evidence_records AS r JOIN {S}.document_revisions AS v ON v.id = r.revision_id
      LEFT JOIN LATERAL (SELECT x.version, x.state, x.update_number FROM {S}.brain_decisions AS x
                         WHERE x.record_id = r.id ORDER BY x.version DESC LIMIT 1) AS b ON true
      LEFT JOIN {S}.brain_updates AS u ON u.number = b.update_number
      WHERE r.id = (d ->> 'record')::uuid;
    IF NOT FOUND OR v_target.digest IS DISTINCT FROM d ->> 'digest' THEN
      {_refuse("brain_decisions_record", "there is no record with this ID and digest")}
    END IF;
    IF v_target.document_id = ANY (v_ending) OR EXISTS (
         SELECT 1 FROM {S}.brain_ended_documents AS x WHERE x.document_id = v_target.document_id) THEN
      {_refuse("brain_decisions_ended", "the right to the source of a record has ended")}
    END IF;
    IF v_target.state <> ALL (CASE v_decision
         WHEN 'verify' THEN ARRAY['pending', 'rejected'] WHEN 'reject' THEN ARRAY['pending', 'quarantined']
         WHEN 'publish' THEN ARRAY['verified'] WHEN 'quarantine' THEN ARRAY['verified', 'published']
         WHEN 'reapprove' THEN ARRAY['quarantined', 'withdrawn']
         ELSE ARRAY['verified', 'published', 'quarantined', 'withdrawn'] END) THEN
      {_refuse("brain_decisions_transition", "a decision does not fit the state of its record")}
    END IF;
    IF v_decision IN ('verify', 'reapprove', 'publish') AND NOT EXISTS (
         SELECT 1 FROM {S}.source_rights AS x
         WHERE x.document_id = v_target.document_id AND x.allow_store AND x.allow_excerpt) THEN
      {_refuse("brain_decisions_rights", "the source does not allow storing and excerpts")}
    END IF;
    IF v_decision IN ('verify', 'reapprove') AND v_target.content::jsonb -> 'unresolved' <> '[]' THEN
      {_refuse("brain_decisions_unresolved", "a record has an unresolved question")}
    END IF;
    -- The latest decision about a verified record is its review.
    IF v_decision = 'publish' AND v_target.login = session_user THEN
      {_refuse("brain_decisions_two_logins", "the login that reviewed a record may not publish it")}
    END IF;
    RETURN QUERY SELECT v_target.id, v_target.version + 1, v_decision, d ->> 'reason', v_target.digest;
  END LOOP;

  -- 7. Everything that a record published here requires, directly or not, is published after this update.
  IF EXISTS (
      WITH RECURSIVE needed (id) AS (
        SELECT p.id FROM pg_catalog.unnest(v_published) AS p(id)
        UNION SELECT x.requires_id FROM needed AS n JOIN {S}.evidence_dependencies AS x ON x.record_id = n.id)
      SELECT 1 FROM needed AS n JOIN {S}.evidence_records AS r ON r.id = n.id
        JOIN {S}.document_revisions AS v ON v.id = r.revision_id
      WHERE n.id <> ALL (v_published) AND (n.id = ANY (v_named) OR v.document_id = ANY (v_ending)
        OR (SELECT b.state FROM {S}.brain_decisions AS b WHERE b.record_id = n.id ORDER BY b.version DESC LIMIT 1)
           IS DISTINCT FROM 'published')) THEN
    {_refuse("brain_decisions_requires", "a published record requires one that is not published")}
  END IF;
END $fn$""",
    ADMIT: f"""CREATE FUNCTION {ADMIT} RETURNS trigger
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  -- Each look must see what is committed by then.
  IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
    {_refuse("brain_updates_isolation", "it requires READ COMMITTED", "25000")}
  END IF;
  PERFORM * FROM {S}.brain_update_plan(NEW.content);
  NEW.number := (NEW.content::jsonb ->> 'number')::integer;
  NEW.previous := NEW.content::jsonb ->> 'previous';
  NEW.kind := NEW.content::jsonb ->> 'kind';
  NEW.head := pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(NEW.content, 'UTF8')), 'hex');
  NEW.login := session_user;
  NEW.xact := pg_catalog.pg_current_xact_id();
  IF NEW.kind <> 'open' THEN
    -- The committed "open" has been seen. An answer that began before it is sent or dead after this wait.
    PERFORM pg_catalog.pg_sleep(30);
  END IF;
  NEW.created_at := pg_catalog.clock_timestamp();
  RETURN NEW;
END $fn$""",
    RECORD: f"""CREATE FUNCTION {RECORD} RETURNS trigger
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  IF NEW.kind <> 'open' THEN
    -- Waits for every load of another transaction and stops new ones until the commit, so "every record" (recover) and
    -- "every record of the document" (end_rights) hold then. A record that this transaction adds itself stays pending.
    LOCK TABLE {S}.evidence_records IN SHARE MODE;
  END IF;
  -- Checked again, after the wait.
  INSERT INTO {S}.brain_decisions (update_number, record_id, version, decision, reason, digest)
    SELECT NEW.number, p.record_id, p.version, p.decision, p.reason, p.digest
    FROM {S}.brain_update_plan(NEW.content) AS p;
  INSERT INTO {S}.brain_ended_documents (document_id, update_number)
    SELECT (e.value ->> 'document')::uuid, NEW.number
      FROM pg_catalog.jsonb_array_elements(NEW.content::jsonb -> 'decisions') AS e(value)
      WHERE e.value ->> 'decision' = 'end_rights'
    UNION ALL SELECT e.value::uuid, NEW.number
      FROM pg_catalog.jsonb_array_elements_text(NEW.content::jsonb -> 'ended_documents') AS e(value)
      WHERE NOT EXISTS (SELECT 1 FROM {S}.brain_ended_documents AS x WHERE x.document_id = e.value::uuid);
  RETURN NULL;
END $fn$"""}
FUNCTIONS[COMPLETE] = f"""CREATE FUNCTION {COMPLETE} RETURNS trigger
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  -- The lock of brain_updates_record keeps out other transactions; this one may still add a record after its update.
  IF EXISTS (
       SELECT 1 FROM {S}.brain_updates AS u
         JOIN {S}.evidence_records AS r ON true JOIN {S}.document_revisions AS v ON v.id = r.revision_id
       WHERE u.xact = pg_catalog.pg_current_xact_id_if_assigned() AND u.kind <> 'open'
         AND (u.kind = 'recover' OR v.document_id IN (
               SELECT (e.value ->> 'document')::uuid FROM pg_catalog.jsonb_array_elements(u.content::jsonb -> 'decisions') AS e(value)
               WHERE e.value ->> 'decision' = 'end_rights'))
         AND NOT EXISTS (SELECT 1 FROM {S}.brain_decisions AS b WHERE b.record_id = r.id AND b.update_number = u.number)) THEN
    {_refuse("brain_updates_complete", "a record was added after an update that must name it, in its transaction")}
  END IF;
  RETURN NULL;
END $fn$"""
TRIGGERS = (
    f"CREATE TRIGGER brain_updates_admit BEFORE INSERT ON {S}.brain_updates FOR EACH ROW EXECUTE FUNCTION {ADMIT}",
    f"CREATE TRIGGER brain_updates_record AFTER INSERT ON {S}.brain_updates FOR EACH ROW EXECUTE FUNCTION {RECORD}",
    f"CREATE CONSTRAINT TRIGGER brain_updates_complete AFTER INSERT ON {S}.brain_updates DEFERRABLE INITIALLY DEFERRED "
    f"FOR EACH ROW EXECUTE FUNCTION {COMPLETE}",
    f"CREATE CONSTRAINT TRIGGER evidence_records_complete AFTER INSERT ON {S}.evidence_records DEFERRABLE INITIALLY DEFERRED "
    f"FOR EACH ROW EXECUTE FUNCTION {COMPLETE}",
)

# (table, policy name, command, role, expression)
VERIFIED = "nullif(current_setting('app.user_id', true), '') IS NOT NULL"
POLICIES = (
    ("brain_updates", "brain_updates_read", "SELECT", APP_ROLE, VERIFIED),
    ("brain_decisions", "brain_decisions_read", "SELECT", APP_ROLE,
     f"EXISTS (SELECT 1 FROM {S}.evidence_records AS p WHERE p.id = record_id)"),
    *((table, f"{table}_decider_read", "SELECT", ", ".join(DECIDING), "true") for table in (*KNOWLEDGE, *TABLES)),
    ("brain_updates", "brain_updates_decider_insert", "INSERT", ", ".join(DECIDING), "true"),
    *((table, f"{table}_keeper_read", "SELECT", KEEPER_ROLE, "true") for table in (*KEEPER_READS, *TABLES)),
    *((table, f"{table}_keeper_insert", "INSERT", KEEPER_ROLE, "true") for table in TABLES[1:]),
)
GRANTS = (
    f"GRANT SELECT (number, kind, head) ON {S}.brain_updates TO {APP_ROLE}",
    f"GRANT SELECT ON {S}.brain_decisions TO {APP_ROLE}",
    *(f"GRANT SELECT ON {S}.{table} TO {', '.join(DECIDING)}" for table in (*KNOWLEDGE, *TABLES)),
    f"GRANT INSERT (content) ON {S}.brain_updates TO {', '.join(DECIDING)}",
    *(f"GRANT SELECT ON {S}.{table} TO {KEEPER_ROLE}" for table in (*KEEPER_READS, *TABLES)),
    f"GRANT INSERT (update_number, record_id, version, decision, reason, digest) ON {S}.brain_decisions TO {KEEPER_ROLE}",
    f"GRANT INSERT ON {S}.brain_ended_documents TO {KEEPER_ROLE}",
    # LOCK TABLE ... IN SHARE MODE asks for it. No policy lets the role change a row, and a trigger refuses it.
    f"GRANT UPDATE ON {S}.evidence_records TO {KEEPER_ROLE}",
)


class DecisionsMigrationError(RuntimeError):
    """The database cannot take this revision safely. Names objects and conditions only."""


def _scalar(sql: str, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _exec(sql: str) -> None:
    op.get_bind().exec_driver_sql(sql)


def _maybe_fail(step: str) -> None:
    from webhook_auth import LOCAL, deployment_environment

    if deployment_environment() == LOCAL and os.getenv("CARVIS_TEST_FAIL_AT") == step:
        raise DecisionsMigrationError(f"forced failure at {step} (test hook)")


def _check_catalog(target: str, message: str) -> None:
    from db.catalog import violations

    found = violations(op.get_bind(), migration_login=_scalar("SELECT current_user"), revision=target)
    if found:
        raise DecisionsMigrationError(f"{message}: " + ", ".join(found))


def _close(what: str) -> None:
    """No PUBLIC and no issuer role on a new object: ``FUNCTION f()``, ``TABLE t`` or ``TYPE t``."""
    issuers = [row[0] for row in op.get_bind().execute(
        text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(:r) ORDER BY 1"), {"r": list(ISSUER_ROLES)})]
    for grantee in ("PUBLIC", *issuers):
        _exec(f"REVOKE ALL ON {what} FROM {grantee}")


@contextmanager
def _as_keeper() -> Iterator[None]:
    """Run as ``carvis_keeper`` through a temporary ``INHERIT FALSE, SET TRUE`` membership (doc 04; as 0010)."""
    superuser = _scalar("SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = current_user")
    if not superuser:
        _exec(f"GRANT {KEEPER_ROLE} TO CURRENT_USER WITH INHERIT FALSE, SET TRUE")
    with as_role(op.get_bind(), KEEPER_ROLE):
        yield
    # Revoked only after success; on failure the transaction rollback removes the grant too.
    if not superuser:
        _exec(f"REVOKE {KEEPER_ROLE} FROM CURRENT_USER GRANTED BY CURRENT_USER")


def _count(table: str, what: str = "count(*)") -> int:
    """As the owner with forced row security lifted. The ALTER holds an ACCESS EXCLUSIVE lock to the end."""
    _exec(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
    count = _scalar(f"SELECT {what} FROM {S}.{table}")
    _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
    return count


# --- Upgrade --------------------------------------------------------------------------------------

def _preflight() -> None:
    if _scalar(f"SELECT version_num FROM {METADATA_SCHEMA}.alembic_version") != down_revision:
        raise DecisionsMigrationError(f"Revision {down_revision} must be the current revision.")
    for role in NEW_ROLES:
        if _scalar("SELECT count(*) FROM pg_catalog.pg_roles WHERE rolname = :r", r=role):
            raise DecisionsMigrationError(f"Role {role} already exists; refusing to adopt it.")
    # Also refuses a table or function of this revision that is already there.
    _check_catalog(down_revision, f"The catalog is not that of {down_revision}; stop and review it before migrating")
    with as_owner(op.get_bind()):
        if len({_count("source_documents"), _count("source_rights"), _count("source_rights", "count(DISTINCT document_id)")}) > 1:
            raise DecisionsMigrationError("A document does not have exactly one rights row; stop and review it before migrating.")


def upgrade() -> None:
    _preflight()
    # As 0003: a login-level createrole_self_grant must not add a SET or INHERIT membership.
    _exec("SET LOCAL createrole_self_grant = ''")
    for role in NEW_ROLES:
        _exec(f"CREATE ROLE {role} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS")
        _exec(f"COMMENT ON ROLE {role} IS '{MARKER_0016}'")
    _maybe_fail("roles")

    with as_owner(op.get_bind()):
        for statement in TABLE_DDL:
            _exec(statement)
        for table in TABLES:
            _exec(f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {S}.{table} FOR EACH ROW "
                  f"EXECUTE FUNCTION {S}.brain_immutable()")
            _exec(f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {S}.{table} FOR EACH STATEMENT "
                  f"EXECUTE FUNCTION {S}.brain_immutable()")
            _exec(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
            _exec(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
            _close(f"TABLE {S}.{table}")
            _close(f"TYPE {S}.{table}")  # a table's row type has a NULL ACL, which grants PUBLIC USAGE
        _maybe_fail("tables")
        _exec(f"GRANT USAGE ON SCHEMA {S} TO {', '.join(NEW_ROLES)}")
        for table, name, command, role, expression in POLICIES:
            clause = "WITH CHECK" if command == "INSERT" else "USING"
            _exec(f"CREATE POLICY {name} ON {S}.{table} FOR {command} TO {role} {clause} ({expression})")
        for statement in GRANTS:
            _exec(statement)
        _maybe_fail("policies")
        # Temporary CREATE so carvis_keeper can own routines in carvis (doc 04, as carvis_provisioner in 0004).
        _exec(f"GRANT CREATE ON SCHEMA {S} TO {KEEPER_ROLE}")

    with _as_keeper():
        _exec(f"ALTER DEFAULT PRIVILEGES FOR ROLE {KEEPER_ROLE} REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC")
        for signature, statement in FUNCTIONS.items():
            _exec(statement)
            _close(f"FUNCTION {signature}")
        _exec(f"GRANT EXECUTE ON FUNCTION {PLAN} TO {', '.join(DECIDING)}")
        _exec(f"GRANT EXECUTE ON FUNCTION {ADMIT}, {RECORD}, {COMPLETE} TO {OWNER_ROLE}")  # for CREATE TRIGGER only
    _maybe_fail("functions")
    with as_owner(op.get_bind()):
        for statement in TRIGGERS:
            _exec(statement)
        _exec(f"REVOKE CREATE ON SCHEMA {S} FROM {KEEPER_ROLE}")
    with _as_keeper():
        _exec(f"REVOKE EXECUTE ON FUNCTION {ADMIT}, {RECORD}, {COMPLETE} FROM {OWNER_ROLE}")
    _maybe_fail("triggers")
    _check_catalog(revision, "Catalog check failed")


# --- Downgrade ------------------------------------------------------------------------------------

def downgrade() -> None:
    with as_owner(op.get_bind()):
        if _count("brain_updates"):
            raise DecisionsMigrationError("brain_updates contains rows; without them every record would be pending again. "
                                          "Fix forward instead.")
        _exec(f"DROP TRIGGER evidence_records_complete ON {S}.evidence_records")
        for table in ("brain_updates_admit", "brain_updates_record", "brain_updates_complete"):
            _exec(f"DROP TRIGGER {table} ON {S}.brain_updates")
    with _as_keeper():
        for signature in (COMPLETE, RECORD, ADMIT, PLAN):
            _exec(f"DROP FUNCTION {signature}")
        _exec(f"ALTER DEFAULT PRIVILEGES FOR ROLE {KEEPER_ROLE} GRANT EXECUTE ON FUNCTIONS TO PUBLIC")
    _maybe_fail("downgrade_functions")
    with as_owner(op.get_bind()):
        for table in reversed(TABLES):
            _exec(f"DROP TABLE {S}.{table}")
        for table, name, *_ in POLICIES:
            if table not in TABLES:
                _exec(f"DROP POLICY {name} ON {S}.{table}")
        for table in KNOWLEDGE:
            _exec(f"REVOKE ALL ON {S}.{table} FROM {', '.join(NEW_ROLES)}")
        _exec(f"ALTER TABLE {S}.source_documents DROP CONSTRAINT source_documents_rights")
        _exec(f"ALTER TABLE {S}.source_rights DROP CONSTRAINT source_rights_one_row")
        _exec(f"REVOKE USAGE ON SCHEMA {S} FROM {', '.join(NEW_ROLES)}")
    for role in NEW_ROLES:
        _exec(f"DROP ROLE {role}")  # with the memberships of operators' logins in it
    _maybe_fail("downgrade_tables")
    _check_catalog(down_revision, "Catalog check failed")
