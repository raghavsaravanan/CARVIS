import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The answer part of `/v1` (05-api-v1.md: conversations, turn reads, and the typed question of M4-5) and the
/// rules the Call screen keeps: the text shown is exactly the server's, simulated is always labelled, evidence is
/// never called verified, and a retry after a timeout reuses the question's key. Pure Foundation
/// (ios/Tests/AnswerTests.swift).
nonisolated extension V1 {
    /// An item of `GET /v1/conversations`, and the 201 of `POST /v1/conversations`.
    struct Conversation: Decodable, Equatable, Identifiable {
        struct Vehicle: Decodable, Equatable {
            let vehicleID: String
            let snapshotID: String
            let year: Int?
            let make: String?
            let model: String?
            enum CodingKeys: String, CodingKey {
                case year, make, model
                case vehicleID = "vehicle_id"
                case snapshotID = "snapshot_id"
            }
        }

        let id: String
        let status: String
        let vehicle: Vehicle
        let simulated: Bool?

        var isOpen: Bool { status == "open" }
    }

    /// One cited record version of a turn (`evidence[]`), with the provenance of M4-2 (every field nullable).
    struct Evidence: Decodable, Equatable, Identifiable, Hashable {
        /// `unresolved` or `simulated` today; never `verified`. Unknown values are kept and shown as unresolved.
        enum Status: Equatable, Hashable {
            case unresolved, simulated, other(String)
        }

        let ordinal: Int
        let evidenceID: String
        let version: Int
        let status: Status
        let title: String?
        let publisher: String?
        let revision: String?
        let page: Int?
        let section: String?
        let table: String?
        let conditions: [String]?

        var id: String { "\(ordinal):\(evidenceID):\(version)" }

        enum CodingKeys: String, CodingKey {
            case ordinal, version, status, title, publisher, revision, page, section, table, conditions
            case evidenceID = "evidence_id"
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            ordinal = try c.decode(Int.self, forKey: .ordinal)
            evidenceID = try c.decode(String.self, forKey: .evidenceID)
            version = try c.decode(Int.self, forKey: .version)
            let raw = try c.decode(String.self, forKey: .status)
            status = raw == "unresolved" ? .unresolved : raw == "simulated" ? .simulated : .other(raw)
            title = try c.decodeIfPresent(String.self, forKey: .title)
            publisher = try c.decodeIfPresent(String.self, forKey: .publisher)
            revision = try c.decodeIfPresent(String.self, forKey: .revision)
            page = try c.decodeIfPresent(Int.self, forKey: .page)
            section = try c.decodeIfPresent(String.self, forKey: .section)
            table = try c.decodeIfPresent(String.self, forKey: .table)
            conditions = try c.decodeIfPresent([String].self, forKey: .conditions)
        }
    }

    /// A turn as the turn reads give it (`GET /v1/turns/{id}`, the conversation detail's items).
    struct Turn: Decodable, Equatable {
        /// How the turn was read aloud and where its warning stands, as the server records it (VC-4a).
        struct Delivery: Decodable, Equatable {
            /// "complete" or "interrupted" ("Not read to the end"); nil when not reported.
            let playback: String?
            /// "generated", "partial", "played" or "acknowledged"; nil when the turn has no warning.
            let warning: String?
            let noticed: Bool

            enum CodingKeys: String, CodingKey { case playback, warning, noticed }

            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                playback = try c.decodeIfPresent(String.self, forKey: .playback)
                warning = try c.decodeIfPresent(String.self, forKey: .warning)
                noticed = try c.decodeIfPresent(Bool.self, forKey: .noticed) ?? false
            }
        }

        let id: String
        let conversationID: String
        let createdAt: String
        let outcome: String
        let refusalReason: String?
        let questionText: String?
        let answerText: String?
        let textAvailable: Bool
        let evidence: [Evidence]
        /// Always present on a current server; absent is treated as not simulated, as the server marks it.
        let simulated: Bool
        /// VC-4a; absent from an older server.
        let delivery: Delivery?

        enum CodingKeys: String, CodingKey {
            case id, outcome, evidence, simulated, delivery
            case conversationID = "conversation_id"
            case createdAt = "created_at"
            case refusalReason = "refusal_reason"
            case questionText = "question_text"
            case answerText = "answer_text"
            case textAvailable = "text_available"
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = try c.decode(String.self, forKey: .id)
            conversationID = try c.decode(String.self, forKey: .conversationID)
            createdAt = try c.decode(String.self, forKey: .createdAt)
            outcome = try c.decode(String.self, forKey: .outcome)
            refusalReason = try c.decodeIfPresent(String.self, forKey: .refusalReason)
            questionText = try c.decodeIfPresent(String.self, forKey: .questionText)
            answerText = try c.decodeIfPresent(String.self, forKey: .answerText)
            textAvailable = try c.decode(Bool.self, forKey: .textAvailable)
            evidence = try c.decode([Evidence].self, forKey: .evidence)
            simulated = try c.decodeIfPresent(Bool.self, forKey: .simulated) ?? false
            delivery = try c.decodeIfPresent(Delivery.self, forKey: .delivery)
        }
    }

    /// `POST /v1/conversations/{id}/questions` 200: the text that would be spoken, and the turn it was recorded as.
    struct QuestionReply: Decodable, Equatable {
        let status: AnswerStatus
        let text: String
        let simulated: Bool
        /// Null when the text is not a recorded turn's (for example, answers unavailable before anything was recorded).
        let turn: Turn?

        enum CodingKeys: String, CodingKey { case status, text, simulated, turn }

        /// A voice session's answer as the card shows it (VC-3): the same fields, from the utterance reply.
        init(status: AnswerStatus, text: String, simulated: Bool, turn: Turn?) {
            self.status = status
            self.text = text
            self.simulated = simulated
            self.turn = turn
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            status = AnswerStatus(rawValue: try c.decode(String.self, forKey: .status))
            text = try c.decode(String.self, forKey: .text)
            simulated = try c.decode(Bool.self, forKey: .simulated)
            turn = try c.decodeIfPresent(Turn.self, forKey: .turn)
        }

        /// Simulated if the reply or its turn says so: the label is never dropped.
        var isSimulated: Bool { simulated || turn?.simulated == true }
        var evidence: [Evidence] { turn?.evidence ?? [] }
    }
}

