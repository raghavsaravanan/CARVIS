import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The manager part of `/v1` (05-api-v1.md, M4-8a to M4-8c; ADR-0012), for M4-10: a manager's job writes (create with
/// an assignee, assign or unassign, cancel), acknowledging an observation, a vehicle's service history, a shop's members
/// and invitations, shop creation (real or demonstration), accepting an invitation, and the fixed integrations list.
///
/// Keys: shop and job creation send an `Idempotency-Key`; invitation creation never does (the server would keep the
/// token in its replay record). Assign and cancel carry the job's `version`; acknowledge and revoke are safe to repeat on
/// the server. Nothing here retries a write. Pure Foundation (ios/Tests/ManagerTests.swift).
nonisolated extension V1 {
    /// An item of `GET /v1/workspaces/{id}/members` (owners only).
    struct Member: Decodable, Equatable, Identifiable, Hashable {
        let userID: String
        let email: String?
        let displayName: String?
        let role: String

        var id: String { userID }

        enum CodingKeys: String, CodingKey {
            case email, role
            case userID = "user_id"
            case displayName = "display_name"
        }

        /// The name shown for the member: the display name, else the email, never an ID.
        var name: String {
            if let displayName, !displayName.isEmpty { return displayName }
            if let email, !email.isEmpty { return email }
            return "Team member"
        }
    }

    /// An item of `GET /v1/workspaces/{id}/invitations`, and the body of `DELETE /v1/invitations/{id}`.
    struct Invitation: Decodable, Equatable, Identifiable, Hashable {
        let id: String
        let workspaceID: String
        let role: String
        let status: String
        let createdBy: String
        let createdAt: String
        let expiresAt: String
        let revokedAt: String?
        let acceptedBy: String?
        let acceptedAt: String?
        /// The shop's synthetic marker: an invitation to a simulated shop admits only to that shop.
        let simulated: Bool

        enum CodingKeys: String, CodingKey {
            case id, role, status, simulated
            case workspaceID = "workspace_id"
            case createdBy = "created_by"
            case createdAt = "created_at"
            case expiresAt = "expires_at"
            case revokedAt = "revoked_at"
            case acceptedBy = "accepted_by"
            case acceptedAt = "accepted_at"
        }
    }

    /// The 201 of `POST /v1/workspaces/{id}/invitations`: the invitation and its token, shown once.
    struct CreatedInvitation: Decodable, Equatable {
        let invitation: Invitation
        let token: String
        let link: String

        enum CodingKeys: String, CodingKey { case token, link }

        init(from decoder: Decoder) throws {
            invitation = try Invitation(from: decoder)
            let c = try decoder.container(keyedBy: CodingKeys.self)
            token = try c.decode(String.self, forKey: .token)
            link = try c.decode(String.self, forKey: .link)
        }

        init(invitation: Invitation, token: String, link: String) {
            self.invitation = invitation
            self.token = token
            self.link = link
        }
    }

    /// `GET /v1/workspaces/{id}/integrations`: a fixed list; nothing is contacted or synchronized.
    struct Integration: Decodable, Equatable, Identifiable, Hashable {
        let id: String
        let status: String
        let simulated: Bool
    }

    struct Integrations: Decodable, Equatable {
        let items: [Integration]
    }
}

// MARK: Bodies

/// `POST /v1/workspaces`: `{name, simulated}`.
nonisolated struct ShopCreateBody: Encodable, Equatable, Sendable {
    static let nameLimit = 100
    let name: String
    let simulated: Bool

    /// Nil when the name would be refused (blank, too long, NUL).
    init?(name: String, simulated: Bool) {
        guard let stored = JobText.stored(name, limit: Self.nameLimit) else { return nil }
        self.name = stored
        self.simulated = simulated
    }
}

/// `POST /v1/invitations/accept`: `{token}` and nothing else.
nonisolated struct InvitationAcceptBody: Encodable, Equatable, Sendable {
    let token: String
}

