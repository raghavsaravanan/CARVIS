import Foundation
import Observation

/// The selected shop's jobs over `/v1` (roadmap 15, M4-9a): the list the server returns for the caller (a technician's
/// own jobs; nothing is filtered or added here), new jobs, and each job's screen. The rules are in `JobJourney.swift`;
/// this store only sends what those machines hand it, once.
@Observable
@MainActor
final class JobStore {
    private(set) var jobs: [V1.Job] = []
    private(set) var loaded = false
    private(set) var loading = false
    private(set) var problem: JobProblem?
    private(set) var create = JobCreateMachine()

    let garage: GarageStore
    @ObservationIgnored private let session: SessionStore

    init(session: SessionStore, garage: GarageStore) {
        self.session = session
        self.garage = garage
    }

    /// Jobs exist only in a shop; a personal workspace shows that plainly instead of asking.
    var isShop: Bool { session.selectedWorkspace?.kind == .shop }
    var simulated: Bool { session.selectedWorkspace?.simulated == true }
    var userID: String? { session.me?.id }
    var viewer: JobViewer { JobViewer(userID: session.me?.id, membershipRole: session.selectedWorkspace?.role) }
    var client: V1Client { session.client }

    /// Open work first (in progress, then scheduled), then the rest, each in the server's order.
    var openJobs: [V1.Job] {
        jobs.filter { $0.status == .inProgress } + jobs.filter { $0.status == .scheduled }
    }
    var closedJobs: [V1.Job] { jobs.filter { $0.status != .inProgress && $0.status != .scheduled } }

    func reload() async {
        guard isShop, let workspace = session.selectedWorkspaceID, !loading else { return }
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
            await present(JobProblem.from(error as? V1.Failure ?? .transport, during: .list))
        }
    }

    /// Replaces one job in the list with the server's newer copy (after a detail read or write).
    func update(_ job: V1.Job) {
        if let index = jobs.firstIndex(where: { $0.id == job.id }) { jobs[index] = job } else { jobs.append(job) }
    }

    func dropJob(id: String) { jobs.removeAll { $0.id == id } }

    // MARK: New job

    func beginCreate() { create = JobCreateMachine() }

    /// Sends the draft once. Returns the job only when the current attempt accepted the reply; a late reply still
    /// goes into the list (it is the server's job) but returns `accepted: false`, so nothing navigates on it.
    func createJob(_ body: JobCreateBody?) async -> (job: V1.Job, accepted: Bool)? {
        guard viewer.canCreate, let workspace = session.selectedWorkspaceID, let pending = create.submit(body) else { return nil }
        do {
            let job = try await client.createJob(workspaceID: workspace, body: pending.body, key: pending.key)
            let accepted = create.receive(job, for: pending)
            update(job)
            return (job, accepted)
        } catch is CancellationError {
            create.fail(JobProblem(message: "Creating the job was interrupted. Try again: the same job is sent once.", next: .retry),
                        for: pending)
        } catch {
            let problem = JobProblem.from(error as? V1.Failure ?? .transport, during: .create)
            create.fail(problem, for: pending)
            if problem.next == .signedOut { await session.handle(.unauthorized) }
        }
        return nil
    }

    func detail(for job: V1.Job) -> JobDetailModel { JobDetailModel(job: job, store: self) }

    func handleSignedOut() async { await session.handle(.unauthorized) }

    private func present(_ problem: JobProblem) async {
        self.problem = problem
        if problem.next == .signedOut { await session.handle(.unauthorized) }
    }
}

/// One job's screen: its observations and the detail machine. Every write is the machine's; the reply or failure goes
/// back to it, and a failure that says the job changed reads it again (a read only, never a resent write).
@Observable
@MainActor
final class JobDetailModel {
    private(set) var machine: JobDetailMachine
    private(set) var observations: [V1.Observation] = []
    private(set) var loading = false
    /// True after a 404: the job is gone for this caller.
    private(set) var gone = false
    /// The input the draft field uses; M4-9b may replace it with one that also offers dictation.
    @ObservationIgnored let input: DraftInput = TypedDraftInput()

