import SwiftUI

/// The root view: the four-tab shell. With CARVIS accounts configured (`CarvisConfig`), sign-in, workspace
/// choice and the coverage disclosure come first and the shell follows the membership role; otherwise
/// Workspace hosts the existing local dashboard, whose progress and done screens open on top of it
/// (on iOS 18+ the progress screen zooms out of the card you tapped).
struct ContentView: View {
    @State private var session: RepairSession
    @State private var glasses: GlassesController
    @State private var accounts: AccountStore
    @State private var chats: ChatHistory
    @State private var shops = ShopStore()
    @State private var assistant: CarvisConversationCoordinator
    /// Bay Mode (foreground hands-free activation); hands off to `assistant`'s call start.
    @State private var bay: BayModeController
    /// On-device job dictation (M4-9b); yields the microphone to calls and shares it with Bay Mode one at a time.
    @State private var dictation: DictationController
    @State private var tab: ShellTab = Self.initialTab
    /// Present only when the build configures CARVIS accounts.
    @State private var account: SessionStore?
    /// The signed-in Garage of the selected workspace; replaced when the workspace changes.
    @State private var garage: GarageStore?
    /// Typed questions of the selected workspace, over its Garage's confirmed vehicle.
    @State private var answers: AnswerStore?
    /// The caller's jobs in the selected workspace (M4-9a), over the same Garage.
    @State private var jobs: JobStore?
    /// The caller's History in the selected workspace (M4-7), in memory only; dropped with the workspace or session.
    @State private var history: HistoryStore?
    /// The manager's view of the selected shop (M4-10): every job, observations, team and invitations.
    @State private var manager: ManagerStore?
    @State private var team: TeamStore?
    /// A manager's choice of Manage shop or My work (M11); back to Manage shop on every workspace change.
    @State private var shellView: ShellView = .manageShop
    /// A `carvis://invite/<token>` link opened on this device; offered to the user once signed in, never accepted alone.
    @State private var pendingInvite: PendingInvite?
    /// A `carvis://job/<id>` link opened on this device (M4-13); the job is shown once signed in, if the user may read it.
    @State private var pendingJob: PendingJobLink?
    @Namespace private var zoom

    init() {
        // One voice for the whole app, so step readouts and answers never talk over each other.
        let speech = SystemSpeechOutput()
        let glasses = GlassesController()
        let accounts = AccountStore()
        let chats = ChatHistory()
        let garage = CarProfileStore()
        _session = State(initialValue: RepairSession(speech: speech, garage: garage))
        _glasses = State(initialValue: glasses)
        _accounts = State(initialValue: accounts)
        _chats = State(initialValue: chats)
        let assistant = CarvisConversationCoordinator(glasses: glasses, accounts: accounts, chats: chats, garage: garage, speech: speech)
        _assistant = State(initialValue: assistant)
        let bay = BayModeController(assistant: assistant)
        _bay = State(initialValue: bay)
        _dictation = State(initialValue: DictationController(assistant: assistant, bay: bay))
        let config = CarvisConfig.fromInfoPlist()
        if config.accountsEnabled, let api = config.apiBaseURL, let auth = config.auth {
            let store = SessionStore(apiBaseURL: api, auth: auth, signInWithApple: config.signInWithApple)
            // Signing out or switching workspace turns Bay Mode off and ends any call first.
            store.onSessionEnded = { [weak assistant, weak bay] in
                bay?.disable()
                assistant?.sessionEnded()
            }
            _account = State(initialValue: store)
        }
    }

    /// Debug builds may open on a given tab (`-carvisInitialTab call`), for simulator screenshots.
    private static var initialTab: ShellTab {
        #if DEBUG
        ShellTab(rawValue: UserDefaults.standard.string(forKey: "carvisInitialTab") ?? "") ?? .workspace
        #else
        .workspace
        #endif
    }

    var body: some View {
        if let account {
            accountRoot(account)
        } else {
            localRoot
        }
    }

