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
            CarvisScreenHeader(title: "Privacy & data")
            VStack(alignment: .leading, spacing: 0) {
                RetentionRow(title: "Transcript text", detail: "Kept up to 90 days; then metadata only.")
                RetentionRow(title: "Raw audio", detail: "Not stored by CARVIS.")
                RetentionRow(title: "Feedback comments", detail: "Up to 90 days; feedback itself until you delete it.", last: true)
            }
            .padding(.horizontal, 16)
            .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous))
            Text("Your account")
                .font(CarvisFont.cardTitle)
                .accessibilityAddTraits(.isHeader)
            Text("Request a copy of the data CARVIS holds about you, or schedule deletion.")
                .font(CarvisFont.detail)
                .foregroundStyle(CarvisColor.muted)
            NavigationLink("Export my data") { ExportView(store: store) }
                .buttonStyle(.carvisSecondary)
            NavigationLink("Delete account") { DeleteAccountView(store: store) }
                .buttonStyle(.carvisDestructive)
        }
        .navigationTitle("Privacy & data")
        .navigationBarTitleDisplayMode(.inline)
    }
}

private struct RetentionRow: View {
    let title: String
    let detail: String
    var last = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(CarvisFont.cardTitle)
            Text(detail).font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 12)
        .overlay(alignment: .bottom) {
            if !last { Rectangle().fill(CarvisColor.line).frame(height: 1) }
        }
        .accessibilityElement(children: .combine)
    }
}

/// The export (X05, X06): `GET /v1/me/export`, waited for up to 5 minutes, shared from memory only.
private struct ExportView: View {
    let store: AccountLifecycleStore

