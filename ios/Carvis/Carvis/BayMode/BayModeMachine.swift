import Foundation

/// Bay Mode: foreground, opt-in hands-free activation for one shift (Figma T02, T03, T12; V1, V2, V7;
/// roadmap 15, "Hands-free wake word: feasibility"). The rules only, with no audio, UI or SDK, so they
/// are tested with `swiftc` (ios/Tests/BayModeTests.swift). `BayModeController` reports what happened
/// and carries out the effects.
///
/// Guarantees:
/// - capture runs only in `.standby`, and only while the app is in the foreground;
/// - the background, a locked screen, a lost route, an audio interruption or a phone call pause it, and
///   only the technician resumes it;
/// - a wake (or "Start call") first releases the local capture; only after the release does it hand off
///   to the app's existing call start. Bay Mode never starts the voice provider itself.
nonisolated enum BayModeState: Equatable {
    /// Not enabled for this shift. No capture.
    case off
    /// Local, on-device wake-word detection is running.
    case standby
    /// Wake heard (or Start call): the local capture is being released, then the call is handed off.
    case activating
    /// The call owns the audio. Its own state (ConversationMachine) drives the dial.
    case inCall
    /// On, but a call that Bay Mode did not start still holds the audio. No capture until it is released.
    case waiting
    /// On, but no capture until the technician resumes.
    case paused(BayPauseReason)
}

nonisolated enum BayPauseReason: Equatable {
    case user
    case background
    case screenLocked
    case routeLost
    case interruption
    case phoneCall
    /// The listener could not run (permission, on-device recognition unsupported, no microphone).
    case unavailable(String)
    /// The call start refused or failed before the call appeared.
    case callFailed(String)

    var message: String {
        switch self {
        case .user: "Microphone off"
        case .background: "Paused when CARVIS left the screen"
        case .screenLocked: "Paused when the screen locked"
        case .routeLost: "Paused when the audio route changed"
        case .interruption: "Paused by another audio session"
        case .phoneCall: "Paused during a phone call"
        case .unavailable(let reason), .callFailed(let reason): reason
        }
    }
}

nonisolated enum BayModeEvent: Equatable {
    /// "Enable for this shift" (T02).
    case enable
    /// "End shift", sign-out, workspace change.
    case disable
    /// "Pause Bay Mode" (T03).
    case pause
    /// "Resume Bay Mode" (T12, V7).
    case resume
    case foreground
    case background
    case screenLocked
    case routeLost
    case interruptionBegan
    case phoneCallActive
    case captureFailed(String)
    /// The local recognizer matched the wake phrase.
    case wake
    /// "Start call" in standby (T03, V1): the same path as a wake.
    case startCallTapped
    /// "Cancel" while activating (V2).
    case cancel
    /// The local capture has let go of the microphone.
    case captureReleased
    /// The app's call (any call) now holds the audio.
    case callStarted
    case callStartFailed(String)
    /// The call is fully over and its audio released.
    case callReleased
}

nonisolated enum BayModeEffect: Equatable {
    case startCapture
    case stopCapture
    /// Stop and wait until the microphone is released, then report `.captureReleased`.
    case releaseCapture
    /// Call the app's existing call start. Never the voice provider directly.
    case handOffToCall
    /// Cancel an activation whose hand-off already went out (ends the call the normal way).
    case endCall
}

