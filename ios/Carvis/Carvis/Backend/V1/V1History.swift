import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// History and feedback over `/v1` (05-api-v1.md: `GET /v1/conversations`, `GET /v1/conversations/{id}`,
/// `POST`/`DELETE /v1/turns/{id}/feedback`; backend `api_v1/history.py`, `api_v1/feedback.py`). Workspace-scoped:
/// `X-Workspace-Id` names the selected workspace, never authority. The text shown is the server's own; a turn with
/// `text_available: false` shows neutral copy, never an error. Pure Foundation (ios/Tests/HistoryAccountTests.swift).
nonisolated extension V1 {
    /// An item of `GET /v1/conversations`.
    struct ConversationSummary: Decodable, Equatable, Identifiable, Hashable {
        struct Vehicle: Decodable, Equatable, Hashable {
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

            var title: String { HistoryText.vehicleTitle(year: year, make: make, model: model) }
        }

        let id: String
        let status: String
        let endReason: String?
        let createdAt: String
        let lastActivityAt: String
        let endedAt: String?
        let vehicle: Vehicle
        let turnCount: Int
        /// At most 120 characters of the first question still held; null when none is held.
        let preview: String?
        /// Absent from an older server: not claimed either way, so it is shown as not simulated only when false.
        let simulated: Bool?

        enum CodingKeys: String, CodingKey {
            case id, status, vehicle, preview, simulated
            case endReason = "end_reason"
            case createdAt = "created_at"
            case lastActivityAt = "last_activity_at"
            case endedAt = "ended_at"
            case turnCount = "turn_count"
        }

        var isOpen: Bool { status == "open" }
    }

    /// The caller's own report on a turn (B6b), with its comment while one is held (B8b).
    struct TurnFeedback: Decodable, Equatable, Hashable {
        let id: String
        let kind: FeedbackKind
        let comment: String?
        let createdAt: String
        enum CodingKeys: String, CodingKey {
            case id, kind, comment
            case createdAt = "created_at"
        }

        init(id: String, kind: FeedbackKind, comment: String?, createdAt: String) {
            self.id = id
            self.kind = kind
            self.comment = comment
            self.createdAt = createdAt
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = try c.decode(String.self, forKey: .id)
            kind = FeedbackKind(rawValue: try c.decode(String.self, forKey: .kind))
            comment = try c.decodeIfPresent(String.self, forKey: .comment)
            createdAt = try c.decode(String.self, forKey: .createdAt)
        }
    }

    /// `POST /v1/turns/{id}/feedback` 201: `{id, turn_id, kind, created_at}`, never the comment.
    struct FeedbackCreated: Decodable, Equatable {
        let id: String
        let turnID: String
        let kind: FeedbackKind
        let createdAt: String
        enum CodingKeys: String, CodingKey {
            case id, kind
            case turnID = "turn_id"
            case createdAt = "created_at"
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = try c.decode(String.self, forKey: .id)
            turnID = try c.decode(String.self, forKey: .turnID)
            kind = FeedbackKind(rawValue: try c.decode(String.self, forKey: .kind))
            createdAt = try c.decode(String.self, forKey: .createdAt)
        }
    }

    /// A turn of a conversation's detail: the turn of the answer reads (`V1.Turn`) and the caller's report on it.
    struct HistoryTurn: Decodable, Equatable, Identifiable {
        let turn: Turn
        let feedback: TurnFeedback?

        var id: String { turn.id }

        enum CodingKeys: String, CodingKey { case feedback }

        init(turn: Turn, feedback: TurnFeedback?) {
            self.turn = turn
            self.feedback = feedback
        }

        init(from decoder: Decoder) throws {
            turn = try Turn(from: decoder)
            feedback = try decoder.container(keyedBy: CodingKeys.self).decodeIfPresent(TurnFeedback.self, forKey: .feedback)
        }

        func with(feedback: TurnFeedback?) -> HistoryTurn { HistoryTurn(turn: turn, feedback: feedback) }
    }

    /// `GET /v1/conversations/{id}`: the conversation, its full vehicle snapshot and a page of its turns.
    struct ConversationDetail: Decodable, Equatable {
        struct Snapshot: Decodable, Equatable {
            /// The snapshot's `config` as the server stores it (migration 0005, `vehicle_snapshots_confirm`): `year`, `make`,
            /// `model` at the top, and each variant attribute under `attributes` as `{state, value}`. Only a `known` trim
            /// with a text value is shown; `unknown`, `not_applicable`, a missing attribute or another type shows none.
            struct Config: Decodable, Equatable {
                let year: Int?
                let make: String?
                let model: String?
                let trim: String?

                private enum CodingKeys: String, CodingKey { case year, make, model, attributes }
                private struct Attributes: Decodable { let trim: Attribute? }
                private struct Attribute: Decodable {
                    let state: String
                    let value: String?
                    private enum CodingKeys: String, CodingKey { case state, value }
                    init(from decoder: Decoder) throws {
                        let container = try decoder.container(keyedBy: CodingKeys.self)
                        state = try container.decode(String.self, forKey: .state)
                        value = try? container.decodeIfPresent(String.self, forKey: .value)
                    }
                }

                init(from decoder: Decoder) throws {
                    let container = try decoder.container(keyedBy: CodingKeys.self)
                    year = try container.decodeIfPresent(Int.self, forKey: .year)
                    make = try container.decodeIfPresent(String.self, forKey: .make)
                    model = try container.decodeIfPresent(String.self, forKey: .model)
                    let attribute = (try? container.decodeIfPresent(Attributes.self, forKey: .attributes))??.trim
                    let value = attribute?.state == "known" ? attribute?.value : nil
                    trim = value?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false ? value : nil
                }
            }
            let id: String
            let vehicleID: String
            let vehicleVersion: Int
            let config: Config
            let confirmedAt: String
            enum CodingKeys: String, CodingKey {
                case id, config
                case vehicleID = "vehicle_id"
                case vehicleVersion = "vehicle_version"
                case confirmedAt = "confirmed_at"
            }

            var title: String {
                let base = HistoryText.vehicleTitle(year: config.year, make: config.make, model: config.model)
                return [base, config.trim].compactMap { $0 }.joined(separator: " ")
            }
        }

        let id: String
        let status: String
        let endReason: String?
        let createdAt: String
        let lastActivityAt: String
        let endedAt: String?
        let vehicle: Snapshot
        let turns: Page<HistoryTurn>
        let simulated: Bool?

        enum CodingKeys: String, CodingKey {
            case id, status, vehicle, turns, simulated
            case endReason = "end_reason"
            case createdAt = "created_at"
            case lastActivityAt = "last_activity_at"
            case endedAt = "ended_at"
        }

        var isOpen: Bool { status == "open" }
    }
}

