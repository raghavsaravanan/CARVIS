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
    /// A short "Revoked" moment after a revoke the server confirmed (M7); the row moves to Past as it collapses.
    @State private var revoked = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        NavigationStack {
            CarvisScreen(simulated: store.simulated) {
                header
                if !store.access.isManager {
                    CarvisStateView(kind: .unavailable, title: "Team needs a shop", message: ManagerUnavailable.team(store.kind), icon: "person.2")
                } else {
                    membersSection
                }
                inviteSection
                invitationsSection
            }
            .overlay(alignment: .bottom) {
                if revoked {
                    Label("Revoked", systemImage: "xmark.circle.fill")
                        .font(CarvisFont.ui(15, weight: .semibold, relativeTo: .subheadline))
                        .foregroundStyle(CarvisColor.white)
                        .padding(.horizontal, 18)
                        .frame(minHeight: 44)
                        .background(CarvisColor.petrol, in: Capsule())
                        .padding(.bottom, 96)
                        .transition(.carvisRise(reduceMotion: reduceMotion))
                        .accessibilityAddTraits(.updatesFrequently)
                }
            }
            .animation(reduceMotion ? .carvisFade : .carvisCard, value: revoked)
            // A revoked row collapses out of "Waiting to join" and lands in Past.
            .animation(reduceMotion ? .carvisFade : .carvisCard, value: store.pending.map(\.id))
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
            .alert("Revoke this invitation?",
                                isPresented: Binding(get: { revoking != nil }, set: { if !$0 { revoking = nil } })) {
                Button("Revoke", role: .destructive) {
                    if let invitation = revoking { Task { await revoke(invitation) } }
                    revoking = nil
                }
                Button("Keep it", role: .cancel) { revoking = nil }
            } message: {
                Text("The code stops working at once. Anyone who has it can no longer join.")
            }
        }
    }

    private func revoke(_ invitation: V1.Invitation) async {
        await store.revoke(invitation)
        guard store.revokeFailed != invitation.id else { return }
        MomentCues.play(.step)
        UIAccessibility.post(notification: .announcement, argument: "Revoked")
        revoked = true
        try? await Task.sleep(for: .seconds(1.6))
        revoked = false
    }

    private var header: some View {
        VStack(alignment: .trailing, spacing: 6) {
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
            } else if store.access.isManager, store.kind.invitationsUnavailableReason != nil {
                Image(systemName: "person.badge.plus")
                    .font(.system(size: 20, weight: .semibold))
                    .foregroundStyle(CarvisColor.muted)
                    .frame(width: 54, height: 54)
                    .background(CarvisColor.surface2, in: Circle())
                    .accessibilityHidden(true)
            }
        }
        // The one reason invitations are not offered, under the disabled invite button (M4).
        if !store.access.canInvite, store.access.isManager, let reason = store.kind.invitationsUnavailableReason {
            Label(reason, systemImage: "lock")
                .font(CarvisType.caption)
                .foregroundStyle(CarvisColor.muted)
                .multilineTextAlignment(.trailing)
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
                Text("No invitations yet.")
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
        // The shop is labelled simulated by the screen's footer, and the compose screen says what an invitation admits
        // to (docs/ios/README.md, "Onboarding demonstration"), so a row carries no tag of its own (G6).
        switch state {
        case .pending:
            "Created \(ManagerTime.short(invitation.createdAt)) · \(InvitationExpiry.text(invitation.expiresAt) ?? "Expires \(ManagerTime.text(invitation.expiresAt))")"
        case .accepted: "Joined \(ManagerTime.text(invitation.acceptedAt))"
        case .revoked: "Revoked \(ManagerTime.text(invitation.revokedAt))"
        case .expired: "Expired \(ManagerTime.text(invitation.expiresAt))"
        case .other: "Created \(ManagerTime.text(invitation.createdAt))"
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
        CarvisRowGroup {
            CarvisRow(icon: "wrench.and.screwdriver", title: "Technician access",
                      detail: store.kind.invitationScope(shopName: store.shopName))
            CarvisRow(icon: "person", title: "One person · Sign-in required")
            CarvisRow(icon: "clock", title: "Lasts 7 days")
            CarvisRow(icon: "hand.raised", title: "You share it", divider: false)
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
        .background(CarvisColor.surface2.opacity(0.7), in: RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous))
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
        Button { dismiss() } label: { Label("Done", systemImage: "checkmark") }
            .buttonStyle(.carvisQuiet)
            .frame(maxWidth: .infinity)
    }

    @ViewBuilder
    private func copyButtons(_ created: V1.CreatedInvitation) -> some View {
        Button { copy(created.link) } label: { Label("Copy link", systemImage: "link") }
            .buttonStyle(.carvisSecondary)
        Button { copy(created.token) } label: { Label("Copy code", systemImage: "doc.on.doc") }
            .buttonStyle(.carvisSecondary)
    }

    /// An invitation admits whoever holds it: it stays on this device (no Universal Clipboard) and leaves the pasteboard
    /// after `InvitationPasteboard.lifetime`.
    private func copy(_ text: String) {
        UIPasteboard.general.setItems([[UTType.plainText.identifier: text]], options: [
            .localOnly: true,
            .expirationDate: Date().addingTimeInterval(InvitationPasteboard.lifetime),
        ])
        withAnimation(.carvisFade) {
            copied = "Copied"
        }
        MomentCues.play(.step)
    }
}

/// How long a copied invitation link or code stays on the pasteboard.
enum InvitationPasteboard {
    static let lifetime: TimeInterval = 10 * 60
}
