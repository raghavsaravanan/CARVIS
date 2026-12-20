import Foundation

/// The rules of the account screens (contract P12, P12privacy, P12delete, P12restore, X05–X08; roadmap 15, M4-7), with no
/// network in them (ios/Tests/HistoryAccountTests.swift). One request at a time; nothing is sent twice by itself.

/// After a `/v1` 401: is the account being deleted (show its status and offer restore), or is the session over?
/// 05-api-v1.md: "after a 401 with a fresh token the app asks `GET /v1/me/deletion`".
nonisolated enum DeletionGate {
    enum Decision: Equatable, Sendable {
        case pendingDeletion(V1.Deletion)
        case signOut
    }

    static func after401(_ probe: Result<V1.Deletion, V1.Failure>) -> Decision {
        switch probe {
        case .success(let deletion) where deletion.isDeleting: .pendingDeletion(deletion)
        // Active (the 401 was for another reason) or the probe failed too: the session is over.
        default: .signOut
        }
    }

    /// The probe's reply, applied only to the session that asked: nil (drop it) when the session ended or changed user
    /// while the probe was in flight, so a late reply neither shows a deletion screen after sign-out nor signs out a
    /// session that started since.
    static func after401(_ probe: Result<V1.Deletion, V1.Failure>, asked: SessionStamp, now: SessionStamp) -> Decision? {
        guard now.admits(replyTo: asked) else { return nil }
        return after401(probe)
    }

    /// A deletion reply (`DELETE /v1/me`, or the probe) shows the deletion status only for a deleting account and only in
    /// the session that asked.
    static func enters(_ deletion: V1.Deletion, asked: SessionStamp, now: SessionStamp) -> Bool {
        deletion.isDeleting && now.admits(replyTo: asked)
    }
}

/// Which session a reply belongs to: the sign-out count and the signed-in user when the request left. Any sign-out or
/// change of user makes a new stamp, so a reply carrying the old one is not applied (SessionStore).
nonisolated struct SessionStamp: Equatable, Sendable {
    /// Counts sign-outs (and accounts dropped on a failed load) on this device since launch.
    let epoch: Int
    let userID: String?
    /// Only a signed-in or loading session can apply an account reply.
    let active: Bool

    /// True when a reply to a request sent under `asked` may be applied now: the same session, still active.
    func admits(replyTo asked: SessionStamp) -> Bool {
        asked.active && active && asked.epoch == epoch && asked.userID == userID
    }
}

/// Scheduling deletion (P12delete): the user types the word, then one `DELETE /v1/me`.
nonisolated struct DeletionRequestMachine: Equatable, Sendable {
    enum Phase: Equatable, Sendable {
        case editing
        case sending
        case failed(AccountProblem)
        case scheduled(V1.Deletion)
    }

    private(set) var phase: Phase = .editing

    var isSending: Bool { phase == .sending }

    /// Exactly the word, in capitals, with surrounding spaces ignored.
    static func confirms(_ typed: String) -> Bool {
        typed.trimmingCharacters(in: .whitespacesAndNewlines) == AccountPath.deletionWord
    }

    func canSubmit(_ typed: String) -> Bool {
        guard Self.confirms(typed) else { return false }
        switch phase {
        case .editing, .failed: return true
        case .sending, .scheduled: return false
        }
    }

    /// True when the request may be sent now (the confirmation matches and nothing is in flight).
    mutating func submit(_ typed: String) -> Bool {
        guard canSubmit(typed) else { return false }
        phase = .sending
        return true
    }

    @discardableResult
    mutating func receive(_ deletion: V1.Deletion) -> Bool {
        guard phase == .sending, deletion.isDeleting else {
            if phase == .sending { phase = .failed(AccountProblem(message: "Deletion was not scheduled.", next: .none)) }
            return false
        }
        phase = .scheduled(deletion)
        return true
    }

    mutating func fail(_ problem: AccountProblem) {
        guard phase == .sending else { return }
        phase = .failed(problem)
    }
}

