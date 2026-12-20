import Foundation

// The technician's job journey (roadmap 15, M4-9a; Figma 05, T01 and T05–T11); voice drafting (M4-9b) is in Dictation.swift. The rules the
// screens keep, as pure values (ios/Tests/JobTests.swift). Start needs the job's vehicle confirmed at its current
// version; an observation and a completion are stored only after the technician has read back the exact text and
// confirmed it; every failure is shown, and a write is sent again only when the technician taps "Try again".

// MARK: Draft input

/// Where a draft's text came from. Every source ends in the same read-back and confirmation, and the text is what is
/// stored, never audio or a transcript. Editing a dictated draft by hand makes it typed again.
nonisolated enum DraftSource: Equatable, Sendable {
    case typed
    /// Filled by on-device dictation (M4-9b, `Dictation.swift`).
    case dictated
}

/// Something that fills a draft's text: the keyboard, or on-device dictation (`DictationController`, M4-9b), which owns
/// its audio itself, so nothing in the job journey touches the audio session.
@MainActor
protocol DraftInput: AnyObject {
    var source: DraftSource { get }
    /// False shows the input as unavailable (for example, no on-device recognition); typing stays available.
    var isAvailable: Bool { get }
}

/// The keyboard: always available.
@MainActor
final class TypedDraftInput: DraftInput {
    let source: DraftSource = .typed
    var isAvailable: Bool { true }
}

/// The text of an observation or completion summary being drafted, and how it was entered.
nonisolated struct JobDraft: Equatable, Sendable {
    var text: String
    var source: DraftSource

    init(text: String = "", source: DraftSource = .typed) {
        self.text = text
        self.source = source
    }
}

// MARK: Problems

/// What a failed job request tells the technician, and what the screen does next. Copy is decided here from the
/// status and code, never from the server's `message`.
nonisolated struct JobProblem: Equatable, Sendable {
    enum Next: Equatable, Sendable {
        /// The job changed: it is read again and the technician reviews it before trying again.
        case reload
        /// The job is gone for this caller (404): back to the list, which is read again.
        case leave
        /// Confirm the job's vehicle again in Garage.
        case reconfirmVehicle
        /// "Try again" is offered; it sends the same request (the same key) once.
        case retry
        /// The session is over.
        case signedOut
        /// Read the message; nothing else to do.
        case none
    }

    enum Operation: Equatable, Sendable {
        case list, read, create, start, observe, complete
    }

    let message: String
    let next: Next

    var isRetryable: Bool { next == .retry }

    static func from(_ failure: V1.Failure, during operation: Operation) -> JobProblem {
        switch failure {
        case .notFound:
            switch operation {
            case .list:
                return JobProblem(message: "Jobs are only kept in a shop workspace. Switch to your shop to see its jobs.", next: .none)
            case .create:
                return JobProblem(message: "This vehicle is no longer in this shop's Garage. Choose another vehicle.", next: .none)
            default:
                return JobProblem(message: "This job is no longer available to you. It may have been reassigned.", next: .leave)
            }
        case .conflict(let code, _):
            switch code {
            case "job_version_conflict":
                return JobProblem(message: "This job changed on another device. It has been reloaded; review it and try again.",
                                  next: .reload)
            case "job_state_conflict":
                switch operation {
                case .start:
                    return JobProblem(message: "This job can no longer be started: it is already in progress, completed or cancelled. It has been reloaded.",
                                      next: .reload)
                case .observe:
                    return JobProblem(message: "Observations can be sent only while the job is in progress. It has been reloaded.",
                                      next: .reload)
                case .complete:
                    return JobProblem(message: "This job is no longer in progress, so it was not completed. It has been reloaded.",
                                      next: .reload)
                default:
                    return JobProblem(message: "This job's status changed. It has been reloaded.", next: .reload)
                }
            case "snapshot_mismatch":
                return JobProblem(message: "The confirmed vehicle is not this job's vehicle. Confirm the job's vehicle in Garage.",
                                  next: .reconfirmVehicle)
            case "snapshot_stale":
                return JobProblem(message: "This vehicle changed since you confirmed it. Confirm it again in Garage.",
                                  next: .reconfirmVehicle)
            case "vehicle_archived":
                return JobProblem(message: "This job's vehicle is archived. Restore and confirm it in Garage.",
                                  next: .reconfirmVehicle)
            default:
                return JobProblem(message: "This job changed. It has been reloaded; review it and try again.", next: .reload)
            }
        case .invalid(let code, _):
            if code == "idempotency_key_reused" {
                return JobProblem(message: "This could not be sent as it was. Review it and send it again.", next: .none)
            }
            if code == "assignee_invalid" {
                return JobProblem(message: "This job cannot be assigned to you in this shop.", next: .none)
            }
            switch operation {
            case .create:
                return JobProblem(message: "A job title is 1 to 120 characters and a repair-order number 1 to 40. Check them and try again.",
                                  next: .none)
            case .observe:
                return JobProblem(message: "An observation is 1 to 500 characters. Check it and send again.", next: .none)
            case .complete:
                return JobProblem(message: "A summary is at most 1,000 characters. Check it and confirm again.", next: .none)
            default:
                return JobProblem(message: "CARVIS could not accept this request. Reload the job and try again.", next: .none)
            }
        case .forbidden:
            switch operation {
            case .complete:
                return JobProblem(message: "Only the assigned technician or a manager can complete this job.", next: .none)
            default:
                return JobProblem(message: "Only the technician assigned to this job can do this.", next: .none)
            }
        case .unauthorized:
            return JobProblem(message: "Your session has ended. Sign in again.", next: .signedOut)
        case .rateLimited:
            return JobProblem(message: "Too many changes in a short time. Wait a moment, then try again.", next: .retry)
        case .transport:
            return JobProblem(message: "You appear to be offline. Nothing more is sent until you tap Try again.", next: .retry)
        case .unavailable(_, true):
            return JobProblem(message: "CARVIS is unavailable right now. Nothing more is sent until you tap Try again.", next: .retry)
        case .unsupportedClient:
            return JobProblem(message: "This version of CARVIS is no longer supported. Update the app.", next: .none)
        case .unavailable, .malformedResponse:
            return JobProblem(message: "CARVIS could not do this right now. Reload the job before trying again.", next: .reload)
        }
    }
}

