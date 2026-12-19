import Foundation
import Observation

/// The selected shop as its manager sees it over `/v1` (roadmap 15, M4-10): every job, the observations that need
/// review, the team (owners only) and the manager's job writes. The rules are in `ManagerJourney.swift`; this store sends
/// only what those values allow, once.
@Observable
@MainActor
final class ManagerStore {
    private(set) var jobs: [V1.Job] = []
    private(set) var loaded = false
    private(set) var loading = false
    private(set) var problem: ManagerProblem?
    /// Observations of the open jobs the overview scanned, by job ID.
    private(set) var observations: [String: [V1.Observation]] = [:]
    /// Nil until read, and always nil for an admin (the member list is for owners).
    private(set) var members: [V1.Member]?
    private(set) var create = KeyedCreate<ManagerJobCreateBody, V1.Job>()

    let garage: GarageStore
    @ObservationIgnored private let session: SessionStore

    init(session: SessionStore, garage: GarageStore) {
        self.session = session
        self.garage = garage
    }

    var workspace: V1.Workspace? { session.selectedWorkspace }
    var shopName: String { workspace?.name ?? "This shop" }
    var kind: ShopKind { ShopKind(workspace) }
    var simulated: Bool { workspace?.simulated == true }
    var userID: String? { session.me?.id }
    var greetingName: String? { session.me?.displayName }
    var access: ManagerAccess { ManagerAccess(userID: session.me?.id, role: workspace?.role, kind: kind) }
    var client: V1Client { session.client }
    var overview: ManagerOverview { ManagerOverview(jobs: jobs, observations: observations) }
    var groups: ManagerJobGroups { ManagerJobGroups(jobs) }

    func assignee(_ job: V1.Job) -> String { AssigneeText.text(job.assigneeUserID, me: userID, members: members) }
    func vehicle(_ job: V1.Job) -> V1.Vehicle? { garage.vehicles.first { $0.id == job.vehicleID } }

    /// The jobs, then (for the overview) the observations of the open ones, then the team when the caller may read it.
    func reload() async {
        guard access.canManageJobs, let workspace = workspace?.id, !loading else { return }
        loading = true
        defer { loading = false }
        do {
            var items: [V1.Job] = []
            var cursor: String?
            repeat {
                let page = try await client.jobsPage(workspaceID: workspace, cursor: cursor)
                items += page.items
                cursor = page.nextCursor
            } while cursor != nil && items.count < 1000
            guard workspace == session.selectedWorkspaceID else { return }
            jobs = items
            loaded = true
            problem = nil
        } catch is CancellationError {
            return
        } catch {
            await present(ManagerProblem.from(error as? V1.Failure ?? .transport, during: .listJobs))
            return
        }
        await scanObservations()
        await loadMembers()
        if !garage.loaded { await garage.reload() }
    }

    func update(_ job: V1.Job) {
        if let index = jobs.firstIndex(where: { $0.id == job.id }) { jobs[index] = job } else { jobs.append(job) }
    }

    func drop(jobID: String) {
        jobs.removeAll { $0.id == jobID }
        observations[jobID] = nil
    }

    func replace(observations items: [V1.Observation], of jobID: String) { observations[jobID] = items }

    func handleSignedOut() async { await session.handle(.unauthorized) }

    // MARK: New job (M04 "Assign work")

    func beginCreate() { create = KeyedCreate() }

    func createJob(_ body: ManagerJobCreateBody?) async -> (job: V1.Job, accepted: Bool)? {
        guard access.canManageJobs, let workspace = workspace?.id, let pending = create.submit(body) else { return nil }
        do {
            let job = try await client.managerCreateJob(workspaceID: workspace, body: pending.body, key: pending.key)
            let accepted = create.receive(job, for: pending)
            update(job)
            return (job, accepted)
        } catch is CancellationError {
            create.fail(ManagerProblem(message: "Creating the job was interrupted. Try again: the same job is sent once.", next: .retry),
                        for: pending)
        } catch {
            let problem = ManagerProblem.from(error as? V1.Failure ?? .transport, during: .createJob)
            create.fail(problem, for: pending)
            if problem.next == .signedOut { await handleSignedOut() }
            if problem.next == .reload { await loadMembers() }
        }
        return nil
    }

