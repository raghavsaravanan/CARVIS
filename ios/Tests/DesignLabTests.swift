import Foundation

/// swiftc -D DEBUG ConversationMachine.swift DialState.swift DialGeometry.swift DialPose.swift CallChoreography.swift
///   CarvisCue.swift CueSynthesis.swift LiveCallModel.swift DesignLabScript.swift this file
@main
struct DesignLabTests {
    static func main() {
        var checks = 0
        func check(_ value: Bool, _ description: String) {
            precondition(value, description)
            checks += 1
        }
        func close(_ a: Double, _ b: Double, _ tolerance: Double = 1e-9) -> Bool { abs(a - b) <= tolerance }

        let all: [DialState] = [.ready, .standby, .activating, .listening, .checking, .speaking, .waiting, .muted,
                                .paused(nil), .ending, .unavailable(nil)]

        // MARK: Pose grammar

        // Every state has its own pose, even with Reduce Motion (ready and activating share a shape when still).
        let stillPoses = all.map { DialPose.pose(for: $0, reduceMotion: true) }
        for (i, a) in stillPoses.enumerated() {
            for (j, b) in stillPoses.enumerated() where j > i {
                check(a != b, "distinct still poses: \(all[i]) / \(all[j])")
            }
        }
        // States that must be told apart from a metre stay distinct even when still.
        let still = { (state: DialState) in DialPose.pose(for: state, reduceMotion: true) }
        check(still(.waiting) != still(.paused(nil)) && still(.paused(nil)) != still(.unavailable(nil))
              && still(.waiting) != still(.unavailable(nil)) && still(.muted) != still(.paused(nil)),
              "waiting, muted, paused and unavailable differ at rest")
        check(still(.unavailable(nil)).gap == 1, "unavailable reads as a broken ring")
        check(still(.paused(nil)).uniform == 1 && still(.muted).uniform == 1, "paused and muted are even ticks")
        check(still(.checking).segments == 1, "checking keeps its segments with Reduce Motion")
        for state in all {
            check(DialPose.pose(for: state, reduceMotion: true).isStatic, "Reduce Motion is static: \(state)")
        }
        check(!DialPose.pose(for: .listening).isStatic && DialPose.pose(for: .listening).listen == 1, "listening follows the voice")
        check(DialPose.pose(for: .speaking).speak == 1 && DialPose.pose(for: .speaking).listen == 0, "speaking follows playback")
        check(DialPose.pose(for: .standby).breathPeriod == DialMotion.breathPeriod, "standby breathes every 2.4 s")
        let readyPose = DialPose.pose(for: .ready), standbyPose = DialPose.pose(for: .standby)
        check(!readyPose.isStatic && readyPose.drift <= 0.05 && readyPose.breath < standbyPose.breath,
              "ready is alive, but only a low breath")
        check(readyPose.glow == 0 && readyPose.sonar == 0 && readyPose.aura == 0 && readyPose.listen == 0,
              "ready never looks like listening: no halo, no sonar, no voice")
        check(standbyPose.sonar > 0 && standbyPose.aura > 0 && still(.standby).aura > 0 && still(.standby) != still(.ready),
              "standby is a listening breath, and stays distinct from idle with Reduce Motion")
        check(still(.error(nil)).fracture == 1 && still(.error(nil)) != still(.unavailable(nil)),
              "error is a fractured ring, not the offline one")
        check(still(.unavailable(nil)).brightness < 0.5, "offline is dimmed")
        check(DialPose.pose(for: .ending) == .dormant, "ending contracts to the dormant pose")

        // Mixing is continuous: endpoints exact, midpoint between, clamped, NaN lands on the target.
        let a = DialPose.pose(for: .listening), b = DialPose.pose(for: .checking)
        check(DialPose.mix(a, b, 0) == a && DialPose.mix(a, b, 1) == b, "mix endpoints")
        let mid = DialPose.mix(a, b, 0.5)
        check(close(mid.reach, (a.reach + b.reach) / 2) && close(mid.scan, 0.5), "mix midpoint")
        check(DialPose.mix(a, b, 3) == b && DialPose.mix(a, b, -1) == a && DialPose.mix(a, b, .nan) == b, "mix clamps")

        // Transitions: radial expansion and contraction inside 180–240 ms; everything else springs.
        let expand = DialTransition.between(.ready, .activating)
        check(expand.curve == .radial && (0.18...0.24).contains(expand.duration), "activation expands in 180–240 ms")
        let contract = DialTransition.between(.speaking, .ending)
        check(contract.curve == .radial && (0.18...0.24).contains(contract.duration), "ending contracts in 180–240 ms")
        check(DialTransition.between(.listening, .checking) == .morph, "in-call changes morph")
        check(expand.scale(atProgress: 0) < 0.95 && expand.scale(atProgress: 1) == 1, "activation expands radially")
        check(contract.scale(atProgress: 0) == 1 && DialTransition.morph.scale(atProgress: 0.3) == 1,
              "only activation adds an expansion")
        for transition in [expand, contract, DialTransition.morph, DialTransition.between(.ending, .ready)] {
            check(transition.progress(0) == 0 && close(transition.progress(transition.duration), 1)
                  && transition.progress(99) == 1, "progress lands exactly")
            var last = -1.0
            for step in 0...40 {
                let value = transition.progress(transition.duration * Double(step) / 40)
                check(value >= last - 1e-12, "progress never goes backwards")
                last = value
            }
        }
        check(DialTransition(duration: 0, curve: .settle).progress(0) == 1, "zero duration is immediate")

        // MARK: The field

        let pose = DialPose.pose(for: .listening)
        for i in DialGeometry.rays.indices {
            let ray = DialField.sample(index: i, pose: pose, time: 3.7, level: 0.8)
            check(ray.outer >= ray.inner && ray.opacity >= 0 && ray.opacity <= 1 && ray.outer.isFinite, "sane ray \(i)")
        }
        // Silence draws the resting artwork; voice lengthens rays (listening) and pushes them out (speaking).
        let ready = still(.ready)
        let rest = DialField.sample(index: 4, pose: ready, time: 0, level: 0)
        check(close(rest.inner, DialGeometry.inner) && close(rest.outer, DialGeometry.rays[4].outer), "ready is the Figma artwork")
        check(close(rest.opacity, DialGeometry.rays[4].opacity), "ready keeps the artwork's opacity")
        let quiet = DialField.sample(index: 10, pose: still(.listening), time: 1, level: 0)
        let loud = DialField.sample(index: 10, pose: still(.listening).with(listen: 1), time: 1, level: 1)
        check(loud.outer - loud.inner > quiet.outer - quiet.inner, "the technician's voice lengthens rays")
        check(loud.inner < quiet.inner, "listening reaches in")
        let talking = DialField.sample(index: 10, pose: still(.speaking).with(speak: 1), time: 1, level: 1)
        check(talking.inner > DialField.sample(index: 10, pose: still(.speaking), time: 1, level: 1).inner,
              "speaking pushes out")
        check(DialField.sample(index: 10, pose: pose, time: 1, level: .nan) == DialField.sample(index: 10, pose: pose, time: 1, level: 0),
              "NaN level is silence")
        // Unavailable removes every other ray; paused draws even ticks.
        check(DialField.sample(index: 1, pose: still(.unavailable(nil)), time: 0, level: 0).opacity == 0
              && DialField.sample(index: 2, pose: still(.unavailable(nil)), time: 0, level: 0).opacity > 0, "broken ring")
        // Error: the wedge at one o'clock is gone, its edges cut short, the far side whole.
        let wedge = Int((DialField.fractureCenter + 360) / DialGeometry.stepDegrees)
        check(DialField.sample(index: wedge, pose: still(.error(nil)), time: 0, level: 0).opacity == 0
              && DialField.sample(index: (wedge + 50) % 100, pose: still(.error(nil)), time: 0, level: 0).opacity > 0,
              "error breaks out a wedge")
        // The bars never cross the wordmark, however far the voice pulls them in.
        for i in DialGeometry.rays.indices {
            let pulled = DialField.shape(index: i, pose: still(.listening).with(listen: 1), length: 200, rest: 10,
                                         opacity: 1, time: 0)
            check(pulled.inner >= DialField.wordmarkClearance(degrees: Double(i) * DialGeometry.stepDegrees) - 1e-9,
                  "clear of the wordmark at bar \(i)")
        }
        check(DialField.wordmarkClearance(degrees: 0) > DialField.wordmarkHalfWidth
              && DialField.wordmarkClearance(degrees: 90) < DialGeometry.inner, "keep-out follows the letters' shape")
        let ticks = DialGeometry.rays.indices.map { DialField.sample(index: $0, pose: still(.paused(nil)), time: 0, level: 0) }
        check(ticks.allSatisfy { close($0.outer - $0.inner, ticks[0].outer - ticks[0].inner) }, "paused ticks are even")

        // Thinking: segments from 12 o'clock, locks settle every ray of a segment to one length.
        check(DialThinking.segment(ofDegrees: 270, steps: 3) == 0, "12 o'clock starts segment 0")
        check(DialThinking.segment(ofDegrees: 0, steps: 3) == 0 && DialThinking.segment(ofDegrees: 60, steps: 3) == 1,
              "segments run clockwise")
        check(DialThinking.segment(ofDegrees: 200, steps: 3) == 2 && DialThinking.segment(ofDegrees: 269.9, steps: 3) == 2,
              "last segment closes the ring")
        check(DialThinking(steps: 3, resolved: 3).isComplete && !DialThinking(steps: 3, resolved: 2).isComplete, "complete")
        let checking = still(.checking)
        let thinking = DialThinking(steps: 3, resolved: 1)
        let locked = DialGeometry.rays.indices.filter { DialThinking.segment(ofDegrees: Double($0) * 3.6, steps: 3) == 0 }
            .map { DialField.sample(index: $0, pose: checking, time: 2, level: 0, thinking: thinking, lockAges: [5, nil, nil]) }
            .filter { $0.opacity > 0.5 }
        check(!locked.isEmpty && locked.allSatisfy { close($0.outer - $0.inner, locked[0].outer - locked[0].inner, 1e-6) },
              "a locked segment settles to one length")
        let segmentEdge = DialField.sample(index: 8, pose: checking, time: 2, level: 0, thinking: thinking, lockAges: [nil, nil, nil])
        check(segmentEdge.opacity < DialGeometry.rays[8].opacity * 0.5, "boundaries read as gaps between segments")
        check(DialField.convergence(sinceComplete: nil) == 1 && DialField.convergence(sinceComplete: 0.15) < 1
              && close(DialField.convergence(sinceComplete: 5), 1, 1e-6), "convergence is one inward breath")
        check(DialField.trail(behind: 10, at: 350) == 20 && DialField.trail(behind: 350, at: 10) == 340, "trail wraps")

        // MARK: Bars: per-bar springs, noise and the voice spectrum

        // A bar springs to its target with one overshoot, then settles; frames of any length stay stable.
        var single = DialBars(count: 100, length: 10)
        let goal = [Double](repeating: 20, count: 100)
        var peakLength = 0.0
        for _ in 0..<120 {
            single.step(towards: goal, elapsed: 1.0 / 120)
            peakLength = max(peakLength, single.length[0])
        }
        check(peakLength > 20.2, "springs overshoot: \(peakLength)")
        check(abs(single.length[0] - 20) < 0.3 && abs(single.velocity[0]) < 2, "springs settle within a second")
        var coarse = DialBars(count: 100, length: 10)
        for _ in 0..<40 { coarse.step(towards: goal, elapsed: 0.25) }
        check(coarse.length.allSatisfy { $0.isFinite && abs($0 - 20) < 0.5 }, "long frames are split and stay stable")
        var nan = DialBars(count: 100, length: 10)
        nan.step(towards: goal, elapsed: .nan)
        check(nan.length.allSatisfy { $0 == 10 }, "a NaN frame does nothing")
        // Bars have their own stiffness, so a shared target never moves them in lock-step.
        var halfway = DialBars(count: 100, length: 10)
        for _ in 0..<12 { halfway.step(towards: goal, elapsed: 1.0 / 120) }
        check(Set(halfway.length.map { ($0 * 1000).rounded() }).count > 50, "bars move independently")
        check((0..<100).map(DialBars.stiffness(of:)).allSatisfy { (0.75...1.25).contains($0) }, "stiffness range")
        // A kick bursts a region and ripples outwards to neighbours through the coupling, wrapping round.
        var burst = DialBars(lengths: [Double](repeating: 10, count: 100))
        burst.kick(at: 0, width: 4, speed: 200)
        check(burst.velocity[0] == 200 && burst.velocity[99] > 100 && burst.velocity[50] < 1e-6, "kick wraps the ring")
        let flat = [Double](repeating: 10, count: 100)
        var far = 0.0
        for _ in 0..<60 {
            burst.step(towards: flat, elapsed: 1.0 / 120)
            far = max(far, abs(burst.length[14] - 10))
        }
        check(far > 0.01, "coupling carries some energy beyond the kick: \(far)")
        // Bursts: speaking flows away from the centre, listening gathers in onto it.
        let out = DialBurst(start: 0, center: 50, strength: 1, direction: 1)
        let gather = DialBurst(start: 0, center: 50, strength: 1, direction: -1)
        check(out.energy(at: 50, count: 100, time: 0) > out.energy(at: 62, count: 100, time: 0)
              && out.energy(at: 62, count: 100, time: 0.25) > out.energy(at: 50, count: 100, time: 0.25), "speaking flows outwards")
        check(gather.energy(at: 74, count: 100, time: 0) > gather.energy(at: 50, count: 100, time: 0)
              && gather.energy(at: 50, count: 100, time: 0.5) > gather.energy(at: 74, count: 100, time: 0.5), "listening gathers in")
        check(out.energy(at: 2, count: 100, time: 0) == out.energy(at: 98, count: 100, time: 0), "bursts are symmetric")
        check(out.energy(at: 50, count: 100, time: -0.1) == 0 && out.energy(at: 50, count: 100, time: 2) == 0, "bursts live briefly")
        for _ in 0..<480 { burst.step(towards: flat, elapsed: 1.0 / 120) }
        check(burst.length.allSatisfy { abs($0 - 10) < 0.05 }, "a burst settles")
        var resting = DialBars(count: 100, length: 3)
        resting.settle(on: goal)
        check(resting.length == goal && resting.velocity.allSatisfy { $0 == 0 }, "settle puts bars on target at rest")

        // Noise: deterministic, in range, smooth in time, and seamless around the ring.
        var lastNoise = DialNoise.ring(7, count: 100, time: 0, cells: 9, rate: 1.4, seed: 5)
        for step in 1...400 {
            let value = DialNoise.ring(7, count: 100, time: Double(step) / 120, cells: 9, rate: 1.4, seed: 5)
            check(abs(value) <= 1 && abs(value - lastNoise) < 0.08, "noise is smooth in time")
            lastNoise = value
        }
        check(DialNoise.periodic(0, 0.3, period: 9) == DialNoise.periodic(9, 0.3, period: 9), "noise wraps the ring")
        check(DialNoise.ring(3, count: 100, time: 1.2, cells: 9, rate: 1, seed: 1)
              == DialNoise.ring(3, count: 100, time: 1.2, cells: 9, rate: 1, seed: 1), "noise is deterministic")
        check((0..<1000).map(DialNoise.hash).allSatisfy { (0..<1).contains($0) }, "hash range")

        // Voice bands: sustained energy keeps the 70/180 ms envelope; onsets fire on rises, once.
        var analyzer = VoiceAnalyzer()
        check(analyzer.update(level: 0, elapsed: 1.0 / 120, time: 0) == nil, "silence fires nothing")
        var fired = 0
        for frame in 1...36 {
            if analyzer.update(level: min(Double(frame) / 12, 1), elapsed: 1.0 / 120, time: Double(frame) / 120) != nil {
                fired += 1
            }
        }
        check(fired == 1, "one onset per rise: \(fired)")
        check(analyzer.bands.sustain > 0.9 && analyzer.bands.onset > 0, "sustain follows quickly; onset band set")
        for frame in 0..<60 { _ = analyzer.update(level: 0, elapsed: 1.0 / 120, time: 1 + Double(frame) / 120) }
        check(analyzer.bands.sustain < 0.1 && analyzer.bands.onset < 0.05, "release and onset decay")
        check(analyzer.onsets == 1, "onset count")

        // Locks cascade across a segment, bar by bar: early bars lock first.
        let cascade = still(.checking)
        let firstBar = DialGeometry.rays.indices.first { DialThinking.segment(ofDegrees: Double($0) * 3.6, steps: 3) == 0
            && DialField.sample(index: $0, pose: cascade, time: 0, level: 0, thinking: thinking, lockAges: [5, nil, nil]).opacity > 0.5 }!
        let early = DialField.target(index: 78, pose: cascade, time: 0, voice: VoiceBands(), thinking: thinking, lockAges: [0.05, nil, nil])
        let late = DialField.target(index: 25, pose: cascade, time: 0, voice: VoiceBands(), thinking: thinking, lockAges: [0.05, nil, nil])
        check(early.length == DialField.lockedLength && late.length != DialField.lockedLength, "lock sweeps clockwise")
        check(firstBar >= 0, "segment has bars")
        // Voice extension points inwards while listening and outwards while speaking.
        let inward = DialField.shape(index: 5, pose: still(.listening).with(listen: 1), length: 30, rest: 10, opacity: 1, time: 0)
        let outward = DialField.shape(index: 5, pose: still(.speaking).with(speak: 1), length: 30, rest: 10, opacity: 1, time: 0)
        check(inward.inner < DialGeometry.inner && outward.inner > DialGeometry.inner, "listening pulls in, speaking flows out")
        check(abs((inward.outer - inward.inner) - 30) < 1e-9 && abs((outward.outer - outward.inner) - 30) < 1e-9,
              "shape keeps the spring's length")
        // Idle states drift per bar, but paused and unavailable only faintly.
        let idle = DialGeometry.rays.indices.map { DialField.target(index: $0, pose: .pose(for: .waiting), time: 2, voice: VoiceBands()) }
        let idleLater = DialGeometry.rays.indices.map { DialField.target(index: $0, pose: .pose(for: .waiting), time: 2.5, voice: VoiceBands()) }
        let moved = zip(idle, idleLater).map { abs($0.length - $1.length) }
        check(Set(moved.map { ($0 * 100).rounded() }).count > 20, "waiting bars drift on their own")
        check(DialPose.pose(for: .paused(nil)).drift > 0 && DialPose.pose(for: .paused(nil)).drift < 0.05
              && !DialPose.pose(for: .paused(nil)).isStatic, "paused is nearly still, not frozen")

        // MARK: Choreography

        for spring in [Choreography.stage, Choreography.card, Choreography.step, Choreography.word, Choreography.press,
                       Choreography.release] {
            check(spring.duration > 0 && spring.duration <= 0.7 && (0...0.35).contains(spring.bounce), "calm springs")
        }
        check(Choreography.press.duration < Choreography.release.duration, "press is firmer than release")
        check(CallStage.connecting.dialSize(hasHistory: false) == 228 && CallStage.checking.dialSize(hasHistory: false) == 185
              && CallStage.speaking.dialSize(hasHistory: false) == 132, "Figma dial sizes")
        check(CallStage.ended.dialState == .ready && CallStage.ended.usesVoiceSurface, "ended stays on petrol")
        for stage in CallStage.allCases where stage != .ended {
            check(stage.usesVoiceSurface == stage.dialState.usesVoiceSurface || stage == .connecting,
                  "surface agrees with the dial: \(stage)")
        }

        // MARK: Cues

        for cue in CarvisCue.allCases {
            let spec = CueSynthesis.spec(for: cue)
            let samples = CueSynthesis.render(spec)
            let peak = Double(samples.map(abs).max() ?? 0)
            check(!samples.isEmpty && close(peak, spec.peak, 1e-4), "\(cue) normalised to its peak")
            check(spec.peak <= 0.5, "\(cue) stays well below full scale")
            check(abs(samples.first ?? 1) < 1e-3 && abs(samples.last ?? 1) < 1e-3, "\(cue) starts and ends on silence")
            check(spec.length <= 0.36, "\(cue) is short")
            check(spec.tones.allSatisfy { $0.frequency >= 580 && $0.frequency <= 3200 }, "\(cue) sits in the audible band")
            check(close(Double(samples.count), (spec.length * CueSynthesis.sampleRate).rounded(.up) + 1), "\(cue) length")
        }
        let activation = CueSynthesis.spec(for: .activation).tones
        check(activation.count == 2 && activation[1].frequency > activation[0].frequency, "activation rises: two notes")
        check(abs(CueSynthesis.spec(for: .activation).length - 0.18) < 0.02, "activation is about 180 ms")
        let lost = CueSynthesis.spec(for: .connectionLost).tones
        check(lost.count == 2 && lost[1].frequency < lost[0].frequency, "connection lost descends")
        let end = CueSynthesis.spec(for: .end).tones
        check(end[1].frequency < end[0].frequency && end.last?.frequency == activation.first?.frequency,
              "end resolves home to the activation's first note")
        check(CueSynthesis.spec(for: .end) != CueSynthesis.spec(for: .connectionLost), "end and failure are distinct")
        check(CueSynthesis.spec(for: .step).peak < CueSynthesis.spec(for: .saved).peak, "the step tick is the quietest")
        check(CarvisCue.step.haptic == .selection && CarvisCue.end.haptic == .success, "every cue has a haptic")

        // MARK: Scripted call

        let timeline = DesignLabScript.timeline
        let content = DesignLabScript.content
        check(zip(timeline.beats, timeline.beats.dropFirst()).allSatisfy { $0.time <= $1.time }, "beats in order")
        let labels = timeline.marks.map(\.label)
        check(labels == ["Connecting", "Listening", "Checking", "Speaking", "Follow-up", "Closing", "Ended"], "marks: \(labels)")
        check(timeline.snapshot(at: 0).stage == .connecting, "starts connecting")
        check(timeline.snapshot(at: timeline.duration + 1).stage == .ended, "holds on ended")
        // Stages appear in the briefed order, and never skip back except to listen again.
        var stages: [CallStage] = []
        var time = 0.0
        var heard = 0
        var lastTurn: Int?
        while time <= timeline.duration + 0.5 {
            let snapshot = timeline.snapshot(at: time)
            if stages.last != snapshot.stage { stages.append(snapshot.stage) }
            if snapshot.turn != lastTurn { heard = 0; lastTurn = snapshot.turn }
            check(snapshot.heardWords >= heard, "words only accumulate within a turn")
            heard = snapshot.heardWords
            if let turn = snapshot.turn {
                check(snapshot.heardWords <= content.turns[turn].question.count, "never more words than were said")
                check(snapshot.valueCharacters <= content.turns[turn].value.count, "never more characters than the value")
            }
            check((0...1).contains(timeline.level(at: time)), "level in range")
            time += 0.01
        }
        check(stages == [.connecting, .listening, .checking, .speaking, .listening, .checking, .speaking, .listening,
                         .ending, .ended], "the call's order: \(stages)")
        // The first question is fully heard before checking; the value is complete before the turn ends.
        let checkingStart = timeline.marks.first { $0.label == "Checking" }!.time
        check(timeline.snapshot(at: checkingStart).heardWords == content.turns[0].question.count, "heard before checking")
        let followUp = timeline.marks.first { $0.label == "Follow-up" }!.time
        let answered = timeline.snapshot(at: followUp - 0.01)
        check(answered.valueCharacters == content.turns[0].value.count && answered.conditionShown && answered.sourceShown,
              "the whole answer is revealed while it is spoken")
        check(timeline.snapshot(at: followUp).answered == 1 && timeline.snapshot(at: followUp).form(of: 0) == .historyRow,
              "the first answer becomes history when the follow-up starts")
        // The follow-up keeps the confirmed vehicle: its first step is already done.
        let secondChecking = timeline.beats.first { $0.time > followUp && $0.change == .stage(.checking) }!.time
        check(timeline.snapshot(at: secondChecking).steps.first == .done, "context retained on the follow-up")
        // Exactly one lock per step that had to be worked (3 + 2), so at most one tick each.
        check(timeline.locks(after: -1, through: timeline.duration) == 5, "one lock per worked step")
        // Each evidence step goes hidden → active → done in that order.
        let speakingStart = timeline.marks.first { $0.label == "Speaking" }!.time
        check(timeline.snapshot(at: speakingStart).resolvedSteps == 3, "every step resolved before speaking")
        check(timeline.snapshot(at: speakingStart).thinking == DialThinking(steps: 3, resolved: 3), "dial sees the locks")
        // Voices never overlap, and each is silent between words.
        for (x, y) in zip(timeline.utterances, timeline.utterances.dropFirst()) {
            check(x.end <= y.start, "voices take turns")
        }
        let first = timeline.utterances[0]
        check(first.voice == .technician && timeline.utterances[1].voice == .carvis, "technician asks, CARVIS answers")
        let gap = (first.words[0].end + first.words[1].start) / 2
        check(first.level(at: gap) == 0, "silence between words")
        let peak = stride(from: first.start, to: first.end, by: 0.005).map(first.level(at:)).max() ?? 0
        check(peak > 0.5, "speech reaches a clear level")
        check(Utterance.syllables(in: "torque") == 1 && Utterance.syllables(in: "caliper") == 3
              && Utterance.syllables(in: "metres.") >= 1, "syllables")
        // Forms: one shape per turn at a time, following the stage.
        var snapshot = LiveCallSnapshot(stage: .listening, turn: 0, heardWords: 0)
        check(snapshot.form(of: 0) == .words, "the question's space is reserved before the first word")
        snapshot.heardWords = 2
        check(snapshot.form(of: 0) == .words, "words while listening")
        snapshot.stage = .checking
        check(snapshot.form(of: 0) == .query, "query while checking")
        snapshot.stage = .speaking
        check(snapshot.form(of: 0) == .answer, "answer while speaking")
        snapshot.stage = .ended
        snapshot.answered = 1
        check(snapshot.form(of: 0) == .summaryRow, "summary row once ended")

        // MARK: Copy

        check(!content.turns.contains { $0.topic.contains("Carvis") || $0.source.contains("Carvis") }, "CARVIS in caps")
        for stage in CallStage.allCases { check(!stage.title.contains("Carvis"), "stage titles") }

        print("Design Lab checks passed: \(checks)")
    }
}

private extension DialPose {
    func with(listen: Double = 0, speak: Double = 0) -> DialPose {
        var pose = self
        pose.listen = listen
        pose.speak = speak
        return pose
    }
}
