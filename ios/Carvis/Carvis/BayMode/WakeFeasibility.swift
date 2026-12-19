import Foundation

/// The wake-word feasibility targets (roadmap 15, owner 2026-12-19). They are **initial acceptance
/// thresholds**, not permanent limits: revise them here, in one place.
nonisolated enum WakeThresholds {
    static let label = "Initial threshold"
    static let maxFalseWakesPerHour = 1.0
    static let maxMissedFraction = 0.10
    static let maxWakeToListeningSeconds = 1.5
    static let maxBatteryPercentPerHour = 8.0

    /// Minimum evidence before a verdict is given at all.
    static let minSoakSeconds = 3600.0
    static let minTrials = 20
    static let minLatencySamples = 10
    static let minBatterySeconds = 1800.0
}

nonisolated enum FeasibilityVerdict: Equatable {
    case pass
    case fail
    /// Not enough evidence yet; the reason says what is missing.
    case insufficient(String)

    var label: String {
        switch self {
        case .pass: "Meets"
        case .fail: "Misses"
        case .insufficient(let reason): "Not enough data: \(reason)"
        }
    }
}

/// Something that happened during a run. No audio, no transcript, no device or person names: route
/// changes carry the port type only, and tester marks come from a fixed list.
nonisolated enum FeasibilityEventKind: Equatable {
    case runStarted(String)
    case runEnded
    case appBackground
    case appForeground
    case screenLocked
    case screenUnlocked
    case captureStarted(route: String)
    case captureEnded(String)
    case interruptionBegan(String)
    case interruptionEnded(shouldResume: Bool)
    case routeChange(reason: String, input: String)
    case routeRecovered(seconds: Double)
    case routeRecoveryFailed(String)
    case mediaServicesReset
    case thermal(String)
    case battery(percent: Int, charging: Bool)
    case wake(detectionSeconds: Double?)
    case trialPrompt(Int)
    case trialResult(index: Int, heard: Bool)
    case mark(FeasibilityMark)

    var text: String {
        switch self {
        case .runStarted(let mode): "run started (\(mode))"
        case .runEnded: "run ended"
        case .appBackground: "app moved to background"
        case .appForeground: "app moved to foreground"
        case .screenLocked: "screen locked"
        case .screenUnlocked: "screen unlocked"
        case .captureStarted(let route): "capture started (\(route))"
        case .captureEnded(let reason): "capture ended: \(reason)"
        case .interruptionBegan(let reason): "interruption began (\(reason))"
        case .interruptionEnded(let resume): "interruption ended (should resume: \(resume ? "yes" : "no"))"
        case .routeChange(let reason, let input): "route change: \(reason), input \(input)"
        case .routeRecovered(let seconds): "capture recovered in \(Self.format(seconds)) s"
        case .routeRecoveryFailed(let reason): "capture did not recover: \(reason)"
        case .mediaServicesReset: "media services were reset"
        case .thermal(let state): "thermal state \(state)"
        case .battery(let percent, let charging): "battery \(percent) %\(charging ? " (charging)" : "")"
        case .wake(let seconds): "wake detected" + (seconds.map { " (\(Self.format($0)) s after speech began)" } ?? "")
        case .trialPrompt(let index): "trial \(index): prompt shown"
        case .trialResult(let index, let heard): "trial \(index): \(heard ? "heard" : "missed")"
        case .mark(let mark): "tester: \(mark.title)"
        }
    }

    static func format(_ value: Double) -> String { String(format: "%.2f", value) }
}

/// Conditions the tester marks during a run (run sheet rows). A fixed list: no free text.
nonisolated enum FeasibilityMark: String, CaseIterable, Identifiable {
    case quietBay, airTools, compressor, radio, otherVoices
    case headsetConnected, headsetDisconnected, headsetButton
    case phoneCall, siri, otherAppAudio, alarm
    case screenLockedByTester

    var id: String { rawValue }

    var title: String {
        switch self {
        case .quietBay: "Quiet bay"
        case .airTools: "Air tools running"
        case .compressor: "Compressor running"
        case .radio: "Radio playing"
        case .otherVoices: "Other voices nearby"
        case .headsetConnected: "Headset connected"
        case .headsetDisconnected: "Headset disconnected"
        case .headsetButton: "Headset button pressed"
        case .phoneCall: "Phone call"
        case .siri: "Siri invoked"
        case .otherAppAudio: "Other app played audio"
        case .alarm: "Alarm or timer"
        case .screenLockedByTester: "Locked the screen"
        }
    }
}

