import SwiftUI

/// Sign-in, workspace choice and the coverage disclosure (Figma P01, P02, P02b; roadmap 15, M4-3).
/// Shown until a signed-in user has a workspace and has read what CARVIS covers there.
struct AccessFlowView: View {
    let store: SessionStore

    var body: some View {
        Group {
            if store.deletionStatus != nil {
                // M4-7: an account being deleted sees its status and restore, nothing else.
                DeletionStatusView(store: store)
            } else {
                phase
            }
        }
        .background(CarvisColor.background.ignoresSafeArea())
        .tint(CarvisColor.text)
        .foregroundStyle(CarvisColor.text)
    }

    @ViewBuilder
    private var phase: some View {
        Group {
            switch store.phase {
            case .restoring, .loadingAccount:
                AccessLoadingView()
            case .signedIn where store.needsWorkspaceChoice:
                WorkspacePickerView(store: store)
            case .signedIn:
                CoverageDisclosureView(store: store)
            default:
                SignInView(store: store)
            }
        }
    }
}

private struct AccessLoadingView: View {
    var body: some View {
        VStack(spacing: 24) {
            Spacer()
            CarvisDial(state: .ready, size: 180)
                .accessibilityHidden(true)
            ProgressView("Opening CARVIS")
                .font(CarvisFont.detail)
                .foregroundStyle(CarvisColor.muted)
            Spacer()
        }
        .frame(maxWidth: .infinity)
    }
}

// MARK: P01 · Welcome / sign in

/// Email sign-in, by link (PKCE) or code. Accounts are provisioned (the issuer never creates users here), so an
/// unknown address is told plainly to check it. Sign in with Apple appears only when the build enables it
/// (it needs the Apple Developer Program, an external dependency).
struct SignInView: View {
    let store: SessionStore
    @State private var email = ""
    @State private var code = ""
    @FocusState private var focus: Field?

    private enum Field { case email, code }

    var body: some View {
        ScrollView {
            VStack(spacing: 0) {
                Image("CarvisWordmark")
                    .resizable()
                    .renderingMode(.template)
                    .scaledToFit()
                    .frame(width: 180)
                    .foregroundStyle(CarvisColor.text)
                    .padding(.top, 32)
                    .accessibilityLabel("CARVIS")
                CarvisDial(state: .ready, size: 190)
                    .padding(.vertical, 36)
                    .accessibilityHidden(true)
                Text("Expertise, within reach.")
                    .font(CarvisFont.heading(28, relativeTo: .largeTitle))
                    .multilineTextAlignment(.center)
                    .accessibilityAddTraits(.isHeader)
                Text("Vehicle-specific answers, right when you need them.")
                    .font(CarvisFont.body)
                    .foregroundStyle(CarvisColor.muted)
                    .multilineTextAlignment(.center)
                    .padding(.top, 10)
                form
                    .padding(.top, 32)
            }
            .padding(.horizontal, CarvisMetrics.inset)
            .padding(.bottom, 24)
        }
        .scrollDismissesKeyboard(.interactively)
    }

    @ViewBuilder
    private var form: some View {
        switch store.phase {
        case .awaitingCode(let address, let message):
            codeEntry(address: address, message: message)
                .onAppear { focus = .code }
        case .verifying(let address):
            codeEntry(address: address, message: nil)
        default:
            emailEntry
        }
    }

    private var emailEntry: some View {
        VStack(spacing: CarvisMetrics.tightGap) {
            if case .signedOut(let message?) = store.phase {
                StatusLine(text: message, tone: .negative)
            }
            CarvisTextField(title: "Work email", text: $email)
                .textContentType(.username)
                .keyboardType(.emailAddress)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .submitLabel(.send)
                .focused($focus, equals: .email)
                .onSubmit(sendCode)
            Button(isSending ? "Sending…" : "Email me a sign-in link", action: sendCode)
                .buttonStyle(.carvisPrimary)
                .disabled(!SupabaseAuth.isPlausibleEmail(email) || isSending)
            if store.canRetryAccount {
                Button("Try again") { Task { await store.retryAccount() } }
                    .buttonStyle(.carvisSecondary)
            }
            if store.appleSignInEnabled {
                AppleSignInButton(store: store)
            }
            Text("CARVIS accounts are set up by your shop or by CARVIS.")
                .font(CarvisFont.caption)
                .foregroundStyle(CarvisColor.muted)
                .multilineTextAlignment(.center)
        }
    }