/// The account's deletion status (P12restore): pending until the date, restore or cancel within it, and once restore is
/// refused (`account_deletion_started`), only signing out.
nonisolated struct DeletionStatusMachine: Equatable, Sendable {
    enum Phase: Equatable, Sendable {
        case pending
        case restoring
        case refreshing
        case failed(AccountProblem)
        /// The account can no longer be restored.
        case ended
        case restored
    }

    private(set) var deletion: V1.Deletion
    private(set) var phase: Phase = .pending

    init(_ deletion: V1.Deletion) { self.deletion = deletion }

    var isBusy: Bool { phase == .restoring || phase == .refreshing }
    var canRestore: Bool {
        switch phase {
        case .pending, .failed: true
        default: false
        }
    }

    var deleteAfter: Date? { V1.date(deletion.deleteAfter) }

    /// Whole days left before the date (0 on the last day), or nil when the server sent none.
    func daysLeft(now: Date) -> Int? {
        guard let date = deleteAfter else { return nil }
        return max(0, Int((date.timeIntervalSince(now) / 86_400).rounded(.down)))
    }

    mutating func beginRestore() -> Bool {
        guard canRestore else { return false }
        phase = .restoring
        return true
    }

    mutating func restored() {
        guard phase == .restoring else { return }
        phase = .restored
    }

    mutating func restoreFailed(_ problem: AccountProblem) {
        guard phase == .restoring else { return }
        phase = problem.next == .restoreEnded ? .ended : .failed(problem)
    }

    var problem: AccountProblem? { if case .failed(let problem) = phase { problem } else { nil } }

    /// Reads the status again ("Check status").
    mutating func beginRefresh() -> Bool {
        guard canRestore else { return false }
        phase = .refreshing
        return true
    }

    /// The server's status: still deleting (pending), or active (restored elsewhere).
    mutating func refreshed(_ deletion: V1.Deletion) {
        guard phase == .refreshing else { return }
        self.deletion = deletion
        phase = deletion.isDeleting ? .pending : .restored
    }

    mutating func refreshFailed(_ problem: AccountProblem) {
        guard phase == .refreshing else { return }
        phase = .failed(problem)
    }
}

/// The export (X05, X06): one at a time; a reply after Cancel or after leaving the screen is dropped.
nonisolated struct ExportMachine: Equatable, Sendable {
    enum Phase: Equatable, Sendable {
        case idle
        case preparing(Int)
        case ready(Data)
        case failed(AccountProblem)
    }

    private(set) var phase: Phase = .idle
    private var serial = 0

    var isPreparing: Bool { if case .preparing = phase { true } else { false } }

    /// A ticket for the export now in flight, or nil when one is already being prepared.
    mutating func start() -> Int? {
        guard !isPreparing else { return nil }
        serial += 1
        phase = .preparing(serial)
        return serial
    }

    @discardableResult
    mutating func receive(_ data: Data, ticket: Int) -> Bool {
        guard phase == .preparing(ticket) else { return false }
        phase = .ready(data)
        return true
    }

    @discardableResult
    mutating func fail(_ problem: AccountProblem, ticket: Int) -> Bool {
        guard phase == .preparing(ticket) else { return false }
        phase = .failed(problem)
        return true
    }

    /// Cancel, Done, leaving the screen or signing out: the document is no longer held.
    mutating func clear() {
        serial += 1
        phase = .idle
    }
}

/// Naming another owner of a shop (X07, X08): choose a member, confirm that exact person, one `PUT` at a time.
/// The route has no version and no key: it is idempotent (204 also when already an owner) and takes nobody's role away.
nonisolated struct OwnerPromotionMachine: Equatable, Sendable {
    enum Phase: Equatable, Sendable {
        case idle
        case confirming(V1.Member)
        case sending(V1.Member)
        case named(V1.Member)
        case failed(V1.Member, AccountProblem)
    }

    let workspaceID: String
    let callerID: String?
    private(set) var phase: Phase = .idle

    init(workspaceID: String, callerID: String?) {
        self.workspaceID = workspaceID
        self.callerID = callerID
    }

    var isSending: Bool { if case .sending = phase { true } else { false } }

    /// Who can be offered "Make owner": an active member who is not an owner yet and is not the caller.
    func eligible(_ member: V1.Member) -> Bool {
        !member.isOwner && member.userID != callerID && HistoryPath.isSafeID(member.userID)
    }

    /// Opens the confirmation for this member.
    mutating func choose(_ member: V1.Member) -> Bool {
        guard eligible(member), !isSending else { return false }
        phase = .confirming(member)
        return true
    }

    mutating func cancel() {
        if case .confirming = phase { phase = .idle }
    }

    /// The confirmation names one member; only that member is sent, once.
    mutating func confirm(_ userID: String) -> V1.Member? {
        guard case .confirming(let member) = phase, member.userID == userID else { return nil }
        phase = .sending(member)
        return member
    }

    @discardableResult
    mutating func named(_ userID: String) -> Bool {
        guard case .sending(let member) = phase, member.userID == userID else { return false }
        phase = .named(member)
        return true
    }

    @discardableResult
    mutating func fail(_ problem: AccountProblem, userID: String) -> Bool {
        guard case .sending(let member) = phase, member.userID == userID else { return false }
        phase = .failed(member, problem)
        return true
    }

    mutating func dismiss() {
        guard !isSending else { return }
        phase = .idle
    }
}
