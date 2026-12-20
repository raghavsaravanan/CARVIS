import Foundation

/// swiftc ConversationMachine.swift DialState.swift WakePhraseMatcher.swift BayModeMachine.swift
///        WakeFeasibility.swift this file
@main
struct BayModeTests {
    static var checks = 0

    static func check(_ value: Bool, _ description: String) {
        precondition(value, description)
        checks += 1
    }

    /// A machine that is on screen and in standby.
    static func standby() -> BayModeMachine {
        var machine = BayModeMachine()
        _ = machine.handle(.foreground)
        check(machine.handle(.enable) == [.startCapture], "enable in the foreground starts capture")
        return machine
    }

    static func main() async {
        machineRules()
        foregroundOnly()
        pauses()
        handOff()
        callsElsewhere()
        captureOnlyInStandby()
        bayModeSourceNeverStartsTheProvider()
        wakeGate()
        guidedRun()
        verdicts()
        keepAwakeClaims()
        await captureStarter()
        print("\(checks) Bay Mode checks passed")
    }

    // MARK: States and the dial

    static func machineRules() {
        var machine = BayModeMachine()
        check(machine.state == .off && !machine.capturing, "starts off, no capture")
        check(machine.dialState == .ready, "off is the ready dial (microphone off)")
        check(!machine.keepsScreenAwake, "screen sleeps normally when off")

        machine = standby()
        check(machine.state == .standby && machine.capturing, "standby captures")
        check(machine.dialState == .standby, "standby is the standby dial (V1)")
        check(machine.keepsScreenAwake, "screen stays awake while on and on screen")
        check(machine.handle(.enable) == [], "enabling twice does nothing")

        check(machine.handle(.pause) == [.stopCapture], "pause stops capture")
        check(machine.state == .paused(.user) && machine.dialState == .paused("Microphone off"), "paused dial (V7)")
        check(!machine.capturing, "no capture while paused")
        check(machine.handle(.resume) == [.startCapture] && machine.state == .standby, "resume re-arms")

        check(machine.handle(.disable) == [.stopCapture] && machine.state == .off, "off duty stops capture")
        check(!machine.keepsScreenAwake, "screen may sleep after off duty")
        check(machine.handle(.resume) == [], "resume after off duty does nothing")
        check(machine.handle(.wake) == [], "a late wake after off duty does nothing")

        machine = standby()
        _ = machine.handle(.wake)
        check(machine.dialState == .activating, "activating dial (V2)")
        _ = machine.handle(.captureReleased)
        _ = machine.handle(.callStarted)
        check(machine.state == .inCall && machine.dialState == nil, "in a call the call drives the dial")

        machine = standby()
        check(machine.handle(.captureFailed("Allow speech recognition")) == [.stopCapture], "failure stops capture")
        check(machine.state == .paused(.unavailable("Allow speech recognition")), "failure pauses with its reason")
        check(machine.dialState == .paused("Allow speech recognition"), "the reason is shown")
    }

    // MARK: Foreground only

    static func foregroundOnly() {
        var machine = BayModeMachine()
        check(machine.handle(.enable) == [] && machine.state == .off, "no enable before the app reports foreground")
        _ = machine.handle(.foreground)
        _ = machine.handle(.background)
        check(machine.handle(.enable) == [] && machine.state == .off, "no enable in the background")

        machine = standby()
        _ = machine.handle(.pause)
        _ = machine.handle(.background)
        check(machine.handle(.resume) == [] && !machine.capturing, "no resume in the background")
        _ = machine.handle(.foreground)
        check(machine.state == .paused(.user), "returning to the foreground does not resume by itself")
        check(machine.handle(.resume) == [.startCapture], "the technician resumes")

        machine = standby()
        _ = machine.handle(.background)
        check(!machine.keepsScreenAwake, "the idle timer is not held in the background")
        check(machine.handle(.startCallTapped) == [], "no activation in the background")
    }

    // MARK: Pauses

