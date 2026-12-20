import AVFoundation
import CallKit
import Observation
import UIKit

/// Runs Bay Mode: feeds `BayModeMachine` what the app, the audio session and the call report, and
/// carries out its effects. One instance, owned above the views.
///
/// The hand-off is the app's existing call start (`CarvisConversationCoordinator.startPhoneConversation()`),
/// called only after the local capture has released the microphone; this type never starts a call itself.
@Observable
@MainActor
final class BayModeController {
    private(set) var machine = BayModeMachine()
    /// "iPhone microphone", "Bluetooth headset", … while capturing.
    private(set) var inputDescription: String?
    /// Wake to a listening call, in seconds, for activations in this app session (memory only; the
    /// developer harness reads them). Needs a live call, which is separately authorized.
    private(set) var wakeToListeningSamples: [Double] = []

    var state: BayModeState { machine.state }
    var isOn: Bool { machine.isOn }

    @ObservationIgnored private let assistant: CarvisConversationCoordinator
    @ObservationIgnored private let listener = BayWakeListener()
    @ObservationIgnored private let callObserver = CXCallObserver()
    @ObservationIgnored private var callDelegate: CallDelegate?
    @ObservationIgnored private var observers: [any NSObjectProtocol] = []
    @ObservationIgnored private var captureGeneration = 0
    @ObservationIgnored private var wakeAt: ContinuousClock.Instant?

    init(assistant: CarvisConversationCoordinator) {
        self.assistant = assistant
        listener.onWake = { [weak self] _ in self?.heardWake() }
        listener.onCaptureEnded = { [weak self] reason in self?.send(.captureFailed("The microphone stopped (\(reason)).")) }
        listener.onRouteChange = { [weak self] _, _, deviceChanged in
            if deviceChanged { self?.send(.routeLost) }
        }
        listener.onInterruption = { [weak self] began, _, _ in
            if began { self?.send(.interruptionBegan) }
        }
        let delegate = CallDelegate { [weak self] in
            // The app's own call is not paused by itself; only another call on the phone pauses Bay Mode.
            guard let self, !self.machine.callActive else { return }
            self.send(.phoneCallActive)
        }
        callDelegate = delegate
        callObserver.setDelegate(delegate, queue: .main)
        observeApp()
        watchCall()
        if UIApplication.shared.applicationState == .active { send(.foreground) }
        #if DEBUG
        if LabBay.isActive, let initial = LabBay.initial {
            // After the lab's session has chosen its workspace (choosing one ends any earlier session, which turns
            // Bay Mode off), report the foreground the lab has and turn Bay Mode on.
            Task { @MainActor [weak self] in
                try? await Task.sleep(for: .seconds(1.6))
                guard let self else { return }
                self.send(.foreground)
                self.send(.enable)
                if initial == "paused" { self.send(.pause) }
            }
        }
        #endif
    }

    // MARK: Controls (T02, T03, T12, V1, V2, V7)

    func enable() { send(.enable) }
    func disable() { send(.disable) }
    func pause() { send(.pause) }
    func resume() { send(.resume) }
    func startCall() { send(.startCallTapped) }
    func cancel() { send(.cancel) }

    // MARK: Machine

    func send(_ event: BayModeEvent) {
        let effects = machine.handle(event)
        effects.forEach(run)
        // Bay Mode keeps the shared microphone claim while it listens or hands off; any other state gives it back.
        if machine.state != .standby && machine.state != .activating { LocalMicrophone.claims.release(.bayMode) }
        if !machine.isOn || event == .disable { wakeAt = nil }
        ScreenAwake.set(.bayMode, machine.keepsScreenAwake)
        if !machine.capturing { inputDescription = nil }
    }

