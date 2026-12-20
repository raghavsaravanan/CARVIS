import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The account routes over `/v1` (05-api-v1.md "Account lifecycle"; backend `api_v1/account.py`, `api_v1/export.py`):
/// `GET /v1/me/export`, `DELETE /v1/me`, `GET /v1/me/deletion`, `POST /v1/me/restore`, and a shop's owners
/// (`GET /v1/workspaces/{id}/members`, `PUT /v1/workspaces/{id}/owners/{user_id}`). All user-scoped: no
/// `X-Workspace-Id`; the shop is the path's. None takes an `Idempotency-Key`, and none is ever sent twice by itself.
/// Pure Foundation (ios/Tests/HistoryAccountTests.swift).
nonisolated extension V1 {
    /// An item of `GET /v1/workspaces/{id}/members`: an active member of the shop.
    struct Member: Decodable, Equatable, Identifiable, Hashable {
        let userID: String
        let email: String?
        let displayName: String?
        let role: String

        var id: String { userID }
        var isOwner: Bool { role == "owner" }
        var name: String { displayName ?? email ?? "Shop member" }

        enum CodingKeys: String, CodingKey {
            case email, role
            case userID = "user_id"
            case displayName = "display_name"
        }
    }
}

nonisolated extension V1.Deletion {
    var isDeleting: Bool { status == "deleting" }
}

nonisolated enum AccountPath {
    static let me = "/v1/me"
    static let deletion = "/v1/me/deletion"
    static let restore = "/v1/me/restore"
    static let export = "/v1/me/export"
    static func members(_ workspaceID: String) throws -> String {
        "/v1/workspaces/\(try HistoryPath.safe(workspaceID))/members"
    }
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

    func membersRequest(workspaceID: String, cursor: String?, token: String) throws -> URLRequest {
        try makeRequest(.get, AccountPath.members(workspaceID), query: Self.memberQuery(cursor), body: nil, workspace: nil,
                        idempotencyKey: nil, token: token, timeout: timeout)
    }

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

    func membersPage(workspaceID: String, cursor: String?) async throws -> V1.Page<V1.Member> {
        try await send(.get, AccountPath.members(workspaceID), query: Self.memberQuery(cursor))
    }

    func nameOwner(workspaceID: String, userID: String) async throws {
        try await sendEmpty(.put, AccountPath.owner(workspaceID, userID: userID))
    }

    private static func memberQuery(_ cursor: String?) -> [URLQueryItem] {
        var query = [URLQueryItem(name: "limit", value: "100")]
        if let cursor { query.append(URLQueryItem(name: "cursor", value: cursor)) }
        return query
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

    var isRetryable: Bool { next == .retry }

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
        default:
            return common(failure, what: "The account was not restored")
        }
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
        default:
            return common(failure, what: "Nobody was made an owner")
        }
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
            return AccountProblem(message: "\(what): you appear to be offline. Connect, then try again.", next: .retry)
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
