import AVFoundation
import Combine
import Foundation
import Observation
import SwiftUI
import UIKit

/// Presents the current glasses entry path and camera state to SwiftUI.
/// One instance, above the views.
///
/// Two voice transports, one rulebook (ConversationMachine):
/// - signed in to a workspace, the Call screen uses the vendor-free Apple loop (ADR-0013, VC-1):
///   `VoiceSessionController` with a `VoiceTurnEngine` on the shared `VoiceAudioEngine`; each spoken turn is an
///   utterance of the server's voice session (`AnswerStore.askByVoice`; the typed-question transaction while the
///   server's voice sessions are off), with no provider and no audio egress; only verified speech tickets are spoken
///   (VC-3);
/// - otherwise (the local glasses path, or the Debug `/v1` Vapi switch) `VapiCallController` owns the provider,
///   server call, and injected audio route, unchanged and dormant until VC-13.
/// Meta supplies wake and camera events here.
@Observable
@MainActor
final class CarvisConversationCoordinator {
    /// A typed question on the Ask screen (Snap and ask).
    enum Phase: Equatable {
        case idle
        case capturing
        case asking
        case result(VisionResult)
        case failed(String)
    }

    enum Reason: Hashable { case job, askScreen }
    enum WakeSource { case glassesSpeech, glassesBluetooth }
    enum CameraWork { case idle, capturing, identifying }
    enum VoiceMode { case glasses, phone }
    enum PhoneCallState: Equatable {
        case idle, connecting, listening, speaking, reconnecting(String), ending, ended, failed(String)
        /// Apple loop: a spoken turn is in the typed-question transaction.
        case thinking
        /// Apple loop: the session is open; the next turn needs "Hey CARVIS" or a tap.
        case sessionIdle

        var title: String {
            switch self {
            case .idle: "Ready to talk"
            case .connecting: "Connecting"
            case .listening: "Listening"
            case .speaking: "Carvis is speaking"
            case .reconnecting: "Checking audio route"
            case .ending: "Ending call"
            case .ended: "Call ended"
            case .failed: "Call failed"
            case .thinking: "Checking"
            case .sessionIdle: "Session open"
            }
        }

        var detail: String {
            switch self {
            case .idle: "Use your iPhone or a connected headset."
            case .connecting: "Starting Vapi and checking the microphone and speaker."
            case .listening: "Ask your question."
            case .speaking: "You can speak to interrupt."
            case .reconnecting(let reason), .failed(let reason): reason
            case .ending: "Releasing the call audio."
            case .ended: "Tap to start another conversation."
            case .thinking: "Looking for approved evidence."
            case .sessionIdle: "Say \u{201C}Hey CARVIS\u{201D} or tap the dial."
            }
        }
    }

    // MARK: State the screens show

    var question = ""
    private(set) var phase: Phase = .idle
    /// The photo behind the latest answer. Cleared back to live video after a while.
    var photo: UIImage?
    private(set) var askedQuestion: String?
    private(set) var spokenThrough: String?
    private(set) var machine = ConversationMachine()
    private(set) var wakeSource: WakeSource = .glassesSpeech
    private(set) var cameraWork: CameraWork = .idle
    private(set) var voiceMode: VoiceMode = .glasses
    private(set) var phoneOutcome: PhoneCallState = .idle
    /// What the server currently holds as true, refreshed during a call.
    private(set) var serverState: ConversationState?
    private(set) var reasons: Set<Reason> = []
    /// Why the last conversation failed, shown until the next "Hey Carvis".
    private(set) var lastFailure: String?
    /// Apple loop: the spoken turn shown as current on the Call screen. Set only for a reply the session accepted
    /// (never a late one, gate A13). It stays after End, so an interrupted warning stays on its card; a new session,
    /// sign-out or a workspace change clears it. The development voice speaks only this turn's
    /// recorded text (`ApprovedSpeech`).
    private(set) var voiceExchange: VoiceExchange?
    /// Apple loop: how far the shown turn's protected readout got (VC-3): "Not read to the end", and whether a warning
    /// went unheard (the card highlights it; ADR-0013 §4). Nil until its readout starts.
    private(set) var voiceDelivery: Readout.Delivery?
    /// Apple loop: each spoken turn's warning state (generated, partial, played, acknowledged), for the card and History.
    /// The server records each state on the turn (VC-4a) and returns the unresolved ones at session start.
    private(set) var warnings = WarningLedger()

    func warningState(_ turnID: String?) -> WarningState? { warnings.state(turnID) }

    /// A History turn's warning state: the server's record, or this app's when it is further on (a report in flight).
    func warningState(_ turn: V1.Turn) -> WarningState? {
        WarningState.latest(warnings.state(turn.id), turn.delivery?.warning.flatMap(WarningState.init(rawValue:)))
    }

    /// Turns whose acknowledgement the server did not record: "Couldn't save, try again".
    private(set) var acknowledgeFailed: Set<String> = []
    /// Restored as generated from an ended session: "Not confirmed as read aloud".
    func warningUnconfirmed(_ turnID: String?) -> Bool { warnings.unconfirmed(turnID) }

