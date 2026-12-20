import Foundation

/// What the Call stage and the History replay draw for one question: the same object in every form (words, query card,
/// answer sheet, refusal, history row). Built from real data only: the voice transcript, a typed question's reply, or a
/// recorded turn. Nothing here composes an answer; `reply` is always the server's (or the call's) own text.
/// Pure Foundation (plus the `/v1` answer types), tested with `swiftc` (ios/Tests/CallFeedTests.swift).
nonisolated struct StageTurn: Equatable, Identifiable {
    enum Origin: Equatable { case voice, typed, recorded }

    enum Status: Equatable {
        /// Voice: the technician is still talking (a partial transcript).
        case hearing
        /// Voice: the question is final and CARVIS has not replied yet. Never drawn as "checking": a call reports no
        /// evidence lookup to the app, and the dial must not imply one (`DialState.CallActivity.checking`).
        case asked
        /// Typed: the question is in flight to `/v1` and the server is evaluating it.
        case checking
        /// An answer with its text and, for typed and recorded turns, its cited evidence.
        case answered
        case refused(RefusalReason)
        /// Voice: what CARVIS said, as transcribed. No evidence reaches the app during a call.
        case spoken
        /// Typed: the question was not answered (offline, timed out, vehicle changed…).
        case failed(QuestionProblem)
    }

    var id: String
    var origin: Origin
    var question: String
    var status: Status
    /// The reply exactly as sent (or spoken); nil until there is one.
    var reply: String?
    /// The headline value, found verbatim in `reply` (answers only).
    var value: AnswerValue?
    /// The cited sources' conditions, in order, without repeats.
    var conditions: [String] = []
    var evidence: [V1.Evidence] = []
    var simulated = false
    /// A recorded turn whose text is no longer held (History).
    var textAvailable = true

    var isAnswer: Bool { status == .answered || status == .spoken }
    var isSettled: Bool {
        switch status {
        case .hearing, .asked, .checking: false
        case .answered, .refused, .spoken, .failed: true
        }
    }

    /// The question split into words, for the streamed reveal.
    var words: [String] { TranscriptRevision.words(question) }
}