nonisolated extension V1.Page: Equatable where Item: Equatable {
    static func == (a: Self, b: Self) -> Bool { a.items == b.items && a.nextCursor == b.nextCursor }
}

/// The report categories (P13). An unknown value from a newer server is kept and shown generically.
nonisolated enum FeedbackKind: Equatable, Hashable, Sendable {
    case incorrect, unhelpful, missing
    case other(String)

    init(rawValue: String) {
        switch rawValue {
        case "incorrect": self = .incorrect
        case "unhelpful": self = .unhelpful
        case "missing": self = .missing
        default: self = .other(rawValue)
        }
    }

    var rawValue: String {
        switch self {
        case .incorrect: "incorrect"
        case .unhelpful: "unhelpful"
        case .missing: "missing"
        case .other(let raw): raw
        }
    }

    static let choices: [FeedbackKind] = [.incorrect, .unhelpful, .missing]

    var title: String {
        switch self {
        case .incorrect: "Incorrect information"
        case .unhelpful: "Not useful"
        case .missing: "Missing information"
        case .other: "Reported"
        }
    }
}

/// The feedback body: `{kind, comment?}` and nothing else. The comment is optional, 1–500 characters, not only
/// white space; it is sent only while `features.feedback_comment` of `GET /v1/me` is true.
nonisolated struct FeedbackBody: Encodable, Equatable, Sendable {
    static let maxComment = 500

    let kind: String
    let comment: String?

    /// Nil when the kind is not one the server accepts, or the comment is too long or not allowed now.
    /// A blank comment counts as none.
    init?(kind: FeedbackKind, comment raw: String?, commentsAllowed: Bool) {
        guard FeedbackKind.choices.contains(kind) else { return nil }
        let trimmed = raw?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if trimmed.isEmpty {
            comment = nil
        } else {
            guard commentsAllowed, trimmed.unicodeScalars.count <= Self.maxComment else { return nil }
            comment = trimmed
        }
        self.kind = kind.rawValue
    }

    enum CodingKeys: String, CodingKey { case kind, comment }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(kind, forKey: .kind)
        try c.encodeIfPresent(comment, forKey: .comment)
    }
}

