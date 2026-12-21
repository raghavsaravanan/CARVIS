import Foundation

/// The one choke point for anything CARVIS says aloud (ADR-0013 M6, M7; VC-3).
///
/// The development voice may speak exactly two things:
/// 1. the segments of a **verified speech ticket** for the turn shown on screen: the server signs the spoken form of the
///    Brain's recorded text (an answer or a refusal) with Ed25519, bound to this user, this voice session and its
///    generation, this utterance and this turn, with the hash of every segment; `SpeechTicketVerifier` checks the
///    signature, the binding, the expiry, single use and every hash before anything is spoken;
/// 2. a bundled fixed phrase from `BundledPhrase`, which carries no technical content.
/// Earcons are tones, not speech. Nothing else is ever synthesized: `SpeechPlayer` accepts only `ApprovedSpeech`, whose
/// initializer is private to this file, and `VerifiedReadout` is made only by the verifier below. Text that was not
/// signed (a typed-path reply, a reviewed phrase of the server, an altered or expired ticket) is shown, never spoken: the
/// voice then says "It's on screen."
///
/// Pure Foundation; the signature and hash primitives are injected (`SpeechCrypto`: CryptoKit in the app,
/// `SpeechCrypto.swift`), so the rules run with `swiftc` on any platform (ios/Tests/VoiceTurnTests.swift,
/// ios/Tests/VoiceSessionTests.swift).
nonisolated struct ApprovedSpeech: Equatable, Sendable {
    enum Source: Equatable, Sendable {
        /// The verified ticket of this recorded turn (its ID).
        case turn(String)
        /// A verified ticket of the Brain's refusal that is no turn's text (a repeat whose evaluation changed).
        case refusal
        case phrase(BundledPhrase)
    }

    /// Every segment of the verified text, in order; only `segments[start..<end]` is spoken.
    let segments: [SpeechSegment]
    let start: Int
    let end: Int
    let source: Source

    private init(segments: [SpeechSegment], start: Int, end: Int, source: Source) {
        self.segments = segments
        self.start = start
        self.end = end
        self.source = source
    }

    /// What is spoken: the chosen segments' spoken forms, joined by single spaces.
    var text: String { segments[start..<end].map(\.spoken).joined(separator: " ") }

    static func phrase(_ phrase: BundledPhrase) -> ApprovedSpeech {
        ApprovedSpeech(segments: [SpeechSegment(spoken: phrase.text, kind: .statement, values: false)], start: 0, end: 1,
                       source: .phrase(phrase))
    }

    /// A verified ticket's text, only while its turn is the one on screen (`shownTurnID`; nil for a turn-less refusal).
    /// Nil otherwise: the caller says `.onScreen` instead.
    static func readout(_ verified: VerifiedReadout, shownTurnID: String?) -> ApprovedSpeech? {
        guard verified.turnID?.lowercased() == shownTurnID?.lowercased(), !verified.segments.isEmpty else { return nil }
        return ApprovedSpeech(segments: verified.segments, start: 0, end: verified.segments.count,
                              source: verified.turnID.map(Source.turn) ?? .refusal)
    }

    /// The same verified text from segment `index` to the end (resume, repeat, or reading a ducked segment again).
    /// Never mid-segment.
    func from(_ index: Int) -> ApprovedSpeech {
        ApprovedSpeech(segments: segments, start: min(max(index, 0), segments.count), end: segments.count, source: source)
    }

    /// Only segment `index` of this text.
    func only(_ index: Int) -> ApprovedSpeech {
        let index = min(max(index, 0), segments.count - 1)
        return ApprovedSpeech(segments: segments, start: index, end: index + 1, source: source)
    }
}

/// Fixed lines bundled with the app. They carry no specification, value, unit, procedure, part number or safety
/// claim (checked by the tests), so they can be spoken without a server record. `unheardWarning` is ADR-0013 §4's
/// reviewed notice; it names no warning's content.
nonisolated enum BundledPhrase: String, CaseIterable, Equatable, Sendable {
    case sayAgain
    case onScreen
    case noAnswer
    case unheardWarning

    var text: String {
        switch self {
        case .sayAgain: "Sorry, say that again?"
        case .onScreen: "It's on screen."
        case .noAnswer: "I couldn't get an answer. The reason is on screen."
        case .unheardWarning: "This answer has a warning you haven't heard. It's on screen."
        }
    }
}