/// Turns the app's real sources into `StageTurn`s.
nonisolated enum CallFeed {
    /// One line of the call's transcript (`VapiAgent.Line`).
    struct VoiceLine: Equatable {
        var fromCarvis: Bool
        var text: String
    }

    /// The current call: each final technician line opens a turn, CARVIS's lines after it are its reply, and a partial
    /// transcript is the turn being heard. CARVIS's lines before the first question (a greeting) are not a turn.
    static func voice(lines: [VoiceLine], partial: String) -> [StageTurn] {
        var turns: [StageTurn] = []
        for (index, line) in lines.enumerated() {
            let text = line.text.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { continue }
            if line.fromCarvis {
                guard var last = turns.last else { continue }
                last.reply = [last.reply, text].compactMap { $0 }.joined(separator: " ")
                last.status = .spoken
                last.value = AnswerValue.find(in: last.reply ?? "")
                turns[turns.count - 1] = last
            } else {
                turns.append(StageTurn(id: "voice-\(index)", origin: .voice, question: finalized(text), status: .asked))
            }
        }
        let heard = partial.trimmingCharacters(in: .whitespacesAndNewlines)
        if !heard.isEmpty {
            turns.append(StageTurn(id: "voice-\(lines.count)", origin: .voice, question: heard, status: .hearing))
        }
        return turns
    }

    /// A final spoken question as it reads on screen (C12): a transcript that ends without punctuation and opens like a
    /// question gets its question mark back; anything else is shown exactly as transcribed.
    static func finalized(_ text: String) -> String {
        guard let last = text.last, !last.isPunctuation else { return text }
        let first = text.split(separator: " ").first.map { $0.lowercased().trimmingCharacters(in: .punctuationCharacters) } ?? ""
        let openers: Set<String> = ["what", "what's", "whats", "how", "where", "when", "why", "which", "who", "is", "are",
                                    "does", "do", "can", "should", "will", "could", "would", "did", "was", "were"]
        return openers.contains(first) ? text + "?" : text
    }

    /// The typed questions of this screen: every reply, then the question in flight or the one that failed.
    static func typed(_ machine: TypedQuestionMachine) -> [StageTurn] {
        var turns = machine.exchanges.map { reply(id: $0.id, question: $0.question, reply: $0.reply) }
        switch machine.phase {
        case .sending(let pending):
            turns.append(StageTurn(id: pending.key, origin: .typed, question: pending.body.text, status: .checking))
        case .failed(let pending, let problem):
            turns.append(StageTurn(id: pending.key, origin: .typed, question: pending.body.text, status: .failed(problem)))
        case .idle, .replied:
            break
        }
        return turns
    }

    /// A typed question's reply.
    static func reply(id: String, question: String, reply: V1.QuestionReply) -> StageTurn {
        settled(id: id, origin: .typed, question: question, status: reply.status, text: reply.text,
                evidence: reply.evidence, simulated: reply.isSimulated)
    }

    /// A recorded turn (History), with its status as History reads it (`HistoryText.status`).
    static func recorded(_ turn: V1.Turn, status: AnswerStatus) -> StageTurn {
        var made = settled(id: turn.id, origin: .recorded, question: turn.questionText ?? "", status: status,
                           text: turn.answerText, evidence: turn.evidence, simulated: turn.simulated)
        made.textAvailable = turn.textAvailable
        return made
    }

    private static func settled(id: String, origin: StageTurn.Origin, question: String, status: AnswerStatus,
                                text: String?, evidence: [V1.Evidence], simulated: Bool) -> StageTurn {
        var turn = StageTurn(id: id, origin: origin, question: question, status: .answered, reply: text,
                             evidence: evidence, simulated: simulated)
        switch status {
        case .answered:
            turn.status = .answered
            turn.value = text.flatMap(AnswerValue.find(in:))
        case .refused(let reason):
            turn.status = .refused(reason)
        }
        var seen = Set<String>()
        turn.conditions = evidence.flatMap { $0.conditions ?? [] }.filter { seen.insert($0).inserted }
        return turn
    }
}

/// The value an answer leads with ("143 N·m"), found in the answer's own text: a number followed by a unit CARVIS
/// answers in. The unit is written as its standard symbol (a fixed, lossless table: "newton meters" is "N·m"); the
/// number is never changed, and the full text is always shown under it. Nil when the text holds no such value.
nonisolated struct AnswerValue: Equatable {
    /// "143"
    var number: String
    /// "N·m"
    var unit: String
    /// The words as they appear in the text ("143 newton meters").
    var original: String

    var display: String { unit == "%" ? number + unit : number + " " + unit }

    /// Spelled-out units first, so "newton meters" is not read as "N" plus "meters".
    private static let units: [(pattern: String, symbol: String)] = [
        ("newton[- ]?met(?:er|re)s?", "N·m"), ("N·m|N⋅m|N-m|Nm|N m", "N·m"),
        ("pound[- ]?(?:feet|foot)|foot[- ]?pounds?", "lb·ft"), ("lb[·⋅-]?ft|ft[·⋅-]?lbs?", "lb·ft"),
        ("pound[- ]?inch(?:es)?|inch[- ]?pounds?", "lb·in"), ("lb[·⋅-]?in|in[·⋅-]?lbs?", "lb·in"),
        ("millimet(?:er|re)s?", "mm"), ("mm", "mm"), ("centimet(?:er|re)s?", "cm"),
        ("inch(?:es)?", "in"),
        ("kilopascals?", "kPa"), ("kPa", "kPa"), ("psi", "psi"), ("bar", "bar"),
        ("millilit(?:er|re)s?", "mL"), ("mL|ml", "mL"), ("lit(?:er|re)s?", "L"), ("quarts?", "qt"),
        ("volts?", "V"), ("amp(?:ere)?s?", "A"), ("ohms?", "Ω"),
        ("degrees? Celsius|°C|℃", "°C"), ("degrees? Fahrenheit|°F|℉", "°F"),
        ("percent|%", "%"),
    ]

    private static let expression: NSRegularExpression? = {
        let alternatives = units.map { "(\($0.pattern))" }.joined(separator: "|")
        // A number (with an optional decimal part), optional space, then a unit that ends at a word boundary.
        let pattern = "(?<![\\w.,])(\\d+(?:[.,]\\d+)?)\\s?(?:\(alternatives))(?![\\w])"
        return try? NSRegularExpression(pattern: pattern, options: [.caseInsensitive])
    }()

    static func find(in text: String) -> AnswerValue? {
        guard let expression else { return nil }
        let range = NSRange(text.startIndex..., in: text)
        guard let match = expression.firstMatch(in: text, range: range),
              let numberRange = Range(match.range(at: 1), in: text),
              let wholeRange = Range(match.range, in: text) else { return nil }
        for (index, unit) in units.enumerated() where match.range(at: index + 2).location != NSNotFound {
            return AnswerValue(number: String(text[numberRange]), unit: unit.symbol, original: String(text[wholeRange]))
        }
        return nil
    }
}

