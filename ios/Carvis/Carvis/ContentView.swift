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
    /// The job a link opened, handed to the Workspace tab's stack once it has been read.
    @State private var linkedJob: V1.Job?
    @Namespace private var zoom
    /// The access flow holds the screen through "You're in" and its hand-off, even once the account is ready.
    @State private var accessHolding = false
    #if DEBUG
    @State private var labCall = LabLiveCall()
    #endif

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
        var config = CarvisConfig.fromInfoPlist()
        var defaults = UserDefaults.standard
        var tokens = KeychainTokenStore()
        #if DEBUG
        // The Design Lab's fixture backend: canned /v1 and sign-in, a lab-only session, no network.
        if LabBackend.isActive {
            config = LabBackend.install()
            defaults = LabBackend.defaults
            tokens = LabBackend.tokenStore
        }
        #endif
        if config.accountsEnabled, let api = config.apiBaseURL, let auth = config.auth {
            let store = SessionStore(apiBaseURL: api, auth: auth, signInWithApple: config.signInWithApple,
                                     defaults: defaults, tokenStore: tokens)
            // Signing out or switching workspace turns Bay Mode off and ends any call first.
            store.onSessionEnded = { [weak assistant, weak bay] in
                bay?.disable()
                guard let assistant, assistant.isPhoneCallVisible else { return }
                assistant.endConversation()
            }
            _account = State(initialValue: store)
        }
    }

    /// A role change opens Workspace; the Design Lab's first one keeps the tab it was asked to open.
    private static var tabAfterRoleChange: ShellTab {
        #if DEBUG
        if let tab = LabScreens.tab, LabScreens.wants("tab") { return tab }
        #endif
        return .workspace
    }

    /// Debug builds may open on a given tab (`-carvisInitialTab call`), for simulator screenshots.
    private static var initialTab: ShellTab {
        #if DEBUG
        if let tab = LabScreens.tab { return tab }
        return ShellTab(rawValue: UserDefaults.standard.string(forKey: "carvisInitialTab") ?? "") ?? .workspace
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
        ZStack {
            if store.isReady && !accessHolding {
                signedInShell(store)
                    .transition(.opacity)
            } else {
                AccessFlowView(store: store, holding: $accessHolding)
                    .transition(.opacity)
            }
        }
        .animation(.easeInOut(duration: 0.35), value: store.isReady && !accessHolding)
        .task {
            await store.start()
            #if DEBUG
            await LabScreens.drive(store)
            #endif
        }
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
        // An opened invitation waits for sign-in, then asks; joining is the user's tap. A link can arrive on any
        // screen, so this one stays a sheet.
        .sheet(item: Binding(get: { store.phase == .signedIn ? pendingInvite : nil }, set: { pendingInvite = $0 })) { invite in
            CarvisSheetStack { JoinShopView(session: store, code: invite.token) }
        }
        // An opened job link waits until the user is signed in with a workspace open, then shows the job.
        .sheet(item: Binding(get: { store.isReady && pendingInvite == nil ? pendingJob : nil }, set: { pendingJob = $0 })) { link in
            JobLinkView(session: store, jobID: link.jobID) { job in
                tab = .workspace
                linkedJob = job
            }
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
            #if DEBUG
            if LabScreens.screen == "mywork" { shellView = .myWork }
            #endif
            // Voice over /v1 uses the same conversation as typed questions; only read with the M4-6b switch on.
            assistant.v1Voice = answers.map { V1VoiceBackend(answers: $0, client: store.client) }
        }
        .onChange(of: store.role) { _, _ in tab = Self.tabAfterRoleChange }
        .onChange(of: shellView) { _, _ in tab = .workspace }
        // "Hey CARVIS" opens the call where it happens: the dial blooms, then the Call tab's stage takes over.
        .onChange(of: bay.state == .activating) { _, waking in if waking { tab = .call } }
        // Light time and signal on petrol (Call, the access moments, the Dial flight's iris), dark on paper.
        .carvisStatusBarFollowsSurface()
    }

    private func signedInShell(_ store: SessionStore) -> some View {
        let garageTab: (() -> AnyView)? = garage.map { garage in
            { AnyView(GarageView(store: garage, simulated: store.selectedWorkspace?.simulated == true)) }
        }
        let jobsTab: (() -> AnyView)? = manager.map { manager in { AnyView(ManagerJobsTab(store: manager)) } }
        let teamTab: (() -> AnyView)? = team.map { team in { AnyView(TeamView(store: team)) } }
        return AppShell(role: store.role, selection: $tab, garage: garageTab, answers: answers, history: history,
                        requestedView: shellView, jobs: jobsTab, team: teamTab, call: shellCall,
                        callScreen: callScreen) {
            AccountWorkspaceHome(store: store, garage: garage, jobs: jobs, manager: manager, shellView: $shellView,
                                 openGarage: { tab = .garage }, openJobs: { tab = .jobs }, history: history,
                                 openHistory: { tab = .history }, linkedJob: $linkedJob)
        }
        .environment(assistant)
        .environment(bay)
        .environment(dictation)
        .environment(\.carvisTalk, startTalking)
        #if DEBUG
        .onAppear {
            // The fixture backend has no Vapi: Bay Mode's hand-off and the dial start the lab's scripted call.
            guard LabBackend.isActive else { return }
            let call = labCall, bay = bay
            LabBay.startCall = { call.start() }
            LabBay.endCall = { call.end() }
            call.onEnded = { bay.send(.callReleased) }
        }
        #endif
    }

    /// Talk to CARVIS from anywhere: the Call tab opens and the call starts the existing way (Bay Mode's hand-off when
    /// it is listening, so its state machine stays the one owner of the microphone; else the phone call).
    private func startTalking() {
        tab = .call
        if bay.isOn {
            if bay.state == .standby { bay.startCall() }
            return
        }
        #if DEBUG
        if LabBackend.isActive {
            labCall.start()
            return
        }
        #endif
        assistant.startPhoneConversation()
    }

    /// The live call for the mini bar: the real phone call, or (Debug) the lab's scripted one.
    private var shellCall: ShellCall? {
        #if DEBUG
        if let lab = labCall.bar { return lab }
        #endif
        guard let model = assistant.liveCallBar else { return nil }
        return ShellCall(model: model, level: nil, toggleMute: assistant.toggleCallMute, end: assistant.endConversation)
    }

    private var callScreen: (() -> AnyView)? {
        #if DEBUG
        if labCall.isLive { return { AnyView(labCall.stage()) } }
        #endif
        return nil
    }

    private var localRoot: some View {
        AppShell(selection: $tab, call: shellCall) {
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

#Preview {
    ContentView()
}
