# 12 — M2 roadmap and owner decisions

Process: small, independently reviewable PRs; tests first; each PR states scope, security and
migration/rollback notes, and passes `scripts/verify.sh` and CI. **The implementer never merges its
own PR.** Nothing here authorizes provider, production or infrastructure changes.

## Track A — immediately safe security fixes

Independent of identity, database and issuer choices; no new infrastructure; no iOS contract change;
each reversible by revert. Owner approved Track A as the first implementation phase, starting with
A1, **after this documentation PR is reviewed and merged**.

| PR | Change | Why safe now |
| --- | --- | --- |
| **A1 (first)** | `/vapi-tool` fails closed: refuse to boot outside local if `VAPI_WEBHOOK_SECRET` is empty; `hmac.compare_digest`; tests for unset, empty, wrong, correct secret | Render already sets the secret; behavior with a secret is unchanged |
| A2 | `/upload` operator-gated by a required `CARVIS_OPERATOR_TOKEN`; 50 MiB streaming cap; `%PDF-` magic check; reject before any LlamaParse call | `/upload` is not used by the iOS app [V] |
| A3 | `bind_call` refuses re-binding a `vapi_call_id` mapped to a different session (idempotent re-bind allowed); prune `_calls`; cap and throttle unauthenticated `POST /conversation/sessions` | Shapes unchanged; interim until B5 |
| A4 | Remove silent `shop_demo`, `hackutd`, `george_specs` defaults outside local | Startup error only in misconfigured environments |
| A5 | Pin dependencies with a lockfile; move pytest out of runtime; stop sourcing `.env` as shell; Render plan off Free (owner action) | No behavior change |
| A6 | Request-size caps; generic 503 messages (no `str(exc)`); structured logging scaffold without transcripts | No contract change |

Not in Track A: authenticating `/vision-query` or `/conversation/sessions`, removing caller-supplied
`shop_id`, the sessionless legacy lookup, Vapi binding redesign, identity, RLS, evidence activation.

## Track B — architecture-dependent

