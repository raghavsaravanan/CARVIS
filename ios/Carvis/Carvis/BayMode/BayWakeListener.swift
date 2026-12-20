import AVFoundation
import Speech

/// Bay Mode's local wake-word listener on the iPhone microphone or a connected headset (HFP).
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
    private let engine = AVAudioEngine()
    private let box = BayRequestBox()
    private var task: SFSpeechRecognitionTask?
    private var taskID = 0
    private var gate = BayWakeGate()
    private let starter = CaptureStarter()
    private var restartTimer: Task<Void, Never>?
    private var silenceTimer: Task<Void, Never>?
    private var observers: [any NSObjectProtocol] = []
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
                {
                    // A call may have taken the audio while permissions were pending.
                    guard !AudioOwnership.conversationOwnsAudio else { throw Failure.audioBusy }
                    do {
                        input = try await AudioSessionQueue.run {
                            let session = AVAudioSession.sharedInstance()
                            try session.setCategory(.playAndRecord, mode: .measurement,
                                                    options: [.allowBluetoothHFP, .defaultToSpeaker])
                            try session.setActive(true)
                            return Self.describe(session.currentRoute.inputs.first?.portType)
                        }
                    } catch {
                        throw Failure.audio(error.localizedDescription)
                    }
                },
                { [self] in try self.startEngine() },
            ])
        } catch Failure.alreadyRunning {
            return
        } catch {
            teardown()
            releaseSession()
            throw error
        }
        guard completed else {
            // Stopped while starting: whatever the attempt set up is released again.
            teardown()
            releaseSession()
            throw Failure.stopped
        }
        inputDescription = input
        isRunning = true
        observe()
        beginRecognition()
    }

    private func startEngine() throws {
        do {
            let node = engine.inputNode
            let format = node.outputFormat(forBus: 0)
            guard format.sampleRate > 0 else { throw Failure.noMicrophone }
            Self.installTap(on: node, format: format, box: box)
            engine.prepare()
            try engine.start()
        } catch {
            teardown()
            throw (error as? Failure) ?? Failure.audio(error.localizedDescription)
        }
    }

    /// Stops listening (and abandons a start in progress). The session is left for whoever uses audio next.
    func stop() {
        starter.invalidate()
        teardown()
        releaseSession()
    }

    /// Stops listening and returns once iOS has released the microphone, so a call can take it.
    func stopAndRelease() async {
        starter.invalidate()
        teardown()
        guard !AudioOwnership.conversationOwnsAudio, LocalMicrophone.claims.mayDeactivateSession(.bayMode) else { return }
        _ = try? await AudioSessionQueue.run {
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        }
    }

    /// Deactivates the shared session, unless a call owns the audio or the other local capture holds the
    /// microphone (its claim was refused, or it claimed after this stop) (as `VoiceListener.stop()` does).
    private func releaseSession() {
        guard !AudioOwnership.conversationOwnsAudio, LocalMicrophone.claims.mayDeactivateSession(.bayMode) else { return }
        AudioSessionQueue.runDetached {
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        }
    }

    private func teardown() {
        endRecognition()
        if engine.isRunning { engine.stop() }
        engine.inputNode.removeTap(onBus: 0)
        observers.forEach(NotificationCenter.default.removeObserver)
        observers = []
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
            guard engine.isRunning else {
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

    // MARK: System notifications while running

    private func observe() {
        let center = NotificationCenter.default
        observers.append(center.addObserver(forName: AVAudioSession.routeChangeNotification, object: nil,
                                            queue: .main) { [weak self] note in
            let raw = note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt
            let reason = raw.flatMap(AVAudioSession.RouteChangeReason.init(rawValue:))
            let input = Self.describe(AVAudioSession.sharedInstance().currentRoute.inputs.first?.portType)
            MainActor.assumeIsolated {
                guard let self, self.isRunning else { return }
                self.inputDescription = input
                let changed = reason == .newDeviceAvailable || reason == .oldDeviceUnavailable
                self.onRouteChange?(Self.describe(reason), input, changed)
            }
        })
        observers.append(center.addObserver(forName: AVAudioSession.interruptionNotification, object: nil,
                                            queue: .main) { [weak self] note in
            let info = note.userInfo ?? [:]
            let type = (info[AVAudioSessionInterruptionTypeKey] as? UInt).flatMap(AVAudioSession.InterruptionType.init)
            let reason = (info[AVAudioSessionInterruptionReasonKey] as? UInt)
                .flatMap(AVAudioSession.InterruptionReason.init(rawValue:))
            let options = (info[AVAudioSessionInterruptionOptionKey] as? UInt)
                .map(AVAudioSession.InterruptionOptions.init(rawValue:))
            MainActor.assumeIsolated {
                guard let self, let type else { return }
                self.onInterruption?(type == .began, Self.describe(reason), options?.contains(.shouldResume) == true)
            }
        })
        observers.append(center.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine,
                                            queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.endWithReason("audio configuration changed") }
        })
        observers.append(center.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification, object: nil,
                                            queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.endWithReason("media services were reset") }
        })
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

    private nonisolated static func installTap(on input: AVAudioInputNode, format: AVAudioFormat, box: BayRequestBox) {
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
            box.append(buffer)   // straight to the recognizer; never copied or kept
        }
    }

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
private final class BayRequestBox: @unchecked Sendable {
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