    /// The technician's explicit acknowledgement of a turn's warning (a tap); playback never acknowledges. Sent to the
    /// server first: shown as acknowledged only once the server recorded it (VC-4a).
    func acknowledgeWarning(_ turnID: String, known: WarningState? = nil) {
        guard WarningState.latest(warnings.state(turnID), known)?.canAcknowledge == true, let answers else { return }
        acknowledgeFailed.remove(turnID)
        Task { [weak self] in
            let saved = await answers.acknowledge(turnID: turnID)
            guard let self else { return }
            if saved { self.appleSession.engine.acknowledgeWarning(turnID, known: known) }
            else { self.acknowledgeFailed.insert(turnID) }
        }
    }

    /// The same from History, for a turn whose state the server holds.
    func acknowledgeWarning(_ turn: V1.Turn) {
        acknowledgeWarning(turn.id, known: turn.delivery?.warning.flatMap(WarningState.init(rawValue:)))
    }
    /// Why the current spoken turn got no answer, shown with it ("The reason is on screen").
    var voiceProblem: String? {
        if case .problem(let problem) = voiceExchange?.answer { problem.message } else { nil }
    }
    /// Typed questions of the signed-in workspace; with it the Call screen's voice uses the Apple loop. Set by the app root.
    var answers: AnswerStore? {
        didSet {
            answers?.onRestoredWarnings = { [weak self] restored in self?.appleSession.engine.restoreWarnings(restored) }
        }
    }

    var voiceOn: Bool {
        didSet { UserDefaults.standard.set(voiceOn, forKey: Self.voiceKey) }
    }

    let listener = VoiceListener()
    let agent: VapiAgent?
    let glasses: GlassesController

    var conversationPhase: ConversationPhase { machine.phase }
    /// The technician muted the microphone in this call (ConversationMachine decides when that is possible).
    var isCallMuted: Bool { machine.callMuted }
    /// Read once at launch (`V1VoiceSwitch`): voice over `/v1` instead of the legacy session routes. Off by default.
    let usesV1Voice: Bool
    /// The `/v1` voice backend of the signed-in workspace, set by the app root; used only when `usesV1Voice`.
    var v1Voice: V1VoiceBackend?
    var isInConversation: Bool { machine.isInCallPhase }
    /// The vendor-free Apple loop carries the phone call: signed in, unless the Debug `/v1` Vapi switch is on.
    var usesAppleVoice: Bool { !usesV1Voice && answers != nil }
    var client: CarvisVisionClient? { accounts.visionClient }
    var vehicle: Vehicle? { garage.profile.vehicle }
    var isActive: Bool { !reasons.isEmpty }
    var isWorking: Bool { phase == .capturing || phase == .asking || cameraWork != .idle }
    var wake: CarvisWakeListener { glasses.wakeListener }
    var isPhoneCallVisible: Bool { voiceMode == .phone }
    /// A call (or the wake path that leads to one) holds the audio: local captures (Bay Mode, job dictation) must not run.
    var holdsAudio: Bool {
        if isPhoneCallVisible || isInConversation { return true }
        switch conversationPhase {
        case .arming, .listening, .releasingWake, .shuttingDown: return true
        default: return false
        }
    }
    /// Called first when a call is about to take the audio, so a local capture (job dictation) lets go of the microphone
    /// before the call configures the audio session. Set once by the app root.
    @ObservationIgnored var beforeCallTakesAudio: (() -> Void)?
    var phoneCallState: PhoneCallState {
        guard voiceMode == .phone else { return phoneOutcome }
        switch conversationPhase {
        case .releasingWake, .startingCall, .verifyingRoute: return .connecting
        case .inCall where transport == .apple:
            switch machine.turn {
            case .listening, .heard, .stopped, .followUp: return .listening
            case .thinking: return .thinking
            case .speaking, .ducked: return .speaking
            case .idle: return .sessionIdle
            }
        case .inCall:
            switch agent?.state {
            case .speaking: return .speaking
            case .listening: return .listening
            case .failed(let reason): return .failed(reason)
            default: return .connecting
            }
        case .routeLost(let reason): return .reconnecting(reason)
        case .endingCall, .shuttingDown: return .ending
        default: return phoneOutcome
        }
    }

    /// What the dial shows inside a call: the Apple loop's turn (`DialState.CallActivity.from(turn:)`), or what the
    /// Vapi agent reports.
    var callActivity: DialState.CallActivity {
        if transport == .apple, voiceMode == .phone, conversationPhase == .inCall {
            return .from(turn: machine.turn)
        }
        switch phoneCallState {
        case .listening: return .listening
        case .speaking: return .speaking
        case .failed(let reason): return .failed(reason)
        default: return .connecting
        }
    }

    // MARK: Private

    private enum Transport { case vapi, apple }

