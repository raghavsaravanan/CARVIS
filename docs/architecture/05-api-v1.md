# 05 — Versioned iOS/backend API (`/v1`)

Status: frozen as marked below, per endpoint and under the rule of 2026-12-13
([ADR-0004](../decisions/0004-api-versioning-and-error-envelope.md), owner note). Each part is **frozen** (changes only additively, as in "Conventions") or **provisional** (may still
change). Owner, 2026-12-13: an endpoint freezes when the iOS checks decode its shared fixtures in CI; this replaces a separate agreement
per endpoint. A breaking change to a frozen endpoint still needs explicit reconciliation.
The iOS and platform worktrees agree on this document before either side implements against it
([`../development-workflow.md`](../development-workflow.md)).

Implemented in B2c: `GET /v1/me`, `GET /v1/workspaces`, the envelope, the `/v1` auth dependency. Their
schemas are the OpenAPI snapshot `backend/tests/fixtures/openapi-v1.json` (CI fails on any difference), with
example payloads in `backend/tests/fixtures/v1/`.

## Conventions (frozen)

- JSON over HTTPS; `Authorization: Bearer <JWT>` on every route except health checks. Exactly one
  `Authorization` header, `Bearer` (any case), one or more spaces, then the token (RFC 6750 §2.1 `b64token`);
  tokens in the query string or body are ignored. A missing bearer credential answers 401 with
  `WWW-Authenticate: Bearer`; any unacceptable credential (malformed, expired, wrong issuer or audience, bad
  signature, unknown key, non-active user, …) answers 401 with `WWW-Authenticate: Bearer error="invalid_token"`.
- `X-Workspace-Id` applies to **workspace-scoped** routes (the first lands in B3): optional, defaults to the
  caller's personal workspace, validated against the caller's memberships (malformed ⇒ 422, not a member ⇒
  404). **User-scoped** routes (`/v1/me`, `/v1/me/export`, `/v1/workspaces`) ignore it. It is never authority.
- `X-Client-Version` is required from iOS clients on every `/v1` request and contains the application's
  `CFBundleShortVersionString` in `MAJOR.MINOR.PATCH` format, with three nonnegative decimal integer
  components. Components are compared numerically, not lexicographically. Enforcement is not active in B2c.
  Once a minimum supported client version is configured and enforcement is enabled, a missing, malformed, or
  unsupported version receives HTTP `426` with the `unsupported_client` error code. Until enforcement is
  enabled, the server does not reject requests based on this header. The configuration mechanism for
  `min_supported_version` remains provisional.
- Mutating create endpoints accept `Idempotency-Key` (B3b: `POST /v1/vehicles` and `POST /v1/vehicles/{id}/confirm`;
  B5b: `POST /v1/conversations`; B6b: `POST /v1/turns/{id}/feedback`;
  IETF draft-ietf-httpapi-idempotency-key-header-09). The value is a UUID (recommended) or any 1–128 characters from
  `[A-Za-z0-9._:-]`, sent as an sf-string or a bare token; anything else is 422. A key is scoped to the workspace,
  the user and the operation. Repeating a request with the same key and body replays the first response, with
  `Idempotency-Replayed: true`; a different body is 422 `idempotency_key_reused`; a concurrent duplicate waits for
  the first and then replays (instead of the draft's 409). A failed request stores nothing, so a corrected retry may
  reuse its key. Keys are kept for 24 hours and then deleted by the retention purge (B8b), with
  one exception (owner, 2026-12-12): deleting feedback also deletes its key, even within 24 hours; a later use of
  that key is a new request.
- Cursor pagination: `?cursor=&limit=` (default 25, range 1–100). A page is
  `{"items": [...], "next_cursor": string | null}`; the cursor is an opaque string (clients never parse or
  build one); an invalid cursor or limit is 422.
- Timestamps are UTC, `YYYY-MM-DDTHH:MM:SSZ` (whole seconds).
- Every `/v1` response carries `Cache-Control: no-store` and `X-Request-ID`.
- Additive changes only within `/v1`; breaking changes require `/v2`. Deprecation announced with a
  `Sunset` header at least 90 days ahead. Clients ignore unknown fields and handle unknown enum values and
  unknown error `code`s generically, by HTTP status and `retryable`.
- Server-side authority only: no endpoint accepts `user_id`, `shop_id`, tenant, or session identity
  as authority.

### Error envelope (frozen)

```json
{"error": {"code": "vehicle_unconfirmed", "message": "Confirm the vehicle first.",
           "request_id": "01JABC…", "retryable": false}}
```

Every error the application produces for a `/v1` path uses this envelope; `request_id` equals the
response's `X-Request-ID`, and `message` is a fixed text per code (never input, token data or internal
detail). Responses the ASGI server generates before the application runs (for example Uvicorn's plain-text
400 for a malformed request line or `Content-Length`) cannot carry the envelope or headers.

