import AVFoundation

/// The one audio session and engine of the voice loop (ADR-0013, roadmap 15 VC-1): `.playAndRecord` with the
/// `.voiceChat` mode and Bluetooth HFP, one `AVAudioEngine` with voice processing (echo cancellation) on its input,
/// one microphone tap, and two player nodes on the same engine for the development voice and the earcons, so the
/// echo canceller hears what CARVIS plays.
///
/// The tap's buffers go only to the current claim holder (`AudioClaims`): Bay Mode's wake listener (`.wake`), job
/// dictation (`.dictation`) or the voice session (`.session`). A session claim preempts the wake listener and
/// dictation; wake and dictation never preempt each other. Buffers are handed straight on and never copied or kept,
/// and nothing here sends audio anywhere.
///
/// Capture stops when the last claim is released, and at once on an audio interruption, a configuration change or a
/// media-services reset: the claim is revoked (`AudioClaims.revoke()`) and the holder is told. Replaces `PhoneAudioRoute` for the Apple loop; that
/// type stays for the dormant provider path until VC-13. Device behaviour needs the owner's iPhone (VC-1 run sheet).
@MainActor
final class VoiceAudioEngine {
    static let shared = VoiceAudioEngine()

    enum Failure: LocalizedError {
        case microphonePermission, audioBusy, refused, noMicrophone, audio(String)

        var errorDescription: String? {
            switch self {
            case .microphonePermission: "Allow microphone access for CARVIS in Settings."
            case .audioBusy: "A call is using the microphone."
            case .refused: "Another CARVIS feature is using the microphone."
            case .noMicrophone: "No microphone is available."
            case .audio(let message): "The microphone couldn't start: \(message)"
            }
        }
    }

    /// What a claim holder is told. `buffer` runs on the audio thread.
    struct Callbacks {
        var buffer: @Sendable (AVAudioPCMBuffer) -> Void
        /// An interruption began (the capture has stopped) or ended (with should-resume).
        var interruption: @MainActor (_ began: Bool, _ reason: String, _ shouldResume: Bool) -> Void = { _, _, _ in }
        /// The route changed: the system reason, the input type now, and whether a device came or went.
        var routeChange: @MainActor (_ reason: String, _ input: String, _ deviceChanged: Bool) -> Void = { _, _, _ in }
        /// The capture stopped by itself (configuration change, media-services reset).
        var ended: @MainActor (String) -> Void = { _ in }
        /// A session claim took the tap; stop quietly.
        var preempted: @MainActor () -> Void = {}
    }

    /// Mono, at the synthesizer's usual rate; the mixer converts it to the hardware rate.
    let playbackFormat = AVAudioFormat(standardFormatWithSampleRate: 22_050, channels: 1)!
    let speechNode = AVAudioPlayerNode()
    let earconNode = AVAudioPlayerNode()

    private(set) var claims = AudioClaims()
    /// "iPhone microphone", "Bluetooth headset", …: the port type, never the device's own name.
    private(set) var inputDescription = "Not started"
    var isRunning: Bool { engine.isRunning }

    private let engine = AVAudioEngine()
    private let router = TapRouter()
    private var callbacks: [AudioClaimant: Callbacks] = [:]
    private var observers: [any NSObjectProtocol] = []
    private var tapInstalled = false
    private var nodesAttached = false

    private init() {}

    // MARK: Claims

