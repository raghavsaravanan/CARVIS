import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The account routes over `/v1` (05-api-v1.md "Account lifecycle"; backend `api_v1/account.py`, `api_v1/export.py`):
/// `GET /v1/me/export`, `DELETE /v1/me`, `GET /v1/me/deletion`, `POST /v1/me/restore`, and a shop's owners
/// (`GET /v1/workspaces/{id}/members`, `PUT /v1/workspaces/{id}/owners/{user_id}`). All user-scoped: no
/// `X-Workspace-Id`; the shop is the path's. None takes an `Idempotency-Key`, and none is ever sent twice by itself.
/// Pure Foundation (ios/Tests/HistoryAccountTests.swift).
/// `V1.Member` (`GET /v1/workspaces/{id}/members`) is declared with the manager routes (M4-10, V1Manager.swift).
nonisolated extension V1.Member {
    var isOwner: Bool { role == "owner" }
}

nonisolated extension V1.Deletion {
    var isDeleting: Bool { status == "deleting" }
}

nonisolated enum AccountPath {
    static let me = "/v1/me"
    static let deletion = "/v1/me/deletion"
    static let restore = "/v1/me/restore"
    static let export = "/v1/me/export"
    static func owner(_ workspaceID: String, userID: String) throws -> String {
        "/v1/workspaces/\(try HistoryPath.safe(workspaceID))/owners/\(try HistoryPath.safe(userID))"
    }

    /// The typed confirmation of `DELETE /v1/me` (P12delete): exactly this word, in capitals.
    static let deletionWord = "DELETE"
}

nonisolated extension V1Client {
    /// The server builds the whole document first, for up to 5 minutes; the app waits a little longer.
    static let exportTimeout: TimeInterval = 330

    func exportRequest(token: String) throws -> URLRequest {
        try makeRequest(.get, AccountPath.export, body: nil, workspace: nil, idempotencyKey: nil, token: token,
                        timeout: Self.exportTimeout)
    }

    func deleteAccountRequest(token: String) throws -> URLRequest {
        try makeRequest(.delete, AccountPath.me, body: nil, workspace: nil, idempotencyKey: nil, token: token, timeout: timeout)
    }

    func deletionRequest(token: String) throws -> URLRequest {
        try makeRequest(.get, AccountPath.deletion, body: nil, workspace: nil, idempotencyKey: nil, token: token, timeout: timeout)
    }

    func restoreRequest(token: String) throws -> URLRequest {
        try makeRequest(.post, AccountPath.restore, body: nil, workspace: nil, idempotencyKey: nil, token: token, timeout: timeout)
    }

    // `membersRequest` and `membersPage` are the manager routes' (M4-10, V1Manager.swift).

    func nameOwnerRequest(workspaceID: String, userID: String, token: String) throws -> URLRequest {
        try makeRequest(.put, AccountPath.owner(workspaceID, userID: userID), body: nil, workspace: nil,
                        idempotencyKey: nil, token: token, timeout: timeout)
    }

    /// The export document (gzip is decoded by URLSession). Only a JSON object is accepted, never part of one.
    func exportAccount() async throws -> Data {
        let data = try await sendRaw(.get, AccountPath.export, timeout: Self.exportTimeout)
        guard ExportDocument.isComplete(data) else { throw V1.Failure.malformedResponse }
        return data
    }

    func requestDeletion() async throws -> V1.Deletion {
        try await send(.delete, AccountPath.me)
    }

    func deletionStatus() async throws -> V1.Deletion {
        try await send(.get, AccountPath.deletion)
    }

    func restoreAccount() async throws {
        try await sendEmpty(.post, AccountPath.restore)
    }

    func nameOwner(workspaceID: String, userID: String) async throws {
        try await sendEmpty(.put, AccountPath.owner(workspaceID, userID: userID))
    }
}

/// The export as the server sends it: one JSON document, `{exported_at, profile, workspaces, …}`.
nonisolated enum ExportDocument {
    static let fileName = "carvis-account-data.json"

    static func isComplete(_ data: Data) -> Bool {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return false }
        return object["exported_at"] != nil && object["profile"] != nil
    }
}