/// The reply's `status`: `answered`, or a refusal with its reason. Unknown values are refusals.
nonisolated enum AnswerStatus: Equatable {
    case answered
    case refused(RefusalReason)

    init(rawValue: String) {
        self = rawValue == "answered" ? .answered : .refused(RefusalReason(rawValue: rawValue))
    }
}

/// Why CARVIS did not answer, in plain words shown with (never instead of) the server's text.
nonisolated enum RefusalReason: Equatable {
    case clarification, unsupported, incomplete, conflict, unverified, brainUnavailable
    case other(String)

    init(rawValue: String) {
        switch rawValue {
        case "clarification": self = .clarification
        case "unsupported": self = .unsupported
        case "incomplete": self = .incomplete
        case "conflict": self = .conflict
        case "unverified": self = .unverified
        case "brain_unavailable": self = .brainUnavailable
        default: self = .other(rawValue)
        }
    }

    var title: String {
        switch self {
        case .clarification: "CARVIS needs one more detail"
        case .unsupported: "Not in CARVIS coverage"
        case .incomplete: "Not enough in the records"
        case .conflict: "The sources disagree"
        case .unverified: "Could not be checked against a source"
        case .brainUnavailable: "Answers are unavailable right now"
        case .other: "CARVIS did not answer"
        }
    }

    var explanation: String {
        switch self {
        case .clarification:
            "Answer the question above in a new message so CARVIS can find the right record."
        case .unsupported:
            "CARVIS answers only the vehicles and topics in its coverage. Nothing is guessed outside it."
        case .incomplete:
            "The records for this vehicle do not hold everything a complete answer needs, so none was given."
        case .conflict:
            "The records give different values, and CARVIS does not choose between them."
        case .unverified:
            "CARVIS gives only what it can tie to a cited source, so this was not answered."
        case .brainUnavailable:
            "This is not a problem with your question. Try again later."
        case .other:
            "CARVIS gave no answer to this question."
        }
    }
}

/// The typed question as sent: `{"text"}` and nothing else, 1–2000 characters, not blank.
nonisolated struct QuestionBody: Encodable, Equatable {
    static let maxLength = 2000

    let text: String

    /// Trimmed text, or nil when it is blank or too long. Length counts Unicode scalars, as the server does.
    init?(_ raw: String) {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, text.unicodeScalars.count <= Self.maxLength else { return nil }
        self.text = text
    }

    static func path(conversationID: String) -> String { "/v1/conversations/\(conversationID)/questions" }

    /// `Idempotency-Key`: 1–128 of `A-Za-z0-9._:-`.
    static func isValidKey(_ key: String) -> Bool {
        (1...128).contains(key.utf8.count) && key.utf8.allSatisfy { byte in
            (48...57).contains(byte) || (65...90).contains(byte) || (97...122).contains(byte) || "._:-".utf8.contains(byte)
        }
    }

    static func newKey() -> String { UUID().uuidString }
}