// MARK: Start gate

/// Whether the technician can start a job now, and why not. Start sends the snapshot the technician confirmed in
/// Garage; it is never chosen here, and an old or other vehicle's confirmation is not offered.
nonisolated enum JobStartGate: Equatable, Sendable {
    case ready(snapshotID: String)
    /// Confirm (or confirm again) the job's vehicle in Garage first.
    case needsConfirmation(String)
    /// Starting is not possible for this job at all; no Garage step helps.
    case notStartable(String)

    /// - Parameters:
    ///   - userID: the signed-in user (`GET /v1/me`); only the assignee may start.
    ///   - active: the snapshot confirmed on this device for the workspace.
    ///   - vehicle: the Garage's current copy of the job's vehicle, nil when it is not in the (active) Garage.
    static func evaluate(job: V1.Job, userID: String?, active: ActiveVehicle?, vehicle: V1.Vehicle?) -> JobStartGate {
        guard job.status == .scheduled else { return .notStartable("Only a scheduled job can be started.") }
        guard let userID, job.assigneeUserID == userID else {
            return .notStartable("Only the technician assigned to this job can start it.")
        }
        guard let vehicle, vehicle.id == job.vehicleID, !vehicle.isArchived else {
            return .needsConfirmation("This job's vehicle is not in your Garage, or it is archived. Restore it and confirm it in Garage.")
        }
        guard let active else {
            return .needsConfirmation("Confirm \(vehicle.title) in Garage before you start. CARVIS keeps that vehicle for the whole job.")
        }
        guard active.vehicleID == job.vehicleID else {
            return .needsConfirmation("The vehicle you confirmed is not this job's vehicle. Confirm \(vehicle.title) in Garage.")
        }
        guard active.isCurrent(for: vehicle) else {
            return .needsConfirmation("\(vehicle.title) changed since you confirmed it. Confirm it again in Garage.")
        }
        return .ready(snapshotID: active.snapshotID)
    }
}

// MARK: Shop-system status