    static func pauses() {
        let causes: [(BayModeEvent, BayPauseReason)] = [
            (.background, .background), (.screenLocked, .screenLocked), (.routeLost, .routeLost),
            (.interruptionBegan, .interruption), (.phoneCallActive, .phoneCall),
        ]
        for (event, reason) in causes {
            var machine = standby()
            check(machine.handle(event) == [.stopCapture], "\(event) stops capture")
            check(machine.state == .paused(reason) && !machine.capturing, "\(event) pauses")
            _ = machine.handle(.foreground)
            check(machine.state == .paused(reason), "\(event) stays paused until resumed")

            // While activating, the capture is already being released; the hand-off must not follow.
            machine = standby()
            _ = machine.handle(.wake)
            _ = machine.handle(event)
            _ = machine.handle(.foreground)
            check(machine.handle(.captureReleased) == [], "\(event) while activating cancels the hand-off")

            // In a call, Bay Mode pauses; the call follows its own rules and Bay Mode does not re-arm after it.
            machine = standby()
            _ = machine.handle(.wake)
            _ = machine.handle(.captureReleased)
            _ = machine.handle(.callStarted)
            check(machine.handle(event) == [], "\(event) in a call changes no audio here")
            _ = machine.handle(.foreground)
            check(machine.handle(.callReleased) == [] && machine.state == .paused(reason),
                  "\(event) in a call: no re-arm after the call")
        }
        // A phone call that began during the app's own call: the controller reports it when the call
        // releases (BayModeController.callChanged), and Bay Mode stays paused instead of re-arming.
        var duringCall = standby()
        _ = duringCall.handle(.callStarted)
        _ = duringCall.handle(.phoneCallActive)
        check(duringCall.handle(.callReleased) == [] && duringCall.state == .paused(.phoneCall) && !duringCall.capturing,
              "a phone call still active when the app's call releases keeps Bay Mode paused")

        var machine = standby()
        _ = machine.handle(.routeLost)
        _ = machine.handle(.pause)
        check(machine.state == .paused(.user), "an explicit pause replaces an automatic one")
        _ = machine.handle(.interruptionBegan)
        check(machine.state == .paused(.user), "a later automatic pause keeps the explicit one")
    }

    // MARK: Hand-off to the existing call start

    static func handOff() {
        for trigger in [BayModeEvent.wake, .startCallTapped] {
            var machine = standby()
            check(machine.handle(trigger) == [.releaseCapture], "\(trigger) releases the capture first")
            check(machine.state == .activating && !machine.capturing, "\(trigger): no capture while activating")
            check(machine.handle(.wake) == [] && machine.handle(.startCallTapped) == [], "a second wake does nothing")
            check(machine.handle(.captureReleased) == [.handOffToCall], "hand-off only after the release")
            check(machine.handle(.captureReleased) == [], "one release, one hand-off")
            check(machine.handle(.callStarted) == [] && machine.state == .inCall, "the call takes over")
            check(machine.handle(.wake) == [], "no wake in a call")
            check(machine.handle(.callReleased) == [.startCapture] && machine.state == .standby,
                  "standby resumes only after the call released the audio")
        }

        var machine = BayModeMachine()
        _ = machine.handle(.foreground)
        check(machine.handle(.captureReleased) == [], "no hand-off when off")
        check(machine.handle(.startCallTapped) == [], "no start call when off")

        machine = standby()
        _ = machine.handle(.wake)
        _ = machine.handle(.captureReleased)
        check(machine.handle(.callStartFailed("Add your car first.")) == [], "a refused start needs no audio change")
        check(machine.state == .paused(.callFailed("Add your car first.")), "a refused start pauses with its reason")
        check(machine.handle(.captureReleased) == [], "no retry of the call start")

        machine = standby()
        _ = machine.handle(.wake)
        check(machine.handle(.cancel) == [] && machine.state == .paused(.user), "cancel before the hand-off")
        check(machine.handle(.captureReleased) == [], "a cancelled activation never hands off")

        machine = standby()
        _ = machine.handle(.wake)
        _ = machine.handle(.captureReleased)
        check(machine.handle(.cancel) == [.endCall], "cancel after the hand-off ends the call the normal way")

        machine = standby()
        _ = machine.handle(.pause)
        check(machine.handle(.captureReleased) == [], "no hand-off from paused")
        machine = standby()
        check(machine.handle(.captureReleased) == [], "no hand-off from standby without a wake")
    }

    // MARK: Calls Bay Mode did not start