/// What a failed account request tells the user, and what comes next.
nonisolated struct AccountProblem: Equatable, Sendable {
    enum Next: Equatable, Sendable {
        /// "Try again", tapped by the user: the same request.
        case retry
        /// A shop needs another owner first (`shop_needs_owner`, its workspace ID).
        case nameOwner(workspaceID: String)
        /// The account can no longer be restored; only signing out is left.
        case restoreEnded
        /// Read the members again (a person is no longer an active member, or roles changed).
        case reload
        case signedOut
        case none
    }

    let message: String
    let next: Next
    /// True when a write got no readable answer, so its outcome is unknown (`unknownOutcome`).
    var outcomeUnknown = false

    var isRetryable: Bool { next == .retry }

    /// The card title: `known` ("Not scheduled", …) only when the server's answer says so.
    func title(_ known: String) -> String { outcomeUnknown ? "Not confirmed" : known }

    static func deletion(_ failure: V1.Failure) -> AccountProblem {
        switch failure {
        case .conflict(let code, let details) where code == "shop_needs_owner":
            let shop = details["workspace_id"].flatMap { HistoryPath.isSafeID($0) ? $0 : nil }
            return AccountProblem(
                message: "You are the only owner of a shop that others use. Make one of them an owner first. "
                    + "Deletion has not been scheduled.",
                next: shop.map { .nameOwner(workspaceID: $0) } ?? .none)
        case .conflict:
            return AccountProblem(message: "Deletion could not be scheduled. Nothing changed.", next: .none)
        case .transport, .malformedResponse:
            return unknownOutcome(failure, whether: "deletion was scheduled")
        default:
            return common(failure, what: "Deletion was not scheduled")
        }
    }

    static func restore(_ failure: V1.Failure) -> AccountProblem {
        switch failure {
        case .conflict(let code, _) where code == "account_deletion_started":
            return AccountProblem(message: "The deletion date has passed. This account can no longer be restored.",
                                  next: .restoreEnded)
        case .conflict:
            return AccountProblem(message: "The account could not be restored right now.", next: .none)
        case .transport, .malformedResponse:
            return unknownOutcome(failure, whether: "the account was restored")
        default:
            return common(failure, what: "The account was not restored")
        }
    }

    /// "Check status" (`GET /v1/me/deletion`) failed: a read, so nothing changed on the server.
    static func deletionStatus(_ failure: V1.Failure) -> AccountProblem {
        common(failure, what: "The status could not be checked")
    }

    static func export(_ failure: V1.Failure) -> AccountProblem {
        switch failure {
        case .rateLimited:
            return AccountProblem(message: "At most two exports a minute. Wait a minute, then try again.", next: .retry)
        case .unavailable:
            return AccountProblem(message: "The export could not be prepared right now (another may be in progress). "
                                  + "No partial export was shared. Try again in a minute.", next: .retry)
        case .malformedResponse:
            return AccountProblem(message: "The export was incomplete, so it was not shared. Try again.", next: .retry)
        case .transport:
            return AccountProblem(message: "The export did not arrive: you may be offline, or it took longer than 5 minutes. "
                                  + "No partial export was shared.", next: .retry)
        default:
            return common(failure, what: "The export was not prepared")
        }
    }

    static func members(_ failure: V1.Failure) -> AccountProblem {
        switch failure {
        case .forbidden:
            return AccountProblem(message: "Only an owner of this shop can see and name its owners.", next: .none)
        case .notFound:
            return AccountProblem(message: "This shop is no longer one of yours.", next: .none)
        case .invalid:
            return AccountProblem(message: "The members could not be read.", next: .none)
        default:
            return common(failure, what: "The members could not be loaded")
        }
    }

    static func nameOwner(_ failure: V1.Failure) -> AccountProblem {
        switch failure {
        case .forbidden:
            return AccountProblem(message: "You are no longer an owner of this shop, so you cannot name one.", next: .reload)
        case .notFound:
            return AccountProblem(message: "This person is no longer an active member of the shop. Nobody was made an owner.",
                                  next: .reload)
        case .invalid:
            return AccountProblem(message: "This person could not be made an owner.", next: .reload)
        case .transport, .malformedResponse:
            return unknownOutcome(failure, whether: "this person was made an owner")
        default:
            return common(failure, what: "Nobody was made an owner")
        }
    }

    /// A write with no readable answer (offline, timed out, or a reply that could not be read): the server may or may not
    /// have done it, so the copy never says it was not done. `DELETE /v1/me`, `POST /v1/me/restore` and
    /// `PUT …/owners/{user_id}` are idempotent, so sending the same request again is safe and settles it.
    static func unknownOutcome(_ failure: V1.Failure, whether outcome: String) -> AccountProblem {
        let cause = failure == .malformedResponse ? "CARVIS answered, but the reply could not be read"
            : "No answer arrived (you may be offline, or the request timed out)"
        return AccountProblem(message: "\(cause), so CARVIS cannot tell whether \(outcome). "
                              + "Try again to check: sending it again is safe and does not repeat it.", next: .retry,
                              outcomeUnknown: true)
    }

    private static func common(_ failure: V1.Failure, what: String) -> AccountProblem {
        switch failure {
        case .unauthorized:
            return AccountProblem(message: "Your session has ended. Sign in again.", next: .signedOut)
        case .forbidden:
            return AccountProblem(message: "\(what): this is not allowed for your account.", next: .none)
        case .notFound:
            return AccountProblem(message: "\(what): it is no longer available.", next: .none)
        case .rateLimited:
            return AccountProblem(message: "\(what): too many account requests. Wait a minute, then try again.", next: .retry)
        case .transport:
            return AccountProblem(message: "\(what): no answer arrived (you may be offline). Connect, then try again.",
                                  next: .retry)
        case .unsupportedClient:
            return AccountProblem(message: "This version of CARVIS is no longer supported. Update the app.", next: .none)
        case .unavailable(_, true):
            return AccountProblem(message: "\(what): CARVIS is unavailable right now. Try again shortly.", next: .retry)
        case .invalid:
            return AccountProblem(message: "\(what): the request was not accepted.", next: .none)
        default:
            return AccountProblem(message: "\(what). Try again later.", next: .none)
        }
    }
}
