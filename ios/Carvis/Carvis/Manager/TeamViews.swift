import SwiftUI
import UIKit
import UniformTypeIdentifiers

// MARK: M08 · Team

/// The Team tab of a manager: the members (owners only), the shop's invitations, inviting a technician and revoking a
/// pending invitation. Open rows: initials, name, role; invitations as rows whose icon says their state.
struct TeamView: View {
    let store: TeamStore
    @State private var inviting = false
    @State private var revoking: V1.Invitation?

    var body: some View {
        NavigationStack {
            CarvisScreen(simulated: store.simulated) {
                header
                if let label = store.kind.label { SimulatedDataLabel(text: label) }
                if !store.access.isManager {
                    CarvisStateView(kind: .unavailable, title: "Team needs a shop", message: ManagerUnavailable.team(store.kind), icon: "person.2")
                } else {
                    membersSection
                }
                inviteSection
                invitationsSection
                CarvisRowGroup(title: "Roles") {
                    CarvisRow(icon: "lock", title: "Roles stay as they are",
                              detail: "Changing a member's role isn't in this version. Invitations admit technicians only.",
                              divider: false)
                }
            }
            .toolbar(.hidden, for: .navigationBar)
            .task { await store.reload() }
            .refreshable { await store.reload() }
            .navigationDestination(isPresented: $inviting) {
                InviteSheet(store: store)
            }
            .onChange(of: inviting) { _, open in
                if !open { store.closeInvite() }
            }
        #if DEBUG
        .onAppear {
            if LabScreens.wants("invite") { inviting = true }
        }
        #endif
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

    private var header: some View {
        HStack(alignment: .top) {
            CarvisScreenHeader(title: "Team", subtitle: "\(store.shopName) · \(MemberRole.title(store.workspace?.role))")
            Spacer(minLength: CarvisSpace.s)
            if store.access.canInvite {
                Button { inviting = true } label: {
                    Image(systemName: "person.badge.plus")
                        .font(.system(size: 20, weight: .semibold))
                        .foregroundStyle(CarvisColor.white)
                        .frame(width: 54, height: 54)
                        .background(CarvisColor.petrol, in: Circle())
                }
                .buttonStyle(.carvisObject)
                .accessibilityLabel("Invite a technician")
                .accessibilityIdentifier("teamInvite")
            }
        }
    }

    @ViewBuilder
    private var membersSection: some View {
        if store.access.canListMembers {
            if let problem = store.membersProblem {
                ManagerProblemBanner(problem: problem, retry: problem.isRetryable ? { Task { await store.loadMembers() } } : nil)
            }
            if let members = store.members {
                let ordered = TeamRoster.ordered(members, me: store.userID)
                CarvisRowGroup(title: ordered.count == 1 ? "1 member" : (ordered.isEmpty ? "Members" : "\(ordered.count) members")) {
                    if ordered.isEmpty {
                        CarvisRow(icon: "person.2", title: "No members listed", divider: false)
                    }
                    ForEach(Array(ordered.enumerated()), id: \.element.id) { index, member in
                        MemberRow(member: member, isMe: member.userID == store.userID, divider: index < ordered.count - 1)
                            .carvisArrival(index)
                    }
                }
            } else if store.membersProblem == nil {
                CarvisRowGroup(title: "Members") {
                    ForEach(0..<3, id: \.self) { _ in CarvisSkeleton(rows: 1).padding(.vertical, 8) }
                }
            }
        } else {
            CarvisRowGroup(title: "Members") {
                CarvisRow(icon: "eye.slash", title: "Only an owner sees the member list", divider: false)
            }
        }
    }

    @ViewBuilder
    private var inviteSection: some View {
        if store.access.canInvite {
            if store.pending.isEmpty && store.invitationsLoaded {
                Button { inviting = true } label: { Label("Invite a technician", systemImage: "person.badge.plus") }
                    .buttonStyle(.carvisSecondary)
            }
        } else if let reason = store.kind.invitationsUnavailableReason {
            CarvisNotice(kind: .info, message: reason)
        }
    }

    @ViewBuilder
    private var invitationsSection: some View {
        if store.access.canSeeInvitations {
            if let problem = store.invitationsProblem {
                ManagerProblemBanner(problem: problem, retry: problem.isRetryable ? { Task { await store.loadInvitations() } } : nil)
            }
            if !store.pending.isEmpty {
                CarvisRowGroup(title: "Waiting to join") {
                    ForEach(Array(store.pending.enumerated()), id: \.element.id) { index, invitation in
                        row(invitation, divider: index < store.pending.count - 1)
                    }
                }
            }
            if !store.past.isEmpty {
                let past = Array(store.past.prefix(20))
                CarvisRowGroup(title: "Past invitations") {
                    ForEach(Array(past.enumerated()), id: \.element.id) { index, invitation in
                        row(invitation, divider: index < past.count - 1)
                    }
                }
            }
            if store.invitationsLoaded && store.invitations.isEmpty && store.access.canInvite {
                Text("No invitations yet. You share each one yourself; CARVIS sends nothing.")
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
            }
        }
    }

    private func row(_ invitation: V1.Invitation, divider: Bool) -> some View {
        let state = InvitationState(invitation.status)
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: CarvisSpace.m) {
                CarvisIconBadge(symbol: InvitationLook.icon(state), size: 36, tint: InvitationLook.tint(state),
                                fill: state == .pending ? CarvisColor.petrol.opacity(0.12) : CarvisColor.surface2)
                VStack(alignment: .leading, spacing: 2) {
                    Text(state == .pending ? "Technician invitation" : "Technician invitation · \(state.title)")
                        .font(CarvisType.headline)
                        .foregroundStyle(CarvisColor.text)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(detail(invitation, state))
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: CarvisSpace.xs)
                if state.canRevoke && store.access.canInvite {
                    Button(store.gate.inFlight == "revoke-\(invitation.id)" ? "Revoking…" : "Revoke") { revoking = invitation }
                        .buttonStyle(.carvisQuietDestructive)
                        .disabled(store.gate.isSending)
                        .accessibilityLabel("Revoke invitation created \(ManagerTime.text(invitation.createdAt))")
                }
            }
            if store.revokeFailed == invitation.id, let problem = store.gate.problem {
                ManagerProblemBanner(problem: problem,
                                     retry: store.gate.canRetry("revoke-\(invitation.id)") ? { Task { await store.retryRevoke(invitation) } } : nil)
            }
        }
        .padding(.vertical, 12)
        .overlay(alignment: .bottom) {
            if divider { Rectangle().fill(CarvisColor.line.opacity(0.7)).frame(height: 0.5).padding(.leading, 52) }
        }
        .animation(.carvisStatus, value: invitation.status)
    }