    /// Takes the tap for `who`: permission, the shared session, voice processing and the engine, then the tap's
    /// buffers. Throws `.refused` when another claimant holds it and `who` may not preempt.
    func acquire(_ who: AudioClaimant, callbacks: Callbacks) async throws {
        guard await AVAudioApplication.requestRecordPermission() else { throw Failure.microphonePermission }
        // A start abandoned while permission was pending never claims the tap.
        try Task.checkCancellation()
        if who != .session, AudioOwnership.conversationOwnsAudio { throw Failure.audioBusy }
        switch claims.claim(who) {
        case .refused:
            throw Failure.refused
        case .preempted(let earlier):
            router.set(nil)
            let told = self.callbacks.removeValue(forKey: earlier)
            told?.preempted()
        case .granted:
            break
        }
        self.callbacks[who] = callbacks
        do {
            try await startIfNeeded()
        } catch {
            self.callbacks[who] = nil
            claims.release(who)
            stopIfIdle()
            throw error
        }
        // A release (or a preemption) while the engine was starting wins; so does a cancelled start.
        guard claims.holder == who else { throw Failure.refused }
        if Task.isCancelled {
            release(who)
            throw CancellationError()
        }
        router.set(callbacks.buffer)
    }

    /// Gives the tap back, synchronously: the capture stops at once when nobody holds it. The session deactivation is
    /// queued on the audio-session queue (so a later start is ordered after it), unless `who` is the wake listener and
    /// a call or dictation now owns the audio. Releasing a claim not held does nothing.
    func release(_ who: AudioClaimant) {
        guard claims.release(who) else { return }
        router.set(nil)
        callbacks[who] = nil
        stopIfIdle()
        deactivateSession(after: who)
    }

    /// Deactivates the shared session once nobody holds the tap: always after the voice session; after a local capture
    /// (wake, dictation) only if no call owns the audio and the other local capture does not hold the microphone (its
    /// claim was refused, or it claimed after this stop), as `VoiceListener.stop()` does.
    private func deactivateSession(after who: AudioClaimant) {
        guard claims.holder == nil else { return }
        switch who {
        case .session:
            break
        case .wake:
            guard !AudioOwnership.conversationOwnsAudio, LocalMicrophone.claims.mayDeactivateSession(.bayMode) else { return }
        case .dictation:
            guard !AudioOwnership.conversationOwnsAudio, LocalMicrophone.claims.mayDeactivateSession(.dictation) else { return }
        }
        AudioSessionQueue.runDetached {
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        }
    }

    /// `release`, returning once the queued session deactivation has run, so a call can take the microphone.
    func releaseAndWait(_ who: AudioClaimant) async {
        release(who)
        _ = try? await AudioSessionQueue.run {}
    }

    // MARK: Route

    func routeSnapshot() -> PhoneAudioSnapshot {
        let route = AVAudioSession.sharedInstance().currentRoute
        return PhoneAudioSnapshot(input: route.inputs.first.map { Self.input($0.portType) },
                                  output: route.outputs.first.map { Self.output($0.portType) })
    }

    // MARK: Engine

    private func startIfNeeded() async throws {
        if engine.isRunning, tapInstalled { return }
        let input: String
        do {
            input = try await AudioSessionQueue.run {
                let session = AVAudioSession.sharedInstance()
                try session.setCategory(.playAndRecord, mode: .voiceChat,
                                        options: [.allowBluetoothHFP, .defaultToSpeaker])
                try session.setActive(true)
                return Self.describe(session.currentRoute.inputs.first?.portType)
            }
        } catch {
            throw Failure.audio(error.localizedDescription)
        }
        guard claims.holder != nil else { return }   // released while the session was being set up
        do {
            let node = engine.inputNode
            if !node.isVoiceProcessingEnabled { try node.setVoiceProcessingEnabled(true) }
            if !nodesAttached {
                engine.attach(speechNode)
                engine.attach(earconNode)
                engine.connect(speechNode, to: engine.mainMixerNode, format: playbackFormat)
                engine.connect(earconNode, to: engine.mainMixerNode, format: playbackFormat)
                nodesAttached = true
            }
            let format = node.outputFormat(forBus: 0)
            guard format.sampleRate > 0 else { throw Failure.noMicrophone }
            if !tapInstalled {
                Self.installTap(on: node, format: format, router: router)
                tapInstalled = true
            }
            engine.prepare()
            try engine.start()
        } catch {
            teardown()
            throw (error as? Failure) ?? Failure.audio(error.localizedDescription)
        }
        inputDescription = input
        observe()
    }