    static func callsElsewhere() {
        var machine = standby()
        check(machine.handle(.callStarted) == [.stopCapture] && machine.state == .inCall,
              "a call started elsewhere takes the microphone from standby")
        check(machine.handle(.callReleased) == [.startCapture], "and standby returns after it")

        machine = standby()
        _ = machine.handle(.pause)
        _ = machine.handle(.callStarted)
        check(machine.handle(.resume) == [] && machine.state == .waiting, "resume while a call holds audio waits")
        check(!machine.capturing && machine.dialState == .paused("Waiting for the current call to end"),
              "waiting does not capture or claim to")
        check(machine.handle(.wake) == [], "no wake while waiting")
        check(machine.handle(.callReleased) == [.startCapture] && machine.state == .standby, "then standby")

        machine = BayModeMachine()
        _ = machine.handle(.foreground)
        _ = machine.handle(.callStarted)
        check(machine.handle(.enable) == [] && machine.state == .waiting, "enable during a call waits")
        _ = machine.handle(.background)
        check(machine.state == .paused(.background), "waiting pauses in the background")
        check(machine.handle(.callReleased) == [] && !machine.capturing, "and does not capture after the call")
    }

    // MARK: Capture only in standby (random sequences)

    static func captureOnlyInStandby() {
        let events: [BayModeEvent] = [
            .enable, .disable, .pause, .resume, .foreground, .background, .screenLocked, .routeLost,
            .interruptionBegan, .phoneCallActive, .captureFailed("x"), .wake, .startCallTapped, .cancel,
            .captureReleased, .callStarted, .callStartFailed("y"), .callReleased,
        ]
        var generator = SplitMix(seed: 0xBA7)
        for _ in 0..<4000 {
            var machine = BayModeMachine()
            var capturing = false
            var releasing = false
            for _ in 0..<40 {
                let event = events[Int(generator.next() % UInt64(events.count))]
                let effects = machine.handle(event)
                for effect in effects {
                    switch effect {
                    case .startCapture:
                        check(!capturing, "capture is never started twice")
                        capturing = true
                    case .stopCapture:
                        capturing = false
                    case .releaseCapture:
                        capturing = false
                        releasing = true
                    case .handOffToCall:
                        check(event == .captureReleased && releasing, "hand-off only after the capture was released")
                        check(!capturing, "never a call while capturing")
                    case .endCall:
                        break
                    }
                }
                if event == .captureReleased { releasing = false }
                check(capturing == machine.capturing, "the capture runs exactly when the machine says: \(event)")
                if capturing {
                    check(machine.state == .standby && machine.isForeground, "capture only in standby, in the foreground")
                }
                if !machine.isForeground { check(!capturing, "no capture in the background") }
            }
        }
    }