    @ObservationIgnored private let accounts: AccountStore
    @ObservationIgnored private let chats: ChatHistory
    @ObservationIgnored private let garage: CarProfileStore
    @ObservationIgnored private let speech: SystemSpeechOutput
    @ObservationIgnored private var voiceSession: VapiCallController?
    /// The Apple loop's session (ADR-0013, VC-1).
    @ObservationIgnored private var appleSession: VoiceSessionController!
    /// Which transport the current phone call uses; chosen when it starts.
    private var transport: Transport = .vapi
    /// The confirmed snapshot the Apple session started on. A different one (a vehicle switch) closes the session.
    @ObservationIgnored private var voiceSnapshotID: String?
    @ObservationIgnored private var voiceVehicleID: String?
    @ObservationIgnored private var metaAudioRoute: MetaGlassesAudioRoute?
    @ObservationIgnored private var phoneAudioRoute: PhoneAudioRoute?
    @ObservationIgnored private let cue = ThinkingCue()
    @ObservationIgnored private let relay = VoiceAnswerRelay()
    @ObservationIgnored private var sessionID = UUID().uuidString
    @ObservationIgnored private var cancellables = Set<AnyCancellable>()
    @ObservationIgnored private var cameraTask: Task<Void, Never>?
    @ObservationIgnored private var stateTask: Task<Void, Never>?
    @ObservationIgnored private var backToLiveTask: Task<Void, Never>?
    /// Set once Meta's Speech has failed in this session, so it isn't retried on every wake.
    @ObservationIgnored private var glassesSpeechFailed = false
    /// Starts a bare "Hey Carvis" without waiting for the glasses to finish the sentence.
    @ObservationIgnored private var earlyWake: Task<Void, Never>?
    @ObservationIgnored private var wakeTime: ContinuousClock.Instant?
    private static let voiceKey = "carvis.voiceOn"

    private var api: ConversationClient? { client.map { ConversationClient(baseURL: $0.baseURL) } }
    /// The voice backend and vehicle: the legacy ones exactly as before, unless the `/v1` switch is on.
    private var voiceBackend: (any VoiceSessionBackend)? { usesV1Voice ? v1Voice : api }
    private var voiceVehicle: Vehicle? { usesV1Voice ? v1Voice?.vehicle : vehicle }

    init(glasses: GlassesController, accounts: AccountStore, chats: ChatHistory,
         garage: CarProfileStore, speech: SystemSpeechOutput) {
        self.glasses = glasses
        self.accounts = accounts
        self.chats = chats
        self.garage = garage
        self.speech = speech
        let v1Voice = V1VoiceSwitch.isOn(Bundle.main.object(forInfoDictionaryKey: V1VoiceSwitch.infoKey))
        self.usesV1Voice = v1Voice
        if v1Voice { print("[Conversation] voice over /v1 (unvalidated until B5e)") }
        UserDefaults.standard.register(defaults: [Self.voiceKey: true])
        self.voiceOn = UserDefaults.standard.bool(forKey: Self.voiceKey)
        self.agent = VapiConfig.load().map(VapiAgent.init)
        if !voiceOn { _ = machine.handle(.mute) }

        if let agent {
            let glassesRoute = MetaGlassesAudioRoute(glasses: glasses, provider: agent)
            metaAudioRoute = glassesRoute
            phoneAudioRoute = PhoneAudioRoute(provider: agent)
            let session = VapiCallController(provider: agent, route: glassesRoute)
            session.onEvent = { [weak self] event in self?.transportEvent(event) }
            session.onCallStarted = { [weak self] handle, generation in
                // The camera and state channels are legacy session routes; a /v1 call has neither.
                guard self?.usesV1Voice == false else { return }
                self?.startCameraLoop(handle: handle, generation: generation)
                self?.startStatePolling(handle: handle)
            }
            session.onState = { [weak self] state in self?.serverState = state }
            voiceSession = session
        }
        appleSession = Self.makeAppleSession(relay: relay)
        relay.owner = self
        appleSession.onEvent = { [weak self] event in self?.transportEvent(event) }
        appleSession.onTurn = { [weak self] phase in self?.send(.turn(phase)) }
        appleSession.engine.onPresent = { [weak self] exchange in
            self?.voiceExchange = exchange
            self?.voiceDelivery = nil
            self?.answers?.recordSpoken(exchange)
        }
        appleSession.engine.shownTurnID = { [weak self] in self?.voiceExchange?.reply?.turn?.id }
        appleSession.engine.speechVerifier = SpeechTicketVerifier(crypto: CryptoKitSpeechCrypto())
        appleSession.engine.onDelivery = { [weak self] turnID, delivery in
            guard let self, turnID == self.voiceExchange?.reply?.turn?.id else { return }
            self.voiceDelivery = delivery
        }
        appleSession.engine.onWarnings = { [weak self] ledger in self?.warnings = ledger }
        // VC-4a: each state goes to the server's record of the turn; the unresolved ones come back at session start.
        appleSession.engine.onReport = { [weak self] turnID, report in self?.answers?.reportDelivery(turnID: turnID, report) }
        // A warning belongs to the session's vehicle (any snapshot of it: each confirmation makes a new one). The voice
        // loop has no job binding yet, so `job` is nil.
        appleSession.engine.warningContext = { [weak self] in
            WarningContext(vehicle: self?.voiceVehicleID ?? self?.answers?.confirmedVehicleID, job: nil)
        }
        appleSession.engine.isVehicleCurrent = { [weak self] in
            guard let self, let pinned = self.voiceSnapshotID else { return false }
            return self.answers?.confirmedSnapshotID == pinned
        }

        let wake = glasses.wakeListener
        wake.wakeDetected
            .sink { [weak self] _ in self?.heardWakeOnGlasses() }
            .store(in: &cancellables)
        wake.stateUpdates
            .sink { [weak self] state in self?.glassesSpeechChanged(state) }
            .store(in: &cancellables)
        wake.transcripts
            .sink { [weak self] heard in self?.glassesTranscript(heard) }
            .store(in: &cancellables)
        listener.onHeard = { [weak self] text in
            guard let self, self.wakeSource == .glassesBluetooth else { return }
            self.wakeHeard(question: text)
        }
        listener.onStateChange = { [weak self] state in self?.bluetoothRecognitionChanged(state) }
        watch({ [weak self] in self?.glasses.isConnected }) { [weak self] _ in
            self?.retryWakeIfWaiting()
            self?.voiceSession?.refreshRoute()
        }
        watch({ [weak self] in self?.garage.profile.vehicle }) { [weak self] _ in self?.retryWakeIfWaiting() }
        // A vehicle switch (or a lost confirmation) closes the Apple session: a reply for the old vehicle is dropped.
        watch({ [weak self] in self?.answers?.confirmedSnapshotID }) { [weak self] snapshot in
            guard let self, self.transport == .apple, self.isInConversation, snapshot != self.voiceSnapshotID else { return }
            self.appleSession.close(.vehicleSwitched)
        }
        NotificationCenter.default.publisher(for: UIApplication.didEnterBackgroundNotification)
            .sink { [weak self] _ in
                guard let self, self.isPhoneCallVisible else { return }
                self.endConversation()
            }
            .store(in: &cancellables)
    }

