#if DEBUG
import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// A request as the fixture backend sees it: the method, URL, headers and body the app sent.
nonisolated struct LabHTTPRequest {
    let method: String
    let url: URL
    /// Header names in lower case.
    let headers: [String: String]
    let body: Data?

    init(method: String, url: URL, headers: [String: String] = [:], body: Data? = nil) {
        self.method = method.uppercased()
        self.url = url
        self.headers = Dictionary(headers.map { ($0.key.lowercased(), $0.value) }, uniquingKeysWith: { _, last in last })
        self.body = body
    }

    /// `body` overrides `httpBody` (URLSession hands a URLProtocol the body as a stream).
    init(_ request: URLRequest, body: Data? = nil) {
        self.init(method: request.httpMethod ?? "GET", url: request.url ?? LabFixtureServer.apiBaseURL,
                  headers: request.allHTTPHeaderFields ?? [:], body: body ?? request.httpBody)
    }

    func header(_ name: String) -> String? { headers[name.lowercased()] }

    var query: [String: String] {
        var result: [String: String] = [:]
        for item in URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? [] {
            result[item.name] = item.value ?? ""
        }
        return result
    }

    var json: [String: Any]? {
        guard let body, !body.isEmpty else { return nil }
        return (try? JSONSerialization.jsonObject(with: body)) as? [String: Any]
    }
}

/// What the fixture backend answers: an HTTP status and body, or no answer at all (offline).
nonisolated enum LabHTTPReply: Equatable {
    case response(status: Int, body: Data)
    case offline

    var status: Int? { if case .response(let status, _) = self { status } else { nil } }
    var body: Data? { if case .response(_, let body) = self { body } else { nil } }
}

