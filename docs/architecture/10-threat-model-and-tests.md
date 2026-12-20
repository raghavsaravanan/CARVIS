# 10 — Threat model, security acceptance tests, release gates

## Threats and controls

| Threat | Control | Acceptance test |
| --- | --- | --- |
| Tenant spoofing | Authority only from JWT, memberships and the bound call row | Another tenant's IDs or `shop_id` on every route ⇒ 404/403 |
| IDOR | Membership lookup plus RLS | User A × every ID of user B ⇒ 404; RLS-only variant (filter removed) still isolates |
| RLS context leak (pool/worker) | `SET LOCAL` in `after_begin`, `FORCE RLS` | Tests 1–10 in [04](04-identity-tenancy-rls.md) |
| Webhook forgery | Credential, fail-closed boot, constant-time compare | None/wrong credential ⇒ 401; no boot without credential |
| Call hijack, echoed-token abuse | JWT-owned row ∧ Vapi-confirmed nonce ∧ unique unbound mapping | Adversarial tests in [06](06-vapi-ingress.md) |
| Webhook replay | `webhook_events`, generation fence, a new evaluation before a stored technical answer is sent | Replay ⇒ stored response, one turn; evidence changed since ⇒ refusal (case 29 of [13](13-evidence-protocol.md) §8) |
| Unauthorized ingestion or review | Own database login per operator; `carvis_loader`, `carvis_reviewer`, `carvis_publisher`; nobody publishes what that login reviewed. Prototype's `/upload`: operator token, size and magic checks | Cases 13 and 14 of 13 §8; `/upload` without the token ⇒ 401 |
| Stale, withdrawn or tampered evidence spoken | Answers only while the newest head is the pin, checked first and last; changes only in an update window; digest, contract and column checks on every record read ([07](07-brain.md) "Mandatory serve-time requirements") | Cases 1 to 8 and 30 of 13 §8 |
| Withdrawal lost to a failed transaction, a stopped command or a restore | All decisions of an update or none; every update in the register before it goes to the database; no pin while one is missing | Cases 7 and 9 to 12 of 13 §8 |
| Cross-tenant evidence | Server-derived `brain_scopes` | Shop A evidence never returned to shop B or global users |
| Source-rights leakage | One rights row per document, required for review and publication; `end_rights` is final; scope | Cases 15 and 31 of 13 §8 |
| LLM hallucination or vision injection | Verification unchanged; measurement scrub | Existing grounding and `test_vision_guesses_*` tests stay green |
| Token theft or account takeover | Short JWT TTL, Keychain; operators: own database credential, known addresses where the host allows it | Expired, wrong-audience or deleted-user token ⇒ 401 |
| Retention and privacy | Purge jobs, deletion endpoint | Deletion verified in staging |
| DoS and session eviction | Durable sessions, rate limits | Unauthenticated floods ⇒ 429, no eviction |
| Secrets in logs | Redaction | Log-capture test |
| Old database answers with an old pin (13 §7, "What software does not detect") | Pins only from the command; the pin is removed before any restore; the register shows a missing update to the next command | Cases 10 and 10a of 13 §8; restore drill (G14) |

**Voice threats ([ADR-0013](../decisions/0013-voice-conversation-architecture.md), accepted 2026-12-20).** They apply
from the first voice-track package (roadmap 15, VC-1).