    private func detail(_ invitation: V1.Invitation, _ state: InvitationState) -> String {
        let simulated = invitation.simulated ? " · Simulated shop only" : ""
        return switch state {
        case .pending:
            "Created \(ManagerTime.short(invitation.createdAt)) · \(InvitationExpiry.text(invitation.expiresAt) ?? "Expires \(ManagerTime.text(invitation.expiresAt))")" + simulated
        case .accepted: "Joined \(ManagerTime.text(invitation.acceptedAt))" + simulated
        case .revoked: "Revoked \(ManagerTime.text(invitation.revokedAt))" + simulated
        case .expired: "Expired \(ManagerTime.text(invitation.expiresAt))" + simulated
        case .other: "Created \(ManagerTime.text(invitation.createdAt))" + simulated
        }
    }
}

/// How an invitation's state reads at a glance: never amber.
enum InvitationLook {
    static func icon(_ state: InvitationState) -> String {
        switch state {
        case .pending: "envelope"
        case .accepted: "checkmark"
        case .revoked: "xmark"
        case .expired: "clock"
        case .other: "questionmark"
        }
    }

    static func tint(_ state: InvitationState) -> Color {
        switch state {
        case .pending: CarvisColor.petrol
        case .accepted: CarvisColor.green
        case .revoked, .expired, .other: CarvisColor.muted
        }
    }
}

/// One member: initials, the name (never invented), the role with its icon, and "You".
private struct MemberRow: View {
    let member: V1.Member
    let isMe: Bool
    var divider = true

    var body: some View {
        HStack(spacing: CarvisSpace.m) {
            CarvisAvatar(name: TeamRoster.name(member), size: 40)
            VStack(alignment: .leading, spacing: 2) {
                Text(TeamRoster.name(member))
                    .font(CarvisType.headline)
                    .foregroundStyle(CarvisColor.text)
                    .fixedSize(horizontal: false, vertical: true)
                Label(MemberRole.title(member.role), systemImage: Self.icon(member.role))
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
            }
            Spacer(minLength: CarvisSpace.xs)
            if isMe { CarvisStatusChip(text: "You", tone: .neutral) }
        }
        .padding(.vertical, 11)
        .frame(minHeight: 60)
        .overlay(alignment: .bottom) {
            if divider { Rectangle().fill(CarvisColor.line.opacity(0.7)).frame(height: 0.5).padding(.leading, 56) }
        }
        .accessibilityElement(children: .combine)
    }

    static func icon(_ role: String) -> String {
        switch role {
        case "owner": "key"
        case "admin": "person.badge.shield.checkmark"
        default: "wrench.and.screwdriver"
        }
    }
}

// MARK: M09 · Share an invitation

/// Creates one invitation on an explicit tap and shows its link and code once. Sharing is the manager's own action
/// (the share sheet, or copying); CARVIS sends nothing.
struct InviteSheet: View {
    let store: TeamStore
    @Environment(\.dismiss) private var dismiss
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var copied: String?

