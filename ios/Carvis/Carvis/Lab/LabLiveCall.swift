#if DEBUG
import SwiftUI

/// Debug only: a scripted live call inside the real shell, so the mini call bar, the Call tab's live glyph, the Bay
/// Mode hand-off and the return to the call can be seen without Vapi. `-CARVISLabCall YES` starts it looping at launch;
/// with the fixture backend, tapping the home dial (or a simulated "Hey CARVIS") starts it from the beginning. It
/// plays the Design Lab script's connecting, listening, checking and speaking, then loops the listening-to-answer
/// stretch. While it is live the Call tab shows the phase 1 call stage, driven by this one clock, so the stage and the
/// mini bar never disagree.
@Observable
@MainActor
final class LabLiveCall {
    private(set) var isLive = UserDefaults.standard.bool(forKey: "CARVISLabCall")
    private(set) var muted = false
    private(set) var snapshot = LiveCallSnapshot()
    /// Called once the call has ended (Bay Mode goes back to standby).
    @ObservationIgnored var onEnded: (() -> Void)?
    @ObservationIgnored private let clock = LabClock()
    @ObservationIgnored private let timeline = DesignLabScript.timeline
    @ObservationIgnored private var task: Task<Void, Never>?
    @ObservationIgnored private var lastStage: CallStage?
    private let loop = (start: 1.8, end: 23.0)

    init() {
        if isLive { run(from: loop.start) }
    }

    var level: (Date) -> Double {
        let clock = clock
        let timeline = timeline
        return { date in clock.isFrozen ? 0 : timeline.level(at: clock.elapsed(at: date)) }
    }

    var bar: ShellCall? {
        guard isLive else { return nil }
        let state = muted ? DialState.muted : snapshot.stage.dialState
        let model = LiveCallBarModel(state: state, title: muted ? "Muted" : snapshot.stage.title,
                                     detail: DesignLabScript.content.vehicle, muted: muted)
        return ShellCall(model: model, level: level, toggleMute: { [weak self] in self?.toggleMute() },
                         end: { [weak self] in self?.end() })
    }

    /// The Call tab while the scripted call is live: the phase 1 stage on this call's clock.
    func stage() -> some View {
        LiveCallStage(content: DesignLabScript.content, snapshot: snapshot,
                      override: muted ? .init(dial: .muted, title: "Muted", detail: "Your microphone is off") : nil,
                      muted: muted, route: "Headset", levelSource: level,
                      onMute: { [weak self] in self?.toggleMute() }, onEnd: { [weak self] in self?.end() })
            .preferredColorScheme(.dark)
    }

    /// Starts the call from its first second (connecting), as a tap or a wake would.
    func start() {
        guard !isLive else { return }
        MomentCues.play(.activation)
        muted = false
        isLive = true
        run(from: 0)
    }

    private func run(from second: Double) {
        clock.jump(to: second)
        snapshot = timeline.snapshot(at: second)
        lastStage = snapshot.stage
        task?.cancel()
        task = Task { @MainActor [weak self] in
            while let self, !Task.isCancelled, self.isLive {
                if self.clock.elapsed() > self.loop.end { self.clock.jump(to: self.loop.start) }
                let next = self.timeline.snapshot(at: self.clock.elapsed())
                if next.stage != self.snapshot.stage {
                    if self.lastStage == .connecting, next.stage == .listening { MomentCues.play(.connected) }
                    self.lastStage = next.stage
                    withAnimation(.carvisCard) { self.snapshot = next }
                } else if next != self.snapshot {
                    withAnimation(.carvisStep) { self.snapshot = next }
                }
                try? await Task.sleep(for: .milliseconds(40))
            }
        }
    }

    private func toggleMute() {
        withAnimation(.carvisStep) { muted.toggle() }
        if muted { clock.freeze() } else { clock.resume() }
    }

    func end() {
        guard isLive else { return }
        MomentCues.play(.end)
        task?.cancel()
        withAnimation(.carvisMiniBar) { isLive = false }
        onEnded?()
    }
}
#endif