/// What the job screens say about a shop-system update. There is no integration in V1: a simulated shop says the
/// update is simulated, any other shop that none is connected. Never that anything was synchronized or written.
nonisolated enum JobSyncStatus: Equatable, Sendable {
    case simulated
    case none

    init(simulated: Bool) { self = simulated ? .simulated : .none }

    var title: String {
        switch self {
        case .simulated: "Shop system update: simulated"
        case .none: "No shop system connected"
        }
    }

    var detail: String {
        switch self {
        case .simulated: "Demonstration only. No external update is sent."
        case .none: "This job is kept in CARVIS only. No external update is sent."
        }
    }

    /// The label on a job screen ("Simulated" / "None").
    var label: String {
        switch self {
        case .simulated: "Simulated"
        case .none: "None"
        }
    }
}

// MARK: Activity

/// One line of a job's activity, built from the job's own times and its observations. The events table has no read
/// route yet (05-api-v1.md), so nothing else is shown and nothing is invented.
nonisolated struct JobActivity: Equatable, Identifiable, Sendable {
    enum Kind: Equatable, Sendable { case created, started, observation, completed }

    let id: String
    let kind: Kind
    let title: String
    let detail: String?
    let at: String

    static func timeline(job: V1.Job, observations: [V1.Observation]) -> [JobActivity] {
        var items = [JobActivity(id: "created", kind: .created, title: "Job created", detail: nil, at: job.createdAt)]
        if let started = job.startedAt {
            items.append(JobActivity(id: "started", kind: .started, title: "Job started", detail: "Vehicle confirmed", at: started))
        }
        for observation in observations {
            let text = observation.textAvailable ? observation.text : nil
            items.append(JobActivity(id: "observation-\(observation.id)", kind: .observation,
                                     title: text ?? "Observation (text no longer available)",
                                     detail: observation.isAcknowledged ? "Read by a manager" : "Sent to your manager for review",
                                     at: observation.createdAt))
        }
        if job.status == .completed, let completed = job.completedAt {
            items.append(JobActivity(id: "completed", kind: .completed, title: "Job completed",
                                     detail: job.completionSummary, at: completed))
        }
        // Timestamps are fixed-width UTC (`YYYY-MM-DDTHH:MM:SSZ`), so text order is time order; ties keep insertion.
        return items.enumerated().sorted { ($0.element.at, $0.offset) < ($1.element.at, $1.offset) }.map(\.element)
    }
}

// MARK: New job

/// The new-job form: one create in flight; a retry of the same draft reuses its key, so the server replays instead of
/// making a second job; a changed draft gets a new key.
nonisolated struct JobCreateMachine: Equatable, Sendable {
    struct Pending: Equatable, Sendable {
        let body: JobCreateBody
        let key: String
    }

    enum Phase: Equatable, Sendable {
        case editing
        case sending(Pending)
        case failed(Pending, JobProblem)
        case created(V1.Job)
    }

    private(set) var phase: Phase = .editing
    private var lastAttempt: Pending?

    var isSending: Bool { if case .sending = phase { true } else { false } }

    var problem: JobProblem? { if case .failed(_, let problem) = phase { problem } else { nil } }

    /// Nil while one is in flight, after the job was created, or when the draft would be refused.
    mutating func submit(_ body: JobCreateBody?, newKey: () -> String = JobPath.newKey) -> Pending? {
        guard let body else { return nil }
        switch phase {
        case .sending, .created: return nil
        case .editing, .failed: break
        }
        let key = lastAttempt?.body == body ? lastAttempt!.key : newKey()
        guard JobPath.isValidKey(key) else { return nil }
        let pending = Pending(body: body, key: key)
        lastAttempt = pending
        phase = .sending(pending)
        return pending
    }

    /// True only when the reply is for the attempt in flight; a late reply (the screen was left, or opened again and
    /// reset) is ignored, and nothing may navigate on it.
    @discardableResult
    mutating func receive(_ job: V1.Job, for pending: Pending) -> Bool {
        guard phase == .sending(pending) else { return false }
        phase = .created(job)
        return true
    }

    mutating func fail(_ problem: JobProblem, for pending: Pending) {
        guard phase == .sending(pending) else { return }
        // A refused key must not be sent again with this draft.
        if !problem.isRetryable { lastAttempt = nil }
        phase = .failed(pending, problem)
    }
}

// MARK: Navigation

/// Navigation inside the Workspace tab's stack.
nonisolated enum JobRoute: Hashable, Sendable {
    case all
    case new
    case job(V1.Job)
}