| Status | `code` | `retryable` | When |
| --- | --- | --- | --- |
| 400 | `validation_failed` | false | Malformed request framing the application sees (for example `Content-Length`) |
| 401 | `unauthorized` | false | Missing or unacceptable credentials, non-active user |
| 403 | `forbidden` | false | Authenticated but not allowed (none in B2c) |
| 404 | `not_found` | false | Unknown `/v1` path, or an object not visible to the caller |
| 405 | `method_not_allowed` | false | Wrong method (`Allow` header present) |
| 413 | `payload_too_large` | false | Body over the route's cap |
| 422 | `validation_failed` | false | Invalid parameters or body |
| 426 | `unsupported_client` | false | Missing, malformed or unsupported `X-Client-Version` once enforcement is enabled (not emitted in B2c) |
| 429 | `rate_limited` | true | Rate limit (none in B2c) |
| 500 | `server_error` | false | Unexpected error |
| 503 | `service_unavailable` | true | Issuer keys, database or configuration unavailable; try later |
| other 4xx / 5xx | `validation_failed` / `server_error` | false | Any other status |

Domain codes added by later packages: `vehicle_unconfirmed`, `call_not_ready`, `brain_unavailable`. A refusal of a technical question is a **successful answer
outcome**, not an HTTP error (see turns below).

Garage codes (B3b):

| Status | `code` | `retryable` | When | `details` |
| --- | --- | --- | --- | --- |
| 422 | `vin_invalid` | false | The VIN fails the North American rule | `{"reason": "length" \| "character" \| "model_year" \| "check_digit"}` |
| 409 | `vehicle_vin_exists` | false | An active vehicle in this workspace already has the VIN | `{"vehicle_id"}` |
| 409 | `vehicle_archived_vin` | false | An archived vehicle in this workspace has the VIN (offer restore) | `{"vehicle_id"}` |
| 409 | `vehicle_archived` | false | Edit or confirm of an archived vehicle | none |
| 409 | `vehicle_not_archived` | false | Restore of a vehicle that is not archived | none |
| 409 | `vehicle_version_conflict` | false | The supplied `version` is not current | none |
| 422 | `idempotency_key_reused` | false | The same `Idempotency-Key` was used with a different request | none |
| 503 | `decoder_unavailable` | true (provider failure) / false (decoding turned off) | VIN decode cannot produce a trustworthy result | none |

Conversation codes (B5b), not retryable, no `details`: 409 `snapshot_stale` (the vehicle changed since the snapshot;
confirm it again) and 409 `conversation_conflict` (another open conversation could not be ended, for example one in a
workspace the caller has left).

Call codes (B5c), no `details`:

| Status | `code` | `retryable` | When |
| --- | --- | --- | --- |
| 409 | `conversation_ended` | false | A call is started in a conversation that has ended |
| 403 | `bind_unverified` | true, until `bind_expires_at` | Vapi did not confirm the call, or the nonce is not this call's or has expired |
| 409 | `stale_generation` | false | The call is over: ended, superseded, its vehicle changed, or more than an hour old. Start a new one |
| 409 | `bind_conflict` | false | The call or the Vapi call is already connected to another |

`/vapi-tool` is not part of `/v1`. The outcomes of its version 2 (`call_not_ready`, `stale_call`, `vehicle_conflict` and
others) are in [06-vapi-ingress.md](06-vapi-ingress.md), "Version 2 of the tool webhook". A turn keeps the code of a refusal as
its `refusal_reason`. Its `question_text` is the question as the model sent it to the tool, not a transcript.

Feedback codes: 409 `feedback_exists` (B6b), not retryable, no `details`: the answer already has the caller's report;
422 `feedback_comment_disabled` (B8b), not retryable: comments are turned off, send the report without one.

Account codes (B8c), not retryable: 409 `shop_needs_owner`, `details: {"workspace_id"}` (the first shop, by ID, of which the
caller is the only active owner while another active member remains; name another owner, then ask again); 409
`account_deletion_started` (restore after the deletion date: the account can no longer be kept).

Typed-question codes (M4-5), not retryable: 409 `call_in_progress` (a voice call is being connected or its provider lease has
lapsed; end it, then ask again); 409 `stale_generation` also when a typed question's key was used on a call that is no longer current; 409 `answers_unavailable` (the workspace is not synthetic: nothing answers there before the
real-evidence gate).

Job codes (M4-8a), not retryable: 409 `job_version_conflict` (the job changed since the `version` the caller sent: reload
it); 409 `job_state_conflict` (the job's status does not allow the change, for example starting a completed job or
sending an observation on a job that is not in progress); 409 `snapshot_mismatch` (the confirmation is not of the job's
vehicle); 422 `assignee_invalid` (the assignee is not an active member of the shop). A start with an older confirmation
is 409 `snapshot_stale`, a job for an archived vehicle 409 `vehicle_archived`, as for conversations.

**Signing in during and after deletion (B8c).** The three account routes (`DELETE /v1/me`, `GET /v1/me/deletion`,
`POST /v1/me/restore`) are user-scoped and admit an account that is `active` or `deleting`; every other route keeps the
rule above, 401 for a user who is not active. `deleted` is 401 everywhere. After the purge an old token (it lives at most an
hour) still finds the emptied account for 24 hours and gets 401, so it cannot create a new account; after that the
sign-in identifier is overwritten. Signing up again at the identity provider gives a new subject and so a new, empty account.
The account routes and the two shop routes share one limit of 10 requests a minute per user, then 429 `rate_limited`.