/// The Design Lab's fixture backend: every `/v1` route the app calls and the Supabase Auth REST routes of
/// `SupabaseAuth`, answered from an in-memory `LabWorld` that writes change, so a refetch shows them. No network, no
/// persistence: a new launch starts from the seed again. Thread-safe (URL loading calls it from its own threads).
/// Pure Foundation, Debug only (ios/Tests/LabFixtureTests.swift).
nonisolated final class LabFixtureServer: @unchecked Sendable {
    static let apiHost = "api.lab.carvis.invalid"
    static let authHost = "auth.lab.carvis.invalid"
    static let apiBaseURL = URL(string: "https://\(apiHost)")!
    static let authURL = URL(string: "https://\(authHost)")!
    static let publishableKey = "lab"
    /// The sign-in codes the lab accepts; any other code is refused, so the error state can be shown.
    static let acceptedCodes: Set<String> = ["123456", "12345678"]
    /// An address containing this is refused at "send code", so that error state can be shown too.
    static let refusedEmailMarker = "unknown"
    static let tokenLifetime: Double = 30 * 86_400

    let persona: LabPersona
    let state: LabState
    let screen: String?
    private let lock = NSLock()
    private var world: LabWorld
    private var replays: [String: LabHTTPReply] = [:]
    private var calls: [String: String] = [:]
    private var issued = 0
    private var requests = 0
    private let clock: () -> Date

    init(persona: LabPersona, state: LabState, screen: String?, now: Date = Date(), clock: @escaping () -> Date = { Date() }) {
        self.persona = persona
        self.state = state
        self.screen = screen
        self.clock = clock
        world = LabWorld.seed(persona: persona, screen: screen, now: now)
    }

    /// The world as it is now (tests and `LabBackend` read it).
    var current: LabWorld {
        lock.lock(); defer { lock.unlock() }
        return world
    }

    static func handles(_ url: URL?) -> Bool {
        guard let host = url?.host?.lowercased() else { return false }
        return host == apiHost || host == authHost
    }

    /// A small deterministic latency (250–450 ms) per route, so loading states are visible.
    static func latency(for request: LabHTTPRequest) -> Int {
        var hash: UInt32 = 5381
        for byte in "\(request.method) \(request.url.path)".utf8 { hash = (hash &* 33) ^ UInt32(byte) }
        return 250 + Int(hash % 201)
    }

    /// Fresh tokens for the lab session, as `verify` and `token` answer them.
    func tokenBody() -> Data {
        lock.lock(); defer { lock.unlock() }
        return tokens()
    }

    func handle(_ request: LabHTTPRequest) -> LabHTTPReply {
        lock.lock(); defer { lock.unlock() }
        requests += 1
        switch request.url.host?.lowercased() {
        case Self.authHost?: return auth(request)
        case Self.apiHost?: return api(request)
        default: return .offline
        }
    }

    // MARK: Supabase Auth

    private func auth(_ request: LabHTTPRequest) -> LabHTTPReply {
        guard request.method == "POST" else { return raw(405, ["code": 405, "msg": "Method not allowed"]) }
        let body = request.json ?? [:]
        switch request.url.path {
        case "/auth/v1/otp":
            let email = (body["email"] as? String ?? "").lowercased()
            if email.isEmpty || email.contains(Self.refusedEmailMarker) {
                return raw(422, ["code": 422, "error_code": "otp_disabled", "msg": "Signups not allowed for otp"])
            }
            return raw(200, [:])
        case "/auth/v1/verify":
            guard let code = body["token"] as? String, Self.acceptedCodes.contains(code) else {
                return raw(403, ["code": 403, "error_code": "otp_expired", "msg": "Token has expired or is invalid"])
            }
            return .response(status: 200, body: tokens())
        case "/auth/v1/token":
            switch request.query["grant_type"] {
            case "refresh_token":
                guard (body["refresh_token"] as? String)?.hasPrefix("lab-refresh-") == true else {
                    return raw(400, ["code": 400, "error_code": "refresh_token_not_found", "msg": "Invalid Refresh Token"])
                }
                return .response(status: 200, body: tokens())
            case "pkce", "id_token":
                return .response(status: 200, body: tokens())
            default:
                return raw(400, ["code": 400, "error_code": "validation_failed", "msg": "Unsupported grant type"])
            }
        case "/auth/v1/logout":
            return .response(status: 204, body: Data())
        default:
            return raw(404, ["code": 404, "msg": "Not found"])
        }
    }

    private func tokens() -> Data {
        issued += 1
        return encode([
            "access_token": "lab-access-\(persona.rawValue)-\(issued)",
            "refresh_token": "lab-refresh-\(persona.rawValue)-\(issued)",
            "token_type": "bearer",
            "expires_in": Int(Self.tokenLifetime),
            "user": ["id": world.me.id, "email": world.me.email],
        ])
    }

    // MARK: /v1

    private var now: String { LabTime.iso(clock()) }

    private func api(_ request: LabHTTPRequest) -> LabHTTPReply {
        guard request.header("authorization")?.hasPrefix("Bearer lab-access-") == true else {
            return failure(401, "unauthorized", "Authentication is required.")
        }
        let parts = request.url.path.split(separator: "/").map(String.init)
        guard parts.first == "v1" else { return failure(404, "not_found", "Not found.") }
        let path = Array(parts.dropFirst())
        let method = request.method
        let accountRoute = (method == "GET" && path == ["me", "deletion"]) || (method == "POST" && path == ["me", "restore"])
            || (method == "GET" && path == ["me", "export"])
        if world.deleting && !accountRoute {
            return failure(401, "unauthorized", "Authentication is required.")
        }
        // Offline and error leave the account reads alone, so the shell appears; the deletion screen keeps its routes.
        let accountRead = method == "GET" && (path == ["me"] || path == ["workspaces"])
        if !accountRead && !(world.deleting && accountRoute) {
            switch state {
            case .offline: return .offline
            case .error: return failure(503, "service_unavailable", "CARVIS is temporarily unavailable.", retryable: true)
            case .normal, .empty: break
            }
        }
        let replayKey = request.header("idempotency-key").map { "\(method) \(request.url.path) \($0)" }
        if let replayKey, let replay = replays[replayKey] { return replay }
        let reply = route(request, method: method, path: path)
        if let replayKey, let status = reply.status, (200...299).contains(status) { replays[replayKey] = reply }
        return reply
    }

    private func route(_ request: LabHTTPRequest, method: String, path: [String]) -> LabHTTPReply {
        func match(_ verb: String, _ pattern: String) -> [String]? {
            guard method == verb else { return nil }
            let shape = pattern.split(separator: "/").map(String.init)
            guard shape.count == path.count else { return nil }
            var captured: [String] = []
            for (expected, actual) in zip(shape, path) {
                if expected == "*" { captured.append(actual) } else if expected != actual { return nil }
            }
            return captured
        }
        let body = request.json ?? [:]

        // Account
        if match("GET", "me") != nil { return ok(meJSON()) }
        if match("GET", "workspaces") != nil {
            return ok(page(world.myWorkspaces.map { workspaceJSON($0.workspace, role: $0.role) }, emptiable: false))
        }
        if match("POST", "workspaces") != nil { return createShop(body) }
        if match("GET", "me/deletion") != nil { return ok(deletionJSON()) }
        if match("DELETE", "me") != nil { return requestDeletion() }
        if match("POST", "me/restore") != nil {
            world.deleting = false
            world.deleteAfter = nil
            return noContent
        }
        if match("GET", "me/export") != nil { return ok(exportJSON()) }
        if match("GET", "coverage") != nil {
            guard let workspace = scoped(request) else { return workspaceNotFound }
            return ok(["items": state == .empty ? [] : coverageJSON(workspace)])
        }

        // Vehicles
        if match("GET", "vehicles") != nil {
            guard let workspace = scoped(request) else { return workspaceNotFound }
            let archived = request.query["include_archived"] == "true"
            let items = world.vehicles.filter { $0.workspaceID == workspace && (archived || $0.archivedAt == nil) }
            return ok(page(items.map(vehicleJSON)))
        }
        if match("POST", "vehicles/decode") != nil { return decode(body) }
        if match("POST", "vehicles") != nil {
            guard let workspace = scoped(request) else { return workspaceNotFound }
            return createVehicle(body, workspace: workspace)
        }
        if let id = match("GET", "vehicles/*")?.first {
            guard let index = vehicleIndex(id, request) else { return failure(404, "vehicle_not_found", "Vehicle not found.") }
            return ok(vehicleJSON(world.vehicles[index]))
        }
        if let id = match("PATCH", "vehicles/*")?.first { return updateVehicle(id, body, request) }
        if let id = match("DELETE", "vehicles/*")?.first { return archiveVehicle(id, request) }
        if let id = match("POST", "vehicles/*/confirm")?.first { return confirmVehicle(id, body, request) }
        if let id = match("POST", "vehicles/*/restore")?.first { return restoreVehicle(id, body, request) }
        if let id = match("GET", "vehicles/*/jobs")?.first {
            guard vehicleIndex(id, request) != nil else { return failure(404, "vehicle_not_found", "Vehicle not found.") }
            let items = world.jobs.filter { $0.vehicleID == id && readable($0) }.sorted { $0.createdAt > $1.createdAt }
            return ok(page(items.map(jobJSON)))
        }

        // Jobs
        if let id = match("GET", "workspaces/*/jobs")?.first {
            guard world.role(in: id) != nil, world.workspace(id)?.kind == "shop" else { return workspaceNotFound }
            let items = world.jobs.filter { $0.workspaceID == id && readable($0) }.sorted { $0.createdAt > $1.createdAt }
            return ok(page(items.map(jobJSON)))
        }
        if let id = match("POST", "workspaces/*/jobs")?.first { return createJob(id, body) }
        if let id = match("GET", "jobs/*")?.first {
            guard let index = jobIndex(id) else { return jobNotFound }
            return ok(jobJSON(world.jobs[index]))
        }
        if let id = match("PATCH", "jobs/*")?.first { return patchJob(id, body) }
        if let id = match("POST", "jobs/*/start")?.first { return startJob(id, body) }
        if let id = match("POST", "jobs/*/complete")?.first { return completeJob(id, body) }
        if let id = match("GET", "jobs/*/observations")?.first {
            guard jobIndex(id) != nil else { return jobNotFound }
            let items = world.observations.filter { $0.workOrderID == id }.sorted { $0.createdAt < $1.createdAt }
            return ok(page(items.map(observationJSON)))
        }
        if let id = match("POST", "jobs/*/observations")?.first { return createObservation(id, body) }
        if let id = match("POST", "observations/*/acknowledge")?.first { return acknowledge(id) }

        // Team
        if let id = match("GET", "workspaces/*/members")?.first {
            guard let role = world.role(in: id) else { return workspaceNotFound }
            guard role == "owner" else { return failure(403, "forbidden", "Only an owner can list the members.") }
            let members = world.memberships.filter { $0.workspaceID == id }
            return ok(page(members.map(memberJSON)))
        }
        if let ids = match("PUT", "workspaces/*/owners/*") {
            guard world.role(in: ids[0]) == "owner" else { return failure(403, "forbidden", "Only an owner can name owners.") }
            guard let index = world.memberships.firstIndex(where: { $0.workspaceID == ids[0] && $0.userID == ids[1] }) else {
                return failure(404, "member_not_found", "Not an active member.")
            }
            world.memberships[index].role = "owner"
            return noContent
        }
        if let id = match("GET", "workspaces/*/invitations")?.first {
            guard let role = world.role(in: id) else { return workspaceNotFound }
            guard role == "owner" || role == "admin" else { return failure(403, "forbidden", "Managers only.") }
            let items = world.invitations.filter { $0.workspaceID == id }.sorted { $0.createdAt > $1.createdAt }
            return ok(page(items.map(invitationJSON)))
        }
        if let id = match("POST", "workspaces/*/invitations")?.first { return createInvitation(id) }
        if match("POST", "invitations/accept") != nil { return acceptInvitation(body) }
        if let id = match("DELETE", "invitations/*")?.first { return revokeInvitation(id) }
        if let id = match("GET", "workspaces/*/integrations")?.first {
            guard world.role(in: id) != nil, let workspace = world.workspace(id) else { return workspaceNotFound }
            return ok(integrationsJSON(workspace))
        }

        // Conversations, questions, calls, feedback
        if match("GET", "conversations") != nil {
            guard let workspace = scoped(request) else { return workspaceNotFound }
            let limit = Int(request.query["limit"] ?? "") ?? 50
            let mine = world.conversations.filter { $0.userID == world.me.id && $0.workspaceID == workspace }
                .sorted { $0.createdAt > $1.createdAt }.prefix(max(1, limit))
            return ok(page(mine.map(conversationSummaryJSON)))
        }
        if match("POST", "conversations") != nil { return createConversation(body, request) }
        if let id = match("GET", "conversations/*")?.first {
            guard let index = conversationIndex(id) else { return conversationNotFound }
            return ok(conversationDetailJSON(world.conversations[index]))
        }
        if let id = match("POST", "conversations/*/questions")?.first { return ask(id, body) }
        if let id = match("POST", "conversations/*/calls")?.first { return startCall(id) }
        if let id = match("POST", "calls/*/bind")?.first ?? match("POST", "calls/*/end")?.first {
            guard calls[id] != nil else { return failure(404, "call_not_found", "Call not found.") }
            return noContent
        }
        if let id = match("POST", "turns/*/feedback")?.first { return createFeedback(id, body) }
        if let id = match("DELETE", "turns/*/feedback")?.first {
            guard let found = turnIndex(id) else { return failure(404, "turn_not_found", "Turn not found.") }
            world.conversations[found.0].turns[found.1].feedback = nil
            return noContent
        }
        return failure(404, "not_found", "Not found.")
    }

    // MARK: Account writes

    private func requestDeletion() -> LabHTTPReply {
        let me = world.me.id
        for membership in world.memberships where membership.userID == me && membership.role == "owner" {
            guard world.workspace(membership.workspaceID)?.kind == "shop" else { continue }
            let others = world.memberships.filter { $0.workspaceID == membership.workspaceID && $0.userID != me }
            let owners = others.filter { $0.role == "owner" }
            if !others.isEmpty && owners.isEmpty {
                return failure(409, "shop_needs_owner", "Name another owner of this shop first.",
                               details: ["workspace_id": membership.workspaceID])
            }
        }
        world.deleting = true
        world.deleteAfter = LabTime.iso(clock().addingTimeInterval(30 * 86_400))
        return ok(deletionJSON())
    }

    private func createShop(_ body: [String: Any]) -> LabHTTPReply {
        guard let name = (body["name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !name.isEmpty else {
            return failure(422, "validation_failed", "A shop needs a name.")
        }
        let simulated = body["simulated"] as? Bool ?? false
        let workspace = LabWorkspace(id: world.newID("workspace"), kind: "shop", name: name, simulated: simulated,
                                     demonstration: simulated, createdAt: now)
        world.workspaces.append(workspace)
        world.memberships.append(LabMembership(workspaceID: workspace.id, userID: world.me.id, role: "owner"))
        return ok(workspaceJSON(workspace, role: "owner"), status: 201)
    }

    private func acceptInvitation(_ body: [String: Any]) -> LabHTTPReply {
        guard let token = body["token"] as? String, token.utf8.count == 43 else {
            return failure(404, "invitation_not_found", "This invitation cannot be used.")
        }
        let id = LabID.make("workspace/joined/simmotors-north")
        if world.workspace(id) == nil {
            world.workspaces.append(LabWorkspace(id: id, kind: "shop", name: "SimMotors North", simulated: true,
                                                 demonstration: false, createdAt: "2026-10-01T08:00:00Z"))
            world.memberships.append(LabMembership(workspaceID: id, userID: LabPeople.morgan.id, role: "owner"))
        }
        if world.role(in: id) == nil {
            world.memberships.append(LabMembership(workspaceID: id, userID: world.me.id, role: "member"))
        }
        return ok(workspaceJSON(world.workspace(id)!, role: world.role(in: id) ?? "member"))
    }

    // MARK: Vehicle writes

    private func decode(_ body: [String: Any]) -> LabHTTPReply {
        let vin = (body["vin"] as? String ?? "").uppercased()
        guard vin.count == 17 else { return failure(422, "vin_invalid", "That VIN is not valid.") }
        return ok([
            "vin": vin, "provider": "nhtsa_vpic", "provisional": true,
            "proposal": ["year": 2021, "make": "SimMotors", "model": "Sim One",
                         "attributes": attributesJSON(LabVehicle.attributes(["trim": "Sim Sport", "drivetrain": "FWD"]))],
            "warnings": [["code": "simulated_decode", "message": "Design Lab: a simulated decode, not NHTSA data."]],
        ])
    }

    private func createVehicle(_ body: [String: Any], workspace: String) -> LabHTTPReply {
        guard let year = body["year"] as? Int, let make = body["make"] as? String, let model = body["model"] as? String else {
            return failure(422, "validation_failed", "Year, make and model are required.")
        }
        let vin = body["vin"] as? String
        if let vin, let existing = world.vehicles.first(where: { $0.workspaceID == workspace && $0.vin == vin }) {
            let code = existing.archivedAt == nil ? "vehicle_vin_exists" : "vehicle_archived_vin"
            return failure(409, code, "A vehicle with this VIN exists.", details: ["vehicle_id": existing.id])
        }
        let vehicle = LabVehicle(id: world.newID("vehicle"), workspaceID: workspace, vin: vin, year: year, make: make,
                                 model: model, attributes: attributes(body["attributes"]),
                                 source: body["source"] as? String ?? "manual", version: 1, archivedAt: nil)
        world.vehicles.append(vehicle)
        return ok(vehicleJSON(vehicle), status: 201)
    }

    private func updateVehicle(_ id: String, _ body: [String: Any], _ request: LabHTTPRequest) -> LabHTTPReply {
        guard let index = vehicleIndex(id, request) else { return failure(404, "vehicle_not_found", "Vehicle not found.") }
        var vehicle = world.vehicles[index]
        if let problem = versionProblem(vehicle, body) { return problem }
        if body.keys.contains("vin") { vehicle.vin = body["vin"] as? String }
        vehicle.year = body["year"] as? Int ?? vehicle.year
        vehicle.make = body["make"] as? String ?? vehicle.make
        vehicle.model = body["model"] as? String ?? vehicle.model
        if body["attributes"] != nil { vehicle.attributes = attributes(body["attributes"]) }
        vehicle.version += 1
        world.vehicles[index] = vehicle
        return ok(vehicleJSON(vehicle))
    }

    private func archiveVehicle(_ id: String, _ request: LabHTTPRequest) -> LabHTTPReply {
        guard let index = vehicleIndex(id, request) else { return failure(404, "vehicle_not_found", "Vehicle not found.") }
        guard world.vehicles[index].archivedAt == nil else { return failure(409, "vehicle_archived", "Already archived.") }
        world.vehicles[index].archivedAt = now
        let snapshots = Set(world.snapshots.filter { $0.vehicleID == id }.map(\.id))
        for c in world.conversations.indices where world.conversations[c].status == "open"
            && snapshots.contains(world.conversations[c].snapshotID) {
            world.conversations[c].status = "ended"
            world.conversations[c].endReason = "vehicle_archived"
            world.conversations[c].endedAt = now
        }
        return noContent
    }

    private func confirmVehicle(_ id: String, _ body: [String: Any], _ request: LabHTTPRequest) -> LabHTTPReply {
        guard let index = vehicleIndex(id, request) else { return failure(404, "vehicle_not_found", "Vehicle not found.") }
        let vehicle = world.vehicles[index]
        guard vehicle.archivedAt == nil else { return failure(409, "vehicle_archived", "This vehicle is archived.") }
        if let problem = versionProblem(vehicle, body) { return problem }
        let snapshot = LabSnapshot(id: world.newID("snapshot"), workspaceID: vehicle.workspaceID, vehicleID: vehicle.id,
                                   vehicleVersion: vehicle.version, year: vehicle.year, make: vehicle.make,
                                   model: vehicle.model, trim: vehicle.trim, confirmedAt: now)
        world.snapshots.append(snapshot)
        return ok(["id": snapshot.id, "vehicle_id": snapshot.vehicleID, "vehicle_version": snapshot.vehicleVersion,
                   "confirmed_at": snapshot.confirmedAt], status: 201)
    }

    private func restoreVehicle(_ id: String, _ body: [String: Any], _ request: LabHTTPRequest) -> LabHTTPReply {
        guard let index = vehicleIndex(id, request) else { return failure(404, "vehicle_not_found", "Vehicle not found.") }
        guard world.vehicles[index].archivedAt != nil else { return failure(409, "vehicle_not_archived", "Not archived.") }
        world.vehicles[index].archivedAt = nil
        world.vehicles[index].version += 1
        return ok(vehicleJSON(world.vehicles[index]))
    }

    private func versionProblem(_ vehicle: LabVehicle, _ body: [String: Any]) -> LabHTTPReply? {
        guard let version = body["version"] as? Int, version != vehicle.version else { return nil }
        return failure(409, "vehicle_version_conflict", "This vehicle changed.", details: ["vehicle_id": vehicle.id])
    }

    // MARK: Job writes

    private func createJob(_ workspace: String, _ body: [String: Any]) -> LabHTTPReply {
        guard let role = world.role(in: workspace), world.workspace(workspace)?.kind == "shop" else { return workspaceNotFound }
        guard let vehicleID = body["vehicle_id"] as? String,
              world.vehicles.contains(where: { $0.id == vehicleID && $0.workspaceID == workspace && $0.archivedAt == nil }) else {
            return failure(422, "vehicle_invalid", "Choose a vehicle of this shop.")
        }
        guard let title = (body["title"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !title.isEmpty else {
            return failure(422, "validation_failed", "A job needs a title.")
        }
        let manager = role == "owner" || role == "admin"
        let assignee = manager ? body["assignee_user_id"] as? String : world.me.id
        if let assignee, !world.memberships.contains(where: { $0.workspaceID == workspace && $0.userID == assignee }) {
            return failure(422, "assignee_invalid", "Not an active member of this shop.")
        }
        let job = LabJob(id: world.newID("job"), workspaceID: workspace, vehicleID: vehicleID, vehicleSnapshotID: nil,
                         title: title, reference: body["reference"] as? String, assigneeUserID: assignee,
                         status: "scheduled", createdBy: world.me.id, createdAt: now, version: 1,
                         simulated: world.workspace(workspace)?.simulated ?? false)
        world.jobs.append(job)
        return ok(jobJSON(job), status: 201)
    }

    private func patchJob(_ id: String, _ body: [String: Any]) -> LabHTTPReply {
        guard let index = jobIndex(id) else { return jobNotFound }
        guard isManager(world.jobs[index].workspaceID) else { return failure(403, "forbidden", "Managers only.") }
        if let problem = jobVersionProblem(index, body) { return problem }
        var job = world.jobs[index]
        if body["status"] as? String == "cancelled" {
            guard job.status == "scheduled" || job.status == "in_progress" else {
                return failure(409, "job_state_conflict", "This job can no longer be cancelled.")
            }
            job.status = "cancelled"
        } else if body.keys.contains("assignee_user_id") {
            job.assigneeUserID = body["assignee_user_id"] as? String
        } else {
            return failure(422, "validation_failed", "Send one change.")
        }
        job.version += 1
        world.jobs[index] = job
        return ok(jobJSON(job))
    }

    private func startJob(_ id: String, _ body: [String: Any]) -> LabHTTPReply {
        guard let index = jobIndex(id) else { return jobNotFound }
        if let problem = jobVersionProblem(index, body) { return problem }
        var job = world.jobs[index]
        guard job.assigneeUserID == world.me.id, job.status == "scheduled" else {
            return failure(409, "job_state_conflict", "This job cannot be started.")
        }
        guard let snapshot = body["vehicle_snapshot_id"] as? String,
              world.snapshots.contains(where: { $0.id == snapshot && $0.vehicleID == job.vehicleID }) else {
            return failure(409, "snapshot_stale", "Confirm the vehicle again.")
        }
        job.status = "in_progress"
        job.startedAt = now
        job.vehicleSnapshotID = snapshot
        job.version += 1
        world.jobs[index] = job
        return ok(jobJSON(job))
    }

    private func completeJob(_ id: String, _ body: [String: Any]) -> LabHTTPReply {
        guard let index = jobIndex(id) else { return jobNotFound }
        if let problem = jobVersionProblem(index, body) { return problem }
        var job = world.jobs[index]
        guard job.status == "in_progress", job.assigneeUserID == world.me.id || isManager(job.workspaceID) else {
            return failure(409, "job_state_conflict", "This job cannot be completed.")
        }
        job.status = "completed"
        job.completedAt = now
        job.completedBy = world.me.id
        job.completionSummary = body["summary"] as? String
        job.version += 1
        world.jobs[index] = job
        return ok(jobJSON(job))
    }

    private func jobVersionProblem(_ index: Int, _ body: [String: Any]) -> LabHTTPReply? {
        guard let version = body["version"] as? Int, version != world.jobs[index].version else { return nil }
        return failure(409, "job_version_conflict", "This job changed.")
    }

    private func createObservation(_ id: String, _ body: [String: Any]) -> LabHTTPReply {
        guard let index = jobIndex(id) else { return jobNotFound }
        let job = world.jobs[index]
        guard job.assigneeUserID == world.me.id, job.status == "in_progress" else {
            return failure(409, "job_state_conflict", "Observations are sent on your job in progress.")
        }
        guard let text = (body["text"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty else {
            return failure(422, "validation_failed", "An observation needs text.")
        }
        let observation = LabObservation(id: world.newID("observation"), workspaceID: job.workspaceID, workOrderID: job.id,
                                         authorUserID: world.me.id, text: text, createdAt: now, simulated: job.simulated)
        world.observations.append(observation)
        return ok(observationJSON(observation), status: 201)
    }

    private func acknowledge(_ id: String) -> LabHTTPReply {
        guard let index = world.observations.firstIndex(where: { $0.id == id }),
              world.role(in: world.observations[index].workspaceID) != nil else {
            return failure(404, "observation_not_found", "Observation not found.")
        }
        guard isManager(world.observations[index].workspaceID) else { return failure(403, "forbidden", "Managers only.") }
        if world.observations[index].acknowledgedAt == nil {
            world.observations[index].acknowledgedAt = now
            world.observations[index].acknowledgedBy = world.me.id
        }
        return ok(observationJSON(world.observations[index]))
    }

    // MARK: Invitations

    private func createInvitation(_ workspace: String) -> LabHTTPReply {
        guard let role = world.role(in: workspace) else { return workspaceNotFound }
        guard role == "owner" || role == "admin" else { return failure(403, "forbidden", "Managers only.") }
        let invitation = LabInvitation(id: world.newID("invitation"), workspaceID: workspace, status: "pending",
                                       createdBy: world.me.id, createdAt: now,
                                       expiresAt: LabTime.iso(clock().addingTimeInterval(7 * 86_400)),
                                       simulated: world.workspace(workspace)?.simulated ?? false)
        world.invitations.append(invitation)
        let prefix = "LabInviteSimulatedToken\(world.created)"
        let token = prefix + String(repeating: "x", count: max(0, 43 - prefix.count))
        var json = invitationJSON(invitation)
        json["token"] = token
        json["link"] = "carvis://invite/\(token)"
        return ok(json, status: 201)
    }

    private func revokeInvitation(_ id: String) -> LabHTTPReply {
        guard let index = world.invitations.firstIndex(where: { $0.id == id }),
              isManager(world.invitations[index].workspaceID) else {
            return failure(404, "invitation_not_found", "Invitation not found.")
        }
        if world.invitations[index].status == "pending" {
            world.invitations[index].status = "revoked"
            world.invitations[index].revokedAt = now
        }
        return ok(invitationJSON(world.invitations[index]))
    }

    // MARK: Conversations

    private func createConversation(_ body: [String: Any], _ request: LabHTTPRequest) -> LabHTTPReply {
        guard let workspace = scoped(request) else { return workspaceNotFound }
        guard let snapshotID = body["vehicle_snapshot_id"] as? String,
              world.snapshots.contains(where: { $0.id == snapshotID && $0.workspaceID == workspace }) else {
            return failure(404, "snapshot_not_found", "Confirm the vehicle again.")
        }
        for c in world.conversations.indices where world.conversations[c].userID == world.me.id
            && world.conversations[c].workspaceID == workspace && world.conversations[c].status == "open" {
            world.conversations[c].status = "ended"
            world.conversations[c].endReason = "superseded"
            world.conversations[c].endedAt = now
        }
        let conversation = LabConversation(id: world.newID("conversation"), userID: world.me.id, workspaceID: workspace,
                                           snapshotID: snapshotID, status: "open", endReason: nil, createdAt: now,
                                           lastActivityAt: now, endedAt: nil, turns: [])
        world.conversations.append(conversation)
        return ok(conversationSummaryJSON(conversation), status: 201)
    }

    private func ask(_ id: String, _ body: [String: Any]) -> LabHTTPReply {
        guard let index = conversationIndex(id) else { return conversationNotFound }
        guard world.conversations[index].status == "open" else {
            return failure(409, "conversation_ended", "This conversation has ended.")
        }
        guard let text = (body["text"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty else {
            return failure(422, "validation_failed", "A question is 1 to 2000 characters.")
        }
        let snapshot = world.snapshots.first { $0.id == world.conversations[index].snapshotID }
        let vehicle = snapshot.map { "\($0.year) \($0.make) \($0.model)" } ?? "vehicle"
        let reply = LabAnswers.reply(to: text, vehicle: vehicle)
        let turn = LabTurn(id: world.newID("turn"), createdAt: now, outcome: reply.outcome, refusalReason: reply.refusalReason,
                           question: text, answer: reply.text, textAvailable: true, sources: reply.sources, feedback: nil)
        world.conversations[index].turns.append(turn)
        world.conversations[index].lastActivityAt = turn.createdAt
        return ok(["status": turn.replyStatus, "text": reply.text, "simulated": true,
                   "turn": turnJSON(turn, conversationID: id)])
    }

    private func startCall(_ id: String) -> LabHTTPReply {
        guard let index = conversationIndex(id) else { return conversationNotFound }
        guard world.conversations[index].status == "open" else {
            return failure(409, "conversation_ended", "This conversation has ended.")
        }
        let callID = world.newID("call")
        calls[callID] = id
        return ok(["call_id": callID, "generation": calls.count, "bind_nonce": "lab-nonce-\(world.created)",
                   "bind_expires_at": LabTime.iso(clock().addingTimeInterval(60)),
                   "vapi_variables": ["carvis_call_id": callID, "carvis_conversation_id": id, "carvis_lab": "simulated"]],
                  status: 201)
    }

    private func createFeedback(_ turnID: String, _ body: [String: Any]) -> LabHTTPReply {
        guard let found = turnIndex(turnID) else { return failure(404, "turn_not_found", "Turn not found.") }
        let (c, t) = found
        guard world.conversations[c].turns[t].feedback == nil else {
            return failure(409, "feedback_exists", "This answer already has your report.")
        }
        guard let kind = body["kind"] as? String, ["incorrect", "unhelpful", "missing"].contains(kind) else {
            return failure(422, "validation_failed", "Choose a kind.")
        }
        let feedback = LabFeedback(id: world.newID("feedback"), kind: kind, comment: body["comment"] as? String,
                                   createdAt: now)
        world.conversations[c].turns[t].feedback = feedback
        return ok(["id": feedback.id, "turn_id": turnID, "kind": kind, "created_at": feedback.createdAt], status: 201)
    }

    // MARK: Lookups

    /// `X-Workspace-Id`, when it names one of the caller's workspaces.
    private func scoped(_ request: LabHTTPRequest) -> String? {
        guard let id = request.header("x-workspace-id"), world.role(in: id) != nil else { return nil }
        return id
    }

    private func isManager(_ workspace: String) -> Bool {
        let role = world.role(in: workspace)
        return role == "owner" || role == "admin"
    }

    private func readable(_ job: LabJob) -> Bool {
        world.role(in: job.workspaceID) != nil && (job.assigneeUserID == world.me.id || isManager(job.workspaceID))
    }

    private func jobIndex(_ id: String) -> Int? {
        world.jobs.firstIndex { $0.id == id && readable($0) }
    }

    private func vehicleIndex(_ id: String, _ request: LabHTTPRequest) -> Int? {
        guard let workspace = scoped(request) else { return nil }
        return world.vehicles.firstIndex { $0.id == id && $0.workspaceID == workspace }
    }

    private func conversationIndex(_ id: String) -> Int? {
        world.conversations.firstIndex { $0.id == id && $0.userID == world.me.id && world.role(in: $0.workspaceID) != nil }
    }

    private func turnIndex(_ id: String) -> (Int, Int)? {
        for c in world.conversations.indices where world.conversations[c].userID == world.me.id {
            if let t = world.conversations[c].turns.firstIndex(where: { $0.id == id }) { return (c, t) }
        }
        return nil
    }

    // MARK: JSON

    private func meJSON() -> [String: Any] {
        ["id": world.me.id, "email": world.me.email, "display_name": opt(world.me.displayName),
         "created_at": "2026-09-01T08:00:00Z", "features": ["feedback_comment": true]]
    }

    private func workspaceJSON(_ workspace: LabWorkspace, role: String) -> [String: Any] {
        ["id": workspace.id, "kind": workspace.kind, "name": workspace.name, "role": role,
         "created_at": workspace.createdAt, "simulated": workspace.simulated, "demonstration": workspace.demonstration]
    }

    private func deletionJSON() -> [String: Any] {
        ["status": world.deleting ? "deleting" : "active", "delete_after": opt(world.deleting ? world.deleteAfter : nil)]
    }

    private func exportJSON() -> [String: Any] {
        let mine = Set(world.myWorkspaces.map(\.workspace.id))
        return ["exported_at": now,
                "profile": ["id": world.me.id, "email": world.me.email, "display_name": opt(world.me.displayName),
                            "created_at": "2026-09-01T08:00:00Z"],
                "workspaces": world.myWorkspaces.map { workspaceJSON($0.workspace, role: $0.role) },
                "vehicles": world.vehicles.filter { mine.contains($0.workspaceID) }.map(vehicleJSON),
                "conversations": world.conversations.filter { $0.userID == world.me.id }.map(conversationSummaryJSON),
                "simulated": true]
    }

    private func coverageJSON(_ workspace: String) -> [[String: Any]] {
        func item(_ kind: String, _ subject: [String: String], trim: String? = nil) -> [String: Any] {
            var full: [String: Any] = [:]
            for key in ["component", "operation", "property", "axle", "side", "level", "depth"] { full[key] = opt(subject[key]) }
            return ["vehicle": ["make": "simmotors", "model": "sim_one", "year_from": 2020, "year_to": 2021, "trim": opt(trim),
                                "engine": NSNull()],
                    "kind": kind, "subject": full, "simulated": true]
        }
        // The synthetic Sim One manual's published records (sim-one.draft.json), as `/v1/coverage` lists them.
        return [
            item("specification", ["component": "wheel_fastener", "operation": "installation", "property": "torque",
                                   "axle": "front"]),
            item("specification", ["component": "wheel_fastener", "operation": "installation", "property": "torque",
                                   "axle": "rear"]),
            item("procedure", ["component": "wheel_fastener", "operation": "installation", "axle": "front"]),
            item("specification", ["component": "suspension_height", "operation": "inspection", "property": "dimension",
                                   "axle": "front"], trim: "sim_sport"),
        ]
    }

    private func attributesJSON(_ attributes: [String: LabAttribute]) -> [String: Any] {
        attributes.mapValues { attribute -> Any in
            attribute.state == "known" ? ["state": "known", "value": attribute.value ?? ""] : ["state": attribute.state]
        }
    }

    private func attributes(_ raw: Any?) -> [String: LabAttribute] {
        var result = LabVehicle.attributes()
        for (name, value) in raw as? [String: Any] ?? [:] {
            guard let value = value as? [String: Any], let state = value["state"] as? String else { continue }
            result[name] = LabAttribute(state: state, value: state == "known" ? value["value"] as? String : nil)
        }
        return result
    }

    private func vehicleJSON(_ vehicle: LabVehicle) -> [String: Any] {
        ["id": vehicle.id, "workspace_id": vehicle.workspaceID, "vin": opt(vehicle.vin), "year": vehicle.year,
         "make": vehicle.make, "model": vehicle.model, "attributes": attributesJSON(vehicle.attributes),
         "source": vehicle.source, "version": vehicle.version, "archived_at": opt(vehicle.archivedAt),
         "created_at": "2026-09-01T08:00:00Z", "updated_at": "2026-12-01T08:00:00Z"]
    }

    private func jobJSON(_ job: LabJob) -> [String: Any] {
        ["id": job.id, "workspace_id": job.workspaceID, "vehicle_id": job.vehicleID,
         "vehicle_snapshot_id": opt(job.vehicleSnapshotID), "title": job.title, "reference": opt(job.reference),
         "assignee_user_id": opt(job.assigneeUserID), "status": job.status, "created_by": job.createdBy,
         "created_at": job.createdAt, "started_at": opt(job.startedAt), "completed_at": opt(job.completedAt),
         "completed_by": opt(job.completedBy), "completion_summary": opt(job.completionSummary), "version": job.version,
         "simulated": job.simulated]
    }

    private func observationJSON(_ observation: LabObservation) -> [String: Any] {
        ["id": observation.id, "work_order_id": observation.workOrderID, "author_user_id": observation.authorUserID,
         "text": opt(observation.text), "text_available": observation.text != nil, "created_at": observation.createdAt,
         "acknowledged_by": opt(observation.acknowledgedBy), "acknowledged_at": opt(observation.acknowledgedAt),
         "simulated": observation.simulated]
    }

    private func memberJSON(_ membership: LabMembership) -> [String: Any] {
        let person = world.person(membership.userID)
        return ["user_id": membership.userID, "email": opt(person?.email), "display_name": opt(person?.displayName),
                "role": membership.role]
    }

    private func invitationJSON(_ invitation: LabInvitation) -> [String: Any] {
        ["id": invitation.id, "workspace_id": invitation.workspaceID, "role": "member", "status": invitation.status,
         "created_by": invitation.createdBy, "created_at": invitation.createdAt, "expires_at": invitation.expiresAt,
         "revoked_at": opt(invitation.revokedAt), "accepted_by": opt(invitation.acceptedBy),
         "accepted_at": opt(invitation.acceptedAt), "simulated": invitation.simulated]
    }

    private func integrationsJSON(_ workspace: LabWorkspace) -> [String: Any] {
        // As backend/api_v1/integrations.py: the lab's shops have a synthetic Brain scope; personal workspaces none.
        let brain = workspace.simulated && workspace.kind == "shop"
        return ["items": [
            ["id": "nhtsa_vpic", "status": "available", "simulated": false],
            ["id": "shop_system", "status": "not_connected", "simulated": workspace.simulated],
            ["id": "motor", "status": "licence_required", "simulated": false],
            ["id": "carvis_brain", "status": brain ? "synthetic" : "unavailable", "simulated": brain],
        ]]
    }

    private func conversationVehicleJSON(_ conversation: LabConversation) -> [String: Any] {
        let snapshot = world.snapshots.first { $0.id == conversation.snapshotID }
        return ["vehicle_id": opt(snapshot?.vehicleID ?? ""), "snapshot_id": conversation.snapshotID,
                "year": opt(snapshot?.year), "make": opt(snapshot?.make), "model": opt(snapshot?.model)]
    }

    private func conversationSummaryJSON(_ conversation: LabConversation) -> [String: Any] {
        let first = conversation.turns.first
        let preview = first.flatMap { $0.textAvailable ? $0.question.map { String($0.prefix(120)) } : nil }
        return ["id": conversation.id, "status": conversation.status, "end_reason": opt(conversation.endReason),
                "created_at": conversation.createdAt, "last_activity_at": conversation.lastActivityAt,
                "ended_at": opt(conversation.endedAt), "vehicle": conversationVehicleJSON(conversation),
                "turn_count": conversation.turns.count, "preview": opt(preview), "simulated": true]
    }

    private func conversationDetailJSON(_ conversation: LabConversation) -> [String: Any] {
        let snapshot = world.snapshots.first { $0.id == conversation.snapshotID }
        var attributes: [String: Any] = [:]
        if let trim = snapshot?.trim { attributes["trim"] = ["state": "known", "value": trim] } else {
            attributes["trim"] = ["state": "unknown"]
        }
        let vehicle: [String: Any] = [
            "id": conversation.snapshotID, "vehicle_id": opt(snapshot?.vehicleID ?? ""),
            "vehicle_version": snapshot?.vehicleVersion ?? 1,
            "config": ["schema_version": 1, "year": opt(snapshot?.year), "make": opt(snapshot?.make),
                       "model": opt(snapshot?.model), "attributes": attributes],
            "confirmed_at": snapshot?.confirmedAt ?? conversation.createdAt,
        ]
        return ["id": conversation.id, "status": conversation.status, "end_reason": opt(conversation.endReason),
                "created_at": conversation.createdAt, "last_activity_at": conversation.lastActivityAt,
                "ended_at": opt(conversation.endedAt), "vehicle": vehicle, "simulated": true,
                "turns": ["items": conversation.turns.map { turnJSON($0, conversationID: conversation.id) },
                          "next_cursor": NSNull()]]
    }

    private func turnJSON(_ turn: LabTurn, conversationID: String) -> [String: Any] {
        let evidence: [[String: Any]] = turn.sources.enumerated().map { offset, source in
            ["ordinal": offset + 1, "evidence_id": source.evidenceID, "version": 1, "status": "simulated",
             "title": LabSource.title, "publisher": LabSource.publisher, "revision": LabSource.revision, "page": source.page,
             "section": source.section, "table": opt(source.table), "conditions": opt(source.conditions)]
        }
        var json: [String: Any] = [
            "id": turn.id, "conversation_id": conversationID, "created_at": turn.createdAt, "outcome": turn.outcome,
            "refusal_reason": opt(turn.refusalReason), "question_text": opt(turn.question), "answer_text": opt(turn.answer),
            "text_available": turn.textAvailable, "evidence": evidence, "simulated": true,
        ]
        json["feedback"] = turn.feedback.map { feedback -> Any in
            ["id": feedback.id, "kind": feedback.kind, "comment": opt(feedback.comment), "created_at": feedback.createdAt]
        } ?? NSNull()
        return json
    }

    /// A page of a list; empty in the `empty` state unless the list is an account read.
    private func page(_ items: [[String: Any]], emptiable: Bool = true) -> [String: Any] {
        ["items": emptiable && state == .empty ? [] : items, "next_cursor": NSNull()]
    }

    // MARK: Replies

    private func opt<T>(_ value: T?) -> Any { value.map { $0 as Any } ?? NSNull() }

    private var noContent: LabHTTPReply { .response(status: 204, body: Data()) }
    private var workspaceNotFound: LabHTTPReply { failure(404, "workspace_not_found", "Not one of your workspaces.") }
    private var jobNotFound: LabHTTPReply { failure(404, "job_not_found", "Job not found.") }
    private var conversationNotFound: LabHTTPReply { failure(404, "conversation_not_found", "Conversation not found.") }

    private func ok(_ object: [String: Any], status: Int = 200) -> LabHTTPReply {
        .response(status: status, body: encode(object))
    }

    private func raw(_ status: Int, _ object: [String: Any]) -> LabHTTPReply {
        .response(status: status, body: encode(object))
    }

    /// The `/v1` error envelope (V1.ErrorEnvelope).
    private func failure(_ status: Int, _ code: String, _ message: String, retryable: Bool = false,
                         details: [String: String]? = nil) -> LabHTTPReply {
        var error: [String: Any] = ["code": code, "message": message, "request_id": "lab-\(requests)", "retryable": retryable]
        if let details { error["details"] = details }
        return .response(status: status, body: encode(["error": error]))
    }

    private func encode(_ object: [String: Any]) -> Data {
        (try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])) ?? Data("{}".utf8)
    }
}
#endif
