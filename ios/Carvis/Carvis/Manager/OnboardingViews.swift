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
        FlowHeading(title: "Set up your shop", context: "You become its owner")
        ManagerTextField(title: "Shop name, for example Northline Auto", text: $name)
        CarvisRowGroup(title: "Kind of shop") {
            kindOption(true, "Simulated shop", "Rehearse with fictional data. Its invitations admit only to it. At most three.",
                       icon: CarvisIcon.simulated)
            kindOption(false, "Real shop", "Your actual shop: real vehicles and jobs, never simulated.", icon: CarvisIcon.shop,
                       divider: false)
        }
        CarvisRowGroup(title: "Your role") {
            CarvisRow(icon: "key", title: "Owner", detail: "Manage the shop and its members", divider: false)
        }
        if let problem = store.create.problem {
            ManagerProblemBanner(problem: problem, retry: nil)
        }
        Button {
            Task { await store.createShop(ShopCreateBody(name: name, simulated: simulated)) }
        } label: {
            Label(store.create.isSending ? "Creating…" : (store.create.problem?.isRetryable == true ? "Try again" : "Create shop"),
                  systemImage: CarvisIcon.shop)
        }
        .buttonStyle(.carvisPrimary)
        .disabled(ShopCreateBody(name: name, simulated: simulated) == nil || store.create.isSending)
        if !name.isEmpty && ShopCreateBody(name: name, simulated: simulated) == nil {
            Label("A shop name is 1 to 100 characters.", systemImage: CarvisIcon.attention)
                .font(CarvisType.detail).foregroundStyle(CarvisColor.red)
        }
    }

    private func kindOption(_ value: Bool, _ title: String, _ detail: String, icon: String, divider: Bool = true) -> some View {
        Button { withAnimation(.carvisStatus) { simulated = value } } label: {
            CarvisRow(icon: icon, title: title, detail: detail, status: value ? "Simulated data · Not for repair" : nil,
                      tone: .neutral, accessory: .selected(simulated == value), divider: divider)
        }
        .buttonStyle(.carvisRow)
        .disabled(store.create.isSending)
        .sensoryFeedback(.selection, trigger: simulated)
    }

    // M02 · Connect your tools (read-only; nothing is connected here)

    @ViewBuilder
    private func created(_ shop: V1.Workspace) -> some View {
        CarvisMoment(title: shop.name, detail: "Created · You are its owner", symbol: CarvisIcon.shop)
            .padding(.top, CarvisSpace.l)
        if let label = ShopKind(shop).label { SimulatedDataLabel(text: label) }
        CarvisSectionHeader(title: "Connect your tools · Optional")
        IntegrationsList(items: store.integrations, problem: store.integrationsProblem) {
            Task { await store.loadIntegrations(shop.id) }
        }
        if store.session.workspaces.contains(where: { $0.id == shop.id }) {
            Button {
                store.open(shop.id)
                dismiss()
            } label: { Label("Open \(shop.name)", systemImage: "arrow.right") }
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
                FlowHeading(title: "Join a shop", context: "With the invitation the shop shared")
                ManagerTextField(title: "Invitation code or carvis://invite link", text: $code, autocapitalize: false)
                if !code.isEmpty && InviteToken.parse(code) == nil {
                    Label("Not an invitation code. Paste the whole code or link.", systemImage: CarvisIcon.attention)
                        .font(CarvisType.detail).foregroundStyle(CarvisColor.red)
                }
                CarvisRowGroup(title: "Joining") {
                    CarvisRow(icon: "wrench.and.screwdriver", title: "As a technician", detail: "In that one shop only")
                    CarvisRow(icon: CarvisIcon.simulated, title: "Simulated shops stay simulated",
                              detail: "An invitation to one admits only to it", divider: false)
                }
                if let problem = store.joinProblem {
                    ManagerProblemBanner(problem: problem, retry: nil)
                }
                Button { Task { await store.accept(code) } } label: {
                    Label(store.joining ? "Joining…" : "Join shop", systemImage: CarvisIcon.join)
                }
                .buttonStyle(.carvisPrimary)
                .disabled(InviteToken.parse(code) == nil || store.joining)
            }
        }
        .navigationBarTitleDisplayMode(.inline)
    }

    @ViewBuilder
    private func joined(_ shop: V1.Workspace) -> some View {
        CarvisMoment(title: "You joined \(shop.name)", detail: MemberRole.title(shop.role), symbol: "person.badge.plus")
            .padding(.top, CarvisSpace.l)
        if let label = ShopKind(shop).label {
            SimulatedDataLabel(text: label)
            CarvisNotice(kind: .info,
                         message: "This invitation admitted you to \(shop.name) only. Its data is simulated; never use it for a repair.")
        }
        if store.session.workspaces.contains(where: { $0.id == shop.id }) {
            Button {
                store.open(shop.id)
                dismiss()
            } label: { Label("Open \(shop.name)", systemImage: "arrow.right") }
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

/// Shows the job a link names, after sign-in, if the signed-in user may read it (`GET /v1/jobs/{id}`). A job of the open
/// workspace opens straight into its screen; a job of another of the user's shops opens after the user's tap switches to
/// that shop. The link grants nothing by itself.
struct JobLinkView: View {
    let session: SessionStore
    let jobID: String
    /// Pushes the job in the Workspace tab (the sheet closes first).
    var open: ((V1.Job) -> Void)?
    @Environment(\.dismiss) private var dismiss
    @State private var job: V1.Job?
    @State private var problem: String?

    var body: some View {
        NavigationStack {
            CarvisScreen(simulated: job?.simulated == true) {
                if let job {
                    FlowHeading(title: job.title, context: job.roLabel)
                    CarvisStatusChip(text: job.status.title, tone: job.status == .completed ? .positive : .neutral)
                    if let summary = job.completionSummary {
                        CarvisQuote(text: summary, byline: "Completion summary")
                    }
                    destination(for: job)
                } else if let problem {
                    CarvisStateView(kind: .error, title: "Can't open this job", message: problem, icon: "link")
                } else {
                    VStack(spacing: CarvisSpace.m) {
                        CarvisIconBadge(symbol: "link", size: 64, tint: CarvisColor.petrol, fill: CarvisColor.petrol.opacity(0.12))
                            .symbolEffect(.pulse, options: .repeating)
                        Text("Opening the job")
                            .font(CarvisType.title3)
                            .foregroundStyle(CarvisColor.text)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.top, CarvisSpace.xxl)
                    .accessibilityElement(children: .combine)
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
            Button { openHere(job) } label: { Label("Open job", systemImage: "arrow.right") }
                .buttonStyle(.carvisPrimary)
        case .switchTo(let workspaceID, let name):
            Text("This job is in \(name).")
                .font(CarvisType.detail).foregroundStyle(CarvisColor.muted)
            Button {
                if let shop = session.workspaces.first(where: { $0.id == workspaceID }) { session.select(shop) }
                openHere(job)
            } label: { Label("Switch to \(name)", systemImage: CarvisIcon.switchView) }
            .buttonStyle(.carvisPrimary)
        case .notAvailable:
            CarvisRow(icon: "lock", title: "Not in your shops", detail: "This job belongs to a shop you are not in.",
                      divider: false)
        }
    }

    private func openHere(_ job: V1.Job) {
        dismiss()
        open?(job)
    }

    private func load() async {
        guard job == nil, problem == nil else { return }
        do {
            let loaded = try await session.client.job(id: jobID)
            job = loaded
            // The open workspace's own job: straight into it, the way a tap on its row would.
            if open != nil, case .here = JobLink.destination(jobWorkspaceID: loaded.workspaceID,
                                                             selected: session.selectedWorkspaceID,
                                                             workspaces: session.workspaces) {
                openHere(loaded)
            }
        } catch let failure as V1.Failure {
            problem = JobLink.problem(failure)
            await session.handle(failure)
        } catch {
            problem = JobLink.problem(.transport)
        }
    }
}
