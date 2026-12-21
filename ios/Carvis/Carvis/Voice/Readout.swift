import Foundation

/// The delivery of one protected readout (ADR-0013 §4; VC-3): which segment is being read, what a duck overlapped,
/// where a genuine interruption stopped it, and what that leaves unheard. Pure, so the rules are tested with `swiftc`
/// (ios/Tests/VoiceTurnTests.swift); `VoiceTurnEngine` reports the player's progress and acts on the answers.
///
/// - Duck, then decide: on speech onset the readout ducks; it stops only on a genuine interruption.
/// - If the onset was not genuine and the duck overlapped a segment that carries a value (a number, unit, symbol or code),
///   that segment is read again from its start (`undock`).
/// - After a stop, every segment from the first one the duck overlapped (or the stopped one) to the end is unheard. The
///   delivery is "interrupted at segment k of n", and whether an unheard segment is a warning (or caution) is recorded.
/// - "Continue" resumes at the start of the stopped segment, or at the first unheard warning if that comes earlier;
///   "repeat" reads from the start. Either only after the server's evaluation is unchanged (`Replay.start`).
nonisolated struct Readout: Equatable, Sendable {
    nonisolated enum Delivery: Equatable, Sendable {
        case reading
        case complete
        /// Stopped during segment `segment` (0-based) of `of`; `unheardWarning`: a warning or caution was not heard.
        case interrupted(segment: Int, of: Int, unheardWarning: Bool)
    }

    let segments: [SpeechSegment]
    /// The segment being read now.
    private(set) var current: Int
    /// The first segment the current duck overlapped; nil while not ducked.
    private(set) var duckedFrom: Int?
    private(set) var delivery: Delivery = .reading
    /// After a stop: the first segment that was not heard in full at normal volume.
    private(set) var unheardFrom: Int?

    init(segments: [SpeechSegment], start: Int = 0) {
        self.segments = segments
        current = min(max(start, 0), max(segments.count - 1, 0))
    }

    var isReading: Bool { delivery == .reading }

    /// The player started segment `index`.
    mutating func reached(_ index: Int) {
        guard isReading else { return }
        current = min(max(index, 0), max(segments.count - 1, 0))
    }

    /// Speech onset: the readout ducks from the current segment.
    mutating func duck() {
        guard isReading, duckedFrom == nil else { return }
        duckedFrom = current
    }

    /// The onset was not genuine: the volume returns. The segment to read again from its start, if the duck overlapped
    /// one that carries a value; nil to carry on.
    mutating func undock() -> Int? {
        guard isReading, let from = duckedFrom else { return nil }
        duckedFrom = nil
        return (from...current).first { segments[$0].values }
    }

    /// A genuine interruption (a control word, two words, a tap, End).
    mutating func stop() {
        guard isReading, !segments.isEmpty else { return }
        let from = min(duckedFrom ?? current, current)
        unheardFrom = from
        duckedFrom = nil
        delivery = .interrupted(segment: current, of: segments.count,
                                unheardWarning: segments[from...].contains { $0.kind.isWarning })
    }

    mutating func complete() {
        guard isReading else { return }
        duckedFrom = nil
        delivery = .complete
    }

    var hasUnheardWarning: Bool {
        if case .interrupted(_, _, let warning) = delivery { warning } else { false }
    }

    /// Where "continue" resumes: the stopped segment's start, or the first unheard warning before it.
    var resumeIndex: Int {
        guard case .interrupted(let segment, _, _) = delivery else { return 0 }
        let from = unheardFrom ?? segment
        return (from..<segment).first { segments[$0].kind.isWarning } ?? segment
    }
}

/// "Repeat" and "continue" (protocol 13 §5 "Repeats", case 29): the app sends the interrupted utterance again with its
/// own key; the server runs the answer transaction again. The stored text is read only if the new ticket is for the same
/// turn and the same spoken text; otherwise the new reply is read in full when it is a refusal, and never when it would
/// be another answer.
nonisolated enum Replay: Equatable, Sendable {
    case repeatAll
    case resume

    /// The segment to start reading from, or nil: nothing of the new reply may be read.
    static func start(_ mode: Replay, original: VerifiedReadout, interrupted: Readout?, new: VerifiedReadout) -> Int? {
        let unchanged = new.kind == "answer" && original.kind == "answer" && new.turnID == original.turnID
            && new.spokenSHA256 == original.spokenSHA256 && new.segments == original.segments
        if unchanged {
            switch mode {
            case .repeatAll: return 0
            case .resume: return interrupted?.resumeIndex ?? 0
            }
        }
        // Changed: the new refusal (or `unverified`) in full; an answer that is not the stored one is never read.
        return new.status == "answered" ? nil : 0
    }
}

/// ADR-0013 §4 step 4 (A10): a safety warning is never truncated silently. After a readout stops with a warning
/// unheard, the reviewed notice is owed, and it is said before anything else CARVIS says next, unless what comes next
/// reads that warning (a repeat, or a continue that resumes at or before it). It is owed once per interruption.
nonisolated struct WarningNotice: Equatable, Sendable {
    private(set) var owed = false
    /// The interrupted readout's turn and its first unheard warning.
    private(set) var turnID: String?
    private(set) var warningAt: Int?

    mutating func interrupted(_ readout: Readout, turnID: String?) {
        guard readout.hasUnheardWarning else { return }
        owed = true
        self.turnID = turnID
        let from = readout.unheardFrom ?? 0
        warningAt = (from..<readout.segments.count).first { readout.segments[$0].kind.isWarning }
    }

    /// Whether the notice must be said before `next`: nil for a phrase, or the turn and first segment of a readout.
    mutating func before(readingTurn turn: String?, from start: Int?) -> Bool {
        guard owed else { return false }
        owed = false
        if let start, let warningAt, turn != nil, turn == turnID, start <= warningAt { return false }  // it is read now
        return true
    }

    /// The session closed: the card still shows the warning; nothing more is said.
    mutating func reset() {
        owed = false
        turnID = nil
        warningAt = nil
    }
}
