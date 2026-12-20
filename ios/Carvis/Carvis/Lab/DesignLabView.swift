#if DEBUG
import SwiftUI

/// The Design Lab: the live call on scripted, synthetic data, with sound. No backend, no
/// network, no microphone. Debug builds only, opened with the launch argument `-CARVISDesignLab YES`.
///
/// Optional launch arguments, for recordings and screenshots:
/// - `-CARVISDesignLabAt 8.6` starts the script at that second.
/// - `-CARVISDesignLabHold YES` freezes the script there (the dial keeps moving).
/// - `-CARVISDesignLabShow waiting` shows one dial state: standby, waiting, muted, paused, unavailable.
/// - `-CARVISDesignLabSound NO` silences the tones (haptics stay).
/// - `-CARVISDesignLabTour YES` morphs through every dial state the script does not reach.
enum DesignLab {
    static var isRequested: Bool { UserDefaults.standard.bool(forKey: "CARVISDesignLab") }
    fileprivate static var startAt: Double { UserDefaults.standard.double(forKey: "CARVISDesignLabAt") }
    fileprivate static var hold: Bool { UserDefaults.standard.bool(forKey: "CARVISDesignLabHold") }
    fileprivate static var show: String? { UserDefaults.standard.string(forKey: "CARVISDesignLabShow") }
    fileprivate static var tour: Bool { UserDefaults.standard.bool(forKey: "CARVISDesignLabTour") }
    fileprivate static var sound: Bool { UserDefaults.standard.object(forKey: "CARVISDesignLabSound") as? Bool ?? true }

    /// The dial states the script does not reach on its own, shown on request.
    fileprivate static let showcase: [(key: String, override: LiveCallStage.Override, cue: CarvisCue?)] = [
        // The same words as the Call tab and Home use for each state (fix pass A).
        ("standby", .init(dial: .standby, title: "Say “Hey CARVIS”", detail: "or tap the dial"), nil),
        ("waiting", .init(dial: .waiting, title: "Waiting", detail: "Take your time"), nil),
        ("muted", .init(dial: .muted, title: "Muted", detail: "Microphone off"), nil),
        ("paused", .init(dial: .paused(nil), title: "Bay Mode paused", detail: "Microphone off"), nil),
        ("unavailable", .init(dial: .unavailable(nil), title: "Connection lost", detail: nil), .connectionLost),
        ("error", .init(dial: .error(nil), title: "CARVIS can't be reached", detail: nil), .connectionLost)
    ]
}

/// The script's clock. A plain reference: the dial reads it every frame without invalidating views.
final class LabClock {
    private var origin = Date()
    private var frozenAt: Double?

    var isFrozen: Bool { frozenAt != nil }

    func elapsed(at now: Date = Date()) -> Double {
        frozenAt ?? now.timeIntervalSince(origin)
    }

    func jump(to time: Double) {
        if frozenAt != nil { frozenAt = time }
        origin = Date().addingTimeInterval(-time)
    }

    func freeze() {
        if frozenAt == nil { frozenAt = elapsed() }
    }

    func resume() {
        guard let frozenAt else { return }
        origin = Date().addingTimeInterval(-frozenAt)
        self.frozenAt = nil
    }
}

struct DesignLabView: View {
    private let timeline = DesignLabScript.timeline
    private let content = DesignLabScript.content
    private let routes = ["Headset", "Speaker", "iPhone"]
    /// Inside the shell's Call tab (`-CARVISLabCall YES`): no glide from the launch mark.
    var embedded = false

    @State private var clock = LabClock()
    @State private var player = CuePlayer()
    @State private var snapshot = LiveCallSnapshot()
    @State private var override: LiveCallStage.Override?
    @State private var muted = false
    @State private var route = 0
    @State private var panel = false
    @State private var soundOn = DesignLab.sound
    /// Script time already applied, so step ticks play once per lock.
    @State private var applied = -1.0
    /// Set when the call was ended by hand; the script no longer drives the stage.
    @State private var endedByHand = false

    var body: some View {
        LiveCallStage(content: content, snapshot: snapshot, override: override, muted: muted, route: routes[route],
                      levelSource: level, onMute: toggleMute, onAudio: nextRoute, onEnd: endCall, onAgain: replay,
                      onStatusLongPress: { panel = true }, continuesFromLaunch: !embedded)
            .preferredColorScheme(LiveCallStage.usesVoiceSurface(stage: snapshot.stage, override: override) ? .dark : .light)
            .task { await run() }
            .sheet(isPresented: $panel) { labPanel }
    }

    // MARK: Driving the script

    private var level: (Date) -> Double {
        let clock = clock
        let timeline = timeline
        return { date in clock.isFrozen ? 0 : timeline.level(at: clock.elapsed(at: date)) }
    }

