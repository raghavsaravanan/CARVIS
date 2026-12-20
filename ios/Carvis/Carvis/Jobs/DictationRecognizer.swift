import AVFoundation
import Speech

/// On-device speech recognition for job drafts and the voice confirmation window (M4-9b).
///
/// Privacy (ADR-0012, "Voice-first drafts"): `requiresOnDeviceRecognition` only; where this iPhone does not support it
/// the recognizer never starts, and there is no server fallback. Microphone buffers go straight from the tap to the
/// recognizer and are never kept. Recognized text is handed to `DictationController`, which only puts it in the draft
/// field on screen (or checks it for the confirm phrase); it is not stored, logged or sent.
@MainActor
final class DictationRecognizer {
    enum Failure: Error {
        case speechPermission, microphonePermission, onDeviceUnsupported, recognizerUnavailable, noMicrophone
        case audioBusy
        case alreadyRunning
        case stopped
        case audio(String)
    }

    /// The session's text so far; `settled` after a pause in speech or at the end.
    var onText: ((_ text: String, _ settled: Bool) -> Void)?
    /// The recognizer finished (after `finish()`) or the capture ended by itself.
    var onEnded: (() -> Void)?

    private(set) var isRunning = false

    private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "en-US"))
    private let engine = AVAudioEngine()
    private let box = DictationRequestBox()
    /// The input's loudness for the dictation Dial (J8).
    let meter = MicLevelMeter()
    private let starter = CaptureStarter()
    private var task: SFSpeechRecognitionTask?
    private var taskID = 0
    /// Draft mode keeps one session's segments; confirm mode starts every utterance fresh.
    private var confirmMode = false
    private var committed = ""
    private var current = ""
    private var finishing = false
    private var settleTimer: Task<Void, Never>?
    private var finishTimer: Task<Void, Never>?
    private var observers: [any NSObjectProtocol] = []

    /// Whether this iPhone can dictate at all (on-device recognition for en-US).
    static var onDeviceSupported: Bool {
        SFSpeechRecognizer(locale: Locale(identifier: "en-US"))?.supportsOnDeviceRecognition == true
    }

    /// What is already known without asking: a denied permission or no on-device support.
    static var knownUnavailable: DictationUnavailable? {
        if !onDeviceSupported { return .onDeviceUnsupported }
        switch SFSpeechRecognizer.authorizationStatus() {
        case .denied, .restricted: return .speechDenied
        default: break
        }
        if AVAudioApplication.shared.recordPermission == .denied { return .microphoneDenied }
        return nil
    }

    // MARK: Start and stop

    /// Starts capturing. A `stop()` during any step abandons the start before its next step (throwing `.stopped`).
    func start(confirmMode: Bool) async throws {
        let recognizer = recognizer
        let completed: Bool
        do {
            completed = try await starter.run([
                { [self] in if self.isRunning { throw Failure.alreadyRunning } },
                { guard !AudioOwnership.conversationOwnsAudio else { throw Failure.audioBusy } },
                {
                    guard let recognizer else { throw Failure.recognizerUnavailable }
                    guard recognizer.supportsOnDeviceRecognition else { throw Failure.onDeviceUnsupported }
                },
                { guard await Self.speechAuthorization() == .authorized else { throw Failure.speechPermission } },
                { guard await AVAudioApplication.requestRecordPermission() else { throw Failure.microphonePermission } },
                { guard recognizer?.isAvailable == true else { throw Failure.recognizerUnavailable } },
                {
                    // A call may have taken the audio while permissions were pending.
                    guard !AudioOwnership.conversationOwnsAudio else { throw Failure.audioBusy }
                    do {
                        try await AudioSessionQueue.run {
                            let session = AVAudioSession.sharedInstance()
                            try session.setCategory(.playAndRecord, mode: .measurement,
                                                    options: [.allowBluetoothHFP, .defaultToSpeaker])
                            try session.setActive(true)
                        }
                    } catch {
                        throw Failure.audio(error.localizedDescription)
                    }
                },
                { [self] in try self.startEngine() },
            ])
        } catch Failure.alreadyRunning {
            throw Failure.alreadyRunning
        } catch {
            teardown()
            releaseSession()
            throw error
        }
        guard completed else {
            teardown()
            releaseSession()
            throw Failure.stopped
        }
        self.confirmMode = confirmMode
        committed = ""
        current = ""
        finishing = false
        isRunning = true
        observe()
        beginRecognition()
    }

    private func startEngine() throws {
        do {
            let node = engine.inputNode
            let format = node.outputFormat(forBus: 0)
            guard format.sampleRate > 0 else { throw Failure.noMicrophone }
            meter.reset()
            Self.installTap(on: node, format: format, box: box, meter: meter)
            engine.prepare()
            try engine.start()
        } catch {
            teardown()
            throw (error as? Failure) ?? Failure.audio(error.localizedDescription)
        }
    }

    /// Stops at once: recognition is cancelled, the microphone stopped and the session released. Abandons a start.
    func stop() {
        starter.invalidate()
        teardown()
        releaseSession()
    }

    /// Stops the microphone now and releases it; the recognizer still delivers its last words, then `onEnded`.
    func finish() {
        guard isRunning, !finishing else { return }
        finishing = true
        stopMicrophone()
        releaseSession()
        box.set(nil)?.endAudio()
        finishTimer = Task { [weak self] in
            try? await Task.sleep(for: .seconds(2))
            guard !Task.isCancelled, let self, self.finishing else { return }
            self.end()
        }
    }

    private func end() {
        let wasRunning = isRunning
        teardown()
        if wasRunning { onEnded?() }
    }

    private func stopMicrophone() {
        if engine.isRunning { engine.stop() }
        engine.inputNode.removeTap(onBus: 0)
    }

    private func teardown() {
        settleTimer?.cancel()
        finishTimer?.cancel()
        taskID += 1
        box.set(nil)?.endAudio()
        task?.cancel()
        task = nil
        stopMicrophone()
        observers.forEach(NotificationCenter.default.removeObserver)
        observers = []
        isRunning = false
        finishing = false
        committed = ""
        current = ""
    }

    /// Deactivates the shared session, unless a call owns the audio or the other local capture holds the
    /// microphone (its claim was refused, or it claimed after this stop).
    private func releaseSession() {
        guard !AudioOwnership.conversationOwnsAudio, LocalMicrophone.claims.mayDeactivateSession(.dictation) else { return }
        AudioSessionQueue.runDetached {
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        }
    }

    // MARK: Recognition

    private func beginRecognition() {
        guard isRunning, !finishing, let recognizer else { return }
        settleTimer?.cancel()
        box.set(nil)?.endAudio()
        task?.cancel()
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        request.requiresOnDeviceRecognition = true
        request.addsPunctuation = !confirmMode
        if confirmMode { request.contextualStrings = [ConfirmPhrase.phrase] }
        box.set(request)
        current = ""
        taskID += 1
        let id = taskID
        task = Self.startTask(recognizer: recognizer, request: request) { [weak self] text, isFinal, failed in
            Task { @MainActor [weak self] in self?.handle(text: text, isFinal: isFinal, failed: failed, id: id) }
        }
    }

    private func handle(text: String?, isFinal: Bool, failed: Bool, id: Int) {
        guard isRunning, id == taskID else { return }
        if let text { current = text }
        let whole = DictationText.join(committed, current)
        if finishing {
            if text != nil { onText?(whole, isFinal || failed) }
            if isFinal || failed { end() }
            return
        }
        if isFinal || failed {
            onText?(whole, true)
            guard engine.isRunning else {
                end()
                return
            }
            // A segment ended after a pause: keep its words (draft) or start a fresh utterance (confirm).
            committed = confirmMode ? "" : whole
            if failed && !isFinal {
                // An error (for example no speech yet): start again shortly, never in a tight loop.
                taskID += 1
                let next = taskID
                settleTimer = Task { [weak self] in
                    try? await Task.sleep(for: .milliseconds(300))
                    guard !Task.isCancelled, let self, self.taskID == next else { return }
                    self.beginRecognition()
                }
            } else {
                beginRecognition()
            }
            return
        }
        guard text != nil else { return }
        onText?(whole, false)
        // An utterance settles after a short silence.
        settleTimer?.cancel()
        settleTimer = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(900))
            guard !Task.isCancelled, let self, self.isRunning, self.taskID == id else { return }
            self.onText?(DictationText.join(self.committed, self.current), true)
            if self.confirmMode { self.beginRecognition() }
        }
    }

    private func observe() {
        let center = NotificationCenter.default
        let ended: @Sendable (Notification) -> Void = { [weak self] _ in
            MainActor.assumeIsolated { self?.end() }
        }
        observers.append(center.addObserver(forName: AVAudioSession.interruptionNotification, object: nil,
                                            queue: .main, using: ended))
        observers.append(center.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine,
                                            queue: .main, using: ended))
        observers.append(center.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification, object: nil,
                                            queue: .main, using: ended))
    }

    // MARK: Off the main actor (audio and speech threads)

    private nonisolated static func installTap(on input: AVAudioInputNode, format: AVAudioFormat, box: DictationRequestBox,
                                               meter: MicLevelMeter) {
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
            // One number per buffer for the Dial's rays (J8); the samples themselves are not kept.
            if let channel = buffer.floatChannelData?[0] {
                let samples = UnsafeBufferPointer(start: channel, count: Int(buffer.frameLength))
                meter.push(level: MicLevel.level(rms: MicLevel.rms(samples)))
            }
            box.append(buffer)   // straight to the recognizer; never copied or kept
        }
    }

    private nonisolated static func startTask(
        recognizer: SFSpeechRecognizer,
        request: SFSpeechAudioBufferRecognitionRequest,
        onResult: @escaping @Sendable (String?, Bool, Bool) -> Void
    ) -> SFSpeechRecognitionTask {
        recognizer.recognitionTask(with: request) { result, error in
            onResult(result?.bestTranscription.formattedString, result?.isFinal == true, error != nil)
        }
    }

    private nonisolated static func speechAuthorization() async -> SFSpeechRecognizerAuthorizationStatus {
        await withCheckedContinuation { continuation in
            SFSpeechRecognizer.requestAuthorization { continuation.resume(returning: $0) }
        }
    }
}

/// Hands microphone buffers from the audio thread to the current recognition request.
private final class DictationRequestBox: @unchecked Sendable {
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