| PR | Scope | Depends on |
| --- | --- | --- |
| B1 | `Settings`, `/healthz`, `/readyz`, request IDs, PostgreSQL in CI, Alembic baseline with upgrade/downgrade/linear-history jobs, provider-neutral role-creation migration; vendor-independent (no provider provisioning, no issuer- or host-specific roles, grants or connection assumptions; those move to B2) | D-1 (accepted 2026-11-22) |
| B2a | Connection and role hardening, token verifier: B1 deferred N2 (host/port arity) and N3 (service files); request-path engine; `carvis_bootstrap`/`carvis_provisioner` roles, default-function-privilege revokes, issuer-role revokes and adopted-role preflight; owner-run runtime-login check/grant command; readiness role switch and login self-check; JWT verifier with fake JWKS tests, not wired to routes. T3, 90 min | B1; D-2 (ADR-0002), ADR-0003 |
| B2b-1 | Users, workspaces, memberships with forced RLS; `ensure_principal` provisioning; reusable catalog check; database-level isolation tests ([04](04-identity-tenancy-rls.md) "Validation" 1, 2, 6, 7, 8, 10, 12–15). T3 (owner split of B2b's 150 min, 2026-11-24), 90 min | B2a |
| B2b-2 | Two-phase `after_begin` session context (`db/context.py`); app-level harness: pool leak, interleaving, rollback, fail-closed layers ([04](04-identity-tenancy-rls.md) "Validation" 3, 4, 5, 16). T3, 60 min | B2b-1 |
| B2c | `/v1` auth dependency, `GET /v1/me`, `GET /v1/workspaces`, `/v1`-scoped error envelope, OpenAPI snapshot; **API contract freeze** (frozen/provisional, iOS agreement through shared contract tests, ADR-0004). T4, 120 min | B2b-2; ADR-0004 |
| B3 | Garage: vehicles, snapshots with immutability triggers, VIN validation, `/v1/vehicles*`; the confirm transaction as the only snapshot-creation path (vehicle version bound, archived refused, `workspace_id` and composite FKs, unknown versus not-applicable attributes); `Idempotency-Key` on create and confirm; `X-Workspace-Id` validation (first workspace-scoped route). `POST /v1/vehicles/decode` stays provisional | B2c |
| B4 | Durable conversations, calls, turns, `webhook_events`; PostgreSQL-backed `ConversationStore` behind the existing interface; restart-durability tests; conversation bound to one snapshot of a non-archived vehicle at creation, a switch ends conversation and call, per-conversation derived state (including any visual hypothesis), `turns.vehicle_snapshot_id` NOT NULL with workspace-scoped composite links; carry-forward (design-review N3): the server ends the user's other open conversations and their calls in the same transaction that creates a new conversation, before the new context is usable; acceptance: switch between a request and its release releases nothing for the old vehicle. Carry-forward from B3b (owner, 2026-11-25, no reactivation after restore): (a) archiving a vehicle ends its open conversations and their calls in the archive transaction, and an in-flight answer is released for nothing; (b) a turn is refused on an ended conversation, or on a conversation whose vehicle is archived or whose snapshot version is no longer current; (c) nothing reopens an ended conversation; (d) a conversation is created only from a snapshot at the vehicle's current version of a non-archived vehicle; acceptance: archive, restore, then a turn on the old conversation is refused and the old snapshot cannot start a new conversation. Non-serving: schema, store and tests; the live serving path is wired by B5 (B4 design O-1, O-2, owner-approved 2026-12-11). The owner approved all ten B4 design resolutions, O-1 to O-10, on 2026-12-11; B4 merged as #34 | B3 |
| B5 | Vapi ingress v2 ([06](06-vapi-ingress.md)): credential, bind proof, `resolve_call`, dedupe, `call_not_ready`; flagged removal of payload-trusting bind and sessionless path; `confirm_vehicle` without authority; replay only on the current call; acceptance: replay after a switch and a model claiming spoken confirmation change nothing. carry-forward: validate that ending a call cuts in-flight audio (G-V6 covers only tool-call retries; add the check to the gate set or the D-14 spoken-output tests); CAR-019 proposal tool only under D-19, with its confirmation on P06. Moved from B4: `POST /v1/conversations`; wiring the B4 durable store into `/vapi-tool` and the call routes; first production writer of turn text, pending questions and stored responses, gated on D-4; v2 tool-result shape without vehicle summaries (B4 I-45), built from an allowlist of result fields, since the B4 store's vehicle-key denylist is exact-key only (B4 review N-1); Owner, 2026-12-11: transcript text stored under D-4 retention (ADR-0009); N-8, database-level user-scoped transcript read isolation, after design review and with cross-user access tests; N-8's cross-user tests include `evidence_references` (visibility follows the turn) and the B6 history routes, and N-8 must not make `turns` visible to a non-owner through another path (B6a); if B5 merges after B6a, rerun B6's T-N8-1 against N-8's real policy. Split into B5a to B5e (below) | B4; D-4; gates G-V1…G-V6 for B5e (D-9; sequencing below) |
| B6 | Evidence references, history, feedback endpoints. Split (2026-12-12): **B6a** evidence references (migration `0008_history`; written only with their turn, insert-only, no foreign key on `evidence_id` until B7a) and the history reads (`GET /v1/conversations`, `/{id}`, `GET /v1/turns/{id}`; evidence `status: unresolved`); **B6b** feedback (migration `0009_feedback`; `POST` and `DELETE /v1/turns/{id}/feedback`): the three categories, one report per turn, shown in history, and deletion of the user's own report with its Idempotency-Key row; P13's optional comment moves to B8 (owner, 2026-12-12) | B4 |
| B7a–f | Brain in PostgreSQL ([07](07-brain.md)), split below | B2c, D-8 architecture (D-8 split below) |
| B8a | The part of B8 that B5c and B5d need first (2026-12-12): append-only `audit_events`; turn text cleared at 88 days by the API process itself, at start and every hour (migration `0013_retention`, [09](09-deployment-operations.md) "Retention") | B5b (migration order), D-4 |
| B8b | P13's optional feedback comment and the rest of the purge (migration `0017_feedback_comment`): `feedback.comment` (at most 500 characters, written once, unreadable by the worker), switched by `CARVIS_FEEDBACK_COMMENTS` (default off) and shown as `features.feedback_comment` in `GET /v1/me`; `purge_expired()` also clears comments at 88 days and deletes webhook results after 14 days and Idempotency-Key rows after 24 hours ([09](09-deployment-operations.md) "Retention") | B8a, B6b, B7a-2 (migration order) |
| B8 | The rest. Account deletion/export and retention jobs; D-4 deletion and disclosure reconciliation (below). P13's optional feedback comment (owner decisions O-2 and 2026-12-12): at most 500 characters, kept 90 days under D-4 and then removed, with the category kept. It is built together with the purge it depends on, and is kept out of Idempotency-Key rows, logs and worker reads. An earlier design of the comment and its purge exists and is an input to B8's design. The iOS app hides the comment field while comments are switched off, so the server must let the app read whether they are on. **Deleting audit events after one year (D-4) is part of B8 and must ship before the oldest event is a year old** (not before December 2027); `audit_events` refuses DELETE until then. Account deletion also removes feedback and its Idempotency-Key rows in workspaces the user no longer belongs to (O-13) | B2c–B4, B5a–B5d, B6, D-4 |
| B8c | Account deletion and a shop's owners (migration `0019_account_deletion`; design note rev 3, owner 2026-12-18 conditions 7–9): `users.delete_after`; role `carvis_account` with `request_account_deletion`, `restore_account` (rule 3 only after a membership read again under the shop's lock), `name_shop_owner`, `shop_members`; the loader trigger `memberships_active_owner`; `carvis_maintenance`'s `account_due`, `purge_account`, `forget_identities`; routes `DELETE /v1/me`, `GET /v1/me/deletion`, `POST /v1/me/restore`, `GET /v1/workspaces/{id}/members`, `PUT /v1/workspaces/{id}/owners/{user_id}` ([05](05-api-v1.md)); the hourly account pass after retention, which deletes Vapi's and the identity provider's records first ([09](09-deployment-operations.md) "Account purge", `CARVIS_IDENTITY_ADMIN_KEY`). Differences from the design: migration 0019, not 0017 (B8b took 0017, source removal 0018); the trigger is immediate; the pass has no step "end an open conversation" (the purge deletes it). Live deletion at the providers is gate G8 (B10, B5e) | B8a, B8b, B8d, B7b-1, source removal (migration order) |
| B8d | The part of B8 that exports a user's data: `GET /v1/me/export` ([05](05-api-v1.md)); one document, one snapshot, no migration. It gets the feedback comment when both are merged | B5c, B6 |
| B9 | Authenticate `/vision-query`, `/upload` (no internal API: [13](13-evidence-protocol.md) §6), `/conversation/sessions`; SpacetimeDB retirement ([08](08-migration-and-spacetimedb.md)) | B5, iOS ready, D-3, D-6 |
| B10 | Staging and production pipeline, nightly dump, restore drill, alerts, runbooks; D-4 processor retention reconciliation (below); the restore runbook covers the `xid8` stamps of B4 (`vehicles.archived_xact`, `conversations.ended_xact`), which are compared with `pg_current_xact_id()` and assume the cluster's transaction counter never restarts; after a logical restore they must be reviewed (B6 round 1, F-1 class, E-11) | B1; D-5, D-7 (provisioning needs explicit owner authorization) |

