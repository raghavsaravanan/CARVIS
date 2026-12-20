import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The jobs part of `/v1` (05-api-v1.md, M4-8a; ADR-0012): the shop's jobs the caller may read, one job, start,
/// complete, and a job's observations. Bodies hold only the published fields; text is the exact text the technician
/// confirmed (trimmed, as the server stores it). Creates send an `Idempotency-Key`; start and complete are guarded by
/// the job's `version` instead (the routes take no key). Nothing here retries a write. Pure Foundation
/// (ios/Tests/JobTests.swift). Provisional, as the routes are.
nonisolated extension V1 {
    /// An item of `GET /v1/workspaces/{id}/jobs`, and the body of every job route.
    struct Job: Decodable, Equatable, Identifiable, Hashable {
        enum Status: Equatable, Hashable {
            case scheduled, inProgress, completed, cancelled, other(String)

            init(_ raw: String) {
                switch raw {
                case "scheduled": self = .scheduled
                case "in_progress": self = .inProgress
                case "completed": self = .completed
                case "cancelled": self = .cancelled
                default: self = .other(raw)
                }
            }

            var title: String {
                switch self {
                case .scheduled: "Scheduled"
                case .inProgress: "In progress"
                case .completed: "Completed"
                case .cancelled: "Cancelled"
                case .other: "Status not shown"
                }
            }
        }

        let id: String
        let workspaceID: String
        let vehicleID: String
        let vehicleSnapshotID: String?
        let title: String
        let reference: String?
        let assigneeUserID: String?
        let status: Status
        let createdBy: String
        let createdAt: String
        let startedAt: String?
        let completedAt: String?
        let completedBy: String?
        let completionSummary: String?
        let version: Int
        /// The shop's synthetic marker: a simulated job, never synchronized anywhere.
        let simulated: Bool

        enum CodingKeys: String, CodingKey {
            case id, title, reference, status, version, simulated
            case workspaceID = "workspace_id"
            case vehicleID = "vehicle_id"
            case vehicleSnapshotID = "vehicle_snapshot_id"
            case assigneeUserID = "assignee_user_id"
            case createdBy = "created_by"
            case createdAt = "created_at"
            case startedAt = "started_at"
            case completedAt = "completed_at"
            case completedBy = "completed_by"
            case completionSummary = "completion_summary"
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = try c.decode(String.self, forKey: .id)
            workspaceID = try c.decode(String.self, forKey: .workspaceID)
            vehicleID = try c.decode(String.self, forKey: .vehicleID)
            vehicleSnapshotID = try c.decodeIfPresent(String.self, forKey: .vehicleSnapshotID)
            title = try c.decode(String.self, forKey: .title)
            reference = try c.decodeIfPresent(String.self, forKey: .reference)
            assigneeUserID = try c.decodeIfPresent(String.self, forKey: .assigneeUserID)
            status = Status(try c.decode(String.self, forKey: .status))
            createdBy = try c.decode(String.self, forKey: .createdBy)
            createdAt = try c.decode(String.self, forKey: .createdAt)
            startedAt = try c.decodeIfPresent(String.self, forKey: .startedAt)
            completedAt = try c.decodeIfPresent(String.self, forKey: .completedAt)
            completedBy = try c.decodeIfPresent(String.self, forKey: .completedBy)
            completionSummary = try c.decodeIfPresent(String.self, forKey: .completionSummary)
            version = try c.decode(Int.self, forKey: .version)
            simulated = try c.decode(Bool.self, forKey: .simulated)
        }

        /// "RO 1042 · Brake service": the repair-order number only when the job has one, and "RO" said once.
        var heading: String { roLabel.map { "\($0) · \(title)" } ?? title }

        /// The repair order as shown: "RO 1042", or the reference as written when it already names itself an RO
        /// ("SIM-RO-1005", "RO-77"), so "RO" never appears twice.
        var roLabel: String? { V1.Job.roLabel(reference) }

        static func roLabel(_ reference: String?) -> String? {
            guard let reference = reference?.trimmingCharacters(in: .whitespaces), !reference.isEmpty else { return nil }
            let upper = reference.uppercased()
            let named = upper.hasPrefix("RO") || upper.contains("-RO") || upper.contains("RO-") || upper.contains("RO ")
            return named ? reference : "RO \(reference)"
        }
    }

    /// An item of `GET /v1/jobs/{id}/observations`, and the 201 of its POST.
    struct Observation: Decodable, Equatable, Identifiable, Hashable {
        let id: String
        let workOrderID: String
        let authorUserID: String
        /// Null once the author's account was purged (`textAvailable` false): never replaced with a guess.
        let text: String?
        let textAvailable: Bool
        let createdAt: String
        let acknowledgedBy: String?
        let acknowledgedAt: String?
        let simulated: Bool

        enum CodingKeys: String, CodingKey {
            case id, text, simulated
            case workOrderID = "work_order_id"
            case authorUserID = "author_user_id"
            case textAvailable = "text_available"
            case createdAt = "created_at"
            case acknowledgedBy = "acknowledged_by"
            case acknowledgedAt = "acknowledged_at"
        }

        var isAcknowledged: Bool { acknowledgedAt != nil }
    }
}

