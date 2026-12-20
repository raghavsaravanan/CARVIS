import Foundation

// The manager's mobile journey (roadmap 15, M4-10; Figma 06, M01–M11) and the onboarding demonstration, as pure values
// (ios/Tests/ManagerTests.swift). The server's role decides what is shown: a manager is an `owner` or `admin` of the
// shop, a technician a `member`. Nothing here grants anything; the server checks every request again. Every failure is
// shown, and a write is sent again only when the manager taps "Try again", and only where repeating it is safe.

// MARK: Kind of shop

/// What kind of workspace this is, from the server's markers. A simulated shop is labelled wherever it appears.
nonisolated enum ShopKind: Equatable, Sendable {
    case personal
    /// A real shop.
    case real
    /// A user's own simulated shop for rehearsing onboarding: invitations work, and admit only to it.
    case demonstration
    /// A fixture shop made by the loader: simulated, with fixed members (no invitations).
    case fixture

    init(_ workspace: V1.Workspace?) {
        guard let workspace, workspace.kind == .shop else { self = .personal; return }
        if workspace.demonstration { self = .demonstration } else if workspace.simulated == true { self = .fixture } else { self = .real }
    }

    var isSimulated: Bool { self == .demonstration || self == .fixture }

    /// The label shown next to the shop's name; nil for a real shop.
    var label: String? {
        switch self {
        case .demonstration: "Simulated shop · Demonstration"
        case .fixture: "Simulated shop · Fixed members"
        case .personal, .real: nil
        }
    }

    /// Whether this shop can have invitations at all (the server refuses the others).
    var invitationsAvailable: Bool { self == .real || self == .demonstration }

    /// Why invitations are not offered, for the visible unavailable state.
    var invitationsUnavailableReason: String? {
        switch self {
        case .fixture: "Fixed members · No invitations"
        case .personal: "Invitations belong to a shop. Your personal workspace has only you."
        case .real, .demonstration: nil
        }
    }

    /// What an invitation of this shop admits to, said on the invitation screens.
    func invitationScope(shopName: String) -> String {
        switch self {
        case .demonstration:
            "\(shopName) only · A simulated shop; never gives access to a real shop"
        default:
            "\(shopName) only · Assigned jobs and shop vehicles"
        }
    }
}

// MARK: Access

/// What the signed-in member may see and do in this shop, from the server's role alone. Every control a role cannot use
/// is hidden; the server still checks each request.
nonisolated struct ManagerAccess: Equatable, Sendable {
    let userID: String?
    let role: String?
    let kind: ShopKind

    init(userID: String?, role: String?, kind: ShopKind) {
        self.userID = userID
        self.role = role
        self.kind = kind
    }

    var isManager: Bool { kind != .personal && (role == "owner" || role == "admin") }
    var isOwner: Bool { kind != .personal && role == "owner" }

    /// Create, assign, reassign and cancel jobs; acknowledge observations; see every job.
    var canManageJobs: Bool { isManager }
    var canAcknowledge: Bool { isManager }
    /// The member list is for owners (`GET /v1/workspaces/{id}/members`); an admin sees why it is not shown.
    var canListMembers: Bool { isOwner }
    var canSeeInvitations: Bool { isManager && kind.invitationsAvailable }
    var canInvite: Bool { isManager && kind.invitationsAvailable }
    var canSeeIntegrations: Bool { kind != .personal }

    /// The role switch (M11): only a manager has two views.
    var canSwitchView: Bool { isManager }

    /// The people a job can be given to. An owner chooses among the active members it can list; an admin, who cannot
    /// list members, can choose only itself or nobody, and is told why.
    func assigneeChoices(members: [V1.Member]?) -> [AssigneeChoice] {
        var choices: [AssigneeChoice] = [.nobody]
        if let members, canListMembers {
            let others = members.filter { $0.userID != userID }.map { AssigneeChoice.member(id: $0.userID, name: $0.name) }
            if let userID { choices.append(.member(id: userID, name: "You")) }
            choices += others
        } else if let userID, isManager {
            choices.append(.member(id: userID, name: "You"))
        }
        return choices
    }

    var assigneeLimitNote: String? {
        guard isManager, !canListMembers else { return nil }
        return "Only an owner can see the team list, so you can assign a job to yourself or leave it unassigned."
    }
}

