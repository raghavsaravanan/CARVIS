import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The voice call part of `/v1` (05-api-v1.md, B5c; roadmap 15, M4-6b): start, bind and end, and what their failures
/// tell the technician. Start is not idempotent: it is sent without an `Idempotency-Key` and never retried automatically.
/// The bind nonce is held in memory for one bind and never stored or logged; the types here redact it.
/// Pure Foundation (ios/Tests/V1CallTests.swift). Provisional until live validation (release gate B5e).
nonisolated extension V1 {
    /// 201 of `POST /v1/conversations/{id}/calls`.
    struct CallStart: Decodable, Equatable, CustomStringConvertible, CustomDebugStringConvertible, CustomReflectable {
        let callID: String
        let generation: Int
        let bindNonce: String
        let bindExpiresAt: String?
        /// Exactly what the Vapi call is started with, as its `variableValues`; nothing is added or removed.
        let vapiVariables: [String: String]

        enum CodingKeys: String, CodingKey {
            case generation
            case callID = "call_id"
            case bindNonce = "bind_nonce"
            case bindExpiresAt = "bind_expires_at"
            case vapiVariables = "vapi_variables"
        }

        var description: String { "CallStart(callID: \(callID), generation: \(generation), nonce: <redacted>)" }
        var debugDescription: String { description }
        var customMirror: Mirror { Mirror(self, children: ["callID": callID, "generation": generation]) }
    }

    /// The bind body: `{vapi_call_id, bind_nonce}` and nothing else.
    struct BindBody: Encodable, Equatable, CustomStringConvertible, CustomDebugStringConvertible, CustomReflectable {
        let vapiCallID: String
        let bindNonce: String

        enum CodingKeys: String, CodingKey {
            case vapiCallID = "vapi_call_id"
            case bindNonce = "bind_nonce"
        }

        var description: String { "BindBody(nonce: <redacted>)" }
        var debugDescription: String { description }
        var customMirror: Mirror { Mirror(self, children: [:]) }
    }
}

/// The call routes. IDs come from the server; anything that could change the path is refused.
nonisolated enum V1CallPath {
    static func start(conversationID: String) throws -> String { "/v1/conversations/\(try safe(conversationID))/calls" }
    static func bind(callID: String) throws -> String { "/v1/calls/\(try safe(callID))/bind" }
    static func end(callID: String) throws -> String { "/v1/calls/\(try safe(callID))/end" }

    static func isSafeID(_ id: String) -> Bool {
        (1...128).contains(id.utf8.count) && id.utf8.allSatisfy { byte in
            (48...57).contains(byte) || (65...90).contains(byte) || (97...122).contains(byte) || byte == 45 || byte == 95
        }
    }

    private static func safe(_ id: String) throws -> String {
        guard isSafeID(id) else { throw V1.Failure.malformedResponse }
        return id
    }
}

nonisolated extension V1Client {
    /// The start request: no body, no `Idempotency-Key` (the route ignores one and a retry would start another call),
    /// no `X-Workspace-Id` (the conversation names its workspace).
    func callStartRequest(conversationID: String, token: String) throws -> URLRequest {
        try makeRequest(.post, V1CallPath.start(conversationID: conversationID), body: nil, workspace: nil,
                        idempotencyKey: nil, token: token, timeout: timeout)
    }

    func callBindRequest(callID: String, body: V1.BindBody, token: String) throws -> URLRequest {
        try makeRequest(.post, V1CallPath.bind(callID: callID), body: body, workspace: nil, idempotencyKey: nil,
                        token: token, timeout: Self.bindTimeout)
    }

    func callEndRequest(callID: String, token: String) throws -> URLRequest {
        try makeRequest(.post, V1CallPath.end(callID: callID), body: nil, workspace: nil, idempotencyKey: nil,
                        token: token, timeout: timeout)
    }

    /// Sent once. A POST without a key is never repeated by `V1Client`, not even after a 401.
    func startCall(conversationID: String) async throws -> V1.CallStart {
        let start: V1.CallStart = try await send(.post, V1CallPath.start(conversationID: conversationID))
        guard V1CallPath.isSafeID(start.callID), !start.vapiVariables.isEmpty else { throw V1.Failure.malformedResponse }
        return start
    }

    /// Safe to repeat for the same Vapi call (the server confirms it again); the app sends it once per call.
    func bindCall(callID: String, vapiCallID: String, nonce: String) async throws {
        _ = try await sendRaw(.post, V1CallPath.bind(callID: callID), body: V1.BindBody(vapiCallID: vapiCallID, bindNonce: nonce),
                              timeout: Self.bindTimeout)
    }

    /// 204, also when the call is already over.
    func endCall(callID: String) async throws {
        try await sendEmpty(.post, V1CallPath.end(callID: callID))
    }

    /// The server asks Vapi twice within 10 s; the app waits a little longer than that.
    static let bindTimeout: TimeInterval = 15
}