    /// Bay Mode hands off to the app's call start; it never talks to the voice provider or the session.
    static func bayModeSourceNeverStartsTheProvider() {
        let directory = "ios/Carvis/Carvis/BayMode"
        guard let names = try? FileManager.default.contentsOfDirectory(atPath: directory) else {
            check(false, "run from the repository root so \(directory) can be read")
            return
        }
        let forbidden = ["Vapi", "VoiceSessionController", "voiceSession", ".start(backend", "ConversationMachine("]
        for name in names where name.hasSuffix(".swift") {
            let source = (try? String(contentsOfFile: "\(directory)/\(name)", encoding: .utf8)) ?? ""
            check(!source.isEmpty, "read \(name)")
            for word in forbidden {
                check(!source.contains(word), "\(name) must not reference \(word)")
            }
        }
        let controller = (try? String(contentsOfFile: "\(directory)/BayModeController.swift", encoding: .utf8)) ?? ""
        check(controller.contains("startPhoneConversation()"), "the hand-off is the existing call start")
        let listener = (try? String(contentsOfFile: "\(directory)/BayWakeListener.swift", encoding: .utf8)) ?? ""
        check(listener.contains("requiresOnDeviceRecognition = true"), "recognition is on-device only")
        check(listener.contains("supportsOnDeviceRecognition"), "unsupported on-device recognition fails closed")
        check(!listener.contains("print("), "the listener logs nothing it hears")
        // Releasing the shared session never happens while a call owns the audio (as VoiceListener.stop()), nor while
        // the other local capture holds the microphone claim. Since VC-1 the listener and dictation's recognizer give
        // the shared engine's tap back (`VoiceAudioEngine`), and the engine applies the rule for each local claim
        // before it deactivates the session.
        let recognizer = (try? String(contentsOfFile: "ios/Carvis/Carvis/Jobs/DictationRecognizer.swift",
                                      encoding: .utf8)) ?? ""
        let engine = (try? String(contentsOfFile: "ios/Carvis/Carvis/Voice/VoiceAudioEngine.swift", encoding: .utf8)) ?? ""
        if let range = engine.range(of: "private func deactivateSession(after who: AudioClaimant) {") {
            let body = engine[range.upperBound...].prefix(900)
            let deactivateAt = body.range(of: "setActive(false")
            for user in ["bayMode", "dictation"] {
                let guardAt = body.range(of: "guard !AudioOwnership.conversationOwnsAudio, "
                    + "LocalMicrophone.claims.mayDeactivateSession(.\(user)) else { return }")
                check(guardAt != nil && deactivateAt != nil && guardAt!.lowerBound < deactivateAt!.lowerBound,
                      "the shared engine checks call ownership and the \(user) claim before deactivating the session")
            }
            check(body.range(of: "guard claims.holder == nil else { return }").map { $0.lowerBound < deactivateAt!.lowerBound }
                  == true, "never while another claimant holds the tap")
        } else {
            check(false, "the shared engine has deactivateSession(after:)")
        }
        check(engine.components(separatedBy: "setActive(false").count - 1 == 1,
              "the shared engine deactivates the session only in its guarded place")
        for (name, source, claim) in [("listener", listener, "wake"), ("recognizer", recognizer, "dictation")] {
            check(!source.contains("setActive(") && !source.contains("AVAudioEngine()"),
                  "the \(name) has no session or engine of its own (VC-1: the shared engine's tap)")
            check(source.contains("audio.acquire(.\(claim)") && source.contains("audio.release(.\(claim))"),
                  "the \(name) claims and releases the \(claim) tap")
            check(source.contains("requiresOnDeviceRecognition = true"), "the \(name) recognizes on the device only")
        }
        check(listener.contains("audio.releaseAndWait(.wake)"), "Bay Mode's hand-off waits for the release")
        let harness = (try? String(contentsOfFile: "\(directory)/WakeFeasibilityHarness.swift", encoding: .utf8)) ?? ""
        check(!harness.contains("isIdleTimerDisabled") && !controller.contains("isIdleTimerDisabled = machine"),
              "only ScreenAwake writes the idle timer")
    }

    // MARK: Wake gate

    static func wakeGate() {
        var gate = BayWakeGate()
        check(gate.evaluate("", now: 0) == nil && gate.utteranceStartedAt == nil, "silence starts no utterance")
        check(gate.evaluate("hey", now: 1) == nil && gate.utteranceStartedAt == 1, "first word starts the utterance")
        check(abs((gate.evaluate("Hey CARVIS", now: 1.6) ?? -1) - 0.6) < 1e-9, "wake, with its detection time")
        check(gate.evaluate("Hey CARVIS what's", now: 2) == nil, "cooldown")
        gate.newUtterance()
        check(gate.evaluate("I said hey carvis", now: 10) == nil, "the phrase must start the utterance")
        gate.newUtterance()
        check(gate.evaluate("Hi Jarvis", now: 20) == 0, "near misses count, as in WakePhraseMatcher")
        gate.newUtterance()
        check(gate.evaluate("hey car vis", now: 30) == 0, "split name")
        gate.newUtterance()
        check(gate.evaluate("hey there", now: 40) == nil, "other greetings do not")
    }

    // MARK: Guided missed-wake run

    static func guidedRun() {
        var run = GuidedWakeRun(trialCount: 3, window: 5)
        check(run.heardWake(now: 0) == nil, "a wake before any prompt counts for nothing")
        check(run.prompt(now: 0) == 1 && run.prompt(now: 0.5) == nil, "one prompt at a time")
        check(run.tick(now: 5) == nil, "window still open")
        check(run.heardWake(now: 4) == 1 && run.results == [true], "heard inside the window")
        check(run.heardWake(now: 4.5) == nil, "a second wake does not count twice")
        _ = run.prompt(now: 10)
        check(run.tick(now: 15.1) == 2 && run.results == [true, false], "a closed window is a miss")
        check(run.heardWake(now: 15.2) == nil, "a late wake does not rescue the miss")
        _ = run.prompt(now: 20)
        _ = run.heardWake(now: 21)
        check(run.isFinished && run.prompt(now: 30) == nil, "finished after N trials")
    }