nonisolated enum AssigneeChoice: Equatable, Hashable, Identifiable, Sendable {
    case nobody
    case member(id: String, name: String)

    var id: String {
        switch self {
        case .nobody: "nobody"
        case .member(let id, _): id
        }
    }

    var userID: String? {
        switch self {
        case .nobody: nil
        case .member(let id, _): id
        }
    }

    var title: String {
        switch self {
        case .nobody: "Unassigned"
        case .member(_, let name): name
        }
    }
}

/// Who a job is assigned to, in words. Names come from the member list when the caller may read it; otherwise the
/// text never names or guesses anyone.
nonisolated enum AssigneeText {
    static func text(_ assignee: String?, me: String?, members: [V1.Member]?) -> String {
        guard let assignee else { return "Unassigned" }
        if assignee == me { return "You" }
        if let member = members?.first(where: { $0.userID == assignee }) { return member.name }
        return "A technician"
    }
}

// MARK: Role switch (M11)

/// Uses the shell's types, so it keeps the app's default (main-actor) isolation.
enum RoleSwitchCopy {
    static let title = "Switch view"
    static let manageTitle = "Manage shop"
    static let manageDetail = "Jobs, team, integrations and observations."
    static let myWorkTitle = "My work"
    static let myWorkDetail = "Voice, Garage and the jobs assigned to you."
    static let footer = "Your workspace, role and sign-in stay the same. Switching changes only what this iPhone shows."

    /// The views a member can choose from: only a manager of a shop has two; anyone else has none to choose.
    static func choices(for role: ShellRole, access: ManagerAccess) -> [ShellView] {
        role == .manager && access.canSwitchView ? [.manageShop, .myWork] : []
    }
}

/// The manager's own jobs, for "My work": only the jobs assigned to them, open first.
nonisolated enum MyWork {
    static func jobs(_ jobs: [V1.Job], me: String?) -> [V1.Job] {
        guard let me else { return [] }
        let mine = jobs.filter { $0.assigneeUserID == me }
        return mine.filter { $0.status == .inProgress } + mine.filter { $0.status == .scheduled }
            + mine.filter { $0.status != .inProgress && $0.status != .scheduled }
    }
}

// MARK: Overview (M03)

nonisolated struct ManagerOverview: Equatable, Sendable {
    struct Attention: Equatable, Identifiable, Sendable {
        let job: V1.Job
        let observation: V1.Observation
        var id: String { observation.id }
    }

    let inProgress: Int
    let scheduled: Int
    let completed: Int
    /// Observations not yet acknowledged, oldest first.
    let attention: [Attention]

    init(jobs: [V1.Job], observations: [String: [V1.Observation]]) {
        inProgress = jobs.filter { $0.status == .inProgress }.count
        scheduled = jobs.filter { $0.status == .scheduled }.count
        completed = jobs.filter { $0.status == .completed }.count
        var items: [Attention] = []
        for job in jobs {
            for observation in observations[job.id] ?? [] where !observation.isAcknowledged {
                items.append(Attention(job: job, observation: observation))
            }
        }
        attention = items.sorted { ($0.observation.createdAt, $0.observation.id) < ($1.observation.createdAt, $1.observation.id) }
    }

    var needsReview: Int { attention.count }

    /// Jobs whose observations the overview reads: open ones, at most `limit`, so a big shop does not cost a request
    /// per job. The rest are reviewed from each job's screen.
    static func jobsToScan(_ jobs: [V1.Job], limit: Int = 20) -> [V1.Job] {
        Array(jobs.filter { $0.status == .inProgress || $0.status == .scheduled }.prefix(limit))
    }
}

