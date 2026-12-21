# Carvis native iOS app

`ios/Carvis` is the only user-facing Carvis application. The dashboard starts a native iPhone
Vapi conversation without Meta setup. Meta glasses remain an optional wake and camera path.

The **Ask Carvis** screen takes a photo with the glasses camera, sends it to Carvis's
`POST /vision-query` with the question and the explicit vehicle (2022 / subaru / wrx), and
shows and speaks the manual-grounded answer or refusal.

Until the app uses `/v1`, it works only against a local server: the routes it calls answer 404 when
`CARVIS_ENV` is not `local` ([backend configuration](../backend/configuration.md#environment-and-startup-guards)).

The glasses code follows Meta's official CameraAccess sample and the Wearables Device Access
Toolkit (`MWDATCore`, `MWDATCamera`) 1.0.1 interfaces. No SDK calls are invented.

Official sources:

- <https://github.com/facebook/meta-wearables-dat-ios>
- <https://github.com/facebook/meta-wearables-dat-ios/tree/main/samples/CameraAccess>
- <https://wearables.developer.meta.com/docs/develop/>

## Hardware checkpoint (tested 2026-11-07)

| Item | Result |
| --- | --- |
| Xcode / iOS SDK | Xcode 27.0 (27A266a), iOS SDK 27.0 |
| iPhone | iPhone 14 Pro, iOS 27.0.1 |
| Glasses | Ray-Ban Meta Wayfarer Gen 2, Developer Mode on in the Meta AI app |
| Apple signing | **Free (personal) Apple Developer team** — no paid account |
| CameraAccess registration | Succeeded |
| CameraAccess session | Started |
| CameraAccess live preview | **Works**, after the Bluetooth Classic fix below |
| Carvis on device | Builds, installs, launches |
| Carvis registration, preview, capture, `/vision-query` | **Works** |
| Hey Carvis, Vapi conversation, camera during a call | Built; **not yet tested on glasses**. See [the hands-free test](handsfree.md) |

### Two fixes needed with a free Apple team

1. **Remove the Wi-Fi entitlements.** CameraAccess ships with
   `com.apple.developer.networking.HotspotConfiguration` and `...wifi-info`. Personal teams
   can't sign those ("Personal development teams ... do not support the Access Wi-Fi
   Information and Hotspot capabilities"). Meta's BirdSpotter sample captures photos and
   streams without them.
2. **Declare Bluetooth Classic.** Without the entitlements, CameraAccess's preview failed with
   `Device is not connected: <id>`. Meta's guide says camera streaming uses Bluetooth Classic,
   which needs the `external-accessory` background mode and
   `UISupportedExternalAccessoryProtocols = [com.meta.ar.wearable]`. CameraAccess doesn't
   declare them (BirdSpotter does). After adding both, preview streamed.

Carvis's `Carvis-Info.plist` and `Carvis.entitlements` already include both fixes.

Free-team limits: the build expires after 7 days (reinstall from Xcode before judging), and a
phone can hold only 3 free-team apps at once.

## Run it

For the new foreground **Hi Carvis / Hey Carvis** glasses-speech experiment, follow
[the wake-listener hardware test](wake-listener.md). It adds a dedicated diagnostic
screen and emits wake events; it does not integrate Vapi. Physical detection and
camera concurrency are not yet verified. Locked-screen listening is intentionally
paused in this build.

1. Open `ios/Carvis/Carvis.xcodeproj` in Xcode. Swift Package Manager fetches the pinned
   dependencies.
2. Select the Carvis target, choose your team, and keep or change the bundle ID.
3. Start the backend from `backend/` with
   `CARVIS_ENV=local ../.venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000 --reload`.
   `--reload` restarts it whenever backend code changes, so the installed app keeps working
   without a rebuild. Debug builds point `CarvisBaseURL` at the Mac that built them
   (`http://<LocalHostName>.local:8000`, set by the "Use this Mac's backend (Debug)" build
   phase), so there is nothing to edit; the phone must be on the same Wi-Fi as that Mac.
   Release builds use the value in `Carvis-Info.plist`; set it to the HTTPS Render URL once
   deployed. Legacy routes answer only a local server until the app uses `/v1`.
4. For a phone call, add a car and follow [Voice setup](#setup), then tap **Talk to Carvis**.
   For camera questions, connect Meta glasses in the app and use **Snap and ask**.

## Design system and shell (M4-1)

The approved CARVIS design ([roadmap 15](../architecture/15-m4-m5-roadmap.md)) lives in `Design/`:
- `CarvisTokens.swift`: the "CARVIS / Website light" colors, Archivo, Inter and IBM Plex Mono (SIL OFL, in
  `Fonts/` with their licences), and the spacing and control sizes;
- `CarvisDial.swift`: the signature dial, drawn from the Figma artwork's ray geometry (`DialGeometry.swift`);
- `DialState.swift`: the one mapping from the conversation machine to the dial's states, with its motion timings;
- `CarvisCue.swift`: which sound and haptic each change deserves. Only haptics play until Bay Mode (M4-11).

The app opens on a four-tab shell (Workspace, Garage, Call, History; `Views/Shell/`). Workspace still hosts the
dashboard below. Garage and History say they arrive with sign-in. Call drives the existing conversation coordinator
unchanged. In-call mute (M4-6b) goes through `ConversationMachine`: legal only in a connected call, shown on the dial
as Muted, never blocking End call, and cleared when the call ends or fails. Debug builds accept
`-carvisInitialTab call` (or `garage`, `history`) to open on a tab for simulator screenshots.

## CARVIS accounts (M4-3)

When a build sets `CARVIS_SUPABASE_URL` (an `https` project URL) and `CARVIS_SUPABASE_PUBLISHABLE_KEY`, the app uses
CARVIS accounts. For example: `xcodebuild … CARVIS_SUPABASE_URL=https://<project>.supabase.co
CARVIS_SUPABASE_PUBLISHABLE_KEY=<publishable key>`. Without them the local mode above stays, unchanged.
Only the public project URL and the publishable key are in the app; the backend validates every token.

- Sign-in (`Auth/`): an emailed sign-in link through Supabase Auth's REST API, with no SDK. The request carries a
  PKCE challenge; the link returns to `carvis://auth-callback?code=…` and the app exchanges the code with the verifier
  it kept in the Keychain (one use, one hour, cleared on sign-out and on a fresh install), so a link opened by another
  app or device signs no one in. The project must list `carvis://auth-callback` in its allowed redirect URLs. When
  the project's email template includes `{{ .Token }}`, the emailed code works too. Sign-ups stay off
  (`create_user: false`), so an unknown address is told to check it. The session's tokens are kept in the Keychain
  (this device only, after first unlock) and refreshed a minute before they expire, one refresh at a time.
- Sign in with Apple (`Views/Access/AppleSignInButton.swift`) shows only when `CarvisSignInWithApple` is true. It
  needs the paid Apple Developer Program and the issuer's Apple provider, both external dependencies.
- `/v1` (`Backend/V1/`): one client sends the bearer token, `X-Client-Version` and `X-Workspace-Id`, which is never
  authority. A 401 is retried once with a refreshed token, and only for a GET or a request with an
  `Idempotency-Key`. A second 401 signs the user out.
- After sign-in: choose a workspace (Figma P02; "Simulated data only" when the server says so), then read what CARVIS
  covers there (P02b, from `GET /v1/coverage`). The shell's tabs follow the membership role: owner and admin manage,
  member works. Signing out or switching workspace ends any call first.
- Garage (`Garage/`, M4-4; Figma P03–P06): the workspace's vehicles, adding by VIN or manually, editing,
  confirming, archiving and restoring. A VIN decode only fills the form; the technician reviews and saves it, and
  empty values stay unknown. Confirming sends the version on screen and makes that snapshot the active vehicle on
  this device. Any edit or restore needs a new confirmation. Each 409 says what happened, and a version conflict
  reloads the vehicle, so the technician confirms what they now see. An existing VIN offers to open that vehicle.
- Voice over `/v1` (M4-6b), **off by default and unvalidated until release gate B5e**: a Debug build with
  `CARVIS_V1_VOICE=YES` (`xcodebuild … CARVIS_V1_VOICE=YES`; the "Use this Mac's backend (Debug)" phase writes
  `CarvisV1Voice`, read once at launch) sends voice calls through `V1VoiceBackend`. The call goes on the conversation
  typed questions use (the Garage-confirmed snapshot). `POST /v1/conversations/{id}/calls` is sent once, with no
  `Idempotency-Key`, and never retried automatically; Vapi starts with exactly the reply's `vapi_variables` as
  `variableValues` (no metadata, no other override, so a question said with the wake phrase is delivered as a message
  after the route check rather than through `firstMessageMode`); `POST /v1/calls/{id}/bind` follows only after Vapi
  reports the call connected, and the call counts as connected only once bound; End sends `POST /v1/calls/{id}/end`.
  The nonce is held in memory for the whole call (in the call's `variableValues`, as the contract puts it in
  `vapi_variables`, and in its binding), never written to disk or logged; the descriptions, debug descriptions and
  dumps of `ConversationCall`, `CallBinding`, `V1.CallStart` and `V1.BindBody` redact it. A 503 (`ingress_not_v2` until
  B5e) says voice is unavailable while typed questions stay; `conversation_ended`, `snapshot_stale`,
  `vehicle_archived`, `stale_generation`, `bind_conflict`, 403 `bind_unverified` and 429 each have their own copy.
  Without the setting, voice keeps the legacy `/conversation/sessions` path unchanged.
- Jobs (`Jobs/`, `Backend/V1/V1Jobs.swift`, M4-9a; Figma 05, T01 and T05–T11): the Workspace home lists
  the jobs `GET /v1/workspaces/{id}/jobs` returns for the caller (a personal workspace says jobs need a shop), and a
  technician creates a job for one of the shop's vehicles (`Idempotency-Key`; a retry of the same draft reuses it).
  Start sends the version on screen and the snapshot confirmed in Garage, and only when it is of the job's vehicle at
  its current version; otherwise the screen says why and opens Garage. An observation and the completion summary are
  read back exactly as they will be stored and sent only after "Send to manager" or "Confirm completion"; completion
  always sends `confirmed: true` from that step alone. One write at a time, nothing is resent by itself: offline, 429
  and retryable 5xx offer "Try again" (the same request, the same key); every 404, 409 and 422 has its own copy, a
  version or state conflict reloads the job, a snapshot conflict sends the technician to Garage. The shop-system
  status says "simulated" in a simulated shop and "No shop system connected" elsewhere, never that anything synced.
  Job activity is built from the job's times and its observations, because the events table has no read route yet.
- Job dictation (M4-9b; ADR-0012 "Voice-first drafts"): **Dictate** under an observation or completion summary fills
  the field with Apple Speech **on the device only** (`requiresOnDeviceRecognition`, no server fallback); where that
  is unsupported or permission is denied the field says why and stays typing only. Audio goes straight to the
  recognizer and the recognized text only fills the field on screen: it is not stored, logged or sent, and the only
  request is the technician's own confirmed write of the reviewed text. A draft carries `DraftSource.dictated`; any
  hand edit makes it `.typed` again. Capture runs only on the job screen in the foreground, never while a call or
  `VoiceSessionController` holds the audio, and never while Bay Mode is in standby, activating or in a call. It stops
  and releases the microphone at once on the background, a lock, leaving the screen, a call starting (the
  coordinator's `beforeCallTakesAudio` stops it before the call configures the audio session), Bay Mode taking the
  audio, an interruption, or after 60 s; it never restarts by itself. Bay Mode and dictation share one claim on the
  microphone (`Speech/MicrophoneClaims.swift`): while dictation listens, Bay Mode pauses with the reason. On a
  read-back, **Confirm by voice** opens an 8-second, on-device window that confirms only when the settled utterance
  is exactly "confirm", only for the read-back still on screen; anything else does nothing, and speech while drafting
  confirms nothing. The tap buttons always work. Rules: `Jobs/Dictation.swift`, tested by
  `ios/Tests/DictationTests.swift`; device checks: [the run sheet](job-dictation-run-sheet.md). Not yet validated on
  a device.
- Manager mobile (`Manager/`, `Backend/V1/V1Manager.swift`, M4-10; Figma 06, M01–M11). The tabs follow the server
  role of the selected shop: an `owner` or `admin` gets Workspace, Jobs, Call and Team; a `member` gets the technician
  tabs, and no manager control is shown to them. The role switch (M11, "Switch view" on the Workspace home) lets a
  manager change to "My work" (the technician tabs, with only the jobs assigned to them) and back; it changes what the
  iPhone shows, never the role, and resets to "Manage shop" on every workspace change.
  - Workspace (M03): jobs in progress, observations to review (read for at most 20 open jobs) and completed jobs;
    active work; connected tools (M10, `GET /v1/workspaces/{id}/integrations`, a fixed list that claims no sync).
  - Jobs (M04, M05): every job of the shop, grouped; "Assign work" creates a job for a shop vehicle with an assignee or
    none (`Idempotency-Key`, reused only for a retry of the same draft). Reassign, unassign and cancel send the version
    on screen (`PATCH /v1/jobs/{id}`, after a confirmation); a version or state conflict reloads the job. The detail
    shows the completion summary, the observations, the shop-system status ("simulated", or none connected) and the
    vehicle's service history (`GET /v1/vehicles/{id}/jobs`).
  - Observations (M06, M07): the exact text (or "Text no longer available" after a purge), acknowledged once
    (`POST /v1/observations/{id}/acknowledge`); the screen says an acknowledgment approves no work.
  - Team (M08, M09): an owner sees the active members; an admin is told the list is for owners and can assign jobs
    only to itself or nobody. Managers list invitations, create one on an explicit tap (no `Idempotency-Key`, never
    resent: an unanswered create says an invitation may exist and reloads the list), see its `carvis://invite/` link
    and code once, share or copy them themselves, and revoke a pending one after a confirmation. A fixture shop
    (simulated, fixed members) shows invitations as unavailable.
  - Onboarding demonstration: "Set up a shop" (workspace picker and Profile) creates a real or a simulated shop
    (`POST /v1/workspaces`, `Idempotency-Key`; at most three simulated ones, `demonstration_limit`) with its fixed
    integrations list; "Join a shop with an invitation" accepts a pasted code or link (`POST /v1/invitations/accept`).
    An opened `carvis://invite/<token>` link waits for sign-in and is accepted only on the user's tap. A
    demonstration shop is labelled "Simulated shop · Demonstration" wherever it appears, and its invitation screens
    say it admits only to that shop (the server enforces it). Universal links need the paid Apple account.
  - Every 403, 404, 409 and 422 has its own copy (`ManagerProblem`); offline, 429 and retryable 5xx offer a manual
    "Try again" except for invitation creation; one write at a time per screen (`WriteGate`).
  - Unavailable on purpose, shown as such: messaging a technician ("Ask for details"), changing roles ("Manage
    permissions"), and the bay number (no field). Job links from the manager web dashboard (M4-13): an opened `carvis://job/<id>` waits for sign-in and an open workspace, then shows the job only if `GET /v1/jobs/{id}` admits the user, and offers to switch to its shop when it is another of the user's shops (`JobLink`, `JobLinkView`); the link holds only the job ID and grants nothing.
- History (`History/`, `Backend/V1/V1History.swift`, M4-7; Figma P10, P11, P13, E06, E07, X04): the caller's own
  conversations in the selected workspace (`GET /v1/conversations`, newest first, "Load earlier" by cursor; "Find" filters
  only what is loaded, since the server has no search) and each one's turns (`GET /v1/conversations/{id}`), with the
  answer or refusal shown verbatim as on the Call tab, its sources and "Simulated data · Not for repair" where the server
  marks it. A turn with `text_available: false` says "Text no longer available", never an error, and keeps its outcome
  and sources. History is held in memory only, for one user and workspace: the store is dropped with the workspace or
  the session, and every reply is checked against the scope and screen it was read for, so a late reply changes
  nothing and never navigates. **Feedback** on an answer: one report per turn (`POST /v1/turns/{id}/feedback` with an
  `Idempotency-Key`; the comment field only while `features.feedback_comment` is on), sent once per tap; offline, 429
  and retryable 5xx offer "Try again" with the same key, `feedback_exists` reloads and shows the report,
  `feedback_comment_disabled` asks to send without the comment. "Remove feedback" (`DELETE`, after a confirmation)
  also discards a report waiting to be retried.
- Account (`Account/`, `Backend/V1/V1Account.swift`, M4-7; Figma P12privacy, P12delete, P12restore, X05–X08), from
  Profile → Privacy & data: the retention summary; **Export my data** (`GET /v1/me/export`, waited for up to 5 minutes,
  refused unless it is a whole JSON document, shared with the share sheet from memory; the app writes no copy and lets
  it go on Done, Cancel or leaving the screen); **Delete account** (the consequences, then typing `DELETE`, then one
  `DELETE /v1/me`; `shop_needs_owner` says so and links to that shop's owners). While the account is being deleted, the
  **deletion status** replaces every screen: the date, **Restore account** (`POST /v1/me/restore`, once per tap;
  `account_deletion_started` leaves only signing out), **Check status** and **Return to sign in**. Any `/v1` 401 first
  asks `GET /v1/me/deletion` (with a refreshed token after its own 401): a pending deletion shows its status, anything
  else signs out as before. **Shop owners** (Profile, for an owner of the selected shop): the active members
  (`GET /v1/workspaces/{id}/members`) and "Make owner" after a confirmation that names the person
  (`PUT /v1/workspaces/{id}/owners/{user_id}`; the route has no version or key, is idempotent and takes nobody's role
  away, so ownership passes on by naming another owner). 403, 404 and 422 each have their own copy and reload the
  members. None of these writes is ever sent twice by itself.


Pure checks: `ios/Tests/V1ContractTests.swift`, `ios/Tests/GarageTests.swift`, `ios/Tests/AnswerTests.swift`,
`ios/Tests/V1CallTests.swift`, `ios/Tests/JobTests.swift`, `ios/Tests/DictationTests.swift`,
`ios/Tests/ManagerTests.swift` and `ios/Tests/HistoryAccountTests.swift` (in `scripts/verify.sh` and CI).

## Bay Mode (M4-11)

Foreground, opt-in hands-free activation for one shift (Figma T02, T03, T12; dial states V1, V2, V7). Enable it from
the Workspace home or the Call tab. In standby, `BayWakeListener` listens on the iPhone microphone or a headset with
Apple Speech **on the device only** (it stays off where on-device recognition is unsupported); each result is checked
for "Hey CARVIS" and dropped, so no transcript or audio is kept, logged or uploaded. A wake (or Start call) releases
the microphone first, then calls the existing call start; Bay Mode never starts the voice provider itself. The
background, a locked screen, a route change, an interruption or a phone call pause it until the technician resumes;
End shift and sign-out turn it off. While job dictation (M4-9b) holds the microphone, enabling or resuming Bay Mode
pauses it with the reason, so only one local capture runs. The screen stays awake only while it is on. Rules: `BayMode/BayModeMachine.swift`,
tested by `ios/Tests/BayModeTests.swift` (in `scripts/verify.sh` and CI). Device measurement: the Debug-only harness
and [the run sheet](bay-mode-run-sheet.md). Not yet validated on a device or with a live call.

## Dashboard

The car hero, an oil change countdown, odometer, next-due item, maintenance list, and your own
specs. Everything is edited on the phone and saved locally (`car-profile.json`). The pre-filled
intervals and mileage are demo placeholders; set them from the owner's manual.

## Shop (mechanic / team accounts)

Host a shop to watch every mechanic's job live: who, bay, vehicle, job, current step,
progress, safety and camera checks, and an activity feed. Mechanics on the same model are
grouped together. Your own job on this phone shows as "You".

Native prototype only for now: the other mechanics are a simulated crew. To connect the retained SpacetimeDB
backend, replace `seedCrew` and `tick` in `Carvis/Models/ShopStore.swift` with a subscription
that fills `crew`, `events`, and `finishedToday`. Per mechanic the screens need: name, bay,
vehicle, job name, step number, total steps, step title, safety/camera flags, step start time,
and job finish time. The views in `ShopViews.swift` only read the store.

## Voice: iPhone calls and optional glasses

The dashboard's **Talk to Carvis** button starts an explicit Vapi call using the iPhone
microphone and speaker, or a connected headset. It does not arm a wake listener or require
Meta setup. The call status and persistent End Call control follow real provider and route
events. Physical iPhone audio and a live Vapi call still require device validation.

**Vendor-free Apple loop (ADR-0013, VC-1).** Signed in to a workspace, the Call screen's voice no
longer uses Vapi. `VoiceSessionController` owns one voice session on the shared `VoiceAudioEngine`
(`.playAndRecord`, `.voiceChat`, HFP, voice processing; Bay Mode's wake listener, job dictation and
the session share its tap through `AudioClaims`, and the session preempts the other two). A
`VoiceTurnEngine` runs the turns: Apple on-device recognition (`AppleSTTStream`,
`requiresOnDeviceRecognition`), patient end of turn (`EndOfTurnDetector`: 0.7 s after a complete
utterance, 2.5 s after an incomplete one, longer after a filler, fragments merged, "go ahead" or a tap
ends it; configurable, logged per turn with device timestamps and no text), then the finished turn's
text through the existing typed-question transaction (`AnswerStore.askByVoice`, pinned to the
confirmed snapshot). The development voice (`AppleSpeechPlayer`) speaks only `ApprovedSpeech`: the
shown turn's recorded reply text verbatim, or a bundled fixed phrase; earcons are synthesized tones.
A reply for a stale generation, or one arriving after End, sign-out, a vehicle switch or an audio
interruption, is never shown or spoken (A13). No audio leaves the phone. Pure and fake-driven checks:
`ios/Tests/VoiceTurnTests.swift`, `ios/Tests/VoiceSessionTests.swift`; device behaviour (recognition,
echo cancellation, barge-in, routes, timings) needs the owner's iPhone:
[VC-1 device run sheet](vc1-device-run-sheet.md).

**Protected speech (ADR-0013, VC-3).** When the server has voice sessions on
(`CARVIS_VOICE_SESSIONS`), `AnswerStore.askByVoice` starts a voice session and sends each turn as an
utterance (`V1VoiceSessions.swift`); otherwise (404) it falls back to the typed route, whose reply is
shown and only "It's on screen." is said, until that voice session ends (the next one asks again).
An answer or refusal is read only from a speech ticket that `SpeechTicketVerifier` accepts: an Ed25519 signature (CryptoKit, `SpeechCrypto.swift`) by the server's
key, for this user, session, generation and utterance, for the turn on screen, unexpired and not used
before, over exactly the segments it reads. Debug builds trust the key served at session start; a
Release build trusts only the base64url key in `Info.plist` `CarvisSpeechPublicKey` and reads nothing
without it. Anything else is shown and "It's on screen." is said. The readout goes one compiler
segment at a time (`Readout.swift`): a duck over a segment with a number, unit, code or warning
reads that segment again from its start (the last segment too: the readout is not complete until
that is decided); a stop records where it stopped, and the card says "Not read to the end". Each
spoken turn with a warning has a state (`WarningLedger`): generated, partial, played or acknowledged.
Only the card's "I've read the warning" tap acknowledges; a warning read to the end is played, not
acknowledged. The card and History show the state (plain interim UI; VC-6 brings the Figma look).
End is silent and keeps the card; an unresolved warning is surfaced with the reviewed notice ("This
answer has a warning you haven't heard. It's on screen.") before the next technical reply for the
same vehicle, in this or a later session of the app, unless that reply reads the warning. A stop
during the notice owes it again and records the readout queued after it as not read to the end. The
server records each state on the turn (VC-4a): the app reports every stopped or finished readout, the
notice heard in full and the acknowledgement tap with `POST /v1/turns/{id}/delivery` (readout reports
best effort, nothing logged; the tap is awaited and shown as acknowledged only once the server saved
it, else "Couldn't save, try again"; any unacknowledged warning can be tapped), and session start
returns the unresolved warnings (partial, or generated on a session that is over: a lost report fails
closed), which the ledger restores, so after a restart the notice still comes before guidance for the
same vehicle (by vehicle ID, whatever snapshot confirms it now; plus the job once one is bound) and
not for another. History shows the server's state ("Not read to the end" for partial, "Not confirmed
as read aloud" for generated; acknowledged or not), or the app's own when it is further on. Sign-out clears the app's copy. "Repeat" and "continue" send the stored
utterance again with its own key: an unchanged evaluation is read from the start or from the stopped
segment (or an earlier unheard warning), a refusal is read in full, and a different answer is never
read (case 29). Pure and fake-driven checks are in the same two test files (signatures are a test
stand-in on Linux; a server-signed ticket is checked with CryptoKit on a Mac). Real audio, duck timing
and segment playback need the owner's iPhone.

`CarvisConversationCoordinator` presents the phone and glasses entry paths and camera state.
`ConversationMachine` defines the transitions for both transports. On the local path, and behind
the Debug `/v1` Vapi switch, `VapiCallController` (dormant until VC-13) owns the Vapi
call, backend session/generation, route verification, and audio release through injected
provider, backend, and audio-route interfaces. `PhoneAudioRoute` configures the iOS call
category before Vapi joins, then lets Vapi/Daily select speakerphone, wired, or Bluetooth
audio. `MetaGlassesAudioRoute` retains the glasses-only Bluetooth policy. The voice controller
has no Meta, wake, camera, or SwiftUI dependency;
its mocked checks run alongside the pure machine checks in `scripts/verify.sh`.
The Meta SDK is configured once before its singleton is accessed. If local Meta credentials
are absent, an unavailable adapter leaves glasses actions disabled while the app still launches.

1. **Phone entry.** Tapping Talk to Carvis releases any wake listener, creates or reuses a
   vehicle-scoped backend session, starts one call generation, requests microphone permission,
   and starts Vapi. The microphone remains muted until the selected route is usable.
2. **Optional glasses listening.** Starting a job arms `CarvisWakeListener`, which uses the glasses' own speech
   recognition (`MWDATSpeech`). If Meta Speech fails, Apple recognition takes over, but only
   on the glasses' Bluetooth microphone. This wake path never falls back to the phone mic.
3. **Handing over the audio.** On "Hey Carvis", Meta Speech and Apple recognition are released
   and awaited, while the camera keeps running. `AudioOwnership` then stops anything else
   from changing the audio setup until the call has completely ended.
4. **Glasses call.** The Meta route adapter prepares the Bluetooth microphone. Vapi and Daily carry the conversation's audio over iOS Bluetooth. The
   microphone stays muted until both the microphone and speaker are confirmed to be the
   glasses. If that route is lost, the microphone is muted again until it comes back. A
   question said with the wake phrase is delivered once.
5. **Memory.** One session is shared by the app, Vapi, and the backend
   (`backend/conversation.py`). It holds the confirmed vehicle, component, operation, pending
   question, and grounded answer. A spoken correction clears whatever depended on it.
6. **Seeing.** `look_at_part` is a server tool. The backend holds the tool call open and sends
   the phone a command tied to this session and call. The phone takes a new photo and uploads
   it, Nemotron identifies the part, and the original tool call gets the result. Commands
   have deadlines and are deduplicated; late or repeated photos are rejected. A phone-only call
   reports camera unavailable for the correlated request rather than waiting for glasses.
7. **Specifications.** `lookup_spec` answers come from reviewed records in Qdrant, and the
   backend gives Vapi the exact sentence to say. The model isn't asked to word it.

**Known limit:** free-form turns between tool calls are held back only by the system prompt.
The backend controls what's said for grounded answers, not every word the model says.
The current glasses wake and camera screens still require Meta hardware. Phone calls have not
been verified with a live Vapi provider or physical iPhone audio in this repository.

### Setup

Follow [the hands-free test](handsfree.md). `VapiConfig.plist` is git-ignored and holds
only the **public** key and assistant ID. The system prompt is in
`backend/vapi/assistant_prompt.md`, and `backend/vapi_assistant.py` configures the assistant.
For a phone-only test, install a Debug build on an iPhone with the backend running, set the
Vapi public key/assistant ID, add a vehicle, leave Meta glasses disconnected, then tap
**Talk to Carvis** on the dashboard. Grant microphone permission, verify two-way audio and
the status transitions, tap **End call**, and repeat. Test wired/Bluetooth headsets and an
interruption separately; the simulator does not validate physical audio routing.

## Safety rules the app keeps

- No backend API keys in the app; the Carvis backend holds them. The only Vapi value in the
  app is the client-side public key, kept out of git.
- Captured photos stay in memory and are never saved or committed.
- The vehicle is always sent explicitly; the photo never decides which car it is.
- The answer text is shown exactly as Carvis returns it. Refusals ("not in the manual") and
  errors (`{error, component}` and `{detail}`) are shown verbatim, never replaced with a guess.
- The mock oil-change walkthrough contains no torque values, oil amounts, or intervals;
  the WRX oil section isn't loaded, so it points to the service manual instead.
- Typed Snap-and-ask answers are labelled with where they played: the glasses' Bluetooth name
  or the phone speaker. Explicit phone calls use the iPhone microphone and speaker or a
  connected headset. The optional glasses wake path remains restricted to glasses audio.
- The backend must run with `CARVIS_QDRANT_COLLECTION=carvis_specs_v2`. Otherwise it refuses
  specification questions on purpose.