/// `POST /v1/workspaces/{id}/jobs` sent by a manager: `{vehicle_id, title, reference?, assignee_user_id?}`. An absent
/// assignee leaves the job unassigned.
nonisolated struct ManagerJobCreateBody: Encodable, Equatable, Sendable {
    let vehicleID: String
    let title: String
    let reference: String?
    let assigneeUserID: String?

    init?(vehicleID: String, title: String, reference: String, assigneeUserID: String?) {
        guard let base = JobCreateBody(vehicleID: vehicleID, title: title, reference: reference) else { return nil }
        if let assigneeUserID, !JobPath.isSafeID(assigneeUserID) { return nil }
        self.vehicleID = base.vehicleID
        self.title = base.title
        self.reference = base.reference
        self.assigneeUserID = assigneeUserID
    }

    enum CodingKeys: String, CodingKey {
        case title, reference
        case vehicleID = "vehicle_id"
        case assigneeUserID = "assignee_user_id"
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(vehicleID, forKey: .vehicleID)
        try c.encode(title, forKey: .title)
        try c.encodeIfPresent(reference, forKey: .reference)
        try c.encodeIfPresent(assigneeUserID, forKey: .assigneeUserID)
    }
}

/// `PATCH /v1/jobs/{id}`: exactly one change, at the version on screen. `assign(nil)` sends `"assignee_user_id": null`
/// (unassign), which is not the same as leaving the field out.
nonisolated enum JobPatchBody: Encodable, Equatable, Sendable {
    case assign(version: Int, assigneeUserID: String?)
    case cancel(version: Int)

    enum CodingKeys: String, CodingKey {
        case version, status
        case assigneeUserID = "assignee_user_id"
    }

    var version: Int {
        switch self {
        case .assign(let version, _), .cancel(let version): version
        }
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        switch self {
        case .assign(let version, let assignee):
            try c.encode(version, forKey: .version)
            if let assignee { try c.encode(assignee, forKey: .assigneeUserID) } else { try c.encodeNil(forKey: .assigneeUserID) }
        case .cancel(let version):
            try c.encode(version, forKey: .version)
            try c.encode("cancelled", forKey: .status)
        }
    }
}

// MARK: Paths

/// The manager routes. IDs come from the server; anything that could change the path is refused.
nonisolated enum ManagerPath {
    static let shops = "/v1/workspaces"
    static let accept = "/v1/invitations/accept"
    static func members(_ workspaceID: String) throws -> String { "/v1/workspaces/\(try safe(workspaceID))/members" }
    static func invitations(_ workspaceID: String) throws -> String { "/v1/workspaces/\(try safe(workspaceID))/invitations" }
    static func invitation(_ id: String) throws -> String { "/v1/invitations/\(try safe(id))" }
    static func integrations(_ workspaceID: String) throws -> String { "/v1/workspaces/\(try safe(workspaceID))/integrations" }
    static func acknowledge(_ observationID: String) throws -> String { "/v1/observations/\(try safe(observationID))/acknowledge" }
    static func vehicleJobs(_ vehicleID: String) throws -> String { "/v1/vehicles/\(try safe(vehicleID))/jobs" }

    private static func safe(_ id: String) throws -> String {
        guard JobPath.isSafeID(id) else { throw V1.Failure.malformedResponse }
        return id
    }
}

// MARK: Requests and sends

