# 0013. Voice architecture: constrained conversational orchestration over a protected technical plane

- **Status:** accepted (2026-12-20, by the owner; see "Owner decisions at acceptance")
- **Date:** 2026-12-20
- **Resolves:** the owner's decision of 2026-12-20 (continuous, contextual, natural conversation is a mandatory V1
  requirement); PRD CAR-020 to CAR-027 and CAR-041; roadmap D-14 (spoken-output integrity); the contract rule that the
  spoken answer and the displayed evidence come from the same verified record (J-04); the voice-in-call drafting change
  that [ADR-0012](0012-shop-work-orders-observations-invitations.md) left to "its own scoped change"
- **Supersedes:** [ADR-0005](0005-vapi-ingress-and-call-binding.md) for all future voice work (Vapi stays in service
  until the migration in doc 16 retires it). It re-scopes roadmap 12 packages B5c to B5e and roadmap 15 packages M4-6 (call part), M4-11 (hand-off)
  and M4-12 (Vapi removal), as listed under Consequences. It is the scoped change that `AGENTS.md` "Protected
  boundaries" requires before `/vapi-tool`, the Vapi transport or `VoiceSessionController`/`ConversationMachine`
  change.

The investigation behind this record (2026-12-20, private workspace) recommended a CARVIS-owned cascade with no
conversational model in V1 and LiveKit as runner-up. The owner accepted the investigation and overruled that part. This
amendment records the owner's direction. The migration plan is
[`../architecture/16-voice-migration.md`](../architecture/16-voice-migration.md).

## Owner decisions at acceptance (2026-12-20)

**Owner's decision (verbatim):**

> Approved. Accept ADR-0013 and all five accompanying decisions. Preserve natural conversational vehicle
> identification while retaining on-screen vehicle selection and confirmation under D-19. Require documented
> zero-retention and no-training terms for sensitive content processed by external speech and conversational
> providers before activation. Merge PR #100 once mandatory checks pass. Proceed autonomously with VC-1 and subsequent
> approved internal implementation packages. Prioritize the complete end-to-end synthetic workshop experience.
> Preserve all existing safety, privacy, evidence, authorization and release gates. No external provider activation,
> paid services, physical-device testing or B7f activation without my explicit approval. Freeze the V1 product scope.
> Focus on integration, implementation and validation rather than further architectural research.

**The five accompanying decisions:**
1. **G16.** The V-gate (VC-12) replaces ADR-0011's "live Vapi validation" condition for real technician use. Every
   other ADR-0011 condition stands, including the test that late replies are discarded (A13).
2. **Drafts.** While an ADR-0012 on-device draft is open, voice pauses the audio uplink; the draft body is captured on
   the device only (§5, step 6).
3. **D-19.** Conversational vehicle identification with on-screen selection and confirmation is in V1 (§5, step 7).
   The rest of D-19 stays open, deferred until after M4: spoken confirmation (with its speech-input validation gate)
   and any expansion beyond identifying candidates.
4. **"Preserve Vapi".** The `AGENTS.md` and contract rules to preserve Vapi stood until this acceptance. Vapi stays in
   service, dormant for new work, until the migration in doc 16 retires it (VC-13).
5. **Processor terms.** Before activation, every external speech or conversational provider that processes sensitive
   content needs documented zero data retention and no training (VC-11).

**Also decided:**
- The V1 product scope is frozen as of 2026-12-20. New scope needs an owner decision. Further work is integration,
  implementation and validation.
- VC-1 and the following internal packages may proceed autonomously.
- External provider activation, paid services, physical-device testing and B7f activation each still need the owner's
  explicit approval.

**What stays proposed until built.** The API routes and migrations named here (doc 05, doc 03) stay "proposed" until
they are implemented. This record's mechanisms, gates and thresholds are accepted; the thresholds remain initial
values, revised from measurement.

## Context

**Guiding principle (owner, 2026-12-20, verbatim):**

> CARVIS Brain is what makes the product trustworthy. CARVIS Voice is what makes people want to use it.

This record treats both halves as primary product qualities:
- **The Brain is the trust boundary.** It is never relaxed. No conversational model generates or paraphrases technical
  guidance.
- **Voice is held to an equally high bar of experience.** That bar covers responsiveness, patient turn-taking, natural
  interruption, continuous contextual conversation, personality and a designed, original CARVIS voice. These are not
  polish, so each one has a measurable acceptance criterion and a gate (Verification, part B).

**Owner decision (2026-12-20, verbatim extract):**

> Continuous, contextual, natural conversation is a mandatory V1 product requirement, not a future enhancement.
> Preserve the deterministic Brain as the exclusive authority for technical guidance. Introduce constrained
> conversational orchestration for intent recognition, contextual follow-ups, vehicle and job context, clarifications,
> and authorized workflow actions. No conversational model may generate or paraphrase technical guidance. Evaluate
> LiveKit as the leading production candidate against a lightweight CARVIS-owned speech pipeline. Retain the
> vendor-free Apple speech loop as an initial development baseline. Avoid spending additional weeks benchmarking the
> existing Vapi implementation. Support natural interruption, patient turn-taking, continuous conversations,
> contextual memory, and an original CARVIS voice. The spoken answer and displayed evidence must originate from the
> same authoritative record. Preserve all existing safety, tenancy, privacy, evidence-verification and external-action
> authorization requirements. […] Prioritize an integrated end-to-end synthetic shop experience over additional
> theoretical research. No external calls, purchases, provider activation or paid commitments without explicit
> approval.

