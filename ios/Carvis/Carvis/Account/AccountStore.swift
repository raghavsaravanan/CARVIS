import Foundation
import Observation

/// The caller's account over `/v1` (roadmap 15, M4-7): the export, scheduling deletion, and a shop's owners. The rules
/// are in `AccountJourney.swift`; this store sends only what those machines hand it, once, and drops replies that come
/// after the screen, the workspace or the account changed. Nothing here is written to disk: the export is held in memory
/// only while its screen shows it.
@Observable
@MainActor
final class AccountLifecycleStore {
    private(set) var export = ExportMachine()
    private(set) var deletion = DeletionRequestMachine()

    @ObservationIgnored let session: SessionStore
    @ObservationIgnored private var exportTask: Task<Void, Never>?

    init(session: SessionStore) {
        self.session = session
    }

    var commentsAllowed: Bool { session.me?.features?.feedbackComment == true }

    // MARK: Export (X05, X06)

    func startExport() {
        guard let ticket = export.start() else { return }
        let user = session.me?.id
        exportTask = Task { [weak self] in
            guard let self else { return }
            do {
                let data = try await session.client.exportAccount()
                guard session.me?.id == user else { return }
                export.receive(data, ticket: ticket)
            } catch is CancellationError {
                return
            } catch {
                let problem = AccountProblem.export(error as? V1.Failure ?? .transport)
                guard session.me?.id == user, export.fail(problem, ticket: ticket) else { return }
                if problem.next == .signedOut { await session.handle(.unauthorized) }
            }
        }
    }

    /// Cancel, Done or leaving the screen: the request stops and the document is let go.
    func clearExport() {
        exportTask?.cancel()
        exportTask = nil
        export.clear()
    }

    // MARK: Deletion (P12delete)

    func resetDeletion() { deletion = DeletionRequestMachine() }

    /// Sends `DELETE /v1/me` once, only after the typed confirmation. On success the session shows the deletion status.
    func scheduleDeletion(confirmation: String) async {
        guard deletion.submit(confirmation) else { return }
        let asked = session.stamp
        do {
            let reply = try await session.client.requestDeletion()
            // Signed out, or another user signed in, meanwhile: this reply is not the current session's.
            guard session.stamp.admits(replyTo: asked) else { return }
            if deletion.receive(reply) { session.enterDeletion(reply, asked: asked) }
        } catch is CancellationError {
            deletion.fail(AccountProblem(message: "The request was interrupted. Check your account status before trying again.",
                                         next: .none))
        } catch {
            let problem = AccountProblem.deletion(error as? V1.Failure ?? .transport)
            deletion.fail(problem)
            if problem.next == .signedOut { await session.handle(.unauthorized) }
        }
    }

    /// The name of a shop the caller belongs to (for `shop_needs_owner`), or nil when it is not listed.
    func shop(id: String) -> V1.Workspace? {
        session.workspaces.first { $0.id == id && $0.kind == .shop }
    }

    func handleSignedOut() async { await session.handle(.unauthorized) }
}

/// One shop's owners (X07, X08): its active members, and naming one of them an owner after an explicit confirmation.
@Observable
@MainActor
final class ShopOwnersModel {
    let workspaceID: String
    let shopName: String
    private(set) var members: [V1.Member] = []
    private(set) var loaded = false
    private(set) var loading = false
    private(set) var problem: AccountProblem?
    private(set) var promotion: OwnerPromotionMachine
    private(set) var closed = false

    @ObservationIgnored private let session: SessionStore
    @ObservationIgnored private var serial = 0

    init(session: SessionStore, workspaceID: String, shopName: String) {
        self.session = session
        self.workspaceID = workspaceID
        self.shopName = shopName
        promotion = OwnerPromotionMachine(workspaceID: workspaceID, callerID: session.me?.id)
    }

    var owners: [V1.Member] { members.filter(\.isOwner) }
    var others: [V1.Member] { members.filter { !$0.isOwner } }

    func reload() async {
        guard !closed else { return }
        serial += 1
        let ticket = serial
        let user = session.me?.id
        loading = true
        defer { if ticket == serial { loading = false } }
        do {
            var items: [V1.Member] = []
            var cursor: String?
            repeat {
                let page = try await session.client.membersPage(workspaceID: workspaceID, cursor: cursor)
                items += page.items
                cursor = page.nextCursor
            } while cursor != nil && items.count < 1000
            guard !closed, ticket == serial, session.me?.id == user else { return }
            members = items
            loaded = true
            problem = nil
        } catch is CancellationError {
            return
        } catch {
            guard !closed, ticket == serial, session.me?.id == user else { return }
            let problem = AccountProblem.members(error as? V1.Failure ?? .transport)
            self.problem = problem
            if problem.next == .signedOut { await session.handle(.unauthorized) }
        }
    }

    func choose(_ member: V1.Member) { _ = promotion.choose(member) }
    func cancelPromotion() { promotion.cancel() }
    func dismissPromotion() { promotion.dismiss() }

    /// The confirmation names exactly one member; only that member is sent, once.
    func confirm(_ userID: String) async {
        guard let member = promotion.confirm(userID) else { return }
        let user = session.me?.id
        do {
            try await session.client.nameOwner(workspaceID: workspaceID, userID: member.userID)
            guard !closed, session.me?.id == user else { return }
            promotion.named(member.userID)
            await reload()
        } catch {
            guard !closed, session.me?.id == user else { return }
            let problem = AccountProblem.nameOwner(error as? V1.Failure ?? .transport)
            promotion.fail(problem, userID: member.userID)
            switch problem.next {
            case .signedOut: await session.handle(.unauthorized)
            case .reload: await reload()
            default: break
            }
        }
    }

    /// The screen was left: nothing that arrives later changes it.
    func close() { closed = true }
}
