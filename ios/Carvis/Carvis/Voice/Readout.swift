import Foundation

/// The delivery of one protected readout (ADR-0013 §4; VC-3): which segment is being read, what a duck overlapped,
/// where a genuine interruption stopped it, and what that leaves unheard. Pure, so the rules are tested with `swiftc`
/// (ios/Tests/VoiceTurnTests.swift); `VoiceTurnEngine` reports the player's progress and acts on the answers.
///
/// - Duck, then decide: on speech onset the readout ducks; it stops only on a genuine interruption.
/// - If the onset was not genuine and the duck overlapped a segment that carries a value (a number, unit, symbol or code)
///   or a warning (or caution), that segment is read again from its start (`undock`), the last segment included.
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

    /// The first segment a duck overlapped that carries a value or a warning: it must be read again from its start
    /// before the readout can complete (also when it is the last segment). Nil while not ducked, or when the duck
    /// overlapped neither.
    var pendingRestart: Int? {
        guard isReading, let from = duckedFrom, from <= current else { return nil }
        return (from...current).first { Self.mustBeHeard(segments[$0]) }
    }

    /// A segment heard only ducked is read again when it carries a value or is a warning (ADR-0013 §4 step 2).
    static func mustBeHeard(_ segment: SpeechSegment) -> Bool { segment.values || segment.kind.isWarning }

    /// The onset was not genuine: the volume returns. The segment to read again from its start, if the duck overlapped
    /// one that carries a value; nil to carry on.
    mutating func undock() -> Int? {
        guard isReading, let from = duckedFrom else { return nil }
        duckedFrom = nil
        return (from...current).first { Self.mustBeHeard(segments[$0]) }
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

    /// The last segment finished. Not complete while a duck overlaps a value segment (`pendingRestart`): that segment was
    /// heard only ducked, so the readout waits for duck-then-decide (read it again, or a stop). Returns whether it
    /// completed.
    @discardableResult
    mutating func complete() -> Bool {
        guard isReading, pendingRestart == nil else { return false }
        duckedFrom = nil
        delivery = .complete
        return true
    }

    var hasUnheardWarning: Bool {
        if case .interrupted(_, _, let warning) = delivery { warning } else { false }
    }

    /// After a stop: the first warning (or caution) not heard; nil when none was missed.
    var firstUnheardWarning: Int? {
        guard hasUnheardWarning else { return nil }
        return ((unheardFrom ?? 0)..<segments.count).first { segments[$0].kind.isWarning }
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

/// Where a turn's warning stands (ADR-0013 §4, owner's rules of 2026-12-20). Acknowledged is set only by an explicit
/// technician action (`WarningLedger.acknowledge`), never by playback: a warning read to the end is `played`, not
/// acknowledged. The raw values are the server's (`turns.warning`, VC-4a), which records each state on the turn.
nonisolated enum WarningState: String, Equatable, Sendable {
    /// In the answer; its readout has not reached it, or the answer was only shown.
    case generated
    /// The readout stopped before the warning was heard in full: "Not read to the end"; unresolved.
    case partial
    /// Every warning was read aloud at normal volume. Not acknowledged.
    case played
    /// The technician acknowledged it (a tap on the card).
    case acknowledged

    /// The order of the states: a warning only moves forward (partial may also become played).
    var rank: Int {
        switch self {
        case .generated: 0
        case .partial: 1
        case .played: 2
        case .acknowledged: 3
        }
    }

    /// The later of two records of the same warning (this app's and the server's): states only move forward.
    static func latest(_ a: WarningState?, _ b: WarningState?) -> WarningState? {
        guard let a else { return b }
        guard let b else { return a }
        return a.rank >= b.rank ? a : b
    }

    /// Whether the technician can acknowledge it: any state but acknowledged. A warning shown on screen may be
    /// acknowledged before a readout reached it; only the tap acknowledges, never playback.
    var canAcknowledge: Bool { self != .acknowledged }
}

/// What the app reports to the server about a spoken turn (`POST /v1/turns/{id}/delivery`, VC-4a). Playback never
/// carries `acknowledged`; only `acknowledge`, the technician's tap, does.
nonisolated enum DeliveryReport: Equatable, Sendable {
    /// The readout completed, or stopped during `segment` (1-based) of `of`; `warning`: the warning's new state
    /// (partial or played), nil when it has none or it did not change.
    case playback(complete: Bool, segment: Int, of: Int, warning: WarningState?)
    /// The unheard-warning notice was heard in full.
    case notice
    /// The technician tapped the card.
    case acknowledge
}

/// An unresolved warning the server returned at session start (VC-4a): restored after a restart.
nonisolated struct RestoredWarning: Equatable, Sendable {
    let turnID: String
    /// The turn's vehicle (and job, once bound): the same vehicle matches whatever snapshot confirms it now.
    let context: WarningContext
    /// The notice was already heard in full for this interruption.
    let noticed: Bool
    /// `generated` on a session that is over: no readout was confirmed (its report never reached the server). Treated
    /// as unheard (fail closed), but labelled "Not confirmed as read aloud", not "Not read to the end".
    var unconfirmed = false
}

/// The context a warning belongs to: the confirmed vehicle snapshot and, when there is one, the job.
nonisolated struct WarningContext: Equatable, Sendable {
    var vehicle: String?
    var job: String?

    /// The same vehicle or the same job. A context with neither is unknown and counts as the same, so an unresolved
    /// warning is surfaced rather than skipped.
    func matches(_ other: WarningContext) -> Bool {
        if (vehicle == nil && job == nil) || (other.vehicle == nil && other.job == nil) { return true }
        return (vehicle != nil && vehicle == other.vehicle) || (job != nil && job == other.job)
    }
}

/// ADR-0013 §4 steps 3–4 (A10) and the owner's rules: the warning state of each turn read aloud, by turn ID, and the
/// unheard-warning notice. A turn whose readout stopped with a warning unheard is unresolved until acknowledged; the
/// reviewed notice ("This answer has a warning you haven't heard. It's on screen.") is said once, before the next
/// technical reply in the same vehicle or job context, unless that reply reads the warning itself. It is never said
/// after End: the session ends silently and the warning stays unresolved, so the notice comes before the next guidance,
/// in this or a later session of the app. The server records each state on the turn (VC-4a): `delivered`,
/// `surfaced` and `acknowledge` return the report to send, and `restore` brings back the unresolved warnings after a
/// restart.
nonisolated struct WarningLedger: Equatable, Sendable {
    nonisolated struct Entry: Equatable, Sendable {
        var state: WarningState
        let context: WarningContext
        /// The first warning segment not heard, while `partial`.
        var unheardAt: Int?
        /// The notice was said in full for the current interruption.
        var surfaced = false
        /// Restored as generated from an earlier session: no readout was confirmed, so it is owed the notice like partial.
        var unconfirmed = false

        /// Unresolved: owed the notice until it is heard (partial, or generated and never confirmed as read).
        var unresolved: Bool { state == .partial || (state == .generated && unconfirmed) }
    }

    private(set) var entries: [String: Entry] = [:]

    func state(_ turnID: String?) -> WarningState? { turnID.flatMap { entries[$0]?.state } }

    /// A readout of `turnID` started, stopped or finished. Only turns with a warning are kept. Never sets
    /// `acknowledged`, and never moves a warning back from `played` or `acknowledged`. Returns the report for the
    /// server once the readout stopped or completed (nil while reading, and for a turn-less refusal).
    @discardableResult
    mutating func delivered(_ readout: Readout, turnID: String?, context: WarningContext) -> DeliveryReport? {
        guard let turnID else { return nil }
        let report: (Bool, Int, Int)?
        switch readout.delivery {
        case .reading: report = nil
        case .complete: report = (true, readout.segments.count, readout.segments.count)
        case .interrupted(let segment, let of, _): report = (false, segment + 1, of)
        }
        guard readout.segments.contains(where: { $0.kind.isWarning }) else {
            return report.map { .playback(complete: $0.0, segment: $0.1, of: $0.2, warning: nil) }
        }
        let before = entries[turnID]
        var entry = before ?? Entry(state: .generated, context: context)
        switch readout.delivery {
        case .reading:
            break
        case .complete:
            if entry.state != .acknowledged { entry.state = .played }
        case .interrupted:
            if let unheard = readout.firstUnheardWarning {
                if entry.state == .generated || entry.state == .partial {
                    entry.state = .partial
                    entry.unheardAt = unheard
                    entry.surfaced = false  // a new interruption: the notice is owed again
                }
            } else if entry.state != .acknowledged {
                entry.state = .played
            }
        }
        entries[turnID] = entry
        // The warning's state is sent when this readout changed it, or interrupted it again (the notice is owed again).
        let changed = entry.state != before?.state || (entry.state == .partial && before?.surfaced == true
                                                        && !entry.surfaced)
        let warning = changed && (entry.state == .partial || entry.state == .played) ? entry.state : nil
        return report.map { .playback(complete: $0.0, segment: $0.1, of: $0.2, warning: warning) }
    }

    /// The technician's explicit acknowledgement (a tap): the only way to `acknowledged`. Also for a turn this app did
    /// not read (History), whose state the server holds: `known` is that state. Nil when there is nothing to acknowledge
    /// (no warning known, or already acknowledged). Call it only once the server recorded the tap.
    @discardableResult
    mutating func acknowledge(_ turnID: String, known: WarningState? = nil) -> DeliveryReport? {
        guard let state = WarningState.latest(entries[turnID]?.state, known), state.canAcknowledge else { return nil }
        if entries[turnID] != nil { entries[turnID]?.state = .acknowledged }
        else { entries[turnID] = Entry(state: .acknowledged, context: WarningContext()) }
        return .acknowledge
    }

    /// After a restart (session start, VC-4a): the server's unresolved warnings come back, partial or unconfirmed
    /// generated, with whether the notice was already heard. A state this app holds that is further on wins. The notice
    /// for each comes before the next technical reply in its context (`owed`), from the start of any reply (the unheard
    /// segment is unknown).
    mutating func restore(_ warnings: [RestoredWarning]) {
        for warning in warnings {
            let state: WarningState = warning.unconfirmed ? .generated : .partial
            if let held = entries[warning.turnID], held.state.rank > state.rank
                || (held.state == state && !warning.unconfirmed) { continue }
            entries[warning.turnID] = Entry(state: state, context: warning.context, unheardAt: nil,
                                            surfaced: warning.noticed, unconfirmed: warning.unconfirmed)
        }
    }

    /// Restored as generated and never confirmed as read aloud (the card says so).
    func unconfirmed(_ turnID: String?) -> Bool { turnID.flatMap { entries[$0]?.unconfirmed } ?? false }

    /// The unresolved warnings the notice must surface before a technical reply in `context` that reads `turn` from
    /// segment `start` (nil: nothing of a turn is read). A reply that reads a turn's unheard warning itself leaves it out.
    func owed(in context: WarningContext, reading turn: String?, from start: Int?) -> [String] {
        entries.compactMap { id, entry in
            guard entry.unresolved, !entry.surfaced, entry.context.matches(context) else { return nil }
            if let turn, id == turn, let start, let unheardAt = entry.unheardAt, start <= unheardAt { return nil }
            return id
        }.sorted()
    }

    /// The notice was heard in full for these turns. They stay unresolved (not acknowledged), but are not noticed again
    /// until another interruption. Returns the turns to report (`notice`).
    @discardableResult
    mutating func surfaced(_ turnIDs: [String]) -> [String] {
        turnIDs.filter { id in
            guard entries[id]?.unresolved == true else { return false }
            entries[id]?.surfaced = true
            return true
        }
    }
}