/// The manager's job list (M04), grouped as the design shows it.
nonisolated struct ManagerJobGroups: Equatable, Sendable {
    let inProgress: [V1.Job]
    let upcoming: [V1.Job]
    let completed: [V1.Job]
    let cancelled: [V1.Job]

    init(_ jobs: [V1.Job]) {
        inProgress = jobs.filter { $0.status == .inProgress }
        upcoming = jobs.filter { $0.status == .scheduled }
        completed = jobs.filter { $0.status == .completed }
        cancelled = jobs.filter { $0.status != .inProgress && $0.status != .scheduled && $0.status != .completed }
    }
}

// MARK: Observation review (M06, M07)

nonisolated enum ObservationCopy {
    static func text(_ observation: V1.Observation) -> String {
        observation.textAvailable ? (observation.text ?? "Text no longer available") : "Text no longer available"
    }

    static func status(_ observation: V1.Observation) -> String {
        observation.isAcknowledged ? "Acknowledged" : "Needs review"
    }

    static let reviewNote = "Review it with the technician in the shop. Acknowledging records that you read it; it does not approve any additional work."
    static let authorization = "Work authorization: unchanged. Acknowledging approves no additional work."
    static let noMessaging = "Messaging a technician is not part of CARVIS. Talk to them in the shop."
}

// MARK: Invitations

/// An invitation's state as the server reports it.
nonisolated enum InvitationState: Equatable, Sendable {
    case pending, accepted, revoked, expired, other

    init(_ raw: String) {
        switch raw {
        case "pending": self = .pending
        case "accepted": self = .accepted
        case "revoked": self = .revoked
        case "expired": self = .expired
        default: self = .other
        }
    }

    var title: String {
        switch self {
        case .pending: "Pending"
        case .accepted: "Accepted"
        case .revoked: "Revoked"
        case .expired: "Expired"
        case .other: "Status not shown"
        }
    }

    /// Only a pending invitation is worth revoking.
    var canRevoke: Bool { self == .pending }
}

/// An invitation code or link entered or opened on this device. Only `carvis://invite/<token>` (a custom scheme; universal
/// links need the paid Apple account) or the bare token are accepted; anything else is refused before a request is made.
nonisolated enum InviteToken {
    static let scheme = "carvis"
    static let host = "invite"

    static func isValid(_ token: String) -> Bool {
        token.utf8.count == 43 && token.utf8.allSatisfy { byte in
            (48...57).contains(byte) || (65...90).contains(byte) || (97...122).contains(byte) || byte == 45 || byte == 95
        }
    }

    /// A bare token, or a `carvis://invite/<token>` link, typed or pasted (spaces around it are ignored).
    static func parse(_ text: String) -> String? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if isValid(trimmed) { return trimmed }
        guard let url = URL(string: trimmed) else { return nil }
        return fromURL(url)
    }

    /// The token of an opened `carvis://invite/<token>` link; nil for any other URL (the sign-in callback, for one).
    static func fromURL(_ url: URL) -> String? {
        guard url.scheme?.lowercased() == scheme, url.host?.lowercased() == host,
              url.query == nil, url.fragment == nil else { return nil }
        let parts = url.path.split(separator: "/", omittingEmptySubsequences: true)
        guard parts.count == 1, let token = parts.first.map(String.init), isValid(token) else { return nil }
        return token
    }
}

