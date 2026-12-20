import Foundation
import Observation

/// The caller's own History in the selected workspace over `/v1` (roadmap 15, M4-7; contract J-07, P10, P11): the
/// conversations newest first, each one's turns in asking order, and the caller's report on an answer. Held in memory
/// only, for one user and workspace: the app root drops this store when the workspace changes or the session ends, and
/// every reply is checked against the scope it was read for. Rules: `HistoryJourney.swift`.
@Observable
@MainActor
final class HistoryStore {
    private(set) var list = HistoryListMachine()
    /// The first answer of each conversation opened in this session (its value and source count), for the list's rows.
    private(set) var recalled: [String: HistoryRecall] = [:]

    @ObservationIgnored let session: SessionStore

    init(session: SessionStore) {
        self.session = session
        list.reset(to: scope)
    }

    /// The user and workspace now selected, or nil when signed out or without a workspace.
    var scope: HistoryScope? {
        guard let user = session.me?.id, let workspace = session.selectedWorkspaceID, session.isReady else { return nil }
        return HistoryScope(userID: user, workspaceID: workspace)
    }

    var simulatedWorkspace: Bool { session.selectedWorkspace?.simulated == true }
    var commentsAllowed: Bool { session.me?.features?.feedbackComment == true }

    func reload() async {
        list.reset(to: scope)
        guard let ticket = list.beginReload() else { return }
        await read(ticket, cursor: nil)
    }

    func loadMore() async {
        guard let more = list.beginMore() else { return }
        await read(more.ticket, cursor: more.cursor)
    }

    func detail(for summary: V1.ConversationSummary) -> HistoryDetailModel? {
        guard let scope else { return nil }
        return HistoryDetailModel(conversationID: summary.id, scope: scope, store: self)
    }

    /// Drops everything held (sign-out, a workspace or account change).
    func clear() {
        list.reset(to: nil)
        recalled = [:]
    }

    /// Remembers what an opened conversation's first turn said, so its row can show the value and sources.
    func remember(_ conversationID: String, turns: [V1.Turn]) {
        guard let recall = HistoryRecall.of(turns, status: HistoryText.status), recalled[conversationID] != recall else { return }
        recalled[conversationID] = recall
    }

    private func read(_ ticket: HistoryTicket, cursor: String?) async {
        do {
            let page = try await session.client.conversationsPage(workspace: ticket.scope.workspaceID, cursor: cursor)
            guard scope == ticket.scope else { return }
            list.receive(page, for: ticket)
        } catch is CancellationError {
            list.fail(HistoryProblem(message: "Loading was interrupted. Pull to refresh.", next: .retry), for: ticket)
        } catch {
            let problem = HistoryProblem.read(error as? V1.Failure ?? .transport)
            guard scope == ticket.scope, list.fail(problem, for: ticket) else { return }
            if problem.next == .signedOut { await session.handle(.unauthorized) }
        }
    }
}

/// One conversation's screen (P11) and the report on each of its answers (P13, X04).
@Observable
@MainActor
final class HistoryDetailModel {
    private(set) var machine: HistoryDetailMachine
    private(set) var feedback: [String: FeedbackMachine] = [:]
    @ObservationIgnored private let store: HistoryStore

    init(conversationID: String, scope: HistoryScope, store: HistoryStore) {
        machine = HistoryDetailMachine(conversationID: conversationID, scope: scope)
        self.store = store
    }

    var simulatedWorkspace: Bool { store.simulatedWorkspace }
    var commentsAllowed: Bool { store.commentsAllowed }

    func feedbackMachine(for turn: V1.HistoryTurn) -> FeedbackMachine {
        feedback[turn.id] ?? FeedbackMachine(turnID: turn.id, existing: turn.feedback)
    }

    func reload() async {
        guard let ticket = machine.beginReload() else { return }
        await read(ticket, cursor: nil)
    }

