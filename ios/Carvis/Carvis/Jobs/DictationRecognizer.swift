import AVFoundation
import Speech

/// On-device speech recognition for job drafts and the voice confirmation window (M4-9b).
///
/// Privacy (ADR-0012, "Voice-first drafts"): `requiresOnDeviceRecognition` only; where this iPhone does not support it
/// the recognizer never starts, and there is no server fallback. Microphone buffers go straight from the tap to the
/// recognizer and are never kept. Recognized text is handed to `DictationController`, which only puts it in the draft
/// field on screen (or checks it for the confirm phrase); it is not stored, logged or sent.
///
/// Since VC-1 (ADR-0013) it listens on the shared audio engine's tap (`VoiceAudioEngine`, claim `.dictation`) instead of
/// its own engine and session: wake, dictation and the voice session share one engine through claims. The voice
/// session's claim preempts dictation (a call always wins); Bay Mode's wake claim and dictation never preempt each other.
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
    private let audio = VoiceAudioEngine.shared
    private let box = DictationRequestBox()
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
                { [self] in
                    // A call may have taken the audio while permissions were pending.
                    guard !AudioOwnership.conversationOwnsAudio else { throw Failure.audioBusy }
                    try await self.claimTap()
                },
            ])
        } catch Failure.alreadyRunning {
            throw Failure.alreadyRunning
        } catch {
            teardown()
            throw error
        }
        guard completed else {
            teardown()
            throw Failure.stopped
        }
        self.confirmMode = confirmMode
        committed = ""
        current = ""
        finishing = false
        isRunning = true
        beginRecognition()
    }

    /// The shared engine's tap, for dictation. Its buffers go straight to the current recognition request. An
    /// interruption, a configuration change, a media-services reset or the voice session's claim ends the capture.
    private func claimTap() async throws {
        let box = box
        var callbacks = VoiceAudioEngine.Callbacks(buffer: { buffer in box.append(buffer) })
        callbacks.interruption = { [weak self] began, _, _ in if began { self?.end() } }
        callbacks.ended = { [weak self] _ in self?.end() }
        callbacks.preempted = { [weak self] in self?.end() }
        do {
            try await audio.acquire(.dictation, callbacks: callbacks)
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

    /// Stops at once: recognition is cancelled and the shared tap given back (the engine deactivates the session
    /// unless a call owns the audio or Bay Mode holds the microphone). Abandons a start.
    func stop() {
        starter.invalidate()
        teardown()
    }

    /// Stops the microphone now and releases it; the recognizer still delivers its last words, then `onEnded`.
    func finish() {
        guard isRunning, !finishing else { return }
        finishing = true
        stopMicrophone()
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
        audio.release(.dictation)
    }

    private func teardown() {
        settleTimer?.cancel()
        finishTimer?.cancel()
        taskID += 1
        box.set(nil)?.endAudio()
        task?.cancel()
        task = nil
        stopMicrophone()
        isRunning = false
        finishing = false
        committed = ""
        current = ""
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
            guard audio.isRunning, audio.claims.holder == .dictation else {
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

    // MARK: Off the main actor (audio and speech threads)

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
private nonisolated final class DictationRequestBox: @unchecked Sendable {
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
