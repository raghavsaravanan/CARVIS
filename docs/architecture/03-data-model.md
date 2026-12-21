# 03 — V1 data model

Canonical store: PostgreSQL. Conventions: UUID v7 primary keys, `timestamptz` for every timestamp,
every tenant-owned table has `workspace_id NOT NULL`, every enum is a `CHECK` constraint or native
enum, foreign keys are `ON DELETE RESTRICT` unless a retention rule below says otherwise.

## ER diagram

```mermaid
erDiagram
  users ||--o{ memberships : has
  workspaces ||--o{ memberships : has
  workspaces ||--o{ vehicles : owns
  vehicles ||--o{ vehicle_snapshots : "immutable configurations"
  workspaces ||--o{ conversations : scopes
  users ||--o{ conversations : starts
  vehicle_snapshots ||--o{ conversations : "vehicle snapshot"
  conversations ||--o{ calls : has
  calls ||--o{ turns : has
  turns ||--o{ evidence_references : cites
  turns ||--o{ feedback : receives
  source_documents ||--o{ document_revisions : has
  document_revisions ||--o{ evidence_records : yields
  brain_updates ||--o{ brain_decisions : "one update, all its decisions"
  evidence_records ||--o{ brain_decisions : "append-only"
  evidence_references }o--|| evidence_records : points_to
  coverage_manifests ||--o{ coverage_items : lists
  workspaces ||--o| brain_scopes : "its own evidence"
  brain_scopes ||--o{ source_documents : holds
  source_documents ||--|| source_rights : "exactly one"
  document_revisions ||--o{ source_fragments : contains
  evidence_records ||--o{ evidence_dependencies : requires
  calls ||--o{ webhook_events : dedupes
  users ||--o{ audit_events : actor
```

## Field dictionary

