import SwiftUI
import UniformTypeIdentifiers

/// Privacy & data (P12privacy): what CARVIS keeps, the export, and scheduling deletion. Reached from Profile.
struct PrivacyDataView: View {
    let session: SessionStore
    @State private var store: AccountLifecycleStore

    init(session: SessionStore) {
        self.session = session
        _store = State(initialValue: AccountLifecycleStore(session: session))
    }

    var body: some View {
        CarvisScreen {
            FlowHeading(title: "Privacy & data")
            CarvisRowGroup(title: "What CARVIS keeps") {
                CarvisRow(icon: "text.quote", title: "Transcript text", detail: "Up to 90 days, then metadata only")
                CarvisRow(icon: "waveform.slash", title: "Raw audio", detail: "Not stored by CARVIS")
                CarvisRow(icon: "bubble.left", title: "Feedback comments",
                          detail: "Up to 90 days; the feedback itself until you delete it", divider: false)
            }
            CarvisRowGroup(title: "Your data") {
                NavigationLink { ExportView(store: store) } label: {
                    CarvisRow(icon: "square.and.arrow.down", title: "Export my data",
                              detail: "One file of everything CARVIS holds about you", accessory: .chevron, divider: false)
                }
                .buttonStyle(.carvisRow)
            }
            CarvisRowGroup(title: "Delete") {
                NavigationLink { DeleteAccountView(store: store) } label: {
                    CarvisRow(icon: "trash", title: "Delete account", detail: "30 days to change your mind",
                              accessory: .chevron, divider: false, titleColor: CarvisColor.red)
                }
                .buttonStyle(.carvisRow)
                .accessibilityIdentifier("deleteAccount")
            }
            .padding(.top, CarvisSpace.m)
        }
        .navigationBarTitleDisplayMode(.inline)
    }
}

/// The export (X05, X06): `GET /v1/me/export`, waited for up to 5 minutes, shared from memory only.
private struct ExportView: View {
    let store: AccountLifecycleStore

    @Environment(\.dismiss) private var dismiss

    var body: some View {
        CarvisScreen {
            switch store.export.phase {
            case .idle:
                FlowHeading(title: "Export my data")
                CarvisRowGroup {
                    CarvisRow(icon: "doc.text", title: "One JSON file", detail: "Everything CARVIS holds about you")
                    CarvisRow(icon: "person.crop.circle", title: "Contains personal data", detail: "Keep it somewhere private")
                    CarvisRow(icon: "clock", title: "Up to 5 minutes", detail: "Keep CARVIS open meanwhile", divider: false)
                }
                Button { store.startExport() } label: { Label("Prepare export", systemImage: "square.and.arrow.down") }
                    .buttonStyle(.carvisPrimary)
            case .preparing:
                VStack(spacing: CarvisSpace.m) {
                    CarvisIconBadge(symbol: "doc.text.magnifyingglass", size: 72, tint: CarvisColor.petrol,
                                    fill: CarvisColor.petrol.opacity(0.12))
                        .symbolEffect(.pulse, options: .repeating)
                    Text("Preparing your export")
                        .font(CarvisType.title3)
                        .foregroundStyle(CarvisColor.text)
                        .accessibilityAddTraits(.isHeader)
                    Text("This can take a few minutes. Nothing partial is shared.")
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.muted)
                        .multilineTextAlignment(.center)
                }
                .frame(maxWidth: .infinity)
                .padding(.top, CarvisSpace.xl)
                Button("Cancel") { store.clearExport() }
                    .buttonStyle(.carvisSecondary)
            case .ready(let data):
                CarvisMoment(title: "Export ready", detail: "JSON · \(byteCount(data)) · Contains personal data",
                             symbol: "doc.text")
                    .padding(.top, CarvisSpace.l)
                ShareLink(item: ExportFile(data: data), preview: SharePreview("CARVIS account data")) {
                    Label("Save or share file", systemImage: "square.and.arrow.up")
                }
                .buttonStyle(.carvisPrimary)
                Text("CARVIS keeps no copy on this iPhone.")
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
                    .frame(maxWidth: .infinity)
                Button("Done") { store.clearExport(); dismiss() }
                    .buttonStyle(.carvisSecondary)
            case .failed(let problem):
                FlowHeading(title: "Export my data")
                CarvisNotice(kind: .error, message: "Not exported. \(problem.message)",
                             actionTitle: problem.isRetryable ? "Try again" : nil, actionIcon: CarvisIcon.retry,
                             action: problem.isRetryable ? { store.startExport() } : nil)
            }
        }
        .animation(.carvisCard, value: store.export.isPreparing)
        .navigationBarTitleDisplayMode(.inline)
        .onDisappear { store.clearExport() }
    }

    private func byteCount(_ data: Data) -> String {
        ByteCountFormatter.string(fromByteCount: Int64(data.count), countStyle: .file)
    }
}