    // MARK: - On and off

    func activate(_ reason: Reason) {
        let wasActive = isActive
        reasons.insert(reason)
        guard voiceMode == .glasses else { return }
        guard !wasActive else { return }
        sessionID = UUID().uuidString
        serverState = nil
        glassesSpeechFailed = false
        voiceSession?.activate(backend: voiceBackend, ownerName: accounts.account?.name ?? "", vehicle: voiceVehicle)
        glasses.startPreview()   // the camera stays live so Carvis can see what you see
        send(.activate)
    }

    func deactivate(_ reason: Reason) {
        reasons.remove(reason)
        if voiceMode == .phone {
            if !isActive { glasses.stopPreview() }
            return
        }
        guard !isActive else { return }
        send(.deactivate)
        if !isInConversation, conversationPhase != .shuttingDown { finishDeactivating() }
    }

    private func finishDeactivating() {
        glasses.stopPreview()
        speech.stop()
        backToLiveTask?.cancel()
        photo = nil
        phase = .idle
    }

    /// Mute or unmute "Hey Carvis". If it couldn't start, tapping tries again.
    func toggleVoice() {
        guard voiceMode == .glasses else { return }
        print("[Conversation] touch: voice control")
        if case .waiting = conversationPhase {
            startWake()
            return
        }
        voiceOn.toggle()
        send(voiceOn ? .unmute : .mute)
    }

    func endConversation() {
        print("[Conversation] touch: end conversation")
        if voiceMode == .phone { phoneOutcome = .ended }
        send(.userEnded)
    }

    /// Mute or unmute the microphone in a call. Legal only in a connected call; never blocks End Call.
    func toggleCallMute() {
        print("[Conversation] touch: call mute")
        send(machine.callMuted ? .unmuteCall : .muteCall)
    }

    /// A tap starts a Vapi call without arming Meta or requiring a wake phrase.
    func startPhoneConversation() {
        guard !isPhoneCallVisible else { return }
        guard conversationPhase != .shuttingDown else { return }
        guard !machine.isInCallPhase, conversationPhase != .releasingWake else {
            phoneOutcome = .failed("Finish the current conversation first.")
            return
        }
        if usesAppleVoice {
            startAppleSession()
            return
        }
        guard let voiceSession, let phoneAudioRoute, agent != nil else {
            phoneOutcome = .failed("Add your Vapi public key and assistant ID to start voice calls.")
            return
        }
        if usesV1Voice {
            guard let v1Voice else {
                phoneOutcome = .failed("Sign in and choose a workspace to use voice.")
                return
            }
            guard v1Voice.vehicle != nil else {
                phoneOutcome = .failed("Choose and confirm the vehicle in Garage first.")
                return
            }
        } else {
            guard vehicle != nil else {
                phoneOutcome = .failed("Add your car's year, make, and model first.")
                return
            }
            guard api != nil else {
                phoneOutcome = .failed("Set a Carvis server address first.")
                return
            }
        }
        guard voiceSession.selectRoute(phoneAudioRoute) else {
            phoneOutcome = .failed("Finish the current conversation first.")
            return
        }
        earlyWake?.cancel()
        earlyWake = nil
        speech.stop()
        phoneOutcome = .idle
        voiceMode = .phone
        if !isActive {
            voiceSession.activate(backend: voiceBackend, ownerName: accounts.account?.name ?? "", vehicle: voiceVehicle)
        }
        transport = .vapi
        send(.startDirectCall)
    }

