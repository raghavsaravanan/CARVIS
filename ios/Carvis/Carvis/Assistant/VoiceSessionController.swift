import Foundation

/// The session's hold on the shared audio engine (`VoiceAudioEngine`, claim `.session`), as the controller sees it.
/// The real adapter is `AppleSessionAudio`; tests use a fake.
@MainActor
protocol VoiceSessionAudio: AnyObject {
    /// Microphone permission, the shared `.playAndRecord` / `.voiceChat` session, voice processing, and the tap for the
    /// session. `onInterrupted` reports an audio interruption (the capture has already stopped); `onRouteChange` any
    /// route change while held.
    func acquire(onInterrupted: @escaping @MainActor (String) -> Void,
                 onRouteChange: @escaping @MainActor () -> Void) async throws
    func status() -> VoiceRouteStatus
    /// Stops the capture and gives the audio back. Safe to call more than once.
    func release() async
}

/// One vendor-free voice session (ADR-0013, roadmap 15 VC-1): no provider call, no bind, no audio egress. A
/// `VoiceTurnEngine` runs its turns; this type owns the session's audio claim and lifecycle and reports it as
/// `VoiceSessionEvent`s, which the coordinator feeds to `ConversationMachine` exactly as it does for the dormant Vapi
/// path (`VapiCallController`).
///
/// Capture is released on End, on sign-out and on an audio interruption: each closes the engine (dropping any reply
/// still in flight, gate A13) and ends in `shutdown()`, which releases the claim.
@MainActor
final class VoiceSessionController {
    var onEvent: ((VoiceSessionEvent) -> Void)?
    /// The live session's turn phase, for `ConversationMachine.turn`.
    var onTurn: ((VoiceTurnPhase) -> Void)?

    let engine: VoiceTurnEngine
    private let audio: any VoiceSessionAudio
    private var attempt = 0
    private var startTask: Task<Void, Never>?
    private var routeTask: Task<Void, Never>?
    private var acquired = false
    private var routeReady = false
    private var shuttingDown = false
    /// Set between `.connected` and the session's close, so exactly one `.ended` is reported.
    private var live = false

    /// Starts that were abandoned (End, sign-out, a vehicle switch or shutdown while acquiring) and whose acquire has
    /// not returned yet. Each releases whatever its acquire took when it returns, so no capture outlives its session.
    private var abandonedStarts = 0

    /// True from a start until its shutdown completes, and until every abandoned start has released its audio.
    var isBusy: Bool { startTask != nil || acquired || shuttingDown || abandonedStarts > 0 }

    init(audio: any VoiceSessionAudio, engine: VoiceTurnEngine) {
        self.audio = audio
        self.engine = engine
        engine.onPhase = { [weak self] phase in self?.onTurn?(phase) }
        engine.onClosed = { [weak self] reason in self?.engineClosed(reason) }
    }

    /// Takes the session's audio. Reports `.connected` once the capture is acquired, or `.startFailed`.
    func start() {
        guard !isBusy else { return }
        attempt += 1
        let token = attempt
        startTask = Task { [weak self] in
            guard let self else { return }
            do {
                try await audio.acquire(
                    onInterrupted: { [weak self] reason in self?.interrupted(token, reason: reason) },
                    onRouteChange: { [weak self] in self?.routeChanged(token) })
                guard token == attempt, !Task.isCancelled else {
                    // Abandoned while acquiring: the acquire still completed, so give the audio straight back.
                    await audio.release()
                    abandonedStarts -= 1
                    return
                }
                acquired = true
                startTask = nil
                live = true
                onEvent?(.connected)
            } catch {
                guard token == attempt, !Task.isCancelled else {
                    abandonedStarts -= 1
                    return
                }
                startTask = nil
                onEvent?(.startFailed(error.localizedDescription))
            }
        }
    }

    /// Gives up the start in progress without waiting for its acquire: the task is cancelled (the real acquire checks
    /// cancellation before it claims the tap) and releases the audio itself if the acquire completes anyway.
    private func abandonStart() {
        guard let starting = startTask else { return }
        startTask = nil
        attempt += 1
        abandonedStarts += 1
        starting.cancel()
    }

    /// Checks the route; the first good route opens the session's first turn.
    func verifyRoute() {
        routeTask?.cancel()
        let token = attempt
        routeTask = Task { [weak self] in
            guard let self else { return }
            for tries in 1...40 {
                guard !Task.isCancelled, token == attempt, live else { return }
                switch audio.status() {
                case .ready:
                    routeBecameReady()
                    return
                case .unavailable(let reason):
                    if tries == 40 { onEvent?(.routeLost(reason)) }
                }
                try? await Task.sleep(for: .milliseconds(100))
            }
        }
    }

    func setMicrophoneMuted(_ muted: Bool) { engine.setMuted(muted) }

    /// Tap to talk (or to interrupt CARVIS) inside the session.
    func tap() { if live { engine.tap() } }

    /// End, from the technician (or sign-out): closes the session; `.ended` follows once.
    func end() { close(.ended) }

    /// Closes the session for a reason (sign-out, vehicle switch). A start still acquiring is abandoned.
    func close(_ reason: VoiceSessionCloseReason) {
        if live, engine.isOpen {
            engine.close(reason)
            return
        }
        if live {
            live = false
            onEvent?(.ended(Self.message(reason)))
            return
        }
        if startTask != nil {
            abandonStart()
            onEvent?(.ended(Self.message(reason)))
        }
    }

    /// Releases the capture and reports `.shutdownComplete`. Any reply still in flight is dropped (the engine is closed).
    func shutdown() {
        guard !shuttingDown else { return }
        shuttingDown = true
        abandonStart()
        attempt += 1
        routeTask?.cancel()
        routeTask = nil
        routeReady = false
        live = false
        if engine.isOpen { engine.close(.ended) }
        Task { [weak self] in
            guard let self else { return }
            await audio.release()
            acquired = false
            shuttingDown = false
            onEvent?(.shutdownComplete)
        }
    }

    // MARK: Private

    private func routeBecameReady() {
        guard !routeReady else { return }
        routeReady = true
        if !engine.isOpen { engine.open() }
        onEvent?(.routeReady)
    }

    private func routeChanged(_ token: Int) {
        guard token == attempt, live else { return }
        switch audio.status() {
        case .ready:
            routeBecameReady()
        case .unavailable(let reason):
            guard routeReady else { return }
            routeReady = false
            onEvent?(.routeLost(reason))
        }
    }

    /// ADR-0013: an audio interruption closes the session. The engine has already stopped the capture.
    private func interrupted(_ token: Int, reason: String) {
        guard token == attempt else { return }
        close(.interrupted)
    }

    private func engineClosed(_ reason: VoiceSessionCloseReason) {
        guard live else { return }
        live = false
        routeTask?.cancel()
        onEvent?(.ended(Self.message(reason)))
    }

    /// What the call screen says about the close; nil for an ordinary end.
    static func message(_ reason: VoiceSessionCloseReason) -> String? {
        switch reason {
        case .ended, .signedOut, .idleTimeout: nil
        case .vehicleSwitched: "The vehicle changed. Start a new session for the confirmed vehicle."
        case .interrupted: "Audio was interrupted, so the session ended."
        case .failed(let reason): reason
        }
    }
}