Parallel: M3 corpus work after the B7 contract; iOS M4 consumes the contracts frozen at B2c.

**B5 split (2026-12-12).** Five serial packages, each its own PR:

| Package | Scope | Live in V1 traffic? |
| --- | --- | --- |
| B5a | N-8: transcripts readable only by their user (migration `0010_transcript_isolation`) | No behaviour change for any route |
| B5b | `POST /v1/conversations` and `resolve_call` | Additive route |
| B5c | Starting, binding and ending a call, with two provider checks (migration `0014_call_bind`) | Off everywhere until B5e; only automated tests run it |
| B5d | `/vapi-tool` version 2 ([06](06-vapi-ingress.md) "Version 2 of the tool webhook"; no migration); repeats as in [13](13-evidence-protocol.md) §5 (its case 29) | Off everywhere until B5e; only automated tests run it |
| B5e | Live validation (G-V1…G-V6, spoken output, audio cut-off), real fixtures, assistant configuration, activation | Only after the live validation |

**ADR-0013 (accepted by the owner on 2026-12-20).** B5a and B5b stay as they are.
B5c and B5d are superseded: their code stays dormant and off until the voice cutover (roadmap 15, VC-13), then is
deleted after any case their tests cover that the typed-path suites do not is ported. B5e becomes the **V-gate**
(roadmap 15, VC-12): live device validation of the new voice path, still the release gate, with D-14 and the
activation criteria below carried over (spoken values equal the approved text; audio stops when a session ends). G-V1
to G-V6 and D-9's Vapi limits apply only to Vapi, which gets no further evaluation arm. B7f is unaffected.

Owner, 2026-12-12: B5a to B5d may merge independently once each has met its mandatory reviews, tests, CI and security
requirements. Provider-dependent functionality that has not been validated stays disabled and inaccessible outside the
explicitly authorized test environment. B5e keeps the mandatory live validation before activation; no live call is
authorized yet.

**B5 and the live Vapi validation (D-9 sequencing, checked 2026-12-11).** There is no circular dependency. The
single owner-approved staging call observes provider behaviour (G-V1…G-V6) and does not need B5: it needs a staging
assistant and credential (D-9 provider authorization), a reachable endpoint that captures the payloads, and the
owner's approval of the call. B10's staging environment is one way to provide that endpoint. B5 is built and tested on
its branch against mocked provider shapes; the captured payloads become its fixtures and the adversarial bind tests run
against them (G15) before B5e activates ([06](06-vapi-ingress.md) "Implementation gates"), which also clears
ADR-0005's provisional points (its acceptance stays with the owner). Open points for B5's design: what creates the
server-created call that G-V5 needs before B5e activates (for example a harness), and whether the spoken-output-integrity
check can be observed before B5e activates; if it cannot, a further owner-approved call validates it before the D-14
release gate. This adds no merge dependency.

**D-4 reconciliation (owner, 2026-12-11).** Each package reconciles its part with the D-4 values (transcript text 90
days then metadata only, no raw audio storage, audit logs one year, 30-day deletion grace); no provider setting
changes outside its package and authorization.

- **B5:** Vapi recording, transcript and call-log storage settings, and the retention of Vapi and its
  sub-processors, reconciled with D-4 (observed under G-V4 in the D-9 call); turn text stored for D-4 expiry (the expiry job is B8a).
- **B8:** deletion behaviour reconciled with the 30-day grace, including provider-side call records; privacy
  disclosure text stating the D-4 periods and the processors involved, for the iOS surface (M4). ADR-0009's other
  mechanics (soft delete, anonymization, export, purge schedules) were accepted on 2026-12-13; the
  definition of the ownership transfer stays proposed until the owner confirms it with B8's design.
- **B10:** Supabase backup and log retention, the nightly dump's retention and the error tracker's retention
  reconciled with D-4, including how long purged data persists in backups.

**Bounded B3–B5 design review (2026-11-24, T4; owner direction of that date).** Vehicle context is
backend-authoritative end to end: one snapshot-creation path (B3), a conversation bound to one snapshot with a
switch ending it (B4), voice tools without vehicle authority (B5), and evaluation and release against the snapshot
and call generation captured when a request begins (B7d, B7e). The rules are in
[03-data-model.md](03-data-model.md) "Vehicle context rules", [06-vapi-ingress.md](06-vapi-ingress.md) steps 6 and 7
and [07-brain.md](07-brain.md) "Outcomes and response compiler". Conversational vehicle identification (CAR-019)
is a conditional enhancement limited to proposals inside a confirmed conversation (D-19) and needs no B3 or B4
change; the Stage S requirement is approved, the owner approved the serving mechanism's direction on 2026-12-11, and B7a's
design review finalizes it (D-20). B4 now depends on B3,
whose snapshot table its foreign keys reference.

