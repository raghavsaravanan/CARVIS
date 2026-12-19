# 15 — M4 and M5 roadmap: approved design reconciled with the repository

**Status:** current plan, 2026-12-19. It reconciles the approved Figma design with `main` at `769c41d`.
Product scope lives in the [V1 contract](../product/v1-product-experience-contract.md) (revision 1.9), which
records the owner's direction of 2026-12-19. This file holds the engineering sequence and the acceptance
criteria for each package. The M2/M3 sequence and the owner decisions are in [12](12-m2-roadmap.md).

## Owner direction (2026-12-19, verbatim extract)

> The CARVIS product experience and design direction are approved. […] Prioritize the following:
> Native, role-aware mobile experience. Hands-free wake-word activation feasibility. Complete
> vehicle-to-job-to-completion workflow. Interconnected mechanic and manager experiences. Real authorized
> integrations wherever available; isolated synthetic simulations otherwise. Faithful implementation of the
> Figma visual identity, motion and interaction behavior.

Design file: Figma `U6DVzW9wAU8Y6sHP8cYQTW`. Its pages: 01 M4 iPhone (P01–P14, E01–E08, X01–X08), 02 interactive
walkthrough (24 frames), 03 design system, 04 connected-shop concepts, 05 mechanic journey (T00–T13), 06 manager
mobile (M01–M12), 07 manager web (W01–W06), and 08 interaction, motion and sound (V1–V8 dial states, HCI
specification). The file's own handoff says the connected-shop flows were post-V1 under contract revision 1.7 and
need the owner's scope reconciliation. The direction above is that reconciliation, and revision 1.8 records it.

## Owner decisions (2026-12-19, second, verbatim)

> Accept ADR-0012's architectural direction and proceed with M4-8 through M4-10. Ensure the implementation supports
> our approved voice-first journey, including technician-initiated job drafts, voice-confirmed observations and job
> completion summaries, and an isolated demonstration of shop onboarding and invitations. Approve observation-text
> removal when its author's account is purged. Update the existing web UI restriction to permit the approved manager
> dashboard in M4-13, using the same backend and authorization model as the mobile app. Preserve all evidence
> verification, tenant isolation, privacy and synthetic-data boundaries. Do not claim external synchronization that
> has not occurred. Continue autonomously, favoring the simplest correct implementation and the complete end-to-end
> product experience.

What follows from this:
- **ADR-0012** is accepted, with these decisions written into its Decision section.
- **`AGENTS.md`** now permits the M4-13 manager dashboard and nothing else on the web.
- **M4-8 to M4-10** proceed in the serialized order below.

## What this changes, and what it keeps

**Moves into V1 (Stage S first):**
- shop jobs (repair orders) from vehicle to completion;
- technician observations and their review by a manager;
- shop invitations;
- a role-aware manager view on iPhone;
- foreground hands-free activation (Bay Mode), conditional on device validation.

**Keeps, unchanged:**
- every evidence, safety, privacy and tenant guarantee in `AGENTS.md`, ADR-0011 and protocol 13;
- the protected boundaries (`/vapi-tool`, the Vapi transport, `VoiceSessionController`/`ConversationMachine`);
- the release gates (B7f activation, real evidence, live voice);
- the no-paid-services rule until development is done.

**Stays out of V1:**
- live shop-system synchronization (Tekmetric or similar) without a written authorization;
- manager voice questions about shop data (M12): a new answer domain over shop records, which needs its own design
  and the live-voice gate;
- background or locked-screen wake, until the M5 feasibility experiment passes;
- automatic repair authorization;
- the Meta glasses (still "Coming soon").

## Reconciliation

Legend: **Exists** is on `main` and tested. **Extend** builds on something that exists. **Missing** must be built.
**External** needs an account, a device, a live provider or the owner.