    @ObservationIgnored private let store: JobStore

    init(job: V1.Job, store: JobStore) {
        machine = JobDetailMachine(job: job)
        self.store = store
    }

    var job: V1.Job { machine.job }
    var garage: GarageStore { store.garage }
    var sync: JobSyncStatus { JobSyncStatus(simulated: job.simulated) }
    var activity: [JobActivity] { JobActivity.timeline(job: job, observations: observations) }

    var vehicle: V1.Vehicle? { garage.vehicles.first { $0.id == job.vehicleID } }
    var isAssignee: Bool { store.viewer.isAssignee(job) }
    var assignment: String { store.viewer.assignment(job) }

    var startGate: JobStartGate {
        JobStartGate.evaluate(job: job, userID: store.userID, active: garage.active, vehicle: vehicle)
    }

    func load() async {
        loading = true
        defer { loading = false }
        if !garage.loaded { await garage.reload() }
        await read()
    }

    // MARK: Writes (each only from the machine)

    func start() async {
        guard let write = machine.start(startGate) else { return }
        await send(write)
    }

    func reviewObservation(_ draft: JobDraft) -> Bool { machine.reviewObservation(draft) }

    func confirmObservation() async {
        guard let write = machine.confirmObservation(key: JobPath.newKey()) else { return }
        await send(write)
    }

    func reviewCompletion(_ draft: JobDraft) -> Bool { machine.reviewCompletion(draft) }

    func confirmCompletion() async {
        guard let write = machine.confirmCompletion() else { return }
        await send(write)
    }

    func cancelReview() { machine.cancelReview() }

    func retry() async {
        guard let write = machine.retry() else { return }
        await send(write)
    }

    // MARK: Private

    private func send(_ write: JobDetailMachine.Write) async {
        let client = store.client
        let id = job.id
        do {
            switch write {
            case .start(let body):
                let updated = try await client.startJob(id: id, body: body)
                machine.succeeded(write, job: updated)
                store.update(updated)
            case .observe(let body, let key):
                let observation = try await client.createObservation(jobID: id, body: body, key: key)
                machine.succeeded(write, job: nil)
                if !observations.contains(where: { $0.id == observation.id }) { observations.append(observation) }
            case .complete(let body):
                let updated = try await client.completeJob(id: id, body: body)
                machine.succeeded(write, job: updated)
                store.update(updated)
            }
        } catch is CancellationError {
            machine.failed(write, JobProblem(message: "This was interrupted before CARVIS answered. Tap Try again to send it once more.",
                                             next: .retry))
        } catch {
            let problem = JobProblem.from(error as? V1.Failure ?? .transport, during: write.operation)
            machine.failed(write, problem)
            await follow(problem)
        }
    }

    private func read() async {
        let client = store.client
        do {
            let fresh = try await client.job(id: job.id)
            machine.reloaded(fresh)
            store.update(fresh)
            var items: [V1.Observation] = []
            var cursor: String?
            repeat {
                let page = try await client.observationsPage(jobID: fresh.id, cursor: cursor)
                items += page.items
                cursor = page.nextCursor
            } while cursor != nil && items.count < 1000
            observations = items
        } catch is CancellationError {
            return
        } catch {
            let problem = JobProblem.from(error as? V1.Failure ?? .transport, during: .read)
            if !machine.isSending, machine.problem == nil || problem.next == .leave { machine.show(problem) }
            if problem.next == .leave { markGone() }
            if problem.next == .signedOut { await store.handleSignedOut() }
        }
    }

    private func follow(_ problem: JobProblem) async {
        switch problem.next {
        case .reload:
            await read()
        case .leave:
            markGone()
        case .reconfirmVehicle:
            await garage.reload()   // a changed or archived vehicle is no longer the active one
        case .signedOut:
            await store.handleSignedOut()
        case .retry, .none:
            break
        }
    }

    private func markGone() {
        gone = true
        store.dropJob(id: job.id)
    }
}
