import Foundation

/// The session and turn rules of the vendor-free voice loop (ADR-0013 §4, roadmap 15 VC-1), with no audio, network or
/// clock in it, so they are tested with `swiftc` (ios/Tests/VoiceTurnTests.swift). `VoiceTurnEngine` reports what
/// happened and carries out the effects.
///
/// Guarantees:
/// - one turn in flight: a finished turn is submitted under a `TurnTicket` (session generation, turn number);
/// - late replies are discarded (gate A13): a reply is presented only if its ticket is the one pending in the open
///   session. After End, sign-out, a vehicle switch, an interruption or the idle timeout the session is closed, the
///   pending ticket is dropped, and nothing that arrives afterwards is shown or spoken;
/// - every utterance has an ID, and only the current one's completion moves the turn on;
/// - after CARVIS speaks, a follow-up window listens without the wake phrase; after it, the session stays open with
///   its context and the next turn needs the wake phrase or a tap.

/// Session-level timings (seconds). The end-of-turn windows are in `EndOfTurnConfig`.
nonisolated struct VoiceSessionConfig: Equatable, Sendable {
    var endOfTurn = EndOfTurnConfig.initial
    /// Listening without the wake phrase after CARVIS finishes speaking (ADR-0013: initial 10 s).
    var followUpWindow: Double = 10
    /// The session closes after this long without a turn (ADR-0013: initial 5 minutes).
    var idleTimeout: Double = 300
    /// How long a ducked readout waits for the onset to prove to be a genuine interruption.
    var bargeInDecision: Double = 1.5

    static let initial = VoiceSessionConfig()
}

/// One submitted turn: the session generation it belongs to and its number in that session.
nonisolated struct TurnTicket: Hashable, Sendable, CustomStringConvertible {
    let session: Int
    let turn: Int
    var description: String { "\(session).\(turn)" }
}

nonisolated enum VoiceSessionCloseReason: Equatable, Sendable {
    case ended, signedOut, vehicleSwitched, interrupted, idleTimeout, failed(String)
}

/// How the recognizer is used at the moment.
nonisolated enum VoiceListenMode: Equatable, Sendable {
    /// A turn: collect words until the end of turn.
    case turn
    /// The follow-up window: a turn that needs no wake phrase.
    case followUp
    /// Idle: on-device wake-phrase matching only; every other result is dropped unread.
    case wakeOnly
    /// While CARVIS speaks: only speech onset and control words are looked at.
    case bargeIn
}

/// What the development voice should say next.
nonisolated enum VoiceUtterance: Equatable, Sendable {
    /// The reply of this ticket: shown first, then spoken through `ApprovedSpeech.reply`.
    case reply(TurnTicket)
    case phrase(BundledPhrase)
}

/// Short tones (no words). `Earcons` renders them; the thinking tick reuses `ThinkingCue`'s tone.
nonisolated enum Earcon: Equatable, Sendable {
    /// A turn is open: rising two-note cue.
    case listening
    /// The end of turn was accepted: a quiet click.
    case heard
    /// The session closed.
    case end
    /// Something failed: a descending cue.
    case error
}

nonisolated enum VoiceTimer: Equatable, Hashable, Sendable {
    case followUp, idle, bargeIn
}

nonisolated enum VoiceTurnEvent: Equatable, Sendable {
    /// The session's capture is live (route verified): the first turn opens.
    case open
    /// The first words of the current turn were recognized.
    case speechDetected
    /// The end of turn was decided; `hasText` is false when nothing worth sending was said.
    case turnEnded(hasText: Bool)
    /// The wake phrase was recognized while idle.
    case wake
    /// Tap to talk (or to interrupt).
    case tap
    /// The reply of this ticket arrived.
    case replied(TurnTicket)
    /// The submission of this ticket failed; its problem is shown, and a fixed phrase says so.
    case failed(TurnTicket)
    /// The utterance with this ID finished playing or was cancelled.
    case speechFinished(Int)
    /// Speech onset while CARVIS speaks.
    case bargeIn
    /// The onset was a genuine interruption (a control word or at least two words).
    case bargeInConfirmed
    case timerFired(VoiceTimer)
    case close(VoiceSessionCloseReason)
}

nonisolated enum VoiceTurnEffect: Equatable, Sendable {
    case listen(VoiceListenMode)
    case stopListening
    /// Send the finished turn's text to the typed-question transaction under this ticket.
    case submit(TurnTicket)
    /// Show this ticket's reply (or its problem) as the current turn on screen.
    case present(TurnTicket)
    case speak(VoiceUtterance, id: Int)
    case cancelSpeech
    case duck(Bool)
    /// The ducked onset was not a genuine interruption: a protected readout reads a ducked segment that carries a value
    /// again from its start (ADR-0013 §4; `Readout.undock`).
    case onsetDismissed
    case earcon(Earcon)
    /// The thinking tick while a submitted turn waits for its reply.
    case thinking(Bool)
    case startTimer(VoiceTimer, seconds: Double)
    case cancelTimer(VoiceTimer)
    /// The session closed; release the capture.
    case closed(VoiceSessionCloseReason)
}

