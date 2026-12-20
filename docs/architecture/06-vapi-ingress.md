# 06 — Vapi webhook authentication and call binding

> **Legacy for future voice work.** [ADR-0013](../decisions/0013-voice-conversation-architecture.md) (proposed
> 2026-12-20, awaiting the owner's final approval) replaces the Vapi transport, call binding and the version 2 webhook
> for all future voice. On its acceptance this document describes the legacy path only: it stays in force for any
> Vapi use until the cutover (roadmap 15, VC-13), and is kept for history after it. The migration plan is
> [16-voice-migration.md](16-voice-migration.md). Nothing below is relaxed while Vapi remains in the tree.

## Principle

Client-supplied call metadata (`vapi_call_id`, `metadata`, `variableValues`, anything the app sends
or an LLM echoes) is **correlation data only**. It can name a call; it can never authorize binding or
tool execution. Authority is the conjunction of server-held state the caller does not control.

## What vendor documentation says [W]

From Vapi's "Server authentication", "Server events" and "Enhanced authentication" documentation:

- Server endpoints are authenticated with Custom Credentials referenced by `credentialId`: Bearer
  Token (configurable header name and optional `Bearer` prefix; header `X-Vapi-Secret` without prefix
  reproduces the legacy behavior), HMAC (secret key, algorithm and signature header configurable),
  OAuth2 (documented as enterprise). Inline `secret`/`headers` are labeled legacy.
- `tool-calls` messages carry the `call` object and `toolCallList` (id, name, arguments); the call ID
  is also sent in an `X-Call-Id` header; responses are `{results:[{toolCallId, result|error}]}` with
  HTTP 200.

## Implementation gates (provider-dependent; **[?] until validated**)

M2 package B5e cannot activate version 2 until each gate is validated with an owner-approved call against a **staging**
assistant and the captured payloads are committed as test fixtures. Track A does not depend on them. By the owner's
decision of 2026-12-12, B5a to B5d may merge before that, each after its mandatory reviews, tests, CI and security
requirements; what is not validated stays disabled and inaccessible outside the explicitly authorized test environment
([12-m2-roadmap.md](12-m2-roadmap.md), "B5 split").

| Gate | Must be demonstrated |
| --- | --- |
| G-V1 | Credential type attached to tools (Bearer or HMAC), exact header/signature canonicalization, whether a timestamp is covered |
| G-V2 | `GET /call/{id}` returns assistant ID, status, and the metadata/overrides we set; otherwise adopt the G-V5 variant |
| G-V3 | `tool-calls` contains `call.id`; `X-Call-Id` present and equal; whether metadata is echoed (not relied on either way) |
| G-V4 | Behavior under chosen recording/transcript/Zero-Data-Retention settings; end-of-call report ordering vs tool calls |
| G-V5 | Whether the iOS Vapi SDK can join a call created by the server (preferred design) |
| G-V6 | Retry/duplicate delivery and timeout semantics for tool calls |

## Design

1. **Ingress authentication.** Vapi Custom Credential (HMAC if G-V1 confirms canonicalization,
   otherwise Bearer in `X-Vapi-Secret`). Constant-time comparison (`hmac.compare_digest`). The app
   refuses to boot in staging or production without the credential. Two active secrets support
   rotation. Staging and production use separate assistants and credentials.
2. **Binding is authorized by three independent factors:**
   - **F1 — row ownership:** the caller's verified JWT owns the server-created `calls` row
     (`status=created`, generation current, created within 60 s).
   - **F2 — provider-confirmed linkage:** the server fetches the call from Vapi with its private key
     (3 s timeout) and requires, in **Vapi's own record**, our environment's assistant ID, a call that
     has not ended and is recent, and the one-time `bind_nonce` (256-bit, stored hashed, single use,
     60 s TTL) minted for this row. B5c also requires that the record's overrides hold only our two
     variables and that it has no field outside a fixed list, so a client cannot have changed the prompt, a
     tool or the server. B10 decided each field of Vapi's published `Call` schema: descriptive output is permitted, a
     field naming another assistant, version, squad, workflow, phone leg or customer only when null, and an
     `artifactPlan` only when it names recording, video, packet capture, logs and transcript and keeps each off (Vapi's
     default is on). Call 1 of the live test confirms the shape (G-V2). The nonce is checked against Vapi's response, never against the
     webhook payload or LLM output. An attacker submitting another user's `vapi_call_id` fails because
     that call carries the other row's nonce and is normally already bound.
   - **F3 — unbound and unique:** an atomic `UPDATE … WHERE status='created' AND vapi_call_id IS NULL`
     with a UNIQUE constraint; conflict returns 409 and writes an audit event; the nonce is consumed in
     the same transaction.

   **After F3 Vapi is asked a second time** (B5c), because the call may have ended before the row was
   written, with nobody to tell. Only this answer makes the call `active`. It counts for 60 s
   (`live_until`, set by the database) and is renewed by later checks (B5d), never past one hour after the
   bind. So a call whose end Vapi did not report stays usable for at most 60 s (ADR-0005).

   **Nothing of this runs yet.** No setting turns it on before the live validation (B5e): starting and
   binding a call answer 503, `/vapi-tool` is the legacy handler, and only tests give the code a provider, an in-memory
   one.

   Preferred stronger variant if G-V5 passes: the **server creates the Vapi call** and learns
   `vapi_call_id` first-hand, so no client assertion exists.
3. **Fail closed.** Vapi unreachable, metadata not retrievable (for example Zero Data Retention), or
   any factor failing rejects the bind (`bind_unverified`, retryable). The server never falls back to
   trusting the client claim, the webhook payload, or an LLM-echoed value.
4. **Webhook resolution.** `call.id` (cross-checked with `X-Call-Id`) → `resolve_call` (see
   [04-identity-tenancy-rls.md](04-identity-tenancy-rls.md)) → tenant, user, vehicle and snapshot from
   the row. `carvis_*` fields in the payload, `shop_id`, vehicle, year, make, model in tool arguments
   are ignored for authorization; a model-supplied vehicle that differs from the confirmed snapshot
   yields `vehicle_conflict` as today.
5. **Webhook-before-bind race** (pinned by `test_webhook_can_arrive_before_the_phone_binds_the_call`):
   an unbound `call.id` waits up to about 3 s for the bind to land, then returns the structured
   retryable error `call_not_ready`. There is no payload-trusting auto-bind (this removes today's
   on-the-fly bind in `session_for_webhook`).
6. **Replay and idempotency.** `webhook_events (call_id, event_key)` UNIQUE (B4; the `tool_call_id` is the
   event key, and `vapi_call_id` is resolved to `call_id` before writing) returns the stored response for
   duplicates; ended and stale-generation calls are rejected; a timestamp tolerance is
   added only if G-V1 confirms signed timestamps. A replay needs the credential and writes nothing. It
   returns the stored response only while its call is still the conversation's active, current generation;
   a replay for an ended or superseded call (for example after a vehicle switch ended the conversation)
   returns no technical content. A stored technical answer is sent again only after its question has been evaluated again
   and gives the same answer; otherwise the reply is the new refusal, or `unverified`
   ([13-evidence-protocol.md](13-evidence-protocol.md) §5 "Repeats"; B5d, B7e, B7f).
7. **Tool scope.** The V1 tool set is `lookup_spec` and `set_work_context`; `look_at_part` is preserved but not
   offered in V1 (camera input is deferred, PRD CAR-062). No tool accepts tenant fields, and no tool creates or changes confirmed vehicle context: the legacy `confirm_vehicle`
   ("confirmed aloud") has no authority in v2 and is removed from the V1 tool set or returns a nonconfirming
   result. Only if roadmap D-19 includes CAR-019 does a proposal tool exist; it returns an unconfirmed
   candidate that the technician confirms in the app (`POST /v1/vehicles/{id}/confirm`). `lookup_spec` is
   evaluated against the bound call's conversation snapshot and generation, and its answer is released only
   if that call is still current ([03-data-model.md](03-data-model.md), "Vehicle context rules"). The
   sessionless legacy lookup path is removed in Track B after iOS migrates.
8. **Logging.** Request ID and call ID only; no transcripts or answers; Vapi recording and transcript
   storage disabled unless the retention decision (ADR-0009) says otherwise.

Accepted residual risk: an attacker holding both the victim's JWT and the live nonce within its 60 s
window is the victim; JWT theft is outside the binding design.

## Version 2 of the tool webhook (B5d)

`vapi/ingress.py` and `vapi/question.py`. The route runs it only where the app holds the version 2 ingress, which no setting
can give it before B5e. Legacy and version 2 share no handler and no fallback.

**One request.** The steps run in this order; a 4xx answer has no result entries.

| Step | Otherwise |
| --- | --- |
| `X-Vapi-Secret` equals `VAPI_WEBHOOK_SECRET` or the optional `VAPI_WEBHOOK_SECRET_PREVIOUS` | 401, body not read |
| A JSON object with a `message`, at most 256 KiB | 413; 400 |
| `tool-calls`, `status-update` with `ended`, `end-of-call-report` | Any other type: 200 `{}` |
| `message.call.id` has the syntax of a Vapi call ID; `X-Call-Id` is absent or equal | `invalid_request`; 400 |
| At most 8 tool calls, each with an ID of at most 128 printable ASCII characters | `invalid_request` for the others |
| At most 60 tool calls per call and minute, 20 requests per second, and one waiting request per call | `busy` |
| The call is bound, confirmed, and its user is active and a member. Waits up to 3 s, without a connection, at most 8 requests at once | `call_not_ready` (`retryable`) |
| Vapi's last "live" still counts for 15 s; else Vapi is asked again | `stale_call` if it has ended; `call_not_ready` if the answer is unclear |
| Each tool call in turn: stored event, or work and one committed event. 12 s for the whole request | `unavailable` |
| **Read back:** the response is rendered from the stored rows, read by one statement in a new transaction, only while the call is current: all results or none | `stale_call` |

**A result** is a JSON string with only `status`, `source_grounded`, `answer`, `source`, `reason`, `retryable` and
`simulated` (B7f: `true` on every reply of the Brain in Stage S, absent from every other result). Every
tool-call ID that is worked on leaves one event with its tool, so it means one thing for the whole call: the same ID with
another tool is `invalid_request`, with other arguments it is the first answer again (from B7e only after a new
evaluation of the first question). The answer's text is stored only in
its turn; once purged, a replay is `unavailable`.

| Tool | Result |
| --- | --- |
| `lookup_spec` | `answered`, or a refusal with its code; a turn and the work context |
| `set_work_context` | `remembered`; known component and operation codes only |
| `confirm_vehicle` | `confirm_in_app`, always |
| `look_at_part` | `not_available` |
| Any other | `unknown_tool` |

**The vehicle of an answer is the snapshot's.** Year, make and model are compared as stored. A transmission or wheel size
counts only in a spelling of a closed table; trim, market and engine have no reviewed codes yet. Whatever the table does not
know is absent, never a guess and never a filter, so a record that depends on it asks for clarification. Every word of the
question must be on a closed list: another year, or a variant that is not the snapshot's, is `vehicle_conflict`; any other
word or number is `clarification`. Directly after the car's own name, only a short list of part and job words may follow, so
"Prius Plug-in" or "BMW i" is `clarification` too, and so is a question about both axles. These checks run in every
workspace. What follows them is the Brain's (Stage S, below); in a workspace that the Brain does not serve the question
is refused with `brain_unavailable` ("Technical answers are not available right now. Please check the service manual.",
without the label), `source_grounded: false`, and recorded as a refused turn. Version 2 never searches Qdrant: it knows
neither the call's workspace nor PostgreSQL's withdrawals and `allow_excerpt` (ADR-0011).

**Stage S (B7e).** In a synthetic workspace (D-20) `lookup_spec` is answered by the Brain instead: the answer transaction of
[protocol 13](13-evidence-protocol.md) section 5 (`brain/answer.py`) understands the question, checks the pin first and last,
reads the evidence, and records the turn with its references in one transaction. Its text, refusals too, begins with
"Simulated data." and is spoken as it is; it is sent only within 5 s of the transaction's start, otherwise the result is
`brain_unavailable`. A repeated ID is evaluated again: the stored text is sent only if the new evaluation cites the same
records, versions and digests and compiles the same text; otherwise the new refusal, or `unverified`. The pin is
`V1Runtime.brain_pin`, filled from `CARVIS_BRAIN_PIN` (B7f, off by default; [configuration](../backend/configuration.md)); without it
every such question is `brain_unavailable`. Follow-up
questions and offers that a "yes" confirms need state between turns and come later; each question stands alone. Every other
workspace is refused as above.

**The label (B7f).** Every result of the Brain, an answer or a refusal, under the pin or without it, late (A6) or repeated,
carries `"simulated": true`; the stored response keeps it, so a repeat sends it again. A result of any other workspace has no
`simulated` key. `/v1` shows the same label from the workspace's immutable marker ([05](05-api-v1.md)).

Not decided here: whether Vapi resends an ID, what its timeouts are and where the IDs are in a payload (G-V3, G-V6). Every
wrong assumption refuses.

## Adversarial tests (must pass, with real provider response shapes pinned by G-V1…G-V6)

- Missing, empty or wrong credential ⇒ 401; app refuses to boot without a credential.
- Valid-JWT attacker submits a victim's live `vapi_call_id` with their own nonce ⇒ rejected; with no
  nonce ⇒ rejected; replays a captured bind ⇒ rejected; binds after TTL ⇒ rejected; binds a call whose
  assistant is not ours ⇒ rejected; two users race for one `vapi_call_id` ⇒ exactly one wins (409).
- Vapi API down or metadata unavailable ⇒ bind fails closed.
- Webhook with attacker-chosen `carvis_*` metadata or session ID for an unbound or other call ⇒ ignored.
- Tool arguments naming another tenant's `shop_id` or vehicle ⇒ ignored or `vehicle_conflict`.
- Replayed `toolCallId` on the current call ⇒ identical response, or a refusal if the evidence behind a technical answer has changed; one `turns` row; `X-Call-Id` ≠ `call.id` ⇒ 400.
- Vehicle switch between a tool call and its response, or a replay after the switch ⇒ no technical content
  released for the old vehicle; the old call is ended.
- A tool claiming the technician confirmed a vehicle aloud ⇒ no snapshot created, context unchanged.