/// The history and feedback routes. IDs come from the server; anything that could change the path is refused.
nonisolated enum HistoryPath {
    static let conversations = "/v1/conversations"
    static func conversation(_ id: String) throws -> String { "/v1/conversations/\(try safe(id))" }
    static func feedback(turnID: String) throws -> String { "/v1/turns/\(try safe(turnID))/feedback" }

    static func isSafeID(_ id: String) -> Bool {
        (1...128).contains(id.utf8.count) && id.utf8.allSatisfy { byte in
            (48...57).contains(byte) || (65...90).contains(byte) || (97...122).contains(byte) || byte == 45 || byte == 95
        }
    }

    /// `Idempotency-Key`: 1–128 of `A-Za-z0-9._:-`.
    static func isValidKey(_ key: String) -> Bool {
        (1...128).contains(key.utf8.count) && key.utf8.allSatisfy { byte in
            (48...57).contains(byte) || (65...90).contains(byte) || (97...122).contains(byte) || "._:-".utf8.contains(byte)
        }
    }

    static func newKey() -> String { UUID().uuidString }

    static func safe(_ id: String) throws -> String {
        guard isSafeID(id) else { throw V1.Failure.malformedResponse }
        return id
    }

    static let pageLimit = 50

    static func pageQuery(_ cursor: String?) -> [URLQueryItem] {
        var query = [URLQueryItem(name: "limit", value: String(pageLimit))]
        if let cursor { query.append(URLQueryItem(name: "cursor", value: cursor)) }
        return query
    }
}

nonisolated extension V1Client {
    // Requests, built exactly as sent (the tests read them). Every history route is workspace-scoped.

    func conversationsRequest(workspace: String?, cursor: String?, token: String) throws -> URLRequest {
        try makeRequest(.get, HistoryPath.conversations, query: HistoryPath.pageQuery(cursor), body: nil,
                        workspace: workspace, idempotencyKey: nil, token: token, timeout: timeout)
    }

    func conversationDetailRequest(id: String, workspace: String?, cursor: String?, token: String) throws -> URLRequest {
        try makeRequest(.get, HistoryPath.conversation(id), query: HistoryPath.pageQuery(cursor), body: nil,
                        workspace: workspace, idempotencyKey: nil, token: token, timeout: timeout)
    }

    func createFeedbackRequest(turnID: String, body: FeedbackBody, key: String, workspace: String?,
                               token: String) throws -> URLRequest {
        guard HistoryPath.isValidKey(key) else { throw V1.Failure.invalid(code: "validation_failed", details: [:]) }
        return try makeRequest(.post, HistoryPath.feedback(turnID: turnID), body: body, workspace: workspace,
                               idempotencyKey: key, token: token, timeout: timeout)
    }

    func deleteFeedbackRequest(turnID: String, workspace: String?, token: String) throws -> URLRequest {
        try makeRequest(.delete, HistoryPath.feedback(turnID: turnID), body: nil, workspace: workspace,
                        idempotencyKey: nil, token: token, timeout: timeout)
    }

    // Sends. Each is sent once; the screen offers "Try again" only where that is safe.

    func conversationsPage(workspace: String?, cursor: String?) async throws -> V1.Page<V1.ConversationSummary> {
        try await send(.get, HistoryPath.conversations, query: HistoryPath.pageQuery(cursor), workspace: workspace)
    }

    func conversationDetail(id: String, workspace: String?, cursor: String?) async throws -> V1.ConversationDetail {
        try await send(.get, HistoryPath.conversation(id), query: HistoryPath.pageQuery(cursor), workspace: workspace)
    }

    /// With the key of this draft: a manual retry after a retryable failure replays, never adds a second report.
    func createFeedback(turnID: String, body: FeedbackBody, key: String, workspace: String?) async throws -> V1.FeedbackCreated {
        guard HistoryPath.isValidKey(key) else { throw V1.Failure.invalid(code: "validation_failed", details: [:]) }
        return try await send(.post, HistoryPath.feedback(turnID: turnID), body: body, workspace: workspace,
                              idempotencyKey: key)
    }

    func deleteFeedback(turnID: String, workspace: String?) async throws {
        try await sendEmpty(.delete, HistoryPath.feedback(turnID: turnID), workspace: workspace)
    }
}