/// A job link opened on this device (`carvis://job/<id>`, made by the manager web dashboard, M4-13). It carries only
/// the server's opaque job ID, never a token or any personal data. It is shown only after sign-in, and only for a job the
/// signed-in user may read (`GET /v1/jobs/{id}`; anything else is the same 404).
nonisolated enum JobLink {
    static let scheme = "carvis"
    static let host = "job"

    /// The job ID of an opened `carvis://job/<id>` link; nil for any other URL (an invitation, the sign-in callback).
    static func fromURL(_ url: URL) -> String? {
        guard url.scheme?.lowercased() == scheme, url.host?.lowercased() == host, url.query == nil, url.fragment == nil,
              url.user == nil, url.password == nil, url.port == nil else { return nil }
        let parts = url.path.split(separator: "/", omittingEmptySubsequences: false)
        guard parts.count == 2, parts[0].isEmpty, JobPath.isSafeID(String(parts[1])) else { return nil }
        return String(parts[1])
    }

    /// Where the job opens, once it was read: in the selected workspace, after switching to its shop, or nowhere. The
    /// server's membership list decides; a link joins or grants nothing.
    enum Destination: Equatable, Sendable {
        case here
        case switchTo(workspaceID: String, name: String)
        case notAvailable
    }

    static func destination(jobWorkspaceID: String, selected: String?, workspaces: [V1.Workspace]) -> Destination {
        if jobWorkspaceID == selected { return .here }
        guard let shop = workspaces.first(where: { $0.id == jobWorkspaceID }) else { return .notAvailable }
        return .switchTo(workspaceID: shop.id, name: shop.name)
    }

    static func problem(_ failure: V1.Failure) -> String {
        switch failure {
        case .notFound, .forbidden: "This job is not available to your account. Ask the shop's manager."
        case .unauthorized: "Your session has ended. Sign in again."
        case .transport: "You appear to be offline. Close this and open the link again."
        default: "CARVIS could not open this job right now. Close this and open the link again."
        }
    }
}

// MARK: Integrations (M02, M10)

/// The fixed integrations list in words. Nothing claims a connection or a sync that does not exist.
nonisolated enum IntegrationCopy {
    static func name(_ integration: V1.Integration) -> String {
        switch integration.id {
        case "nhtsa_vpic": "NHTSA VIN decode"
        case "shop_system": "Tekmetric"
        case "motor": "MOTOR"
        case "carvis_brain": "CARVIS Brain"
        default: "Integration"
        }
    }

    static func category(_ integration: V1.Integration) -> String {
        switch integration.id {
        case "nhtsa_vpic": "Vehicle identity"
        case "shop_system": "Shop management"
        case "motor": "Repair information"
        case "carvis_brain": "Reviewed repair evidence"
        default: "Other"
        }
    }

    static func status(_ integration: V1.Integration) -> String {
        switch (integration.status, integration.simulated) {
        case ("available", _): "Available · Public VIN data, no account needed"
        case ("not_connected", true): "Not connected · Jobs here are simulated; nothing is sent"
        case ("not_connected", false): "Not connected · Jobs are kept in CARVIS only"
        case ("licence_required", _): "Unavailable · License required"
        case ("synthetic", _): "Simulated evidence only · Not for repair"
        case ("unavailable", _): "Unavailable"
        default: "Status not shown"
        }
    }

    static func tone(_ integration: V1.Integration) -> CarvisStatusToneName {
        switch integration.status {
        case "available": .positive
        case "synthetic": .warning
        default: .neutral
        }
    }

    static let footer = "Nothing is synced in this version."
}

/// A tone name the pure layer can choose without SwiftUI; the views map it to `CarvisStatusTone`.
nonisolated enum CarvisStatusToneName: Equatable, Sendable { case positive, neutral, warning, negative }

// MARK: Problems

