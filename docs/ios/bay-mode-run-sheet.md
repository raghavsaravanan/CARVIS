# Bay Mode: physical-device run sheet (M4-11)

**Status:** ready to run. **No device result is recorded yet.** Every cell marked "not run" stays so until a
tester fills it in from a real iPhone. Simulator builds, the pure checks and this sheet are not device evidence.

Bay Mode is the foreground, opt-in, per-shift hands-free activation in the
[roadmap 15](../architecture/15-m4-m5-roadmap.md#hands-free-wake-word-feasibility) feasibility plan. This sheet is how
its thresholds are measured on a device and how the background and locked-screen investigation is answered. Live
voice (a real Vapi call) is **separately authorized**: without that approval, run everything except the rows marked
"live call".

## What is being tested

| Part | Where |
| --- | --- |
| Rules: off, standby, activating, in call, waiting, paused | `ios/Carvis/Carvis/BayMode/BayModeMachine.swift` (pure; `ios/Tests/BayModeTests.swift`) |
| On-device wake listener (iPhone microphone or headset, HFP) | `BayMode/BayWakeListener.swift` |
| App wiring and the hand-off to the existing call start | `BayMode/BayModeController.swift` |
| Developer harness | `BayMode/WakeFeasibilityHarness.swift`, `Views/BayMode/WakeFeasibilityView.swift` |
| Thresholds, in one place | `WakeThresholds` in `BayMode/WakeFeasibility.swift` |

Thresholds (owner, 2026-12-19). They are **initial acceptance thresholds, not permanent limits**; revise them in
`WakeThresholds` only.

| Measure | Initial threshold | Minimum evidence for a verdict |
| --- | --- | --- |
| False wakes | at most 1 per hour | a 1-hour soak (or more than 1 false wake, which fails at once) |
| Missed wakes | at most 10 % | 20 guided trials per condition |
| Wake to listening | at most 1.5 s (p90) | 10 Bay Mode activations to a listening call (live call) |
| Battery | at most 8 % per hour in standby | 30 minutes unplugged |
| Capture after Off duty, sign-out, permission loss or an interruption | none | each case once |

## Before you start

1. A physical iPhone on iOS 17.2 or later that supports on-device speech recognition for English (US). If it does
   not, the setup sheet says so and Bay Mode stays off; record that and stop.
2. A **Debug** build from Xcode (the harness link exists only in Debug builds). Signing is the owner's local setup;
   do not change `Carvis-Info.plist` or `Carvis.entitlements` for this run.
3. Settings › Privacy: allow Microphone and Speech Recognition for CARVIS when asked.
4. Note the iPhone model, iOS version, headset model and battery health. Unplug the phone; Low Power Mode off.
5. Open the harness: Call tab › **Enable Bay Mode** › **Developer: wake feasibility harness**. If Bay Mode is on,
   the harness asks you to turn it off first, so only one listener uses the microphone.
6. During a run, tap **Mark a condition** buttons as things happen (air tools, compressor, radio, other voices,
   headset connected or disconnected, headset button, phone call, Siri, other app audio, alarm, locked the screen).
   Marks come from a fixed list: never type names or notes into the app.
7. At the end of each run, tap **Copy summary** and paste it into the results below. It contains measurements and
   timestamped events only. No audio is recorded and no transcript exists.

## Runs

Do each run on the iPhone microphone first, then on a Bluetooth headset (HFP). Keep the phone 0.5 to 1 m from your
mouth (or the headset on), screen up.

### R1. Quiet bay, guided missed-wake run
1. Quiet room or bay, no machines. Mark **Quiet bay**.
2. **Start guided run (20 wakes)**. At each green prompt say "Hey CARVIS" once, at normal volume.
3. The run ends by itself after 20 prompts.

### R2. Noisy bay, guided missed-wake run
Repeat R1 four times, one condition each, marking it: **Air tools running** (impact wrench bursts),
**Compressor running**, **Radio playing** (normal shop volume), **Other voices nearby** (two people talking 2 m
away). Say the phrase at the volume you would really use.

### R3. False-wake soak, one hour
1. Normal shop work around the phone: radio, tools, conversation. Do **not** say the phrase or "hey" + a name like it.
2. **Start false-wake soak**. Leave it for at least 60 minutes, screen on (the harness keeps it awake).
3. Mark conditions as they change. **Stop** after an hour. This run also gives the battery figure.

### R4. Bluetooth headset behavior
During a soak on the headset:
1. Disconnect the headset (turn it off). Mark **Headset disconnected**. Wait 10 s.
2. Reconnect it. Mark **Headset connected**. Wait 10 s.
3. Switch the route mid-standby with Control Centre (iPhone ↔ headset). Wait 10 s each.
4. Press the headset's call button and its play/pause button once each. Mark **Headset button pressed** each time.
The event log shows each route change, whether the capture ended, and how long recovery took.

### R5. Audio interruptions
During a soak, one at a time, marking each:
1. Receive a phone call (from another phone); decline it, then receive another and answer it for 10 s.
2. Invoke Siri; dismiss it.
3. Play audio in another app (Music) for 10 s; stop it.
4. Let an alarm or timer ring; stop it.
Read from the log: interruption began, interruption ended (should resume yes/no), capture ended, recovered or not.

### R6. Bay Mode in the app (product behavior)
Turn the harness off. Workspace (or Call tab) › **Enable Bay Mode** › **Enable for this shift**.
1. Standby shows the breathing dial and "Say “Hey CARVIS”"; the iOS microphone indicator is on.
2. **Pause Bay Mode**: the indicator goes off, "No audio captured while paused". **Resume Bay Mode**.
3. Press the side button to lock, unlock: Bay Mode is **paused**; the indicator is off; Resume brings it back.
4. Go to the Home Screen and back: paused, the same.
5. Disconnect the headset while in standby: paused ("audio route changed").
6. Receive a phone call in standby: paused.
7. **End shift**: off; the screen sleeps normally again. Sign out with Bay Mode on: off, indicator off.
8. Turn Speech Recognition off in Settings, return, Resume: paused with "Allow speech recognition…", no capture.
9. Pull down Control Centre, then Notification Centre, then open the app switcher, each for 10 s, without leaving
   the app. iOS makes the app *inactive*, not backgrounded, and Bay Mode does not pause for that today. Record
   whether the microphone indicator stays on and whether a wake is heard (open question, review finding 5).
10. Turn the passcode off, then lock and unlock. Bay Mode's lock signal (`protectedDataWillBecomeUnavailable`) is
    sent only with a passcode; without one it relies on the background signal. Record whether it pauses (finding 5).
11. Play the shop radio from this iPhone (Music or a streaming app), then enable Bay Mode. Standby takes the audio
    session without mixing, so other apps' audio stops. Record whether it stops, and whether it resumes after Pause
    or End shift (finding 6).
12. **Live call only (separately authorized):** say "Hey CARVIS" ten times across the shift. Each time the dial
   shows Activating, the capture is released (indicator blinks off), and the existing call starts. After the call
   ends, standby returns. The harness's "Wake to listening" reads these activations.
13. Tap **Pause Bay Mode**, **Resume Bay Mode**, **Pause Bay Mode** as fast as you can (repeat five times), ending
    paused. Record whether the indicator is off within 1 s and stays off for 10 s (a start stopped while it waits never begins
    capturing; one stopped before its task runs is stopped right after it starts, so the indicator may blink).

Bay Mode with job dictation (one microphone user at a time) is in the
[job dictation run sheet](job-dictation-run-sheet.md), D5.

## Investigation: background and locked screen

Foreground Bay Mode is the first implementation; background and locked-screen wake is the target experience. The
voice architecture is not final until a device run answers the four questions below. The product's Bay Mode stays
foreground-only (backgrounding pauses it). The harness deliberately does not pause, so it can show what iOS does.

**Build A (this branch, no `audio` background mode).** Run these with the harness soak on:

1. Start a soak on the iPhone microphone. Press the Home gesture. Wait 60 s. Return.
2. Start a soak. Lock the screen with the side button. Wait 60 s. Say "Hey CARVIS" twice while locked. Unlock.
3. Repeat 1 and 2 on the headset.
4. Repeat 2 for 10 minutes to see the thermal state and battery.

**Build B (needs a separate, reviewed change; do not make it in this branch).** The `audio` entry in
`UIBackgroundModes` in `Carvis-Info.plist` lets a capture started in the foreground continue in the background. Only
after that change is approved, repeat A1–A4, then:

5. With the app in the background and the soak running, receive a phone call, invoke Siri, play Music, and
   disconnect the headset, one at a time: does the capture end, and does it come back without opening the app?
6. A one-hour locked soak for battery and thermal state.

For each step, the event log answers:

| Question | Read from the log |
| --- | --- |
| Does a foreground capture survive backgrounding? | `app moved to background`, then `wake detected` before `app moved to foreground`, and no `capture ended` |
| Does it survive the screen locking? | `screen locked`, then `wake detected` before `screen unlocked` |
| How do interruptions and route changes end it, and how does the app recover? | `interruption began/ended`, `route change`, `capture ended: …`, `capture recovered in … s` or `did not recover` |
| What does it cost? | `battery … %` samples per minute and `thermal state …` |
| App Review position | Not measured by the app. Record the App Review guideline text in force (2.5.4 on background audio) and whether the feature is visible and understood by the user (microphone indicator, paused state, opt-in per shift). |

Investigation results (fill in; one row per step and build):

| Build | Step | Route | Survives background? | Survives lock? | Wakes while locked heard | Capture ended by | Recovered (s) | Battery % per hour | Thermal | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A | 1 | iPhone mic | not run | | | | | | | |
| A | 2 | iPhone mic | | not run | not run | | | | | |
| A | 3 | Headset | not run | not run | not run | | | | | |
| A | 4 | iPhone mic | | not run | | | | not run | not run | |
| B | 1–6 | | not run (needs the reviewed `audio` change) | | | | | | | |

## Results

Device: not run. iOS: not run. Headset: not run. Build commit: not run. Tester and date: not run.

| Row | Condition | Route | Measure | Result | Initial threshold | Meets? |
| --- | --- | --- | --- | --- | --- | --- |
| R1 | Quiet bay | iPhone mic | missed wakes | not run | ≤ 10 % | |
| R1 | Quiet bay | Headset | missed wakes | not run | ≤ 10 % | |
| R2 | Air tools | iPhone mic | missed wakes | not run | ≤ 10 % | |
| R2 | Air tools | Headset | missed wakes | not run | ≤ 10 % | |
| R2 | Compressor | iPhone mic | missed wakes | not run | ≤ 10 % | |
| R2 | Compressor | Headset | missed wakes | not run | ≤ 10 % | |
| R2 | Radio | iPhone mic | missed wakes | not run | ≤ 10 % | |
| R2 | Radio | Headset | missed wakes | not run | ≤ 10 % | |
| R2 | Other voices | iPhone mic | missed wakes | not run | ≤ 10 % | |
| R2 | Other voices | Headset | missed wakes | not run | ≤ 10 % | |
| R1–R2 | All | Both | local detection p90 (speech start to wake) | not run | (informative) | |
| R3 | One-hour soak | iPhone mic | false wakes per hour | not run | ≤ 1 | |
| R3 | One-hour soak | Headset | false wakes per hour | not run | ≤ 1 | |
| R3 | One-hour soak | iPhone mic | battery % per hour | not run | ≤ 8 | |
| R3 | One-hour soak | Headset | battery % per hour | not run | ≤ 8 | |
| R4 | HFP disconnect | Headset → iPhone | capture ended, recovery (s) | not run | recovers or pauses visibly | |
| R4 | HFP connect | iPhone → headset | capture ended, recovery (s) | not run | recovers or pauses visibly | |
| R4 | Route switch mid-standby | Both | recovery (s) | not run | recovers or pauses visibly | |
| R4 | Headset buttons | Headset | effect on capture | not run | no capture after a call starts | |
| R5 | Phone call | Both | interruption, capture ended, recovery | not run | no capture during the call | |
| R5 | Siri | Both | interruption, capture ended, recovery | not run | no capture while Siri listens | |
| R5 | Other app audio | Both | interruption, capture ended, recovery | not run | recorded | |
| R5 | Alarm or timer | Both | interruption, capture ended, recovery | not run | recorded | |
| R6.2 | Pause | Both | microphone indicator off | not run | off | |
| R6.3 | Screen lock | Both | Bay Mode paused, indicator off | not run | paused | |
| R6.4 | Background | Both | Bay Mode paused, indicator off | not run | paused | |
| R6.5 | Route loss in standby | Headset | Bay Mode paused | not run | paused | |
| R6.6 | Phone call in standby | Both | Bay Mode paused | not run | paused | |
| R6.7 | End shift, sign-out | Both | off, indicator off, screen sleeps | not run | no capture | |
| R6.8 | Permission loss | Both | paused with reason, no capture | not run | no capture | |
| R6.9 | Control Centre, Notification Centre, app switcher (inactive) | Both | indicator on? wake heard? | not run | decide from data (finding 5) | |
| R6.10 | Lock without a passcode | Both | Bay Mode paused? | not run | paused (finding 5) | |
| R6.11 | Shop radio from this iPhone | Both | other audio stops at standby? resumes after pause? | not run | decide from data (finding 6) | |
| R6.12 | Live call (authorized only) | Both | wake to listening p90 | not run | ≤ 1.5 s | |
| R6.13 | Fast Pause/Resume/Pause | Both | indicator off ≤ 1 s, stays off | not run | no capture while paused | |

If the false-wake or battery threshold fails with Apple Speech, the documented fallback is a dedicated
keyword-spotting model (openWakeWord-class, Core ML). It is a new dependency and needs an ADR first.