/// Text a job write stores: trimmed as the server trims it, 1 to `limit` Unicode scalars, not blank, no NUL.
nonisolated enum JobText {
    static let titleLimit = 120
    static let referenceLimit = 40
    static let observationLimit = 500
    static let summaryLimit = 1000

    static func stored(_ raw: String, limit: Int) -> String? {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, text.unicodeScalars.count <= limit, !text.unicodeScalars.contains("\u{0}") else { return nil }
        return text
    }
}

/// `POST /v1/workspaces/{id}/jobs`: `{vehicle_id, title, reference?}`. No `assignee_user_id`: a technician's job is
/// always its own, and the app never asks for anyone else's.
nonisolated struct JobCreateBody: Encodable, Equatable {
    let vehicleID: String
    let title: String
    let reference: String?

    /// Nil when the title or the reference would be refused. An empty reference is none.
    init?(vehicleID: String, title: String, reference: String) {
        guard JobPath.isSafeID(vehicleID), let title = JobText.stored(title, limit: JobText.titleLimit) else { return nil }
        let trimmed = reference.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            self.reference = nil
        } else {
            guard let reference = JobText.stored(trimmed, limit: JobText.referenceLimit) else { return nil }
            self.reference = reference
        }
        self.vehicleID = vehicleID
        self.title = title
    }

    enum CodingKeys: String, CodingKey {
        case title, reference
        case vehicleID = "vehicle_id"
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(vehicleID, forKey: .vehicleID)
        try c.encode(title, forKey: .title)
        try c.encodeIfPresent(reference, forKey: .reference)
    }
}

/// `POST /v1/jobs/{id}/start`: the version the technician saw and the confirmed snapshot of the job's vehicle.
nonisolated struct JobStartBody: Encodable, Equatable {
    let version: Int
    let vehicleSnapshotID: String

    enum CodingKeys: String, CodingKey {
        case version
        case vehicleSnapshotID = "vehicle_snapshot_id"
    }
}

/// `POST /v1/jobs/{id}/complete`: `confirmed` is always true, because only the confirmation step builds this body;
/// `summary` is exactly the text read back to the technician, or absent.
nonisolated struct JobCompleteBody: Encodable, Equatable {
    let version: Int
    let summary: String?

    enum CodingKeys: String, CodingKey { case version, confirmed, summary }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(version, forKey: .version)
        try c.encode(true, forKey: .confirmed)
        try c.encodeIfPresent(summary, forKey: .summary)
    }
}

/// `POST /v1/jobs/{id}/observations`: `{text}` and nothing else.
nonisolated struct ObservationBody: Encodable, Equatable {
    let text: String
}

/// The job routes. IDs come from the server; anything that could change the path is refused.
nonisolated enum JobPath {
    static func list(workspaceID: String) throws -> String { "/v1/workspaces/\(try safe(workspaceID))/jobs" }
    static func job(_ id: String) throws -> String { "/v1/jobs/\(try safe(id))" }
    static func start(_ id: String) throws -> String { "/v1/jobs/\(try safe(id))/start" }
    static func complete(_ id: String) throws -> String { "/v1/jobs/\(try safe(id))/complete" }
    static func observations(_ id: String) throws -> String { "/v1/jobs/\(try safe(id))/observations" }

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

    private static func safe(_ id: String) throws -> String {
        guard isSafeID(id) else { throw V1.Failure.malformedResponse }
        return id
    }
}