    /// Accounts on: nothing but the access flow until the user is signed in with a workspace chosen.
    @ViewBuilder
    private func accountRoot(_ store: SessionStore) -> some View {
        Group {
            if store.isReady {
                AppShell(role: store.role, selection: $tab, garage: garage.map { garage in
                    { AnyView(GarageView(store: garage, simulated: store.selectedWorkspace?.simulated == true)) }
                }, answers: answers, history: history, requestedView: shellView, jobs: manager.map { manager in
                    { AnyView(ManagerJobsTab(store: manager)) }
                }, team: team.map { team in
                    { AnyView(TeamView(store: team)) }
                }) {
                    AccountWorkspaceHome(store: store, garage: garage, jobs: jobs, manager: manager, shellView: $shellView,
                                         openGarage: { tab = .garage }, openJobs: { tab = .jobs })
                }
                .environment(assistant)
                .environment(bay)
                .environment(dictation)
                .safeAreaInset(edge: .bottom) {
                    if assistant.isPhoneCallVisible && tab != .call {
                        PhoneCallBar()
                            .environment(assistant)
                    }
                }
            } else {
                AccessFlowView(store: store)
            }
        }
        .task { await store.start() }
        // The emailed sign-in link returns here (carvis://auth-callback).
        .onOpenURL { url in
            if let token = InviteToken.fromURL(url) {
                pendingInvite = PendingInvite(token: token)
            } else if let jobID = JobLink.fromURL(url) {
                pendingJob = PendingJobLink(jobID: jobID)
            } else {
                Task { await store.openURL(url) }
            }
        }
        // An opened invitation waits for sign-in, then asks; joining is the user's tap.
        .sheet(item: Binding(get: { store.phase == .signedIn ? pendingInvite : nil }, set: { pendingInvite = $0 })) { invite in
            JoinShopView(session: store, code: invite.token)
        }
        // An opened job link waits until the user is signed in with a workspace open, then shows the job.
        .sheet(item: Binding(get: { store.isReady && pendingInvite == nil ? pendingJob : nil }, set: { pendingJob = $0 })) { link in
            JobLinkView(session: store, jobID: link.jobID)
        }
        .onChange(of: store.isReady ? store.selectedWorkspaceID : nil, initial: true) { _, workspace in
            garage = workspace == nil ? nil : GarageStore(session: store)
            answers = garage.map { AnswerStore(session: store, garage: $0) }
            jobs = garage.map { JobStore(session: store, garage: $0) }
            history?.clear()
            history = workspace == nil ? nil : HistoryStore(session: store)
            manager = garage.map { ManagerStore(session: store, garage: $0) }
            team = garage.map { _ in TeamStore(session: store) }
            shellView = .manageShop
            // Voice over /v1 uses the same conversation as typed questions; only read with the M4-6b switch on.
            assistant.v1Voice = answers.map { V1VoiceBackend(answers: $0, client: store.client) }
            // The Apple voice loop (ADR-0013, VC-1) sends each spoken turn through these typed questions.
            assistant.answers = answers
        }
        .onChange(of: store.role) { _, _ in tab = .workspace }
        .onChange(of: shellView) { _, _ in tab = .workspace }
        .preferredColorScheme(.light)
    }

    private var localRoot: some View {
        AppShell(selection: $tab) {
            NavigationStack(path: $session.path) {
                DashboardView(session: session, zoom: zoom)
                    .navigationDestination(for: RepairSession.Route.self) { route in
                        destination(for: route)
                    }
            }
        }
        .environment(glasses)
        .environment(accounts)
        .environment(chats)
        .environment(shops)
        .environment(assistant)
        .environment(bay)
        .environment(dictation)
        .safeAreaInset(edge: .bottom) {
            // The Call tab has its own End Call; elsewhere this keeps it reachable.
            if assistant.isPhoneCallVisible && tab != .call {
                PhoneCallBar()
                    .environment(assistant)
            }
        }
        // Starting a job turns Carvis on (camera live, listening for "Hey Carvis") until it ends.
        .onChange(of: session.hasActiveJob) { _, active in
            if active {
                assistant.activate(.job)
            } else {
                assistant.deactivate(.job)
            }
        }
        // Sign-up on first launch, and again after signing out.
        .fullScreenCover(isPresented: Binding(get: { accounts.account == nil }, set: { _ in })) {
            OnboardingView(accounts: accounts, garage: session.garage)
                .tint(Theme.ink)
                .foregroundStyle(Theme.ink)
        }
        // The Meta AI app sends you back here after you connect your glasses.
        .onOpenURL { glasses.handle(url: $0) }
        .tint(Theme.ink)
        .foregroundStyle(Theme.ink)
        .preferredColorScheme(.light)   // light only for now
    }

    @ViewBuilder
    private func destination(for route: RepairSession.Route) -> some View {
        switch route {
        case .progress:
            if let response = session.current {
                JobProgressView(session: session, response: response)
                    .zoomDestination(id: DashboardView.jobZoomID, in: zoom)
            }
        case .done:
            if let response = session.current {
                DoneView(session: session, response: response)
            }
        case .ask:
            AskView()
        case .wakeTest:
            WakeTestView()
        case .shop:
            ShopFloorView(liveYou: ShopMechanic.you(from: session))
        }
    }
}

/// Keeps End Call reachable when the technician navigates away from the dashboard.
private struct PhoneCallBar: View {
    @Environment(CarvisConversationCoordinator.self) private var assistant

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: "waveform")
                .foregroundStyle(Theme.accent)
                .accessibilityHidden(true)
            Text(assistant.isCallMuted ? "Muted" : assistant.phoneCallState.title)
                .font(.subheadline.weight(.semibold))
                .lineLimit(1)
            Spacer(minLength: 0)
            Button(action: assistant.endConversation) {
                Label("End call", systemImage: "phone.down.fill")
                    .font(.subheadline.weight(.semibold))
                    .frame(minHeight: 44)
            }
            .accessibilityIdentifier("carvisEndPhoneCall")
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 8)
        .background(.regularMaterial)
        .accessibilityElement(children: .contain)
    }
}

#Preview {
    ContentView()
}
