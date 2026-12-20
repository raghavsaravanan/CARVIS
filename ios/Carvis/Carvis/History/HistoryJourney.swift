import Foundation

/// The rules of the History screens (contract J-07, P10, P11, P13; roadmap 15, M4-7), with no network in them
/// (ios/Tests/HistoryAccountTests.swift). Every read carries a ticket: a reply whose ticket is not the current one (the
/// screen was left, reloaded, or the workspace or account changed) is dropped and changes nothing, never navigation.

/// Who and where a read was for: the signed-in user and the selected workspace.
nonisolated struct HistoryScope: Equatable, Hashable, Sendable {
    let userID: String
    let workspaceID: String
}

/// One read in flight.
nonisolated struct HistoryTicket: Equatable, Sendable {
    let serial: Int
    let scope: HistoryScope
    /// A first page (replaces the list) or the next page (appends).
    let appending: Bool
}

/// The conversation list: first page, next pages, a late reply ignored.
nonisolated struct HistoryListMachine: Equatable, Sendable {
    private(set) var scope: HistoryScope?
    private(set) var items: [V1.ConversationSummary] = []
    private(set) var nextCursor: String?
    private(set) var loaded = false
    private(set) var problem: HistoryProblem?
    private(set) var inFlight: HistoryTicket?
    private var serial = 0

    var loading: Bool { inFlight != nil }
    var canLoadMore: Bool { loaded && nextCursor != nil && inFlight == nil }

    /// A new scope (workspace or account) drops everything held and every read in flight.
    mutating func reset(to scope: HistoryScope?) {
        guard scope != self.scope else { return }
        self = HistoryListMachine(serial: serial + 1, scope: scope)
    }

    private init(serial: Int, scope: HistoryScope?) {
        self.serial = serial
        self.scope = scope
    }

    init() {}

    /// The first page again. A reload supersedes a read in flight (its reply is then ignored).
    mutating func beginReload() -> HistoryTicket? {
        guard let scope else { return nil }
        serial += 1
        let ticket = HistoryTicket(serial: serial, scope: scope, appending: false)
        inFlight = ticket
        return ticket
    }

    /// The next page, only after a first page with a cursor and with nothing in flight.
    mutating func beginMore() -> (ticket: HistoryTicket, cursor: String)? {
        guard let scope, let cursor = nextCursor, loaded, inFlight == nil else { return nil }
        serial += 1
        let ticket = HistoryTicket(serial: serial, scope: scope, appending: true)
        inFlight = ticket
        return (ticket, cursor)
    }

    /// True only when the page was for the read in flight, in the current scope.
    @discardableResult
    mutating func receive(_ page: V1.Page<V1.ConversationSummary>, for ticket: HistoryTicket) -> Bool {
        guard inFlight == ticket, ticket.scope == scope else { return false }
        inFlight = nil
        if ticket.appending {
            let known = Set(items.map(\.id))
            items += page.items.filter { !known.contains($0.id) }
        } else {
            items = page.items
        }
        nextCursor = page.nextCursor
        loaded = true
        problem = nil
        return true
    }

    @discardableResult
    mutating func fail(_ problem: HistoryProblem, for ticket: HistoryTicket) -> Bool {
        guard inFlight == ticket, ticket.scope == scope else { return false }
        inFlight = nil
        self.problem = problem
        return true
    }

    /// The loaded conversations whose vehicle or preview contains the text (P10 "Find a conversation"). Only what is
    /// loaded on this screen: the server has no search.
    func filtered(_ text: String) -> [V1.ConversationSummary] {
        let needle = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !needle.isEmpty else { return items }
        return items.filter {
            $0.vehicle.title.range(of: needle, options: [.caseInsensitive, .diacriticInsensitive]) != nil
                || ($0.preview ?? "").range(of: needle, options: [.caseInsensitive, .diacriticInsensitive]) != nil
        }
    }

    /// Sections by day of the last activity, newest first, in the server's order within a day.
    func sections(_ items: [V1.ConversationSummary], calendar: Calendar = .current) -> [(day: Date?, items: [V1.ConversationSummary])] {
        var order: [Date?] = []
        var groups: [Date?: [V1.ConversationSummary]] = [:]
        for item in items {
            let day = V1.date(item.lastActivityAt).map { calendar.startOfDay(for: $0) }
            if groups[day] == nil { order.append(day) }
            groups[day, default: []].append(item)
        }
        return order.map { ($0, groups[$0] ?? []) }
    }
}

