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

        let sessionID: String
        let generation: Int
        let speechKey: SpeechKey

        enum CodingKeys: String, CodingKey {
            case generation
            case sessionID = "session_id"
            case speechKey = "speech_key"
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

nonisolated enum VoiceSessionPath {
    static func start(conversationID: String) -> String { "/v1/conversations/\(conversationID)/voice-sessions" }
    static func utterances(sessionID: String) -> String { "/v1/voice-sessions/\(sessionID)/utterances" }
    static func end(sessionID: String) -> String { "/v1/voice-sessions/\(sessionID)/end" }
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