| Area (Figma) | Exists | Extend | Missing | External |
| --- | --- | --- | --- | --- |
| Visual identity, tokens, typography (03, handoff) | iOS `Design/` with an older blue-accent theme | Replace `Theme` with the **CARVIS / Website light** tokens | Archivo, Inter and IBM Plex Mono font assets (SIL OFL); the wordmark and radial-dial artwork as vector assets | None |
| Navigation (19:848) | One dashboard with pushed routes | None | Four-tab shell (Workspace, Garage, Call, History; Profile through the Workspace avatar), with manager tabs (Workspace, Jobs, Call, Team) and a role switch (M11) | None |
| Sign-in, workspace (P01–P03, E01, X01) | `/v1/me`, `/v1/workspaces`, JWT verification, Supabase Auth (ADR-0002) | `PATCH /v1/me` for minimal preferences | The iOS Supabase client (email sign-in), Keychain token store, workspace picker | **Sign in with Apple** needs the paid Apple Developer Program (owner action) |
| Coverage disclosure (P02b, E03) | Coverage manifest CLI and report (#72) | Expose it | `GET /v1/coverage` | None |
| Garage, VIN, confirmation (P04–P06) | `/v1/vehicles`, decode (NHTSA vPIC, real), confirm, restore | None | The iOS screens and client | vPIC is live public data; no key |
| Voice call (P07, V1–V8, T13) | Vapi transport, `VoiceSessionController`, `ConversationMachine`, `/v1/conversations`, calls, bind, end | Map the machine's states to the eight dial states | Dial view and motion; the cue and haptic vocabulary; `/v1` call start and bind in the app | **B5e live Vapi validation** (owner approval); physical-device audio |
| Answer, refusal, source (P08, P09, X03) | Turn outcomes, refusal reasons, `simulated` label, `allow_excerpt` | Citation provenance: document, page, revision and conditions on `GET /v1/turns/{id}` (B7f fields) | Evidence card and source detail screens | Real evidence gate (owner) |
| Typed question (Stage S and fallback) | Answer transaction behind `/vapi-tool` | Reuse it | `POST /v1/conversations/{id}/questions`, a text entry into the same transaction, so Stage S works end to end without live Vapi | None |
| History, feedback (P10, P11, P13, E06, E07, X04) | `/v1/conversations`, turns, feedback with comment | None | iOS screens | None |
| Account (P12, X05–X08) | Export, deletion, restore, owner promotion | None | iOS screens | None |
| Jobs: start, activity, complete (T01, T04–T07, T10, T11; M03–M05; W01–W03) | Vehicles and immutable snapshots | Jobs reference a vehicle and its confirmed snapshot | `work_orders` and `work_order_events` tables and the jobs API (ADR-0012) | None |
| Service history (T05) | Snapshots per vehicle | Read completed jobs of the same vehicle | Part of the jobs API | Shop-system history needs a provider authorization |
| Observations and review (T08, T09, M06, M07) | None | None | `observations` and their acknowledgment (ADR-0012) | Push notification needs APNs (paid Apple account); until then the manager sees it on refresh |
| Invitations, team (T00, M08, M09, W04) | Members list and owner promotion (B8c) | None | Expiring, single-use, revocable invitations, accepted only by an authenticated user (ADR-0012) | Universal links need the paid Apple account; a custom URL scheme works before that |
| Create shop (M01) | Shops are operator-provisioned (D-07) | None | `POST /v1/workspaces` (ADR-0012), limited per user | None |
| Integrations status (M02, M10, W05) | NHTSA vPIC adapter; MOTOR PoC adapter (not run) | None | A read-only `GET /v1/workspaces/{id}/integrations` with fixed statuses: vPIC available; Tekmetric not connected (simulated in a synthetic shop); MOTOR license required; Brain synthetic (Stage S) | Tekmetric API approval; MOTOR licence; sandbox terms (owner) |
| Shop-system update on completion (T10, T11) | None | None | The completion screen says "simulated" in a synthetic shop (from the workspace marker) and "no shop system connected" elsewhere; never a claimed write | A real write needs a provider authorization |
| Bay Mode and wake word (T02, T03, T12, V1, V2, V7) | `VoiceListener` (on-device Apple Speech, glasses mic only), `CarvisWakeListener` (Meta DAT), `WakePhraseMatcher` | Allow the phone or headset microphone, foreground only, on-device only | Bay Mode state machine with the hand-off to the call; feasibility harness | **Physical-device validation** (owner approval): noise, false wakes, battery, route changes |
| Manager mobile (M01–M11) | Roles `owner`, `admin`, `member` | Role-aware navigation from `/v1/workspaces` roles | Manager screens over the jobs API | None |
| Manager voice (M12) | None | None | Out of V1 (see above) | Live voice gate |
| Manager web (W01–W06) | None | None | A web surface. **Permitted by the owner on 2026-12-19** (`AGENTS.md` updated): the manager dashboard only, on the same `/v1` API, authentication and authorization as the app; the last M4 package | Hosting (free tier only) |
| Legacy cutover (D-3, B9) | Legacy routes contained | None | Remove the app's legacy calls; close the legacy routes | None |

## Design deviations required by the contracts

The exact contract wins over Figma.
- **"George has been notified" (T09)** becomes "Sent to George for review" until push notifications exist.
- **Repair-order fields on the call screen (16:819, T13)** show only data the app holds for the caller's job. Customer
  concern text is shown only in a synthetic shop.
- **The example value "100 N·m" (16:688)** is never used as app data or test data for a real vehicle.
- **"Simulated data · Not for repair"** appears on every synthetic answer, refusal, job record and sync status.
- **Settings without backend behavior** are not shown as working controls.

## Hands-free wake word: feasibility

**What iOS allows.** A third-party app cannot use "Hey Siri". It cannot start microphone capture from the background.
With the `audio` background mode it can keep a capture it started in the foreground. The microphone indicator stays
visible, and any interruption (a phone call, Siri, a route change) ends the capture until the app is opened again. App
Review accepts background audio only for a feature the user can see and understands.

**Plan.** Foreground Bay Mode is the V1 candidate:
- the app stays open with the screen awake;
- opt-in per shift;
- on-device recognition only (`requiresOnDeviceRecognition`, failing closed where it is unsupported);
- audio frames ephemeral: no transcript, no storage, no upload before the wake phrase;
- local capture released before the authenticated call starts.

**Microphone routes.** The phone microphone or a Bluetooth headset (HFP). HFP is narrowband, which lowers accuracy;
the experiment measures this.

**Recognizer.** Apple Speech (already used by `VoiceListener`) is the first engine. A dedicated keyword-spotting model
(openWakeWord-class, Core ML) is the fallback if battery or false wakes fail the targets. It is a new dependency and
would need an ADR. Commercial engines need a paid licence, which is excluded for now.

**Background and locked-screen wake** is the target experience (owner, 2026-12-19). Foreground Bay Mode is the first
implementation, not the final design.

The voice architecture is not finalized until a physical-device investigation answers:
- whether a capture started in the foreground survives backgrounding and screen lock with the `audio` background
  mode;
- how interruptions and route changes end the capture, and how the app recovers when reopened;
- the battery and thermal cost;
- the App Review position.

The investigation is part of the M4-11 run sheet. Its runs need the owner's device and approval. Adding the `audio`
background mode is a separate, reviewed change. V1 makes no background or lock-screen promise until the
investigation passes.

**Targets, measured on a device in shop noise.** The owner adopted these on 2026-12-19 as initial acceptance
thresholds, to be revised from measurements, not as permanent limits:
- false wakes: at most 1 per hour;
- missed wakes: at most 10 %;
- wake to listening: at most 1.5 s;
- battery: at most 8 % per hour in standby;
- no capture after "Off duty", sign-out, permission loss or an interruption.

**Measured with particular attention** (owner, 2026-12-19):
- workshop noise: air tools, compressors, radios, other voices;
- Bluetooth headset behaviour: HFP connect and disconnect, switching routes mid-standby, headset buttons;
- response latency;
- battery consumption;
- audio interruptions: phone calls, Siri, other apps, alarms.

Live Vapi testing keeps its separate authorization (B5e).

## M4 packages (serialized pull requests)

Classes as in [development-workflow](../development-workflow.md#risk-classes). **Every iOS package:**
- has pure-Swift tests for its state and contract logic;
- builds on the simulator with full Xcode;
- passes Dynamic Type, VoiceOver and reduced-motion checks on 390 pt plus one smaller and one larger iPhone;
- gives every control a real behavior or a visible unavailable state.

| # | Package | Class | Acceptance criteria |
| --- | --- | --- | --- |
| M4-0 | This reconciliation, contract revision 1.8, ADR-0012 (proposed) | C (ADR: one design review) | Owner direction recorded; each Figma area classified; ADR reviewed once |
| M4-1 | iOS foundations: tokens, fonts, wordmark and dial assets, four-tab role-aware shell, status, empty and error components, signature dial with V1–V8 states, cue and haptic vocabulary | C | Dial state is derived from the voice state only; reduced motion shows a static dial; every cue has a visual equivalent; 54 pt minimum controls |
| M4-2 | Backend: `GET /v1/coverage`, `simulated` on `GET /v1/workspaces`, citation provenance on turn reads | A (provenance), C (rest) | Provenance never says `verified` for unresolved or simulated evidence; coverage lists only reviewed configurations; oracle green. Before real sources are admitted, coverage must apply its one-published and unsettled rules across all of a workspace's scopes, keyed without variants, with a real-workspace test (review, 2026-12-19) |
| M4-2b | Backend: `PATCH /v1/me` (display name), with migration 0020 granting that column to the app role under a self-only policy | B (split from M4-2: no runtime role could write it) | Only the caller's own row; strict body; migration up and down; catalog privileges exact |
| M4-3 | iOS `/v1` client, Supabase email sign-in, Keychain, workspace picker, coverage disclosure | B | Restart keeps the session; sign-out clears protected caches and ends a call; 401 leads to sign-in or deletion status; no secret in the app |
| M4-4 | iOS Garage: list, VIN decode, manual entry, confirm, archive and restore | C | Decode is a proposal only; confirm sends the version seen; every 409 is handled visibly |
| M4-5 | Backend: typed question into the answer transaction (Stage S and fallback) | A | Same gate, oracle and refusals as the voice path; snapshot-bound; rate-limited; no legacy fallback |
| M4-6 | iOS Call and answer: dial, `/v1` conversation, typed question, call start, bind and end behind the B5e switch, evidence card, source details, refusal reasons | A (client display of evidence) | The spoken and displayed answer are the same turn; simulated is always labelled; End Call always reachable; no automatic retry of call start |
| M4-7 | iOS History, feedback, account (export, deletion, restore, owner transfer) | C | Matches the frozen API; `text_available: false` shows neutral copy |
| M4-8 | Backend: work orders (jobs), events, observations, invitations, shop creation (real and demonstration), completion summaries, integrations status (ADR-0012, accepted) | B | RLS and authorization negatives for every role; a technician sees only assigned jobs; a manager sees observations, never transcripts; invitation single-use, expiring, revocable, authenticated; synthetic shops isolated; migration up and down |
| M4-9 | iOS mechanic job journey T00–T13, voice-first: a job draft the technician starts, voice-confirmed observations and completion summary (on-device drafting, exact read-back) | B (audio ownership, privacy) | Start requires a confirmed snapshot; nothing is stored without the technician's confirmation and no audio or transcript leaves the device; pure-state tests for drafting capture (foreground only, never while a call or `VoiceSessionController` holds audio, released before a call, typing fallback where on-device recognition is unsupported, voice confirmation only in its window); physical-device run-sheet items; completion needs explicit confirmation; sync shown as simulated or none, never claimed |
| M4-10 | iOS manager mobile M01–M11 with the role switch, and the isolated onboarding demonstration (create a simulated shop, invite, accept) | C | Navigation follows the server role; no control a role cannot use; a demonstration shop is labelled simulated throughout and its invitations admit only to it |
| M4-11 | Bay Mode and foreground wake word, with the feasibility harness | B (audio ownership, privacy) | Pure-state tests for the off, standby, activating, in-call, waiting and paused states and the hand-off to Vapi; no capture outside standby; device run sheet ready |
| M4-12 | Legacy cutover (D-3, B9): the app uses `/v1` only; legacy routes closed | B | No legacy route reachable outside local; voice preservation tests green |
| M4-13 | Manager web W01–W06 (permitted by the owner on 2026-12-19) | B | Same API and roles as iPhone; no secrets in links; job link opens the app after sign-in |

## M5: deployment and TestFlight validation

**Engineering** (no paid service until the owner allows it):
- staging steps A5 and A6;
- crash and error reporting choice (decision 17);
- privacy disclosures (ADR-0009 text);
- the physical-device run sheets for audio, interruptions, routes and Bay Mode.

**External dependencies** (owner actions):
- the Apple Developer Program (TestFlight, Sign in with Apple, APNs, universal links);
- hosting (Render A7) and backups (R2 A9);
- the Tekmetric API approval and the MOTOR licence, if wanted;
- the real corpus and its qualified reviewer (decision 11).

**Release gates** (two reviewers, one adversarial, live validation, owner's explicit yes):
- B5e live Vapi;
- B7f activation;
- real evidence;
- the background-wake experiment, if it is to ship.
