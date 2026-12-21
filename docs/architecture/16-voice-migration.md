# 16 — Voice migration plan (ADR-0013)

**Status:** accepted with [ADR-0013](../decisions/0013-voice-conversation-architecture.md) (owner, 2026-12-20). Vapi
stays in service until this migration retires it (VC-13). Every external speech or conversational provider needs
documented zero data retention and no training before activation (VC-11). Conversational vehicle identification is
in V1 as candidates from records with on-screen selection and an explicit confirmation tap (D-19; VC-5). Under `AGENTS.md`
"Protected boundaries", `/vapi-tool`, the Vapi transport and `VoiceSessionController`/`ConversationMachine` change only
through this scoped migration.

Based on the voice investigation of 2026-12-20 (its document 04, private workspace), amended for the owner's decision:
a constrained conversational orchestration plane is part of V1, LiveKit is the leading production candidate, the
CARVIS-owned pipeline is the comparator, the vendor-free Apple loop comes first, and the Vapi baseline arm is dropped.
Line counts are from the audit at `5526652`; new sizes are estimates.

## 1. Backend: kept, replaced, deleted

| Component | Fate | When |
| --- | --- | --- |
| `brain/*` | **Kept.** Evidence rules unchanged. Additive: segment metadata on compiled text (sentence boundaries; warning, caution and condition kinds), class A. **Built in VC-3:** `brain/compile.py` returns the text with its segments (`compiled_answer`, `compiled_refusal`, `compiled_unclear`; the text is unchanged and `answer()`, `refusal()`, `unclear()` still return it), and `brain/answer.py` carries them on `Reply.segments`, a kept repeat included | VC-3 |
| `api_v1/questions.py` (typed path) | **Kept.** Its transaction is the core of every technical voice turn; the utterance handler wraps it, with no new transaction code | — |
| `api_v1/conversations.py`, history, retention, `log_config.py` | **Kept** | — |
| `conversation_store/store.py` | **Kept.** `vapi_call_id` and the lease SQL go dormant, then are dropped in the cleanup migration | VC-13 |
| `vapi/question.py` (closed vocabulary, vehicle conflict) | **Kept**, moved to a provider-neutral module used by the resolver. Not moved in VC-2, which leaves the Vapi ingress untouched and has no resolver; the VC-2 schema and guard read the Brain's own list (`brain.questions`) | VC-4 |
| `db/context.py` `resolve_call` | Module kept; the Vapi lookup goes dormant | VC-13 |
| **New** `backend/voice/`: intent schema and validator, fixture intent model, resolver, router, phrase library and guard, tickets, spoken form, normalizers, action proposals, routing audit | Add (≈ +1,200 to 1,600 lines). **Built in VC-2:** `intents.py` (M1 schema and strict validator), `fixture_model.py`, `router.py` (defaults to the Brain), `phrases.yaml` and `phrases.py` (library, slot filling, lint at load), `guard.py` (M5), `audit.py` (M8; a structured log event until a class B migration lets `carvis.audit_events` hold it). **Built in VC-3:** `spoken.py` (the deterministic spoken form `carvis-spoken-1`, the value-segment rule, and the inbound normalizer `normalize_heard`, which joins a spelled-out trouble code, or the digits right after a word such as "code", "part number" or "VIN", before the Brain hears the question; other runs of number words stay words) and `tickets.py` (M6 Ed25519 speech tickets: signing, the single producer `answer_ticket`, verification with a nonce ledger; the key is `CARVIS_SPEECH_SIGNING_KEY`, ephemeral in `local`) | VC-2 to VC-5 |
| **New** routes: voice sessions, utterances, context, actions ([05](05-api-v1.md)) | Add. **Built in VC-2** (`api_v1/voice_sessions.py`), behind `CARVIS_VOICE_SESSIONS`, off by default: session start and end, and utterances (the session is its call generation until VC-4). **VC-3:** the start returns the public `speech_key`; an `answer` reply carries a signed speech ticket, its segments in spoken form and the verbatim `text` (A6: the ticket's hash is `sha256(spoken_form(turn.text))`); a technical utterance is normalized (`normalize_heard`) before the typed transaction. Context and actions stay proposed | VC-2, VC-4, VC-5 |
| **New** `POST /v1/speech`, session grant | Add, production arm only, after documented zero data retention and no training for each provider | VC-11 |
| **New** migration: `voice_sessions`, `turns.resolved_question`, `turns.delivery`; extend `carvis.audit_events` for voice routing events (M8: the actions and enum-only columns of `voice.audit.RoutingEvent`, an app insert policy). **Built in VC-4a** as `0024_voice_sessions` ([03](03-data-model.md) "Voice sessions and delivery"): the routing events are stored (and still logged), the warning state and delivery are on the turn with `POST /v1/turns/{id}/delivery`, and the session row holds keys and times only; its context columns come with the VC-4b resolver | Add (class B) | VC-4a (built), VC-4b |
| `vapi_assistant.py` + prompts | **Deleted** after cutover; persona lines seed the phrase library | VC-13 |
| `vapi/client.py` (provider record check, purge delete) | **Deleted**; the account purge's Vapi delete is removed | VC-13 |
| `vapi/ingress.py`, `vapi/recorder.py`, `webhook_auth.py`, `ops/staging/call_page*` | **Deleted** | VC-13 |
| `api_v1/calls.py` bind | **Deleted** (the call row stays as the session's generation) | VC-13 |
| `main.py` `/vapi-tool` | **Deleted** with the cutover | VC-13 |
| **LiveKit agent** (arm B) | Prototype only until the owner chooses it: one Python worker, the `llm_node` calling the same `backend/voice/` policy through `/v1` with a session grant | VC-10 |

## 2. iOS: kept, replaced, deleted

| Component | Fate | When |
| --- | --- | --- |
| `ConversationMachine.swift` | **Phases kept.** Call events become session and turn events (listening, heard, thinking, speaking, ducked, stopped, follow-up window, idle). Dial mapping unchanged | VC-1 |
| `VoiceSessionController.swift` | **Reworked**: no provider call, no bind; drives a `VoiceTurnEngine` | VC-1 |
| `CarvisConversationCoordinator.swift` | Adapted (Vapi config load and the voice switch) | VC-1 |
| `Speech/PhoneAudioRoute.swift` | **Replaced** by `VoiceAudioEngine` for the Apple loop: one `.playAndRecord` + `.voiceChat` + HFP session, one engine with voice processing. The file stays for the dormant Vapi path and is deleted with it | VC-1, VC-13 |
| `BayMode/BayWakeListener.swift` | Moves onto the shared engine's tap; on-device and no-transcript rules kept | VC-1 |
| `Jobs/DictationRecognizer.swift` (dictation) | **Moved** onto the shared engine through the `.dictation` claim; ADR-0012 drafting rules kept (on-device only, yields to the session) | VC-1 (done) |
| `Speech/VoiceListener.swift` (glasses Bluetooth wake, Vapi glasses path only) | Moved onto the shared engine through audio claims, or deleted with the Vapi glasses path | VC-5 |
| `Speech/SpeechOutput.swift` (system TTS) | Development voice of the baseline; later the offline fallback | VC-1 |
| `Views/Call/CallFeed.swift` | **Rebuilt from the turn record**; the provider-transcript value extraction is removed. **VC-3:** the voice session's reply card is built from the recorded turn (`answer_text`), and a reply whose text is not its turn's is shown but never read (M7); `CallView` marks a readout stopped early as "Not read to the end", with a warning label when a warning was not heard (an interim treatment; VC-6 replaces it from Figma). The Vapi call feed is untouched until VC-13 | VC-3, VC-6 |
| `Speech/VapiAgent.swift`, Vapi and Daily packages | **Deleted** after cutover | VC-13 |
| **New** `VoiceAudioEngine`, `STTStream` (Apple first), `SpeechPlayer` (cancel, duck), `CommandSpotter`, `ApprovedSpeech` (only from a verified ticket or bundled phrase) | Add (≈ +1,000 to 1,300 lines). **Built in VC-3:** `ApprovedSpeech` comes only from a `SpeechTicketVerifier` result (signature through `SpeechCrypto`, CryptoKit in the app; user, session, generation, utterance, the turn on screen, expiry and single use) or a bundled phrase; `Readout.swift` (duck then decide, segment resume, repeat and continue; `WarningLedger`: each turn's warning state, generated, partial, played or acknowledged by a tap only, and the notice before the next technical reply for the same vehicle or job, never after End; ADR-0013 §4 owner amendment; the server records it on the turn since VC-4a, and session start returns the unresolved ones, which the ledger restores); `VoiceTurnEngine` reads one segment at a time; `V1VoiceSessions.swift` is the client of the three routes, and a voice question goes through the voice session when the server has it on, else the typed route (shown, not read). Debug builds trust the key from session start; Release builds only `CarvisSpeechPublicKey` in `Info.plist` | VC-1, VC-3 |

## 3. Tests

| Suite | Fate |
| --- | --- |
| Brain, store, typed path, B5a, B5b, retention, logging privacy, safety oracle, protocol 13 cases | **Untouched; the safety net** |
| `test_b5c_call_bind.py`, `test_b5d_tool_webhook.py`, `test_vapi_assistant.py`, `test_webhook_auth.py`, `test_b10_*` | Retired at VC-13, **after porting any case not already covered** by the typed-path and B7e suites (repeats, read-back, freshness) |
| New backend | **Built in VC-2** (`test_vc2_voice_policy.py`, `test_vc2_voice_sessions.py`): schema fuzzing, router default-to-Brain, guard table and phrase lint, routing audit completeness and allowlist, row-level security negatives on the three VC-2 routes. **Built in VC-3** (`test_vc3_protected_speech.py`, unit; `test_vc3_voice_speech.py`, db-10): segment kinds, spoken form golden table and properties, normalizer and value tables, A6, A8 (forged, altered, expired, replayed, other user, malformed, unknown kind, lifetime), the single producer of `answer` tickets (AST), the signing key setting, and through the app A6, A8, A9, case 29 by repeated utterances, no key and a late utterance after End. Later packages: grounding negatives; resolver and follow-up set; router default-to-Brain; guard and phrase lint; canary leakage; adversarial leakage set (≥ 1,000); tickets (forged, altered, expired, replayed, other user, single producer); spoken form golden and round-trip; normalizer tables; action authorization set; row-level security negatives on every new route; routing audit completeness; logging allowlist |
| iOS `VoiceSessionControllerTests`, `V1CallTests`, `ConversationMachineTests`, `BayModeTests`, `CallFeedTests` | Rewritten or adapted for session and turn events; the card is built from the turn |
| New iOS | **Built in VC-3** (`VoiceTurnTests`, `VoiceSessionTests`, with a test stand-in for the signature on Linux and a CryptoKit check of a server-signed ticket on Apple platforms): ticket verification matrix, `ApprovedSpeech` construction, duck then decide, resume and repeat (case 29), the A10 notice rule, A9, expired tickets not read (A13), and the interrupted-warning regressions (interruption, background noise, session termination, resumption). Planned: `ApprovedSpeech` construction; duck-then-decide; segment resume and repeat only when protocol 13 §5 gives the unchanged stored text, otherwise the new refusal or `unverified` (case 29); unheard-warning notice; follow-up window and idle; audio-claim ordering; confirmation window; uplink paused while an on-device draft is open; vehicle candidates rendered for on-screen confirmation only; playback stops on End, sign-out and vehicle switch |

## 4. B5, gates and B7f

| Item | Disposition |
| --- | --- |
| B5a, B5b | **Kept** (provider-neutral, merged) |
| B5c (bind, two provider checks) | **Superseded.** Dormant until cutover, then deleted. ADR-0005 is superseded for future voice (ADR-0013 accepted 2026-12-20) |
| B5d (ingress v2) | **Superseded**; its semantics live in the typed path that the utterance handler wraps |
| B5e | **Becomes the V-gate (VC-12)**: live validation of the new path on a device. Still the release gate; covers ADR-0013 Verification A and B, D-14 spoken-output integrity, audio stop on end, processor retention in writing |
| G-V1 to G-V6, G15 | Moot on cutover; until then they apply to any Vapi use |
| D-9 limits | Apply only to Vapi, which has no further evaluation arm |
| D-14 | Unchanged in force; testable offline first (back-transcription), then on a device |
| B7f | **Unaffected and off.** Every voice path calls the same `respond(..., pin=...)` |

## 5. Phases

| Phase | Packages ([15](15-m4-m5-roadmap.md) "Voice track") | Vendors | Exit |
| --- | --- | --- | --- |
| 0. Decide | VC-0: ADR-0013 and these documents | None | The owner accepts ADR-0013 |
| 1. Integrated synthetic shop, vendor-free | VC-1 to VC-7 | **None** | The synthetic-shop scenario passes in the simulator; device run-sheet items on the owner's device with approval |
| 2. Evaluation | VC-8 (Apple model, device), VC-9 (harness, corpus), VC-10 (LiveKit vs CARVIS pipeline, model and voice bake-off) | Free tiers only, **each sign-up approved by the owner**, $0 cap | The owner chooses the production arm, model and voice |
| 3. Production voice | VC-11 | The chosen vendors, **activation approved by the owner** | ADR-0013 Verification A and B pass on a device |
| 4. V-gate | VC-12 (was B5e) | Same | The owner's explicit yes (release gate) |
| 5. Cleanup | VC-13 | — | Vapi removed; voice preservation and typed suites green |

## 6. Rollback

Until VC-13, the Vapi code stays dormant and the new routes sit behind a setting that is off by default outside local
and authorized test environments (`CARVIS_VOICE_SESSIONS`, VC-2; off by default everywhere, `on` turns them on). Reverting is switching it off and shipping the previous app voice switch. After
VC-13, rollback restores the deleted modules from history.
