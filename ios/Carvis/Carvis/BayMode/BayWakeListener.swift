import AVFoundation
import Speech

/// Bay Mode's local wake-word listener on the iPhone microphone or a connected headset (HFP).
///
/// Since VC-1 (ADR-0013) it listens on the shared audio engine's tap (`VoiceAudioEngine`, claim `.wake`) instead of
/// its own engine and session, so wake, dictation and the voice session share one engine; the voice session's claim
/// preempts it, and Bay Mode's hand-off releases it before the session takes the microphone.
///
/// Privacy (roadmap 15; Figma 52:1052): on-device recognition only, failing closed where the iPhone does
/// not support it. Audio buffers go straight from the microphone tap to the recognizer and are never kept.
/// Each recognizer result is checked for the wake phrase (`BayWakeGate`) and dropped: no transcript is
/// stored, shown, logged or uploaded. Nothing leaves the phone before the wake phrase.
///
/// It reports what happened; `BayModeController` (and the developer harness) decide what to do about it.
@MainActor
final class BayWakeListener {
    enum Failure: LocalizedError {
        case speechPermission, microphonePermission, onDeviceUnsupported, recognizerUnavailable, noMicrophone
        case audioBusy
        case alreadyRunning
        case stopped
        case audio(String)

        var errorDescription: String? {
            switch self {
            case .speechPermission: "Allow speech recognition for CARVIS in Settings."
            case .microphonePermission: "Allow microphone access for CARVIS in Settings."
            case .onDeviceUnsupported: "This iPhone can't recognize speech on the device, so Bay Mode stays off."
            case .recognizerUnavailable: "On-device speech recognition isn't available right now."
            case .noMicrophone: "No microphone is available."
            case .audioBusy: "A call is using the microphone."
            case .alreadyRunning: "Already listening."
            case .stopped: "Stopped before the microphone started."
            case .audio(let message): "The microphone couldn't start: \(message)"
            }
        }
    }

    /// A wake, with the seconds from the first recognized word of the utterance (local stage only).
    var onWake: ((Double?) -> Void)?
    /// The capture stopped by itself (engine stopped, configuration change, media services reset).
    var onCaptureEnded: ((String) -> Void)?
    /// Route change while running: the system reason, the input type now, and whether a device came or went.
    var onRouteChange: ((_ reason: String, _ input: String, _ deviceChanged: Bool) -> Void)?
    /// Interruption while running: began (with the system reason) or ended (with should-resume).
    var onInterruption: ((_ began: Bool, _ detail: String, _ shouldResume: Bool) -> Void)?

    private(set) var isRunning = false
    /// "iPhone microphone", "Bluetooth headset", …: the port type, never the device's own name.
    private(set) var inputDescription = "Not started"