/// One conversation's screen: its detail, more turns, a late reply ignored, and closed once the screen is left.
nonisolated struct HistoryDetailMachine: Equatable, Sendable {
    let conversationID: String
    let scope: HistoryScope
    private(set) var detail: V1.ConversationDetail?
    private(set) var turns: [V1.HistoryTurn] = []
    private(set) var nextCursor: String?
    private(set) var problem: HistoryProblem?
    private(set) var gone = false
    private(set) var closed = false
    private(set) var inFlight: HistoryTicket?
    private var serial = 0

    init(conversationID: String, scope: HistoryScope) {
        self.conversationID = conversationID
        self.scope = scope
    }

    var loading: Bool { inFlight != nil }
    var canLoadMore: Bool { detail != nil && nextCursor != nil && inFlight == nil && !closed && !gone }

    mutating func beginReload() -> HistoryTicket? {
        guard !closed else { return nil }
        serial += 1
        let ticket = HistoryTicket(serial: serial, scope: scope, appending: false)
        inFlight = ticket
        return ticket
    }

    mutating func beginMore() -> (ticket: HistoryTicket, cursor: String)? {
        guard canLoadMore, let cursor = nextCursor else { return nil }
        serial += 1
        let ticket = HistoryTicket(serial: serial, scope: scope, appending: true)
        inFlight = ticket
        return (ticket, cursor)
    }

    /// Applied only for the read in flight of this open screen, in `current` scope.
    @discardableResult
    mutating func receive(_ reply: V1.ConversationDetail, for ticket: HistoryTicket, current: HistoryScope?) -> Bool {
        guard !closed, inFlight == ticket, current == scope, reply.id == conversationID else { return false }
        inFlight = nil
        detail = reply
        if ticket.appending {
            let known = Set(turns.map(\.id))
            turns += reply.turns.items.filter { !known.contains($0.id) }
        } else {
            turns = reply.turns.items
        }
        nextCursor = reply.turns.nextCursor
        problem = nil
        gone = false
        return true
    }

    @discardableResult
    mutating func fail(_ problem: HistoryProblem, for ticket: HistoryTicket, current: HistoryScope?) -> Bool {
        guard !closed, inFlight == ticket, current == scope else { return false }
        inFlight = nil
        self.problem = problem
        if problem.next == .gone { gone = true }
        return true
    }

    /// The screen was left: nothing that arrives later changes it.
    mutating func close() {
        closed = true
        inFlight = nil
    }

    /// Shown again (back from a source): what is held stays; a read that was in flight while away stays dropped.
    /// True when there is nothing to show yet, so the screen reads again.
    mutating func reopen() -> Bool {
        closed = false
        return detail == nil && !gone
    }

    /// The server's newer report on one turn (after a send or a removal).
    mutating func setFeedback(_ feedback: V1.TurnFeedback?, turnID: String) {
        guard !closed, let index = turns.firstIndex(where: { $0.id == turnID }) else { return }
        turns[index] = turns[index].with(feedback: feedback)
    }
}

/// The report on one answer (P13, X04): one at a time, one per turn, no automatic retry. A manual "Try again" after a
/// retryable failure sends the same draft with the same key, so the server replays rather than adds a second report.
nonisolated struct FeedbackMachine: Equatable, Sendable {
    struct Draft: Equatable, Sendable {
        let body: FeedbackBody
        let key: String
    }

    enum Phase: Equatable, Sendable {
        case idle
        case sending(Draft)
        case failed(Draft, HistoryProblem)
        case removing
        case removeFailed(HistoryProblem)
    }

    let turnID: String
    private(set) var existing: V1.TurnFeedback?
    private(set) var phase: Phase = .idle
    /// The last draft whose failure was retryable; its key is reused only for the identical draft.
    private var retryable: Draft?

    init(turnID: String, existing: V1.TurnFeedback?) {
        self.turnID = turnID
        self.existing = existing
    }

    var isBusy: Bool {
        switch phase {
        case .sending, .removing: true
        default: false
        }
    }

    var problem: HistoryProblem? {
        switch phase {
        case .failed(_, let problem), .removeFailed(let problem): problem
        default: nil
        }
    }

    var canRetry: Bool { if case .failed(_, let problem) = phase { problem.isRetryable } else { false } }

    /// Starts a report. Nil while one is in flight, when the answer already has a report, or the draft is refused.
    mutating func submit(_ body: FeedbackBody?, newKey: () -> String = HistoryPath.newKey) -> Draft? {
        guard let body, !isBusy, existing == nil else { return nil }
        let key = retryable?.body == body ? retryable!.key : newKey()
        guard HistoryPath.isValidKey(key) else { return nil }
        let draft = Draft(body: body, key: key)
        phase = .sending(draft)
        return draft
    }

    /// The manual "Try again": the same draft and key, only after a retryable failure.
    mutating func retry() -> Draft? {
        guard case .failed(let draft, let problem) = phase, problem.isRetryable, existing == nil else { return nil }
        phase = .sending(draft)
        return draft
    }

    /// True only for the draft in flight; a late reply changes nothing.
    @discardableResult
    mutating func receive(_ created: V1.FeedbackCreated, for draft: Draft) -> Bool {
        guard phase == .sending(draft), created.turnID.lowercased() == turnID.lowercased() else { return false }
        existing = V1.TurnFeedback(id: created.id, kind: created.kind, comment: draft.body.comment, createdAt: created.createdAt)
        retryable = nil
        phase = .idle
        return true
    }

    @discardableResult
    mutating func fail(_ problem: HistoryProblem, for draft: Draft) -> Bool {
        guard phase == .sending(draft) else { return false }
        retryable = problem.isRetryable ? draft : nil
        phase = .failed(draft, problem)
        return true
    }

    /// The server's copy of the turn (after a reload): its report replaces what is held, unless a write is in flight.
    mutating func sync(_ feedback: V1.TurnFeedback?) {
        guard !isBusy else { return }
        existing = feedback
        if feedback != nil { phase = .idle; retryable = nil }
    }

    /// Removing the report also discards any report waiting to be retried (05-api-v1.md).
    mutating func beginRemove() -> Bool {
        guard !isBusy, existing != nil else { return false }
        retryable = nil
        phase = .removing
        return true
    }

    mutating func removed() {
        guard phase == .removing else { return }
        existing = nil
        phase = .idle
    }

    mutating func removeFailed(_ problem: HistoryProblem) {
        guard phase == .removing else { return }
        phase = .removeFailed(problem)
    }

    /// Back to the form after reading a non-retryable message.
    mutating func dismissProblem() {
        guard !isBusy else { return }
        phase = .idle
    }
}