// MARK: Segments and the reply's speech

/// What a compiler segment carries (ADR-0013 §4; the server marks it, the ticket signs it).
nonisolated enum SegmentKind: Equatable, Sendable {
    case statement, condition, warning, caution

    /// An unknown kind counts as a warning, so that it is never let go unheard silently.
    init(wire: String) {
        switch wire {
        case "statement": self = .statement
        case "condition": self = .condition
        case "caution": self = .caution
        default: self = .warning
        }
    }

    var isWarning: Bool { self == .warning || self == .caution }
}

nonisolated struct SpeechSegment: Equatable, Sendable, Decodable {
    let spoken: String
    let kind: SegmentKind
    /// It carries a number, unit, symbol or code: a duck over it means reading it again from its start.
    let values: Bool

    init(spoken: String, kind: SegmentKind, values: Bool) {
        self.spoken = spoken
        self.kind = kind
        self.values = values
    }

    enum CodingKeys: String, CodingKey { case spoken, kind, values }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        spoken = try c.decode(String.self, forKey: .spoken)
        kind = SegmentKind(wire: try c.decode(String.self, forKey: .kind))
        values = try c.decode(Bool.self, forKey: .values)
    }
}

/// An utterance reply's `speech` (`POST /v1/voice-sessions/{id}/utterances`).
nonisolated struct VoiceSpeech: Equatable, Sendable, Decodable {
    let ticket: String?
    let spokenText: String
    let spokenForm: String
    let segments: [SpeechSegment]

    init(ticket: String?, spokenText: String, spokenForm: String, segments: [SpeechSegment]) {
        self.ticket = ticket
        self.spokenText = spokenText
        self.spokenForm = spokenForm
        self.segments = segments
    }

    enum CodingKeys: String, CodingKey {
        case ticket, segments
        case spokenText = "spoken_text"
        case spokenForm = "spoken_form"
    }
}

/// What the app itself knows when it sends an utterance, never taken from the reply: the key that verifies tickets
/// (bundled, or the session's in development), who is signed in, the session and generation it started, and the
/// utterance's own `Idempotency-Key`.
nonisolated struct SpeechTrust: Equatable, Sendable {
    let publicKey: Data?
    let userID: String?
    let sessionID: String
    let generation: Int
    let utteranceKey: String
}

/// The signature and hash primitives (CryptoKit in the app).
nonisolated protocol SpeechCrypto {
    func sha256Hex(_ data: Data) -> String
    func isValidSignature(_ signature: Data, of message: Data, publicKey: Data) -> Bool
}

nonisolated enum TicketRefusal: Error, Equatable, Sendable {
    case noTicket, noKey, malformed, forged, unknownKind, expired, otherUser, otherSession, otherUtterance, otherTurn,
         altered, replayed
}

/// A ticket that passed every check. Only `SpeechTicketVerifier` makes one.
nonisolated struct VerifiedReadout: Equatable, Sendable {
    /// `answer` (a recorded turn's text) or `refusal` (a refusal that is no turn's text).
    let kind: String
    let status: String
    let turnID: String?
    let segments: [SpeechSegment]
    let spokenSHA256: String
    let nonce: String
    let expiresAt: Double

    fileprivate init(kind: String, status: String, turnID: String?, segments: [SpeechSegment], spokenSHA256: String,
                     nonce: String, expiresAt: Double) {
        self.kind = kind
        self.status = status
        self.turnID = turnID
        self.segments = segments
        self.spokenSHA256 = spokenSHA256
        self.nonce = nonce
        self.expiresAt = expiresAt
    }
}