    private func codeEntry(address: String, message: String?) -> some View {
        VStack(spacing: CarvisMetrics.tightGap) {
            Text("Open the sign-in link sent to \(address) on this iPhone, or enter the code if the email has one.")
                .font(CarvisFont.detail)
                .foregroundStyle(CarvisColor.muted)
                .frame(maxWidth: .infinity, alignment: .leading)
            if let message {
                StatusLine(text: message, tone: .negative)
            }
            CarvisTextField(title: "Sign-in code", text: $code)
                .textContentType(.oneTimeCode)
                .keyboardType(.numberPad)
                .font(CarvisFont.value(22, relativeTo: .title2))
                .focused($focus, equals: .code)
            Button(isVerifying ? "Checking…" : "Sign in") {
                Task { await store.verify(code: code) }
            }
            .buttonStyle(.carvisPrimary)
            .disabled(SupabaseAuth.normalizedCode(code) == nil || isVerifying)
            HStack {
                Button("Use another email") {
                    code = ""
                    store.changeEmail()
                }
                Spacer()
                Button("Send a new email") {
                    code = ""
                    Task { await store.sendCode(to: address) }
                }
            }
            .font(CarvisFont.detail)
            .disabled(isVerifying)
            .frame(minHeight: 44)
        }
    }

    private var isSending: Bool { if case .sendingCode = store.phase { true } else { false } }
    private var isVerifying: Bool { if case .verifying = store.phase { true } else { false } }

    private func sendCode() {
        guard SupabaseAuth.isPlausibleEmail(email), !isSending else { return }
        Task { await store.sendCode(to: email) }
    }
}

// MARK: P02 · Choose workspace

struct WorkspacePickerView: View {
    let store: SessionStore

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: CarvisMetrics.gap) {
                CarvisScreenHeader(title: "Your workspace", subtitle: "Choose where you work.")
                    .padding(.top, 24)
                if store.workspaces.isEmpty {
                    CarvisUnavailableView(
                        title: "No workspace yet",
                        message: "Your account has no workspace. Ask your shop owner for an invitation, or contact CARVIS.",
                        actionTitle: "Sign out"
                    ) { Task { await store.signOut() } }
                }
                ForEach(store.workspaces) { workspace in
                    WorkspaceCard(workspace: workspace) { store.select(workspace) }
                }
                OnboardingEntryButtons(session: store)
                    .padding(.top, 8)
            }
            .padding(.horizontal, CarvisMetrics.inset)
            .padding(.bottom, 24)
        }
    }
}

private struct WorkspaceCard: View {
    let workspace: V1.Workspace
    let choose: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(workspace.kind == .personal ? "Personal" : workspace.name)
                .font(CarvisFont.ui(18, weight: .semibold, relativeTo: .title3))
            Text(detail)
                .font(CarvisFont.detail)
                .foregroundStyle(CarvisColor.muted)
            if workspace.demonstration {
                Text("Simulated shop · Demonstration")
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.warning)
            } else if workspace.simulated == true {
                Text("Simulated data only")
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.warning)
            }
            Button(workspace.kind == .personal ? "Continue" : "Use workspace", action: choose)
                .buttonStyle(workspace.kind == .personal ? .carvisSecondary : .carvisPrimary)
                .padding(.top, 8)
                .accessibilityLabel("Use \(workspace.kind == .personal ? "Personal" : workspace.name)")
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous))
    }

    private var detail: String {
        switch workspace.kind {
        case .personal: return "Your saved vehicles and calls"
        default:
            let label = workspace.simulated == true ? "Demo workspace" : "Shop"
            return "\(label) · \(Self.roleTitle(workspace.role))"
        }
    }

    static func roleTitle(_ role: String) -> String {
        switch role {
        case "owner": "Owner"
        case "admin": "Manager"
        default: "Technician"
        }
    }
}