/// The export as a file for the share sheet, from memory; the app writes no copy of its own.
private struct ExportFile: Transferable {
    let data: Data

    static var transferRepresentation: some TransferRepresentation {
        DataRepresentation(exportedContentType: .json) { $0.data }
            .suggestedFileName(ExportDocument.fileName)
    }
}

/// Scheduling deletion (P12delete): the consequences, then the typed word, then one `DELETE /v1/me`.
private struct DeleteAccountView: View {
    let store: AccountLifecycleStore
    @Environment(\.dismiss) private var dismiss
    @State private var typed = ""

    @FocusState private var focused: Bool

    var body: some View {
        CarvisScreen {
            CarvisIconBadge(symbol: "trash", size: 52, tint: CarvisColor.red, fill: CarvisColor.red.opacity(0.1))
            FlowHeading(title: "Delete your account?")
            CarvisRowGroup {
                CarvisRow(icon: "calendar.badge.clock", title: "30 days to restore",
                          detail: "Sign in within 30 days to keep everything")
                CarvisRow(icon: CarvisIcon.signOut, title: "Signed out now",
                          detail: "Your open conversation ends. Only the deletion status stays.")
                CarvisRow(icon: "trash", title: "Personal content purged",
                          detail: "Some security logs are kept without your name")
                CarvisRow(icon: "key", title: "Shops you own",
                          detail: "If others use a shop only you own, make one of them an owner first", divider: false)
            }
            VStack(alignment: .leading, spacing: CarvisSpace.xs) {
                Text("Type \(AccountPath.deletionWord) to confirm")
                    .font(CarvisType.label)
                    .foregroundStyle(CarvisColor.muted)
                TextField(AccountPath.deletionWord, text: $typed)
                    .font(.system(size: 19, weight: .semibold, design: .monospaced))
                    .textInputAutocapitalization(.characters)
                    .autocorrectionDisabled()
                    .focused($focused)
                    .submitLabel(.done)
                    .onSubmit { focused = false }   // the keyboard steps aside; the button below stays the only action
                    .carvisField(focused: focused)
                    .disabled(store.deletion.isSending)
                    .accessibilityLabel("Type \(AccountPath.deletionWord) to confirm")
            }
            if case .failed(let problem) = store.deletion.phase {
                CarvisNotice(kind: .error, message: "\(problem.title("Not scheduled")). \(problem.message)")
                if case .nameOwner(let id) = problem.next, let shop = store.shop(id: id) {
                    NavigationLink {
                        ShopOwnersView(session: store.session, workspaceID: shop.id, shopName: shop.name)
                    } label: {
                        CarvisRow(icon: "key", title: "Make another owner of \(shop.name)", accessory: .chevron, divider: false)
                    }
                    .buttonStyle(.carvisRow)
                } else if case .nameOwner = problem.next {
                    Text("Open that shop's workspace, then Profile, Shop owners.")
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.muted)
                }
            }
            Button { Task { await store.scheduleDeletion(confirmation: typed) } } label: {
                Label(store.deletion.isSending ? "Scheduling…" : "Schedule deletion", systemImage: "trash")
            }
            .buttonStyle(.carvisDestructive)
            .disabled(!store.deletion.canSubmit(typed))
            .accessibilityIdentifier("scheduleDeletion")
            Button("Keep my account") { dismiss() }
                .buttonStyle(.carvisSecondary)
                .disabled(store.deletion.isSending)
        }
        .navigationBarTitleDisplayMode(.inline)
        .navigationBarBackButtonHidden(store.deletion.isSending)
        .onAppear { store.resetDeletion() }
    }
}

/// The deletion status (P12restore), shown instead of every other screen while the account is being deleted, also when
/// a request answered 401 and `GET /v1/me/deletion` says so.
struct DeletionStatusView: View {
    let store: SessionStore
    @State private var confirmSignOut = false