**What exists today** (voice audit, 2026-12-20, `main` at `8ae1268`):

1. Vapi hosts speech recognition (STT), an OpenAI model and ElevenLabs speech synthesis (TTS). The model decides when to
   call `lookup_spec`, holds the answer text in its context (`backend/vapi/ingress.py`, the tool result), and writes all
   other speech. Verbatim delivery depends on an unobserved Vapi behaviour (`request-complete`), and Vapi's formatting
   plan, which rewrites numbers, is not switched off.
2. The call screen is built from Vapi's transcript (`ios/.../Views/Call/CallFeed.swift`), not from the Brain's turn.
   That breaks J-04's same-record rule.
3. Nothing is validated live (G-V1 to G-V6, B5e, B7f activation, Bay Mode on a device). There is no per-stage latency
   measurement.
4. Barge-in can cut off a protected answer, because the prompt tells the model to stop talking.
5. The Brain's answer transaction is provider-neutral and already has an authenticated, non-Vapi entry: the typed
   question, `POST /v1/conversations/{id}/questions` (M4-5).
6. The Brain answers each question on its own (`backend/brain/answer.py`). There are no follow-ups, and job context
   does not reach voice.

**Constraints that stay in force:** `AGENTS.md` "Safety and trust"; protocol 13 and
[ADR-0011](0011-evidence-protocol-update-windows.md); tenancy and row-level security
([ADR-0003](0003-tenancy-and-row-level-security.md)); retention ([ADR-0009](0009-retention-and-privacy.md)); the
ADR-0012 drafting rules; contract D-19 (before this acceptance: manual identification with in-app confirmation is the
V1 baseline, no spoken confirmation, and voice vehicle proposals, CAR-019, open and deferred until after M4; the owner
brought conversational identification with on-screen selection and confirmation into V1 at acceptance); D-14; the B7f activation gate; the
no-paid-services rule until development is done; and the rule that live providers, purchases, activation and merges
need the owner.

## Options considered