/// A live transcript is revised as the recogniser hears more: "front wheel nuts" becomes "front wheel nut torque".
/// Words that did not change keep their place and are never re-animated; only the revised tail is revealed again.
nonisolated enum TranscriptRevision {
    static func words(_ text: String) -> [String] {
        text.split(whereSeparator: { $0 == " " || $0 == "\n" || $0 == "\t" }).map(String.init)
    }

    /// How many leading words `new` shares with `old`, compared without case and trailing punctuation.
    static func stablePrefix(_ old: [String], _ new: [String]) -> Int {
        var count = 0
        for (a, b) in zip(old, new) {
            guard normalized(a) == normalized(b) else { break }
            count += 1
        }
        return count
    }

    private static func normalized(_ word: String) -> String {
        word.lowercased().trimmingCharacters(in: .punctuationCharacters)
    }
}

/// How a typed question's checking is shown: the vehicle step is already true when a question is sent (it is only sent
/// for the confirmed vehicle), the record step resolves when the reply arrives, and the reply is shown a beat after
/// the last step locked, so the result never flashes past. Presentation timing only: it never delays or alters data.
nonisolated enum TypedPacing {
    /// From sending to the vehicle step locking (the Dial's first segment), seconds.
    static let vehicleLock: Double = 0.4
    /// The least time the checking card is on screen before the record step may lock, seconds.
    static let minimumChecking: Double = 1.2
    /// From the last step locking to the answer sheet, seconds.
    static let lockToAnswer: Double = 0.45

    /// Seconds to wait, after the reply arrived at `arrived`, before locking the record step.
    static func lockDelay(sentAt: Double, arrived: Double) -> Double {
        max(0, minimumChecking - (arrived - sentAt))
    }
}

/// What a History row can add once its conversation has been read in this session: the first answer's value and how
/// many sources it had, or that it was a refusal. The list API carries only the first question, so this is memory of
/// what the caller already opened, never a guess.
nonisolated struct HistoryRecall: Equatable {
    var value: String?
    var sources: Int
    var refused: Bool

    /// From the conversation's first turn (the one the list's preview is about); nil when there is none.
    static func of(_ turns: [V1.Turn], status: (V1.Turn) -> AnswerStatus) -> HistoryRecall? {
        guard let first = turns.first else { return nil }
        let made = CallFeed.recorded(first, status: status(first))
        if case .refused = made.status { return HistoryRecall(value: nil, sources: 0, refused: true) }
        return HistoryRecall(value: made.value?.display, sources: made.evidence.count, refused: false)
    }
}