    private func run() async {
        player.soundOn = soundOn
        player.prepare()
        clock.jump(to: DesignLab.startAt)
        if DesignLab.hold { clock.freeze() }
        if let key = DesignLab.show, let item = DesignLab.showcase.first(where: { $0.key == key }) {
            // Inside the call, so the controls behave as they would in that state.
            clock.jump(to: (timeline.marks.first { $0.label == "Listening" }?.time ?? 0) + 0.1)
            clock.freeze()
            if key == "muted" { muted = true }
            override = item.override
        }
        if DesignLab.tour { Task { await tour() } }
        // The call opens from silence: the activation cue goes with the dial's bloom.
        if DesignLab.startAt == 0 && override == nil && !DesignLab.tour { player.play(.activation) }
        while !Task.isCancelled {
            tick()
            try? await Task.sleep(for: .milliseconds(12))
        }
    }

    /// Listening, then each showcase state in turn and back, 2.6 s apart: every morph between them.
    private func tour() async {
        clock.jump(to: (timeline.marks.first { $0.label == "Listening" }?.time ?? 0) + 0.1)
        clock.freeze()
        let order = ["muted", nil, "waiting", "paused", "unavailable", "standby", nil]
        for key in order {
            try? await Task.sleep(for: .seconds(2.6))
            let item = key.flatMap { key in DesignLab.showcase.first { $0.key == key } }
            muted = key == "muted"
            if let cue = item?.cue { player.play(cue) }
            withAnimation(.carvisCard) { override = item?.override }
        }
    }

    private func tick(cues: Bool = true) {
        guard !endedByHand else { return }
        let time = clock.elapsed()
        let next = timeline.snapshot(at: time)
        if cues && applied >= 0 && timeline.locks(after: applied, through: time) > 0 {
            player.play(.step)
        }
        applied = time
        guard next != snapshot else { return }
        let old = snapshot
        if cues, override == nil, let cue = CarvisCue.forTransition(from: old.stage.dialState, to: next.stage.dialState),
           old.stage != next.stage {
            player.play(cue)
        }
        withAnimation(animation(from: old, to: next)) { snapshot = next }
    }

    /// One animation per kind of change, all from `Choreography`.
    private func animation(from old: LiveCallSnapshot, to new: LiveCallSnapshot) -> Animation {
        if old.stage != new.stage || old.turn != new.turn || old.answered != new.answered { return .carvisCard }
        if old.steps != new.steps { return .carvisStep }
        return .carvisWord
    }

    // MARK: Controls

    private func toggleMute() {
        muted.toggle()
        if muted {
            clock.freeze()
            withAnimation(.carvisCard) { override = .init(dial: .muted, title: "Muted", detail: "Microphone off") }
        } else {
            withAnimation(.carvisCard) { override = nil }
            clock.resume()
        }
    }

    private func nextRoute() {
        route = (route + 1) % routes.count
    }

    private func endCall() {
        guard snapshot.stage != .ending && snapshot.stage != .ended else { return }
        endedByHand = true
        clock.freeze()
        muted = false
        player.play(.end)
        withAnimation(.carvisCard) {
            override = nil
            snapshot.stage = .ending
            snapshot.voice = .none
        }
        Task { @MainActor in
            try? await Task.sleep(for: .seconds(0.32))
            withAnimation(.carvisCard) { snapshot.stage = .ended }
        }
    }

    private func replay() {
        jump(to: 0, cue: .activation)
    }

    private func jump(to time: Double, cue: CarvisCue? = nil) {
        endedByHand = false
        muted = false
        override = nil
        clock.resume()
        clock.jump(to: time)
        applied = -1
        if let cue { player.play(cue) }
        withAnimation(.carvisCard) { snapshot = timeline.snapshot(at: time) }
        applied = time
    }

    // MARK: Hidden panel (long-press the status line)

    private var labPanel: some View {
        NavigationStack {
            List {
                Section("Call") {
                    Button("Replay from the start") { panel = false; replay() }
                    ForEach(timeline.marks, id: \.label) { mark in
                        Button(mark.label) { panel = false; jump(to: mark.time) }
                    }
                }
                Section("Dial states") {
                    ForEach(DesignLab.showcase, id: \.key) { item in
                        Button(item.override.title) {
                            panel = false
                            clock.freeze()
                            muted = item.key == "muted"
                            if let cue = item.cue { player.play(cue) }
                            withAnimation(.carvisCard) { override = item.override }
                        }
                    }
                    Button("Back to the call") {
                        panel = false
                        muted = false
                        withAnimation(.carvisCard) { override = nil }
                        clock.resume()
                    }
                }
                Section("Sound") {
                    Toggle("Cue tones", isOn: $soundOn)
                        .onChange(of: soundOn) { _, on in player.soundOn = on }
                    ForEach(CarvisCue.allCases, id: \.self) { cue in
                        Button("Play \(String(describing: cue))") { player.play(cue) }
                    }
                }
            }
            .navigationTitle("Design Lab")
            .navigationBarTitleDisplayMode(.inline)
        }
        .presentationDetents([.medium, .large])
    }
}
#endif
