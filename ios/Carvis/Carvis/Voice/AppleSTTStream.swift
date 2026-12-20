import AVFoundation
import Speech

/// Apple on-device speech recognition for the voice session (ADR-0013, VC-1: Apple first). `requiresOnDeviceRecognition`
/// only, failing closed where this iPhone does not support it, so no audio leaves the device. Buffers arrive from the
/// shared engine's tap (`VoiceAudioEngine`, claim `.session`) through `append(_:)` and go straight to the current
/// request; they are never copied or kept. Results go to `VoiceTurnEngine` and are not logged.
///
/// A recognition is restarted when it finishes (the next words become a new fragment that the end-of-turn detector
/// merges) and well before Apple's one-minute limit.
@MainActor
final class AppleSTTStream: STTStream {
    var onResult: ((String, Bool) -> Void)?
    var onFailure: ((String) -> Void)?

    private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "en-US"))
    private let box = STTRequestBox()
    private var task: SFSpeechRecognitionTask?
    private var taskID = 0
    private var running = false
    private var rollover: Task<Void, Never>?
    /// Recognitions in a row that failed without a word; a recognizer that keeps failing ends the session.
    private var silentFailures = 0

    /// Whether this iPhone can recognize en-US speech on the device at all.
    static var onDeviceSupported: Bool {
        SFSpeechRecognizer(locale: Locale(identifier: "en-US"))?.supportsOnDeviceRecognition == true
    }

    /// Speech-recognition permission and on-device support, checked before the session takes the microphone.
    static func prepare() async throws {
        let status = await withCheckedContinuation { continuation in
            SFSpeechRecognizer.requestAuthorization { continuation.resume(returning: $0) }
        }
        guard status == .authorized else {
            throw ConversationSetupError.message("Allow speech recognition for CARVIS in Settings.")
        }
        guard onDeviceSupported else {
            throw ConversationSetupError.message("This iPhone can't recognize speech on the device, so voice stays off. Type your question instead.")
        }
    }

    /// The tap's sink (audio thread).
    nonisolated func append(_ buffer: AVAudioPCMBuffer) { box.append(buffer) }

    func start() {
        running = true
        silentFailures = 0
        begin()
    }

    func stop() {
        running = false
        end()
    }

    private func begin() {
        end()
        guard running else { return }
        guard let recognizer, recognizer.supportsOnDeviceRecognition, recognizer.isAvailable else {
            running = false
            onFailure?("On-device speech recognition isn't available right now.")
            return
        }
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        request.requiresOnDeviceRecognition = true
        request.addsPunctuation = false
        request.contextualStrings = ["CARVIS", "Hey CARVIS", "go ahead"]
        box.set(request)
        taskID += 1
        let id = taskID
        task = Self.startTask(recognizer: recognizer, request: request) { [weak self] text, isFinal, error in
            // "No speech detected" (1110) is ordinary silence, not a failure.
            let failed = error != nil && error != Self.noSpeechCode
            Task { @MainActor [weak self] in
                self?.handle(text: text, isFinal: isFinal || error != nil, failed: failed, id: id)
            }
        }
        rollover = Task { [weak self] in
            try? await Task.sleep(for: .seconds(45))
            guard !Task.isCancelled, let self, self.taskID == id, self.running else { return }
            self.begin()
        }
    }

    private func end() {
        rollover?.cancel()
        rollover = nil
        taskID += 1
        box.set(nil)?.endAudio()
        task?.cancel()
        task = nil
    }

    private func handle(text: String?, isFinal: Bool, failed: Bool, id: Int) {
        guard running, id == taskID else { return }
        if let text, !text.isEmpty {
            silentFailures = 0
            onResult?(text, isFinal)
        }
        guard isFinal || failed else { return }
        if failed, text?.isEmpty ?? true {
            silentFailures += 1
            if silentFailures >= 5 {
                running = false
                end()
                onFailure?("Speech recognition stopped working. Try again.")
                return
            }
        }
        // A finished or failed recognition (including "no speech") starts the next fragment.
        begin()
    }

    private nonisolated static func startTask(
        recognizer: SFSpeechRecognizer,
        request: SFSpeechAudioBufferRecognitionRequest,
        onResult: @escaping @Sendable (String?, Bool, Int?) -> Void
    ) -> SFSpeechRecognitionTask {
        recognizer.recognitionTask(with: request) { result, error in
            onResult(result?.bestTranscription.formattedString, result?.isFinal == true, error.map { ($0 as NSError).code })
        }
    }

    private nonisolated static let noSpeechCode = 1110
}

/// Hands microphone buffers from the audio thread to the current recognition request.
private nonisolated final class STTRequestBox: @unchecked Sendable {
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