**Additive envelope field (B3b, ADR-0004):** `error.details` is an optional object, present only for the codes that
list it above. Its values are server-chosen (an ID or a reason code), never caller input.

## Endpoints

| Endpoint | Purpose | Status |
| --- | --- | --- |
| `GET /v1/me` | The caller's profile: `{id, email, display_name, created_at}`; B8b adds `features: {feedback_comment: bool}` (additive), whether a feedback report may hold a comment now (`CARVIS_FEEDBACK_COMMENTS`) | **Frozen** (B2c) |
| `GET /v1/workspaces` | The caller's memberships: page of `{id, kind, name, role, created_at}`. M4-2 adds `simulated` (additive, as the B7f `simulated` of the history reads): the workspace's immutable `synthetic` marker (D-20), `true` for a Stage S shop, which the app shows as "Simulated data only", else `false`. M4-8b adds `demonstration` (additive): `true` for a user's own demonstration shop (always also `simulated`), else `false` | **Frozen** (B2c) |
| `POST /v1/workspaces` | Create a shop (M4-8b, ADR-0012): body `{name, simulated}` and nothing else (`name` trimmed, 1 to 100 characters; `simulated` a boolean), optional `Idempotency-Key` (kept in the caller's personal workspace). Any active user; the caller becomes its `owner`. `simulated: false` makes a real shop; `true` a demonstration shop for rehearsing onboarding: simulated, isolated, no Brain scope (answers there are refused and labelled simulated, coverage is empty), at most three owned per user (409 `demonstration_limit`). 201 with the item of `GET /v1/workspaces`. At most 20 a minute per user, with the invitation writes, then 429 | Provisional (M4-8b) |
| `GET/POST /v1/workspaces/{id}/invitations` | A shop's invitations, for its managers (`owner`, `admin`): 403 `forbidden` for a technician; 404 for a personal workspace, a workspace that is not the caller's, an unknown or malformed ID. GET: page of `{id, workspace_id, role, status, created_by, created_at, expires_at, revoked_at, accepted_by, accepted_at, simulated}` by ID; `role` is `member`; `status` is `pending`, `accepted`, `revoked` or `expired` (7 days after creation). POST: no body and **no `Idempotency-Key`** (a replay would store the token; a retry makes another invitation); 201 with the invitation plus `token` (43 characters) and `link` (`carvis://invite/<token>`, a custom scheme until universal links exist). The token is shown only here: the server stores its SHA-256 and cannot read even that back, and never logs it. A fixture shop (simulated, not a demonstration shop) has fixed members: 403 | Provisional (M4-8b) |
| `DELETE /v1/invitations/{id}` | A manager of the invitation's shop revokes it: 200 with the invitation (`revoked`), also when it was revoked already; 409 `invitation_unavailable` (`details.reason: used`) once accepted; 404 for anyone else | Provisional (M4-8b) |
| `POST /v1/invitations/accept` | Body `{token}` and nothing else. Any active user joins the invitation's shop as `member`, and no other shop: 200 with the item of `GET /v1/workspaces`. 404 for an unknown token; 409 `invitation_unavailable` with `details.reason` `expired`, `revoked`, `used` or `shop_unavailable` (the shop has no active owner); 409 `already_member`. Two concurrent accepts of one token admit one person | Provisional (M4-8b) |
| `PATCH /v1/me` | The caller's display name only (M4-2b): body `{"display_name": string \| null}`, required, no other field (422). The name is trimmed, then 1 to 80 characters (422 otherwise; `""` and blanks too); `null` clears it. 200 with the body of `GET /v1/me`. Always the caller's own row, never an ID from the body, path or `X-Workspace-Id`; an account being deleted gets 401, as on every route but the three account routes. Idempotent, so no `Idempotency-Key`. The database lets `carvis_app` change only `display_name` and `updated_at` of the caller's own active row (`0020_profile_name`, policy `users_self_update`). Preferences are not designed yet | Provisional (M4-2b) |
| `DELETE /v1/me` | Requests deletion of the caller's account (D-4): ends the caller's open conversation and its call, then 200 `{"status": "deleting", "delete_after": "…Z"}`, 30 days ahead. Repeated: the same answer and date. 409 `shop_needs_owner` with `details.workspace_id`; a refusal ends nothing. From then on every other `/v1` route answers 401 (the frozen text) until the account is restored; after a 401 with a fresh token the app asks `GET /v1/me/deletion`. No body, no `Idempotency-Key` | Provisional (B8c) |
| `GET /v1/me/deletion` | 200 `{"status": "active" \| "deleting", "delete_after": string \| null}` | Provisional (B8c) |
| `POST /v1/me/restore` | Keeps the account: 204, also when it is active. 409 `account_deletion_started` once the date has passed. Signing in alone restores nothing. A member who comes back to a shop that has no other active owner becomes its owner ([03](03-data-model.md) "Ownership and deletion") | Provisional (B8c) |
| `GET /v1/workspaces/{id}/members?cursor=&limit=` | For an owner of the shop: page of its **active** members `{user_id, email, display_name, role}` by `user_id`, `{items, next_cursor}`. 403 `forbidden` for a member who is not an owner; 404 for a personal workspace, a workspace that is not the caller's, an unknown or malformed ID | Provisional (B8c) |
| `PUT /v1/workspaces/{id}/owners/{user_id}` | An owner makes an active member an owner, at once: 204, also when already one. Nobody's role is taken away. The same 403 and 404; 404 also when the person is not an active member | Provisional (B8c) |
| `GET /v1/me/export` | What the server holds about the caller, as one JSON document: `{exported_at, profile, workspaces, vehicles, snapshots, conversations, calls, turns}`, each list in ID order; a turn holds its `evidence` and `feedback` (with `comment`, as in the turn reads); conversations and turns carry `simulated` as in the history reads (B7f); the turns' `evidence` items are as recorded, without the provenance of the turn reads, and workspaces without the `simulated` and `demonstration` of `GET /v1/workspaces` (both M4-2). It shows one moment: what changes while it is built is not in it. Vehicles are those of the personal workspace, archived ones too; snapshots are those of the personal workspace and those the caller confirmed or used in a shop (`confirmed_by_you`). Nothing of a workspace the caller has left. No size limit; always sent with `Content-Encoding: gzip`, which iOS decodes by itself. The server builds the whole document first, for up to 5 minutes, so the app must wait that long for the first byte. 2 a minute per user, then 429. One is built at a time: 503 with `Retry-After` while another is. 503 also when the time, the disk or the database fails, never a part of a document | Provisional (B8d) |
| `GET/POST /v1/vehicles`; `GET/PATCH/DELETE /v1/vehicles/{id}` | Garage, workspace-scoped (B3b). Create takes technician-confirmed values only: `{vin?, year, make, model, attributes?, source?}`, each attribute `{state: known \| unknown \| not_applicable, value?}`. PATCH takes the `version` the technician saw and merges attributes by name. DELETE archives (204, idempotent). List: non-archived by default, `?include_archived=true`, cursor over `id` | Provisional (B3b; frozen once iOS agreement is recorded) |
| `POST /v1/vehicles/{id}/restore` | Explicit restore of an archived vehicle, body `{version}`. Same identity (ID, VIN) and historical snapshots kept; `version` increments, so earlier confirmations are stale and the technician must confirm again (owner, 2026-11-25) | Provisional (B3b) |
| `POST /v1/vehicles/decode` | NHTSA vPIC decode (owner-approved, 2026-11-25), user-scoped: `{vin, model_year?}` → a **provisional** proposal `{vin, provider, provisional: true, proposal: {year, make, model, attributes}, warnings[]}`. Nothing is persisted or cached; empty or placeholder provider values are `unknown`, never `not_applicable`. `warnings` is empty only when vPIC reports its sole clean code `0`; any other `ErrorCode` (blank included) gives de-duplicated `{code, message}` warnings with fixed messages (`code` is 1–4 digits or `other`; provider text is never passed on), and a response with more than 8 distinct codes is `decoder_unavailable`. 422 `vin_invalid`; 429 `rate_limited`; 503 `decoder_unavailable` | Provisional (provider) |
| `POST /v1/vehicles/{id}/confirm` | Creates the immutable `vehicle_snapshot`, the only way to establish vehicle context; body `{version}`; binds to the vehicle version the technician saw; refuses an archived vehicle; only a vehicle in the selected workspace | Provisional (B3b) |
| `POST /v1/conversations`; `GET /v1/conversations`; `GET /v1/conversations/{id}` | Lifecycle, history list and detail; a conversation is bound to one confirmed vehicle snapshot for its whole life, and a vehicle switch ends it; history detail shows each turn with its own vehicle snapshot (vehicle and resolved configuration). B6a: workspace-scoped, the caller's own conversations only (another user's, another workspace's, unknown and malformed IDs are one 404). List: page of `{id, status: open \| ended, end_reason, created_at, last_activity_at, ended_at, vehicle: {vehicle_id, snapshot_id, year, make, model}, turn_count, preview}`, newest first by conversation ID (UUIDv7, creation time to the millisecond; conversations created in the same millisecond keep a stable but unspecified relative order); `preview` is at most 120 characters of the first question still held, else null; no title is stored. Detail: `{id, status, end_reason, created_at, last_activity_at, ended_at, vehicle, turns}`, with `vehicle` the full snapshot, which is the snapshot of every turn in it, and `turns: {items, next_cursor}`, the turns in asking order (call generation, then sequence), paged by `cursor` and `limit` (the turn cursor is an opaque 11-character position). Each turn also carries `feedback`, the caller's own report `{id, kind, created_at}` or null (B6b, additive). B7f adds `simulated` to each list item, the detail and each turn (additive; see `GET /v1/turns/{id}`): `true` in a synthetic workspace, else `false`. Only `cursor` and `limit` are read, each at most once; other query parameters are ignored. `POST` (B5b): body `{vehicle_snapshot_id}` and nothing else, optional `Idempotency-Key`; 201 with the list's item (`turn_count` 0, `preview` null). It ends the caller's other open conversations and their calls in the same transaction. A snapshot that is unknown or not in the selected workspace is 404; 409 `snapshot_stale`, `vehicle_archived` or `conversation_conflict`; at most 20 per user and minute, then 429. A replayed key returns the stored 201 and ends nothing, so its `status` may be out of date: read it with GET | Provisional (list and detail B6a; `POST` B5b; schema and store B4) |
| `POST /v1/conversations/{id}/calls` | Starts a call generation in the caller's open conversation and supersedes its open call; 201 `{call_id, generation, vapi_variables, bind_nonce, bind_expires_at}`. Not idempotent: the nonce is stored only as a hash, so a retry starts another call, and an `Idempotency-Key` is ignored. Shares the limit of `POST /v1/conversations`. 503 until the version 2 Vapi path is on (B5e) | Provisional (B5c; D-9, G-V1…G-V6) |
| `POST /v1/calls/{id}/bind` | Body `{vapi_call_id, bind_nonce}` and nothing else; 200 `{"status": "bound"}` after two checks with Vapi, within 10 s; see [06-vapi-ingress.md](06-vapi-ingress.md). Safe to repeat: a bind that already happened is confirmed again. 503 until B5e | Provisional (B5c; D-9) |
| `POST /v1/conversations/{id}/questions` | A typed question about the conversation's confirmed vehicle (M4-5). Body `{text}` (1–2,000 characters, not blank) and nothing else; `Idempotency-Key` is **required** (422 without it). No `X-Workspace-Id`: the ID names its workspace; another user's, unknown and malformed IDs are one 404. It runs the Brain's answer transaction, the same as a spoken question on version 2 of `/vapi-tool`: the same pin (`CARVIS_BRAIN_PIN`, off by default, so `brain_unavailable` until B7f), gate, refusals and freshness. Only a synthetic workspace is answered; elsewhere 409 `answers_unavailable` and nothing is written, with no legacy fallback. The turn goes on the conversation's current call (a live voice call, or a `created` call that no provider has bound, a voice call waiting for its bind included); with no open call one is started without a bind nonce, which a later voice call supersedes. An open call that is not current (bound and not yet confirmed, or its provider lease lapsed) is 409 `call_in_progress`; a typed question never ends a voice call. 200 `{status, text, simulated, turn}` for an answer and for a refusal alike: `status` is `answered` or the refusal (`clarification`, `unsupported`, `incomplete`, `conflict`, `unverified`, `brain_unavailable`; clients treat unknown values as a refusal), `text` is exactly what would be spoken and begins with "Simulated data.", `simulated` is always `true`, and `turn` is the recorded turn of that text, as in the turn reads (evidence with provenance), or null when the text is not a recorded turn's. A retry with the same key is evaluated again under the same locks, adds nothing, and returns the recorded text only if it is still the same answer; a key names one question of the conversation: with another question it is 422 `idempotency_key_reused`, and once its call is no longer current it is 409 `stale_generation` (ask again with a new key). 503 (retryable) when the answer could not be sent within 5 s of its evaluation; the turn stays recorded and a retry with the same key re-evaluates it. 409 `conversation_ended` or `snapshot_stale` as for calls. At most 20 per user and minute, then 429 | Provisional (M4-5) |
| `POST /v1/calls/{id}/end` | Ends the caller's call: 204, also if it was already over | Provisional (B5c; D-9) |
| `GET /v1/turns/{id}` | Answer with `outcome`, `refusal_reason`, the turn's own vehicle snapshot (vehicle and resolved configuration), `evidence[]` (document, page, revision, conditions, status). B6a delivers `{id, conversation_id, created_at, outcome, refusal_reason, question_text, answer_text, text_available, evidence[], vehicle}` (the same turn shape as the detail's items, plus `vehicle`), with `evidence[]` items `{ordinal, evidence_id, version, status}` in citation order, exactly as recorded with the answer (never a later version). B6b adds `feedback`, the caller's own report `{id, kind, created_at}` or null; B8b adds its `comment`, a string or null (none was written, or it was removed at 88 days). `status` is `unresolved` in B6: this server version does not resolve the source record, revision or review state, and the app must not show any evidence as verified; document, page, revision and conditions are added by B7f (additive). **B7f adds `simulated` (additive):** a boolean on every turn, always present: `true` exactly when the turn's workspace is synthetic (Stage S, D-20; its answers and refusals, with or without `CARVIS_BRAIN_PIN`), from the workspace's immutable marker, else `false`; and the `status` value `simulated` for the evidence of such a turn (otherwise `unresolved`). Neither is ever `verified`. The app shows a simulated turn and its evidence as simulated, never as reviewed instruction. **M4-2 adds the provenance of the cited record version (additive)** to every `evidence[]` item of this read and of the conversation detail's turns, each field always present and nullable: `title` and `publisher` of the source document, `revision` (the document revision's label), `page`, `section` and `table` (the locator as recorded in the record), and `conditions` (a specification's own conditions as recorded, a list of strings; null for other kinds, whose conditions are part of the answer text). They are read for exactly the recorded `(evidence_id, version)` and digest: the record must have the cited digest, be in a Brain scope of the turn's own workspace (`brain_scope_ids`), and have a decision of exactly that version; a later decision about the record changes nothing, and otherwise every field is null. After source removal (0018) the erased fields are null and the item is still listed. `section`, `table` and `conditions` are the source's words, so they are null unless the source's rights allow excerpts; no excerpt text is ever returned. Provenance does not change `status`: it stays `unresolved` or `simulated`, never `verified`. `question_text`/`answer_text` are null when no text is held; `text_available: false` means no text is held, without saying whether it was never recorded or removed under the 90-day rule (B8 owns that distinction) | Provisional (Brain evidence, B7f) |
| `POST /v1/turns/{id}/feedback`; `DELETE /v1/turns/{id}/feedback` | Report incorrect, unhelpful or missing information on one of your own turns; the vehicle is taken from the authorized turn, never from the request. POST: body `{kind: incorrect \| unhelpful \| missing, comment?: string \| null}` and nothing else, optional `Idempotency-Key`; 201 `{id, turn_id, kind, created_at}` (never the comment); one report per turn, otherwise 409 `feedback_exists`. To change a category or the comment, delete the report and send a new one. DELETE: 204 whether or not a report existed; it also deletes the key the report was sent with. A key sent after a DELETE creates a new report. When the user deletes a report, discard any feedback request for that turn that is still waiting to be retried. Deleting feedback needs a current membership of its workspace; after a membership ends, account deletion (B8) removes it (O-13). Another user's, another workspace's, unknown and malformed turn IDs are one 404. **Comment** (P13, B8b): 1 to 500 characters, not only white space; null is the same as none; otherwise 422 `validation_failed`, whether comments are on or off. While `features.feedback_comment` is false, a valid comment is 422 `feedback_comment_disabled` before the key is used, and nothing is stored. The key's fingerprint holds only whether there is a comment, so a retry with the same key and another comment replays the first answer. The comment is kept in the report alone (not in the key's stored response, nor in logs) and is set to NULL at 88 days | Provisional (B6b, B8b) |
| `GET/POST /v1/workspaces/{id}/jobs` | Shop jobs (work orders; M4-8a, ADR-0012). The shop is the path's; a personal workspace, a workspace that is not the caller's, an unknown or malformed ID are one 404. A manager (`owner`, `admin`) lists every job of the shop, a technician (`member`) only those assigned to it; page of jobs `{id, workspace_id, vehicle_id, vehicle_snapshot_id, title, reference, assignee_user_id, status, created_by, created_at, started_at, completed_at, completed_by, completion_summary, version, simulated}` by ID, `{items, next_cursor}`. `status` is `scheduled`, `in_progress`, `completed` or `cancelled`; `simulated` is the shop's immutable synthetic marker, as in `GET /v1/workspaces`. POST: body `{vehicle_id, title, reference?, assignee_user_id?}` and nothing else (`title` 1 to 120 characters, not blank; `reference`, a repair-order number, 1 to 40), optional `Idempotency-Key`; 201 with the job, `scheduled`, version 1. A manager may assign any active member of the shop or nobody (422 `assignee_invalid`); a technician's job is always assigned to itself, whatever the body says. A vehicle that is not an active vehicle of the shop: 404 `vehicle_not_found` or 409 `vehicle_archived` | Provisional (M4-8a) |
| `GET/PATCH /v1/jobs/{id}` | One job, the same shape; a job the caller may not read (a technician's unassigned or another's job, another shop's, unknown or malformed IDs) is one 404, here and on every job route. PATCH: body `{version, assignee_user_id}` (assign; null unassigns) or `{version, status: "cancelled"}`, exactly one of the two. Assigning is a manager's (403 `forbidden`), on a scheduled or in-progress job (the same assignee changes nothing: no new version, no event); cancelling is a manager's on a scheduled or in-progress job, and a technician's only for a job it created while it is still scheduled and assigned to it. 409 `job_version_conflict`, `job_state_conflict`. 200 with the job; `version` increments with every change | Provisional (M4-8a) |
| `POST /v1/jobs/{id}/start`, `/complete`, `/reopen` | Start: the assignee only (403 otherwise), body `{version, vehicle_snapshot_id}`: a confirmed snapshot of the job's vehicle at its current version (409 `snapshot_mismatch`, `snapshot_stale`, `vehicle_archived`), fixed from then on; `scheduled` → `in_progress`. Complete: the assignee or a manager, body `{version, confirmed: true, summary?}` (`confirmed` must be `true`, else 422; `summary` 1 to 1000 characters, the text the person completing the job confirmed); `in_progress` → `completed`, recording `completed_by`. Reopen: the assignee or a manager, body `{version}`; `completed` → `in_progress`, clearing `completed_at`, `completed_by` and the summary. Each answers 200 with the job and appends one event (`started`, `completed`, `reopened`). No route reads a conversation or transcript; a job takes no conversation or turn ID | Provisional (M4-8a) |
| `GET/POST /v1/jobs/{id}/observations` | A job's observations, for whoever may read the job: page of `{id, work_order_id, author_user_id, text, text_available, created_at, acknowledged_by, acknowledged_at, simulated}` by ID. `text` is null with `text_available: false` once its author's account was purged. POST: the assignee of an in-progress job only (403; 409 `job_state_conflict`), body `{text}` (1 to 500 characters, not blank: the text the technician confirmed) and nothing else, optional `Idempotency-Key`; 201 with the observation, and an `observation_sent` event | Provisional (M4-8a) |
| `POST /v1/observations/{id}/acknowledge` | A manager of the observation's shop (403 for the technician who may read it; 404 otherwise) acknowledges it: 200 with the observation. Once: a repeat answers the acknowledged observation and records nothing. An acknowledgment records that a manager read it; it authorizes no work | Provisional (M4-8a) |
| `GET /v1/vehicles/{id}/jobs` | Service history: the vehicle's completed jobs that the caller may read (a manager all, a technician its own), by ID. Workspace-scoped by `X-Workspace-Id`, as the vehicle routes; same page as the job list | Provisional (M4-8a) |
| `GET /v1/coverage` | What CARVIS can answer in the selected workspace (screen P02; M4-2), workspace-scoped: `{items: [{vehicle, kind, subject, simulated}]}`, not paged. `vehicle` is `{make, model, year_from, year_to}` and the variants `trim`, `engine`, `transmission`, `drivetrain`, `wheel_size`, `market`, `production_from`, `production_to`, `production_plant` (vocabulary keys; null where the source does not restrict it); `kind` is `specification` or `procedure`; `subject` is `{component, operation, property, axle, side, level, depth}` (keys or null). Only the selected workspace's own Brain scopes are read (`brain_scope_ids`: a synthetic workspace's own scope; a real workspace's scope and the global scope). An item is a subject of the coverage manifest's servable records (07-brain "Coverage": published, readable, its requirements published and readable, its source allowing excerpts, a procedure complete), with exactly one published record and none verified, quarantined or suspect; pending, rejected, conflicted, withdrawn and rights-ended records are never listed. `simulated` is `true` for a synthetic scope (Stage S). An empty list is a valid answer. Being listed is not a promise that every question about it is answered: the gate decides per question. Only `X-Workspace-Id` selects the workspace (404 not a member, 422 malformed); query parameters are ignored | Provisional (M4-2) |
| `GET /v1/workspaces/{id}/integrations` | What CARVIS is connected to, for a workspace (M4-8c, ADR-0012): `{items: [{id, status, simulated}]}`, always these four in this order, not paged. `nhtsa_vpic`: `available` (live public data, no key; `simulated: false`). `shop_system` (Tekmetric): `not_connected`, with `simulated` the workspace's synthetic marker (a synthetic shop's jobs are simulated). `motor`: `licence_required` (`simulated: false`). `carvis_brain`: `synthetic` with `simulated: true` (Stage S) in a synthetic workspace that has its own Brain scope, otherwise `unavailable` with `simulated: false` (a demonstration shop has no scope). A fixed, read-only list: no provider is contacted and nothing claims a sync; clients treat an unknown `id` or `status` as unavailable. Any member, whatever its role, personal workspaces included; a workspace that is not the caller's, an unknown or malformed ID are one 404 | Provisional (M4-8c) |
| `POST /v1/conversations/{id}/voice-sessions` | **Built behind `CARVIS_VOICE_SESSIONS`, off by default (VC-2); off, all three voice-session routes answer 404 to an authenticated caller, before its headers and body are validated (a body that is not JSON at all is still 422). Keep it off anywhere real until VC-4 stores the routing audit in `carvis.audit_events`.** Starts a voice session on the caller's open conversation: creates its call generation server-side, with no provider bind, and supersedes an open call as today. No body; not idempotent (an `Idempotency-Key` is ignored). 201 `{session_id, generation, policy: {follow_up_window_s, idle_timeout_s}}` (10 and 300, ADR-0013's initial values). Until the `voice_sessions` table (VC-4), `session_id` is the ID of that call generation; a call that was offered to Vapi (a bind nonce or a Vapi call ID) is never a session. Same limit (shared with `POST /v1/conversations`) and 409s as call start; another user's, unknown and malformed conversation IDs are one 404 | Provisional (VC-2, behind the setting) |
| `POST /v1/voice-sessions/{id}/utterances` | **Built behind the setting (VC-2).** Body `{transcript, device_intent?}` and nothing else: `transcript` 1–2,000 characters, not blank, as a typed question's `text`; `device_intent` is an on-device model's structured intent (ADR-0013 M1 schema), untrusted and validated strictly; without it the server's deterministic fixture intent model classifies the transcript. `Idempotency-Key` required (422 without it). The router defaults to the Brain: a technical or unclassified utterance, or any intent below the confidence threshold, runs the typed-question transaction **unchanged** on the session's own call, recorded exactly as a typed question (the same key derivation, pin, gate, refusals, freshness, repeat and `idempotency_key_reused` rules, rate limit, and 409 `answers_unavailable` outside a synthetic workspace). A rejected model output gets a reviewed clarification phrase; a greeting, thanks, vehicle question, vehicle description, workflow request or control word gets a reviewed phrase, slots filled only from server records and checked by the output guard (M5), and writes no turn. A vehicle description never changes the vehicle and a workflow request is never a proposal in VC-2 (both point to the screen; VC-5). 200 `{kind: answer \| clarification \| phrase \| control, status, control, turn, speech: {ticket, spoken_text}, context_version}`: `status` is the typed question's for `answer`, else null; `control` (additive) is `stop`, `wait`, `repeat`, `continue` or `end` for `control`, else null; `turn` is the recorded turn exactly as in the turn reads for `answer`, else null (`resolved_question` arrives with VC-4); **`speech.ticket` is always null until signed speech tickets (VC-3)**, and `speech.spoken_text` is the turn's verbatim answer or refusal text, or a rendered reviewed phrase, never model-written text; `context_version` is 0 until session context exists (VC-4). Clients treat an unknown `kind` as `phrase`. 404 for another user's, unknown and malformed session IDs; 409 `stale_generation` once the session's call is over (ended or superseded), `conversation_ended`, or `snapshot_stale` (the vehicle was edited: no technical answer, and no phrase, without a current confirmed snapshot). At most 60 utterances per user and minute, then 429; a technical one also counts against the typed-question limit. Every utterance on a session the caller owns emits exactly one routing audit event without text (M8), refusals from the session's state or the typed transaction included (the outcome is the refusal's reason); requests refused before that (authentication, the setting, the key, the body, the limit, a session that is unknown or not the caller's) emit none. Until VC-4 extends `carvis.audit_events` it is a structured log event, `voice_utterance_routed`, correlated by the conversation's log prefix and the call generation | Provisional (VC-2, behind the setting; VC-4 adds context) |
| `GET /v1/voice-sessions/{id}/context` | **Proposed.** The session's context for display: vehicle, current job, last resolved subject (vocabulary keys and display names), pending clarification or action. No answer text | Proposed (VC-4) |
| `POST /v1/voice-sessions/{id}/actions/{proposal_id}` | **Proposed.** Body `{decision: confirmed \| declined, via: voice \| tap, result?}`. Reports the outcome of a proposal after the app has performed (or declined) the write through the existing job or observation route with its own token. Grants no write authority; records context and an audit event | Proposed (VC-5) |
| `POST /v1/voice-sessions/{id}/end` | **Built behind the setting (VC-2).** Ends the session's call generation; 204, also if already over; 404 for another user's, unknown and malformed IDs. From VC-4 it also deletes the `voice_sessions` row | Provisional (VC-2, behind the setting) |
| `POST /v1/speech` | **Proposed, production arm only.** Body `{ticket}`; verifies the Ed25519 signature, user, expiry and single use; streams TTS of exactly the ticket's spoken text with vendor normalization off | Proposed (VC-11; provider approval) |
| `POST /v1/voice-sessions/{id}/grant` | **Proposed, production arm only.** A short-lived grant for the chosen transport or STT (≤ 60 s for STT; session-bound for a LiveKit room), scoped to this user, conversation and session. It admits only the session's utterance, context and speech routes, never a workflow-write route (jobs, observations, `/actions`) | Proposed (VC-11; provider approval) |
| `POST /v1/vision/query` | Authenticated successor of `/vision-query`; camera input is deferred for V1 | Provisional |
| `GET /healthz`, `GET /readyz` | Liveness; readiness (database) | **Frozen** (B1) |

All job writes (create, PATCH, start, complete, reopen, observation, acknowledge) share a limit of 60 a minute per user,
then 429 `rate_limited`; a replayed create does not count. Writes lock the job and append one `work_order_events` row
(`created`, `assigned`, `started`, `observation_sent`, `observation_acknowledged`, `completed`, `reopened`,
`cancelled`; no free text); the events have no read route yet.

**Turn reads under ADR-0013 (accepted 2026-12-20; fields proposed until built, additive):** `resolved_question` (the standalone question the Brain answered,
held under the 90-day text rule, null when no text is held) and `delivery` (`complete`, or `interrupted` with the
segment reached and whether an unheard segment carried a warning).

There is no operator API: sources, review, publication and recovery are commands with their own database logins
([13-evidence-protocol.md](13-evidence-protocol.md) §6).

## Example: call start and bind

```http
POST /v1/conversations/7f…/calls

201 Created
{"call_id": "01JD…", "generation": 3, "bind_nonce": "k2…(256-bit, single use)",
 "bind_expires_at": "2026-11-16T14:01:00Z",
 "vapi_variables": {"carvis_call_id": "01JD…", "bind_nonce": "k2…"}}
```

```http
POST /v1/calls/01JD…/bind
{"vapi_call_id": "…", "bind_nonce": "k2…"}

200 {"status": "bound"}           409 {"error": {"code": "stale_generation", …}}
403 {"error": {"code": "bind_unverified", "retryable": true, …}}
```

## Legacy endpoints (protected boundaries)

`/vapi-tool`, `/upload`, `/vision-query`, `/health`, `/conversation/sessions…` keep their status
codes and shapes with `CARVIS_ENV=local`. Everywhere else `/vision-query`, `/conversation/sessions…` and the
legacy lookup behind `/vapi-tool` answer 404 until the cutover (legacy containment). Planned changes: `/vapi-tool` fails closed
(Track A1); `/upload` becomes operator-gated (A2); `/conversation/sessions…` gets interim abuse
limits (A3); `/vision-query`, `/upload` and session creation require authentication in Track B9, at the
cutover inside M4 (decision D-3); until then [12](12-m2-roadmap.md) "Legacy containment" applies.

## Compatibility and testing

Contract tests pin request/response schemas (generated OpenAPI snapshot diffed in CI); the iOS pure
Swift checks consume the same fixtures. Negative tests cover every route with another tenant's IDs.