| Table | Key fields and constraints | Mutability and retention |
| --- | --- | --- |
| `users` | `(auth_issuer, auth_subject)` UNIQUE (the verified principal, ADR-0002), `email`, `display_name`, `status` (active, deleting, deleted); B8c (`0019_account_deletion`): `delete_after` timestamptz, set exactly while the status is `deleting` (CHECK `users_delete_after_shape`); M4-2b (`0020_profile_name`): the user sets or clears `display_name` with `PATCH /v1/me` while active (1 to 80 characters, trimmed, by the API; the CHECK stays at most 200) | `active` → `deleting` at `DELETE /v1/me` (date 30 days ahead), back to `active` by restore before that date; an hour after it the purge empties the row (`email`, `display_name`, `delete_after` NULL, status `deleted`); 24 hours later the issuer and subject are overwritten (`deleted`, the row's own ID). The row stays as a pseudonym: ID, status and times only ("Ownership and deletion") |
| `workspaces` | `kind` (personal, shop), `name`, `personal_owner_user_id` (set if and only if `kind = 'personal'`, `UNIQUE`): one personal workspace per user. M4-8b (`0022_shops_invitations`, ADR-0012): `demonstration` (`boolean NOT NULL DEFAULT false`, `CHECK (NOT demonstration OR synthetic)`), set only by `create_shop` and immutable like `synthetic` (`workspaces_synthetic_immutable`). Shops: real; fixture (synthetic, not demonstration: only `carvis_loader` makes them, with fixed members); demonstration (a user's own simulated shop for rehearsing onboarding, at most three owned per user, no Brain scope, out of the loader's sight) | A personal workspace is emptied by the account purge and its row stays (name always `Personal`; 0015 refuses deleting a workspace with its membership). A shop stays when a member leaves; the only active owner of a shop with another active member must name another owner first (B8c, "Ownership and deletion") |
| `memberships` | `(workspace_id, user_id)` UNIQUE, `role` (owner, admin, member) | Every workspace has an owner. Personal: `ensure_principal` creates or reuses the workspace and its owner membership atomically, and a trigger keeps its only member its owner. Shop (B7b-1, `0015_knowledge_loader`): a deferred trigger, `shop_owner_presence`, refuses a commit that inserts a shop, or changes or deletes a membership, and leaves the shop without an `owner`. It locks the workspace before it counts, so two transactions cannot remove the last two owners together; it requires `READ COMMITTED`; and it runs under the caller's row policies, so a role that may not see the other owners is refused, and a package that lets one remove members gives it that sight. A shop that is deleted with its memberships passes. Shops older than 0015 are checked at their first membership change. No runtime role updates or deletes a membership or workspace. Shops are created by `carvis_loader` (fixture shops) and, from M4-8b, by the definer `create_shop` (any active user, who becomes the owner; real or demonstration); a member is added by `accept_invitation` only. The first package that introduces membership DELETE (or removal from a workspace) ends that member's open conversations in that workspace in the same transaction (B4 obligation, E-12). B8c: an immediate trigger, `memberships_active_owner`, refuses a new shop membership unless the new member is active and the shop has an active owner; an owner role may be granted only upward (`name_shop_owner`, restore). A deleted user's memberships stay, pointing to the emptied row, and are hidden from member lists |
| `vehicles` | `vin` (17 chars, `CHECK` no I/O/Q; North American check digit validated in application, `garage.vin`), `(workspace_id, vin)` UNIQUE where VIN present, archived vehicles included (owner, 2026-11-24), year, make, model; variant attributes trim, engine, transmission, drivetrain, wheel_size, market, production_date (`YYYY-MM`), production_plant, each *known* (value), *not applicable* (`NULL` and named in `not_applicable`) or *unknown* (`NULL` otherwise; a value and the not-applicable mark together are refused by `CHECK`); `source` (manual, vin_decode; set on creation); `archived_at`; `archived_xact` (xid8, the archiving transaction, written only by the guard, cleared on restore; B4); `version` (incremented by trigger on every update, archiving included) | Editable; edits never alter past snapshots. An archived vehicle accepts exactly one change, the explicit restore (B3b, owner 2026-11-25; `POST /v1/vehicles/{id}/restore`): `archived_at` cleared with every other column unchanged (the guard compares the whole row), `version` incremented. Restore keeps the vehicle's identity (ID, VIN) and its historical snapshots, and never revives an earlier confirmation: the version bump makes it stale, so the technician confirms again (a new snapshot). While a workspace holds an archived vehicle with a VIN, adding another vehicle with that VIN there is refused (409 `vehicle_archived_vin`, with that vehicle's ID so the client can offer restore) |
| `vehicle_snapshots` | `workspace_id`, `vehicle_id` (composite FK `(workspace_id, vehicle_id)` to `vehicles`, both NOT NULL), `vehicle_version` (the version confirmed), `config` jsonb (every variant attribute present with an explicit `state` of known, unknown or not_applicable; versioned by `schema_version`), `config_hash` (SHA-256 of the stored `config` text), `source` (vin_decode, manual; the vehicle's), `confirmed_by`, `confirmed_at`, `schema_version`; `(workspace_id, id)` UNIQUE for B4's composite FKs | **Immutable** (UPDATE, DELETE and TRUNCATE blocked by trigger for every role, and by grants); created only by the confirm transaction (see "Vehicle context rules"). Every confirmation is its own snapshot, so a second confirmation of the same version records its own confirmer. B8c: the one exception is a DELETE by `carvis_maintenance`, whose policy shows only the snapshots of a due user's personal workspace; a shop's snapshots stay, `confirmed_by` then pointing to the emptied user row |
| `conversations` | `user_id` (the verified principal, set by trigger), `vehicle_snapshot_id` NOT NULL (composite FK `(workspace_id, vehicle_snapshot_id)`; set at creation, immutable), `created_at`, `last_activity_at`, `ended_at`, `end_reason` (superseded, vehicle_archived, user); per-conversation derived state `work_component`, `work_operation`, `work_spec_type`, `pending_question`, `grounded_turn_id` (composite FK to a turn of the same conversation), `visual_hypothesis` jsonb, `state_version`; at most one open conversation per user (partial UNIQUE); no stored `title` (B6, O-8): the history list derives a preview from the first question still held, which expires with the turn text | Created only from a snapshot at its vehicle's current version of a non-archived vehicle, ending the user's other open conversations and their calls in the same transaction (B4). Ended is terminal; only the owner ends it (a switch ends only the user's own), except the archive cascade, which may end another member's conversation only in the transaction that archives its vehicle (the guard compares `vehicles.archived_xact`, stamped by the vehicle guard on archive and cleared on restore, with `pg_current_xact_id()`; a NULL or other stamp refuses); a call of another member is ended only with `conversation_ended` when `conversations.ended_xact` (stamped by the conversation guard on end) is the current transaction. Neither stamp is granted to any role, and the guards never take it from the caller; ending clears the derived state (B4, O-8, owner-approved 2026-12-11). Per retention decision (ADR-0009). Since B5a (N-8) readable only by its user, with its calls, turns and events; the archive cascade runs as `carvis_cascade` ([04](04-identity-tenancy-rls.md) "Policy scope") |
| `calls` | `conversation_id` (composite FK `(workspace_id, conversation_id)` to `conversations`), `generation` (UNIQUE with conversation; derived, never reused), `vapi_call_id` UNIQUE NULL, `status` (created, bound, active, ended, failed; at most one open call per conversation, a new call supersedes it), `end_reason` (superseded, conversation_ended, app, provider) (B4); `bind_nonce_hash` (removed at the bind or the end), `bind_expires_at`, `bound_at`, `live_until` (until when Vapi's last "this call is live" counts; set by the database to 60 s, never past an hour after the bind) (B5c). **Current** is a `created` call, which no provider knows, or an `active` one whose `live_until` has not passed; a `bound` call is not current yet | Metadata retained; no raw audio stored. Ended and failed are terminal; only the conversation's owner ends a call, except the conversation-end cascade, which may end another member's call only in the transaction that ends its conversation (B4) |
| `turns` | `call_id`, `seq` UNIQUE with call, `question_text`, `answer_text`, `outcome` (answered, refused, clarification, error), `refusal_reason`, `conversation_id` NOT NULL, `vehicle_snapshot_id` NOT NULL (equal to the conversation's by constraint: composite FK `(workspace_id, conversation_id, vehicle_snapshot_id)` to the UNIQUE key `(workspace_id, id, vehicle_snapshot_id)` on `conversations`, and composite FK `(workspace_id, conversation_id, call_id)` to the UNIQUE key `(workspace_id, conversation_id, id)` on `calls`), `tool_call_id` UNIQUE with call (B4: dedupe is per call, 06), `latency_ms`; `seq` and every link column are derived from the call by trigger; `created_xact` (xid8, B6a): the inserting top-level transaction, set by column default, with no INSERT or UPDATE grant to any role, NULL for turns written before B6a | Full text 90 days, then text nulled and metadata kept (D-4, owner 2026-12-11). B8a clears both texts at 88 days (2112 hours), so that a pass that fails or a server that is down for a day does not break the limit |
| `evidence_references` | B6a: `workspace_id`, `conversation_id`, `turn_id` (composite FK `(workspace_id, conversation_id, turn_id)` to `turns`, all NOT NULL), `ordinal` (citation order 1–32, derived), `evidence_id` (with `digest` a foreign key to `evidence_records (id, digest)`, and the record must be in a scope of the turn's workspace: B7a-1), `state_version` (as recorded, opaque), `digest` (64 lowercase hex), `created_at`. Written only in the transaction that inserted the turn (both `turns.created_xact` and `turns.created_at` must be the current transaction's; the pair survives a logical restore), insert-only for every runtime role, visible exactly when its turn is. `revision_id`, `page`, `excerpt_sha256` and `conditions` are not stored: B7f resolves them from the recorded evidence version (B6 O-7) | Kept with the turn; withdrawn evidence renders "source withdrawn" |
| `feedback` | B6b: `workspace_id`, `conversation_id`, `turn_id` (composite FK `(workspace_id, conversation_id, turn_id)` to `turns`, all NOT NULL), `user_id` (the verified principal), `kind` (incorrect, unhelpful, missing), `created_at`; one report per turn (`turn_id` UNIQUE); B8b (`0017_feedback_comment`): `comment` text NULL, 1 to 500 characters and not only white space, written once with the report. The caller supplies only `turn_id`, `kind` and the comment; the rest is derived by trigger from the caller's own turn. `carvis_worker` reads every column except `comment`. `status` (reviewer triage) comes with a later operator package | User-deletable by its author while a current member of the workspace (afterwards account deletion, B8, removes it), together with the Idempotency-Key row that created it; never updated by the user. Kept until the user deletes the report or the account (ADR-0009); the comment alone is set to NULL at 88 days (B8b, D-4's 90 days) |
| `work_orders` | M4-8a (`0021_work_orders`, ADR-0012; "jobs" in the API and app; `carvis.jobs` is the background queue): `workspace_id` (a shop only: the guard refuses a personal workspace), `vehicle_id` (composite FK `(workspace_id, vehicle_id)`; an active vehicle when created), `vehicle_snapshot_id` (NULL until started; composite FK `(workspace_id, vehicle_snapshot_id)`; set only by the start, a snapshot of the job's vehicle at its current version, then fixed), `title` (1–120, not blank), `reference` (an optional repair-order number, 1–40), `assignee_user_id` (NULL or an active member of the shop, checked by the definer trigger `work_orders_assignee`), `status` (scheduled, in_progress, completed, cancelled), `created_by` (the caller), `created_at`, `started_at`, `completed_at`, `completed_by` (set by the guard from the caller), `completion_summary` (NULL or 1–1000, written once with the completion), `version` (incremented by trigger on every change); `(workspace_id, id)` UNIQUE | Transitions by `work_orders_guard`: scheduled → in_progress (start) or cancelled; in_progress → completed or cancelled; completed → in_progress (reopen, which clears `completed_at`, `completed_by` and the summary); cancelled is terminal. Row policies by role: a manager (`owner`, `admin`) reads and changes every job of the shop; a technician (`member`) reads, starts and completes only jobs assigned to it, creates only for itself and cancels only its own scheduled draft. `carvis_app` may change only `status`, `vehicle_snapshot_id`, `assignee_user_id` and `completion_summary`; no DELETE. A shop work record, kept with the shop ("Ownership and deletion"); `carvis_worker` has no access. From M4-8c (`0023_fixture_jobs`) `carvis_loader` reads and inserts the job rows (vehicles, snapshots, jobs, observations, events) of fixture shops only; on those five tables the trigger `loader_fixture_only`, which sorts before every other trigger, refuses its row for any other shop before another trigger can answer ([04](04-identity-tenancy-rls.md), "Loading evidence") |
| `invitations` | M4-8b (`0022_shops_invitations`, ADR-0012): `workspace_id` (a shop: the guard refuses a personal workspace and a fixture shop), `role` (`member` only), `token_hash` (SHA-256, hex, of a 32-byte random token that is returned once and never stored; UNIQUE), `created_by`, `created_at`, `expires_at` (`created_at` + 168 hours), `revoked_at`, `accepted_by`, `accepted_at` (both or neither; never with `revoked_at`) | A manager of the shop reads, creates and revokes (`carvis_app` may read every column but `token_hash`, may update only `revoked_at`). Accepted once, through `accept_invitation` only, which sets `accepted_by`; the guard sets both times and refuses any change to a closed invitation. No DELETE. A shop's record, kept with the shop; at an account purge `created_by` and `accepted_by` point to the emptied row |
| `observations` | M4-8a: `workspace_id`, `work_order_id` (composite FK `(workspace_id, work_order_id)`), `author_user_id` (the caller, the job's assignee while it is in progress), `text` (1–500, not blank; NULL only after the author's account purge), `created_at`, `acknowledged_by`, `acknowledged_at` (set by trigger; both or neither); `(workspace_id, work_order_id, id)` UNIQUE | Readable with its job. Sent by the assignee of an in-progress job; a manager acknowledges it once (`carvis_app` may update only `acknowledged_by`, and only from NULL to itself); otherwise immutable, no DELETE. The text is set to NULL when the author's account is purged; the row stays |
| `work_order_events` | M4-8a: `workspace_id`, `work_order_id` (composite FK), `kind` (created, assigned, started, observation_sent, observation_acknowledged, completed, reopened, cancelled), `actor_user_id` (the caller, by policy), `at` (default `now()`), `observation_id` (exactly for the two observation kinds; composite FK `(workspace_id, work_order_id, observation_id)` so it is one of the job's). No free text | **Append-only** (UPDATE, DELETE and TRUNCATE blocked by trigger for every role); `carvis_app` may insert for a job it may read, and has no SELECT (no read route yet). Kept with the shop |
| `brain_scopes` | `workspace_id` NULL for the one global scope, `synthetic` (tied to the workspace's marker by a composite foreign key) (B7a-1, `0011_knowledge`) | Immutable |
| `source_documents` | `scope_id`, `title`, `publisher`, type, `provenance`, `synthetic`. `title`, `publisher` and `provenance` are NULL only once the document's right has ended (source removal, `0018_source_removal`, which also dropped `source_documents_synthetic_only`). Rows come only from an operator's entry file, through `carvis_loader`, which can add to synthetic sources only, also after that constraint is gone (B7b-1). No `created_by`: an operator is not a user | Immutable, except the erasure below; no runtime role writes it |
| `source_rights` | `document_id`, `ordinal` (by trigger; always 1, since there is one row), basis, `reference` (not readable by `carvis_app`), four explicit permissions without defaults (store, parse in a cloud service, send to an external model, show an excerpt) (B7a-1). **Exactly one row per document** ([13](13-evidence-protocol.md) §6.1, §9; B7a-2, `0016_evidence_decisions`): `source_rights_one_row` refuses a second one, and a deferred foreign key refuses a document without one at its commit | Immutable. A changed permission is a new document; an ended one is the final decision `end_rights` (B7a-2), after which no decision about the document's records is accepted. An entry file brings a document's first row; one that differs from what is stored is refused (B7b-1) |
| `document_revisions` | `document_id`, `sha256` UNIQUE per document, `revision_label` (B7a-1; NULL once erased). The parser and its version are on each fragment. For a structured source `sha256` is that of the draft file (B7b-1); for a parsed one, that of the registered original, with its media type (B7b-2). The original itself is kept outside the database | Immutable |
| `source_fragments` | `revision_id`, original text, page, section, parser and version (B7a-1); text, section and locator NULL once erased | Immutable, except the erasure below |
| `vocabulary` | Keys by kind (component, operation, property, tool, make, model and so on), added only by reviewed migrations (B7a-1). A key never contains a place: position is `axle`, `side`, `level`, `depth` | Immutable |
| `evidence_records` | `scope_id`, `content` (canonical JSON text of contract `carvis-evidence/1`, `backend/brain/contracts.py`) and columns the database derives from it: `digest` (SHA-256), kind, subject, make, model, years, revision (B7a-1). Other applicability stays in `content`. State, version and withdrawal are not columns of the record; they follow from its decisions (`brain_decisions`, B7a-2) | Immutable |
| `evidence_dependencies` | One row per `requires` entry of a record, derived by trigger; targets exist before and lie in the same scope (B7a-1) | Immutable |
| `brain_updates`, `brain_decisions`, `brain_ended_documents` | B7a-2 (`0016_evidence_decisions`), as [13](13-evidence-protocol.md) §6.1 defines them. An update has a number, the head before it, its kind, its content and its head. Its insert trigger fills the other two: the decisions (record, version, decision, reason, digest) and the documents whose right has ended. Who decided is the database login, not a CARVIS user. Roles and the window: [04](04-identity-tenancy-rls.md) "Deciding about evidence" | **Append-only** for every role, the owner included; no role that a server uses can write them |
| `coverage_manifests`, `coverage_items` | scope, vehicle/component matrix, `version`, `status` | Versioned |
| `webhook_events` | `workspace_id`, `call_id` (composite FK `(workspace_id, call_id)` to `calls`; B5 resolves `vapi_call_id` to it before writing), `event_key`, `(call_id, event_key)` UNIQUE, `response` jsonb (the stored structured result returned for a duplicate on the current call, a technical answer only after a new evaluation, [13](13-evidence-protocol.md) §5; replacing `response_hash`; the B4 store refuses an exact, case-insensitive denylist of vehicle-bearing keys (`vehicle`, `vehicle_summary`, `vehicle_on_file`, `confirmed_vehicle`, `vehicle_model`, `memory`, `config`, `vin`) at any depth and JSON encoded inside a string; other keys and free text are not inspected, so B5 must build stored results from an allowlist), `received_at` (B4) | Deleted after 14 days (336 hours) by the retention purge (B8b; ADR-0009) |
| `idempotency_keys` | B4 (`0006`): `workspace_id`, `user_id`, `operation`, `key` (the client's text), `fingerprint`, `status_code`, `response` (a stored 2xx body, which may hold a VIN), `created_at`; no ID | Deleted after 24 hours by the retention purge (B8b; the contract's minimum, [05](05-api-v1.md)); deleting feedback deletes its key at once |
| `jobs` | `kind`, `status`, `attempts`, `next_run_at`, `workspace_id` NULL for maintenance, `payload`, `locked_by` | Purged 30 days after completion |
| `audit_events` | B8a: `created_at`, `workspace_id`, `actor_user_id`, `action` (a closed list: `call_bind_conflict`, `retention_purge`, and `voice_routing` with its code columns since VC-4a, below), `target_id`, `request_id`, `row_count`; a CHECK fixes which of them each action has. No free text and no JSON. No foreign keys: an event outlives what it names. The time and the actor are set by trigger, which also proves that a conflict names a call of the current user | **Append-only** (UPDATE, DELETE and TRUNCATE blocked by trigger for every role, and by grants); no runtime role can read it. Kept 1 year (D-4): deleting older events comes with the rest of B8. An account's purge leaves its events unchanged (they cannot be updated): `actor_user_id` then names only the emptied, pseudonymous user row (B8c) |
| `usage_events` | actor, workspace, action, target, request_id; no transcripts or PII payloads | Not created yet |

## Indexes

Indexes on tenant tables lead with `workspace_id`: conversations `(workspace_id, last_activity_at DESC)` and,
for the history list, `(workspace_id, user_id, id DESC)` (B6a), turns `(call_id, seq)`, vehicles
`(workspace_id, archived_at)`, evidence_references `(workspace_id, turn_id, ordinal)` (B6a), feedback
`(workspace_id, created_at)`. The purge is cross-tenant: `turns_purge_idx` on turns `(created_at, id)`, only turns that
still hold text (B8a); `feedback_purge_idx` on feedback `(created_at)`, only reports with a comment,
`webhook_events_purge_idx` on `(received_at)` and `idempotency_keys_purge_idx` on `(created_at)` (B8b).
`evidence_records` carries one btree index, on scope, component, operation and property (B7a-1). Every table with `workspace_id` has RLS enabled and forced
([04-identity-tenancy-rls.md](04-identity-tenancy-rls.md)).

## Immutability rules

`vehicle_snapshots` and `audit_events` reject UPDATE and DELETE for every application role, and every
Brain table (B7a-1, and the three of B7a-2) rejects UPDATE, DELETE and TRUNCATE for every role, its owner included; the tests in [10-threat-model-and-tests.md](10-threat-model-and-tests.md)
assert this through the application role, not only through the owner.

**The one exception: erasing an ended source** (source removal, `0018_source_removal`). The insert of a document into
`brain_ended_documents` (by `end_rights` or `recover`, so only after every record of it is withdrawn) erases, in the same
transaction, the text that came from it: `title`, `publisher` and `provenance` of `source_documents`, `revision_label`,
the fragments' text, section and locator, the content of each record down to what finds it and what it blocks
(`carvis-erased/1`: kind, subject, applicability, unresolved, requirements and the source's IDs; no body, excerpt or
section) with `procedure_key` replaced by a hash, and `answer_text` of every turn that cited one of its records. A guard
admits an UPDATE only of those columns, only to exactly that value, and only for an ended document; DELETE and TRUNCATE
stay refused. A row of an ended document is never inserted again. The erasing function belongs to `carvis_keeper`, which
must see every row (a permissive `true` policy, and no restrictive one, on each of the seven tables it reads or changes) or the erasure refuses
(`brain_erase_sight`). `webhook_events` stores no answer text and is not touched. Backups, the register's entry files and
copies outside the database are erased by their own rules ([07](07-brain.md)).

## Vehicle context rules

Bounded B3–B5 design review (2026-11-24); invariants are enforced in B3, B4, B5 and B7d/B7e as noted in
[12-m2-roadmap.md](12-m2-roadmap.md).

- A snapshot is created only by the authenticated technician's confirmation (`POST /v1/vehicles/{id}/confirm`)
  of a non-archived vehicle in their workspace, at the vehicle version they saw; a stale version is refused.
  Mechanism (B3a, `0005_garage`): the confirmation is an `INSERT` of `(vehicle_id, vehicle_version)` into
  `vehicle_snapshots`, the only columns `carvis_app` may supply. A `BEFORE INSERT` trigger, running as the
  inserting role, locks the vehicle `FOR SHARE` through row-level security, refuses a vehicle that is not visible
  (identically to a nonexistent one), archived or not at that version, and derives every other column from the
  locked row and the verified `app.user_id`. No DML path (`INSERT`, `MERGE`; `COPY FROM` is refused under RLS)
  creates a snapshot any other way; DDL authority over the table (owner, superuser) is outside the runtime
  boundary.
- A conversation is created only for a snapshot of a non-archived vehicle in the caller's workspace, and is bound to
  that snapshot for its whole life. Switching vehicles ends the conversation and its
  active call, and a new conversation starts with the new snapshot. Derived state (pending question, work
  context, grounded answer, camera request) never crosses a conversation boundary. Ending the call also discards
  the voice agent's context and cuts audio in flight; speech already played before the switch was produced for
  the old vehicle while it was current. That residual is validated by Vapi gate G-V6 and the real spoken-output
  tests (D-14, M5).
- Every technical request is evaluated against its conversation's snapshot and call generation, captured when the
  request begins; retrieval and verification read configuration only from the snapshot, never from `vehicles`.
  The answer is released only if that call is still the conversation's active generation, checked in the
  transaction that persists the turn.
- Cross-table links to snapshots, conversations and calls are composite foreign keys including `workspace_id`,
  because foreign-key checks are not subject to RLS. Every column of each of these composite keys is NOT NULL,
  so no NULL component can make PostgreSQL skip the check (default `MATCH SIMPLE`); B4 tests insert a turn with
  each component pointing elsewhere and expect a violation. Only the authenticated app path sets a conversation's
  snapshot, never a voice-agent tool.

## Ownership and deletion

**Account deletion** (B8c, `0019_account_deletion`; contract in [05](05-api-v1.md), roles and functions in
[04](04-identity-tenancy-rls.md) "Account lifecycle"). `DELETE /v1/me` ends the caller's open conversation and its call
and sets `deleting` with a date 30 days (720 hours) ahead; until then only the three account routes answer, and restore
returns the account unchanged. An hour after the date the API process purges it, in one transaction, after the identity
provider and Vapi have deleted their records ([09](09-deployment-operations.md), "Account purge"):

| Deleted | Kept, pseudonymized | Kept, not the user's |
| --- | --- | --- |
| The user's conversations, calls, turns, evidence references, webhook results, feedback (in every workspace, also one the user has left) and Idempotency-Key rows; the personal workspace's vehicles and snapshots; `email` and `display_name` | The `users` row (ID, status `deleted`, `created_at`, `updated_at`; issuer and subject overwritten 24 hours later), the personal workspace's row (`Personal`), the memberships (role, times), and `audit_events` that name the ID. None holds a name, e-mail, VIN, question or answer, and after the 24 hours none can be matched to a sign-in | A shop's vehicles and snapshots, also those the user confirmed; other members' work; a shop's work orders, observations and their events (M4-8a): the rows stay, but the text of the user's observations and the completion summary of jobs the user completed are set to NULL, and jobs assigned to the user become unassigned; titles and references stay (shop work records, ADR-0012); a shop's invitations, whose `created_by` and `accepted_by` point to the emptied row (M4-8b) |

Purged data persists in backups until they expire ([09](09-deployment-operations.md) "Backups and recovery").
`backend/tests/test_b8c_register.py` classifies every column of schema `carvis` as deleted, emptied or kept, with a
reason; a column added without an entry fails CI.

**A shop's owners.** Rule: *a shop that has an active member has an active owner* ("active" is `users.status = 'active'`).
The only active owner of a shop with another active member cannot request deletion (409 `shop_needs_owner`) until they
name another owner (`PUT /v1/workspaces/{id}/owners/{user_id}`; nobody's role is taken away). A lone owner may leave;
the shop stays, without active members. A member who restores their account becomes owner of a shop of theirs that has
no other active owner, but only through a membership read again under that shop's lock (owner, 2026-12-18, condition 7).
The loader, `create_shop` and `accept_invitation` (M4-8b) are held to the same rule by `memberships_active_owner`; an
invitation to a shop without an active owner admits nobody. A demonstration shop is a shop here: its only active owner,
with another active member, gets 409 `shop_needs_owner`; whose only owner is purged, it stays, as any shop, until a
retention rule removes empty shops (none yet). Removing members, closing shops and deleting a real shop's vehicles come
with the package that lets real people leave shops.

Operator-owned global Brain data (`source_documents` with scope `global`) is never deleted by user actions.

**Export** (B8d, `GET /v1/me/export`, [05](05-api-v1.md)). The caller's profile, memberships (workspace name and own
role), personal vehicles (archived too) and snapshots, the shop snapshots the caller confirmed or used, the caller's own conversations,
calls (without `bind_nonce_hash`), turns, evidence references and feedback (with its comment while one is held), read as `carvis_app` under row-level
security in one read-only snapshot. Not exported yet: shop work orders and observations (M4-8a; a later package). Not exported: a shop's vehicles, `webhook_events` and `idempotency_keys` (technical
copies of calls, turns and requests that expire), and `audit_events` (no runtime role may read them). Rows in a workspace
the caller no longer belongs to are not shown, as in history. Each turn carries its `resolved_question` and its
`delivery` (VC-4a); `voice_sessions` is not exported (keys and times of a live session, no record the user created).

## Voice sessions and delivery (ADR-0013; VC-4a built, migration `0024_voice_sessions`)

[ADR-0013](../decisions/0013-voice-conversation-architecture.md) (accepted 2026-12-20) adds, in one class B migration
(roadmap 15, VC-4a, `0024_voice_sessions`):
- `voice_sessions`: one row per voice session, keyed by its call generation (`id` is the call's ID; composite FK
  `(workspace_id, conversation_id, id)` to `calls`, ON DELETE CASCADE), with `user_id`, `conversation_id`,
  `created_at` and `last_activity_at`: keys and times only. Owner-only, forced row-level security: the app reads,
  touches (`last_activity_at` only) and deletes its user's own rows, and inserts one only for its user's own voice call
  (no bind nonce, no Vapi call ID). Deleted at End and when the user starts another session; `carvis.purge_expired()`
  deletes a row 23 hours after its last utterance (the hourly pass keeps it within 24 hours); deleted with the account
  (with its call); never exported (it holds no record the user created). The session context columns (last resolved
  subject, pending clarification, the last turn summaries, follow-up window state) come with the resolver in VC-4b;
- `turns.resolved_question` (the standalone question the Brain answered, 1 to 2,000 characters; NULL until VC-4b
  records one; text under the 90-day rule of ADR-0009, cleared by the purge with the other texts; in the export);
- the turn's delivery and warning state (ADR-0013 §4 and its owner amendment): `delivery` (`complete` or `interrupted`),
  `delivery_segment` (the segment reached, 1-based) and `delivery_segments` (the count; a CHECK fixes their shape for
  each delivery), `warning` (`generated`, `partial`, `played`, `acknowledged`; NULL when the answer has none) and
  `warning_noticed` (only while `partial`, or `generated` on a session that is over: the unheard-warning notice was heard
  in full). The app updates only these
  columns of its user's own turns (`turns_owner_delivery`), through `POST /v1/turns/{id}/delivery`; the trigger
  `turns_warning_guard` admits only NULL → generated, generated → partial, played or acknowledged, partial → played or
  acknowledged, played → acknowledged (acknowledged is final; only the API's explicit tap writes it), and refuses anything else with `turns_warning_transition`. Kept with
  the turn; in the export as the turn's `delivery`;
- `audit_events`: the action `voice_routing` (ADR-0013 M8) and its columns, codes and keys only: `turn_id`, `intent`,
  `route`, `model`, `model_version`, `schema_result`, `grounding_result`, `guard_result`, `fallback`,
  `inherited_slots` (slot names), `confidence_bucket`, `phrase` (a phrase ID), `outcome`, `elapsed_ms`. Every code
  matches `^[a-z0-9_]{1,64}$`, so no text fits; the CHECK fixes which columns the action has. The app inserts one per
  utterance (policy `audit_events_voice_insert`); the admit trigger sets the actor and proves the target is a call of
  the current user and the turn one of that call. Append-only and unreadable to runtime roles, as before.

The vehicle stays the conversation's confirmed snapshot; nothing here can name or change it.
