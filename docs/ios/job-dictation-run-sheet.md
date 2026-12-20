# Job dictation and voice confirmation: physical-device run sheet (M4-9b)

**Status:** ready to run. **No device result is recorded yet.** Every cell marked "not run" stays so until a tester
fills it in from a real iPhone. Simulator builds and the pure checks (`ios/Tests/DictationTests.swift`,
`ios/Tests/JobTests.swift`) are not device evidence: the simulator does not validate the microphone, on-device
recognition, the audio session or a call taking the audio.

Rules under test: [ADR-0012](../decisions/0012-shop-work-orders-observations-invitations.md) "Voice-first drafts" and
the M4-9 row of [roadmap 15](../architecture/15-m4-m5-roadmap.md). No live call is needed except the rows marked
"live call", which are **separately authorized**; without that approval, skip them.

## What is being tested

| Part | Where |
| --- | --- |
| Rules: idle, requesting permission, listening, finishing, unavailable; the confirmation window | `ios/Carvis/Carvis/Jobs/Dictation.swift` (pure) |
| One local microphone user at a time (Bay Mode or dictation) | `ios/Carvis/Carvis/Speech/MicrophoneClaims.swift` (pure) |
| On-device recognizer (`requiresOnDeviceRecognition`, no server fallback) | `Jobs/DictationRecognizer.swift` |
| App wiring: foreground, the job screen, Bay Mode, the call | `Jobs/DictationController.swift`, `Assistant/CarvisConversationCoordinator.swift` (`beforeCallTakesAudio`) |
| Screens | `Jobs/JobViews.swift` (`DictationControls`, `VoiceConfirmControl`) |

## Before you start

1. A physical iPhone that supports on-device speech recognition for English (US), and, for D2, one that does not
   (or note that none was available). A Debug build from Xcode; signing is the owner's local setup.
2. A shop workspace with a job assigned to you, started on a confirmed vehicle (simulated data is fine).
3. Use made-up notes only ("rear pads show wear"). Never dictate customer, personal or real vehicle data.
4. Watch the iOS microphone indicator (the orange dot) throughout: it is the evidence that capture stopped.

## Runs

### D1. Permissions and the typing fallback
1. First **Dictate**: iOS asks for Speech Recognition, then Microphone. Read the two prompts: both say recognition is
   on the device. Allow both; the field shows "Listening on this iPhone".
2. Settings › Privacy › Speech Recognition: turn CARVIS off. Return: the field shows "Voice drafting unavailable",
   the reason and "Typing only"; typing works. Turn it back on, return, **Try dictation again**: it listens.
3. The same with Microphone off.

### D2. No on-device support
On an iPhone (or language setting) without on-device recognition for en-US: the field shows "This iPhone can't
recognize speech on the device…", no **Dictate** button, and the microphone indicator never turns on. Typing works.

### D3. No audio or transcript leaves the device
1. Airplane mode on (Wi-Fi off). **Dictate** an observation: words still appear (recognition is local).
2. With a proxy or Xcode's network report, dictate for 30 s with the network on: no request is made while dictating.
   The only request is the observation itself, after **Send to manager** (or "confirm"), carrying the reviewed text.
3. After the run, check the Xcode console: no recognized text is printed.

### D4. Drafting capture: foreground only, released at once
For each, start **Dictate** first and confirm the indicator is on; record whether it goes off within 1 s.
1. **Done**: the indicator goes off, the last words still appear, the field is editable again.
2. Home Screen (background): off. Return: idle, not listening; nothing restarts by itself.
3. Lock with the side button: off.
4. Back to the jobs list (leave the screen), and switch to another tab: off.
5. Speak continuously for over 60 s: it stops by itself at 60 s ("finishing"), off.
6. Pull down Control Centre for 10 s without leaving the app (the app is only *inactive*): record whether the
   indicator stays on. Dictation does not stop for inactive today, because the permission prompt also makes the app
   inactive.
7. Edit a dictated draft by hand: the note under the field changes from "Dictated" to "Typed".
8. Tap **Dictate**, **Stop**, **Dictate**, **Stop** as fast as you can (repeat five times). Record whether the
   indicator is off within 1 s of the last **Stop** and stays off for 10 s, and that the field is idle (a start stopped while it
   waits never begins capturing; one stopped before its task runs is stopped right after it starts, so the
   indicator may blink).

### D5. Calls and Bay Mode never share the microphone with dictation
1. Bay Mode on (standby): **Dictate** says "Bay Mode is using the microphone. Pause Bay Mode to dictate"; no capture.
   Pause Bay Mode: **Dictate** works.