// MARK: P02b · Coverage before first use

/// What CARVIS can answer here, read from `GET /v1/coverage`, never a static promise. An empty list and an
/// unavailable list are said plainly; neither blocks the user from continuing.
struct CoverageDisclosureView: View {
    let store: SessionStore
    @State private var coverage: V1.Coverage?
    @State private var problem: String?

    private var simulated: Bool { store.selectedWorkspace?.simulated == true }

    var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: CarvisMetrics.gap) {
                    Button("Back") { store.chooseAnotherWorkspace() }
                        .font(CarvisFont.detail)
                        .foregroundStyle(CarvisColor.muted)
                        .frame(minHeight: 44)
                        .opacity(store.workspaces.count > 1 ? 1 : 0)
                        .disabled(store.workspaces.count <= 1)
                    CarvisScreenHeader(title: "Know what’s covered",
                                       subtitle: "CARVIS can only answer from applicable, reviewed evidence.")
                    coverageCard
                    CarvisCard(title: "Microphone",
                               detail: "Used only when you start a call. Raw audio is not retained by CARVIS.")
                }
                .padding(.horizontal, CarvisMetrics.inset)
                .padding(.top, 12)
                .padding(.bottom, 24)
            }
            Button("Continue") { store.acknowledgeCoverage() }
                .buttonStyle(.carvisPrimary)
                .padding(.horizontal, CarvisMetrics.inset)
                .padding(.bottom, 12)
        }
        .task(id: store.selectedWorkspaceID) { await load() }
    }

    private var coverageCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(simulated ? "Demo workspace" : (store.selectedWorkspace?.name ?? "Workspace"))
                .font(CarvisFont.ui(18, weight: .semibold, relativeTo: .title3))
            if simulated {
                Text("All repair information in this workspace is simulated. Never use it for an actual repair.")
                    .font(CarvisFont.body)
            }
            Divider().overlay(CarvisColor.line)
            if let coverage {
                if coverage.items.isEmpty {
                    Text("Nothing is covered here yet. CARVIS will tell you when it cannot answer.")
                        .font(CarvisFont.detail)
                        .foregroundStyle(CarvisColor.muted)
                } else {
                    Text(simulated ? "Available to explore" : "Covered")
                        .font(CarvisFont.caption)
                        .foregroundStyle(CarvisColor.muted)
                    ForEach(coverage.byVehicle, id: \.vehicle) { group in
                        CoverageGroup(vehicle: group.vehicle, items: group.items)
                    }
                }
            } else if let problem {
                Text(problem)
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
            } else {
                ProgressView()
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous))
    }

    private func load() async {
        coverage = nil
        problem = nil
        guard let workspace = store.selectedWorkspaceID else { return }
        do {
            coverage = try await store.client.send(.get, "/v1/coverage", workspace: workspace)
        } catch let failure as V1.Failure {
            await store.handle(failure)
            problem = failure == .notFound
                ? "This server does not list coverage yet. CARVIS will tell you when it cannot answer."
                : "Coverage could not be loaded. CARVIS will still tell you when it cannot answer."
        } catch {
            problem = "Coverage could not be loaded. CARVIS will still tell you when it cannot answer."
        }
    }
}

