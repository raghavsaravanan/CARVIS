import SwiftUI

// MARK: M01 · Set up a shop

/// Creates a shop with the signed-in user as owner (`POST /v1/workspaces`). A simulated shop is the onboarding
/// demonstration: labelled simulated everywhere, its invitations admit only to it, and it never becomes real.
struct CreateShopView: View {
    @State private var store: OnboardingStore
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var simulated = true

    init(session: SessionStore) {
        _store = State(initialValue: OnboardingStore(session: session))
    }

    var body: some View {
        CarvisScreen(simulated: store.create.created?.simulated == true) {
            if let shop = store.create.created {
                created(shop)
            } else {
                form
            }
        }
        .navigationBarTitleDisplayMode(.inline)
        .onAppear { if store.create.created == nil { store.beginCreate() } }
    }

    @ViewBuilder
    private var form: some View {
        CarvisScreenHeader(title: "Set up your shop", subtitle: "Create a shop. You become its owner.")
        ManagerTextField(title: "Shop name, for example Northline Auto", text: $name)
        ManagerSectionTitle(text: "Kind of shop")
        kindOption(true, "Simulated shop (demonstration)",
                   "Rehearse onboarding and invitations with fictional data. Its invitations admit only to it. At most three.")
        kindOption(false, "Real shop", "Your actual shop. It holds real vehicles and jobs and is never simulated.")
        CarvisCard(title: "Your role", detail: "Owner · Manage shop and members", tone: .neutral)
        if let problem = store.create.problem {
            ManagerProblemBanner(problem: problem, retry: nil)
        }
        Button(store.create.isSending ? "Creating…" : (store.create.problem?.isRetryable == true ? "Try again" : "Create shop")) {
            Task { await store.createShop(ShopCreateBody(name: name, simulated: simulated)) }
        }
        .buttonStyle(.carvisPrimary)
        .disabled(ShopCreateBody(name: name, simulated: simulated) == nil || store.create.isSending)
        if ShopCreateBody(name: name, simulated: simulated) == nil {
            Text("A shop name is 1 to 100 characters.").font(CarvisFont.caption).foregroundStyle(CarvisColor.muted)
        }
    }

    private func kindOption(_ value: Bool, _ title: String, _ detail: String) -> some View {
        Button { simulated = value } label: {
            CarvisCard(title: title, detail: detail, status: value ? "Simulated data · Not for repair" : nil, tone: .warning) {
                Image(systemName: simulated == value ? "checkmark.circle.fill" : "circle")
                    .foregroundStyle(simulated == value ? CarvisColor.green : CarvisColor.muted)
                    .accessibilityHidden(true)
            }
        }
        .buttonStyle(.plain)
        .disabled(store.create.isSending)
        .accessibilityAddTraits(simulated == value ? [.isButton, .isSelected] : .isButton)
    }

    // M02 · Connect your tools (read-only; nothing is connected here)

    @ViewBuilder
    private func created(_ shop: V1.Workspace) -> some View {
        CarvisScreenHeader(title: shop.name, subtitle: "Created · You are its owner")
        if let label = ShopKind(shop).label { SimulatedDataLabel(text: label) }
        ManagerSectionTitle(text: "Connect your tools · Optional")
        IntegrationsList(items: store.integrations, problem: store.integrationsProblem) {
            Task { await store.loadIntegrations(shop.id) }
        }
        if store.session.workspaces.contains(where: { $0.id == shop.id }) {
            Button("Open \(shop.name)") {
                store.open(shop.id)
                dismiss()
            }
            .buttonStyle(.carvisPrimary)
        } else {
            WorkspaceListRefresh(session: store.session,
                                 note: "The shop was created, but the workspace list has not shown it yet.")
        }
    }
}

// MARK: Join a shop with an invitation

/// Accepts an invitation from a code or a `carvis://invite/` link, after sign-in, on an explicit tap only.
struct JoinShopView: View {
    @State private var store: OnboardingStore
    @Environment(\.dismiss) private var dismiss
    @State private var code: String

    init(session: SessionStore, code: String = "") {
        _store = State(initialValue: OnboardingStore(session: session))
        _code = State(initialValue: code)
    }

    var body: some View {
        CarvisScreen(simulated: store.joined?.simulated == true) {
            if let shop = store.joined {
                joined(shop)
            } else {
                CarvisScreenHeader(title: "Join a shop", subtitle: "Enter the invitation code or link the shop shared with you.")
                ManagerTextField(title: "Invitation code or carvis://invite link", text: $code, autocapitalize: false)
                if !code.isEmpty && InviteToken.parse(code) == nil {
                    Text("This is not an invitation code. Paste the whole code or link.")
                        .font(CarvisFont.caption).foregroundStyle(CarvisColor.warning)
                }
                CarvisCard(title: "What joining does",
                           detail: "You join that one shop as a technician. An invitation to a simulated shop admits only to that simulated shop.",
                           tone: .neutral)
                if let problem = store.joinProblem {
                    ManagerProblemBanner(problem: problem, retry: nil)
                }
                Button(store.joining ? "Joining…" : "Join shop") { Task { await store.accept(code) } }
                    .buttonStyle(.carvisPrimary)
                    .disabled(InviteToken.parse(code) == nil || store.joining)
            }
        }
        .navigationBarTitleDisplayMode(.inline)
    }

