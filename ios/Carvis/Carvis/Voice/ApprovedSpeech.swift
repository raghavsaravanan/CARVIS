import Foundation

/// The one choke point for anything CARVIS says aloud (ADR-0013 M6; deferred review item N10, settled for VC-1).
///
/// Speech tickets arrive with VC-3. Until then the development voice may speak exactly two things:
/// 1. the `/v1` question reply's text for the turn shown on screen, verbatim, and only when it is that same turn
///    record's stored text (`answer_text`): an answer or a refusal, never anything composed on the device;
/// 2. a bundled fixed phrase from `BundledPhrase`, which carries no technical content.
/// Earcons are tones, not speech. Nothing else is ever synthesized: `SpeechPlayer` accepts only this type, and its
/// initializer is private to this file, so the two factories below are the only producers. VC-3 replaces
/// `reply(...)` with ticket verification and keeps the type.
///
/// Pure Foundation (ios/Tests/VoiceTurnTests.swift).
nonisolated struct ApprovedSpeech: Equatable, Sendable {
    enum Source: Equatable, Sendable {
        /// The reply of this recorded turn (its ID).
        case turn(String)
        case phrase(BundledPhrase)
    }

    let text: String
    let source: Source

    private init(text: String, source: Source) {
        self.text = text
        self.source = source
    }

    static func phrase(_ phrase: BundledPhrase) -> ApprovedSpeech {
        ApprovedSpeech(text: phrase.text, source: .phrase(phrase))
    }

    /// The reply text, if it is the recorded text of the turn on screen; otherwise "It's on screen." Never a guess,
    /// never a fragment, never text from another turn.
    /// - Parameters:
    ///   - text: the reply's `text`, exactly as it is shown.
    ///   - turnID: the reply's recorded turn, nil when the text is not a recorded turn's.
    ///   - turnText: that turn record's stored text (`answer_text`).
    ///   - shownTurnID: the turn the screen shows now, from the same reply.
    static func reply(text: String, turnID: String?, turnText: String?, shownTurnID: String?) -> ApprovedSpeech {
        guard let turnID, let turnText, let shownTurnID, turnID == shownTurnID, turnText == text,
              !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return .phrase(.onScreen)
        }
        return ApprovedSpeech(text: text, source: .turn(turnID))
    }
}

/// Fixed lines bundled with the app. They carry no specification, value, unit, procedure, part number or safety
/// claim (checked by the tests), so they can be spoken without a server record.
nonisolated enum BundledPhrase: String, CaseIterable, Equatable, Sendable {
    case sayAgain
    case onScreen
    case noAnswer

    var text: String {
        switch self {
        case .sayAgain: "Sorry, say that again?"
        case .onScreen: "It's on screen."
        case .noAnswer: "I couldn't get an answer. The reason is on screen."
        }
    }
}
