import AVFoundation
import Observation
import UIKit

/// The developer feasibility run (roadmap 15; docs/ios/bay-mode-run-sheet.md). It drives its own
/// `BayWakeListener` and records measurements and timestamped events in memory only: no audio, no
/// transcript, no device or person names. Unlike Bay Mode, it keeps running when the app leaves the
/// screen, so one device run shows whether a capture survives the background or a locked screen.
@Observable
@MainActor
final class WakeFeasibilityHarness {
    enum Mode: String {
        /// Do not say the phrase: every wake is a false wake.
        case soak = "false-wake soak"
        /// Say the phrase at each prompt.
        case guided = "guided missed-wake run"
    }

    private(set) var mode: Mode?
    private(set) var results = WakeFeasibilityResults()
    private(set) var guided = GuidedWakeRun()
    private(set) var listening = false
    private(set) var lastError: String?
    /// The input type in use ("iPhone microphone", "Bluetooth headset"), never a device name.
    private(set) var input = "nothing"
    private(set) var startedAt: Date?

    @ObservationIgnored private let listener = BayWakeListener()
    @ObservationIgnored private var origin: ContinuousClock.Instant?
    @ObservationIgnored private var segmentStart: ContinuousClock.Instant?
    @ObservationIgnored private var ticker: Task<Void, Never>?
    @ObservationIgnored private var observers: [any NSObjectProtocol] = []
    @ObservationIgnored private var lastBatteryPercent: Int?
    @ObservationIgnored private var batteryStartedAt: ContinuousClock.Instant?
    /// One recovery at a time (a route change and the engine's configuration change often arrive together).
    @ObservationIgnored private var recovering = false

    init() {
        listener.onWake = { [weak self] detection in self?.heardWake(detection) }
        listener.onCaptureEnded = { [weak self] reason in
            guard let self else { return }
            self.listening = false
            self.log(.captureEnded(reason))
            Task { await self.recover(after: reason) }
        }
    }

    var isRunning: Bool { mode != nil }

    // MARK: Run control

    func start(_ newMode: Mode) async {
        guard mode == nil else { return }
        if origin == nil {
            origin = .now
            startedAt = Date()
            UIDevice.current.isBatteryMonitoringEnabled = true
            batteryStartedAt = .now
            results.batteryStartPercent = Self.batteryPercent
            results.chargedDuringRun = Self.isCharging
            observeSystem()
        }
        mode = newMode
        if newMode == .guided { guided = GuidedWakeRun() }
        log(.runStarted(newMode.rawValue))
        ScreenAwake.set(.harness, true)
        await startListening()
        segmentStart = .now
        startTicker()
    }

    func stop() {
        guard let current = mode else { return }
        closeSegment(current)
        mode = nil
        ticker?.cancel()
        listener.stop()
        listening = false
        log(.runEnded)
        ScreenAwake.set(.harness, false)
        sampleBattery()
    }

    func mark(_ mark: FeasibilityMark) { log(.mark(mark)) }

    /// Clears everything, including the event log.
    func reset() {
        stop()
        results = WakeFeasibilityResults()
        guided = GuidedWakeRun()
        origin = nil
        startedAt = nil
        observers.forEach(NotificationCenter.default.removeObserver)
        observers = []
    }

    func summary(wakeToListening: [Double]) -> String {
        var copy = results
        copy.wakeToListeningSeconds = wakeToListening
        if let current = mode, let segmentStart, current == .soak {
            copy.soakSeconds += Self.seconds(segmentStart.duration(to: .now))
        }
        let started = startedAt?.formatted(date: .abbreviated, time: .standard) ?? "not started"
        return copy.summary(device: UIDevice.current.model, system: "iOS \(UIDevice.current.systemVersion)",
                            startedAt: started)
    }

    // MARK: Listening

    private func startListening() async {
        do {
            try await listener.start()
            listening = true
            input = listener.inputDescription
            lastError = nil
            log(.captureStarted(route: listener.inputDescription))
        } catch BayWakeListener.Failure.stopped {
            listening = false   // stopped on purpose while starting
        } catch {
            listening = false
            lastError = error.localizedDescription
            log(.captureEnded("could not start: \(error.localizedDescription)"))
        }
    }

    /// Restarts after the capture ended or the route changed, and records how long recovery took.
    private func recover(after reason: String) async {
        guard mode != nil, !recovering else { return }
        recovering = true
        defer { recovering = false }
        let began = ContinuousClock.now
        listener.stop()
        await startListening()
        if listening {
            let seconds = Self.seconds(began.duration(to: .now))
            results.routeRecoveries.append(seconds)
            log(.routeRecovered(seconds: seconds))
        } else {
            results.routeFailures += 1
            log(.routeRecoveryFailed(lastError ?? reason))
        }
    }

    private func heardWake(_ detection: Double?) {
        guard let mode else { return }
        log(.wake(detectionSeconds: detection))
        if let detection { results.detectionSeconds.append(detection) }
        switch mode {
        case .soak:
            results.falseWakes += 1
        case .guided:
            if let trial = guided.heardWake(now: now) { trialClosed(trial, heard: true) }
        }
    }

    private func trialClosed(_ trial: Int, heard: Bool) {
        results.trials.append(heard)
        log(.trialResult(index: trial, heard: heard))
        if guided.isFinished { stop() }
    }