private struct CoverageGroup: View {
    let vehicle: V1.Coverage.Vehicle
    let items: [V1.Coverage.Item]

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(vehicle.title)
                .font(CarvisFont.cardTitle)
            ForEach(Array(kinds.enumerated()), id: \.offset) { _, line in
                Text(line)
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
            }
            if items.contains(where: \.simulated) {
                Text("Simulated data · Not for repair")
                    .font(CarvisFont.caption)
                    .foregroundStyle(CarvisColor.warning)
            }
        }
        .accessibilityElement(children: .combine)
    }

    private var kinds: [String] {
        let specs = items.filter { $0.kind == "specification" }.map(\.subject.title)
        let procedures = items.filter { $0.kind == "procedure" }.map(\.subject.title)
        var lines: [String] = []
        if !specs.isEmpty { lines.append("Specifications: " + Set(specs).sorted().joined(separator: ", ")) }
        if !procedures.isEmpty { lines.append("Procedures: " + Set(procedures).sorted().joined(separator: ", ")) }
        return lines
    }
}

// MARK: Signed-in Workspace home and profile

/// The Workspace tab when accounts are on: who and where you are, the active vehicle, Bay Mode, the caller's jobs
/// (M4-9a) and the profile (sign out, switch). A manager in "Manage shop" sees the shop overview instead (M4-10, M03);
/// in "My work" this screen, with only the jobs assigned to them.
struct AccountWorkspaceHome: View {
    let store: SessionStore
    var garage: GarageStore?
    var jobs: JobStore?
    var manager: ManagerStore?
    var shellView: Binding<ShellView> = .constant(.myWork)
    var openGarage: () -> Void = {}
    var openJobs: () -> Void = {}
    @State private var showProfile = false
    @State private var showSwitch = false
    @State private var path: [JobRoute] = []

    var body: some View {
        Group {
            if store.role == .manager, shellView.wrappedValue == .manageShop, let manager {
                ManagerHomeView(store: manager, openJobs: openJobs, switchView: { showSwitch = true },
                                profile: { showProfile = true })
            } else {
                workHome
            }
        }
        .sheet(isPresented: $showProfile) { ProfileSheet(store: store) }
        .sheet(isPresented: $showSwitch) {
            RoleSwitchSheet(shopName: store.selectedWorkspace?.name ?? "Shop", person: store.me?.displayName,
                            simulated: store.selectedWorkspace?.simulated == true, view: shellView)
        }
    }

    private var workHome: some View {
        NavigationStack(path: $path) {
            CarvisScreen(simulated: store.selectedWorkspace?.simulated == true) {
                HStack(alignment: .top) {
                    CarvisScreenHeader(title: "Ready for work", subtitle: workspaceLine)
                    ProfileButton(name: store.me?.displayName ?? store.me?.email) { showProfile = true }
                }
                if let vehicle = garage?.activeVehicle {
                    CarvisCard(title: vehicle.title, detail: vehicle.summary, status: "Active vehicle · Confirmed")
                    Button("Change vehicle", action: openGarage)
                        .buttonStyle(.carvisSecondary)
                } else {
                    CarvisCard(title: "No vehicle selected",
                               detail: "Choose and confirm the vehicle in your bay before you ask about it.")
                    Button("Choose vehicle", action: openGarage)
                        .buttonStyle(.carvisPrimary)
                }
                BayModeWorkspaceSection(simulated: store.selectedWorkspace?.simulated == true)
                if let jobs {
                    if store.role == .manager {
                        MyWorkJobsSection(jobs: jobs) { showSwitch = true }
                    } else {
                        WorkspaceJobsSection(store: jobs)
                    }
                }
            }
            .toolbar(.hidden, for: .navigationBar)
            .task(id: garage.map(ObjectIdentifier.init)) {
                await garage?.reload()
                await jobs?.reload()
            }
            .refreshable {
                await garage?.reload()
                await jobs?.reload()
            }
            .navigationDestination(for: JobRoute.self) { route in
                if let jobs { destination(route, jobs) }
            }
        }
    }