    /// The Apple loop's start (ADR-0013, VC-1): the confirmed vehicle snapshot is required and pinned for the whole
    /// session; no technical answer is asked without it (the typed transaction enforces the same).
    private func startAppleSession() {
        guard let answers else { return }
        guard let snapshot = answers.confirmedSnapshotID else {
            phoneOutcome = .failed("Choose and confirm the vehicle in Garage first.")
            return
        }
        guard !appleSession.isBusy else {
            phoneOutcome = .failed("Finish the current conversation first.")
            return
        }
        earlyWake?.cancel()
        earlyWake = nil
        speech.stop()
        voiceSnapshotID = snapshot
        voiceVehicleID = answers.confirmedVehicleID
        voiceExchange = nil
        voiceDelivery = nil
        phoneOutcome = .idle
        transport = .apple
        voiceMode = .phone
        send(.startDirectCall)
    }

    /// Tap to talk inside an Apple session: opens a turn when idle, or stops CARVIS speaking.
    func tapToTalk() {
        guard transport == .apple, conversationPhase == .inCall else { return }
        appleSession.tap()
    }

    /// Sign-out or a workspace change: the Apple session closes, and nothing of it stays shown as current.
    func sessionEnded() {
        voiceExchange = nil
        voiceDelivery = nil
        appleSession.engine.resetWarnings()
        guard isPhoneCallVisible else { return }
        endConversation()
    }

    /// Events of either transport, as ConversationMachine events.
    private func transportEvent(_ event: VoiceSessionEvent) {
        switch event {
        case .connected: mark("assistant connected"); send(.callConnected)
        case .ended(let error): send(.callEnded(error: error))
        case .startFailed(let reason): send(.callStartFailed(reason))
        case .routeReady:
            mark("route verified")
            send(.routeVerified)
            if transport == .apple { send(.turn(appleSession.engine.phase)) }
        case .routeLost(let reason): send(.routeLost(reason))
        case .shutdownComplete:
            if transport == .apple {
                // The card stays as it was: End is silent and an interrupted warning stays shown, unresolved. After a
                // vehicle switch it is cleared (the warning keeps its state on its turn, in History).
                if answers?.confirmedSnapshotID != voiceSnapshotID {
                    voiceExchange = nil
                    voiceDelivery = nil
                }
                voiceSnapshotID = nil
                voiceVehicleID = nil
                transport = .vapi
                Task { [answers] in await answers?.endVoiceSession() }
            }
            if voiceMode == .phone {
                send(.deactivate)
                voiceMode = .glasses
                if let glassesRoute = metaAudioRoute { _ = voiceSession?.selectRoute(glassesRoute) }
                send(.shutdownComplete)
                if isActive {
                    voiceSession?.activate(backend: voiceBackend, ownerName: accounts.account?.name ?? "",
                                           vehicle: voiceVehicle)
                    glasses.startPreview()
                    send(.activate)
                } else {
                    finishDeactivating()
                }
            } else {
                send(.shutdownComplete)
                if !isActive { finishDeactivating() }
            }
        }
    }

    private static func makeAppleSession(relay: VoiceAnswerRelay) -> VoiceSessionController {
        let stt = AppleSTTStream()
        let audio = VoiceAudioEngine.shared
        let engine = VoiceTurnEngine(stt: stt, player: AppleSpeechPlayer(engine: audio), earcons: AppleEarcons(engine: audio),
                                     scheduler: TaskVoiceScheduler(), submitter: relay)
        return VoiceSessionController(audio: AppleSessionAudio(engine: audio, stt: stt), engine: engine)
    }

    /// A spoken turn into the typed-question transaction, pinned to the session's confirmed snapshot.
    fileprivate func askByVoice(_ text: String) async -> VoiceAnswer {
        guard let answers, let voiceSnapshotID else {
            return .problem(QuestionProblem(message: "Choose and confirm the vehicle in Garage first.", next: .reconfirmVehicle))
        }
        return await answers.askByVoice(text, snapshotID: voiceSnapshotID)
    }

    /// "Repeat" or "continue": the same utterance again on the same voice session.
    fileprivate func askAgainByVoice(_ transcript: String, key: String) async -> VoiceAnswer {
        guard let answers, let voiceSnapshotID else {
            return .problem(QuestionProblem(message: "Choose and confirm the vehicle in Garage first.", next: .reconfirmVehicle))
        }
        return await answers.askAgainByVoice(transcript, key: key, snapshotID: voiceSnapshotID)
    }

    /// Show live video again instead of the last photo.
    func backToLive() {
        backToLiveTask?.cancel()
        photo = nil
        if !isWorking { phase = .idle }
        speech.stop()
    }

    // MARK: - State machine

    private func send(_ event: ConversationEvent) {
        switch event {
        case .wake: lastFailure = nil
        case .callStartFailed(let reason):
            lastFailure = reason
            if voiceMode == .phone { phoneOutcome = .failed(reason) }
        case .callEnded(let error):
            if let error { lastFailure = error }
            if voiceMode == .phone { phoneOutcome = error.map(PhoneCallState.failed) ?? .ended }
        default: break
        }
        let before = machine.phase
        let effects = machine.handle(event)
        if machine.phase != before { print("[Conversation] \(before) -> \(machine.phase)") }
        effects.forEach(run)
    }