    func detail(for job: V1.Job) -> ManagerJobModel { ManagerJobModel(job: job, store: self) }

    // MARK: Private

    private func scanObservations() async {
        var found: [String: [V1.Observation]] = [:]
        for job in ManagerOverview.jobsToScan(jobs) {
            do {
                found[job.id] = try await client.observationsPage(jobID: job.id, cursor: nil).items
            } catch is CancellationError {
                return
            } catch {
                // The overview stays usable; the job's own screen reads its observations and shows its own failure.
                continue
            }
        }
        observations = found
    }

    func loadMembers() async {
        guard access.canListMembers, let workspace = workspace?.id else { members = nil; return }
        do {
            var items: [V1.Member] = []
            var cursor: String?
            repeat {
                let page = try await client.membersPage(workspaceID: workspace, cursor: cursor)
                items += page.items
                cursor = page.nextCursor
            } while cursor != nil && items.count < 1000
            members = items
        } catch is CancellationError {
            return
        } catch {
            members = nil   // names fall back to "A technician"; the Team tab shows the failure itself
        }
    }

    private func present(_ problem: ManagerProblem) async {
        self.problem = problem
        if problem.next == .signedOut { await handleSignedOut() }
    }
}

/// One job as its manager sees it (M05–M07): reassign, cancel, observations and their acknowledgment, the completion
/// summary. One write at a time; a failure that says the job changed reads it again (a read, never a resent write).
@Observable
@MainActor
final class ManagerJobModel {
    private(set) var job: V1.Job
    private(set) var observations: [V1.Observation] = []
    private(set) var gate = WriteGate()
    private(set) var gone = false
    private(set) var loading = false
    /// What the last write did, for its confirmation line.
    private(set) var done: String?
    /// Observations acknowledged from this screen (M07 shows them as reviewed).
    private(set) var acknowledgedHere: Set<String> = []

    @ObservationIgnored let store: ManagerStore

    init(job: V1.Job, store: ManagerStore) {
        self.job = job
        self.store = store
    }

    var access: ManagerAccess { store.access }
    var assignee: String { store.assignee(job) }
    var vehicle: V1.Vehicle? { store.vehicle(job) }
    var sync: JobSyncStatus { JobSyncStatus(simulated: job.simulated) }
    var canReassign: Bool { access.canManageJobs && (job.status == .scheduled || job.status == .inProgress) }
    var canCancel: Bool { access.canManageJobs && (job.status == .scheduled || job.status == .inProgress) }
    var choices: [AssigneeChoice] { access.assigneeChoices(members: store.members) }

    func load() async {
        loading = true
        defer { loading = false }
        await read()
    }

    func assign(_ choice: AssigneeChoice) async {
        guard canReassign, choice.userID != job.assigneeUserID else { return }
        await patch(.assign(version: job.version, assigneeUserID: choice.userID), name: "assign", operation: .assign,
                    done: choice.userID == nil ? "Job unassigned" : "Assigned to \(choice.title)")
    }

    func cancel() async {
        guard canCancel else { return }
        await patch(.cancel(version: job.version), name: "cancel", operation: .cancel, done: "Job cancelled")
    }

    func acknowledge(_ observation: V1.Observation) async {
        let name = "ack-\(observation.id)"
        guard access.canAcknowledge, !observation.isAcknowledged, gate.begin(name) else { return }
        done = nil
        do {
            let updated = try await store.client.acknowledge(observationID: observation.id)
            gate.succeed(name)
            if let index = observations.firstIndex(where: { $0.id == updated.id }) { observations[index] = updated }
            acknowledgedHere.insert(updated.id)
            store.replace(observations: observations, of: job.id)
            done = "Observation acknowledged"
        } catch is CancellationError {
            gate.fail(name, ManagerProblem(message: "This was interrupted. Tap Try again to send it once more.", next: .retry))
        } catch {
            let problem = ManagerProblem.from(error as? V1.Failure ?? .transport, during: .acknowledge)
            gate.fail(name, problem)
            await follow(problem)
        }
    }