    @ViewBuilder
    private func destination(_ route: JobRoute, _ jobs: JobStore) -> some View {
        switch route {
        case .all:
            JobsListView(store: jobs)
        case .new:
            NewJobView(store: jobs) { job, accepted in
                if let next = JobNavigation.afterCreate(path, created: job, accepted: accepted) { path = next }
            }
        case .job(let job):
            JobDetailView(store: jobs, job: job, openGarage: openGarage)
        }
    }

    private var workspaceLine: String {
        guard let workspace = store.selectedWorkspace else { return "" }
        let name = workspace.kind == .personal ? "Personal" : workspace.name
        return "\(name) · \(WorkspaceCard.roleTitle(workspace.role))"
    }
}

private struct ProfileButton: View {
    let name: String?
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(initials)
                .font(CarvisFont.ui(15, weight: .semibold, relativeTo: .headline))
                .foregroundStyle(CarvisColor.text)
                .frame(width: 44, height: 44)
                .background(CarvisColor.surface2, in: Circle())
        }
        .accessibilityLabel("Profile")
    }

    private var initials: String {
        let words = (name ?? "").split(whereSeparator: { $0 == " " || $0 == "@" || $0 == "." }).prefix(2)
        let letters = words.compactMap(\.first).map { String($0).uppercased() }.joined()
        return letters.isEmpty ? "·" : letters
    }
}

struct ProfileSheet: View {
    let store: SessionStore
    @Environment(\.dismiss) private var dismiss
    @State private var confirmSignOut = false

    var body: some View {
        NavigationStack {
            CarvisScreen {
                if let me = store.me {
                    CarvisCard(title: me.displayName ?? "Your account", detail: me.email)
                }
                if let workspace = store.selectedWorkspace {
                    CarvisCard(title: workspace.kind == .personal ? "Personal" : workspace.name,
                               detail: WorkspaceCard.roleTitle(workspace.role),
                               status: ShopKind(workspace).label ?? (workspace.simulated == true ? "Simulated data only" : nil),
                               tone: .warning)
                }
                OnboardingEntryButtons(session: store)
                // M4-7: privacy, export and deletion; a shop owner's owners.
                NavigationLink("Privacy & data") { PrivacyDataView(session: store) }
                    .buttonStyle(.carvisSecondary)
                if let workspace = store.selectedWorkspace, workspace.kind == .shop, workspace.role == "owner" {
                    NavigationLink("Shop owners") {
                        ShopOwnersView(session: store, workspaceID: workspace.id, shopName: workspace.name)
                    }
                    .buttonStyle(.carvisSecondary)
                }
                if store.workspaces.count > 1 {
                    Button("Switch workspace") {
                        dismiss()
                        store.chooseAnotherWorkspace()
                    }
                    .buttonStyle(.carvisSecondary)
                }
                Button("Sign out") { confirmSignOut = true }
                    .buttonStyle(.carvisDestructive)
                    .confirmationDialog("Sign out of CARVIS?", isPresented: $confirmSignOut, titleVisibility: .visible) {
                        Button("Sign out", role: .destructive) {
                            dismiss()
                            Task { await store.signOut() }
                        }
                    } message: {
                        Text("Any call ends, and this iPhone forgets your session.")
                    }
            }
            .navigationTitle("Profile")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
            }
        }
    }
}

// MARK: Small pieces

private struct StatusLine: View {
    let text: String
    let tone: CarvisStatusTone

    var body: some View {
        Text(text)
            .font(CarvisFont.detail)
            .foregroundStyle(tone.color)
            .frame(maxWidth: .infinity, alignment: .leading)
            .fixedSize(horizontal: false, vertical: true)
    }
}

private struct CarvisTextField: View {
    let title: String
    @Binding var text: String

    var body: some View {
        TextField(title, text: $text)
            .font(CarvisFont.body)
            .padding(.horizontal, 16)
            .frame(minHeight: CarvisMetrics.control)
            .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous)
                .strokeBorder(CarvisColor.line, lineWidth: 1))
    }
}