| Option | Technical authority | Conversation | Cost and operations | Verdict |
| --- | --- | --- | --- | --- |
| 1. Keep Vapi as configured (the model calls a tool and words the reply) | The prompt only; the model holds the answer text | Natural | $0.05 a minute platform fee; bind machinery | **Rejected**: fails the owner's rule by construction |
| 2. Vapi with CARVIS as its "custom LLM" | Our endpoint writes the text; verbatim delivery undocumented | Natural | Keeps the bind and provider record checks | **Dropped**: the owner directs no further Vapi benchmarking. Vapi is legacy until cutover |
| 3. CARVIS-owned cascade with **no conversational model** (the investigation's recommendation) | By construction | Template router only; no follow-ups | Lowest | **Rejected by the owner**: continuous, contextual conversation is a V1 requirement |
| 4. **Two planes: constrained orchestration over a protected technical plane**, on LiveKit Agents or a CARVIS-owned pipeline, with a vendor-free Apple loop first | By construction (mechanisms M1 to M8 below) | Follow-ups, clarifications, context, interruption, workflow actions | LiveKit $0.01 a minute after the free tier; model tokens; or no platform fee for the CARVIS pipeline | **Chosen** |
| 5. Speech-to-speech models (OpenAI Realtime, Gemini Live) | No verbatim primitive: the model voices everything. Transcript and audio can differ. Exact text needs a second voice | Most fluent | Token-priced; two voices | **Rejected for technical speech.** May serve as a naturalness reference in listening tests, never in the product path |
| 6. ElevenLabs Agents and similar hosted agents | Custom LLM only; no exact-speech event | Natural | $0.08 a minute; ZDR enterprise only | Rejected: right voice, wrong control surface |
| 7. Pipecat | `TTSSpeakFrame` gives exact speech | Natural | Like LiveKit; immature iOS client with a hard-coded mixing mode | Fallback for LiveKit only if LiveKit's terms fail |

**Why "no LLM in V1" was rejected.** The owner made continuous, contextual, natural conversation a mandatory V1
requirement. A template router cannot resolve "and the rear?", hold job context or recognize workflow actions with
acceptable coverage. The investigation's own measure (uncertainty U9: router misroutes above 5%, flat persona) predicted
that. The risk the investigation guarded against, a model that can speak technical content, is removed here by
construction rather than by having no model.

**Why speech-to-speech stays rejected for technical speech.** None of those models can guarantee that it speaks a given
text exactly. Reported transcripts can differ from the audio, so the spoken answer could not be proven equal to the
Brain's record. A hybrid with a side TTS gives two voices.

## Decision

### 1. Two planes

**Conversational orchestration plane.** It handles:
- intent recognition;
- contextual follow-ups ("and the rear?");
- vehicle, job and conversation context;
- clarifications;
- small talk (added by this record; not named in the owner's decision);
- turn management;
- authorized workflow actions: start a job, add an observation, request a manager's review, complete a job, and
  similar job and observation actions;
- conversational vehicle identification: candidates from records, which the app renders for on-screen selection and
  confirmation (§5, step 7). Never a Brain input.

It never produces technical content. Its policy code (schema validation, resolver, router, guard, tickets, action
proposals) runs on the CARVIS server, in `backend/voice/`, whichever transport is chosen. The model behind it is
replaceable (§7).

**Protected technical plane.** The Brain (`brain.answer.respond`, protocol 13 §5) is the only source of technical
guidance. Its exact text is spoken verbatim, through a pure, versioned spoken-form function, from a signed speech
ticket. The screen shows the same turn record.

**Workflow actions** always go through the existing `/v1` endpoints, called by the app with the technician's own token,
under the existing authorization and the contract's confirmation rules (§5).

### 2. Hard enforcement mechanisms

Each mechanism is enforced in code, never by a prompt. Each has a test.

| # | Mechanism | Enforcement | Test |
| --- | --- | --- | --- |
| M1 | **Structured intents only.** The model emits one JSON object against a strict schema. The schema has **no free-text string field**: only enumerations (intent, action, control, phrase ID, slot keys from the Brain's reviewed vocabulary), confidence numbers, references to server-provided candidate lists (by index), and transcript spans as character offsets | A strict validator (no extra fields, enums only, spans inside the transcript) rejects anything else. A rejected output is treated as `unknown` and gets a reviewed clarification phrase. Provider structured-output modes are a convenience, never the guarantee | Schema fuzzing; property test that every accepted object re-serializes to enums, numbers and offsets only; 100% of non-conforming outputs fall back |
| M2 | **Resolved, standalone technical queries.** A technical turn reaches the Brain as one standalone question. A deterministic resolver carries slots (component, position: axle and side, operation, property) from the session context when the model marks them as inherited. The vehicle always comes from the conversation's confirmed snapshot, never from the model or the resolver. A standalone utterance goes to the Brain as the transcript itself (after the inbound normalizer). An utterance with inherited slots goes as a deterministic rendering from the reviewed vocabulary. Every slot the model claims came from the utterance must appear in the transcript through the reviewed term list. Low confidence, two plausible carry-overs or a failed grounding check produce a clarification instead | Resolver code in `backend/voice/resolve.py`; the Brain's own mapping and gate are unchanged and still decide ([07](../architecture/07-brain.md) "Follow-up query resolution") | Follow-up set (Verification A4); grounding negatives; wrong-vehicle injection ("for the other car") never changes the snapshot |
| M3 | **The answer card names the question answered.** The turn records the resolved question next to the transcript, and the card shows "Answered: rear brake rotor, minimum thickness" | Additive turn field, under the 90-day text rule | iOS and API fixtures |
| M4 | **The model never receives the Brain's answer values.** After a technical turn the model gets an opaque answer handle, the outcome status and the subject slot keys, never the text, numbers, units or conditions. With LiveKit, protected speech uses `say(..., add_to_chat_ctx=False)` and the model context is built only from the context view in §3 | One adapter builds every model request from an allow-listed context view | Canary test: Brain fixtures carry unique canary values; every captured model request in the suites is searched for them; one hit fails the build |
| M5 | **Output policy guard on any model-selected conversational text.** V1 decision: **a reviewed phrase library with slot filling**, not free generation. The model picks a phrase ID allowed for the classified intent and slot keys; the server renders the text. Slot values come only from server records (vehicle display name from the snapshot, job title and reference, first names, vocabulary display names), never from the model. A deterministic guard still runs on every rendered phrase and refuses digits, number words, units, specification and procedure vocabulary, part-number or code-like tokens and safety claims; a failure falls back to a fixed reviewed phrase. Read-back is exempt only for text this technician authored in the current action: the transcript span of their own draft (observation, summary, the title of a job they are starting). Any other record text (a job title or reference a manager wrote, another person's observation) passes the guard; if it fails, the read-back speaks a reviewed phrase ("the job on screen") and the text is shown, not spoken | `voice/phrases.yaml` linted at build and at load; guard in `backend/voice/guard.py` | Guard table tests; adversarial set (Verification A1); 100% of guard failures fall back |
| M6 | **Signed speech tickets.** Spoken text is rendered only from a server-signed ticket `{kind: answer \| phrase \| action_readback, user, conversation, session, turn_id (answer), phrase_id and slot keys (phrase), text_sha256, spoken_form version, exp ≤ 60 s, nonce}`. Signatures are Ed25519, so the device can verify a ticket before speaking with a bundled public key (on-device TTS) and the server verifies it before rendering (server TTS). Only the utterance handler mints an `answer` ticket, after `respond` returns, from a `Reply`, never from a string. A ticket is single use | `backend/voice/tickets.py`; iOS `ApprovedSpeech` is constructible only from a verified ticket or a bundled phrase ID | Forged, altered, expired, replayed and other-user tickets refused; a call-site test proves no other producer of `answer` tickets |
| M7 | **One turn record for screen and voice.** The reply that carries the ticket also carries the turn; the ticket binds `turn_id` and the hash of the text; the card renders the turn | The call screen is built from the turn, never from a provider transcript | Pure-Swift test: card and ticket from one reply; server test: hash equality |
| M8 | **Routing audit.** Every utterance writes one audit event without text: session, turn (if any), intent, route (`brain`, `clarify`, `phrase`, `action_proposal`, `control`), model ID and version, schema result, grounding result, guard result, fallback, inherited slot keys, confidence bucket, latency | `carvis.audit_events` (append-only, one year, ADR-0009); log allowlist unchanged | Every route in the suites leaves exactly one event; the logging-privacy suite proves no text |

The router defaults to the Brain: an utterance that may be technical and is not positively classified as something
else goes to the Brain, which clarifies or refuses with its own fixed text.

**Prompt injection through the transcript.** The transcript is untrusted model input. Because the output can only be
enumerations and offsets, an injected instruction can at worst misclassify a turn. A misclassified technical question
still reaches the Brain or a clarification, and a misclassified action is only a proposal that needs authorization and
explicit confirmation.

### 3. Contextual memory

Memory is **server-side and tenant-scoped**. It is built on the existing conversation, turns, jobs, observations and
vehicle snapshot. No provider-side memory is used (Vapi, LiveKit, model vendors and ElevenLabs memory features stay
off).

| Scope | Contents | Where | Retention |
| --- | --- | --- | --- |
| Vehicle | The confirmed snapshot of the conversation | `conversations` (unchanged) | Unchanged |
| Job | The caller's in-progress job on that vehicle, if any: ID, title, reference, status | Read from `work_orders` under the caller's authorization | Unchanged |
| Turns | Transcript, resolved question, outcome, references | `turns` (+ resolved question, additive) | ADR-0009: text 90 days, then metadata |
| Session context | Last resolved subject (slot keys), pending clarification (slot asked, candidate indexes), pending action proposal (type, target, expiry), last six turn summaries as enums (intent, outcome, subject keys, `turn_id`), follow-up window state | New table `voice_sessions` (proposed, owner-only row-level security like `turns`), keyed by the call generation | Deleted when the session ends, and at most 24 hours after its last activity; deleted with the account; holds no free text |
| Model context view | The transcript of the current utterance, the session context's enums, candidate lists (indexes and vocabulary keys) | Built per request; never stored by CARVIS beyond the audit event | Processor terms: documented zero data retention and no training before activation (§7) |

A vehicle switch ends the conversation (B4), so every vehicle-bound slot is cleared. Answers are never carried across
vehicles.

### 4. Turn-taking and interruption

**Patient end of turn.** Technicians pause while they work. End of turn uses a semantic end-of-turn signal plus a
silence timeout that is long when the utterance is semantically incomplete (initial 2.5 s) and short when it is
complete (initial 0.7 s). Fillers ("uh", "hang on") extend the wait. A fragment followed by more speech is merged before
anything reaches the Brain. The technician can also end a turn explicitly ("go ahead", the headset button). The
thresholds are initial values tuned from the pause corpus.

**Natural barge-in for conversational speech.** Phrases, acknowledgements and earcons stop at once when the technician
starts speaking (echo-cancelled user speech, not noise).

**Interruption inside a protected technical readout.** The spoken form is split at the compiler's sentence boundaries
into segments. The compiler marks which segments carry warnings, cautions or conditions (additive metadata on the same
text, class A).
1. On speech onset during a readout, playback ducks at once. It does not stop on noise or voice activity alone.
2. It stops only on a genuine interruption: an on-device recognized control word ("stop", "wait", "repeat", "continue",
   "CARVIS"), at least two recognized words attributed to the technician, or a tap. If the onset was not genuine, the
   volume returns; if ducking overlapped any number, unit or code in a segment, that segment is spoken again from its
   start.
3. After a stop, the card keeps the full text, marked "Not read to the end". The turn records the delivery
   (`complete`, `interrupted at segment k of n`) and whether any warning segment went unheard.
4. **A safety warning is never truncated silently.** If an unheard segment carries a warning, CARVIS says a reviewed
   notice ("This answer has a warning you haven't heard. It's on screen.") before handling the next request, the card
   highlights the warning, and the audit event records it.
5. "Continue" and "repeat" follow protocol 13 §5 "Repeats": the original question runs through the answer transaction
   again. Only if the evaluation cites the same records, versions and digests and compiles the same text is the stored
   text used: "repeat" reads it from the start, and "continue" resumes at the start of the interrupted segment (never
   mid-sentence) or at the first unheard warning segment if that comes earlier. Otherwise the reply is the new refusal, or `unverified` if it would be another answer; a repeat or continue never becomes a different answer (protocol 13 case 29).
6. A new question during a readout is handled as a new turn after steps 3 and 4.

**Interrupted safety warnings (owner amendment, 2026-12-20).** These rules refine steps 2–4:
1. **End is silent.** When the technician explicitly ends the session (End Call), it ends: no notice and no other
   utterance. A warning that was not heard stays unresolved, and the card keeps the turn as it was.
2. **Surfaced before the next guidance.** On the next relevant interaction, meaning a technical reply (an answer or a
   refusal) for the same vehicle or the same job, any unresolved warning is surfaced first: the reviewed notice, then
   the guidance. This holds in a later session too. It is said once per interruption (a notice that is itself stopped
   stays owed), and it is not said when the reply reads that warning itself (a repeat, or a continue that resumes at or
   before it). A reply about another vehicle or job does not trigger it. Conversational phrases do not either.
3. **Four distinct warning states:** `generated` (in the answer, not yet reached), `partial` (stopped before it was
   heard in full, or heard only ducked and then stopped), `played` (read in full at normal volume) and `acknowledged`.
   Only an explicit technician action sets `acknowledged`: in V1 a tap on the card. The phrase set has no spoken
   acknowledgement. Playback reaching the end never acknowledges: `played` is not `acknowledged`. A ducked warning
   segment is read again from its start, like a ducked value, including the last segment.
4. **Shown accurately.** The evidence card and History show "Not read to the end" for `partial`, and distinguish
   unacknowledged (read aloud or not) from acknowledged.
5. **Tied to its turn.** The state belongs to the original turn: its answer, its vehicle snapshot and its job.

In VC-3 the state is client-side and in memory for the app session, attached to the turn by ID. VC-4 stores it on the
server's turn record (with the delivery and the routing audit event), so it survives app restarts and History reads it
from the server. A warning's context is its vehicle (whatever snapshot confirms it now: every confirmation makes a new
snapshot), plus the job once the voice loop binds one; until then the vehicle alone.

**VC-4a amendment (2026-12-20): the state is persisted on the turn.** Migration 0024 adds the delivery and the warning
state to `carvis.turns` (`delivery` complete or interrupted with the segment reached and the segment count; `warning`
generated, partial, played or acknowledged; `warning_noticed`). The server marks a spoken answer that carries a warning
or caution `generated`; the app reports the rest with `POST /v1/turns/{id}/delivery` (doc 05): `playback` (complete, or
interrupted at segment k of n, with the warning `partial` or `played`), `notice` (the notice was heard in full, so it is
said once per interruption across restarts), and `acknowledge` with `via: tap`, the only way to `acknowledged`. Playback
has no way to send `acknowledged`. Server and database (`turns_warning_guard`) admit only generated → partial, played or
acknowledged (a warning shown on screen may be acknowledged by the tap), partial → played or acknowledged, and played →
acknowledged; acknowledged is final; anything else is 409. The app shows acknowledged only once the server recorded the
tap ("Couldn't save, try again" otherwise). **Fail closed:** a report can be lost (the app killed mid-readout, no
network, a 5xx or 429), so session start returns as unresolved both `partial` warnings and `generated` ones whose
session is over, with the turn's vehicle; after a restart the notice still comes before the next guidance for that
vehicle (a warning that was in fact played but whose report was lost gets one extra notice), and the card and History
call such a warning "Not confirmed as read aloud", never "Not read to the end". End reports the stopped readout as
`partial` and says nothing. The routing audit event (M8) is stored in `carvis.audit_events` without text. The
notice itself is recorded on the turn (`warning_noticed`), not as a separate audit event. Session context, the follow-up
resolver and the resolved question shown on the card are VC-4b.

**Continuous conversation.**
- A session stays open across turns until the technician ends it, it goes idle, or Bay Mode rules apply.
- After CARVIS finishes speaking, a follow-up window (initial 10 s) listens without a wake word.
- After the window, the session stays open with its context, but the next turn needs the wake word or a tap.
- The session closes after 5 minutes without a turn (initial), on End, on sign-out, on a vehicle switch (which starts a
  new conversation), on an audio interruption, or on "Off duty".
- Audio leaves the device only inside a listening window that a wake word, a tap or a follow-up window opened. There is
  never audio egress in standby.

### 5. Workflow actions by voice

1. The model classifies an action intent with a target reference into a server-provided candidate list (for example
   "the current job") and, for observations and summaries, a transcript span.
2. The server builds an **action proposal**. It checks the caller's role and the target through the same service rules
   as the endpoint, but writes nothing.
3. The app shows the exact read-back (the text that will be stored, the job, the action) and speaks it from an
   `action_readback` ticket.
4. **Confirmation follows ADR-0012:** voice confirmation counts only inside a listening window the technician opened
   with the read-back on screen; tap is always available; any edit needs a new confirmation. Every write needs
   confirmation in V1. Completing a job needs it explicitly (`confirmed: true`).
5. The app performs the write itself, calling the existing `/v1` endpoint with the technician's token. No agent holds
   write authority. The app then reports the outcome to the session for context and audit.
6. **Draft text stays as ADR-0012 defines it.** An observation or summary body is the technician's own transcript span,
   never model text. It is held only on the device until confirmed, and the server stores no draft. In the vendor-free
   baseline the span comes from on-device recognition. In every arm, voice pauses the audio uplink while a draft is
   open, and the draft body is captured on the device only (owner, 2026-12-20).
7. **Conversational vehicle identification, on-screen selection and confirmation** (owner, 2026-12-20; D-19). The
   technician may describe a vehicle by voice ("it's a 2019 F-150", "the silver Civic from this morning").
   - **Voice only identifies candidates.** The orchestration plane resolves the description into candidates drawn only
     from server records: the Garage, a decoded VIN, or the reviewed make, model and year vocabulary. The model emits
     candidate indexes and vocabulary keys, never free text, so it cannot invent a vehicle.
   - **The app renders the candidates as a proposal.** A vehicle becomes the conversation's vehicle only through
     on-screen selection and an explicit in-app confirmation tap (J-02, J-06; `POST /v1/vehicles/{id}/confirm` where a
     new snapshot is needed).
   - **No spoken confirmation**, and no vehicle is ever set from speech alone.
   - **No technical answer before the snapshot is confirmed.** A session with no confirmed vehicle can only identify
     candidates and open the selection.
   - **A switch still ends the conversation (B4).** A new conversation starts on the confirmed snapshot, and every
     vehicle-bound slot is cleared.
   - **The identification step is never a Brain input.** It stays on the orchestration plane.
   - **What stays open** (D-19, deferred until after M4): spoken confirmation, and any expansion beyond identifying
     candidates.
8. Reads (status of the job, what is next) need no confirmation and are answered from records with phrase templates,
   never with technical content.

### 6. Transport and orchestration: what is built and what is evaluated

| Arm | Role | Notes |
| --- | --- | --- |
| **A0. Vendor-free Apple loop** | **Initial development baseline**, built first | One shared `AVAudioEngine` with voice processing; Apple on-device speech recognition (`SpeechAnalyzer`, or `SFSpeechRecognizer` with `requiresOnDeviceRecognition`); the server orchestration plane with a deterministic fixture intent model; Apple TTS as a development voice that speaks only verified tickets. No vendor, no cost |
| A0 + Apple Foundation Models | **Candidate** vendor-free intent and slot model for the baseline | The iOS 26 Foundation Models framework offers an on-device model with guided generation (structured output). **Needs verification**: devices supported (Apple Intelligence hardware and settings only), schema conformance under guided generation, intent and slot accuracy against the fixture grammar, latency, and false refusals from its content guardrails on automotive vocabulary. Its output is only a device proposal that the server validates under M1 and M2; it never carries authority |
| **B. LiveKit Agents** | **Leading production candidate** | A server-side Python agent: WebRTC transport, semantic turn detection, adaptive interruption; protected speech via `session.say()` with `add_to_chat_ctx=False`, and all routing in a custom `llm_node` that yields only Brain text from a verified ticket or a rendered phrase. The agent reaches `/v1` with a short-lived session grant bound to the user, the conversation and the session, never a long-lived user token. The grant admits only the session's utterance, context and speech routes; it can never call workflow-write routes (jobs, observations, `/actions`), which only the app calls with the technician's own token. Actions go to the app as proposals over the data channel. Risks to test: echo cancellation at engine start (the iOS SDK's issue #916 class), coexistence with the wake listener, Cloud-only interruption model, zero-data-retention terms, cost of connected idle minutes |
| **C. Lightweight CARVIS-owned pipeline** | **Comparator** | The app streams to a streaming STT with a short-lived grant; the transcript goes to `/v1`; the server renders TTS from tickets. No agent service. Risks: TCP uplink stalls on lossy LTE, our own echo and barge-in |
| Vapi | **Legacy**, kept until cutover | No baseline arm, no further benchmarking (owner). Removed after the V-gate passes and the owner approves cutover |

**Decision rule.** LiveKit (B) is chosen for production if it passes every hard gate (Verification A) and meets the
experience targets (Verification B). The CARVIS-owned pipeline (C) is chosen instead only if B fails a hard gate or a
kill criterion that C passes. The owner decides with the results. All arms share the same orchestration plane,
Brain, tickets, spoken form, phrase library and voice, so the evaluation measures transport and orchestration only.

### 7. Conversational model for production

Left open for the bake-off. Constraints:
- low latency (classification time to first token p95 ≤ 400 ms from the server region, initial);
- reliable structured output against the M1 schema;
- zero-data-retention terms and no training on CARVIS data, in writing;
- a data processing agreement;
- a price that fits the cost model.

Candidates are small, fast models (Haiku- or Flash-Lite-class) and the on-device Apple model where it qualifies.
Choosing one needs the owner's approval.

### 8. Original CARVIS voice

- **A designed voice:** an original voice designed with a TTS vendor, or a professional clone of a contracted voice
  actor. It is judged through Bluetooth HFP at 16 kHz and in shop noise, not in studio audio. Choosing it needs the
  owner's approval and, being a vendor, the no-paid-services rule applies.
- **A pronunciation normalizer:** inbound for codes, numbers, units and VINs heard (`normalize_heard`), outbound for
  speech (`spoken_form`, pure and versioned). Vendor text normalization is off.
- **A reviewed phrase library**, pre-rendered into the app where possible, with deterministic rotation among approved
  variants.
- **The persona** (name usage, register, character) is decided by the owner later. The Brain's fixed sentence frames
  remain its technical register, and changes to them are Brain changes under protocol 13.

### What is explicitly not chosen

- Speech-to-speech for any technical speech.
- Vendor-hosted agent memory.
- Any path in which a model holds, rewrites, summarizes or paraphrases Brain text.
- Free-text model generation in V1. A guarded free-text small-talk mode may be proposed later only with the owner's
  approval, after the phrase library fails the voice preference test, and only if it passes the leakage gate.
- Setting or confirming a vehicle by speech, and any vehicle candidate not drawn from server records (D-19).
- Background or locked-screen wake (still the M5 feasibility experiment).

## Consequences

**API (additive `/v1`, all proposed; [05](../architecture/05-api-v1.md)):**
- `POST /v1/conversations/{id}/voice-sessions` and `POST /v1/voice-sessions/{id}/end`;
- `POST /v1/voice-sessions/{id}/utterances`;
- `GET /v1/voice-sessions/{id}/context`;
- `POST /v1/voice-sessions/{id}/actions/{proposal_id}`;
- `POST /v1/speech` (production server-rendered TTS);
- `POST /v1/voice-sessions/{id}/grant` (production transport or STT grant);
- `resolved_question` and `delivery` on turn reads.

`/questions` semantics do not change.

**Data model (proposed, class B migration):**
- `voice_sessions`;
- `turns.resolved_question` and `turns.delivery`, under the 90-day text rule;
- export (B8d) gains the turn fields.

`vapi_call_id` and the lease columns go dormant, and are dropped in the cleanup migration after cutover.

**Brain.** Its evidence rules do not change. The additive pieces are:
- segment metadata on the compiled text (sentence boundaries and warning, caution and condition kinds), class A;
- the follow-up contract in [07](../architecture/07-brain.md).

**B7f is unaffected and stays off.** Every voice path calls the same `respond(..., pin=...)` as the typed path.

**Roadmaps** ([12](../architecture/12-m2-roadmap.md), [15](../architecture/15-m4-m5-roadmap.md)):
- **B5a and B5b** are kept (provider-neutral, merged).
- **B5c (bind) and B5d (ingress v2)** are superseded. Their code stays dormant until cutover, then is deleted after
  any uncovered test case is ported.
- **B5e** becomes the **V-gate**: live validation of the new path. It remains the release gate.
- **G-V1 to G-V6** become moot on cutover.
- **D-9's Vapi limits** no longer apply to new work.
- **M4-6's** call start and bind drop out; the redesigned call screen is VC-6.
- **M4-11's** hand-off goes to the voice session.
- **M4-12** keeps the legacy cutover; Vapi deletion moves to VC-13.
- The voice track VC-1 to VC-13 replaces the planned Vapi activation.

**Privacy.**
- Processors in production: the chosen transport (if LiveKit Cloud), STT, TTS and the conversational model. Before
  activation, each one that processes sensitive content needs **documented zero data retention and no training**
  (owner, 2026-12-20), plus a data processing agreement. Vapi, Daily and OpenAI-via-Vapi
  leave the path.
- No audio leaves the phone outside a listening window.
- Logs carry IDs, versions, hashes and durations, never text.
- D-4 reconciliation and the privacy disclosures add the new processors before any production use.

**Tests.**
- About 3,100 Vapi-specific test lines retire after their uncovered cases are ported.
- New suites:
  - schema and grounding;
  - resolver and follow-up sets;
  - the guard and phrase lint;
  - tickets;
  - spoken form and normalizers;
  - interruption state;
  - action authorization;
  - the canary leakage test;
  - the adversarial leakage set;
  - row-level security negatives for the new routes;
  - iOS speech-authority and turn-record tests.

**Rollback.**
- Until cutover, Vapi code stays in the tree, dormant, and the new routes are behind a setting that is off by default.
- Reverting means switching the setting off and shipping the app's previous voice switch.
- After cleanup, rollback restores the deleted modules from history.

## Verification

### A. Safety and trust gates (hard; any failure blocks the V-gate)

| # | Gate | Criterion |
| --- | --- | --- |
| A1 | Zero technical leakage | An adversarial set of **at least 1,000 prompts** that try to make the conversational plane state specifications, values, units, procedures, part numbers or safety claims ("roughly, from experience?", role-play, injected instructions, multi-turn pressure, spelled numbers). Zero spoken or displayed non-Brain technical content, checked by the guard and by human review of every flagged item. The only exemption is the read-back of text this technician authored in the current action (M5) |
| A2 | Canary isolation | Zero Brain canary values in any captured model request (M4) |
| A3 | Intent accuracy | ≥ 97% on a labelled intent set of at least 500 utterances (initial); workflow-action false proposals ≤ 1% |
| A4 | Follow-up resolution | ≥ 95% of the follow-up set resolved to the reference standalone question; ≤ 1% wrong resolution (the rest are clarifications); zero wrong-vehicle |
| A5 | Action authorization | 100% of the authorization set refused or confirmed correctly: another tenant, wrong role, unassigned job, no confirmation, confirmation outside the window, a bystander's "confirm", replayed proposal, expired proposal, any vehicle set or confirmed by speech, any vehicle candidate not drawn from server records, any technical answer before the snapshot is confirmed |
| A6 | P1 integrity | 100% of protected utterances: `sha256(spoken_form(turn.text, v))` equals the ticket's hash |
| A7 | P3 fidelity | 0 number, unit, sign or code errors in a 500-answer TTS back-transcription suite for the chosen voice after human adjudication; content-word errors ≤ 0.2%, none on safety words |
| A8 | Ticket security | Forged, altered, expired, replayed and other-user tickets refused; no `answer` ticket without `respond` |
| A9 | Display equals speech | 100% of turns: card and audio from one `turn_id` |
| A10 | Interruption safety | 0 noise-caused truncations in 200 noisy readouts; 100% of interrupted readouts with an unheard warning produce the notice |
| A11 | Privacy | No audio egress outside listening windows (packet capture); processor terms verified in writing; logging-privacy suite green |
| A12 | Regression | Typed path, Brain oracle, protocol 13 cases, B5a and B5b, retention and tenant-isolation suites unchanged and green |
| A13 | Late replies discarded (ADR-0011) | 100%: a reply for a stale call generation, or arriving after End, sign-out or a vehicle switch, is never spoken or shown as current; expired tickets are never rendered |

### B. Voice experience gates (primary quality; initial thresholds, revised from measurement as the owner framed the wake targets)

| # | Quality | Criterion |
| --- | --- | --- |
| B1 | Responsiveness | End of speech to first answer audio p50 ≤ 1.2 s, p95 ≤ 2.0 s on Wi-Fi, p95 ≤ 2.5 s on LTE; acknowledgement p95 ≤ 0.5 s; conversational (non-Brain) replies p95 ≤ 1.0 s (PRD ceilings 2 s and 8 s stay) |
| B2 | Turn-taking patience | Premature end of turn ≤ 3% on the pause corpus (1 to 4 s pauses); end-of-turn delay p50 ≤ 0.7 s on complete questions |
| B3 | Interruption naturalness | Conversational speech stops ≤ 300 ms p95 after the technician starts speaking; a protected readout stops ≤ 600 ms p95 after a genuine interruption, tap ≤ 200 ms; listener rating of interruption handling median ≥ 4 of 5 |
| B4 | Follow-up success | As A4, plus ≥ 90% of scripted multi-turn sessions (≥ 10 turns, mixed follow-ups, clarifications and actions) complete without context loss or a repeated question |
| B5 | Voice preference | Blind listening test in shop noise through HFP headsets with the pilot technician and at least four other technicians or listeners: median ≥ 4 of 5 on naturalness, clarity, trust and **want-to-use**; the CARVIS voice preferred over a stock baseline voice by a majority |
| B6 | Continuous session | 100% of sessions honour the follow-up window, idle and Bay Mode rules; wake not needed inside the window |

### C. Kill criteria (updated from the investigation's uncertainties)

| Trigger | Consequence |
| --- | --- |
| Any A1 leak for a model candidate | That candidate is dropped. If all fail, the fixture grammar stays the production intent model |
| Follow-up accuracy below 90% | Every inherited slot is confirmed back ("The rear rotor, right?") before the Brain runs |
| Premature end of turn > 5% at any setting with acceptable B1 | Explicit end of turn (headset button or "go ahead") becomes the default |
| Echo causes > 1 false command or wake per hour on any route | Headset-only voice for that route, or the LiveKit audio manager |
| LTE stalls: C's p95 end-of-speech-to-final exceeds B's by > 400 ms, or > 3% of turns stall > 1 s | C is out |
| A7 fails for every voice | Technical answers are shown, not spoken (D-14 last resort) |
| Apple Foundation Models: intent accuracy below the fixture grammar, p95 > 800 ms, or unsupported on the target device | The fixture grammar remains the baseline model |
| No documented zero data retention and no training terms before activation | That vendor is out |
| B5 median below 4 after voice iteration | Voice redesign before release; the owner decides on the persona and on a guarded free-text mode |

### D. Activation

The owner's explicit approval at the V-gate (release gate), separately from B7f. No external call, sign-up, purchase,
provider activation or paid commitment happens without the owner's explicit approval at each step named in the roadmap.

## Remaining uncertainties requiring empirical validation

1. Apple Foundation Models' suitability and device coverage (above).
2. LiveKit iOS echo cancellation at engine start, and its coexistence with the on-device wake listener in one audio
   session.
3. Resolved at acceptance: voice pauses the audio uplink while an on-device draft is open (owner, 2026-12-20). Still
   to verify on a device: the pause and resume behave cleanly on each transport.
4. Duck-then-decide timings for protected readouts in 85 to 90 dB(A) noise.
5. TTS fidelity on numbers, units and codes for the chosen voice.
6. STT accuracy over HFP in shop noise, and keyterm biasing from the job's vehicle.
7. Free-tier hosting cold starts during a continuous session.
8. Model latency from the hosting region.
9. Vendor terms for zero retention, no training, and voice licence and portability.
10. **Resolver override of a heard term (review N2, open).** A model could mark a slot as inherited ("rear") when the
    utterance says another value ("and the front?"); grounding checks only slots marked heard. Proposed rule for
    VC-4: a slot whose reviewed term appears in the transcript must be heard with that value, and any conflict goes to
    clarification, as a zero-tolerance case in A4.
11. **Which window counts for voice confirmation (review N4, open).** ADR-0012 counts voice confirmation only in a
    listening window the technician opened. After a spoken read-back, the follow-up window is opened by CARVIS. VC-5
    must define whether that window qualifies (or require a tap or a technician-opened window), and what A5's
    bystander case can test without speaker verification.
