import Foundation
import Observation
import UIKit

/// Runs job dictation and the voice confirmation window (M4-9b): feeds `DictationMachine` what the app, the job screen,
/// Bay Mode and the call report, and carries out its effects. One instance, owned above the views.
///
/// Audio ownership: a call always wins. The coordinator calls `callTakingAudio()` before the call configures the audio
/// session, which stops the microphone synchronously; the coordinator and Bay Mode are also observed. Bay Mode and
/// dictation share `LocalMicrophone.claims`, so only one of them captures. Recognized text is held only for the draft
/// field on screen and is cleared when the capture stops.
@Observable
@MainActor
final class DictationController: DraftInput {
    private(set) var machine = DictationMachine()
    /// The latest dictated text for a draft field (memory only, cleared at the next start and when the screen is
    /// left). The job screen merges it into the field; nothing else reads it.
    private(set) var fill: Fill?
    /// The latest voice confirmation. The job screen confirms only if this read-back is still the one on screen.
    private(set) var confirmation: Confirmation?

    struct Fill: Equatable {
        let target: DictationTarget
        let text: String
        let session: Int
    }

    struct Confirmation: Equatable {
        let readBack: DictationReadBack
        let id: Int
    }

    let source: DraftSource = .dictated
    var isAvailable: Bool { machine.isAvailable }
    /// The microphone's smoothed loudness while dictating, read by the Dial at draw time.
    var micLevel: MicLevelMeter { recognizer.meter }
    var state: DictationState { machine.state }

    @ObservationIgnored private let assistant: CarvisConversationCoordinator
    @ObservationIgnored private let bay: BayModeController
    @ObservationIgnored private let recognizer = DictationRecognizer()
    @ObservationIgnored private var observers: [any NSObjectProtocol] = []
    @ObservationIgnored private var limitTask: Task<Void, Never>?
    @ObservationIgnored private var screen: UUID?
    @ObservationIgnored private var confirmations = 0

    init(assistant: CarvisConversationCoordinator, bay: BayModeController) {
        self.assistant = assistant
        self.bay = bay
        assistant.beforeCallTakesAudio = { [weak self] in self?.callTakingAudio() }
        observeApp()
        watchAudioOwners()
        if UIApplication.shared.applicationState == .active { send(.foreground) }
        refreshAvailability()
    }

    // MARK: The job screen

    func screenAppeared(_ id: UUID, readBack: DictationReadBack?) {
        if let screen, screen != id { send(.screenLeft) }
        screen = id
        send(.screenAppeared(readBack))
    }

    func screenLeft(_ id: UUID) {
        guard screen == id else { return }
        screen = nil
        send(.screenLeft)
        fill = nil
        confirmation = nil
    }

    func startDraft(_ target: DictationTarget) {
        syncAudioOwners()
        send(.startDraft(target))
    }

    func readBackShown(_ readBack: DictationReadBack) { send(.readBackShown(readBack)) }
    func readBackHidden() { send(.readBackHidden) }

    func openConfirmWindow() {
        syncAudioOwners()
        send(.openConfirmWindow)
    }

    func stop() { send(.stop) }

    /// The call is about to take the audio: stop now, before it configures the session.
    func callTakingAudio() { send(.callStarted) }

    // MARK: Machine

    func send(_ event: DictationEvent) {
        let effects = machine.handle(event)
        effects.forEach(run)
    }

    private func run(_ effect: DictationEffect) {
        switch effect {
        case .startCapture(let purpose, let session, let limit):
            guard LocalMicrophone.claims.claim(.dictation) else {
                send(.refused(.bayModeHoldsAudio, session: session))
                return
            }
            fill = nil
            recognizer.onText = { [weak self] text, settled in self?.send(.heard(text, settled: settled, session: session)) }
            recognizer.onEnded = { [weak self] in self?.send(.captureEnded(session: session)) }
            Task {
                do {
                    let confirmMode: Bool = if case .confirm = purpose { true } else { false }
                    try await recognizer.start(confirmMode: confirmMode)
                    // The machine may have stopped this session while permission or the session was pending.
                    guard machine.session == session, machine.holdsMicrophone else {
                        recognizer.stop()
                        return
                    }
                    send(.captureStarted(session: session))
                } catch DictationRecognizer.Failure.stopped {
                    return
                } catch {
                    guard machine.session == session else { return }
                    switch error as? DictationRecognizer.Failure {
                    case .audioBusy?: send(.refused(.callHoldsAudio, session: session))
                    case .alreadyRunning?: send(.refused(.alreadyListening, session: session))
                    default: send(.captureFailed(Self.unavailable(error), session: session))
                    }
                }
            }
            limitTask?.cancel()
            limitTask = Task { [weak self] in
                try? await Task.sleep(for: .seconds(limit))
                guard !Task.isCancelled else { return }
                self?.send(.timeLimit(session: session))
            }
        case .stopCapture:
            limitTask?.cancel()
            recognizer.stop()
            LocalMicrophone.claims.release(.dictation)
        case .finishCapture:
            limitTask?.cancel()
            recognizer.finish()
            LocalMicrophone.claims.release(.dictation)
        case .fill(let target, let text):
            fill = Fill(target: target, text: text, session: machine.session)
        case .confirm(let readBack):
            confirmations += 1
            confirmation = Confirmation(readBack: readBack, id: confirmations)
        }
    }

    private static func unavailable(_ error: Error) -> DictationUnavailable {
        switch error as? DictationRecognizer.Failure {
        case .speechPermission?: .speechDenied
        case .microphonePermission?: .microphoneDenied
        case .onDeviceUnsupported?: .onDeviceUnsupported
        case .recognizerUnavailable?: .recognizerUnavailable
        case .noMicrophone?: .noMicrophone
        case .audio(let message)?: .failed("The microphone couldn't start: \(message)")
        default: .failed("Dictation couldn't start. Type instead, or try again.")
        }
    }

    private func refreshAvailability() {
        if let reason = DictationRecognizer.knownUnavailable { send(.availability(reason)) }
    }

    // MARK: What the app, the call and Bay Mode report

    private func observeApp() {
        let center = NotificationCenter.default
        func on(_ name: Notification.Name, _ handle: @escaping @MainActor (DictationController) -> Void) {
            observers.append(center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { if let self { handle(self) } }
            })
        }
        on(UIApplication.didBecomeActiveNotification) { $0.send(.foreground); $0.refreshAvailability() }
        on(UIApplication.didEnterBackgroundNotification) { $0.send(.background) }
        on(UIApplication.protectedDataWillBecomeUnavailableNotification) { $0.send(.background) }
    }

    private func watchAudioOwners() {
        withObservationTracking {
            _ = assistant.holdsAudio
            _ = bay.state
        } onChange: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.syncAudioOwners()
                self.watchAudioOwners()
            }
        }
    }

    /// Brings the machine up to date with the call and Bay Mode right now (also checked just before every start).
    private func syncAudioOwners() {
        let call = assistant.holdsAudio || AudioOwnership.conversationOwnsAudio
        if call != machine.callActive { send(call ? .callStarted : .callReleased) }
        let bayHolds: Bool = switch bay.state {
        case .standby, .activating, .inCall, .waiting: true
        case .off, .paused: false
        }
        if bayHolds != machine.bayModeActive { send(.bayModeHoldsAudio(bayHolds)) }
    }
}