    // MARK: Verdicts against the initial thresholds

    static func verdicts() {
        check(WakeThresholds.maxFalseWakesPerHour == 1 && WakeThresholds.maxMissedFraction == 0.10
              && WakeThresholds.maxWakeToListeningSeconds == 1.5 && WakeThresholds.maxBatteryPercentPerHour == 8,
              "the roadmap's initial thresholds")
        check(WakeThresholds.label == "Initial threshold", "labelled as initial thresholds")

        var results = WakeFeasibilityResults()
        check(results.falseWakeVerdict == .insufficient("soak under one hour"), "no soak, no verdict")
        results.soakSeconds = 600
        results.falseWakes = 2
        check(results.falseWakeVerdict == .fail, "two false wakes fail even a short soak")
        results.soakSeconds = 7200
        check(results.falseWakesPerHour == 1 && results.falseWakeVerdict == .pass, "two in two hours meets 1 per hour")
        results.falseWakes = 3
        check(results.falseWakeVerdict == .fail, "three in two hours misses")

        results.trials = Array(repeating: true, count: 18) + [false, false]
        check(results.missedFraction == 0.1 && results.missedVerdict == .pass, "10 % missed meets")
        results.trials.append(false)
        check(results.missedVerdict == .fail, "over 10 % misses")
        results.trials = [true]
        check(results.missedVerdict == .insufficient("1 of 20 trials"), "too few trials")

        check(results.latencyVerdict != .pass, "no live activations, no latency verdict")
        results.wakeToListeningSeconds = Array(repeating: 1.2, count: 9) + [2.0]
        check(WakeFeasibilityResults.p90([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]) == 9, "nearest-rank p90")
        check(results.latencyVerdict == .pass, "p90 within 1.5 s")
        results.wakeToListeningSeconds = Array(repeating: 1.2, count: 8) + [2.0, 2.0]
        check(results.latencyVerdict == .fail, "p90 over 1.5 s")

        results.batteryStartPercent = 90
        results.batteryEndPercent = 86
        results.batterySeconds = 3600
        check(results.batteryPercentPerHour == 4 && results.batteryVerdict == .pass, "4 % per hour meets 8 %")
        results.batteryEndPercent = 80
        check(results.batteryVerdict == .fail, "10 % per hour misses")
        results.chargedDuringRun = true
        check(results.batteryVerdict != .pass && results.batteryVerdict != .fail, "charging voids the battery figure")
        results.chargedDuringRun = false
        results.batterySeconds = 600
        check(results.batteryVerdict == .insufficient("under 30 minutes on battery"), "short battery run")

        check(results.routeVerdict == .insufficient("no route change yet"), "no route change")
        results.routeChanges = 2
        results.routeRecoveries = [0.4, 0.6]
        check(results.routeVerdict == .pass, "every change recovered")
        results.routeFailures = 1
        check(results.routeVerdict == .fail, "a change that did not recover")

        results.events = [FeasibilityEvent(at: 0, kind: .runStarted("soak")),
                          FeasibilityEvent(at: 12.5, kind: .routeChange(reason: "old device unavailable", input: "Bluetooth headset")),
                          FeasibilityEvent(at: 13, kind: .mark(.airTools))]
        let summary = results.summary(device: "iPhone", system: "iOS 26", startedAt: "10:00")
        check(summary.contains("Initial threshold: at most 1.00 per hour"), "summary shows the threshold")
        check(summary.contains("12.50  route change: old device unavailable, input Bluetooth headset"), "summary has events")
        check(summary.contains("tester: Air tools running"), "summary has tester marks")
        check(!summary.lowercased().contains("transcript:"), "no transcript in the summary")
    }
}

extension BayModeTests {
    // MARK: Keep-awake claims