/// What a failed manager request tells the manager, and what the screen does next. Copy is decided here from the status
/// and code, never from the server's `message`.
nonisolated struct ManagerProblem: Equatable, Sendable {
    enum Next: Equatable, Sendable {
        /// Read again (the job, the list), then the manager decides.
        case reload
        /// The thing is gone for this caller: back, and the list is read again.
        case leave
        /// "Try again" is offered; it sends the same request once (the same key, where there is one).
        case retry
        case signedOut
        case none
    }

    enum Operation: Equatable, Sendable {
        case listJobs, readJob, createJob, assign, cancel, acknowledge, history
        case members, invitations, invite, revoke, accept, createShop, integrations
    }

    let message: String
    let next: Next

    var isRetryable: Bool { next == .retry }

    static func from(_ failure: V1.Failure, during operation: Operation) -> ManagerProblem {
        switch failure {
        case .notFound:
            switch operation {
            case .listJobs, .members, .invitations, .invite, .integrations:
                return ManagerProblem(message: "This shop is no longer available to you. Switch workspace from Profile.", next: .none)
            case .createJob:
                return ManagerProblem(message: "This vehicle or assignee is no longer in this shop. Choose again.", next: .none)
            case .acknowledge:
                return ManagerProblem(message: "This observation is no longer available to you.", next: .leave)
            case .revoke:
                return ManagerProblem(message: "This invitation is no longer available to you. The list has been reloaded.", next: .reload)
            case .accept:
                return ManagerProblem(message: "This invitation code is not valid. Check it, or ask the shop for a new invitation.", next: .none)
            case .history:
                return ManagerProblem(message: "This vehicle is no longer in this shop's Garage.", next: .none)
            case .createShop:
                return ManagerProblem(message: "CARVIS could not create a shop for this account. Sign in again, then try again.", next: .none)
            case .readJob, .assign, .cancel:
                return ManagerProblem(message: "This job is no longer available to you.", next: .leave)
            }
        case .forbidden:
            switch operation {
            case .members:
                return ManagerProblem(message: "Only an owner of this shop can see its team list.", next: .none)
            case .invite, .invitations, .revoke:
                return ManagerProblem(message: "Invitations here are not available to you: you no longer manage this shop, or its members are fixed.",
                                      next: .none)
            default:
                return ManagerProblem(message: "Your role in this shop does not allow this. Your role may have changed; reload the shop.",
                                      next: .none)
            }
        case .conflict(let code, let details):
            switch code {
            case "job_version_conflict":
                return ManagerProblem(message: "This job changed on another device. It has been reloaded; review it and try again.", next: .reload)
            case "job_state_conflict":
                return ManagerProblem(message: "This job's status no longer allows this. It has been reloaded.", next: .reload)
            case "vehicle_archived":
                return ManagerProblem(message: "This vehicle is archived. Restore it in Garage, or choose another vehicle.", next: .none)
            case "demonstration_limit":
                return ManagerProblem(message: "You already have three simulated shops. Open one of them from Switch workspace.", next: .none)
            case "already_member":
                return ManagerProblem(message: "You are already a member of this shop. Open it from Switch workspace.", next: .none)
            case "invitation_unavailable":
                switch details["reason"] {
                case "expired": return ManagerProblem(message: "This invitation has expired. Ask the shop for a new one.", next: .none)
                case "revoked": return ManagerProblem(message: "This invitation was revoked. Ask the shop for a new one.", next: .none)
                case "used":
                    return operation == .revoke
                        ? ManagerProblem(message: "This invitation was already accepted, so it cannot be revoked. The list has been reloaded.", next: .reload)
                        : ManagerProblem(message: "This invitation has already been used. Ask the shop for a new one.", next: .none)
                case "shop_unavailable":
                    return ManagerProblem(message: "This shop cannot take new members right now. Ask the shop's owner.", next: .none)
                default:
                    return ManagerProblem(message: "This invitation can no longer be used. Ask the shop for a new one.", next: .none)
                }
            default:
                return ManagerProblem(message: "This changed meanwhile. It has been reloaded; review it and try again.", next: .reload)
            }
        case .invalid(let code, _):
            switch code {
            case "assignee_invalid":
                return ManagerProblem(message: "That person is not an active member of this shop. Choose someone else.", next: .reload)
            case "idempotency_key_reused":
                return ManagerProblem(message: "This could not be sent as it was. Review it and send it again.", next: .none)
            default:
                switch operation {
                case .createJob:
                    return ManagerProblem(message: "A job title is 1 to 120 characters and a repair-order number 1 to 40. Check them and try again.",
                                          next: .none)
                case .createShop:
                    return ManagerProblem(message: "A shop name is 1 to 100 characters. Check it and try again.", next: .none)
                case .accept:
                    return ManagerProblem(message: "This is not an invitation code. Paste the whole code or link you were sent.", next: .none)
                default:
                    return ManagerProblem(message: "CARVIS could not accept this request. Reload and try again.", next: .none)
                }
            }
        case .unauthorized:
            return ManagerProblem(message: "Your session has ended. Sign in again.", next: .signedOut)
        case .rateLimited:
            return operation == .invite ? invitationUncertain : ManagerProblem(
                message: "Too many changes in a short time. Wait a moment, then try again.", next: .retry)
        case .transport:
            return operation == .invite ? invitationUncertain : ManagerProblem(
                message: "You're offline. Connect and try again.", next: .retry)
        case .unavailable(_, true):
            return operation == .invite ? invitationUncertain : ManagerProblem(
                message: "CARVIS can't be reached right now. Try again in a moment.", next: .retry)
        case .unsupportedClient:
            return ManagerProblem(message: "This version of CARVIS is no longer supported. Update the app.", next: .none)
        case .unavailable, .malformedResponse:
            return ManagerProblem(message: "CARVIS could not do this right now. Reload before trying again.", next: .reload)
        }
    }

    /// An invitation request takes no key, so a failure without an answer is never resent: an invitation may have been
    /// made, and its code cannot be shown again. The list is read, and an unused one can be revoked.
    static let invitationUncertain = ManagerProblem(
        message: "CARVIS did not answer, so no code can be shown. An invitation may have been made: check the list, revoke any you do not need, then invite again.",
        next: .reload)
}