    func loadMore() async {
        guard let more = machine.beginMore() else { return }
        await read(more.ticket, cursor: more.cursor)
    }

    func appeared() async {
        if machine.reopen() { await reload() }
    }

    func disappeared() { machine.close() }

    // MARK: Feedback

    /// Sends one report, once. Returns true when this draft was accepted.
    @discardableResult
    func submitFeedback(turn: V1.HistoryTurn, kind: FeedbackKind, comment: String?) async -> Bool {
        var current = feedbackMachine(for: turn)
        guard let draft = current.submit(FeedbackBody(kind: kind, comment: comment, commentsAllowed: commentsAllowed)) else {
            return false
        }
        feedback[turn.id] = current
        return await send(draft, turnID: turn.id)
    }

    /// The manual "Try again": the same draft with the same key.
    @discardableResult
    func retryFeedback(turnID: String) async -> Bool {
        guard var current = feedback[turnID], let draft = current.retry() else { return false }
        feedback[turnID] = current
        return await send(draft, turnID: turnID)
    }

    func dismissFeedbackProblem(turnID: String) {
        feedback[turnID]?.dismissProblem()
    }

    func removeFeedback(turn: V1.HistoryTurn) async {
        var current = feedbackMachine(for: turn)
        guard current.beginRemove() else { return }
        feedback[turn.id] = current
        let scope = machine.scope
        do {
            try await store.session.client.deleteFeedback(turnID: turn.id, workspace: scope.workspaceID)
            guard store.scope == scope else { return }
            feedback[turn.id]?.removed()
            machine.setFeedback(nil, turnID: turn.id)
        } catch {
            let problem = HistoryProblem.removeFeedback(error as? V1.Failure ?? .transport)
            guard store.scope == scope else { return }
            feedback[turn.id]?.removeFailed(problem)
            if problem.next == .signedOut { await store.session.handle(.unauthorized) }
        }
    }

    // MARK: Private

    private func send(_ draft: FeedbackMachine.Draft, turnID: String) async -> Bool {
        let scope = machine.scope
        do {
            let created = try await store.session.client.createFeedback(turnID: turnID, body: draft.body, key: draft.key,
                                                                        workspace: scope.workspaceID)
            guard store.scope == scope, feedback[turnID]?.receive(created, for: draft) == true else { return false }
            machine.setFeedback(feedback[turnID]?.existing, turnID: turnID)
            return true
        } catch is CancellationError {
            feedback[turnID]?.fail(HistoryProblem(message: "Sending was interrupted. Try again: the same report is sent once.",
                                                  next: .retry), for: draft)
        } catch {
            let problem = HistoryProblem.feedback(error as? V1.Failure ?? .transport)
            guard store.scope == scope, feedback[turnID]?.fail(problem, for: draft) == true else { return false }
            switch problem.next {
            case .signedOut: await store.session.handle(.unauthorized)
            case .reload: await reload()   // a read only: the existing report is shown, nothing is resent
            default: break
            }
        }
        return false
    }

    private func read(_ ticket: HistoryTicket, cursor: String?) async {
        do {
            let reply = try await store.session.client.conversationDetail(id: machine.conversationID,
                                                                          workspace: ticket.scope.workspaceID, cursor: cursor)
            guard machine.receive(reply, for: ticket, current: store.scope) else { return }
            for turn in reply.turns.items {
                if var held = feedback[turn.id] {
                    held.sync(turn.feedback)
                    feedback[turn.id] = held
                }
            }
        } catch is CancellationError {
            machine.fail(HistoryProblem(message: "Loading was interrupted. Pull to refresh.", next: .retry), for: ticket,
                         current: store.scope)
        } catch {
            let problem = HistoryProblem.read(error as? V1.Failure ?? .transport)
            guard machine.fail(problem, for: ticket, current: store.scope) else { return }
            if problem.next == .signedOut { await store.session.handle(.unauthorized) }
        }
    }
}