/// Verifies speech tickets (`backend/voice/tickets.py`) before anything is spoken. `now` is the wall clock in seconds
/// since 1970 (the ticket's `exp` is the server's); nonces are remembered until their tickets expire, so a ticket is
/// spoken at most once.
nonisolated final class SpeechTicketVerifier {
    static let format = 1
    static let lifetime = 60

    private let crypto: any SpeechCrypto
    private let now: () -> Double
    private var seen: [String: Double] = [:]

    init(crypto: any SpeechCrypto, now: @escaping () -> Double = { Date().timeIntervalSince1970 }) {
        self.crypto = crypto
        self.now = now
    }

    private struct Payload: Decodable {
        let v: Int
        let kind: String
        let status: String
        let user: String
        let session: String
        let generation: Int
        let turn: String?
        let utterance: String
        let spokenSHA256: String
        let segments: [Signed]
        let iat: Int
        let exp: Int
        let nonce: String

        enum CodingKeys: String, CodingKey {
            case v, kind, status, user, session, generation, turn, utterance, segments, iat, exp, nonce
            case spokenSHA256 = "spoken_sha256"
        }
    }

    /// `[kind, values, sha256 of the spoken form]`.
    private struct Signed: Decodable {
        let kind: String
        let values: Bool
        let sha256: String

        init(from decoder: Decoder) throws {
            var c = try decoder.unkeyedContainer()
            kind = try c.decode(String.self)
            values = try c.decode(Bool.self)
            sha256 = try c.decode(String.self)
            guard c.isAtEnd else { throw DecodingError.dataCorruptedError(in: c, debugDescription: "extra") }
        }
    }

    /// The checks, in this order: a ticket and a key; shape; signature; format, lifetime and kind; expiry; user;
    /// session and generation; utterance; turn; every segment and the whole spoken text against their signed hashes;
    /// single use. `turnID` is the reply's recorded turn, the one the card shows.
    func verify(_ speech: VoiceSpeech, trust: SpeechTrust, turnID: String?) -> Result<VerifiedReadout, TicketRefusal> {
        guard let ticket = speech.ticket else { return .failure(.noTicket) }
        guard let key = trust.publicKey, key.count == 32 else { return .failure(.noKey) }
        let parts = ticket.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.count == 2, let body = Self.base64url(String(parts[0])), let signature = Self.base64url(String(parts[1])),
              signature.count == 64 else { return .failure(.malformed) }
        guard crypto.isValidSignature(signature, of: body, publicKey: key) else { return .failure(.forged) }
        guard let payload = try? JSONDecoder().decode(Payload.self, from: body), payload.v == Self.format,
              payload.exp - payload.iat > 0, payload.exp - payload.iat <= Self.lifetime else { return .failure(.malformed) }
        guard payload.kind == "answer" || payload.kind == "refusal" else { return .failure(.unknownKind) }
        guard now() < Double(payload.exp) else { return .failure(.expired) }
        guard let user = trust.userID, payload.user.lowercased() == user.lowercased() else { return .failure(.otherUser) }
        guard payload.session.lowercased() == trust.sessionID.lowercased(), payload.generation == trust.generation else {
            return .failure(.otherSession)
        }
        guard payload.utterance == crypto.sha256Hex(Data(trust.utteranceKey.utf8)) else { return .failure(.otherUtterance) }
        // An answer ticket names the reply's own turn; a refusal ticket names none, and is accepted only for a reply
        // that has none.
        let expectedTurn = turnID?.lowercased()
        guard payload.turn?.lowercased() == expectedTurn, (payload.kind == "answer") == (expectedTurn != nil) else {
            return .failure(.otherTurn)
        }
        let spoken = speech.segments
        let matches = spoken.count == payload.segments.count && !spoken.isEmpty && zip(spoken, payload.segments).allSatisfy {
            crypto.sha256Hex(Data($0.spoken.utf8)) == $1.sha256 && $0.kind == SegmentKind(wire: $1.kind) && $0.values == $1.values
        }
        let joined = spoken.map(\.spoken).joined(separator: " ")
        guard matches, joined == speech.spokenText, crypto.sha256Hex(Data(joined.utf8)) == payload.spokenSHA256 else {
            return .failure(.altered)
        }
        let at = now()
        seen = seen.filter { $0.value > at }
        guard seen[payload.nonce] == nil else { return .failure(.replayed) }
        seen[payload.nonce] = Double(payload.exp)
        return .success(VerifiedReadout(kind: payload.kind, status: payload.status, turnID: payload.turn, segments: spoken,
                                        spokenSHA256: payload.spokenSHA256, nonce: payload.nonce,
                                        expiresAt: Double(payload.exp)))
    }

    /// Whether a verified ticket is still within its lifetime (A13: an expired ticket is never rendered).
    func isFresh(_ readout: VerifiedReadout) -> Bool { now() < readout.expiresAt }

    static func base64url(_ text: String) -> Data? {
        guard !text.isEmpty, text.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-" || $0 == "_") }) else {
            return nil
        }
        var standard = text.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        standard += String(repeating: "=", count: (4 - standard.count % 4) % 4)
        return Data(base64Encoded: standard)
    }
}