B3 is split into serial rows B3a and B3b (owner, 2026-11-24), each its own draft PR titled `(M2 B3a)` and
`(M2 B3b)`. **B3a:** `vehicles` and `vehicle_snapshots` with forced RLS and exact grants, immutability, the confirm
transaction as the only snapshot-creation path, the catalog-check extension, North American VIN validation and
database-level tests (T3, no routes). **B3b** (depends on B3a): `/v1/vehicles*` and `POST /v1/vehicles/{id}/confirm`,
`X-Workspace-Id` validation, `Idempotency-Key` on create and confirm, the provisional decode route, the OpenAPI
snapshot and route-level cross-tenant tests. Owner decisions for B3a (2026-11-24): production variants are
`production_date` and `production_plant`; VINs stay unique per workspace including archived vehicles; the pilot VIN
rule is North American (US and Canada).

**Owner direction for B3b (2026-11-25):**

- **Restore.** Explicit restoration of archived vehicles is approved. It preserves vehicle identity and historical
  snapshots and never reactivates earlier conversations or stale vehicle context (B4 obligation in the B4 row).
- **VIN decode.** API-first NHTSA vPIC integration is approved. Decoded attributes are provisional until explicitly
  confirmed in-app. Only technician-confirmed attributes are persisted, and raw responses are never cached.
- **Public data.** The data strategy is public-data-first. D-18 (recall and TSB discovery) stays conditional within
  V1 and does not block release. Any other public integration needs its own implementation approval.
- **M3.** M3 preparation is complete; real corpus acquisition, technician coverage and qualified human review remain
  outstanding (M3 section).
- **Process.** CI optimization is closed. Engineering-process work proceeds only where it directly blocks V1.

B2 is split into serial rows B2a, B2b and B2c (owner, 2026-11-22), and B2b further into B2b-1 and
B2b-2 (table above), each its own draft PR titled `(M2 B2a)` and so on, each starting only after the
previous one merges. All rely on ADR-0002, ADR-0003 and ADR-0004, which the owner accepted on
2026-11-23. No row provisions Supabase, configures a provider or creates credentials.

## B7 Brain packages (approved split, subject to review)

Owner-approved decomposition on 2026-11-22 (D-12), subject to dependency and acceptance-criteria
review. **Non-serving boundary:** no package before B7f changes what is served; the existing
verified path keeps serving, and new tables, commands and gates run only in tests and staging
until B7f passes. Each package is its own PR at T4 (`docs/architecture/07-brain.md` and the evidence
code paths floor at T4). Migration order is linear (B7a, then B7b-1 and B7c, then B7e); B7b-2 and B7c
may run concurrently only with disjoint files and an agreed migration order (Concurrency rules in
[`../development-workflow.md`](../development-workflow.md)). Route changes in `backend/main.py` land
only in B7e and B7f (B6 owns its own history and feedback routes). B6 and B7a are coupled only
through `evidence_references`: B6 stores `evidence_id`, `state_version` and digest without a foreign
key, and B7a-1 adds the constraint (`0011_knowledge`). B7f requires
B7c, B7e, B5a–B5d and B6 merged; its activation switch is the only barrier that changes serving, and it needs
owner approval.

**D-8 split (owner, 2026-12-11).** The engineering dependency is cleared: ADR-0006 as amended by ADR-0010 is
accepted at the architectural level; D-13's detailed protocol was accepted on 2026-12-13 (ADR-0011). Authorized real-source
acquisition is a separate dependency: it remains mandatory before real ingestion, publication and real-world field
testing, and blocks no schema, tooling or isolated synthetic development. B7a's design review carried the D-13 T4
evidence protocol review (F1–F3 resolved, accepted by the owner on 2026-12-13, so dependent behaviour may be
implemented) and finalized the D-20 Stage S mechanism. Commercial connector architecture is deferred beyond V1; B7
and M2 are not designed around hypothetical external providers.

