#if DEBUG
import SwiftUI

/// Debug only: a scripted live call inside the real shell (`-CARVISLabCall YES`), so the mini call bar, the Call tab's
/// live glyph and the return to the call can be seen without Vapi. It loops the Design Lab script's listening,
/// checking and speaking stretch; the Call tab shows the Design Lab's call stage while it is live.
@Observable
@MainActor
final class LabLiveCall {
    private(set) var isLive = UserDefaults.standard.bool(forKey: "CARVISLabCall")
    private(set) var muted = false
    private(set) var snapshot = LiveCallSnapshot()
    @ObservationIgnored private let clock = LabClock()
    @ObservationIgnored private let timeline = DesignLabScript.timeline
    @ObservationIgnored private var task: Task<Void, Never>?
    private let loop = (start: 1.8, end: 23.0)

    init() {
        if isLive { run() }
    }

    var bar: ShellCall? {
        guard isLive else { return nil }
        let state = snapshot.stage.dialState
        let model = LiveCallBarModel(state: state, title: snapshot.stage.title, detail: DesignLabScript.content.vehicle,
                                     muted: muted)
        let clock = clock
        let timeline = timeline
        return ShellCall(model: model, level: { date in clock.isFrozen ? 0 : timeline.level(at: clock.elapsed(at: date)) },
                         toggleMute: { [weak self] in self?.toggleMute() }, end: { [weak self] in self?.end() })
    }

    func start() {
        isLive = true
        run()
    }

    private func run() {
        clock.jump(to: loop.start)
        task?.cancel()
        task = Task { @MainActor [weak self] in
            while let self, !Task.isCancelled, self.isLive {
                if self.clock.elapsed() > self.loop.end { self.clock.jump(to: self.loop.start) }
                let next = self.timeline.snapshot(at: self.clock.elapsed())
                if next.stage != self.snapshot.stage {
                    withAnimation(.carvisStatus) { self.snapshot = next }
                } else {
                    self.snapshot = next
                }
                try? await Task.sleep(for: .milliseconds(80))
            }
        }
    }

    private func toggleMute() {
        muted.toggle()
        if muted { clock.freeze() } else { clock.resume() }
    }

    private func end() {
        MomentCues.play(.end)
        task?.cancel()
        withAnimation(.carvisMiniBar) { isLive = false }
    }
}
#endif