    var body: some View {
        CarvisScreen(simulated: store.simulated) {
            if let created = store.invite.created {
                ready(created)
                    .transition(.carvisRise(reduceMotion: reduceMotion))
            } else {
                compose
            }
        }
        .animation(.carvisCard, value: store.invite.created?.token)
        .navigationBarTitleDisplayMode(.inline)
    }

    @ViewBuilder
    private var compose: some View {
        FlowHeading(title: "Invite a technician", context: store.shopName)
        if let label = store.kind.label { SimulatedDataLabel(text: label) }
        CarvisRowGroup {
            CarvisRow(icon: "wrench.and.screwdriver", title: "Technician access",
                      detail: store.kind.invitationScope(shopName: store.shopName))
            CarvisRow(icon: "person", title: "One person", detail: "Sign-in required to join")
            CarvisRow(icon: "clock", title: "Lasts 7 days", detail: "Revoke it any time while it waits")
            CarvisRow(icon: "hand.raised", title: "You share it", detail: "CARVIS sends it to no one", divider: false)
        }
        if let problem = store.invite.problem {
            ManagerProblemBanner(problem: problem, retry: nil)
        }
        Button { Task { await store.createInvitation() } } label: {
            Label(store.invite.isSending ? "Creating…" : "Create invitation", systemImage: "envelope.badge")
        }
        .buttonStyle(.carvisPrimary)
        .disabled(store.invite.isSending || !store.access.canInvite)
        .accessibilityIdentifier("inviteCreate")
    }

    @ViewBuilder
    private func ready(_ created: V1.CreatedInvitation) -> some View {
        CarvisMoment(title: "Invitation ready", detail: "One person · 7 days · Sign-in required", symbol: "envelope.open")
            .padding(.top, CarvisSpace.l)
        VStack(spacing: CarvisSpace.s) {
            Label("Code · Shown only now", systemImage: "eye.slash")
                .font(CarvisType.label)
                .foregroundStyle(CarvisColor.petrol)
            Text(created.token)
                .font(.system(size: 19, weight: .semibold, design: .monospaced))
                .foregroundStyle(CarvisColor.text)
                .multilineTextAlignment(.center)
                .textSelection(.enabled)
                .minimumScaleFactor(0.6)
                .accessibilityLabel("Invitation code \(created.token.map(String.init).joined(separator: " "))")
            Text(created.link)
                .font(.system(size: 13, design: .monospaced))
                .foregroundStyle(CarvisColor.muted)
                .lineLimit(1)
                .truncationMode(.middle)
                .accessibilityLabel("Invitation link")
        }
        .frame(maxWidth: .infinity)
        .padding(CarvisSpace.l)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous).stroke(CarvisColor.petrol.opacity(0.35), lineWidth: 1))
        ShareLink(item: InviteShare.message(shopName: store.shopName, created: created, kind: store.kind)) {
            Label("Share invite link", systemImage: "square.and.arrow.up")
        }
        .buttonStyle(.carvisPrimary)
        ViewThatFits(in: .horizontal) {
            HStack(spacing: CarvisSpace.s) { copyButtons(created) }
            VStack(spacing: CarvisSpace.s) { copyButtons(created) }
        }
        if let copied {
            Label(copied, systemImage: "checkmark.circle.fill")
                .font(CarvisType.detail)
                .foregroundStyle(CarvisColor.green)
                .transition(.opacity)
        }
        Button { dismiss() } label: { Label("Back to team", systemImage: "chevron.left") }
            .buttonStyle(.carvisQuiet)
            .frame(maxWidth: .infinity)
    }

    @ViewBuilder
    private func copyButtons(_ created: V1.CreatedInvitation) -> some View {
        Button { copy(created.link, "Link copied") } label: { Label("Copy link", systemImage: "link") }
            .buttonStyle(.carvisSecondary)
        Button { copy(created.token, "Code copied") } label: { Label("Copy code", systemImage: "doc.on.doc") }
            .buttonStyle(.carvisSecondary)
    }

    /// An invitation admits whoever holds it: it stays on this device (no Universal Clipboard) and leaves the pasteboard
    /// after `InvitationPasteboard.lifetime`.
    private func copy(_ text: String, _ note: String) {
        UIPasteboard.general.setItems([[UTType.plainText.identifier: text]], options: [
            .localOnly: true,
            .expirationDate: Date().addingTimeInterval(InvitationPasteboard.lifetime),
        ])
        withAnimation(.carvisFade) {
            copied = "\(note) · This device only, for \(Int(InvitationPasteboard.lifetime / 60)) minutes"
        }
        MomentCues.play(.step)
    }
}

/// How long a copied invitation link or code stays on the pasteboard.
enum InvitationPasteboard {
    static let lifetime: TimeInterval = 10 * 60
}