    private func run(_ effect: ConversationEffect) {
        if transport == .apple {
            runApple(effect)
            return
        }
        switch effect {
        case .startWake: startWake()
        case .stopWake: stopWake()
        case .releaseWake: releaseWake()
        case .startCall(let question):
            voiceSession?.start(backend: voiceBackend, ownerName: accounts.account?.name ?? "",
                                vehicle: voiceVehicle, openingQuestion: question)
        case .verifyRoute: voiceSession?.verifyRoute()
        case .setMicMuted(let muted): voiceSession?.setMicrophoneMuted(muted)
        case .deliverQuestion(let question): voiceSession?.deliver(question: question)
        case .endCall: voiceSession?.end()
        case .shutdownCall: shutdownCall()
        }
    }

    /// The same effects on the Apple session. It has no opening question: every Apple start is a tap or Bay Mode's
    /// bare wake, and the first turn opens when the route is verified.
    private func runApple(_ effect: ConversationEffect) {
        switch effect {
        case .startWake: startWake()
        case .stopWake: stopWake()
        case .releaseWake: releaseWake()
        case .startCall: appleSession.start()
        case .verifyRoute: appleSession.verifyRoute()
        case .setMicMuted(let muted): appleSession.setMicrophoneMuted(muted)
        case .deliverQuestion: break
        case .endCall: appleSession.end()
        case .shutdownCall: appleSession.shutdown()
        }
    }

    // MARK: - Wake word

    private func startWake() {
        guard voiceMode == .glasses else { return }
        guard agent != nil else {
            send(.wakeUnavailable("Add your Vapi keys to start conversations."))
            return
        }
        guard voiceVehicle != nil else {
            send(.wakeUnavailable("Add your car's year, make, and model first."))
            return
        }
        guard glasses.isConnected else {
            send(.wakeUnavailable("Connect your glasses."))
            return
        }
        if glassesSpeechFailed {
            wakeSource = .glassesBluetooth
            Task { await listener.start() }
            return
        }
        wakeSource = .glassesSpeech
        glasses.armWakeListener()
    }

    private func stopWake() {
        glasses.disarmWakeListener()
        listener.stop()
    }

    private func retryWakeIfWaiting() {
        guard isActive, voiceOn, case .waiting = conversationPhase else { return }
        startWake()
    }

    private func glassesSpeechChanged(_ state: CarvisWakeListener.State) {
        guard isActive, voiceMode == .glasses, wakeSource == .glassesSpeech else { return }
        switch state {
        case .listening:
            print("[Conversation] listening through glasses speech")
            send(.wakeReady)
        case .failed:
            // Meta's Speech isn't available here. The glasses' Bluetooth mic can still hear
            // the wake phrase through Apple recognition. Never the phone's mic.
            print("[Conversation] glasses speech failed: \(wake.errorMessage ?? "unknown"); using the glasses' Bluetooth mic")
            guard conversationPhase == .arming || conversationPhase == .listening else { return }
            glassesSpeechFailed = true
            wakeSource = .glassesBluetooth
            glasses.disarmWakeListener()
            Task { await listener.start() }
        case .paused:
            send(.wakeUnavailable("Put your glasses on and keep Carvis open."))
        case .disarmed, .requestingPermission, .waitingForSession, .starting, .stopping:
            break
        }
    }

    private func bluetoothRecognitionChanged(_ state: VoiceListener.State) {
        guard isActive, voiceMode == .glasses, wakeSource == .glassesBluetooth else { return }
        switch state {
        case .listening:
            print("[Conversation] listening through the glasses' Bluetooth mic, \(listener.microphoneName ?? "?")")
            send(.wakeReady)
        case .unavailable(let reason):
            send(.wakeUnavailable(reason))
        default:
            break
        }
    }

