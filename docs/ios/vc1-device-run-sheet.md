# VC-1 device run sheet: the vendor-free Apple speech loop

The run sheet for [ADR-0013](../decisions/0013-voice-conversation-architecture.md) package VC-1
([roadmap 15](../architecture/15-m4-m5-roadmap.md), [doc 16](../architecture/16-voice-migration.md)). Each item needs the
owner's iPhone and the owner's approval to run. Nothing here has been run on a device yet: the pure checks, the fake-driven
session tests and the simulator build are the only validation so far. Every run uses a synthetic (Stage S) workspace. No
external provider is involved, and no audio leaves the phone.

Record for each item: date, iPhone model and iOS version, the route (iPhone speaker and microphone, Bluetooth HFP headset,
wired), the result, and the `[Turn]` log lines where relevant. The log lines carry timings and counts, never words.

| # | Item | How | Pass when |
| --- | --- | --- | --- |
| 1 | On-device recognition | Start a session from the Call tab in airplane mode (Wi-Fi on for the local server only) and ask five questions. Then try it on an iPhone without en-US on-device support, if one is available | Recognition works offline. Without on-device support the start fails with the "can't recognize speech on the device" message, and nothing is captured |
| 2 | Echo cancellation and barge-in | Let CARVIS read a long simulated answer on the iPhone speaker, without speaking. Then say "stop" mid-sentence. Then cough or tap the bench | Its own voice never ducks or stops itself. "stop" (or two words) stops it at once. A cough or noise ducks it, and the volume returns within the decision window (1.5 s) |
| 3 | Wake accuracy under `.voiceChat` vs `.measurement` | Bay Mode standby, 20 wakes at 1 m and at 3 m with shop noise, on the VC-1 build (`.voiceChat` with voice processing). Compare with the M4-11 numbers (`.measurement`) from the feasibility harness | Wake rate and false wakes are no worse than M4-11's, or the difference is recorded for VC-7 and VC-9 |
| 4 | HFP and speaker routes | One session each on the iPhone speaker, a Bluetooth HFP headset and a wired headset. Connect and disconnect the headset mid-session | The route is verified before the first turn. A lost route shows "Paused" (muted), and a returned route resumes. End stays reachable throughout |
| 5 | Real phone-call interruption | Mid-session (listening, thinking and speaking in turn), receive a real cellular call | Capture stops at once and the session ends with "Audio was interrupted". After the call, no microphone indicator shows until a new start. A reply that arrives after the interruption is never shown or spoken |
| 6 | `AVAudioEngineConfigurationChange` on headset connect | Connect a Bluetooth headset during Bay Mode standby, during dictation, and during a session | The holder is told and stops cleanly: Bay Mode pauses with its reason, dictation ends its capture, and the session ends with a reason. Nothing keeps capturing without a claim. The app recovers on the next start without a relaunch |
| 7 | End-of-turn delay against B2 | Twenty complete questions, then twenty questions with 1 to 4 s pauses mid-sentence ("what's the torque for the … front caliper bolts"), then fillers ("um", "hang on") | Median end-of-turn delay (`eot=` in `[Turn]`) is at most 0.7 s on complete questions. Premature ends on the pause set are at most 3%. Fillers extend the wait. "go ahead" and a tap end the turn at once. Record the numbers for VC-7 and VC-9 |
| 8 | Dictation on the shared engine | Dictate an observation with Bay Mode in standby, then without it. Start a session while dictating. Dictate a note with a Bluetooth headset | Dictation is refused while Bay Mode holds the microphone, as before. Starting a session stops dictation first. Recognition is on-device only. The draft text appears and nothing is sent until it is confirmed |
| 9 | End, sign-out and vehicle switch | During a pending reply: tap End; sign out; switch the confirmed vehicle in Garage | Each ends the session, releases the microphone (the indicator goes off) and drops the late reply. The next start works without relaunching |
| 10 | What is spoken | Ask a covered question, an uncovered one and a filler-only turn | CARVIS speaks only the reply text shown on screen (verbatim, "Simulated data." included), or "It's on screen.", "Sorry, say that again?" or "I couldn't get an answer. The reason is on screen.", plus earcons |