nonisolated extension V1Client {
    /// The question request: the key is required, and no `X-Workspace-Id` (the conversation decides the workspace).
    func questionRequest(conversationID: String, body: QuestionBody, key: String, token: String) throws -> URLRequest {
        try makeRequest(.post, QuestionBody.path(conversationID: conversationID), body: body, workspace: nil,
                        idempotencyKey: key, token: token, timeout: Self.questionTimeout)
    }

    /// Sends one typed question. A retry must pass the same `key`: the server replays or re-evaluates it once.
    func ask(conversationID: String, body: QuestionBody, key: String) async throws -> V1.QuestionReply {
        guard QuestionBody.isValidKey(key) else { throw V1.Failure.invalid(code: "validation_failed", details: [:]) }
        return try await send(.post, QuestionBody.path(conversationID: conversationID), body: body, workspace: nil,
                              idempotencyKey: key, timeout: Self.questionTimeout)
    }

    /// The server answers within its own deadline (503 otherwise); the app waits a little longer than that.
    static let questionTimeout: TimeInterval = 30
}

/// What a failed question (or the conversation start before it) tells the technician, and what comes next.
nonisolated struct QuestionProblem: Equatable {
    enum Next: Equatable {
        /// "Try again" sends the same question with the same key.
        case retry
        /// Confirm the vehicle again in Garage (the snapshot is stale, archived or gone).
        case reconfirmVehicle
        /// The conversation ended; the next question starts a new one.
        case newConversation
        /// The session is over.
        case signedOut
        /// Nothing to do but read the message (or ask something else).
        case none
    }

    let message: String
    let next: Next

    var isRetryable: Bool { next == .retry }

    /// A failure of `POST /v1/conversations/{id}/questions`.
    static func question(_ failure: V1.Failure) -> QuestionProblem {
        switch failure {
        case .notFound:
            return QuestionProblem(message: "This conversation is no longer available. Send your question again to start a new one.",
                                   next: .newConversation)
        case .conflict(let code, _):
            switch code {
            case "conversation_ended":
                return QuestionProblem(message: "This conversation has ended. Send your question again to start a new one.",
                                       next: .newConversation)
            case "snapshot_stale":
                return QuestionProblem(message: "This vehicle changed since you confirmed it. Confirm it again in Garage.",
                                       next: .reconfirmVehicle)
            case "vehicle_archived":
                return QuestionProblem(message: "This vehicle is archived. Restore and confirm it in Garage.",
                                       next: .reconfirmVehicle)
            case "call_in_progress":
                return QuestionProblem(message: "A call is connecting or has stopped answering. End it, then ask again.",
                                       next: .none)
            case "stale_generation":
                // The key's question belongs to a call that is no longer current: never resend this key.
                return QuestionProblem(message: "This question was asked on a call that has ended. Send it again to ask it now.",
                                       next: .none)
            case "answers_unavailable":
                return QuestionProblem(message: "Typed answers are not available in this workspace yet. This is not a problem with your question.",
                                       next: .none)
            default:
                return common(failure)
            }
        case .invalid(let code, _) where code == "idempotency_key_reused":
            return QuestionProblem(message: "This question could not be sent. Send it again.", next: .none)
        case .invalid:
            return QuestionProblem(message: "A question is 1 to 2,000 characters. Check it and send again.", next: .none)
        case .unavailable(_, true):
            return QuestionProblem(message: "The answer did not arrive in time. Try again: the same question is sent, and it is answered once.",
                                   next: .retry)
        default:
            return common(failure)
        }
    }

    /// A failure of `POST /v1/conversations` (or of reading the open one) before the question was sent.
    static func conversation(_ failure: V1.Failure) -> QuestionProblem {
        switch failure {
        case .notFound:
            return QuestionProblem(message: "This vehicle's confirmation is no longer available. Confirm the vehicle again in Garage.",
                                   next: .reconfirmVehicle)
        case .conflict(let code, _) where code == "snapshot_stale":
            return QuestionProblem(message: "This vehicle changed since you confirmed it. Confirm it again in Garage.",
                                   next: .reconfirmVehicle)
        case .conflict(let code, _) where code == "vehicle_archived":
            return QuestionProblem(message: "This vehicle is archived. Restore and confirm it in Garage.",
                                   next: .reconfirmVehicle)
        case .conflict:
            return QuestionProblem(message: "CARVIS could not start a conversation right now. Send your question again shortly.",
                                   next: .none)
        case .unavailable(_, true):
            return QuestionProblem(message: "CARVIS is unavailable right now. Try again shortly.", next: .retry)
        default:
            return common(failure)
        }
    }

    private static func common(_ failure: V1.Failure) -> QuestionProblem {
        switch failure {
        case .unauthorized:
            return QuestionProblem(message: "Your session has ended. Sign in again.", next: .signedOut)
        case .rateLimited:
            return QuestionProblem(message: "Too many questions in a short time. Wait a moment, then try again.", next: .retry)
        case .transport:
            return QuestionProblem(message: "You appear to be offline. Connect, then try again.", next: .retry)
        case .unsupportedClient:
            return QuestionProblem(message: "This version of CARVIS is no longer supported. Update the app.", next: .none)
        case .unavailable(_, true):
            return QuestionProblem(message: "CARVIS is unavailable right now. Try again shortly.", next: .retry)
        default:
            return QuestionProblem(message: "CARVIS could not answer right now. Try again later.", next: .none)
        }
    }
}