| Package | Scope | Depends on | Acceptance criteria |
| --- | --- | --- | --- |
| B7a-1 | Knowledge and evidence schema (migration `0011_knowledge`): scopes, sources with a rights log, revisions, fragments, vocabulary, immutable evidence records with their dependencies, content contract `carvis-evidence/1`, the D-20 synthetic partition, the foreign key and scope check of `evidence_references`. Holds for any D-13 protocol: no state, version, publication or counter. Only synthetic sources are accepted (`source_documents_synthetic_only`) | B2, B5a (migration order), D-8 architecture | Migration up/down on a scratch store; RLS and scope tests; every record immutable; real sources refused on the schema as shipped; nothing served |
| B7a-2 | Review decisions, evidence state and versions as the accepted D-13 protocol defines them ([13](13-evidence-protocol.md) §6.1; migration `0016_evidence_decisions`); one rights row per document, where `0011_knowledge` accepts more; refuses to verify or publish without rights or with something `unresolved`; records the reviewer's confirmations | B7a-1, B7b-1 (migration order); D-13 (accepted 2026-12-13) | Constraints reject activation without rights basis; append-only review decisions enforced; the accepted protocol's cases |
| B7b-1 | Entry files and the loader (migration `0015_knowledge_loader`): an operator's structured JSON becomes exactly the rows to insert, all `pending`; the ingestion writer role `carvis_loader`; a stable `procedure_key` per procedure of a revision, given in the file; only synthetic sources, in a synthetic scope; the operator command that creates the synthetic workspace, its scope and memberships, with the owner-presence trigger of [03](03-data-model.md); the first fixture source | B7a-1 | A file loads once, and again after a loss with the same IDs; what is loaded is `pending` only; synthetic fixtures cannot reach a real scope, and the role cannot add to a real source even when one exists; no network call; case 16 of [13](13-evidence-protocol.md) §8 |
| B7b-2 | The rest of operator ingestion, writing the same draft files: source registration before transmission, parser adapter (LlamaParse baseline), technical normalization, the parser extensions for limits and sequences, typed `pending` extraction with a stable `procedure_key`, terminology resolution. Not on the way to the first end-to-end slice on fixtures | B7b-1 | Normalization golden tests for every form listed in 07 "Knowledge construction"; no external call without a registered permission; extractions are `pending` only. **Required before the first real source is ingested (M3) and before B7f is switched on for real workspaces** |
| B7c | The operator commands of [13](13-evidence-protocol.md) §6 and §7 (`python -m brain.updates`, no migration), the register, replay and recovery; coverage tables, built from what is published | B7a-2 (coordinate with the B7b-1 loader) | The cases that 13 §8 gives to B7c pass on real PostgreSQL; reviewer ≠ publisher enforced |
| B7d | Query mapping (subject, operation, property, position, conditions, follow-up), authoritative scope enumeration with dependency closure; a reviewed term list in code, no discovery layer (D-15) | B7a-2 | The cases that [13](13-evidence-protocol.md) §8 gives to B7d; 07 "Authoritative-scope acceptance requirements"; the five completion requirements of ADR-0011; structured exact retrieval works without any discovery layer; scope limit refuses with `clarification` |
| B7e | Unified evidence gate, conflict and completeness evaluation, deterministic response compiler, outcomes, coverage manifest. Respects `allow_excerpt`; checks step applicability and that the steps are exactly 1 to `step_count` of one procedure and revision; labels every Stage S answer "Simulated data". Merged in #72 (2026-12-18): the compiler refuses any answer that would speak a record whose source does not allow excerpts, and the operator-only, read-only `python -m brain.coverage` reports coverage, counts, sources and gaps per scope, with Stage S "simulated — not coverage" ([07](07-brain.md)) | B7d, B7a-2 | The cases that [13](13-evidence-protocol.md) §8 gives to B7e; 07 "Authoritative-scope acceptance requirements"; every answer names its subject (ADR-0011); existing `test_specs_v2.py`/`test_ride_height.py` unchanged and passing; every outcome produced by a test; spoken and displayed text derive from one versioned answer |
| Source removal | Complete removal of a source whose right ended or whose deletion is owed, and the same migration drops `source_documents_synthetic_only`. Inputs (B7a-1 review): its words are also in fragments, record content, answers in `turns`, stored webhook responses, search collections and points, files and backups; a restore must not bring back the text or lose the end of the right; withdraw first, then erase, pending records too; quarantined and suspect records still block afterwards, so their applicability survives; the erasing role must see every row or refuse; a source whose storage ended is never stored again under the same identity | B7c, B8 | **Required before the first real source is registered**, so before real ingestion (M3) and before B7f is switched on for real workspaces. Merged in #65 (2026-12-18, migration `0018_source_removal`, `brain erase`) |
| B7f | Full real-store lifecycle, regression and adversarial acceptance, integration with B5 and B6, activation behind a reviewed switch; the switch is the pin, `CARVIS_BRAIN_PIN` (protocol 13 §1; unset is off), `simulated: true` in the API and evidence status `simulated`, never `verified`, for synthetic records | B7c, B7e, B5a–B5d, B6; for real workspaces also B7b-2 and source removal | Mandatory safety suite (zero unsupported numerical, wrong-vehicle, conflicting or incomplete-as-complete answers; 100% traceability); owner approval before switching serving to the new gate |

**B7 carry-forwards (owner, 2026-11-24).** Recorded here so the packages pick them up; none changes scope or authorizes
work before its package.

- **Regression tests and fixtures (B7a, B7e, B7f).** Owner decision of 2026-12-13: the values in `test_specs_v2.py`,
  `test_ride_height.py` and the acceptance fixture came from documents whose usage rights are not established, so they were
  replaced with synthetic equivalents (an invented vehicle of the reserved make `simmotors`, invented documents, positions,
  hashes and numbers), with the same coverage. The fixture is now `backend/tests/fixtures/synthetic-acceptance.json`. B7e's
  "unchanged and passing" criterion applies to these versions. They prove behavior and are not acceptance evidence for a
  real scope, which needs rights-cleared material and a qualified human reviewer (D-17). Git history was not rewritten, and
  the live records are unchanged and stay quarantined. The old values stay in this public repository's history, and in
  the upstream repository; remediation is the owner's choice.
- **CAR-043 procedure extraction gap (B7b-2, B7d, B7e).** The existing extractor emits ordered prose steps without component,
  operation or applicability, so no procedure can reach a reviewable state on the legacy path (the incomplete case is
  detected only because `step_count` is unset). B7b-2 must produce typed `pending` procedure records (prerequisites, tools,
  warnings, ordered steps, applicability); B7d and B7e own the group completeness check and the `incomplete` refusal.

## R3 — bounded retrieval comparison (off the critical path)

R3 decides only whether a discovery layer beyond structured exact retrieval is adopted. It blocks
B7d's discovery adapter if one is chosen, and nothing else; B1–B6, B7a–c and B8–B10 never wait for
it. Budget: 2 hours, escalation at 4 hours, review per the bounded workflow. Systems compared, with
the same authorization, corpus, evidence gate and query sets: **A** the current baseline, **B**
structured plus reviewed aliases and lexical matching, **C** B plus dense discovery.

- **Benchmark (proposed):** about 120 labeled cases: 30 exact specifications, 20 terminology and
  paraphrase, 15 complete procedures, 15 applicability, 10 conditional known-issue citations, 15
  conflicts or missing data, 15 follow-ups and multipart questions; held-out source families;
  independently labeled expected evidence IDs, values, units, conditions, steps and refusal
  reasons. Cases without rights-cleared real coverage are synthetic and labeled so.
