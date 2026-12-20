import Foundation

/// Patient end of turn (ADR-0013 §4, roadmap 15 VC-1). Technicians pause while they work, so a turn ends on a silence
/// whose length depends on what has been said: short after a complete utterance, long after an incomplete one, longer
/// after a filler ("um", "hold on"). Fragments the recognizer reports separately are merged into one turn while
/// speech continues inside the window, and "go ahead" (or a tap) ends the turn at once.
///
/// Pure Foundation with no audio and no clock of its own: times are device seconds passed in (monotonic uptime), so
/// the rules are tested with `swiftc` (ios/Tests/VoiceTurnTests.swift). The transcript stays in memory for the turn
/// only; `TurnTiming.logLine` carries timings and counts, never words.

/// The timings, all in seconds. The defaults are ADR-0013's initial values; VC-7 and VC-9 tune them from the pause
/// corpus (gate B2), so they are configuration, not constants.
nonisolated struct EndOfTurnConfig: Equatable, Sendable {
    /// Silence that ends a semantically complete utterance.
    var completeSilence: Double = 0.7
    /// Silence that ends an incomplete one ("what's the torque for the").
    var incompleteSilence: Double = 2.5
    /// Silence after a filler or a hold phrase ("um", "hang on").
    var fillerSilence: Double = 3.5
    /// A turn in which nothing at all is said ends after this.
    var noSpeech: Double = 8.0
    /// A turn never runs longer than this, whatever is said.
    var maxTurn: Double = 45.0

    static let initial = EndOfTurnConfig()

    /// Every window positive, and ordered as the rules assume.
    var isValid: Bool {
        completeSilence > 0 && completeSilence <= incompleteSilence && incompleteSilence <= fillerSilence
            && noSpeech > 0 && maxTurn >= noSpeech
    }
}

nonisolated enum EndOfTurnReason: String, Equatable, Sendable {
    case complete, incomplete, filler, explicit, maxDuration, noSpeech
}

/// What one turn's end-of-turn decision took, in device seconds. Logged per turn without any transcript text.
nonisolated struct TurnTiming: Equatable, Sendable {
    let startedAt: Double
    let firstSpeechAt: Double?
    let lastSpeechAt: Double?
    let endedAt: Double
    let reason: EndOfTurnReason
    /// The silence window that applied when the turn ended (nil for an explicit end or the maximum).
    let silenceWindow: Double?
    /// How many recognizer fragments were merged into this turn.
    let fragments: Int
    /// Words submitted after fillers and the end phrase were removed (a count, not the words).
    let words: Int

    /// From the last recognized speech to the decision.
    var endOfTurnDelay: Double? { lastSpeechAt.map { max(0, endedAt - $0) } }

    func logLine(session: Int, turn: Int) -> String {
        func f(_ value: Double?) -> String { value.map { String(format: "%.3f", $0) } ?? "-" }
        return "[Turn] session=\(session) turn=\(turn) reason=\(reason.rawValue) start=\(f(startedAt)) "
            + "first=\(f(firstSpeechAt)) last=\(f(lastSpeechAt)) end=\(f(endedAt)) eot=\(f(endOfTurnDelay)) "
            + "window=\(f(silenceWindow)) fragments=\(fragments) words=\(words)"
    }
}

nonisolated enum EndOfTurnDecision: Equatable, Sendable {
    /// Keep listening; check again at `deadline` (device seconds).
    case waiting(deadline: Double)
    /// The turn is over. `text` is what to submit, cleaned of fillers and the end phrase; empty means nothing to send.
    case ended(text: String, timing: TurnTiming)
}

/// How a turn's words read for the end-of-turn decision.
nonisolated enum TurnShape: Equatable, Sendable {
    case empty, filler, incomplete, complete
}