/// Words the History screens use for what the server sent, and for what it did not.
nonisolated enum HistoryText {
    /// `text_available: false`: neutral, never an error, and never a claim about why.
    static let textUnavailable = "Text no longer available"
    static let textUnavailableDetail = "CARVIS keeps conversation text for up to 90 days. The text of this turn is not held; "
        + "its outcome and sources remain."
    static let questionUnavailable = "Question text not available"
    static let noPreview = "Text no longer available"
    static let noTurns = "No questions in this conversation"

    static func vehicleTitle(year: Int?, make: String?, model: String?) -> String {
        let parts = [year.map(String.init), make, model].compactMap { $0 }.filter { !$0.isEmpty }
        return parts.isEmpty ? "Vehicle" : parts.joined(separator: " ")
    }

    /// The preview line of a list item: the server's preview, else neutral copy (or "no questions").
    static func preview(_ item: V1.ConversationSummary) -> String {
        if let preview = item.preview, !preview.isEmpty { return preview }
        return item.turnCount == 0 ? noTurns : noPreview
    }

    /// The status of a turn's reply, as the Call screen shows it: `answered`, or the refusal with its reason.
    /// `refused` carries its reason in `refusal_reason`; `clarification` and `error` are their own outcomes.
    static func status(_ turn: V1.Turn) -> AnswerStatus {
        switch turn.outcome {
        case "answered": return .answered
        case "clarification": return .refused(.clarification)
        case "refused": return .refused(RefusalReason(rawValue: turn.refusalReason ?? ""))
        default: return .refused(RefusalReason(rawValue: turn.refusalReason ?? turn.outcome))
        }
    }

    static func endReason(_ reason: String?) -> String? {
        switch reason {
        case "superseded": "Ended when a new conversation started"
        case "vehicle_archived": "Ended when the vehicle was archived"
        case "user": "Ended"
        case .some: "Ended"
        case .none: nil
        }
    }
}