    private func stopIfIdle() {
        guard claims.holder == nil else { return }
        teardown()
    }

    private func teardown() {
        speechNode.stop()
        earconNode.stop()
        if engine.isRunning { engine.stop() }
        if tapInstalled {
            engine.inputNode.removeTap(onBus: 0)
            tapInstalled = false
        }
        observers.forEach(NotificationCenter.default.removeObserver)
        observers = []
        inputDescription = "Not started"
    }

    /// Stops the capture now, revokes the claim and tells the holder (its later release is a no-op).
    private func endCapture(_ notify: (Callbacks) -> Void) {
        router.set(nil)
        guard let holder = claims.revoke() else {
            teardown()
            return
        }
        let told = callbacks.removeValue(forKey: holder)
        teardown()
        deactivateSession(after: holder)
        if let told { notify(told) }
    }

    // MARK: System notifications while running

    private func observe() {
        guard observers.isEmpty else { return }
        let center = NotificationCenter.default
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
                let detail = BayWakeListener.describe(reason)
                if type == .began {
                    // Capture is released at once on an interruption (ADR-0013); the holder ends or pauses.
                    self.endCapture { $0.interruption(true, detail, false) }
                } else if let holder = self.claims.holder {
                    self.callbacks[holder]?.interruption(false, detail, options?.contains(.shouldResume) == true)
                }
            }
        })
        observers.append(center.addObserver(forName: AVAudioSession.routeChangeNotification, object: nil,
                                            queue: .main) { [weak self] note in
            let raw = note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt
            let reason = raw.flatMap(AVAudioSession.RouteChangeReason.init(rawValue:))
            let input = BayWakeListener.describe(AVAudioSession.sharedInstance().currentRoute.inputs.first?.portType)
            MainActor.assumeIsolated {
                guard let self, let holder = self.claims.holder else { return }
                self.inputDescription = input
                let changed = reason == .newDeviceAvailable || reason == .oldDeviceUnavailable
                self.callbacks[holder]?.routeChange(BayWakeListener.describe(reason), input, changed)
            }
        })
        observers.append(center.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine,
                                            queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.endCapture { $0.ended("audio configuration changed") } }
        })
        observers.append(center.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification, object: nil,
                                            queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.endCapture { $0.ended("media services were reset") } }
        })
    }

    // MARK: Descriptions (types only, no device names)

    nonisolated static func describe(_ port: AVAudioSession.Port?) -> String { BayWakeListener.describe(port) }

    nonisolated static func input(_ port: AVAudioSession.Port) -> PhoneAudioInput {
        switch port {
        case .builtInMic: .builtIn
        case .headsetMic, .lineIn: .wired
        case .bluetoothHFP: .bluetooth
        case .usbAudio: .usb
        default: .unsupported
        }
    }

    nonisolated static func output(_ port: AVAudioSession.Port) -> PhoneAudioOutput {
        switch port {
        case .builtInSpeaker: .speaker
        case .builtInReceiver: .receiver
        case .headphones, .lineOut: .wired
        case .bluetoothHFP, .bluetoothA2DP, .bluetoothLE: .bluetooth
        case .usbAudio: .usb
        default: .unsupported
        }
    }

    // MARK: Off the main actor (audio thread)

    private nonisolated static func installTap(on input: AVAudioInputNode, format: AVAudioFormat, router: TapRouter) {
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
            router.forward(buffer)   // straight to the holder; never copied or kept
        }
    }
}

/// Hands microphone buffers from the audio thread to the current holder's sink.
private nonisolated final class TapRouter: @unchecked Sendable {
    private let lock = NSLock()
    private var sink: (@Sendable (AVAudioPCMBuffer) -> Void)?

    func set(_ new: (@Sendable (AVAudioPCMBuffer) -> Void)?) { lock.withLock { sink = new } }

    func forward(_ buffer: AVAudioPCMBuffer) { lock.withLock { sink }?(buffer) }
}