    @ViewBuilder
    private func joined(_ shop: V1.Workspace) -> some View {
        CarvisScreenHeader(title: "You joined \(shop.name)", subtitle: MemberRole.title(shop.role))
        if let label = ShopKind(shop).label {
            SimulatedDataLabel(text: label)
            CarvisCard(title: "Simulated shop only",
                       detail: "This invitation admitted you to \(shop.name) and to no other shop. Its data is simulated; never use it for a repair.",
                       tone: .warning)
        }
        if store.session.workspaces.contains(where: { $0.id == shop.id }) {
            Button("Open \(shop.name)") {
                store.open(shop.id)
                dismiss()
            }
            .buttonStyle(.carvisPrimary)
        } else {
            WorkspaceListRefresh(session: store.session,
                                 note: "Joined, but the workspace list has not shown \(shop.name) yet.")
        }
    }
}

/// The workspace list did not show a shop just created or joined (its read failed): a tap reads it again, and the
/// "Open" button appears once the shop is listed.
private struct WorkspaceListRefresh: View {
    let session: SessionStore
    let note: String
    @State private var refreshing = false
    @State private var failed = false

    var body: some View {
        VStack(alignment: .leading, spacing: CarvisMetrics.tightGap) {
            Text(failed ? "The workspace list could not be read. Check your connection, then try again." : note)
                .font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
            Button(refreshing ? "Refreshing…" : "Refresh workspace list") {
                Task {
                    refreshing = true
                    failed = !(await session.refreshWorkspaces())
                    refreshing = false
                }
            }
            .buttonStyle(.carvisSecondary)
            .disabled(refreshing)
        }
    }
}

/// The two onboarding entry points (Figma M01's "Create workspace" and "Join existing shop"), shown on the workspace
/// picker and in Profile.
struct OnboardingEntryButtons: View {
    let session: SessionStore
    @State private var creating = false
    @State private var joining = false

    var body: some View {
        // Rows, not two more pills: these are the quiet second choices under the workspaces. Both are pushes
        // (Figma M01 draws them in the stack).
        VStack(alignment: .leading, spacing: 0) {
            Button { creating = true } label: {
                CarvisRow(icon: CarvisIcon.shop, title: "Set up a shop", accessory: .chevron)
            }
            .buttonStyle(.carvisRow)
            Button { joining = true } label: {
                CarvisRow(icon: CarvisIcon.join, title: "Join with an invitation", accessory: .chevron, divider: false)
            }
            .buttonStyle(.carvisRow)
        }
        .navigationDestination(isPresented: $creating) { CreateShopView(session: session) }
        #if DEBUG
        .task {
            try? await Task.sleep(for: .seconds(0.7))
            if LabScreens.wants("setupshop") { creating = true }
            if LabScreens.wants("join") { joining = true }
        }
        #endif
        .navigationDestination(isPresented: $joining) { JoinShopView(session: session) }
    }
}

/// An invitation link opened on this device, waiting for the signed-in user to confirm it.
struct PendingInvite: Identifiable, Equatable {
    let token: String
    var id: String { token }
}

// MARK: Job link (M4-13)

/// A `carvis://job/<id>` link opened on this device, waiting for sign-in.
struct PendingJobLink: Identifiable, Equatable {
    let jobID: String
    var id: String { jobID }
}

/// Shows the job a link names, after sign-in, if the signed-in user may read it (`GET /v1/jobs/{id}`). A job of another
/// of the user's shops is opened by switching to that shop on the user's tap; the link grants nothing by itself.
struct JobLinkView: View {
    let session: SessionStore
    let jobID: String
    @Environment(\.dismiss) private var dismiss
    @State private var job: V1.Job?
    @State private var problem: String?

    var body: some View {
        NavigationStack {
            CarvisScreen(simulated: job?.simulated == true) {
                if let job {
                    CarvisScreenHeader(title: job.reference.map { "RO \($0) · \(job.title)" } ?? job.title,
                                       subtitle: job.status.title)
                    if job.simulated {
                        SimulatedDataLabel(text: "Simulated job · not synchronized anywhere")
                    }
                    if let summary = job.completionSummary {
                        CarvisCard(title: "Completion summary", detail: summary, tone: .neutral)
                    }
                    destination(for: job)
                } else if let problem {
                    CarvisScreenHeader(title: "Job link", subtitle: nil)
                    CarvisCard(title: "Cannot open this job", detail: problem, tone: .warning)
                } else {
                    CarvisScreenHeader(title: "Opening the job…", subtitle: nil)
                }
            }
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Close") { dismiss() } } }
            .task { await load() }
        }
    }

    @ViewBuilder
    private func destination(for job: V1.Job) -> some View {
        switch JobLink.destination(jobWorkspaceID: job.workspaceID, selected: session.selectedWorkspaceID,
                                   workspaces: session.workspaces) {
        case .here:
            Text("This job is in the open workspace. Find it on the Jobs tab.")
                .font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
        case .switchTo(let workspaceID, let name):
            Button("Open \(name)") {
                if let shop = session.workspaces.first(where: { $0.id == workspaceID }) { session.select(shop) }
                dismiss()
            }
            .buttonStyle(.carvisPrimary)
        case .notAvailable:
            Text("This job belongs to a shop you are not in.")
                .font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
        }
    }

    private func load() async {
        guard job == nil, problem == nil else { return }
        do {
            job = try await session.client.job(id: jobID)
        } catch let failure as V1.Failure {
            problem = JobLink.problem(failure)
            await session.handle(failure)
        } catch {
            problem = JobLink.problem(.transport)
        }
    }
}