/// What a failed history or feedback request tells the technician, and what comes next.
nonisolated struct HistoryProblem: Equatable, Sendable {
    enum Next: Equatable, Sendable {
        /// "Try again" (a read again, or the same report with the same key).
        case retry
        /// The conversation or turn is gone for this caller: say so, offer nothing else.
        case gone
        /// Read the conversation again (the report exists already).
        case reload
        /// Comments are off: send without one.
        case dropComment
        case signedOut
        case none
    }

    let message: String
    let next: Next
    /// True when a write got no readable answer, so its outcome is unknown (`unknownOutcome`).
    var outcomeUnknown = false

    var isRetryable: Bool { next == .retry }

    /// The card title: `known` ("Not sent", "Not removed") only when the server's answer says so.
    func title(_ known: String) -> String { outcomeUnknown ? "Not confirmed" : known }

    static func read(_ failure: V1.Failure) -> HistoryProblem {
        switch failure {
        case .notFound:
            return HistoryProblem(message: "This conversation is no longer in your history here.", next: .gone)
        case .invalid:
            return HistoryProblem(message: "History could not be read for this workspace. Choose the workspace again.",
                                  next: .none)
        default:
            return common(failure, what: "History could not be loaded")
        }
    }

    static func feedback(_ failure: V1.Failure) -> HistoryProblem {
        switch failure {
        case .notFound:
            return HistoryProblem(message: "This answer is no longer in your history, so it cannot be reported.", next: .gone)
        case .conflict(let code, _) where code == "feedback_exists":
            return HistoryProblem(message: "This answer already has your report. It is shown below.", next: .reload)
        case .conflict:
            return HistoryProblem(message: "The report could not be sent. Read the conversation again.", next: .reload)
        case .invalid(let code, _) where code == "feedback_comment_disabled":
            return HistoryProblem(message: "Comments are turned off. Send the report without one.", next: .dropComment)
        case .invalid(let code, _) where code == "idempotency_key_reused":
            return HistoryProblem(message: "The report could not be sent. Send it again.", next: .none)
        case .invalid:
            return HistoryProblem(message: "A comment is 1 to 500 characters. Check it and send again.", next: .none)
        case .transport, .malformedResponse:
            // Try again resends the same report with the same Idempotency-Key, so it is stored at most once.
            return unknownOutcome(failure, whether: "the report was sent")
        default:
            return common(failure, what: "The report was not sent")
        }
    }

    static func removeFeedback(_ failure: V1.Failure) -> HistoryProblem {
        switch failure {
        case .notFound:
            return HistoryProblem(message: "This answer is no longer in your history here. Its report is removed with your "
                                  + "account or membership.", next: .gone)
        case .invalid:
            return HistoryProblem(message: "The report could not be removed for this workspace.", next: .none)
        case .transport, .malformedResponse:
            // `DELETE …/feedback` answers 204 also when there is no report, so removing again is safe.
            return unknownOutcome(failure, whether: "the report was removed")
        default:
            return common(failure, what: "The report was not removed")
        }
    }

    /// A write with no readable answer: the server may or may not have done it, so the copy never says it was not done.
    static func unknownOutcome(_ failure: V1.Failure, whether outcome: String) -> HistoryProblem {
        let cause = failure == .malformedResponse ? "CARVIS answered, but the reply could not be read"
            : "No answer arrived (you may be offline, or the request timed out)"
        return HistoryProblem(message: "\(cause), so CARVIS cannot tell whether \(outcome). "
                              + "Try again to check: sending it again is safe and does not repeat it.", next: .retry,
                              outcomeUnknown: true)
    }

    private static func common(_ failure: V1.Failure, what: String) -> HistoryProblem {
        switch failure {
        case .unauthorized:
            return HistoryProblem(message: "Your session has ended. Sign in again.", next: .signedOut)
        case .forbidden:
            return HistoryProblem(message: "\(what): this is not allowed for your account here.", next: .none)
        case .rateLimited:
            return HistoryProblem(message: "\(what): too many requests. Wait a moment, then try again.", next: .retry)
        case .transport:
            return HistoryProblem(message: "\(what): no answer arrived (you may be offline). Connect, then try again.",
                                  next: .retry)
        case .unsupportedClient:
            return HistoryProblem(message: "This version of CARVIS is no longer supported. Update the app.", next: .none)
        case .unavailable(_, true):
            return HistoryProblem(message: "\(what): CARVIS is unavailable right now. Try again shortly.", next: .retry)
        case .malformedResponse:
            return HistoryProblem(message: "\(what): CARVIS sent a reply this app cannot read.", next: .none)
        default:
            return HistoryProblem(message: "\(what). Try again later.", next: .none)
        }
    }
}
