import Foundation

/// The signature dial's state (Figma "08 · Interaction, motion & sound", V1–V8, plus Ready).
/// Derived only from real voice state, never from the animation: the dial must not imply that the
/// microphone is capturing or that an answer is being checked when it is not.
/// Pure Foundation so it is tested with `swiftc` (ios/Tests/DialStateTests.swift).
enum DialState: Equatable {
    /// No capture at all (light surface, "Microphone off").
    case ready
    /// Bay Mode standby: only local wake-word detection is running.
    case standby
    /// Wake released or tap received; the call and its audio route are being set up.
    case activating
    /// In a call, the technician's turn.
    case listening
    /// In a call, the assistant reported that it is looking up evidence.
    case checking
    /// In a call, the assistant is talking.
    case speaking
    /// In a call, the technician asked CARVIS to wait; the context is kept.
    case waiting
    /// In a call, the technician muted their microphone (M4-6b). End call stays available.
    case muted
    /// No audio is captured; why is in the detail.
    case paused(String?)
    /// The call is being released.
    case ending
    /// Nothing technical was sent; the reason is in the detail. Offline, a lost line, a call that could not connect:
    /// a broken, dimmed ring.
    case unavailable(String?)
    /// CARVIS answered with a fault (the server failed). Never produced by a call; screens choose it from a request's
    /// own error. A fractured ring.
    case error(String?)

    /// What the assistant is doing inside a connected call, as reported by the voice transport.
    enum CallActivity: Equatable {
        case connecting
        case listening
        /// Only when the transport reports a tool call in flight; never inferred from silence.
        case checking
        case speaking
        /// Only when the conversation asked to wait.
        case waiting
        case failed(String)
    }

    /// The one mapping from the conversation machine (and the call transport while in a call).
    static func from(phase: ConversationPhase, activity: CallActivity?, callMuted: Bool = false) -> DialState {
        switch phase {
        case .off:
            return .ready
        case .muted:
            return .paused(nil)
        case .waiting(let reason):
            return .paused(reason)
        case .arming, .listening:
            return .standby
        case .releasingWake, .startingCall, .verifyingRoute:
            return .activating
        case .routeLost(let reason):
            return .unavailable(reason)
        case .endingCall, .shuttingDown:
            return .ending
        case .inCall:
            if callMuted { return .muted }
            switch activity {
            case .listening: return .listening
            case .checking: return .checking
            case .speaking: return .speaking
            case .waiting: return .waiting
            case .failed(let reason): return .unavailable(reason)
            case .connecting, nil: return .activating
            }
        }
    }

    /// Dark (petrol) voice surface while a call is being set up or is live; light otherwise.
    var usesVoiceSurface: Bool {
        switch self {
        case .activating, .listening, .checking, .speaking, .waiting, .muted, .ending: true
        case .ready, .standby, .paused, .unavailable, .error: false
        }
    }

    /// Capture state shown next to the dial. True only when audio can reach the recognizer or the call.
    var microphoneLive: Bool {
        switch self {
        case .standby, .listening, .checking, .speaking, .waiting: true
        case .ready, .activating, .muted, .paused, .ending, .unavailable, .error: false
        }
    }

    var title: String {
        switch self {
        case .ready: "Ready"
        case .standby: "Standby"
        case .activating: "Activating"
        case .listening: "Listening"
        case .checking: "Checking"
        case .speaking: "Speaking"
        case .waiting: "Waiting"
        case .muted: "Muted"
        case .paused: "Paused"
        case .ending: "Ending call"
        case .unavailable: "Unavailable"
        case .error: "Error"
        }
    }

    var detail: String {
        switch self {
        case .ready: "Microphone off"
        case .standby: "Say “Hey CARVIS”"
        case .activating: "Connecting to CARVIS"
        case .listening: "Ask your question"
        case .checking: "Looking for approved evidence"
        case .speaking: "Speak to interrupt"
        case .waiting: "Take your time"
        case .muted: "Your microphone is off. Unmute to talk."
        case .paused(let reason): reason ?? "Microphone off"
        case .ending: "Releasing the call audio"
        case .unavailable(let reason): reason ?? "Connection interrupted"
        case .error(let reason): reason ?? "CARVIS can't be reached"
        }
    }

    var motion: DialMotion {
        switch self {
        case .muted, .paused, .unavailable, .error: .still
        case .ready, .standby: .breathing
        case .activating: .expanding
        case .listening, .speaking: .audio
        case .checking: .sequential
        case .waiting: .breathing
        case .ending: .contracting
        }
    }
}

/// How the dial moves (HCI specification, node 52:1014). Reduced Motion always shows `.still`.
enum DialMotion: Equatable {
    case still
    /// A gentle breath every 2.4 s.
    case breathing
    /// Radial expansion, 180–240 ms.
    case expanding
    /// Ray envelope driven by the real audio level.
    case audio
    /// Gentle sequential segments; no percentage.
    case sequential
    /// Radial contraction, 180–240 ms.
    case contracting

    static let breathPeriod: Double = 2.4
    static let radialDuration: Double = 0.21
    static let attack: Double = 0.07
    static let release: Double = 0.18
    /// Seconds per sequential sweep while checking.
    static let sweepPeriod: Double = 1.6

    func resolved(reduceMotion: Bool) -> DialMotion { reduceMotion ? .still : self }
}

/// Smooths a 0...1 audio level with separate attack and release, so rays follow speech without flicker.
struct AudioEnvelope: Equatable {
    private(set) var level: Double = 0

    mutating func update(target: Double, elapsed: Double) -> Double {
        let goal = min(max(target.isFinite ? target : 0, 0), 1)
        let step = max(elapsed, 0)
        let time = goal > level ? DialMotion.attack : DialMotion.release
        let fraction = time > 0 ? min(step / time, 1) : 1
        level += (goal - level) * fraction
        return level
    }

    mutating func reset() { level = 0 }
}

/// Which controls the Call screen shows. End Call must be reachable whenever a phone call is visible,
/// whatever the dial says (a lost route or a failed agent keeps the call visible until it is ended).
enum CallControls: Equatable {
    /// Mute, Audio, End call.
    case inCall
    /// End call alone, while the call is being set up.
    case endOnly
    /// The line was lost or the call failed but is still visible: Reconnect (a new call, once this one is released)
    /// and End call. Mute and Audio mean nothing without a line, so they are not offered.
    case reconnect
    /// Nothing to press while the call audio is being released.
    case releasing
    /// Start a call (or retry after a failure that has already ended the call).
    case start(retry: Bool)

    static func `for`(state: DialState, callVisible: Bool) -> CallControls {
        if state == .ending { return .releasing }
        if callVisible {
            switch state {
            case .listening, .checking, .speaking, .waiting, .muted: return .inCall
            case .unavailable, .error: return .reconnect
            default: return .endOnly
            }
        }
        if case .unavailable = state { return .start(retry: true) }
        return .start(retry: false)
    }

    var includesEndCall: Bool { self == .inCall || self == .endOnly || self == .reconnect }
}