- **Metrics:** recall@k and ranking by category; exact value and unit correctness; applicability;
  procedure completeness; citation accuracy; correct abstention; p50/p95 latency; resource cost.
- **Proposed adoption thresholds (D-15; set before scoring, not results):** B or C is adopted only
  if, on held-out cases, it raises recall@5 for the terminology and paraphrase category by at least
  10 percentage points over A, lowers no other category's correctness, keeps the mandatory safety
  suite at zero failures, and keeps warm Brain-only p95 for supported specification lookups under
  1 s. Otherwise A is retained. These thresholds are proposals until the owner accepts them.

## M3 — pilot knowledge acquisition (parallel, external gate)

Acquisition and the pilot technician's task confirmation start now, in parallel with Track B; ingestion,
technical review, evaluation, coverage publication and correction follow the relevant B7 gates. An
internal CLI and report are required; a dashboard is optional; there is no mechanic ingestion UI.
Authorized real-source acquisition gates real ingestion, publication and real-world field testing only, not B7
schema, tooling or isolated synthetic work (D-8 split, owner, 2026-12-11).
No purchase, account change, licensing outreach or scraping without owner approval. Proposed pilot
targets and the acquisition gates are in the
[V1 contract §6.5](../product/v1-product-experience-contract.md).

**Preparation complete (owner, 2026-11-25).** Real corpus acquisition, pilot-technician coverage and qualified human
review remain outstanding. No further M3 preparation or commercial integration work is authorized.

**Preparation status (owner direction, 2026-11-24).** The owner holds source rights initially (D-8) and may act as
publisher (D-17); a separate qualified reviewer is not yet named. Real coverage targets stay open until the pilot
technician's tasks are confirmed (D-16), and simulation carries no vehicle quota. Evidence classes: authorized public
data (context only), rights-cleared technical evidence where it exists, and independently fabricated synthetic evidence
for unavailable integrations (Stage S, never coverage). The existing 2022 WRX corpus is **quarantined** until its rights
are established: it is not classified as synthetic, not used for demonstrations, and no new ingestion or parsing of it
runs. The live collections were not modified; a read-only live inventory and offline backup were taken on 2026-11-24 (the
live counts match the 2026-11-15 audit; its verified records were reviewed by AI agents, not a qualified human
reviewer, and none has a recorded rights basis). Legacy exports were preserved offline. The source register, synthetic fixtures, evaluation cases,
coverage manifest and public-data notes are prepared outside Git because they hold source-rights and private data; they
enter the repository only through B7 or a later owner-approved change. Public-data findings (NHTSA vPIC for B3b, recalls
and manufacturer communications for conditional D-18): the NHTSA pages read state no licence, attribution or
caching terms, so caching and storage of responses stay unconfirmed until the owner reads NHTSA's current terms.
Nothing here is integrated, ingested or activated, and it adds no V1 scope.

## B1 task contract (implementation-ready once authorized)

Recorded here so B1 can start without re-planning; the owner's `/carvis-continue` invocation (or
an Orca contract recording it) is still required ([`../development-workflow.md`](../development-workflow.md),
"Agent workflow").

```text
Task:            M2 B1 — backend foundation: settings, health/readiness, request IDs, PostgreSQL CI,
                 Alembic baseline and roles
Tier:            T4 (scripts/review-scope.sh floors backend/main.py at T4; backend/requirements*,
                 .github/ and backend/tests/ are T3; confirmed by the owner, 2026-11-22) — design
                 review by both reviewer classes, at most 2 implementation rounds (historical:
                 superseded by the one-pass workflow of 2026-12-16)
Authorization:   <owner, date: commit / push to origin / draft PR; invocation of /carvis-continue B1>
Depends on:      ADR-0001 accepted (D-1, 2026-11-22); D-2 not required (owner, 2026-11-22)
Base:            <origin/main SHA at assignment>
Branch:          feat/b1-backend-foundation
Worktree:        <Orca worktree path and id>
Scope:           backend/settings.py (new, typed settings; no provider-specific fields),
                 backend/main.py (only /healthz, /readyz, request-ID middleware, settings wiring),
                 backend/db/ (new: engine/session factory), backend/migrations/ (new Alembic env,
                 baseline revision, provider-neutral role-creation revision: CARVIS application,
                 migrator and worker roles with grants on CARVIS-owned schemas only),
                 backend/requirements.in,
                 backend/requirements.txt, backend/requirements-dev.in, backend/requirements-dev.txt,
                 backend/tests/test_b1_*.py, .github/workflows/ci.yml (PostgreSQL service and
                 migration jobs), README.md and docs/backend/architecture.md (configuration)
                 excluded: existing route behavior and status codes, Qdrant and Brain code,
                 render.yaml, any provider or production configuration, iOS; grants or revokes on
                 issuer- or host-specific roles (for example Supabase anon, authenticated,
                 service_role), pooler or connection-string assumptions (B2, D-2)
Acceptance:      /healthz returns 200 without dependencies; /readyz returns 503 until PostgreSQL is
                 reachable and migrations are at head, 200 afterwards; every response carries a
                 request ID (accepted only if well formed, otherwise generated) and logs never
                 include transcripts or secrets; Alembic upgrade and downgrade of the baseline and
                 role revisions run clean; CI fails on more than one Alembic head; settings fail
                 closed outside local when required values are missing; no Supabase, Render or
                 issuer-specific assumption; all existing tests unchanged and passing
Verification:    narrowest new tests first; scripts/verify.sh; scripts/check-runtime-lock.sh (new
                 dependencies); migrations up/down on a scratch PostgreSQL; mutation check for each
                 new guard (readiness, request-ID validation, settings fail-closed, single head);
                 /carvis-regression sections 3 and 4 (pipeline preservation, adversarial
                 refusals); provider and production boundary statement in the PR;
                 labels: mocked/unit, local; no live provider
Completion:      committed candidate SHA, review-scope exit 0, checks with labels, handoff record
Stop if:         a stopping condition (development-workflow, "One loop per package");
                 a vendor or issuer decision is needed; any existing route contract would change;
                 a production or provider action is needed; time budget <owner estimate> exceeded twice
Budget:          T4 review budget; time budget <owner estimate>
```

