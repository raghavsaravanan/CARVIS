import SwiftUI
import UIKit
import UniformTypeIdentifiers

// MARK: M08 · Team

/// The Team tab of a manager: the members (owners only), the shop's invitations, inviting a technician and revoking a
/// pending invitation.
struct TeamView: View {
    let store: TeamStore
    @State private var inviting = false
    @State private var revoking: V1.Invitation?

    var body: some View {
        NavigationStack {
            CarvisScreen(simulated: store.simulated) {
                CarvisScreenHeader(title: "Team", subtitle: "\(store.shopName) · \(MemberRole.title(store.workspace?.role))")
                if let label = store.kind.label { SimulatedDataLabel(text: label) }
                if !store.access.isManager {
                    CarvisCard(title: "Team needs a shop", detail: ManagerUnavailable.team(store.kind),
                               status: ManagerUnavailable.status(store.kind), tone: .neutral)
                } else {
                    membersSection
                }
                inviteSection
                invitationsSection
                CarvisCard(title: "Manage permissions",
                           detail: "Changing a member's role is not available in this version of CARVIS. Invitations admit technicians only.",
                           status: "Not available", tone: .neutral)
            }
            .toolbar(.hidden, for: .navigationBar)
            .task { await store.reload() }
            .refreshable { await store.reload() }
            .sheet(isPresented: $inviting, onDismiss: { store.closeInvite() }) {
                InviteSheet(store: store)
            }
            .confirmationDialog("Revoke this invitation?",
                                isPresented: Binding(get: { revoking != nil }, set: { if !$0 { revoking = nil } }),
                                titleVisibility: .visible) {
                Button("Revoke", role: .destructive) {
                    if let invitation = revoking { Task { await store.revoke(invitation) } }
                    revoking = nil
                }
                Button("Keep it", role: .cancel) { revoking = nil }
            } message: {
                Text("The code stops working at once. Anyone who has it can no longer join.")
            }
        }
    }

    @ViewBuilder
    private var membersSection: some View {
        ManagerSectionTitle(text: "Members")
        if store.access.canListMembers {
            if let problem = store.membersProblem {
                ManagerProblemBanner(problem: problem, retry: problem.isRetryable ? { Task { await store.loadMembers() } } : nil)
            }
            if let members = store.members {
                ForEach(members) { member in
                    CarvisCard(title: member.userID == store.userID ? "\(member.name) (you)" : member.name,
                               detail: "\(MemberRole.title(member.role)) · Active", tone: .neutral)
                }
            } else if store.membersProblem == nil {
                ProgressView().frame(maxWidth: .infinity)
            }
        } else {
            CarvisCard(title: "Team list", detail: "Only an owner of this shop can see its members.", status: "Not available to managers",
                       tone: .neutral)
        }
    }

    @ViewBuilder
    private var inviteSection: some View {
        if store.access.canInvite {
            Button("Invite technician") { inviting = true }
                .buttonStyle(.carvisPrimary)
        } else if let reason = store.kind.invitationsUnavailableReason {
            CarvisCard(title: "Invitations", detail: reason, status: "Not available here", tone: .neutral)
        }
    }

    @ViewBuilder
    private var invitationsSection: some View {
        if store.access.canSeeInvitations {
            if let problem = store.invitationsProblem {
                ManagerProblemBanner(problem: problem, retry: problem.isRetryable ? { Task { await store.loadInvitations() } } : nil)
            }
            if !store.pending.isEmpty {
                ManagerSectionTitle(text: "Pending invitations")
                ForEach(store.pending) { row($0) }
            }
            if !store.past.isEmpty {
                ManagerSectionTitle(text: "Past invitations")
                ForEach(store.past.prefix(20)) { row($0) }
            }
            if store.invitationsLoaded && store.invitations.isEmpty {
                CarvisCard(title: "No invitations yet", detail: "Invite a technician, then share the link or code with them yourself.",
                           tone: .neutral)
            }
        }
    }