nonisolated enum JobNavigation {
    /// The path after a create: the new-job screen is replaced by the job, but only when the reply was accepted by the
    /// current attempt and the new-job screen is still on top. Otherwise nil: the path is left as the technician made it.
    static func afterCreate(_ path: [JobRoute], created job: V1.Job, accepted: Bool) -> [JobRoute]? {
        guard accepted, path.last == .new else { return nil }
        return path.dropLast() + [.job(job)]
    }
}

// MARK: Who is looking

/// The signed-in member as the jobs screens see them. The list route returns a technician's own jobs but every job of
/// the shop to a manager (`owner`, `admin`), so assignment text comes from each job, never from the screen.
nonisolated struct JobViewer: Equatable, Sendable {
    let userID: String?
    let isManager: Bool

    init(userID: String?, membershipRole: String?) {
        self.userID = userID
        isManager = membershipRole == "owner" || membershipRole == "admin"
    }

    func isAssignee(_ job: V1.Job) -> Bool { userID != nil && job.assigneeUserID == userID }

    func assignment(_ job: V1.Job) -> String {
        if isAssignee(job) { return "Assigned to you" }
        return job.assigneeUserID == nil ? "Not assigned" : "Assigned to another technician"
    }

    /// A manager's job is created unassigned, so it could not be started here: only technicians create jobs in the app
    /// until the manager view exists.
    var canCreate: Bool { !isManager }

    var sectionTitle: String { isManager ? "Shop jobs" : "Your work today" }
    var listSubtitle: String { isManager ? "Every job in this shop, whoever it is assigned to" : "Jobs assigned to you in this shop" }
    var emptyText: String { isManager ? "This shop has no open jobs." : "Start a job for the vehicle in your bay." }

    /// Shown instead of "Start a job" to a manager.
    var createUnavailable: String? {
        isManager ? "Creating and assigning jobs is part of the manager view, which comes in a later update." : nil
    }
}

// MARK: Job detail