nonisolated struct FeasibilityEvent: Equatable {
    /// Seconds since the run started.
    let at: Double
    let kind: FeasibilityEventKind
}

/// "Say the phrase N times": one prompt at a time, each with a fixed window. A wake inside the window is
/// a hit; a window that closes without one is a miss. Wakes outside any window are not counted here.
nonisolated struct GuidedWakeRun: Equatable {
    let trialCount: Int
    let window: Double
    private(set) var results: [Bool] = []
    /// When the current prompt was shown, or nil between prompts and after the last one.
    private(set) var promptedAt: Double?

    init(trialCount: Int = WakeThresholds.minTrials, window: Double = 6) {
        self.trialCount = max(trialCount, 1)
        self.window = window
    }

    var isFinished: Bool { results.count >= trialCount }
    var currentTrial: Int { min(results.count + 1, trialCount) }

    /// Shows the next prompt. Returns the trial number, or nil when finished or already prompting.
    mutating func prompt(now: Double) -> Int? {
        guard !isFinished, promptedAt == nil else { return nil }
        promptedAt = now
        return currentTrial
    }

    /// A wake was heard. Returns the trial it counted for, if any.
    mutating func heardWake(now: Double) -> Int? {
        guard let start = promptedAt, now >= start, now - start <= window else { return nil }
        return close(heard: true)
    }

    /// Closes a prompt whose window has passed. Returns the trial it closed as missed, if any.
    mutating func tick(now: Double) -> Int? {
        guard let start = promptedAt, now - start > window else { return nil }
        return close(heard: false)
    }

    private mutating func close(heard: Bool) -> Int {
        let index = results.count + 1
        results.append(heard)
        promptedAt = nil
        return index
    }
}