    private func run(_ effect: BayModeEffect) {
        switch effect {
        case .startCapture:
            captureGeneration += 1
            #if DEBUG
            if LabBay.isActive {
                // The fixture backend: no microphone; standby "listens" and may hear one scripted wake.
                inputDescription = "iPhone microphone"
                LabBay.scheduleWake { [weak self] in self?.heardWake() }
                return
            }
            #endif
            // One local capture at a time: while job dictation holds the microphone, Bay Mode pauses with the reason.
            guard LocalMicrophone.claims.claim(.bayMode) else {
                send(.captureFailed("Job dictation is using the microphone. Resume Bay Mode when it is done."))
                return
            }
            let generation = captureGeneration
            Task {
                do {
                    try await listener.start()
                    // The machine may have left standby while permission or the session was pending.
                    guard generation == captureGeneration, machine.capturing else {
                        listener.stop()
                        return
                    }
                    inputDescription = listener.inputDescription
                } catch BayWakeListener.Failure.stopped {
                    return   // stopped while starting; the stop's own effect already applied
                } catch {
                    guard generation == captureGeneration else { return }
                    send(.captureFailed(error.localizedDescription))
                }
            }
        case .stopCapture:
            captureGeneration += 1
            listener.stop()
        case .releaseCapture:
            captureGeneration += 1
            #if DEBUG
            if LabBay.isActive {
                Task {
                    try? await Task.sleep(for: .milliseconds(420))
                    send(.captureReleased)
                }
                return
            }
            #endif
            Task {
                await listener.stopAndRelease()
                send(.captureReleased)
            }
        case .handOffToCall:
            #if DEBUG
            if LabBay.isActive, let start = LabBay.startCall {
                start()
                send(.callStarted)
                return
            }
            #endif
            assistant.startPhoneConversation()
            if assistant.isPhoneCallVisible {
                send(.callStarted)
            } else {
                wakeAt = nil
                send(.callStartFailed(Self.failure(assistant.phoneCallState)))
            }
        case .endCall:
            wakeAt = nil
            #if DEBUG
            if LabBay.isActive, let end = LabBay.endCall {
                end()
                return
            }
            #endif
            assistant.endConversation()
        }
    }

    private func heardWake() {
        guard machine.state == .standby else { return }
        wakeAt = .now
        send(.wake)
    }

    private static func failure(_ state: CarvisConversationCoordinator.PhoneCallState) -> String {
        if case .failed(let reason) = state { return reason }
        return "The call didn't start."
    }

    // MARK: What the app and the call report

    private func observeApp() {
        let center = NotificationCenter.default
        func on(_ name: Notification.Name, _ event: BayModeEvent) {
            observers.append(center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.send(event) }
            })
        }
        on(UIApplication.didBecomeActiveNotification, .foreground)
        on(UIApplication.didEnterBackgroundNotification, .background)
        on(UIApplication.protectedDataWillBecomeUnavailableNotification, .screenLocked)
    }

    /// Any call (the one Bay Mode handed off or one started elsewhere) holds the audio until it is released.
    private func watchCall() {
        withObservationTracking {
            _ = audioBusy
            _ = assistant.phoneCallState
        } onChange: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.callChanged()
                self.watchCall()
            }
        }
    }

    private func callChanged() {
        if let wakeAt, assistant.phoneCallState == .listening {
            wakeToListeningSamples.append(Self.seconds(wakeAt.duration(to: .now)))
            self.wakeAt = nil
        }
        #if DEBUG
        if LabBay.isActive { return }   // the lab's scripted call reports its own start and release
        #endif
        if audioBusy, !machine.callActive {
            send(.callStarted)
        } else if !audioBusy, machine.callActive {
            // A phone call that began during the app's own call (ignored then) still holds the phone:
            // pause for it rather than returning to standby.
            if callObserver.calls.contains(where: { !$0.hasEnded }) { send(.phoneCallActive) }
            send(.callReleased)
        }
    }

    private var audioBusy: Bool { assistant.holdsAudio }

    private static func seconds(_ duration: Duration) -> Double {
        let parts = duration.components
        return Double(parts.seconds) + Double(parts.attoseconds) / 1e18
    }
}

/// A cellular or VoIP call on the phone pauses Bay Mode.
private final class CallDelegate: NSObject, CXCallObserverDelegate {
    private let onActiveCall: @MainActor () -> Void

    init(onActiveCall: @escaping @MainActor () -> Void) { self.onActiveCall = onActiveCall }

    nonisolated func callObserver(_ callObserver: CXCallObserver, callChanged call: CXCall) {
        guard !call.hasEnded else { return }
        MainActor.assumeIsolated { onActiveCall() }
    }
}

/// The one writer of the idle timer. Bay Mode and the developer harness each hold a claim; the screen may
/// sleep only when neither does, and the system value is written only when that changes.
@MainActor
enum ScreenAwake {
    private static var claims = KeepAwakeClaims()

    static func set(_ claim: KeepAwakeClaims.Claim, _ on: Bool) {
        if let keepAwake = claims.set(claim, on) {
            UIApplication.shared.isIdleTimerDisabled = keepAwake
        }
    }
}