    static func keepAwakeClaims() {
        var claims = KeepAwakeClaims()
        check(!claims.keepsAwake, "nobody holds the screen at first")
        check(claims.set(.harness, true) == true, "the harness soak keeps the screen awake")
        check(claims.set(.bayMode, false) == nil, "Bay Mode being off writes nothing while the harness runs")
        check(claims.set(.bayMode, false) == nil, "repeated events write nothing")
        check(claims.set(.bayMode, true) == nil && claims.keepsAwake, "a second claim changes nothing")
        check(claims.set(.harness, false) == nil && claims.keepsAwake, "Bay Mode still holds it")
        check(claims.set(.bayMode, false) == false && !claims.keepsAwake, "the last release lets it sleep")
    }

    // MARK: One capture start at a time, abandoned when stopped

    @MainActor
    static func captureStarter() async {
        let starter = CaptureStarter()
        var log: [String] = []
        var completed = (try? await starter.run([{ log.append("a") }, { log.append("b") }])) ?? false
        check(completed && log == ["a", "b"], "an uninterrupted start runs every step")

        // A stop during an await abandons the remaining steps (no second tap, no capture after a pause).
        log = []
        completed = (try? await starter.run([
            { log.append("permission") },
            { starter.invalidate(); log.append("session") },
            { log.append("tap") },
        ])) ?? true
        check(!completed && log == ["permission", "session"], "a stopped start skips its remaining steps")

        // A stop after the last step still reports the start as abandoned, so the caller tears it down.
        completed = (try? await starter.run([{ starter.invalidate() }])) ?? true
        check(!completed, "a start stopped during its last step is not reported as started")

        // Two starts never interleave: the second waits for the first to finish.
        log = []
        let first = Task { @MainActor in
            try? await starter.run([
                { log.append("first: begin"); try? await Task.sleep(for: .milliseconds(30)) },
                { log.append("first: tap") },
            ])
        }
        await Task.yield()
        let second = Task { @MainActor in
            try? await starter.run([{ log.append("second: begin") }, { log.append("second: tap") }])
        }
        _ = await first.value
        _ = await second.value
        check(log == ["first: begin", "first: tap", "second: begin", "second: tap"], "starts run one at a time: \(log)")

        // A pause and resume during a pending start: the pending one is abandoned, the new one runs.
        log = []
        let pending = Task { @MainActor in
            try? await starter.run([
                { log.append("old: permission"); try? await Task.sleep(for: .milliseconds(30)) },
                { log.append("old: tap") },
            ])
        }
        await Task.yield()
        starter.invalidate()   // pause
        let resumed = Task { @MainActor in try? await starter.run([{ log.append("new: tap") }]) }
        check(await pending.value == false, "the pending start is abandoned")
        check(await resumed.value == true, "the resumed start runs")
        check(log == ["old: permission", "new: tap"], "exactly one tap after pause and resume: \(log)")

        // Start, stop, start, stop: the second start was superseded while it waited for the first, so it never
        // begins capture (it reads its attempt before waiting, not after).
        log = []
        let running = Task { @MainActor in
            try? await starter.run([
                { log.append("first: begin"); try? await Task.sleep(for: .milliseconds(30)) },
                { log.append("first: tap") },
            ])
        }
        await Task.yield()
        starter.invalidate()   // stop
        let superseded = Task { @MainActor in
            try? await starter.run([{ log.append("second: begin") }, { log.append("second: tap") }])
        }
        await Task.yield()
        starter.invalidate()   // stop again, while the second start still waits
        check(await running.value == false, "the first start is abandoned by the stop")
        check(await superseded.value == false, "a start stopped while it waited is abandoned")
        check(log == ["first: begin"], "a superseded start never begins capture: \(log)")
        check((try? await starter.run([{ log.append("third: tap") }])) == true && log.last == "third: tap",
              "the next start after the stops runs")

        struct Refused: Error {}
        do {
            _ = try await starter.run([{ throw Refused() }, { log.append("never") }])
            check(false, "a failing step throws")
        } catch {
            check(error is Refused && !log.contains("never"), "a failing step stops the start")
        }
        check((try? await starter.run([{}])) == true, "a failed start does not block the next one")
    }
}

/// Deterministic random numbers, so a failure is reproducible.
struct SplitMix {
    var state: UInt64
    init(seed: UInt64) { state = seed }
    mutating func next() -> UInt64 {
        state &+= 0x9E37_79B9_7F4A_7C15
        var z = state
        z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE5_E9B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        return z ^ (z >> 31)
    }
}