nonisolated struct VoiceTurnMachine: Equatable, Sendable {
    let config: VoiceSessionConfig
    private(set) var phase: VoiceTurnPhase = .idle
    private(set) var isOpen = false
    /// Increases on every open, so a ticket of an earlier session can never match.
    private(set) var session = 0
    private(set) var turn = 0
    /// The one turn waiting for its reply.
    private(set) var pending: TurnTicket?
    /// The utterance playing now; completions of any other are ignored.
    private(set) var speakingID: Int?
    private var nextUtterance = 0

    init(config: VoiceSessionConfig = .initial) { self.config = config }

    mutating func handle(_ event: VoiceTurnEvent) -> [VoiceTurnEffect] {
        if case .close(let reason) = event { return close(reason) }
        if case .open = event {
            guard !isOpen else { return [] }
            isOpen = true
            session += 1
            turn = 0
            pending = nil
            speakingID = nil
            return openTurn() + [.startTimer(.idle, seconds: config.idleTimeout)]
        }
        guard isOpen else { return [] }   // nothing happens in a closed session, including late replies

        switch event {
        case .open, .close:
            return []

        case .speechDetected:
            switch phase {
            case .listening, .stopped:
                phase = .heard
                return []
            case .followUp:
                phase = .heard
                return [.cancelTimer(.followUp)]
            default:
                return []
            }

        case .turnEnded(let hasText):
            switch phase {
            case .listening, .heard, .followUp, .stopped:
                let spoke = phase == .heard
                guard hasText else {
                    // Only fillers: ask again. Nothing at all: go idle until the wake phrase or a tap.
                    return spoke ? speak(.phrase(.sayAgain)) : goIdle()
                }
                turn += 1
                let ticket = TurnTicket(session: session, turn: turn)
                pending = ticket
                phase = .thinking
                return [.cancelTimer(.followUp), .stopListening, .earcon(.heard), .thinking(true), .submit(ticket),
                        .startTimer(.idle, seconds: config.idleTimeout)]
            default:
                return []
            }

        case .wake:
            guard phase == .idle else { return [] }
            return openTurn() + [.startTimer(.idle, seconds: config.idleTimeout)]

        case .tap:
            switch phase {
            case .idle:
                return openTurn() + [.startTimer(.idle, seconds: config.idleTimeout)]
            case .speaking, .ducked:
                speakingID = nil
                return [.cancelSpeech, .duck(false), .cancelTimer(.bargeIn)] + openTurn()
            default:
                return []
            }

        case .replied(let ticket), .failed(let ticket):
            // A13: only the pending ticket of this open session, and only while it is still awaited.
            guard phase == .thinking, pending == ticket else { return [] }
            pending = nil
            let utterance: VoiceUtterance
            if case .replied = event { utterance = .reply(ticket) } else { utterance = .phrase(.noAnswer) }
            // Shown first, then spoken: the screen always holds the turn whose text is read.
            return [.thinking(false), .present(ticket)] + speak(utterance)

        case .speechFinished(let id):
            guard id == speakingID, phase == .speaking || phase == .ducked else { return [] }
            speakingID = nil
            phase = .followUp
            return [.cancelTimer(.bargeIn), .duck(false), .listen(.followUp),
                    .startTimer(.followUp, seconds: config.followUpWindow)]

        case .bargeIn:
            guard phase == .speaking else { return [] }
            phase = .ducked
            return [.duck(true), .startTimer(.bargeIn, seconds: config.bargeInDecision)]

        case .bargeInConfirmed:
            guard phase == .speaking || phase == .ducked else { return [] }
            speakingID = nil
            phase = .stopped
            return [.cancelSpeech, .duck(false), .cancelTimer(.bargeIn), .listen(.turn)]

        case .timerFired(.bargeIn):
            // The onset was not a genuine interruption: the volume returns.
            guard phase == .ducked else { return [] }
            phase = .speaking
            return [.duck(false), .onsetDismissed]

        case .timerFired(.followUp):
            guard phase == .followUp else { return [] }
            return goIdle()

        case .timerFired(.idle):
            // A turn in progress keeps the session; the idle clock restarts with the next turn.
            guard phase == .idle || phase == .followUp else { return [.startTimer(.idle, seconds: config.idleTimeout)] }
            return close(.idleTimeout)
        }
    }

    private mutating func openTurn() -> [VoiceTurnEffect] {
        phase = .listening
        return [.listen(.turn), .earcon(.listening)]
    }

    private mutating func goIdle() -> [VoiceTurnEffect] {
        phase = .idle
        return [.cancelTimer(.followUp), .listen(.wakeOnly)]
    }

    private mutating func speak(_ utterance: VoiceUtterance) -> [VoiceTurnEffect] {
        nextUtterance += 1
        speakingID = nextUtterance
        phase = .speaking
        return [.listen(.bargeIn), .speak(utterance, id: nextUtterance)]
    }

    private mutating func close(_ reason: VoiceSessionCloseReason) -> [VoiceTurnEffect] {
        guard isOpen else { return [] }
        isOpen = false
        pending = nil
        speakingID = nil
        phase = .idle
        return [.cancelSpeech, .stopListening, .thinking(false), .cancelTimer(.followUp), .cancelTimer(.idle),
                .cancelTimer(.bargeIn), .closed(reason)]
    }
}