nonisolated struct BayModeMachine {
    private(set) var state: BayModeState = .off
    /// Fails closed: nothing captures until the app reports that it is in the foreground.
    private(set) var isForeground = false
    /// A call (started here or elsewhere) holds the audio.
    private(set) var callActive = false
    /// Set once per activation, so one wake can never start two calls.
    private var handedOff = false

    var isOn: Bool { state != .off }
    /// The only state in which the microphone may be captured.
    var capturing: Bool { state == .standby }
    /// The screen stays awake only while Bay Mode is on and on screen.
    var keepsScreenAwake: Bool { isOn && isForeground }

    /// The dial for Bay Mode's own states; nil in a call, where the call's state drives the dial.
    var dialState: DialState? {
        switch state {
        case .off: .ready
        case .standby: .standby
        case .activating: .activating
        case .inCall: nil
        case .waiting: .paused("Waiting for the current call to end")
        case .paused(let reason): .paused(reason.message)
        }
    }

    mutating func handle(_ event: BayModeEvent) -> [BayModeEffect] {
        switch event {
        case .foreground:
            isForeground = true
            return []

        case .background:
            isForeground = false
            return suspend(.background)

        case .screenLocked:
            isForeground = false
            return suspend(.screenLocked)

        case .enable:
            // Foreground only: an enable that arrives without the app on screen does nothing.
            guard state == .off, isForeground else { return [] }
            return arm()

        case .disable:
            let effects = stopEffects()
            state = .off
            handedOff = false
            return effects

        case .pause:
            return suspend(.user)

        case .resume:
            guard case .paused = state, isForeground else { return [] }
            return arm()

        case .routeLost:
            return suspend(.routeLost)

        case .interruptionBegan:
            return suspend(.interruption)

        case .phoneCallActive:
            return suspend(.phoneCall)

        case .captureFailed(let reason):
            guard state == .standby else { return [] }
            state = .paused(.unavailable(reason))
            return [.stopCapture]

        case .wake, .startCallTapped:
            // Only from standby: a late recognizer result in any other state is ignored.
            guard state == .standby, isForeground else { return [] }
            state = .activating
            handedOff = false
            return [.releaseCapture]

        case .cancel:
            guard state == .activating else { return [] }
            let effects: [BayModeEffect] = handedOff ? [.endCall] : []
            state = .paused(.user)
            handedOff = false
            return effects

        case .captureReleased:
            // The hand-off happens only from activating, only once, and only in the foreground.
            guard state == .activating, !handedOff, isForeground else { return [] }
            handedOff = true
            return [.handOffToCall]

        case .callStarted:
            callActive = true
            switch state {
            case .standby:
                // A call started elsewhere (for example Call tab, glasses): let go of the microphone.
                state = .inCall
                return [.stopCapture]
            case .activating, .waiting:
                state = .inCall
                handedOff = false
                return []
            case .off, .inCall, .paused:
                return []
            }

        case .callStartFailed(let reason):
            guard state == .activating else { return [] }
            state = .paused(.callFailed(reason))
            handedOff = false
            return []

        case .callReleased:
            callActive = false
            switch state {
            case .inCall, .waiting:
                // Listening resumes only after the call has completely released the audio.
                guard isForeground else {
                    state = .paused(.background)
                    return []
                }
                state = .standby
                return [.startCapture]
            default:
                return []
            }
        }
    }

    /// Standby, or waiting when a call still holds the audio.
    private mutating func arm() -> [BayModeEffect] {
        handedOff = false
        if callActive {
            state = .waiting
            return []
        }
        state = .standby
        return [.startCapture]
    }

    /// Pause from any on state. A call keeps running (it has its own rules); only Bay Mode's capture stops.
    private mutating func suspend(_ reason: BayPauseReason) -> [BayModeEffect] {
        switch state {
        case .off:
            return []
        case .paused:
            // Keep the first reason unless the technician paused explicitly.
            if reason == .user { state = .paused(.user) }
            return []
        default:
            let effects = stopEffects()
            state = .paused(reason)
            handedOff = false
            return effects
        }
    }

    private func stopEffects() -> [BayModeEffect] {
        state == .standby ? [.stopCapture] : []
    }
}

/// Decides, one recognizer result at a time, whether the wake phrase was said. The text is evaluated and
/// dropped: only the time the utterance began (and of the last wake) is kept. Uses `WakePhraseMatcher`'s
/// rule: the phrase must start the utterance, so "I said hey CARVIS" in conversation does not wake it.
/// Main-actor isolated like `WakePhraseMatcher`; only the listener uses it.
struct BayWakeGate {
    static let cooldown = 2.0
    private var lastWake: Double?
    /// When the current utterance produced its first word.
    private(set) var utteranceStartedAt: Double?

    /// A new utterance begins (the recognizer was restarted).
    mutating func newUtterance() { utteranceStartedAt = nil }

    /// Returns the seconds from the first word of the utterance to this wake, or nil if this is not a wake.
    mutating func evaluate(_ text: String, now: Double) -> Double? {
        let words = text.lowercased().split { !$0.isLetter && !$0.isNumber }
        guard !words.isEmpty else { return nil }
        if utteranceStartedAt == nil { utteranceStartedAt = now }
        guard WakePhraseMatcher.wakeGreeting(in: words) != nil else { return nil }
        if let lastWake, now - lastWake < Self.cooldown { return nil }
        lastWake = now
        return now - (utteranceStartedAt ?? now)
    }
}

/// Who is holding the screen awake. The idle timer is disabled while any claim is held, and the system
/// value is written only when that changes, so Bay Mode turning off never ends the harness's soak.
nonisolated struct KeepAwakeClaims {
    enum Claim: Hashable { case bayMode, harness }
    private var held: Set<Claim> = []

    var keepsAwake: Bool { !held.isEmpty }

    /// Returns the new keep-awake value when it changed, nil when nothing needs writing.
    mutating func set(_ claim: Claim, _ on: Bool) -> Bool? {
        let before = keepsAwake
        if on { held.insert(claim) } else { held.remove(claim) }
        return keepsAwake == before ? nil : keepsAwake
    }
}

/// Starts the capture one attempt at a time and abandons an attempt that was stopped while it waited.
/// Starting takes several awaits (permissions, the audio session); a stop during any of them invalidates
/// the attempt, and the remaining steps do not run, so a stopped start never installs a second tap or
/// captures after the machine left standby.
@MainActor
final class CaptureStarter {
    private(set) var generation = 0
    private var starting = false
    private var waiters: [CheckedContinuation<Void, Never>] = []

    /// A stop: any attempt in progress is abandoned before its next step.
    func invalidate() { generation += 1 }

    /// Runs `steps` in order, after any earlier attempt has finished. Returns false, having skipped the
    /// remaining steps, if `invalidate()` was called once the attempt was requested, including while it
    /// waited for an earlier attempt (start, stop, start, stop never runs the second start).
    func run(_ steps: [() async throws -> Void]) async throws -> Bool {
        let attempt = generation
        while starting {
            await withCheckedContinuation { waiters.append($0) }
        }
        starting = true
        defer {
            starting = false
            let waiting = waiters
            waiters = []
            waiting.forEach { $0.resume() }
        }
        for step in steps {
            guard attempt == generation else { return false }
            try await step()
        }
        return attempt == generation
    }
}