/// Word rules for the end of turn. English only, like the recognizer (en-US).
nonisolated enum TurnText {
    /// Hesitation sounds: removed wherever they occur, and they extend the wait.
    static let hesitations: Set<String> = ["um", "umm", "uh", "uhh", "uhm", "er", "erm", "hmm", "hm", "mm", "ah"]
    /// Hold phrases: removed at the start or the end of a turn, and at the end they extend the wait.
    static let holdPhrases: [[String]] = [["hold", "on"], ["hang", "on"], ["one", "sec"], ["one", "second"],
                                          ["just", "a", "sec"], ["let", "me", "see"], ["let", "me", "think"]]
    /// Said at the end of a turn, it ends the turn at once and is not sent.
    static let explicitEnd: [String] = ["go", "ahead"]
    /// A turn whose last word is one of these is not finished yet.
    static let incompleteEnders: Set<String> = [
        "and", "or", "but", "so", "because", "if", "then", "the", "a", "an", "of", "to", "for", "on", "in", "at",
        "with", "from", "by", "about", "into", "onto", "my", "your", "its", "this", "that", "these", "those",
        "what", "what's", "whats", "which", "where", "when", "how", "is", "are", "was", "does", "do", "can",
        "should", "would", "could", "will", "like", "than", "between", "per", "also",
    ]

    static func normalized(_ token: Substring) -> String {
        String(token.lowercased().filter { $0.isLetter || $0.isNumber || $0 == "'" || $0 == "\u{2019}" })
            .replacingOccurrences(of: "\u{2019}", with: "'")
    }

    static func words(_ text: String) -> [String] {
        text.split(whereSeparator: \.isWhitespace).map(normalized).filter { !$0.isEmpty }
    }

    static func shape(_ text: String) -> TurnShape {
        let all = words(text)
        guard !all.isEmpty else { return .empty }
        if let last = all.last, hesitations.contains(last) { return .filler }
        if endsWith(all, anyOf: holdPhrases) { return .filler }
        let content = all.filter { !hesitations.contains($0) }
        if content.isEmpty { return .filler }
        if content.count < 2 { return .incomplete }
        if let last = content.last, incompleteEnders.contains(last) { return .incomplete }
        return .complete
    }

    static func endsWithExplicitEnd(_ text: String) -> Bool {
        endsWith(words(text), anyOf: [explicitEnd])
    }

    /// The words to submit: the original wording without hesitations, hold phrases at either end, or the end phrase.
    static func cleaned(_ text: String) -> String {
        var tokens = text.split(whereSeparator: \.isWhitespace).map(String.init)
        tokens.removeAll { hesitations.contains(normalized(Substring($0))) }
        var changed = true
        while changed {
            changed = false
            let keys = tokens.map { normalized(Substring($0)) }
            for phrase in holdPhrases + [explicitEnd] where keys.count >= phrase.count {
                if Array(keys.suffix(phrase.count)) == phrase {
                    tokens.removeLast(phrase.count)
                    changed = true
                    break
                }
                if phrase != explicitEnd, Array(keys.prefix(phrase.count)) == phrase {
                    tokens.removeFirst(phrase.count)
                    changed = true
                    break
                }
            }
        }
        // Punctuation left dangling by a removed word ("um," → ",") is dropped.
        tokens.removeAll { normalized(Substring($0)).isEmpty }
        return tokens.joined(separator: " ").trimmingCharacters(in: CharacterSet(charactersIn: " ,;-"))
    }

    private static func endsWith(_ words: [String], anyOf phrases: [[String]]) -> Bool {
        phrases.contains { phrase in words.count >= phrase.count && Array(words.suffix(phrase.count)) == phrase }
    }
}