    private func row(_ invitation: V1.Invitation) -> some View {
        let state = InvitationState(invitation.status)
        return VStack(alignment: .leading, spacing: 8) {
            CarvisCard(title: "Technician invitation · \(state.title)", detail: detail(invitation, state),
                       status: invitation.simulated ? "Simulated shop only" : nil, tone: .warning)
            if store.revokeFailed == invitation.id, let problem = store.gate.problem {
                ManagerProblemBanner(problem: problem,
                                     retry: store.gate.canRetry("revoke-\(invitation.id)") ? { Task { await store.retryRevoke(invitation) } } : nil)
            }
            if state.canRevoke && store.access.canInvite {
                Button(store.gate.inFlight == "revoke-\(invitation.id)" ? "Revoking…" : "Revoke") { revoking = invitation }
                    .buttonStyle(.carvisSecondary)
                    .disabled(store.gate.isSending)
                    .accessibilityLabel("Revoke invitation created \(ManagerTime.text(invitation.createdAt))")
            }
        }
    }

    private func detail(_ invitation: V1.Invitation, _ state: InvitationState) -> String {
        switch state {
        case .pending: "Created \(ManagerTime.text(invitation.createdAt)) · Expires \(ManagerTime.text(invitation.expiresAt))"
        case .accepted: "Accepted \(ManagerTime.text(invitation.acceptedAt))"
        case .revoked: "Revoked \(ManagerTime.text(invitation.revokedAt))"
        case .expired: "Expired \(ManagerTime.text(invitation.expiresAt))"
        case .other: "Created \(ManagerTime.text(invitation.createdAt))"
        }
    }
}

// MARK: M09 · Share an invitation

/// Creates one invitation on an explicit tap and shows its link and code once. Sharing is the manager's own action
/// (the share sheet, or copying); CARVIS sends nothing.
struct InviteSheet: View {
    let store: TeamStore
    @Environment(\.dismiss) private var dismiss
    @State private var copied: String?

    var body: some View {
        NavigationStack {
            CarvisScreen(simulated: store.simulated) {
                CarvisScreenHeader(title: "Invite a technician", subtitle: "\(store.shopName) · Technician access")
                if let label = store.kind.label { SimulatedDataLabel(text: label) }
                CarvisCard(title: "Access", detail: store.kind.invitationScope(shopName: store.shopName), tone: .neutral)
                if let created = store.invite.created {
                    CarvisCard(title: "Invitation link", detail: created.link,
                               status: "Expires in 7 days · One person · Sign-in required", tone: .neutral)
                    CarvisCard(title: "Invitation code", detail: created.token, status: "Shown only now", tone: .warning)
                    ShareLink(item: InviteShare.message(shopName: store.shopName, created: created, kind: store.kind)) {
                        Label("Share invite link", systemImage: "square.and.arrow.up")
                    }
                    .buttonStyle(.carvisPrimary)
                    Button("Copy link") { copy(created.link, "Link copied") }
                        .buttonStyle(.carvisSecondary)
                    Button("Copy code") { copy(created.token, "Code copied") }
                        .buttonStyle(.carvisSecondary)
                    if let copied {
                        Text(copied).font(CarvisFont.caption).foregroundStyle(CarvisColor.green)
                    }
                    Text("This code cannot be shown again. You can revoke a pending invitation in Team.")
                        .font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
                } else {
                    if let problem = store.invite.problem {
                        ManagerProblemBanner(problem: problem, retry: nil)
                    }
                    Button(store.invite.isSending ? "Creating…" : "Create invitation") {
                        Task { await store.createInvitation() }
                    }
                    .buttonStyle(.carvisPrimary)
                    .disabled(store.invite.isSending || !store.access.canInvite)
                    Text("You share the link or code yourself. CARVIS does not send it to anyone.")
                        .font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
                }
            }
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
    }

    /// An invitation admits whoever holds it: it stays on this device (no Universal Clipboard) and leaves the pasteboard
    /// after `InvitationPasteboard.lifetime`.
    private func copy(_ text: String, _ note: String) {
        UIPasteboard.general.setItems([[UTType.plainText.identifier: text]], options: [
            .localOnly: true,
            .expirationDate: Date().addingTimeInterval(InvitationPasteboard.lifetime),
        ])
        copied = "\(note) · This device only, for \(Int(InvitationPasteboard.lifetime / 60)) minutes"
    }
}

/// How long a copied invitation link or code stays on the pasteboard.
enum InvitationPasteboard {
    static let lifetime: TimeInterval = 10 * 60
}