    var body: some View {
        CarvisScreen {
            switch store.export.phase {
            case .idle:
                CarvisScreenHeader(title: "Export my data",
                                   subtitle: "One JSON file of everything CARVIS holds about you. It contains personal data.")
                Text("Preparing it can take up to 5 minutes. Keep CARVIS open meanwhile.")
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
                Button("Prepare export") { store.startExport() }
                    .buttonStyle(.carvisPrimary)
            case .preparing:
                CarvisScreenHeader(title: "Preparing your export",
                                   subtitle: "CARVIS is collecting the data it holds about you. This can take a few minutes.")
                ProgressView("Please wait").frame(maxWidth: .infinity)
                Text("No partial export will be shared.")
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
                Button("Cancel") { store.clearExport() }
                    .buttonStyle(.carvisSecondary)
            case .ready(let data):
                CarvisScreenHeader(title: "Your export is ready")
                CarvisCard(title: "CARVIS account data", detail: "JSON · Contains personal data", status: byteCount(data),
                           tone: .neutral)
                ShareLink(item: ExportFile(data: data), preview: SharePreview("CARVIS account data")) {
                    Text("Save or share file")
                }
                .buttonStyle(.carvisPrimary)
                Text("Keep this file somewhere private. CARVIS does not keep a copy on this iPhone.")
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
                Button("Done") { store.clearExport() }
                    .buttonStyle(.carvisSecondary)
            case .failed(let problem):
                CarvisScreenHeader(title: "Export my data")
                CarvisCard(title: "Not exported", detail: problem.message, tone: .negative)
                if problem.isRetryable {
                    Button("Try again") { store.startExport() }
                        .buttonStyle(.carvisPrimary)
                }
            }
        }
        .navigationTitle("Export")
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

    var body: some View {
        CarvisScreen {
            CarvisScreenHeader(title: "Delete your account?",
                               subtitle: "You have 30 days to restore your account before deletion completes.")
            CarvisCard(title: "What happens",
                       detail: "Your open conversation ends now, and CARVIS signs you out of everything but the deletion "
                           + "status. Your personal content is purged after 30 days; limited pseudonymous security records "
                           + "may remain. If you are the only owner of a shop that others use, make one of them an owner first.",
                       tone: .neutral)
            Text("Type \(AccountPath.deletionWord) to confirm.")
                .font(CarvisFont.cardTitle)
            TextField(AccountPath.deletionWord, text: $typed)
                .font(CarvisFont.body)
                .textInputAutocapitalization(.characters)
                .autocorrectionDisabled()
                .padding(.horizontal, 16)
                .frame(minHeight: CarvisMetrics.control)
                .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
                .disabled(store.deletion.isSending)
                .accessibilityLabel("Type \(AccountPath.deletionWord) to confirm")
            if case .failed(let problem) = store.deletion.phase {
                CarvisCard(title: problem.title("Not scheduled"), detail: problem.message, tone: .negative)
                if case .nameOwner(let id) = problem.next, let shop = store.shop(id: id) {
                    NavigationLink("Make another owner of \(shop.name)") {
                        ShopOwnersView(session: store.session, workspaceID: shop.id, shopName: shop.name)
                    }
                    .buttonStyle(.carvisSecondary)
                } else if case .nameOwner = problem.next {
                    Text("Open that shop's workspace, then Profile, Shop owners.")
                        .font(CarvisFont.detail)
                        .foregroundStyle(CarvisColor.muted)
                }
            }
            Button(store.deletion.isSending ? "Scheduling…" : "Schedule deletion") {
                Task { await store.scheduleDeletion(confirmation: typed) }
            }
            .buttonStyle(.carvisDestructive)
            .disabled(!store.deletion.canSubmit(typed))
            Button("Keep my account") { dismiss() }
                .buttonStyle(.carvisSecondary)
                .disabled(store.deletion.isSending)
        }
        .navigationTitle("Delete account")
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
                    CarvisStatusLine(text: dateLine(status), tone: status.phase == .ended ? .negative : .neutral)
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
        return "Your account is inactive until then."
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
            CarvisScreenHeader(title: "Shop owners", subtitle: model.shopName)
            Text("An owner can make another active member an owner. It takes effect at once and does not remove your own role.")
                .font(CarvisFont.detail)
                .foregroundStyle(CarvisColor.muted)
            if let problem = model.problem {
                CarvisCard(title: "Not loaded", detail: problem.message, tone: .negative)
                if problem.isRetryable {
                    Button("Try again") { Task { await model.reload() } }.buttonStyle(.carvisPrimary)
                }
            }
            if !model.loaded && model.loading {
                ProgressView("Loading members").frame(maxWidth: .infinity)
            }
            promotionOutcome
            if model.loaded {
                ForEach(model.owners) { member in
                    CarvisCard(title: member.name, detail: member.email, status: "Owner", tone: .neutral)
                }
                let eligible = model.others.filter { model.promotion.eligible($0) }
                if eligible.isEmpty {
                    CarvisCard(title: "No eligible member",
                               detail: "There is no other active member to make an owner.", tone: .neutral)
                }
                ForEach(eligible) { member in
                    CarvisCard(title: member.name, detail: member.email, status: WorkspaceRoleText.title(member.role),
                               tone: .neutral) {
                        Button("Make owner") { model.choose(member) }
                            .buttonStyle(.carvisSecondary)
                            .frame(maxWidth: 140)
                            .disabled(model.promotion.isSending)
                            .accessibilityLabel("Make \(member.name) an owner")
                    }
                }
            }
        }
        .navigationTitle("Shop owners")
        .navigationBarTitleDisplayMode(.inline)
        .task { await model.reload() }
        .refreshable { await model.reload() }
        .onDisappear { model.close() }
        .confirmationDialog(confirmTitle, isPresented: confirming, titleVisibility: .visible, presenting: confirmingMember) { member in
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
            ProgressView("Making \(member.name) an owner").frame(maxWidth: .infinity)
        case .named(let member):
            CarvisCard(title: "\(member.name) is now an owner", detail: model.shopName, status: "Owner", tone: .positive)
        case .failed(_, let problem):
            CarvisCard(title: problem.title("Not changed"), detail: problem.message, tone: .negative)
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