    func retryAcknowledge(_ observation: V1.Observation) async {
        guard gate.canRetry("ack-\(observation.id)") else { return }
        await acknowledge(observation)
    }

    func observation(_ id: String) -> V1.Observation? { observations.first { $0.id == id } }

    // MARK: Private

    /// The manual "Try again" after an unanswered assign or cancel: the same body, at the same version, once. If the
    /// first one did arrive, the server answers a version conflict and the job is read again; nothing changes twice.
    func retryPatch() async {
        guard let last = lastPatch, gate.canRetry(last.name) else { return }
        await patch(last.body, name: last.name, operation: last.operation, done: last.done)
    }

    var canRetryPatch: Bool { lastPatch.map { gate.canRetry($0.name) } ?? false }

    @ObservationIgnored private var lastPatch: (body: JobPatchBody, name: String, operation: ManagerProblem.Operation, done: String)?

    private func patch(_ body: JobPatchBody, name: String, operation: ManagerProblem.Operation, done text: String) async {
        guard gate.begin(name) else { return }
        lastPatch = (body, name, operation, text)
        done = nil
        do {
            let updated = try await store.client.patchJob(id: job.id, body: body)
            gate.succeed(name)
            job = updated
            store.update(updated)
            done = text
        } catch is CancellationError {
            gate.fail(name, ManagerProblem(message: "This was interrupted. Reload the job before trying again.", next: .reload))
        } catch {
            gate.fail(name, ManagerProblem.from(error as? V1.Failure ?? .transport, during: operation))
            if let problem = gate.problem { await follow(problem) }
        }
    }

    private func read() async {
        do {
            let fresh = try await store.client.job(id: job.id)
            job = fresh
            store.update(fresh)
            var items: [V1.Observation] = []
            var cursor: String?
            repeat {
                let page = try await store.client.observationsPage(jobID: fresh.id, cursor: cursor)
                items += page.items
                cursor = page.nextCursor
            } while cursor != nil && items.count < 1000
            observations = items
            store.replace(observations: items, of: fresh.id)
        } catch is CancellationError {
            return
        } catch {
            let problem = ManagerProblem.from(error as? V1.Failure ?? .transport, during: .readJob)
            if !gate.isSending { gate.show(problem) }
            if problem.next == .leave { markGone() }
            if problem.next == .signedOut { await store.handleSignedOut() }
        }
    }

    private func follow(_ problem: ManagerProblem) async {
        switch problem.next {
        case .reload:
            await read()
            await store.loadMembers()
        case .leave:
            markGone()
        case .signedOut:
            await store.handleSignedOut()
        case .retry, .none:
            break
        }
    }

    private func markGone() {
        gone = true
        store.drop(jobID: job.id)
    }
}

/// A vehicle's service history: its completed jobs the caller may read (`GET /v1/vehicles/{id}/jobs`).
@Observable
@MainActor
final class ServiceHistoryModel {
    private(set) var jobs: [V1.Job] = []
    private(set) var loaded = false
    private(set) var problem: ManagerProblem?
    let vehicleID: String
    @ObservationIgnored private let store: ManagerStore

    init(vehicleID: String, store: ManagerStore) {
        self.vehicleID = vehicleID
        self.store = store
    }

    func load() async {
        guard let workspace = store.workspace?.id else { return }
        do {
            var items: [V1.Job] = []
            var cursor: String?
            repeat {
                let page = try await store.client.vehicleJobsPage(vehicleID: vehicleID, workspaceID: workspace, cursor: cursor)
                items += page.items
                cursor = page.nextCursor
            } while cursor != nil && items.count < 1000
            jobs = items
            loaded = true
            problem = nil
        } catch is CancellationError {
            return
        } catch {
            problem = ManagerProblem.from(error as? V1.Failure ?? .transport, during: .history)
            if problem?.next == .signedOut { await store.handleSignedOut() }
        }
    }
}