nonisolated extension V1Client {
    // Requests, built exactly as sent (the tests read them).

    func createShopRequest(body: ShopCreateBody, key: String, token: String) throws -> URLRequest {
        guard JobPath.isValidKey(key) else { throw V1.Failure.invalid(code: "validation_failed", details: [:]) }
        return try makeRequest(.post, ManagerPath.shops, body: body, workspace: nil, idempotencyKey: key, token: token,
                               timeout: timeout)
    }

    func acceptInvitationRequest(body: InvitationAcceptBody, token: String) throws -> URLRequest {
        try makeRequest(.post, ManagerPath.accept, body: body, workspace: nil, idempotencyKey: nil, token: token, timeout: timeout)
    }

    func managerCreateJobRequest(workspaceID: String, body: ManagerJobCreateBody, key: String, token: String) throws -> URLRequest {
        guard JobPath.isValidKey(key) else { throw V1.Failure.invalid(code: "validation_failed", details: [:]) }
        return try makeRequest(.post, JobPath.list(workspaceID: workspaceID), body: body, workspace: nil,
                               idempotencyKey: key, token: token, timeout: timeout)
    }

    func patchJobRequest(id: String, body: JobPatchBody, token: String) throws -> URLRequest {
        try makeRequest(.patch, JobPath.job(id), body: body, workspace: nil, idempotencyKey: nil, token: token, timeout: timeout)
    }

    func acknowledgeRequest(observationID: String, token: String) throws -> URLRequest {
        try makeRequest(.post, ManagerPath.acknowledge(observationID), body: nil, workspace: nil, idempotencyKey: nil,
                        token: token, timeout: timeout)
    }

    /// The vehicle routes take the workspace as `X-Workspace-Id` (never authority).
    func vehicleJobsRequest(vehicleID: String, workspaceID: String, cursor: String?, token: String) throws -> URLRequest {
        try makeRequest(.get, ManagerPath.vehicleJobs(vehicleID), query: Self.managerPageQuery(cursor), body: nil,
                        workspace: workspaceID, idempotencyKey: nil, token: token, timeout: timeout)
    }

    func membersRequest(workspaceID: String, cursor: String?, token: String) throws -> URLRequest {
        try makeRequest(.get, ManagerPath.members(workspaceID), query: Self.managerPageQuery(cursor), body: nil,
                        workspace: nil, idempotencyKey: nil, token: token, timeout: timeout)
    }

    func invitationsRequest(workspaceID: String, cursor: String?, token: String) throws -> URLRequest {
        try makeRequest(.get, ManagerPath.invitations(workspaceID), query: Self.managerPageQuery(cursor), body: nil,
                        workspace: nil, idempotencyKey: nil, token: token, timeout: timeout)
    }

    /// No body and no key.
    func createInvitationRequest(workspaceID: String, token: String) throws -> URLRequest {
        try makeRequest(.post, ManagerPath.invitations(workspaceID), body: nil, workspace: nil, idempotencyKey: nil,
                        token: token, timeout: timeout)
    }

    func revokeInvitationRequest(id: String, token: String) throws -> URLRequest {
        try makeRequest(.delete, ManagerPath.invitation(id), body: nil, workspace: nil, idempotencyKey: nil, token: token,
                        timeout: timeout)
    }

    func integrationsRequest(workspaceID: String, token: String) throws -> URLRequest {
        try makeRequest(.get, ManagerPath.integrations(workspaceID), body: nil, workspace: nil, idempotencyKey: nil,
                        token: token, timeout: timeout)
    }

    // Sends. Each is sent once; a failure goes back to the screen.

    func createShop(body: ShopCreateBody, key: String) async throws -> V1.Workspace {
        guard JobPath.isValidKey(key) else { throw V1.Failure.invalid(code: "validation_failed", details: [:]) }
        return try await send(.post, ManagerPath.shops, body: body, idempotencyKey: key)
    }

    func acceptInvitation(body: InvitationAcceptBody) async throws -> V1.Workspace {
        try await send(.post, ManagerPath.accept, body: body)
    }

    func managerCreateJob(workspaceID: String, body: ManagerJobCreateBody, key: String) async throws -> V1.Job {
        guard JobPath.isValidKey(key) else { throw V1.Failure.invalid(code: "validation_failed", details: [:]) }
        return try await send(.post, JobPath.list(workspaceID: workspaceID), body: body, idempotencyKey: key)
    }

    func patchJob(id: String, body: JobPatchBody) async throws -> V1.Job {
        try await send(.patch, JobPath.job(id), body: body)
    }

    func acknowledge(observationID: String) async throws -> V1.Observation {
        try await send(.post, ManagerPath.acknowledge(observationID))
    }

    func vehicleJobsPage(vehicleID: String, workspaceID: String, cursor: String?) async throws -> V1.Page<V1.Job> {
        try await send(.get, ManagerPath.vehicleJobs(vehicleID), query: Self.managerPageQuery(cursor), workspace: workspaceID)
    }

    func membersPage(workspaceID: String, cursor: String?) async throws -> V1.Page<V1.Member> {
        try await send(.get, ManagerPath.members(workspaceID), query: Self.managerPageQuery(cursor))
    }

    func invitationsPage(workspaceID: String, cursor: String?) async throws -> V1.Page<V1.Invitation> {
        try await send(.get, ManagerPath.invitations(workspaceID), query: Self.managerPageQuery(cursor))
    }

    func createInvitation(workspaceID: String) async throws -> V1.CreatedInvitation {
        try await send(.post, ManagerPath.invitations(workspaceID))
    }

    func revokeInvitation(id: String) async throws -> V1.Invitation {
        try await send(.delete, ManagerPath.invitation(id))
    }

    func integrations(workspaceID: String) async throws -> V1.Integrations {
        try await send(.get, ManagerPath.integrations(workspaceID))
    }

    static let managerPageLimit = 100

    private static func managerPageQuery(_ cursor: String?) -> [URLQueryItem] {
        var query = [URLQueryItem(name: "limit", value: String(managerPageLimit))]
        if let cursor { query.append(URLQueryItem(name: "cursor", value: cursor)) }
        return query
    }
}