/// A failed voice step, with copy for the Call screen. `voiceUnavailable` is a 5xx (503 `ingress_not_v2` until B5e):
/// voice is off, typed questions stay available.
nonisolated struct V1VoiceError: LocalizedError, Equatable {
    let problem: QuestionProblem
    let voiceUnavailable: Bool

    init(_ problem: QuestionProblem, voiceUnavailable: Bool = false) {
        self.problem = problem
        self.voiceUnavailable = voiceUnavailable
    }

    var errorDescription: String? { problem.message }

    static let unavailableMessage = "Voice is not available right now. You can still type your question."

    /// A failure of call start or bind. Nothing here asks for an automatic retry; "Start call" is the technician's.
    static func call(_ failure: V1.Failure) -> V1VoiceError {
        switch failure {
        case .unavailable:
            return V1VoiceError(QuestionProblem(message: unavailableMessage, next: .none), voiceUnavailable: true)
        case .notFound:
            return V1VoiceError(QuestionProblem(message: "This conversation is no longer available. Start the call again.",
                                                next: .newConversation))
        case .conflict(let code, _):
            switch code {
            case "conversation_ended":
                return V1VoiceError(QuestionProblem(message: "This conversation has ended. Start the call again to begin a new one.",
                                                    next: .newConversation))
            case "snapshot_stale":
                return V1VoiceError(QuestionProblem(message: "This vehicle changed since you confirmed it. Confirm it again in Garage.",
                                                    next: .reconfirmVehicle))
            case "vehicle_archived":
                return V1VoiceError(QuestionProblem(message: "This vehicle is archived. Restore and confirm it in Garage.",
                                                    next: .reconfirmVehicle))
            case "stale_generation":
                return V1VoiceError(QuestionProblem(message: "This call is no longer current. Start a new call.", next: .none))
            case "bind_conflict":
                return V1VoiceError(QuestionProblem(message: "This call is already connected elsewhere. Start a new call.",
                                                    next: .none))
            default:
                return V1VoiceError(QuestionProblem(message: "The call could not start. Start it again shortly.", next: .none))
            }
        case .forbidden:
            // 403 `bind_unverified`: the voice service did not confirm this call.
            return V1VoiceError(QuestionProblem(message: "CARVIS could not confirm this call with the voice service. Start a new call.",
                                                next: .none))
        case .rateLimited:
            return V1VoiceError(QuestionProblem(message: "Too many calls in a short time. Wait a moment, then start again.",
                                                next: .none))
        case .unauthorized:
            return V1VoiceError(QuestionProblem(message: "Your session has ended. Sign in again.", next: .signedOut))
        case .transport:
            return V1VoiceError(QuestionProblem(message: "You appear to be offline. Connect, then start the call again.",
                                                next: .none))
        case .unsupportedClient:
            return V1VoiceError(QuestionProblem(message: "This version of CARVIS is no longer supported. Update the app.",
                                                next: .none))
        case .invalid, .malformedResponse:
            return V1VoiceError(QuestionProblem(message: "The call could not start. Try again later.", next: .none))
        }
    }

    /// A failure to open the conversation before the call starts (as for typed questions, M4-6a).
    static func conversation(_ failure: V1.Failure) -> V1VoiceError {
        V1VoiceError(QuestionProblem.conversation(failure))
    }
}

/// Which voice backend the app uses, read once at launch from the Info key `CarvisV1Voice`. Only a Debug build sets it,
/// and only when built with `CARVIS_V1_VOICE=YES` (the "Use this Mac's backend (Debug)" build phase). Absent, it is off:
/// the legacy `/conversation/sessions` voice path is used unchanged.
nonisolated enum V1VoiceSwitch {
    static let infoKey = "CarvisV1Voice"

    static func isOn(_ value: Any?) -> Bool {
        if let flag = value as? Bool { return flag }
        if let text = value as? String {
            return ["yes", "true", "1"].contains(text.trimmingCharacters(in: .whitespacesAndNewlines).lowercased())
        }
        return false
    }
}