/// One job's screen: start, an observation, and completion, one write at a time.
///
/// Observation and completion go draft → review (the exact text that will be stored is read back; nothing is sent) →
/// confirm → sending → done or failed. Only `confirm…` from the review returns a write, and the write carries the
/// reviewed text, never the draft as it is now. A failure is shown; `retry()` resends the same write once, only for a
/// retryable failure. A reply for another write than the one in flight is ignored.
nonisolated struct JobDetailMachine: Equatable, Sendable {
    enum Write: Equatable, Sendable {
        case start(JobStartBody)
        case observe(ObservationBody, key: String)
        case complete(JobCompleteBody)

        var operation: JobProblem.Operation {
            switch self {
            case .start: .start
            case .observe: .observe
            case .complete: .complete
            }
        }
    }

    enum Phase: Equatable, Sendable {
        case idle
        /// The observation exactly as it will be stored, waiting for "Send to manager".
        case reviewingObservation(text: String, source: DraftSource)
        /// The completion as it will be stored: the summary text, or none.
        case reviewingCompletion(summary: String?, source: DraftSource)
        case sending(Write)
        case failed(Write, JobProblem)
    }

    /// What the last successful write was, for its confirmation message ("Observation sent").
    enum Done: Equatable, Sendable { case started, observationSent, completed }

    private(set) var job: V1.Job
    private(set) var phase: Phase = .idle
    private(set) var done: Done?
    /// A problem outside a write (a failed read), shown until the next action.
    private(set) var notice: JobProblem?
    /// The observation write whose outcome is not settled (a retryable failure): confirming the same text again reuses
    /// its `Idempotency-Key`, so the server stores it at most once. Cleared by a success or a refusal.
    private var unsettledObservation: Write?

    init(job: V1.Job) { self.job = job }

    var isSending: Bool { if case .sending = phase { true } else { false } }

    var problem: JobProblem? {
        if case .failed(_, let problem) = phase { return problem }
        return notice
    }

    var canRetry: Bool { if case .failed(_, let problem) = phase { problem.isRetryable } else { false } }

    /// The read-back waiting for the technician's confirmation, exactly as it would be stored; nil otherwise (sending
    /// included). Only this read-back's own voice confirmation window may confirm it (`Dictation.swift`).
    var readBack: DictationReadBack? {
        switch phase {
        case .reviewingObservation(let text, _): DictationReadBack(kind: .observation, text: text)
        case .reviewingCompletion(let summary, _): DictationReadBack(kind: .completion, text: summary)
        case .idle, .sending, .failed: nil
        }
    }

    var canObserve: Bool { job.status == .inProgress }
    var canComplete: Bool { job.status == .inProgress }

    // Start

    /// The start write, only when the gate is ready and nothing is in flight. Sends the version on screen.
    mutating func start(_ gate: JobStartGate) -> Write? {
        guard case .ready(let snapshotID) = gate, !isSending, job.status == .scheduled else { return nil }
        let write = Write.start(JobStartBody(version: job.version, vehicleSnapshotID: snapshotID))
        begin(write)
        return write
    }

    // Observation

    /// Shows the read-back. False (and nothing changes) when the text would be refused or a write is in flight.
    mutating func reviewObservation(_ draft: JobDraft) -> Bool {
        guard !isSending, canObserve, let text = JobText.stored(draft.text, limit: JobText.observationLimit) else { return false }
        notice = nil
        done = nil
        phase = .reviewingObservation(text: text, source: draft.source)
        return true
    }

    /// The technician confirmed the text read back: the one write that stores it. `key` is used for a new draft; the
    /// same text confirmed again after a retryable failure keeps the earlier key (an edited text gets the new one).
    mutating func confirmObservation(key: String) -> Write? {
        guard case .reviewingObservation(let text, _) = phase else { return nil }
        let body = ObservationBody(text: text)
        let write: Write
        if case .observe(let sent, let earlier) = unsettledObservation, sent == body {
            write = .observe(body, key: earlier)
        } else {
            guard JobPath.isValidKey(key) else { return nil }
            write = .observe(body, key: key)
        }
        begin(write)
        return write
    }

    // Completion

    /// Shows the completion read-back. A blank summary is none; a too-long one is refused.
    mutating func reviewCompletion(_ draft: JobDraft) -> Bool {
        guard !isSending, canComplete else { return false }
        let trimmed = draft.text.trimmingCharacters(in: .whitespacesAndNewlines)
        let summary: String?
        if trimmed.isEmpty {
            summary = nil
        } else {
            guard let text = JobText.stored(trimmed, limit: JobText.summaryLimit) else { return false }
            summary = text
        }
        notice = nil
        done = nil
        phase = .reviewingCompletion(summary: summary, source: draft.source)
        return true
    }

    /// The explicit confirmation: the only way a completion body is built.
    mutating func confirmCompletion() -> Write? {
        guard case .reviewingCompletion(let summary, _) = phase else { return nil }
        let write = Write.complete(JobCompleteBody(version: job.version, summary: summary))
        begin(write)
        return write
    }

    /// "Edit" or "Keep job open": back to the draft; nothing was sent.
    mutating func cancelReview() {
        switch phase {
        case .reviewingObservation, .reviewingCompletion, .failed: phase = .idle
        case .idle, .sending: break
        }
    }

    // Replies

    mutating func succeeded(_ write: Write, job updated: V1.Job?) {
        guard phase == .sending(write) else { return }
        if case .observe = write { unsettledObservation = nil }
        if let updated, updated.id == job.id { job = updated }
        switch write {
        case .start: done = .started
        case .observe: done = .observationSent
        case .complete: done = .completed
        }
        phase = .idle
    }

    mutating func failed(_ write: Write, _ problem: JobProblem) {
        guard phase == .sending(write) else { return }
        // A retryable failure may have been stored: keep its key. A refusal was not: the next confirmation is new.
        if case .observe = write { unsettledObservation = problem.isRetryable ? write : nil }
        phase = .failed(write, problem)
    }

    /// The manual "Try again": the same write, once, after a retryable failure.
    mutating func retry() -> Write? {
        guard case .failed(let write, let problem) = phase, problem.isRetryable else { return nil }
        begin(write)
        return write
    }

    /// The job as read again. A write in flight keeps its own version; a review is dropped when the job is no
    /// longer in progress (its read-back would describe something that cannot be stored).
    mutating func reloaded(_ fresh: V1.Job) {
        guard fresh.id == job.id else { return }
        job = fresh
        switch phase {
        case .reviewingObservation, .reviewingCompletion:
            if fresh.status != .inProgress { phase = .idle }
        default:
            break
        }
    }

    mutating func show(_ problem: JobProblem?) { notice = problem }

    private mutating func begin(_ write: Write) {
        notice = nil
        done = nil
        phase = .sending(write)
    }
}
