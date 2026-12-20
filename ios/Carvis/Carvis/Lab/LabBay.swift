#if DEBUG
import Foundation

/// Debug only: Bay Mode without a microphone, for the fixture backend (`LabBackend.isActive`). The real
/// `BayModeMachine` runs unchanged; only its effects are simulated: capture "starts" at once on the iPhone microphone,
/// a wake can be scheduled (`-CARVISLabWake <seconds after standby>`), and the hand-off starts the lab's scripted call
/// instead of Vapi. `-CARVISLabBay standby|paused` turns Bay Mode on at launch. Nothing listens and nothing is sent.
@MainActor
enum LabBay {
    static var isActive: Bool { LabBackend.isActive }

    /// What Bay Mode should be at launch, if anything.
    static var initial: String? { UserDefaults.standard.string(forKey: "CARVISLabBay")?.lowercased() }

    /// Seconds from standby to a simulated "Hey CARVIS", once per launch.
    static var wakeAfter: Double? {
        UserDefaults.standard.object(forKey: "CARVISLabWake") == nil ? nil : UserDefaults.standard.double(forKey: "CARVISLabWake")
    }

    /// Starts and ends the lab's scripted call (set by ContentView).
    static var startCall: (() -> Void)?
    static var endCall: (() -> Void)?

    private static var woke = false

    /// Schedules the one simulated wake of this launch, if asked for.
    static func scheduleWake(_ heard: @escaping @MainActor () -> Void) {
        guard let wakeAfter, !woke else { return }
        woke = true
        Task { @MainActor in
            try? await Task.sleep(for: .seconds(wakeAfter))
            heard()
        }
    }
}
#endif