/// The Team tab (M08, M09): members for owners, invitations for managers, creating one (its code shown once) and
/// revoking a pending one.
@Observable
@MainActor
final class TeamStore {
    private(set) var members: [V1.Member]?
    private(set) var membersProblem: ManagerProblem?
    private(set) var invitations: [V1.Invitation] = []
    private(set) var invitationsLoaded = false
    private(set) var invitationsProblem: ManagerProblem?
    private(set) var invite = InviteMachine()
    private(set) var gate = WriteGate()
    /// The invitation whose revoke failed, for the problem line under it.
    private(set) var revokeFailed: String?

    @ObservationIgnored private let session: SessionStore

    init(session: SessionStore) { self.session = session }

    var workspace: V1.Workspace? { session.selectedWorkspace }
    var shopName: String { workspace?.name ?? "This shop" }
    var kind: ShopKind { ShopKind(workspace) }
    var simulated: Bool { workspace?.simulated == true }
    var userID: String? { session.me?.id }
    var access: ManagerAccess { ManagerAccess(userID: session.me?.id, role: workspace?.role, kind: kind) }
    private var client: V1Client { session.client }

    var pending: [V1.Invitation] { invitations.filter { InvitationState($0.status) == .pending } }
    var past: [V1.Invitation] { invitations.filter { InvitationState($0.status) != .pending } }

    func reload() async {
        await loadMembers()
        await loadInvitations()
    }

    func loadMembers() async {
        guard access.canListMembers, let workspace = workspace?.id else { members = nil; return }
        do {
            var items: [V1.Member] = []
            var cursor: String?
            repeat {
                let page = try await client.membersPage(workspaceID: workspace, cursor: cursor)
                items += page.items
                cursor = page.nextCursor
            } while cursor != nil && items.count < 1000
            members = items
            membersProblem = nil
        } catch is CancellationError {
            return
        } catch {
            membersProblem = ManagerProblem.from(error as? V1.Failure ?? .transport, during: .members)
            if membersProblem?.next == .signedOut { await session.handle(.unauthorized) }
        }
    }

    func loadInvitations() async {
        guard access.canSeeInvitations, let workspace = workspace?.id else { invitations = []; return }
        do {
            var items: [V1.Invitation] = []
            var cursor: String?
            repeat {
                let page = try await client.invitationsPage(workspaceID: workspace, cursor: cursor)
                items += page.items
                cursor = page.nextCursor
            } while cursor != nil && items.count < 1000
            // Newest first: the server pages by ID.
            invitations = items.sorted { ($0.createdAt, $0.id) > ($1.createdAt, $1.id) }
            invitationsLoaded = true
            invitationsProblem = nil
        } catch is CancellationError {
            return
        } catch {
            invitationsProblem = ManagerProblem.from(error as? V1.Failure ?? .transport, during: .invitations)
            if invitationsProblem?.next == .signedOut { await session.handle(.unauthorized) }
        }
    }

    // MARK: Invite (M09)

    /// One invitation per tap; never resent by itself (the route takes no key).
    func createInvitation() async {
        guard access.canInvite, let workspace = workspace?.id, let attempt = invite.begin() else { return }
        do {
            let created = try await client.createInvitation(workspaceID: workspace)
            invite.receive(created, attempt: attempt)
            invitations.insert(created.invitation, at: 0)
        } catch is CancellationError {
            invite.fail(ManagerProblem.invitationUncertain, attempt: attempt)
            await loadInvitations()
        } catch {
            let problem = ManagerProblem.from(error as? V1.Failure ?? .transport, during: .invite)
            invite.fail(problem, attempt: attempt)
            if problem.next == .signedOut { await session.handle(.unauthorized) }
            if problem.next == .reload { await loadInvitations() }
        }
    }

    /// The invite sheet closed: the token is forgotten; it cannot be shown again.
    func closeInvite() { invite.clear() }