/// One turn's end-of-turn decision. Feed it every recognizer result (`heard`) and call `tick` at the deadline it
/// returns; it ends exactly once.
nonisolated struct EndOfTurnDetector: Equatable, Sendable {
    let config: EndOfTurnConfig
    let startedAt: Double
    private var fragments: [String] = []
    private var partial = ""
    private(set) var firstSpeechAt: Double?
    private(set) var lastSpeechAt: Double?
    private(set) var isFinished = false

    init(config: EndOfTurnConfig = .initial, startedAt: Double, seed: String = "") {
        self.config = config
        self.startedAt = startedAt
        let seed = seed.trimmingCharacters(in: .whitespacesAndNewlines)
        if !seed.isEmpty {
            // Words already heard (after the wake phrase, or the barge-in that started this turn).
            fragments = [seed]
            firstSpeechAt = startedAt
            lastSpeechAt = startedAt
        }
    }

    /// Every fragment so far and the current partial, in order.
    var mergedText: String { (fragments + [partial]).filter { !$0.isEmpty }.joined(separator: " ") }
    var fragmentCount: Int { fragments.count + (partial.isEmpty ? 0 : 1) }
    var hasSpeech: Bool { lastSpeechAt != nil }

    /// The silence that ends the turn as things stand.
    var silenceWindow: Double {
        switch TurnText.shape(mergedText) {
        case .complete: config.completeSilence
        case .incomplete: config.incompleteSilence
        case .filler: config.fillerSilence
        case .empty: config.noSpeech
        }
    }

    var deadline: Double {
        let limit = startedAt + config.maxTurn
        guard let lastSpeechAt else { return min(startedAt + config.noSpeech, limit) }
        return min(lastSpeechAt + silenceWindow, limit)
    }

    /// A recognizer result. Partial results within one recognition are cumulative; a final one closes the fragment,
    /// and the next result starts a new fragment that is merged after it.
    mutating func heard(_ text: String, isFinal: Bool, at now: Double) -> EndOfTurnDecision {
        guard !isFinished else { return .waiting(deadline: .infinity) }
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty, trimmed != partial {
            firstSpeechAt = firstSpeechAt ?? now
            lastSpeechAt = now
        }
        if isFinal {
            if !trimmed.isEmpty { fragments.append(trimmed) }
            partial = ""
        } else {
            partial = trimmed
        }
        if TurnText.endsWithExplicitEnd(mergedText) { return finish(.explicit, at: now, window: nil) }
        if now >= startedAt + config.maxTurn { return finish(.maxDuration, at: now, window: nil) }
        return .waiting(deadline: deadline)
    }

    /// The technician ended the turn (a tap or the headset button).
    mutating func explicitEnd(at now: Double) -> EndOfTurnDecision {
        guard !isFinished else { return .waiting(deadline: .infinity) }
        return finish(.explicit, at: now, window: nil)
    }

    /// Called at (or after) the deadline; ends the turn once its silence has run out.
    mutating func tick(at now: Double) -> EndOfTurnDecision {
        guard !isFinished else { return .waiting(deadline: .infinity) }
        let due = deadline
        guard now >= due else { return .waiting(deadline: due) }
        if now >= startedAt + config.maxTurn, due == startedAt + config.maxTurn, hasSpeech {
            return finish(.maxDuration, at: now, window: nil)
        }
        let reason: EndOfTurnReason
        switch TurnText.shape(mergedText) {
        case .complete: reason = .complete
        case .incomplete: reason = .incomplete
        case .filler: reason = .filler
        case .empty: reason = .noSpeech
        }
        return finish(reason, at: now, window: hasSpeech ? silenceWindow : config.noSpeech)
    }

    private mutating func finish(_ reason: EndOfTurnReason, at now: Double, window: Double?) -> EndOfTurnDecision {
        isFinished = true
        let text = TurnText.cleaned(mergedText)
        let timing = TurnTiming(startedAt: startedAt, firstSpeechAt: firstSpeechAt, lastSpeechAt: lastSpeechAt,
                                endedAt: now, reason: reason, silenceWindow: window, fragments: fragmentCount,
                                words: TurnText.words(text).count)
        return .ended(text: text, timing: timing)
    }
}