/// Which conversation the next question goes to: the newest open one of the confirmed snapshot, else a new one.
nonisolated enum ConversationChoice {
    static func reusable(_ newestFirst: [V1.Conversation], snapshotID: String) -> V1.Conversation? {
        guard let newest = newestFirst.first, newest.isOpen, newest.vehicle.snapshotID == snapshotID else { return nil }
        return newest
    }
}

/// The typed-question screen: idle → sending → replied (answered or refused) or failed → (retry) sending.
/// One question in flight at a time; a retry is offered only for a retryable failure and reuses that question's key;
/// nothing is retried automatically.
nonisolated struct TypedQuestionMachine: Equatable {
    struct Pending: Equatable {
        let body: QuestionBody
        let key: String
    }

    struct Exchange: Equatable, Identifiable {
        let id: String   // the question's key: unique per question
        let question: String
        let reply: V1.QuestionReply

        var isAnswered: Bool { reply.status == .answered }
    }

    enum Phase: Equatable {
        case idle
        case sending(Pending)
        case replied(Exchange)
        case failed(Pending, QuestionProblem)
    }

    private(set) var phase: Phase = .idle
    /// Every reply of this screen, oldest first.
    private(set) var exchanges: [Exchange] = []

    var isSending: Bool { if case .sending = phase { true } else { false } }

    var canRetry: Bool {
        if case .failed(_, let problem) = phase { problem.isRetryable } else { false }
    }

    /// Starts a new question with a fresh key. Nil while one is in flight, for blank or too long text, or a bad key.
    mutating func submit(_ text: String, key: String) -> Pending? {
        guard !isSending, QuestionBody.isValidKey(key), let body = QuestionBody(text) else { return nil }
        let pending = Pending(body: body, key: key)
        phase = .sending(pending)
        return pending
    }

    /// The manual "Try again": the same question and the same key, only after a retryable failure.
    mutating func retry() -> Pending? {
        guard case .failed(let pending, let problem) = phase, problem.isRetryable else { return nil }
        phase = .sending(pending)
        return pending
    }

    /// The reply of the question in flight; a late reply of another key is ignored.
    mutating func receive(_ reply: V1.QuestionReply, for pending: Pending) {
        guard phase == .sending(pending) else { return }
        let exchange = Exchange(id: pending.key, question: pending.body.text, reply: reply)
        exchanges.append(exchange)
        phase = .replied(exchange)
    }

    mutating func fail(_ problem: QuestionProblem, for pending: Pending) {
        guard phase == .sending(pending) else { return }
        phase = .failed(pending, problem)
    }

    /// A spoken turn the voice session presented as current (ADR-0013, VC-1): listed with the replies, without
    /// changing a typed question in flight. Its `id` is unique per turn; a repeat of the same id is ignored.
    mutating func recordSpoken(question: String, reply: V1.QuestionReply, id: String) {
        guard !exchanges.contains(where: { $0.id == id }) else { return }
        exchanges.append(Exchange(id: id, question: question, reply: reply))
    }

    /// The failed question's text, to put back in the field when it cannot be retried as is.
    var failedQuestion: String? {
        if case .failed(let pending, let problem) = phase, !problem.isRetryable { pending.body.text } else { nil }
    }
}

/// What a source's status may be called: simulated, or "review status not shown". Never "verified".
nonisolated enum EvidenceStatusText {
    static func text(_ status: V1.Evidence.Status, simulated: Bool) -> String {
        if status == .simulated || simulated { return "Simulated source · Not for repair" }
        return "Review status not shown"
    }
}

/// "SimMotors · Rev B · page 112": only the parts the server sent.
nonisolated enum SourceLocator {
    static func line(_ evidence: V1.Evidence) -> String? {
        let parts = [evidence.publisher, evidence.revision, evidence.page.map { "page \($0)" }].compactMap { $0 }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }
}