/// Everything one device run measured, and the verdicts against `WakeThresholds`.
nonisolated struct WakeFeasibilityResults: Equatable {
    /// Seconds of the false-wake soak (the phrase is not said).
    var soakSeconds = 0.0
    var falseWakes = 0
    var trials: [Bool] = []
    /// From the first recognized word of an utterance to the wake (local, on-device stage only).
    var detectionSeconds: [Double] = []
    /// From the wake to the call listening, from real Bay Mode activations only.
    var wakeToListeningSeconds: [Double] = []
    var batteryStartPercent: Double?
    var batteryEndPercent: Double?
    var batterySeconds = 0.0
    var chargedDuringRun = false
    var routeChanges = 0
    var routeRecoveries: [Double] = []
    var routeFailures = 0
    var events: [FeasibilityEvent] = []

    var falseWakesPerHour: Double? {
        soakSeconds > 0 ? Double(falseWakes) / (soakSeconds / 3600) : nil
    }

    var missedFraction: Double? {
        trials.isEmpty ? nil : Double(trials.filter { !$0 }.count) / Double(trials.count)
    }

    var batteryPercentPerHour: Double? {
        guard let start = batteryStartPercent, let end = batteryEndPercent, batterySeconds > 0 else { return nil }
        return (start - end) / (batterySeconds / 3600)
    }

    var falseWakeVerdict: FeasibilityVerdict {
        // More false wakes than an hour allows is a miss however short the soak.
        if Double(falseWakes) > WakeThresholds.maxFalseWakesPerHour * max(1, soakSeconds / 3600) { return .fail }
        guard soakSeconds >= WakeThresholds.minSoakSeconds else { return .insufficient("soak under one hour") }
        return (falseWakesPerHour ?? 0) <= WakeThresholds.maxFalseWakesPerHour ? .pass : .fail
    }

    var missedVerdict: FeasibilityVerdict {
        guard trials.count >= WakeThresholds.minTrials else {
            return .insufficient("\(trials.count) of \(WakeThresholds.minTrials) trials")
        }
        return (missedFraction ?? 1) <= WakeThresholds.maxMissedFraction ? .pass : .fail
    }

    var latencyVerdict: FeasibilityVerdict {
        guard wakeToListeningSeconds.count >= WakeThresholds.minLatencySamples else {
            return .insufficient("\(wakeToListeningSeconds.count) of \(WakeThresholds.minLatencySamples) "
                + "activations to a listening call (live voice is separately authorized)")
        }
        return (Self.p90(wakeToListeningSeconds) ?? .infinity) <= WakeThresholds.maxWakeToListeningSeconds ? .pass : .fail
    }

    var batteryVerdict: FeasibilityVerdict {
        if chargedDuringRun { return .insufficient("the phone charged during the run") }
        guard batterySeconds >= WakeThresholds.minBatterySeconds, let rate = batteryPercentPerHour else {
            return .insufficient("under 30 minutes on battery")
        }
        return rate <= WakeThresholds.maxBatteryPercentPerHour ? .pass : .fail
    }

    var routeVerdict: FeasibilityVerdict {
        guard routeChanges > 0 else { return .insufficient("no route change yet") }
        return routeFailures == 0 ? .pass : .fail
    }

    /// Nearest-rank 90th percentile.
    static func p90(_ values: [Double]) -> Double? {
        guard !values.isEmpty else { return nil }
        let sorted = values.sorted()
        let rank = Int((0.9 * Double(sorted.count)).rounded(.up))
        return sorted[max(rank - 1, 0)]
    }

    /// Plain text the tester can copy. Measurements, verdicts and the event log only: no audio and no
    /// transcript exist to include.
    func summary(device: String, system: String, startedAt: String) -> String {
        func number(_ value: Double?, _ unit: String) -> String {
            value.map { "\(FeasibilityEventKind.format($0))\(unit)" } ?? "not measured"
        }
        let misses = trials.filter { !$0 }.count
        var lines = [
            "CARVIS Bay Mode wake feasibility",
            "Device: \(device), \(system). Run started \(startedAt).",
            "Recognizer: Apple Speech, on-device only. Thresholds are \(WakeThresholds.label.lowercased())s.",
            "",
            "False wakes: \(falseWakes) in \(number(soakSeconds / 60, " min")) = \(number(falseWakesPerHour, " per hour")) "
                + "(\(WakeThresholds.label): at most \(FeasibilityEventKind.format(WakeThresholds.maxFalseWakesPerHour)) per hour). "
                + falseWakeVerdict.label,
            "Missed wakes: \(misses) of \(trials.count) = \(number(missedFraction.map { $0 * 100 }, " %")) "
                + "(\(WakeThresholds.label): at most \(Int(WakeThresholds.maxMissedFraction * 100)) %). " + missedVerdict.label,
            "Wake to listening (p90): \(number(Self.p90(wakeToListeningSeconds), " s")) over \(wakeToListeningSeconds.count) "
                + "activations (\(WakeThresholds.label): at most \(FeasibilityEventKind.format(WakeThresholds.maxWakeToListeningSeconds)) s). "
                + latencyVerdict.label,
            "Local detection (p90, speech start to wake): \(number(Self.p90(detectionSeconds), " s")) over \(detectionSeconds.count) wakes.",
            "Battery: \(number(batteryPercentPerHour, " % per hour")) over \(number(batterySeconds / 60, " min")) "
                + "(\(WakeThresholds.label): at most \(FeasibilityEventKind.format(WakeThresholds.maxBatteryPercentPerHour)) % per hour). "
                + batteryVerdict.label,
            "Route changes: \(routeChanges), recovered \(routeRecoveries.count), not recovered \(routeFailures), "
                + "p90 recovery \(number(Self.p90(routeRecoveries), " s")). " + routeVerdict.label,
            "",
            "Events (seconds since start):",
        ]
        lines += events.map { "\(FeasibilityEventKind.format($0.at))  \($0.kind.text)" }
        return lines.joined(separator: "\n")
    }
}
