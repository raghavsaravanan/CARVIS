import Foundation

/// swiftc ConversationMachine.swift DialState.swift CarvisCue.swift DialGeometry.swift ShellTabs.swift this file
@main
struct DialStateTests {
    static func main() {
        var checks = 0
        func check(_ value: Bool, _ description: String) {
            precondition(value, description)
            checks += 1
        }

        // Every machine phase maps to exactly one dial state; nothing implies capture it does not have.
        check(DialState.from(phase: .off, activity: nil) == .ready, "off is ready")
        check(!DialState.ready.microphoneLive, "ready never claims a live microphone")
        check(DialState.from(phase: .muted, activity: nil) == .paused(nil), "muted is paused")
        check(DialState.from(phase: .waiting("Connect your headset"), activity: nil) == .paused("Connect your headset"),
              "waiting keeps its reason")
        check(DialState.from(phase: .arming, activity: nil) == .standby, "arming is standby")
        check(DialState.from(phase: .listening, activity: nil) == .standby, "wake listening is standby, not a call")
        for phase in [ConversationPhase.releasingWake, .startingCall, .verifyingRoute] {
            check(DialState.from(phase: phase, activity: .listening) == .activating, "set-up is activating: \(phase)")
            check(!DialState.from(phase: phase, activity: .listening).microphoneLive, "no live mic before route: \(phase)")
        }
        check(DialState.from(phase: .routeLost("Headset disconnected"), activity: .listening)
              == .unavailable("Headset disconnected"), "route lost is unavailable with its reason")
        check(DialState.from(phase: .endingCall, activity: .speaking) == .ending, "ending wins over activity")
        check(DialState.from(phase: .shuttingDown, activity: nil) == .ending, "shutting down is ending")

        // In a call, only the transport's report decides listening, checking, speaking or waiting.
        check(DialState.from(phase: .inCall, activity: nil) == .activating, "no report yet is not listening")
        check(DialState.from(phase: .inCall, activity: .connecting) == .activating, "connecting")
        check(DialState.from(phase: .inCall, activity: .listening) == .listening, "listening")
        check(DialState.from(phase: .inCall, activity: .checking) == .checking, "checking only when reported")
        check(DialState.from(phase: .inCall, activity: .speaking) == .speaking, "speaking")
        check(DialState.from(phase: .inCall, activity: .waiting) == .waiting, "waiting")
        check(DialState.from(phase: .inCall, activity: .failed("Call failed")) == .unavailable("Call failed"), "failed")

        // The Apple loop's turns (ADR-0013, VC-1) through the same mapping: checking only while a turn is submitted.
        let turns: [(VoiceTurnPhase, DialState)] = [
            (.listening, .listening), (.heard, .listening), (.stopped, .listening), (.followUp, .listening),
            (.thinking, .checking), (.speaking, .speaking), (.ducked, .speaking), (.idle, .waiting),
        ]
        for (turn, dial) in turns {
            check(DialState.from(phase: .inCall, activity: .from(turn: turn)) == dial, "turn \(turn) is \(dial)")
            check(CallControls.for(state: dial, callVisible: true) == .inCall, "End stays reachable in turn \(turn)")
        }
        check(DialState.from(phase: .inCall, activity: .from(turn: .thinking), callMuted: true) == .muted, "mute wins")

        // Surfaces and copy.
        check(DialState.listening.usesVoiceSurface && !DialState.standby.usesVoiceSurface, "surface")
        check(DialState.checking.detail == "Looking for approved evidence", "checking copy has no percentage")
        check(DialState.unavailable(nil).detail == "Connection interrupted", "default unavailable copy")
        check(DialState.paused(nil).detail == "Microphone off", "default paused copy")

        // Motion and Reduced Motion.
        check(DialState.standby.motion == .breathing, "standby breathes")
        check(DialState.listening.motion == .audio && DialState.speaking.motion == .audio, "audio-driven")
        check(DialState.checking.motion == .sequential, "sequential while checking")
        for state in [DialState.ready, .standby, .activating, .listening, .checking, .speaking, .waiting, .paused(nil),
                      .ending, .unavailable(nil)] {
            check(state.motion.resolved(reduceMotion: true) == .still, "reduce motion is still: \(state)")
        }
        check(DialMotion.breathPeriod == 2.4, "breath period")
        check((0.18...0.24).contains(DialMotion.radialDuration), "radial 180-240 ms")

        // Audio envelope: fast attack, slower release, clamped, non-finite input ignored.
        var envelope = AudioEnvelope()
        check(envelope.update(target: 1, elapsed: DialMotion.attack) == 1, "attack reaches target in 70 ms")
        let half = envelope.update(target: 0, elapsed: DialMotion.release / 2)
        check(half > 0.49 && half < 0.51, "release is slower")
        check(envelope.update(target: 5, elapsed: 1) == 1, "clamped high")
        check(envelope.update(target: .nan, elapsed: 1) == 0, "NaN is silence")
        check(envelope.update(target: 1, elapsed: -1) == 0, "negative time does nothing")
        envelope.reset()
        check(envelope.level == 0, "reset")

        // Cues: one per meaningful change, none for repeats; each has a haptic.
        check(CarvisCue.forTransition(from: .standby, to: .activating) == .activation, "wake cue")
        check(CarvisCue.forTransition(from: .ready, to: .activating) == .activation, "tap cue")
        check(CarvisCue.forTransition(from: .activating, to: .listening) == .connected, "connected cue")
        check(CarvisCue.forTransition(from: .listening, to: .unavailable("x")) == .connectionLost, "lost cue")
        check(CarvisCue.forTransition(from: .standby, to: .unavailable("x")) == nil, "no lost cue outside a call")
        check(CarvisCue.forTransition(from: .speaking, to: .ending) == .end, "end cue")
        check(CarvisCue.forTransition(from: .listening, to: .speaking) == nil, "no continuous beeps")
        check(CarvisCue.forTransition(from: .listening, to: .listening) == nil, "no repeat")
        check(CarvisCue.connectionLost.haptic == .error && CarvisCue.activation.haptic == .selection, "haptics")

        // The dial artwork as extracted from Figma.
        check(DialGeometry.rays.count == 100, "100 rays")
        check(Double(DialGeometry.rays.count) * DialGeometry.stepDegrees == 360, "full circle")
        check(DialGeometry.rays.allSatisfy { $0.outer > DialGeometry.inner && $0.outer <= DialGeometry.box / 2 },
              "rays inside the box")
        check(DialGeometry.rays.allSatisfy { (0.3...1).contains($0.opacity) }, "opacity range")

        // Role-aware tabs: navigation follows the server role, never a stored preference alone.
        check(ShellRole(membershipRole: "owner") == .manager && ShellRole(membershipRole: "admin") == .manager, "managers")
        check(ShellRole(membershipRole: "member") == .technician && ShellRole(membershipRole: nil) == .technician,
              "technician by default")
        check(ShellTab.tabs(role: .technician, view: .myWork) == [.workspace, .garage, .call, .history], "technician tabs")
        check(ShellTab.tabs(role: .manager, view: .manageShop) == [.workspace, .jobs, .call, .team], "manager tabs")
        check(ShellTab.tabs(role: .manager, view: .myWork) == [.workspace, .garage, .call, .history], "manager in my work")
        check(ShellTab.effectiveView(role: .technician, requested: .manageShop) == .myWork, "technician cannot manage")
        check(ShellTab.effectiveView(role: .manager, requested: .manageShop) == .manageShop, "manager may manage")
        check(ShellTab.allCases.allSatisfy { ShellTab.tabs(role: .manager, view: .manageShop).contains($0)
              || ShellTab.tabs(role: .technician, view: .myWork).contains($0) }, "every tab reachable")

        // End Call is reachable whenever a phone call is visible, in every dial state but release.
        let all: [DialState] = [.ready, .standby, .activating, .listening, .checking, .speaking, .waiting, .muted,
                                .paused(nil), .unavailable("Headset disconnected"), .ending]
        for state in all where state != .ending {
            check(CallControls.for(state: state, callVisible: true).includesEndCall, "end call reachable: \(state)")
        }
        check(CallControls.for(state: .ending, callVisible: true) == .releasing, "nothing to press while releasing")
        check(CallControls.for(state: .unavailable("Route lost"), callVisible: true) == .endOnly,
              "route lost in a call offers End call, not Retry")
        check(CallControls.for(state: .listening, callVisible: true) == .inCall, "live call controls")
        check(CallControls.for(state: .unavailable("Call failed"), callVisible: false) == .start(retry: true),
              "retry only after the call is gone")
        check(CallControls.for(state: .ready, callVisible: false) == .start(retry: false), "start")
        check(!CallControls.for(state: .ready, callVisible: false).includesEndCall, "no end call without a call")

        // In-call mute (M4-6b): shown on the dial, never a live microphone, and End call stays with Unmute.
        check(DialState.from(phase: .inCall, activity: .speaking, callMuted: true) == .muted, "muted call shows muted")
        check(DialState.from(phase: .inCall, activity: .listening) == .listening, "mute defaults off")
        check(DialState.from(phase: .verifyingRoute, activity: .listening, callMuted: true) == .activating,
              "mute does not hide set-up")
        check(DialState.from(phase: .endingCall, activity: nil, callMuted: true) == .ending, "ending wins over mute")
        check(!DialState.muted.microphoneLive && DialState.muted.usesVoiceSurface, "muted: no live mic, still a call")
        check(DialState.muted.title == "Muted" && DialState.muted.motion == .still, "muted is labelled and still")
        check(CallControls.for(state: .muted, callVisible: true) == .inCall, "muted keeps Unmute and End call")
        check(CarvisCue.forTransition(from: .listening, to: .muted) == nil, "muting plays no cue")

        print("\(checks) dial, cue and shell checks passed")
    }
}