    /// The glasses take a moment to finish a sentence. If they've heard only "Hey Carvis" and
    /// nothing more follows shortly, start now. Any further words cancel this and wait for
    /// the finished sentence, so a question said in one breath is kept.
    private func glassesTranscript(_ heard: CarvisWakeListener.Heard) {
        earlyWake?.cancel()
        earlyWake = nil
        guard !heard.isFinal, conversationPhase == .listening, wakeSource == .glassesSpeech,
              WakePhraseMatcher.question(after: heard.text) == "" else { return }
        earlyWake = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(450))
            guard let self, !Task.isCancelled else { return }
            self.earlyWake = nil
            self.wakeHeard(question: "")
        }
    }

    /// The glasses report the wake on a finished sentence, so the transcript already holds
    /// anything said after "Hey Carvis".
    private func heardWakeOnGlasses() {
        wakeHeard(question: WakePhraseMatcher.question(after: wake.lastTranscript) ?? "")
    }

    /// A bare "Hey Carvis" starts the call straight away. Anything said after it travels
    /// with the call and is delivered once.
    private func wakeHeard(question: String) {
        guard voiceMode == .glasses else { return }
        print("[Conversation] wake heard, question: \(!question.isEmpty)")
        wakeTime = .now
        send(.wake(question: question.isEmpty ? nil : question))
    }

    // MARK: - Handing over the audio

    private func releaseWake() {
        // From here until the call is fully over, nothing else may change the audio setup.
        AudioOwnership.conversationOwnsAudio = true
        beforeCallTakesAudio?()
        speech.stop()
        Task {
            await glasses.releaseWakeListener()   // the camera keeps running
            await listener.stopAndRelease()
            print("[Conversation] wake listeners released")
            mark("wake released")
            send(.wakeReleased)
        }
    }

    // MARK: - Camera commands from the server

    private func startCameraLoop(handle: ConversationHandle, generation: Int) {
        guard let api else { return }
        cameraTask = Task { [weak self] in
            var seen = Set<String>()
            while !Task.isCancelled {
                do {
                    guard let command = try await api.nextCameraCommand(handle) else { continue }
                    guard !Task.isCancelled, command.generation == generation, seen.insert(command.requestID).inserted else { continue }
                    await self?.fulfill(command, handle: handle, api: api)
                } catch {
                    if Task.isCancelled { return }
                    print("[Conversation] camera channel: \(error)")
                    try? await Task.sleep(for: .seconds(1))
                }
            }
        }
    }

    /// Takes a new photo for this command. The cue plays only while this work is happening.
    private func fulfill(_ command: CameraCommand, handle: ConversationHandle, api: ConversationClient) async {
        print("[Conversation] camera command \(command.requestID.prefix(8)), \(Int(command.secondsRemaining))s left")
        if voiceMode == .phone && !glasses.isConnected {
            try? await api.reportCameraFailure(handle, requestID: command.requestID,
                                               reason: "Glasses camera unavailable for this phone call.")
            return
        }
        cue.start()
        cameraWork = .capturing
        defer {
            cue.stop()
            cameraWork = .idle
        }
        do {
            let jpeg = try await glasses.capturePhoto(timeout: .seconds(min(max(command.secondsRemaining - 8, 3), 15)))
            try Task.checkCancellation()
            print("[Conversation] captured \(jpeg.count) bytes")
            photo = UIImage(data: jpeg)
            cameraWork = .identifying
            try await api.uploadPhoto(handle, requestID: command.requestID, jpeg: jpeg, timeout: command.secondsRemaining)
            try Task.checkCancellation()
            print("[Conversation] photo identified")
            scheduleBackToLive()
        } catch is CancellationError {
            // A stopped call must not publish a photo or report a new camera failure.
        } catch let error as ConversationAPIError where error.isStale {
            print("[Conversation] photo no longer wanted")
        } catch {
            guard !Task.isCancelled else { return }
            print("[Conversation] camera failed: \(error.localizedDescription)")
            try? await api.reportCameraFailure(handle, requestID: command.requestID, reason: error.localizedDescription)
        }
    }

    private func startStatePolling(handle: ConversationHandle) {
        guard let api else { return }
        stateTask = Task { [weak self] in
            while !Task.isCancelled {
                if let state = try? await api.state(handle), !Task.isCancelled { self?.serverState = state }
                try? await Task.sleep(for: .seconds(1.5))
            }
        }
    }

    // MARK: - Shutdown

    /// Camera work is cancelled before the route and server generation are released.
    private func shutdownCall() {
        let camera = cameraTask
        cameraTask = nil
        camera?.cancel()
        stateTask?.cancel()
        stateTask = nil
        cue.stop()
        cameraWork = .idle
        Task {
            await camera?.value
            voiceSession?.shutdown()
        }
    }

    // MARK: - Typed questions (Snap and ask)

    /// Says why a question can't be asked right now, so the screen never looks broken.
    var disabledReason: String? {
        if isWorking { return nil }
        if isInConversation { return "You're in a conversation with Carvis." }
        if vehicle == nil { return "Add your car's year, make, and model first." }
        if client == nil { return "The server address is missing." }
        if !glasses.isConnected { return "Connect your glasses so Carvis can see." }
        if !glasses.isLive { return "Waiting for live video from your glasses." }
        if question.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return "Type a question first." }
        return nil
    }

    var canAsk: Bool { disabledReason == nil && !isWorking }

    func askTyped() {
        guard canAsk, let client, let vehicle else { return }
        speech.stop()
        backToLiveTask?.cancel()
        let asked = question.trimmingCharacters(in: .whitespacesAndNewlines)
        askedQuestion = asked
        phase = .capturing
        Task {
            do {
                let jpeg = try await glasses.capturePhoto()
                photo = UIImage(data: jpeg)
                phase = .asking
                let result = try await client.ask(photo: jpeg, question: asked, vehicle: vehicle, sessionID: sessionID)
                phase = .result(result)
                record(asked, result)
                switch result {
                case .answer(let text, _, _): await speakAndWait(text)
                case .notInManual(let message, _): await speakAndWait(message)
                }
            } catch {
                phase = .failed(error.localizedDescription)
            }
            scheduleBackToLive()
        }
    }

    private func scheduleBackToLive() {
        backToLiveTask?.cancel()
        backToLiveTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(12))
            guard let self, !Task.isCancelled, !self.isWorking else { return }
            withAnimation(.easeOut(duration: 0.3)) { self.photo = nil }
        }
    }

    private func record(_ asked: String, _ result: VisionResult) {
        switch result {
        case .answer(let text, _, _): chats.add(question: asked, reply: text, fromManual: true)
        case .notInManual(let message, _): chats.add(question: asked, reply: message, fromManual: false)
        }
    }

    private func speakAndWait(_ text: String) async {
        if let name = AudioRoute.bluetoothOutputName {
            spokenThrough = "Spoken through \(name)"
        } else {
            spokenThrough = "Spoken on your phone speaker. Your glasses aren't the audio output right now."
        }
        await speech.speakAndWait(text)
    }

    // MARK: - What the voice row says

    var voiceDisplay: VoiceDisplay {
        if voiceMode == .phone {
            let state = phoneCallState
            return VoiceDisplay(title: state.title, subtitle: state.detail,
                                isOn: true, isLive: state == .listening)
        }
        switch conversationPhase {
        case .off, .muted:
            return VoiceDisplay(title: "Hey Carvis is muted", subtitle: "Unmute to talk to Carvis hands-free", isOn: false, isLive: false)
        case .waiting(let reason):
            return VoiceDisplay(title: "Hey Carvis isn't listening", subtitle: reason, isOn: false, isLive: false)
        case .arming:
            if wakeSource == .glassesSpeech, wake.state == .requestingPermission {
                return VoiceDisplay(title: "Allow the glasses microphone", subtitle: "Approve it in the Meta AI app", isOn: true, isLive: false)
            }
            return VoiceDisplay(title: "Starting to listen", subtitle: "One moment", isOn: true, isLive: false)
        case .listening:
            let source = wakeSource == .glassesSpeech ? "Listening through your glasses" : "Listening through your glasses' Bluetooth microphone"
            return VoiceDisplay(title: "Say \u{201C}Hey Carvis\u{201D} when you need help",
                                subtitle: lastFailure.map { "That didn\u{2019}t connect. \($0)" } ?? source, isOn: true, isLive: true)
        case .releasingWake, .startingCall:
            return VoiceDisplay(title: "Connecting", subtitle: "One moment", isOn: true, isLive: false)
        case .verifyingRoute:
            return VoiceDisplay(title: "Checking your glasses audio", subtitle: "One moment", isOn: true, isLive: false)
        case .inCall:
            if cameraWork == .capturing {
                return VoiceDisplay(title: "Looking", subtitle: "Taking a photo through your glasses", isOn: true, isLive: false)
            }
            if cameraWork == .identifying {
                return VoiceDisplay(title: "Looking", subtitle: "Identifying what you're looking at", isOn: true, isLive: false)
            }
            if let partial = agent?.partial, !partial.isEmpty {
                return VoiceDisplay(title: "Listening", subtitle: "\u{201C}\(partial)\u{201D}", isOn: true, isLive: true)
            }
            if agent?.state == .speaking {
                return VoiceDisplay(title: "Carvis is talking", subtitle: "Just talk to interrupt", isOn: true, isLive: false)
            }
            return VoiceDisplay(title: "Talking with Carvis", subtitle: "Go ahead", isOn: true, isLive: true)
        case .routeLost(let reason):
            return VoiceDisplay(title: "Paused until your glasses reconnect", subtitle: reason, isOn: true, isLive: false)
        case .endingCall, .shuttingDown:
            return VoiceDisplay(title: "Finishing up", subtitle: "One moment", isOn: true, isLive: false)
        }
    }

    // MARK: - Helpers

    /// How long after the wake phrase each stage happened. Goes to the log only.
    private func mark(_ stage: String) {
        guard let wakeTime else { return }
        let elapsed = wakeTime.duration(to: .now).components
        print("[Timing] \(stage): \(elapsed.seconds * 1000 + elapsed.attoseconds / 1_000_000_000_000_000) ms after wake")
    }

    /// Runs `action` whenever `value` changes, using the Observation framework.
    private func watch<T: Equatable>(_ value: @escaping () -> T?, action: @escaping (T?) -> Void) {
        var last = value()
        func track() {
            withObservationTracking {
                _ = value()
            } onChange: { [weak self] in
                guard self != nil else { return }
                Task { @MainActor in
                    let current = value()
                    if current != last {
                        last = current
                        action(current)
                    }
                    track()
                }
            }
        }
        track()
    }
}

/// Hands the Apple loop's spoken turns to the coordinator without the engine owning it.
@MainActor
private final class VoiceAnswerRelay: VoiceQuestionSubmitter {
    weak var owner: CarvisConversationCoordinator?

    func askByVoice(_ text: String) async -> VoiceAnswer {
        guard let owner else {
            return .problem(QuestionProblem(message: "CARVIS could not answer right now. Try again later.", next: .none))
        }
        return await owner.askByVoice(text)
    }

    func askAgain(_ transcript: String, key: String) async -> VoiceAnswer {
        guard let owner else {
            return .problem(QuestionProblem(message: "CARVIS could not answer right now. Try again later.", next: .none))
        }
        return await owner.askAgainByVoice(transcript, key: key)
    }
}