    var body: some View {
        if let status = store.deletionStatus {
            NavigationStack {
                CarvisScreen {
                    CarvisIconBadge(symbol: status.phase == .ended ? CarvisIcon.error : "calendar.badge.clock", size: 52,
                                    tint: status.phase == .ended ? CarvisColor.red : CarvisColor.text)
                        .padding(.top, 28)
                        .carvisArrival(0)
                    CarvisScreenHeader(title: status.phase == .ended ? "Can’t be restored" : "Deletion scheduled",
                                       subtitle: subtitle(status))
                        .carvisArrival(1)
                    if let days = status.daysLeft(now: Date()), status.phase != .ended {
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            CarvisRollingNumber(value: days, font: CarvisType.numeral(44, relativeTo: .largeTitle))
                            Text(days == 1 ? "day left to restore" : "days left to restore")
                                .font(CarvisType.detail)
                                .foregroundStyle(CarvisColor.muted)
                        }
                        .accessibilityElement(children: .combine)
                        .carvisArrival(2)
                    }
                    // The date first (in the subtitle), then what it means (A5).
                    CarvisStatusLine(text: status.phase == .ended ? dateLine(status) : "Inactive until then",
                                     tone: status.phase == .ended ? .negative : .neutral)
                        .carvisArrival(2)
                    if let problem = status.problem {
                        CarvisStatusLine(text: "\(problem.title("Not restored")). \(problem.message)", tone: .negative)
                    }
                    if status.canRestore || status.isBusy {
                        Button {
                            Task { await store.restoreAccount() }
                        } label: {
                            Label(status.phase == .restoring ? "Restoring" : "Restore account", systemImage: CarvisIcon.retry)
                        }
                        .buttonStyle(.carvisPrimary)
                        .disabled(!status.canRestore)
                        .accessibilityHint("Cancels the deletion and keeps your account")
                        .padding(.top, CarvisSpace.s)
                        Button(status.phase == .refreshing ? "Checking" : "Check status") {
                            Task { await store.refreshDeletion() }
                        }
                        .buttonStyle(.carvisSecondary)
                        .disabled(!status.canRestore)
                    }
                    Button { confirmSignOut = true } label: { Label("Sign out", systemImage: CarvisIcon.signOut) }
                        .buttonStyle(.carvisQuiet)
                        .disabled(status.isBusy)
                        .confirmationDialog("Sign out of CARVIS?", isPresented: $confirmSignOut, titleVisibility: .visible) {
                            Button("Sign out", role: .destructive) { Task { await store.signOut() } }
                        } message: {
                            Text("The deletion stays scheduled. Sign in again within the grace period to restore the account.")
                        }
                }
                .toolbar(.hidden, for: .navigationBar)
            }
        }
    }

    private func subtitle(_ status: DeletionStatusMachine) -> String {
        if status.phase == .ended { return "The restore period is over. Sign out to finish." }
        return dateLine(status)
    }

    private func dateLine(_ status: DeletionStatusMachine) -> String {
        guard let date = status.deleteAfter else { return "The server did not send a deletion date." }
        return "Deleted after \(date.formatted(date: .long, time: .shortened))"
    }
}

/// A shop's owners (X07, X08): its active members; an owner may make another member an owner after confirming that
/// exact person. Nobody's role is taken away; this is how ownership passes on before an owner leaves.
struct ShopOwnersView: View {
    @State private var model: ShopOwnersModel

    init(session: SessionStore, workspaceID: String, shopName: String) {
        _model = State(initialValue: ShopOwnersModel(session: session, workspaceID: workspaceID, shopName: shopName))
    }

    var body: some View {
        CarvisScreen {
            FlowHeading(title: "Shop owners", context: model.shopName)
            Text("Takes effect at once. You stay an owner.")
                .font(CarvisType.detail)
                .foregroundStyle(CarvisColor.muted)
            if let problem = model.problem {
                CarvisNotice(kind: .error, message: "Not loaded. \(problem.message)",
                             actionTitle: problem.isRetryable ? "Try again" : nil, actionIcon: CarvisIcon.retry,
                             action: problem.isRetryable ? { Task { await model.reload() } } : nil)
            }
            if !model.loaded && model.loading {
                CarvisSkeleton(rows: 3)
            }
            promotionOutcome
            if model.loaded {
                CarvisRowGroup(title: "Owners") {
                    ForEach(Array(model.owners.enumerated()), id: \.element.id) { index, member in
                        OwnerRow(member: member, divider: index < model.owners.count - 1) {
                            CarvisStatusChip(text: "Owner", icon: "key", tone: .neutral)
                        }
                    }
                }
                let eligible = model.others.filter { model.promotion.eligible($0) }
                CarvisRowGroup(title: "Others in the shop") {
                    if eligible.isEmpty {
                        CarvisRow(icon: "person.2.slash", title: "No other active member", divider: false)
                    }
                    ForEach(Array(eligible.enumerated()), id: \.element.id) { index, member in
                        OwnerRow(member: member, divider: index < eligible.count - 1) {
                            // A trailing text action, not a heavy pill per row (M5).
                            Button("Make owner") { model.choose(member) }
                                .font(CarvisFont.ui(15, weight: .semibold, relativeTo: .subheadline))
                                .foregroundStyle(CarvisColor.petrol)
                                .frame(minHeight: 44)
                                .contentShape(Rectangle())
                                .buttonStyle(.carvisObject)
                                .fixedSize()
                                .disabled(model.promotion.isSending)
                                .accessibilityLabel("Make \(member.name) an owner")
                        }
                    }
                }
            }
        }
        .navigationBarTitleDisplayMode(.inline)
        .task { await model.reload() }
        .refreshable { await model.reload() }
        .onDisappear { model.close() }
        .alert(confirmTitle, isPresented: confirming, presenting: confirmingMember) { member in
            Button("Confirm new owner") { Task { await model.confirm(member.userID) } }
            Button("Cancel", role: .cancel) { model.cancelPromotion() }
        } message: { _ in
            Text("This gives owner permissions to an active member of \(model.shopName), at once. It does not remove your own role.")
        }
    }