// MARK: One write at a time

/// The manager's writes on one screen: one in flight at a time; a second tap while one is sending does nothing. The reply
/// for anything but the write in flight is ignored.
nonisolated struct WriteGate: Equatable, Sendable {
    private(set) var inFlight: String?
    private(set) var problem: ManagerProblem?
    /// The last failed write, kept for a manual "Try again" when that is safe.
    private(set) var failed: String?

    var isSending: Bool { inFlight != nil }

    /// True when `write` may be sent now; it is then in flight.
    mutating func begin(_ write: String) -> Bool {
        guard inFlight == nil else { return false }
        inFlight = write
        problem = nil
        failed = nil
        return true
    }

    mutating func succeed(_ write: String) {
        guard inFlight == write else { return }
        inFlight = nil
    }

    mutating func fail(_ write: String, _ problem: ManagerProblem) {
        guard inFlight == write else { return }
        inFlight = nil
        self.problem = problem
        failed = problem.isRetryable ? write : nil
    }

    /// The manual retry: only the same write, only after a retryable failure.
    func canRetry(_ write: String) -> Bool { inFlight == nil && failed == write }

    mutating func show(_ problem: ManagerProblem?) {
        self.problem = problem
        failed = nil
    }
}

/// A create with an `Idempotency-Key` (a shop, a manager's job): one in flight; a retry of the same draft after a
/// retryable failure reuses the key, so the server replays instead of making a second one; a changed draft or a refused
/// one gets a new key. A reply for an attempt that is no longer current is ignored.
nonisolated struct KeyedCreate<Body: Equatable & Sendable, Result: Equatable & Sendable>: Equatable, Sendable {
    struct Pending: Equatable, Sendable {
        let body: Body
        let key: String
    }

    enum Phase: Equatable, Sendable {
        case editing
        case sending(Pending)
        case failed(Pending, ManagerProblem)
        case created(Result)
    }

    private(set) var phase: Phase = .editing
    private var lastAttempt: Pending?

    var isSending: Bool { if case .sending = phase { true } else { false } }
    var problem: ManagerProblem? { if case .failed(_, let problem) = phase { problem } else { nil } }
    var created: Result? { if case .created(let result) = phase { result } else { nil } }

    mutating func submit(_ body: Body?, newKey: () -> String = JobPath.newKey) -> Pending? {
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

    @discardableResult
    mutating func receive(_ result: Result, for pending: Pending) -> Bool {
        guard phase == .sending(pending) else { return false }
        phase = .created(result)
        return true
    }

    mutating func fail(_ problem: ManagerProblem, for pending: Pending) {
        guard phase == .sending(pending) else { return }
        if !problem.isRetryable { lastAttempt = nil }
        phase = .failed(pending, problem)
    }

    /// Back to the form (after a success, to make another).
    mutating func reset() {
        phase = .editing
        lastAttempt = nil
    }
}

/// Creating an invitation: no key, so it is sent at most once per tap, never resent by itself. The token is held only
/// until the screen is closed (`clear()`), because the server never shows it again.
nonisolated struct InviteMachine: Equatable, Sendable {
    enum Phase: Equatable, Sendable {
        case idle
        case sending(attempt: Int)
        case created(V1.CreatedInvitation)
        case failed(ManagerProblem)
    }

    private(set) var phase: Phase = .idle
    private var attempts = 0

    var isSending: Bool { if case .sending = phase { true } else { false } }
    var created: V1.CreatedInvitation? { if case .created(let c) = phase { c } else { nil } }
    var problem: ManagerProblem? { if case .failed(let p) = phase { p } else { nil } }

    /// The attempt number to send, or nil while one is in flight.
    mutating func begin() -> Int? {
        if isSending { return nil }
        attempts += 1
        phase = .sending(attempt: attempts)
        return attempts
    }

    @discardableResult
    mutating func receive(_ created: V1.CreatedInvitation, attempt: Int) -> Bool {
        guard phase == .sending(attempt: attempt) else { return false }
        phase = .created(created)
        return true
    }

    mutating func fail(_ problem: ManagerProblem, attempt: Int) {
        guard phase == .sending(attempt: attempt) else { return }
        phase = .failed(problem)
    }

    /// Forget the token (the sheet closed). An in-flight reply after this is ignored.
    mutating func clear() {
        attempts += 1
        phase = .idle
    }
}

/// The message to share with the person invited: the link, the code, and what it admits to. Never a claim that it was
/// sent: the manager shares it.
nonisolated enum InviteShare {
    static func message(shopName: String, created: V1.CreatedInvitation, kind: ShopKind) -> String {
        let simulated = kind == .demonstration ? " (a simulated CARVIS shop for a demonstration)" : ""
        return "You are invited to join \(shopName)\(simulated) on CARVIS as a technician. Open this link on your iPhone after you sign in: \(created.link)\nOr enter this code in CARVIS: \(created.token)\nIt expires in 7 days and works once."
    }
}

// MARK: Filters

/// Which filter pills show (M2): a filter with nothing in it hides, except the one selected and the catch-all. Before
/// the counts are known (nil), every filter shows.
nonisolated enum FilterVisibility {
    static func shown<F: Hashable>(_ all: [F], count: (F) -> Int?, selected: F, always: F) -> [F] {
        all.filter { option in
            guard let count = count(option) else { return true }
            return count > 0 || option == selected || option == always
        }
    }
}

// MARK: Words

/// A membership role in words, as the workspace picker says it.
nonisolated enum MemberRole {
    static func title(_ role: String?) -> String {
        switch role {
        case "owner": "Owner"
        case "admin": "Manager"
        default: "Technician"
        }
    }
}

/// Copy for the manager tabs when there is nothing to manage (a personal workspace, or no manager role).
nonisolated enum ManagerUnavailable {
    static func jobs(_ kind: ShopKind) -> String {
        kind == .personal ? "Jobs are kept in a shop workspace. Switch to your shop from Profile to see its jobs."
                          : "Only an owner or manager of this shop sees all of its jobs."
    }

    static func team(_ kind: ShopKind) -> String {
        kind == .personal ? "A team belongs to a shop. Your personal workspace has only you."
                          : "Only an owner or manager of this shop sees its team and invitations."
    }

    static func status(_ kind: ShopKind) -> String {
        kind == .personal ? "Not available in a personal workspace" : "Not available to your role"
    }
}
