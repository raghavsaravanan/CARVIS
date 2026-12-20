import AVFoundation

/// The voice session's claim on the shared engine (`VoiceAudioEngine`, claim `.session`), feeding the tap to the
/// on-device recognizer. Speech permission and on-device support are checked before the microphone is taken.
/// Releasing hands the audio back to playback and to Bay Mode (`AudioOwnership`), as `PhoneAudioRoute.release()` does.
@MainActor
final class AppleSessionAudio: VoiceSessionAudio {
    private let engine: VoiceAudioEngine
    private let stt: AppleSTTStream
    private var held = false
    private var interrupted = false

    init(engine: VoiceAudioEngine, stt: AppleSTTStream) {
        self.engine = engine
        self.stt = stt
    }

    func acquire(onInterrupted: @escaping @MainActor (String) -> Void,
                 onRouteChange: @escaping @MainActor () -> Void) async throws {
        try await AppleSTTStream.prepare()
        try Task.checkCancellation()   // abandoned while speech permission was pending
        interrupted = false
        let stt = stt
        var callbacks = VoiceAudioEngine.Callbacks(buffer: { buffer in stt.append(buffer) })
        callbacks.interruption = { [weak self] began, reason, _ in
            guard began else { return }
            self?.interrupted = true
            onInterrupted(reason)
        }
        callbacks.routeChange = { _, _, _ in onRouteChange() }
        callbacks.ended = { [weak self] reason in
            self?.interrupted = true
            onInterrupted(reason)
        }
        callbacks.preempted = {}
        try await engine.acquire(.session, callbacks: callbacks)
        held = true
    }

    func status() -> VoiceRouteStatus {
        PhoneAudioRoutePolicy.status(permissionGranted: held, interrupted: interrupted, route: engine.routeSnapshot())
    }

    func release() async {
        stt.stop()
        held = false
        interrupted = false
        await engine.releaseAndWait(.session)
        AudioOwnership.conversationOwnsAudio = false
        SystemSpeechOutput.usePlaybackSession()
    }
}