    // MARK: Revoke

    func revoke(_ invitation: V1.Invitation) async {
        let name = "revoke-\(invitation.id)"
        guard access.canInvite, InvitationState(invitation.status).canRevoke, gate.begin(name) else { return }
        revokeFailed = nil
        do {
            let updated = try await client.revokeInvitation(id: invitation.id)
            gate.succeed(name)
            if let index = invitations.firstIndex(where: { $0.id == updated.id }) { invitations[index] = updated }
        } catch is CancellationError {
            gate.fail(name, ManagerProblem(message: "This was interrupted. Tap Revoke again to send it once more.", next: .none))
            revokeFailed = invitation.id
        } catch {
            let problem = ManagerProblem.from(error as? V1.Failure ?? .transport, during: .revoke)
            gate.fail(name, problem)
            revokeFailed = invitation.id
            if problem.next == .signedOut { await session.handle(.unauthorized) }
            if problem.next == .reload { await loadInvitations() }
        }
    }

    func retryRevoke(_ invitation: V1.Invitation) async {
        guard gate.canRetry("revoke-\(invitation.id)") else { return }
        await revoke(invitation)
    }
}

/// The onboarding demonstration (M01, M02 and joining): create a shop, real or simulated, and accept an invitation from a
/// code or a `carvis://invite/` link. Both end by reading the memberships again; the user then opens the shop.
@Observable
@MainActor
final class OnboardingStore {
    private(set) var create = KeyedCreate<ShopCreateBody, V1.Workspace>()
    private(set) var joining = false
    private(set) var joinProblem: ManagerProblem?
    private(set) var joined: V1.Workspace?
    private(set) var integrations: V1.Integrations?
    private(set) var integrationsProblem: ManagerProblem?

    @ObservationIgnored let session: SessionStore

    init(session: SessionStore) { self.session = session }

    func beginCreate() { create = KeyedCreate() }

    func createShop(_ body: ShopCreateBody?) async {
        guard let pending = create.submit(body) else { return }
        do {
            let shop = try await session.client.createShop(body: pending.body, key: pending.key)
            guard create.receive(shop, for: pending) else { return }
            _ = await session.refreshWorkspaces()
            await loadIntegrations(shop.id)
        } catch is CancellationError {
            create.fail(ManagerProblem(message: "Creating the shop was interrupted. Try again: the same shop is sent once.", next: .retry),
                        for: pending)
        } catch {
            let problem = ManagerProblem.from(error as? V1.Failure ?? .transport, during: .createShop)
            create.fail(problem, for: pending)
            if problem.next == .signedOut { await session.handle(.unauthorized) }
        }
    }

    /// Sends the code once per tap. Nothing is accepted without the tap.
    func accept(_ text: String) async {
        guard !joining, let token = InviteToken.parse(text) else { return }
        joining = true
        joinProblem = nil
        defer { joining = false }
        do {
            let shop = try await session.client.acceptInvitation(body: InvitationAcceptBody(token: token))
            joined = shop
            _ = await session.refreshWorkspaces()
        } catch is CancellationError {
            joinProblem = ManagerProblem(message: "Joining was interrupted. Tap Join shop to try once more.", next: .none)
        } catch {
            let problem = ManagerProblem.from(error as? V1.Failure ?? .transport, during: .accept)
            joinProblem = problem
            if problem.next == .signedOut { await session.handle(.unauthorized) }
        }
    }

    func loadIntegrations(_ workspaceID: String) async {
        do {
            integrations = try await session.client.integrations(workspaceID: workspaceID)
            integrationsProblem = nil
        } catch is CancellationError {
            return
        } catch {
            integrationsProblem = ManagerProblem.from(error as? V1.Failure ?? .transport, during: .integrations)
        }
    }

    /// Opens the new or joined shop (its coverage screen comes first, as for any workspace).
    func open(_ workspaceID: String) {
        guard let listed = session.workspaces.first(where: { $0.id == workspaceID }) else { return }
        session.select(listed)
    }
}