## Owner decisions

Architecture direction, technology choices, Track A/B and the V1 simplification of Brain restore
safety were **approved in principle by the owner on 2026-11-15**. Remaining items to resolve before
the decision records are marked `accepted` or the dependent PR starts:

| ID | Decision | Recommendation | Blocks |
| --- | --- | --- | --- |
| D-1 | PostgreSQL as the single store | **Accepted** by the owner on 2026-11-22 (ADR-0001) | B1 (cleared) |
| D-2 | Issuer and host: Supabase Auth and Supabase PostgreSQL for V1; FastAPI the only application API | **Accepted** by the owner on 2026-11-23 (ADR-0002); Apple Developer account, custom SMTP, paid plan and other provisioning choices remain deferred to provisioning | ADR-0002, B2a–B2c (cleared; not B1: owner, 2026-11-22) |
| D-3 | Break legacy unauthenticated routes on a date agreed with the iOS worktree | **Approved by the owner on 2026-12-13, as a rule instead of a date:** the final cutover happens inside M4, once the iOS app runs on `/v1`; M4's start does not wait for it. Until then the legacy routes are contained ("Legacy containment" below) | B9 (cutover part in M4) |
| D-4 | Retention: transcript text 90 days then metadata, no raw audio, audit 1 year, deletion grace 30 days | **Approved by the owner on 2026-12-11** (ADR-0009; its other defaults accepted on 2026-12-13, with a safe ownership transfer for a sole owner); external processor retention settings, privacy disclosures and deletion behaviour must be reconciled with it ("D-4 reconciliation" after the Track B table) | ADR-0009 (D-4 values cleared), B5 (production writes of turn text), B8, B10 |
| D-5 | Backups: provider daily plus nightly external dump; PITR add-on yes or no | **Approved in principle by the owner on 2026-12-11:** provider daily backups plus nightly encrypted external dumps, no PITR for the initial pilot, subject to documented recovery objectives and successful restore validation. **Objectives accepted on 2026-12-13:** RPO 24 hours, RTO 2 hours, external dumps kept 14 days, subject to successful restore validation | ADR-0008, B10 |
| D-6 | Export `hackutd` table counts read-only; approve retirement; owner decides on live database | **Conditionally approved by the owner on 2026-12-11:** retire SpacetimeDB after the required read-only export, dependency verification and successful cutover; no live database change without authorization. **2026-12-13:** the read-only export plan is approved, subject to the owner reviewing its actual steps before they run; no live database deletion | ADR-0007, B9 |
| D-7 | Hosting: Render paid production instance and a staging instance; error-tracker vendor; budget (~$70–150/month) | **Approved in principle by the owner on 2026-12-11** for deployment planning with the $70–150/month operating budget; actual provider pricing and variable costs to be verified; no purchase or provisioning without explicit authorization. **2026-12-13:** staging is approved within $40 a month, without production deployment or real customer data; the owner first sees the exact steps, current prices, credentials and external actions, and handles payments and secrets | ADR-0008, B10 |
| D-8 | Brain: serve-time PostgreSQL gate, tombstone-first withdrawal, quarantine and reapproval rule (withdrawal and restore now as D-13, ADR-0011); pilot corpus and rights owner; knowledge model and benchmark-gated retrieval | Approve ADR-0006 as amended by ADR-0010; name the pilot corpus and rights owner. **Partly resolved (owner, 2026-11-24):** the owner is the initial rights owner; the pilot corpus is not yet named and no real source has a recorded rights basis. **Architecture accepted by the owner on 2026-12-11:** ADR-0006 as amended by ADR-0010, at the architectural level, with D-13's detailed protocol gate preserved (cleared 2026-12-13). Real-corpus acquisition is split off (B7 "D-8 split"); commercial connector architecture is deferred beyond V1. The Connected Apps page and landing page may communicate the future integration vision, clearly labeled as planned and subject to provider approval | B7a–f engineering (cleared; D-13 too, 2026-12-13); real ingestion, publication and real-world field testing (acquisition) |
| D-9 | One staging Vapi assistant and one live call to validate G-V1…G-V6 and spoken-output integrity | Direction approved by the owner on 2026-11-22. **Limits approved on 2026-12-13:** at most five staging calls, 30 minutes and $20 in total, synthetic vehicles only, recording disabled; the owner first sees the exact steps. No call or provider change happens before that | ADR-0005 final, B5 |
| D-10 | Contract defaults D-06, D-07, D-09 | **Approved by the owner on 2026-12-11** (all three, as written in the V1 contract §1) | scope |
| D-11 | Track A may start after this PR merges; A1 first | Approved | — |
| D-12 | B7 split into B7a–f | Approved by the owner on 2026-11-22, subject to dependency and acceptance review | B7 planning |
| D-13 | PostgreSQL-first authoritative evidence scope (07 "Serve-time rule"): mandatory requirements, the delivery-window residual (07 requirement 6) and the detailed evidence protocol | Requirements and the residual (for V1) approved by the owner on 2026-11-22; the detailed protocol had to resolve F1–F3, pass T4 design review and receive final owner sign-off. **Owner, 2026-12-11:** design review authorized as part of B7a; the reviewed protocol comes back for explicit owner acceptance before dependent behaviour is implemented. **Accepted by the owner on 2026-12-13:** revision 16.1, [13-evidence-protocol.md](13-evidence-protocol.md), [ADR-0011](../decisions/0011-evidence-protocol-update-windows.md). Its remaining risks are accepted for isolated Stage S testing only; real technician use needs the separate release gate and the owner's explicit approval | B7a-2, B7c–e (cleared); B7f activation (the protocol's cases and the owner's approval); real technician use (release gate) |
| D-14 | Spoken-output integrity as a mandatory V1 release gate | Approved by the owner on 2026-11-22 | B5, technical voice release, M5 |
| D-15 | R3 adoption thresholds and latency target | **Deferred until after M4 (owner, 2026-12-13)** | R3, B7d discovery adapter |
| D-16 | Pilot targets with the pilot technician (V1 contract §6.5) | Confirm with the pilot technician. **Open (owner, 2026-11-24):** real targets stay open until the technician's tasks are confirmed; no vehicle quota applies to synthetic evidence | M3 evaluation, V1 field test |
| D-17 | Named qualified technical reviewer and publisher | Name before any real-scope publication. **Partly resolved (owner, 2026-11-24):** the owner may serve as authorized publisher, subject to the role requirements; the separate qualified technical reviewer is still outstanding | M3 publication |
| D-18 | Include conditional TSB/recall discovery in V1 | Decide per rights, coverage, quality and cost; not a release gate. **Open (owner, 2026-11-24; reaffirmed 2026-11-25):** stays conditional within V1 and non-release-blocking under the public-data-first strategy; it needs its own implementation approval (caching and storage rights unconfirmed). **Deferred until after M4 (owner, 2026-12-13)** | CAR-042 |
| D-19 | Include conversational vehicle identification in V1 (CAR-019) | **Direction set by the owner on 2026-11-24:** manual Garage and VIN identification with explicit in-app confirmation is the mandatory V1 baseline; voice proposals inside a confirmed conversation may remain a conditional enhancement; pre-vehicle conversations and spoken confirmation are not in V1, and any expansion needs explicit owner approval and reconciliation of the affected contracts (spoken confirmation would also need a speech-input validation and acknowledgment gate; D-14 covers output only). Inclusion of the proposal form stays open, **deferred until after M4 (owner, 2026-12-13)**. **Owner, 2026-12-20 (ADR-0013 acceptance):** "Preserve natural conversational vehicle identification while retaining on-screen vehicle selection and confirmation under D-19." Conversational identification is in V1: voice offers candidates drawn only from records (Garage, decoded VIN, reviewed make, model and year vocabulary); a vehicle becomes the conversation's only through on-screen selection and an explicit confirmation tap; no spoken confirmation, no vehicle set from speech, no technical answer before the snapshot is confirmed, and a switch still ends the conversation (B4). **Still open, deferred until after M4:** spoken confirmation (with its speech-input validation gate) and any expansion beyond identifying candidates | CAR-019: roadmap 15 VC-5; not B3, B4 or base B5 |
| D-20 | Stage S synthetic-evidence serving mechanism (07 "Stage S synthetic evidence") | **Requirement approved by the owner on 2026-11-24** (controlled Stage S validation through the real application with isolated, explicitly labeled synthetic evidence that can never authorize real repair guidance); **Direction approved by the owner on 2026-12-11:** the proposed server-issued Stage S mechanism bound to a dedicated synthetic workspace, excluded from real and global scope resolution; synthetic evidence isolated from real scopes, durably labeled simulated, never presented as verified repair guidance and measured separately. The mechanism's details were finalized in B7a-1's design review (owner, 2026-11-24: left to B7a design): `workspaces.synthetic` is immutable, synthetic records carry the reserved make `simmotors`, and real and synthetic scopes never resolve together | Stage S serving runs; B7a design acceptance and B7c publication decisions that encode the synthetic partition; not B3–B6 |

D-15, D-18 and D-19 return to the owner after M4 (owner, 2026-12-13). D-10 was approved separately on 2026-12-11, after the owner reviewed the three contract defaults.

**Legacy containment.** The owner moved the cutover into M4 "while maintaining appropriate containment of legacy routes" (2026-12-13).
Engineering's proposal, reviewed with its package: until the cutover no legacy route exposes protected information. Outside
`CARVIS_ENV=local`, `/vision-query`, every `/conversation/sessions` route and the legacy lookup behind `/vapi-tool` answer 404; no
setting turns them on. In every environment the shop is the server's, never the caller's, and these routes never read the `/v1`
database. This is in force before staging is reachable. A demonstration runs on a local server.

**Activation of B5e and B7f (owner, 2026-12-13).** Criteria accepted. B5e: G-V1 to G-V6 observed, spoken values equal the approved
text, and audio stops when a call ends. B7f: no unsupported number, wrong vehicle, hidden conflict or incomplete answer, and every
answer traceable. Each activation still needs the results and the owner's explicit approval.

Decision IDs D-12 onward continue this roadmap's numbering; they are separate from the V1
contract's D-01–D-12.

Standing constraints: the external reference checkout is never modified; no production
infrastructure change; no live database deletion.
