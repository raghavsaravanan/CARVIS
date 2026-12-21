import Foundation

/// Voice sessions over `/v1` (ADR-0013; VC-2 routes, VC-3 speech). Behind `CARVIS_VOICE_SESSIONS` on the server, off by
/// default: off, session start answers 404 and the loop falls back to the typed-question route, whose replies are shown
/// and never spoken. Contract: docs/architecture/05-api-v1.md.
nonisolated extension V1 {
    /// `POST /v1/conversations/{id}/voice-sessions` 201.
    struct VoiceSessionStart: Decodable, Equatable {
        struct SpeechKey: Decodable, Equatable {
            let algorithm: String
            let keyID: String
            /// The raw 32-byte Ed25519 public key, base64url.
            let publicKey: String

            enum CodingKeys: String, CodingKey {
                case algorithm
                case keyID = "key_id"
                case publicKey = "public_key"
            }
        }

        /// One of the caller's turns whose warning was not heard in full (VC-4a).
        struct UnresolvedWarning: Decodable, Equatable {
            let turnID: String
            /// "partial", or "generated": never confirmed as read on a session that is over.
            let state: String
            let vehicleID: String
            let noticed: Bool

            enum CodingKeys: String, CodingKey {
                case state, noticed
                case turnID = "turn_id"
                case vehicleID = "vehicle_id"
            }
        }

        let sessionID: String
        let generation: Int
        let speechKey: SpeechKey
        /// VC-4a; absent from an older server, which records no warning state.
        let unresolvedWarnings: [UnresolvedWarning]

        enum CodingKeys: String, CodingKey {
            case generation
            case sessionID = "session_id"
            case speechKey = "speech_key"
            case unresolvedWarnings = "unresolved_warnings"
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            sessionID = try c.decode(String.self, forKey: .sessionID)
            generation = try c.decode(Int.self, forKey: .generation)
            speechKey = try c.decode(SpeechKey.self, forKey: .speechKey)
            unresolvedWarnings = try c.decodeIfPresent([UnresolvedWarning].self, forKey: .unresolvedWarnings) ?? []
        }

        /// The warnings to restore: each belongs to its turn's vehicle (the voice loop has no job yet).
        var restored: [RestoredWarning] {
            unresolvedWarnings.map {
                RestoredWarning(turnID: $0.turnID, context: WarningContext(vehicle: $0.vehicleID, job: nil),
                                noticed: $0.noticed, unconfirmed: $0.state != "partial")
            }
        }
    }

    /// `POST /v1/voice-sessions/{id}/utterances` 200.
    struct UtteranceReply: Decodable, Equatable {
        let kind: String
        let status: String?
        let control: String?
        let turn: Turn?
        let text: String
        let speech: VoiceSpeech
        let contextVersion: Int

        enum CodingKeys: String, CodingKey {
            case kind, status, control, turn, text, speech
            case contextVersion = "context_version"
        }
    }
}

nonisolated struct UtteranceBody: Encodable, Equatable {
    let transcript: String
}

/// `POST /v1/turns/{id}/delivery` (VC-4a): one report, as the server's schema has it. Playback has no way to say
/// `acknowledged`; only `acknowledge` with `via: tap` does.
nonisolated struct DeliveryBody: Encodable, Equatable {
    let report: DeliveryReport

    init(_ report: DeliveryReport) { self.report = report }

    private enum Keys: String, CodingKey { case kind, delivery, segment, segments, warning, via }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: Keys.self)
        switch report {
        case .playback(let complete, let segment, let of, let warning):
            try c.encode("playback", forKey: .kind)
            try c.encode(complete ? "complete" : "interrupted", forKey: .delivery)
            try c.encode(segment, forKey: .segment)
            try c.encode(of, forKey: .segments)
            // Only partial or played; anything else is left out (unchanged on the server).
            if let warning, warning == .partial || warning == .played { try c.encode(warning.rawValue, forKey: .warning) }
        case .notice:
            try c.encode("notice", forKey: .kind)
        case .acknowledge:
            try c.encode("acknowledge", forKey: .kind)
            try c.encode("tap", forKey: .via)
        }
    }
}

nonisolated enum VoiceSessionPath {
    static func start(conversationID: String) -> String { "/v1/conversations/\(conversationID)/voice-sessions" }
    static func utterances(sessionID: String) -> String { "/v1/voice-sessions/\(sessionID)/utterances" }
    static func end(sessionID: String) -> String { "/v1/voice-sessions/\(sessionID)/end" }
    static func delivery(turnID: String) -> String { "/v1/turns/\(turnID)/delivery" }
}

nonisolated extension V1Client {
    /// Starts a voice session on the conversation (no body, not idempotent).
    func startVoiceSession(conversationID: String) async throws -> V1.VoiceSessionStart {
        try await send(.post, VoiceSessionPath.start(conversationID: conversationID), workspace: nil)
    }

    /// One utterance; a retry, "repeat" or "continue" sends the same transcript with the same key.
    func sendUtterance(sessionID: String, transcript: String, key: String) async throws -> V1.UtteranceReply {
        guard QuestionBody.isValidKey(key) else { throw V1.Failure.invalid(code: "validation_failed", details: [:]) }
        return try await send(.post, VoiceSessionPath.utterances(sessionID: sessionID),
                              body: UtteranceBody(transcript: transcript), workspace: nil, idempotencyKey: key,
                              timeout: Self.questionTimeout)
    }

    func endVoiceSession(sessionID: String) async throws {
        try await sendEmpty(.post, VoiceSessionPath.end(sessionID: sessionID))
    }

    /// Reports how a spoken turn was delivered, the notice, or the technician's acknowledgement (VC-4a).
    func reportDelivery(turnID: String, _ report: DeliveryReport) async throws {
        _ = try await sendRaw(.post, VoiceSessionPath.delivery(turnID: turnID), body: DeliveryBody(report))
    }
}

nonisolated extension VoiceReply {
    /// The utterance reply as the loop uses it. `trust` is what the app itself holds (never the reply's); an unknown
    /// `kind` is a phrase.
    init(_ reply: V1.UtteranceReply, trust: SpeechTrust, transcript: String) {
        let kind: Kind
        switch reply.kind {
        case "answer": kind = .answer
        case "clarification": kind = .clarification
        case "control": kind = .control(reply.control)
        default: kind = .phrase
        }
        // The card is built from the turn record (M7): its stored text when there is one.
        let card: V1.QuestionReply? = kind == .answer
            ? V1.QuestionReply(status: AnswerStatus(rawValue: reply.status ?? "unverified"),
                               text: reply.turn?.answerText ?? reply.text, simulated: reply.turn?.simulated ?? true,
                               turn: reply.turn)
            : nil
        self.init(kind: kind, reply: card, text: reply.text, speech: reply.speech, trust: trust, transcript: transcript)
    }
}