2. While dictating, switch to the Call tab: dictation stops first (the job screen was left), then **Enable Bay Mode**
   starts standby normally. The shared claim (Bay Mode pauses with "Job dictation is using the microphone…") is the
   backstop for a race and cannot be produced by hand; record only that the two never both show the microphone in
   use (Bay Mode standby and "Listening on this iPhone" at the same time).
3. **Live call only:** while dictating, start a call (Call tab, or the call bar). Dictation stops before the call
   connects (the indicator blinks off, then the call's own capture starts); the field shows the words heard so far.
   After the call ends, dictation does not restart by itself.
4. **Live call only:** during a call, return to the job: **Dictate** says a call is using the microphone.
5. Receive a cellular call while dictating: the capture ends (an interruption), the indicator goes off, nothing
   restarts.

### D6. Voice confirmation only in its window
1. Review an observation. Without tapping **Confirm by voice**, say "confirm" several times: nothing happens, the
   indicator stays off.
2. Tap **Confirm by voice**: "Listening for “confirm” · 8 s". Say "confirm that", "send it", "don't confirm":
   nothing happens. Say "confirm": the observation is sent, exactly as read back.
3. Open the window and say nothing: it closes after 8 s, the indicator goes off.
4. Open the window, then tap **Edit observation**: the window closes at once.
5. While dictating a draft, say "confirm": it is just text in the field; nothing is reviewed or sent.
6. The same for **Confirm completion**: only "confirm" in the window completes the job.
7. A colleague says "confirm" from 1 m, 3 m while the window is open: record whether it confirmed. (The window is
   the protection: it is short and only the technician opens it.)
8. Review an observation, switch to another tab (or Home Screen and back), return to the job with the read-back
   still shown, tap **Confirm by voice**: the window opens (no "only while the read-back is on screen" refusal), and
   "confirm" sends it.

### D7. Routes and accessibility
1. With a Bluetooth headset connected, dictate: record which microphone was used and whether the headset audio
   recovers after **Done**.
2. VoiceOver on: the listening state is announced; every control is reachable; Dynamic Type at the largest size keeps
   the controls readable.

## Results

Device: not run. iOS: not run. Headset: not run. Build commit: not run. Tester and date: not run.

| Row | Check | Result | Expected |
| --- | --- | --- | --- |
| D1.1 | Permission prompts and first dictation | not run | both prompts; listening |
| D1.2 | Speech permission off, then on | not run | typing only with reason; recovers |
| D1.3 | Microphone permission off, then on | not run | typing only with reason; recovers |
| D2 | No on-device support | not run | no capture, typing only |
| D3.1 | Airplane mode dictation | not run | works offline |
| D3.2 | No network while dictating | not run | no request |
| D3.3 | No transcript in logs | not run | none |
| D4.1 | Done | not run | indicator off ≤ 1 s, last words kept |
| D4.2 | Background | not run | off ≤ 1 s, no restart |
| D4.3 | Lock | not run | off ≤ 1 s |
| D4.4 | Leave the screen / tab | not run | off ≤ 1 s |
| D4.5 | 60 s limit | not run | stops at 60 s |
| D4.6 | Control Centre (inactive) | not run | record |
| D4.7 | Edit makes it typed | not run | "Typed" |
| D4.8 | Fast Dictate/Stop/Dictate/Stop | not run | indicator off ≤ 1 s and stays off |
| D5.1 | Bay Mode standby refuses dictation | not run | refused with reason |
| D5.2 | Tab switch stops dictation before Bay Mode | not run | never both listening |
| D5.3 | Call start releases dictation (live call) | not run | released before the call |
| D5.4 | Dictate during a call (live call) | not run | refused |
| D5.5 | Cellular call while dictating | not run | capture ends |
| D6.1 | "confirm" outside the window | not run | nothing |
| D6.2 | Only exact "confirm" in the window | not run | sent once, exact text |
| D6.3 | Window times out | not run | closes at 8 s |
| D6.4 | Edit closes the window | not run | closes at once |
| D6.5 | "confirm" while drafting | not run | text only |
| D6.6 | Completion by voice | not run | only in its window |
| D6.7 | A colleague's "confirm" | not run | record |
| D6.8 | Voice confirm after returning to the read-back | not run | window opens, "confirm" sends once |
| D7.1 | Headset dictation | not run | record |
| D7.2 | VoiceOver and Dynamic Type | not run | usable |