    private func startTicker() {
        ticker?.cancel()
        ticker = Task { [weak self] in
            var seconds = 0
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(1))
                guard let self, !Task.isCancelled, self.mode != nil else { return }
                seconds += 1
                self.tick()
                if seconds % 60 == 0 { self.sampleBattery() }
            }
        }
    }

    private func tick() {
        guard mode == .guided else { return }
        if let trial = guided.tick(now: now) {
            trialClosed(trial, heard: false)
            return
        }
        // A short gap between prompts, then the next one.
        let gapOver = (results.events.last.map { now - $0.at } ?? 3) >= 3
        if guided.promptedAt == nil, gapOver, let trial = guided.prompt(now: now) {
            log(.trialPrompt(trial))
        }
    }

    private func closeSegment(_ current: Mode) {
        guard let segmentStart else { return }
        if current == .soak { results.soakSeconds += Self.seconds(segmentStart.duration(to: .now)) }
        self.segmentStart = nil
    }

    // MARK: Battery

    private func sampleBattery() {
        guard let percent = Self.batteryPercent, let batteryStartedAt else { return }
        if Self.isCharging { results.chargedDuringRun = true }
        results.batteryEndPercent = percent
        results.batterySeconds = Self.seconds(batteryStartedAt.duration(to: .now))
        let whole = Int(percent.rounded())
        if whole != lastBatteryPercent {
            lastBatteryPercent = whole
            log(.battery(percent: whole, charging: Self.isCharging))
        }
    }

    private static var batteryPercent: Double? {
        let level = UIDevice.current.batteryLevel
        return level < 0 ? nil : Double(level) * 100
    }

    private static var isCharging: Bool {
        let state = UIDevice.current.batteryState
        return state == .charging || state == .full
    }

    // MARK: System events (logged for the background and interruption investigation)

    private func observeSystem() {
        let center = NotificationCenter.default
        func on(_ name: Notification.Name, _ handler: @escaping @MainActor (Notification) -> Void) {
            observers.append(center.addObserver(forName: name, object: nil, queue: .main) { note in
                MainActor.assumeIsolated { handler(note) }
            })
        }
        on(UIApplication.didEnterBackgroundNotification) { [weak self] _ in self?.log(.appBackground) }
        on(UIApplication.didBecomeActiveNotification) { [weak self] _ in
            guard let self else { return }
            self.log(.appForeground)
            if self.mode != nil, !self.listener.isRunning {
                self.log(.captureEnded("not running on return to the foreground"))
                Task { await self.recover(after: "returned to the foreground") }
            }
        }
        on(UIApplication.protectedDataWillBecomeUnavailableNotification) { [weak self] _ in self?.log(.screenLocked) }
        on(UIApplication.protectedDataDidBecomeAvailableNotification) { [weak self] _ in self?.log(.screenUnlocked) }
        on(AVAudioSession.interruptionNotification) { [weak self] note in self?.interruption(note) }
        on(AVAudioSession.routeChangeNotification) { [weak self] note in self?.routeChange(note) }
        on(AVAudioSession.mediaServicesWereResetNotification) { [weak self] _ in self?.log(.mediaServicesReset) }
        on(ProcessInfo.thermalStateDidChangeNotification) { [weak self] _ in
            self?.log(.thermal(Self.thermal(ProcessInfo.processInfo.thermalState)))
        }
        log(.thermal(Self.thermal(ProcessInfo.processInfo.thermalState)))
    }

    private func interruption(_ note: Notification) {
        let info = note.userInfo ?? [:]
        guard let raw = info[AVAudioSessionInterruptionTypeKey] as? UInt,
              let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
        if type == .began {
            let reason = (info[AVAudioSessionInterruptionReasonKey] as? UInt)
                .flatMap(AVAudioSession.InterruptionReason.init(rawValue:))
            log(.interruptionBegan(BayWakeListener.describe(reason)))
        } else {
            let options = (info[AVAudioSessionInterruptionOptionKey] as? UInt).map(AVAudioSession.InterruptionOptions.init)
            log(.interruptionEnded(shouldResume: options?.contains(.shouldResume) == true))
            if mode != nil, !listener.isRunning {
                Task { await recover(after: "interruption ended") }
            }
        }
    }

    private func routeChange(_ note: Notification) {
        let raw = note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt
        let reason = raw.flatMap(AVAudioSession.RouteChangeReason.init(rawValue:))
        let input = BayWakeListener.describe(AVAudioSession.sharedInstance().currentRoute.inputs.first?.portType)
        log(.routeChange(reason: BayWakeListener.describe(reason), input: input))
        guard mode != nil, reason == .newDeviceAvailable || reason == .oldDeviceUnavailable else { return }
        results.routeChanges += 1
        Task { await recover(after: "route change") }
    }

    private static func thermal(_ state: ProcessInfo.ThermalState) -> String {
        switch state {
        case .nominal: "nominal"
        case .fair: "fair"
        case .serious: "serious"
        case .critical: "critical"
        @unknown default: "unknown"
        }
    }

    // MARK: Helpers

    private var now: Double { origin.map { Self.seconds($0.duration(to: .now)) } ?? 0 }

    private func log(_ kind: FeasibilityEventKind) {
        results.events.append(FeasibilityEvent(at: now, kind: kind))
    }

    private static func seconds(_ duration: Duration) -> Double {
        let parts = duration.components
        return Double(parts.seconds) + Double(parts.attoseconds) / 1e18
    }
}