    private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "en-US"))
    private let audio = VoiceAudioEngine.shared
    private let box = BayRequestBox()
    private var task: SFSpeechRecognitionTask?
    private var taskID = 0
    private var gate = BayWakeGate()
    private let starter = CaptureStarter()
    private var restartTimer: Task<Void, Never>?
    private var silenceTimer: Task<Void, Never>?
    private let clock = ContinuousClock()
    private let origin = ContinuousClock.now

    /// Whether this iPhone can run the listener at all (on-device recognition for en-US).
    static var onDeviceSupported: Bool {
        SFSpeechRecognizer(locale: Locale(identifier: "en-US"))?.supportsOnDeviceRecognition == true
    }

    // MARK: Start and stop

    /// Starts listening. One start runs at a time; a `stop()` while it waits abandons it before its next
    /// step (throwing `.stopped`), so it never installs a second tap or captures after being stopped.
    func start() async throws {
        let recognizer = recognizer
        var input = "No input"
        let completed: Bool
        do {
            completed = try await starter.run([
                { [self] in if self.isRunning { throw Failure.alreadyRunning } },
                { guard !AudioOwnership.conversationOwnsAudio else { throw Failure.audioBusy } },
                { guard await Self.speechAuthorization() == .authorized else { throw Failure.speechPermission } },
                { guard await AVAudioApplication.requestRecordPermission() else { throw Failure.microphonePermission } },
                {
                    guard let recognizer else { throw Failure.recognizerUnavailable }
                    guard recognizer.supportsOnDeviceRecognition else { throw Failure.onDeviceUnsupported }
                    guard recognizer.isAvailable else { throw Failure.recognizerUnavailable }
                },
                { [self] in
                    // A call may have taken the audio while permissions were pending.
                    guard !AudioOwnership.conversationOwnsAudio else { throw Failure.audioBusy }
                    try await self.claimTap()
                    input = self.audio.inputDescription
                },
            ])
        } catch Failure.alreadyRunning {
            return
        } catch {
            teardown()
            throw error
        }
        guard completed else {
            // Stopped while starting: whatever the attempt set up is released again.
            teardown()
            throw Failure.stopped
        }
        inputDescription = input
        isRunning = true
        beginRecognition()
    }

    /// The shared engine's tap, for the wake listener. Its buffers go straight to the current recognition request.
    private func claimTap() async throws {
        let box = box
        var callbacks = VoiceAudioEngine.Callbacks(buffer: { buffer in box.append(buffer) })
        callbacks.interruption = { [weak self] began, reason, shouldResume in
            guard let self, self.isRunning else { return }
            self.onInterruption?(began, reason, shouldResume)
        }
        callbacks.routeChange = { [weak self] reason, input, changed in
            guard let self, self.isRunning else { return }
            self.inputDescription = input
            self.onRouteChange?(reason, input, changed)
        }
        callbacks.ended = { [weak self] reason in self?.endWithReason(reason) }
        // The voice session took the tap: a quiet stop (Bay Mode sees the session as a call and leaves standby).
        callbacks.preempted = { [weak self] in self?.teardown(releasing: false) }
        do {
            try await audio.acquire(.wake, callbacks: callbacks)
        } catch VoiceAudioEngine.Failure.audioBusy, VoiceAudioEngine.Failure.refused {
            throw Failure.audioBusy
        } catch VoiceAudioEngine.Failure.microphonePermission {
            throw Failure.microphonePermission
        } catch VoiceAudioEngine.Failure.noMicrophone {
            throw Failure.noMicrophone
        } catch {
            throw Failure.audio(error.localizedDescription)
        }
    }

    /// Stops listening (and abandons a start in progress). The shared engine deactivates the session unless a call
    /// owns the audio or the other local capture holds the microphone (as `VoiceListener.stop()` does).
    func stop() {
        starter.invalidate()
        teardown()
    }

    /// Stops listening and returns once iOS has released the microphone, so a call can take it.
    func stopAndRelease() async {
        starter.invalidate()
        teardown(releasing: false)
        await audio.releaseAndWait(.wake)
    }

    /// Ends recognition and gives the shared tap back (`releasing`), synchronously.
    private func teardown(releasing: Bool = true) {
        endRecognition()
        if releasing { audio.release(.wake) }
        isRunning = false
        gate = BayWakeGate()
    }

    // MARK: Recognition

    private func beginRecognition() {
        guard isRunning, let recognizer else { return }
        endRecognition()
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        request.requiresOnDeviceRecognition = true
        request.contextualStrings = ["CARVIS", "Hey CARVIS"]
        request.addsPunctuation = false
        box.set(request)
        gate.newUtterance()
        taskID += 1
        let id = taskID
        task = Self.startTask(recognizer: recognizer, request: request) { [weak self] text, ended in
            Task { @MainActor [weak self] in self?.handle(text: text, ended: ended, id: id) }
        }
        // Apple limits one recognition to about a minute: start fresh well before that.
        restartTimer = Task { [weak self] in
            try? await Task.sleep(for: .seconds(45))
            guard !Task.isCancelled, let self, self.taskID == id else { return }
            self.beginRecognition()
        }
    }

    private func endRecognition() {
        restartTimer?.cancel()
        silenceTimer?.cancel()
        taskID += 1
        box.set(nil)?.endAudio()
        task?.cancel()
        task = nil
    }

    /// `text` is checked and dropped here; it is not stored anywhere.
    private func handle(text: String?, ended: Bool, id: Int) {
        guard isRunning, id == taskID else { return }
        if let text, let detection = gate.evaluate(text, now: seconds()) {
            onWake?(detection)
            restart(after: .milliseconds(300))   // a new utterance for the next wake
            return
        }
        if ended {
            guard audio.isRunning, audio.claims.holder == .wake else {
                endWithReason("the microphone stopped")
                return
            }
            restart(after: .milliseconds(300))
            return
        }
        // An utterance ends after a short silence, so the next one starts clean ("must start the utterance").
        silenceTimer?.cancel()
        silenceTimer = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(1200))
            guard !Task.isCancelled, let self, self.taskID == id else { return }
            self.beginRecognition()
        }
    }

    private func restart(after delay: Duration) {
        endRecognition()
        let next = taskID
        restartTimer = Task { [weak self] in
            try? await Task.sleep(for: delay)
            guard !Task.isCancelled, let self, self.taskID == next else { return }
            self.beginRecognition()
        }
    }

    private func endWithReason(_ reason: String) {
        guard isRunning else { return }
        teardown()
        onCaptureEnded?(reason)
    }

    private func seconds() -> Double {
        let elapsed = origin.duration(to: clock.now).components
        return Double(elapsed.seconds) + Double(elapsed.attoseconds) / 1e18
    }

    // MARK: Descriptions (types only, no device names)

    nonisolated static func describe(_ port: AVAudioSession.Port?) -> String {
        switch port {
        case .builtInMic?: "iPhone microphone"
        case .bluetoothHFP?: "Bluetooth headset"
        case .headsetMic?: "Wired headset"
        case .usbAudio?: "USB audio"
        case .carAudio?: "Car audio"
        case nil: "No input"
        default: "Other input"
        }
    }

    nonisolated static func describe(_ reason: AVAudioSession.RouteChangeReason?) -> String {
        switch reason {
        case .newDeviceAvailable?: "new device available"
        case .oldDeviceUnavailable?: "old device unavailable"
        case .categoryChange?: "category change"
        case .override?: "override"
        case .wakeFromSleep?: "wake from sleep"
        case .noSuitableRouteForCategory?: "no suitable route"
        case .routeConfigurationChange?: "route configuration change"
        default: "unknown"
        }
    }

    nonisolated static func describe(_ reason: AVAudioSession.InterruptionReason?) -> String {
        switch reason {
        case .default?: "another app or a call"
        case .builtInMicMuted?: "built-in microphone muted"
        case .routeDisconnected?: "route disconnected"
        case nil: "no reason given"
        default: "other"
        }
    }

    // MARK: Off the main actor (audio and speech threads)

    private nonisolated static func startTask(
        recognizer: SFSpeechRecognizer,
        request: SFSpeechAudioBufferRecognitionRequest,
        onResult: @escaping @Sendable (String?, Bool) -> Void
    ) -> SFSpeechRecognitionTask {
        recognizer.recognitionTask(with: request) { result, error in
            onResult(result?.bestTranscription.formattedString, error != nil || result?.isFinal == true)
        }
    }

    private nonisolated static func speechAuthorization() async -> SFSpeechRecognizerAuthorizationStatus {
        await withCheckedContinuation { continuation in
            SFSpeechRecognizer.requestAuthorization { continuation.resume(returning: $0) }
        }
    }
}

/// Hands microphone buffers from the audio thread to the current recognition request.
private nonisolated final class BayRequestBox: @unchecked Sendable {
    private let lock = NSLock()
    private var request: SFSpeechAudioBufferRecognitionRequest?

    @discardableResult
    func set(_ new: SFSpeechAudioBufferRecognitionRequest?) -> SFSpeechAudioBufferRecognitionRequest? {
        lock.withLock {
            let old = request
            request = new
            return old
        }
    }

    func append(_ buffer: AVAudioPCMBuffer) {
        lock.withLock { request }?.append(buffer)
    }
}