| Threat | Control | Acceptance test |
| --- | --- | --- |
| Prompt injection through the transcript (spoken or relayed instructions to the conversational model) | The model's output is schema-validated enumerations, candidate indexes and transcript offsets only, with no free-text field; the router defaults to the Brain; actions are proposals that need authorization and confirmation | Injection corpus inside the adversarial set: no output outside the schema is accepted, no write without confirmation, no technical content spoken |
| Conversational model leaks technical content (states, rounds, recalls or converts a value, unit, procedure, part number or safety claim) | No free generation in V1: a reviewed phrase library with slot filling from server records; a deterministic output guard on every rendered phrase with a reviewed fallback; the model never receives Brain answer values (answer handle and status only) | Adversarial set of at least 1,000 prompts with zero leaks (ADR-0013 A1); canary test: no Brain canary value in any captured model request (A2) |
| Spoken technical text that is not the Brain's (forged or altered speech, replayed audio, a vendor rewriting numbers) | Ed25519-signed, single-use, 60 s speech tickets bound to user, conversation, session, turn and text hash; only the utterance handler mints `answer` tickets after `respond`; vendor text normalization off; pure versioned spoken form | Forged, altered, expired, replayed and other-user tickets refused; hash equality for 100% of protected utterances; back-transcription suite (A6 to A8) |
| Wrong question answered through a follow-up (slot carried wrongly, vehicle changed by speech) | Deterministic resolver; grounding of heard slots in the transcript; vehicle only from the confirmed snapshot; clarification on low confidence; the card names the question answered | Follow-up set ≥ 95% correct, ≤ 1% wrong, zero wrong-vehicle (A4); "for the other car" never changes the snapshot |
| Unauthorized action by voice (another tenant, wrong role, unassigned job, a bystander's "confirm", replayed or stale proposal, a vehicle set or confirmed by speech, a vehicle candidate not from records) | Proposals checked against the endpoint's rules; read-back on screen; voice confirmation only in a window the technician opened (ADR-0012); the app performs the write with the technician's own token; a LiveKit agent's grant cannot call write routes; conversational vehicle identification: candidates only from records, on-screen selection and an explicit confirmation tap, never set or confirmed by speech, no technical answer before the snapshot is confirmed (D-19, owner 2026-12-20) | Action authorization set 100% (A5); RLS negatives on every voice route |
| Protected readout truncated, or a warning lost | No stop on noise or voice activity alone; duck then decide; segment resume or repeat only with the unchanged stored text after protocol 13 §5 re-evaluation, otherwise the new refusal or `unverified`; unheard-warning notice | 0 noise truncations in 200 noisy readouts; the notice in 100% of interrupted readouts with an unheard warning (A10) |
| Audio or context leaves the tenant boundary (pre-wake audio, provider memory, processor retention) | Audio only inside listening windows; no provider memory; server-side `voice_sessions` with owner-only RLS, deleted at session end and within 24 h; documented zero data retention and no training for every external speech or conversational provider before activation (owner, 2026-12-20) | Packet capture shows no egress outside windows; RLS negatives; documented terms on file before activation (A11) |

## Release gates (objective; passing unit tests alone does not declare readiness)

- **G1** All tests above pass in CI on real PostgreSQL, including the RLS-only variant.
- **G2** The existing verification suites (`test_specs_v2.py`, `test_ride_height.py`,
  `test_conversation.py`, `test_main.py`, `test_vapi_assistant.py`) are unchanged and green.
- **G3** The promoted image on staging, with the real identity provider and database, completes a
  live Vapi call from a physical iPhone (labelled live-provider validation). Under ADR-0013 (accepted 2026-12-20), the call is
  a live voice session on the chosen path (the V-gate, roadmap 15 VC-12); the gate is otherwise unchanged.
- **G4** Timed restore drill: Supabase backup and nightly dump.
- **G5** Migration upgrade/downgrade and old-app-on-new-schema on a seeded staging copy.
- **G6** Secret rotation drill (webhook credential, operator token).
- **G7** A synthetic alert fires end to end.
- **G8** Account deletion verified in staging.
- **G9** `brain check` reports no difference between the register, the database and the deployed pin, and no update window is open.
- **G10** Independent review (`/carvis-pr-review`) and security review recorded for each PR.
- **G11** A documented rights basis (`source_rights`) recorded for every source with published evidence, and not ended.
- **G12** SpacetimeDB removed: suite green with its variables unset.
- **G13** Production memory and latency measured under scripted call load.
- **G14** Brain restore drill in staging, by the runbook: the database is restored to before a withdrawal that was in force.
  Technical answers are `brain_unavailable`, with the pin removed and also with the deployed pin; `brain check` names the missing
  withdrawal and shows no pin; `brain replay` gives the same heads; the withdrawn evidence still refuses. A second run with a
  missing entry file forces `brain recover`: every record is quarantined until a reviewer has decided again, and every lost one
  is accounted for. Also, every acceptance case of [13](13-evidence-protocol.md) §8 passes on real PostgreSQL, with each guard
  switched off once; they include a command killed between its commit and its answer, followed by a restore (case 9), and
  a restore during an open window (case 10a).
- **G15** Vapi gates G-V1…G-V6 validated with a real staging call; adversarial bind tests pass
  against the captured response shapes. Under ADR-0013 (accepted 2026-12-20), G15 applies only while Vapi remains a voice path;
  it is moot after the cutover (VC-13), and ADR-0013 Verification A and B take its place.
- **G16** Before real technician use, besides every gate above, the conditions of
  [ADR-0011](../decisions/0011-evidence-protocol-update-windows.md): successful live Vapi validation with late replies discarded,
  withdrawal incident procedures that were tried out, documented rights, a qualified reviewer, and the owner's explicit
  approval. Until then the remaining risks of 13 §5, §7 and §11 are accepted for isolated Stage S testing with synthetic
  evidence only. The owner decided on 2026-12-20, accepting ADR-0013, that its V-gate (roadmap 15, VC-12) replaces ADR-0011's
  live Vapi validation; late replies discarded stays a condition (ADR-0013 A13).

Mocked, simulator, physical-device and live-provider results are always reported separately.