nonisolated extension V1Client {
    // Requests, built exactly as sent (the tests read them). No route here takes `X-Workspace-Id`: the path names it.

    func jobsRequest(workspaceID: String, cursor: String?, token: String) throws -> URLRequest {
        try makeRequest(.get, JobPath.list(workspaceID: workspaceID), query: Self.pageQuery(cursor), body: nil,
                        workspace: nil, idempotencyKey: nil, token: token, timeout: timeout)
    }

    func jobRequest(id: String, token: String) throws -> URLRequest {
        try makeRequest(.get, JobPath.job(id), body: nil, workspace: nil, idempotencyKey: nil, token: token, timeout: timeout)
    }

    func createJobRequest(workspaceID: String, body: JobCreateBody, key: String, token: String) throws -> URLRequest {
        guard JobPath.isValidKey(key) else { throw V1.Failure.invalid(code: "validation_failed", details: [:]) }
        return try makeRequest(.post, JobPath.list(workspaceID: workspaceID), body: body, workspace: nil,
                               idempotencyKey: key, token: token, timeout: timeout)
    }

    /// No key: the route takes none; the version makes a repeat a visible 409, never a second start.
    func startJobRequest(id: String, body: JobStartBody, token: String) throws -> URLRequest {
        try makeRequest(.post, JobPath.start(id), body: body, workspace: nil, idempotencyKey: nil, token: token, timeout: timeout)
    }

    func completeJobRequest(id: String, body: JobCompleteBody, token: String) throws -> URLRequest {
        try makeRequest(.post, JobPath.complete(id), body: body, workspace: nil, idempotencyKey: nil, token: token,
                        timeout: timeout)
    }

    func observationsRequest(jobID: String, cursor: String?, token: String) throws -> URLRequest {
        try makeRequest(.get, JobPath.observations(jobID), query: Self.pageQuery(cursor), body: nil, workspace: nil,
                        idempotencyKey: nil, token: token, timeout: timeout)
    }

    func createObservationRequest(jobID: String, body: ObservationBody, key: String, token: String) throws -> URLRequest {
        guard JobPath.isValidKey(key) else { throw V1.Failure.invalid(code: "validation_failed", details: [:]) }
        return try makeRequest(.post, JobPath.observations(jobID), body: body, workspace: nil, idempotencyKey: key,
                               token: token, timeout: timeout)
    }

    // Sends. Each is sent once; a failure is returned to the screen, which offers "Try again" when that is safe.

    func jobsPage(workspaceID: String, cursor: String?) async throws -> V1.Page<V1.Job> {
        try await send(.get, JobPath.list(workspaceID: workspaceID), query: Self.pageQuery(cursor))
    }

    func job(id: String) async throws -> V1.Job {
        try await send(.get, JobPath.job(id))
    }

    func createJob(workspaceID: String, body: JobCreateBody, key: String) async throws -> V1.Job {
        guard JobPath.isValidKey(key) else { throw V1.Failure.invalid(code: "validation_failed", details: [:]) }
        return try await send(.post, JobPath.list(workspaceID: workspaceID), body: body, idempotencyKey: key)
    }

    func startJob(id: String, body: JobStartBody) async throws -> V1.Job {
        try await send(.post, JobPath.start(id), body: body)
    }

    func completeJob(id: String, body: JobCompleteBody) async throws -> V1.Job {
        try await send(.post, JobPath.complete(id), body: body)
    }

    func observationsPage(jobID: String, cursor: String?) async throws -> V1.Page<V1.Observation> {
        try await send(.get, JobPath.observations(jobID), query: Self.pageQuery(cursor))
    }

    func createObservation(jobID: String, body: ObservationBody, key: String) async throws -> V1.Observation {
        guard JobPath.isValidKey(key) else { throw V1.Failure.invalid(code: "validation_failed", details: [:]) }
        return try await send(.post, JobPath.observations(jobID), body: body, idempotencyKey: key)
    }

    static let jobPageLimit = 100

    private static func pageQuery(_ cursor: String?) -> [URLQueryItem] {
        var query = [URLQueryItem(name: "limit", value: String(jobPageLimit))]
        if let cursor { query.append(URLQueryItem(name: "cursor", value: cursor)) }
        return query
    }
}