    @ViewBuilder
    private var promotionOutcome: some View {
        switch model.promotion.phase {
        case .sending(let member):
            CarvisNotice(kind: .info, message: "Making \(member.name) an owner…")
        case .named(let member):
            CarvisMoment(title: "\(member.name) is now an owner", detail: model.shopName, symbol: "key")
        case .failed(_, let problem):
            CarvisNotice(kind: .error, message: "\(problem.title("Not changed")). \(problem.message)")
        case .idle, .confirming:
            EmptyView()
        }
    }

    private var confirmingMember: V1.Member? {
        if case .confirming(let member) = model.promotion.phase { member } else { nil }
    }

    private var confirmTitle: String { "Make \(confirmingMember?.name ?? "this member") an owner?" }

    private var confirming: Binding<Bool> {
        Binding(get: { confirmingMember != nil }, set: { if !$0 { model.cancelPromotion() } })
    }
}

/// A member on the Shop owners screen: initials, name, email, and what can be done.
private struct OwnerRow<Trailing: View>: View {
    let member: V1.Member
    var divider = true
    @ViewBuilder var trailing: () -> Trailing

    var body: some View {
        HStack(spacing: CarvisSpace.m) {
            CarvisAvatar(name: TeamRoster.name(member), size: 40)
            VStack(alignment: .leading, spacing: 2) {
                Text(TeamRoster.name(member)).font(CarvisType.headline).foregroundStyle(CarvisColor.text)
                // The email only tells people apart when there is no name (M5).
                if let email = member.email, (member.displayName ?? "").trimmingCharacters(in: .whitespaces).isEmpty {
                    Text(email)
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.muted)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
            }
            Spacer(minLength: CarvisSpace.xs)
            trailing()
        }
        .padding(.vertical, 11)
        .frame(minHeight: 60)
        .overlay(alignment: .bottom) {
            if divider { Rectangle().fill(CarvisColor.line.opacity(0.7)).frame(height: 0.5).padding(.leading, 56) }
        }
    }
}

/// Role names as the app shows them.
enum WorkspaceRoleText {
    static func title(_ role: String) -> String {
        switch role {
        case "owner": "Owner"
        case "admin": "Manager"
        case "member": "Technician"
        default: role.capitalized
        }
    }
}

/// P4 · After a restore, Home's first appearance says "Restored" once: a quiet capsule that rises, holds and leaves,
/// with the saved cue. Reduce Motion: it fades.
struct RestoredMoment: ViewModifier {
    let restoredAt: Date?
    @State private var showing = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    /// The restore already announced, so a later return to Home says nothing.
    @MainActor private static var announced: Date?

    func body(content: Content) -> some View {
        content
            .overlay(alignment: .top) {
                if showing {
                    Label("Restored", systemImage: "checkmark.circle.fill")
                        .font(CarvisFont.ui(15, weight: .semibold, relativeTo: .subheadline))
                        .foregroundStyle(CarvisColor.white)
                        .padding(.horizontal, 18)
                        .frame(minHeight: 44)
                        .background(CarvisColor.green, in: Capsule())
                        .padding(.top, 8)
                        .transition(reduceMotion ? .opacity : .move(edge: .top).combined(with: .opacity))
                }
            }
            .animation(reduceMotion ? .carvisFade : .carvisCard, value: showing)
            .task(id: restoredAt) {
                guard let restoredAt, Self.announced != restoredAt, Date().timeIntervalSince(restoredAt) < 120 else { return }
                Self.announced = restoredAt
                try? await Task.sleep(for: .seconds(0.6))
                MomentCues.play(.saved)
                UIAccessibility.post(notification: .announcement, argument: "Account restored")
                showing = true
                try? await Task.sleep(for: .seconds(2.4))
                showing = false
            }
    }
}
