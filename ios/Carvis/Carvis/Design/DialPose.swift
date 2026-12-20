import Foundation

/// A continuous description of the dial at one instant. Every dial state is a pose, and the dial
/// never cuts between states: it blends the pose it is showing now into the next one
/// (`DialPose.mix`), so a change mid-transition starts from wherever the rays are.
/// Pure Foundation so the grammar is tested with `swiftc` (ios/Tests/DesignLabTests.swift).
struct DialPose: Equatable {
    /// Whole-dial radial scale; 1 is the Figma artwork (228-point box).
    var scale: Double = 1
    /// Multiplier on each ray's organic length (outer minus inner radius).
    var reach: Double = 1
    /// 0 keeps the organic lengths; 1 draws every ray `tick` points long (paused, muted).
    var uniform: Double = 0
    var tick: Double = 10
    /// Opacity multiplier on the artwork's own per-ray opacity.
    var brightness: Double = 1
    /// Breathing amplitude as a fraction of the scale, and its period in seconds.
    var breath: Double = 0
    var breathPeriod: Double = 2.4
    /// Slow organic shimmer of ray lengths, as a fraction of the length.
    var drift: Double = 0
    /// Gain of the technician's voice: uneven rays that reach in towards the wordmark.
    var listen: Double = 0
    /// Gain of CARVIS's voice: an even outward pulse with echo rings.
    var speak: Double = 0
    /// Checking: a comet that searches the open segment (moving part).
    var scan: Double = 0
    /// Checking: the ring reads as segments that lock as evidence resolves (static part, kept with Reduce Motion).
    var segments: Double = 0
    /// Connecting: one slow orbiting highlight.
    var orbit: Double = 0
    /// Unavailable: every other ray removed, so the ring reads as broken.
    var gap: Double = 0
    /// Soft halo behind the rays, scaled by the live level.
    var glow: Double = 0
    /// Rotation of the whole field, degrees per second.
    var spin: Double = 0
    /// Bay Mode standby: a thin ring that leaves the dial every breath, like sonar. "Listening for Hey CARVIS",
    /// readable from a metre away. The halo (`glow`) stays when Reduce Motion removes the ring's travel.
    var sonar: Double = 0
    /// A still halo that stays with Reduce Motion (standby's glow at rest), on top of the voice-driven `glow`.
    var aura: Double = 0
    /// Error: a wedge of the ring is broken out and the bars beside it are cut short (a fault, not a quiet gap).
    var fracture: Double = 0

    /// True when nothing in the pose depends on time: the dial can stop drawing frames.
    var isStatic: Bool {
        breath == 0 && drift == 0 && listen == 0 && speak == 0 && scan == 0 && orbit == 0 && spin == 0 && sonar == 0
    }

    /// The contracted pose a call collapses into (and a lab call blooms out of).
    static let dormant = DialPose(scale: 0.8, reach: 0.12, brightness: 0.3)

    static func pose(for state: DialState, reduceMotion: Bool = false) -> DialPose {
        var pose: DialPose
        switch state {
        case .ready:
            // At rest but alive: a slow, low breath per bar. No halo and no sonar, so it never reads as listening.
            pose = DialPose(breath: 0.008, breathPeriod: 4.8, drift: 0.05)
        case .standby:
            // Listening for the wake word: a fuller breath every 2.4 s, a halo, and a sonar ring on every breath.
            pose = DialPose(brightness: 1, breath: 0.03, breathPeriod: DialMotion.breathPeriod, drift: 0.12, glow: 0.55,
                            sonar: 1, aura: 0.13)
        case .activating:
            pose = DialPose(reach: 1, brightness: 0.95, drift: 0.14, orbit: 1, glow: 0.25)
        case .listening:
            pose = DialPose(reach: 0.92, drift: 0.12, listen: 1, glow: 0.45)
        case .checking:
            pose = DialPose(reach: 0.78, brightness: 0.92, drift: 0.08, scan: 1, segments: 1, glow: 0.2)
        case .speaking:
            pose = DialPose(reach: 0.9, drift: 0.1, speak: 1, glow: 0.6)
        case .waiting:
            pose = DialPose(reach: 0.62, brightness: 0.8, breath: 0.03, breathPeriod: 4.2, drift: 0.14, spin: 5)
        case .muted:
            pose = DialPose(scale: 0.96, uniform: 1, tick: 9, brightness: 0.62, breath: 0.012, breathPeriod: 4.2, drift: 0.06)
        case .paused:
            pose = DialPose(scale: 0.94, uniform: 1, tick: 5, brightness: 0.42, drift: 0.035)
        case .ending:
            pose = DialPose.dormant
        case .unavailable:
            // Offline or a lost line: every other bar gone, the rest short and dimmed.
            pose = DialPose(reach: 0.58, brightness: 0.45, drift: 0.025, gap: 1)
        case .error:
            // A fault: a wedge broken out at one o'clock, the bars beside it cut short.
            pose = DialPose(reach: 0.8, brightness: 0.7, drift: 0.02, fracture: 1)
        }
        return reduceMotion ? pose.stilled : pose
    }

    /// The same pose with every time-based motion removed (Reduce Motion): shape, length and
    /// segments still tell the states apart.
    var stilled: DialPose {
        var still = self
        still.breath = 0
        still.drift = 0
        still.listen = 0
        still.speak = 0
        still.scan = 0
        still.orbit = 0
        still.spin = 0
        still.sonar = 0
        return still
    }

    /// The same pose while CARVIS works on a spoken question: a searching comet, the voice quietened, no segments.
    func pondering(reduceMotion: Bool) -> DialPose {
        var pose = self
        pose.listen *= 0.35
        pose.reach = min(pose.reach, 0.82)
        if !reduceMotion { pose.scan = max(pose.scan, 0.7) }
        pose.glow = max(pose.glow, 0.25)
        return pose
    }

    static func mix(_ a: DialPose, _ b: DialPose, _ t: Double) -> DialPose {
        let t = min(max(t.isFinite ? t : 1, 0), 1)
        func m(_ x: Double, _ y: Double) -> Double { x + (y - x) * t }
        return DialPose(
            scale: m(a.scale, b.scale), reach: m(a.reach, b.reach), uniform: m(a.uniform, b.uniform),
            tick: m(a.tick, b.tick), brightness: m(a.brightness, b.brightness), breath: m(a.breath, b.breath),
            breathPeriod: m(a.breathPeriod, b.breathPeriod), drift: m(a.drift, b.drift), listen: m(a.listen, b.listen),
            speak: m(a.speak, b.speak), scan: m(a.scan, b.scan), segments: m(a.segments, b.segments),
            orbit: m(a.orbit, b.orbit), gap: m(a.gap, b.gap), glow: m(a.glow, b.glow), spin: m(a.spin, b.spin),
            sonar: m(a.sonar, b.sonar), aura: m(a.aura, b.aura), fracture: m(a.fracture, b.fracture))
    }
}

/// How long and with which curve the dial morphs between two states.
struct DialTransition: Equatable {
    enum Curve: Equatable {
        /// Fast start, soft landing: the radial expansion and contraction (180–240 ms).
        case radial
        /// A critically damped spring: every other morph.
        case settle
    }

    let duration: Double
    let curve: Curve
    /// Whole-dial scale the transition starts from, growing to 1 as it lands (activation's
    /// radial expansion). 1 means no extra movement.
    var expansion: Double = 1

    static let morph = DialTransition(duration: 0.48, curve: .settle)

    static func between(_ old: DialState, _ new: DialState, reduceMotion: Bool = false) -> DialTransition {
        if reduceMotion { return DialTransition(duration: 0.2, curve: .settle) }
        switch new {
        case .activating where old != .activating:
            return DialTransition(duration: DialMotion.radialDuration, curve: .radial, expansion: 0.88)
        case .ending:
            return DialTransition(duration: DialMotion.radialDuration, curve: .radial)
        case .ready where old == .ending:
            // After a call collapses the resting dial blooms back slowly.
            return DialTransition(duration: 0.7, curve: .settle)
        default:
            return .morph
        }
    }

    /// The extra scale at a given eased progress: `expansion` at 0, exactly 1 once landed.
    func scale(atProgress progress: Double) -> Double {
        expansion + (1 - expansion) * min(max(progress, 0), 1)
    }

    /// Eased progress 0...1 after `elapsed` seconds. Always reaches exactly 1 at the duration.
    func progress(_ elapsed: Double) -> Double {
        guard duration > 0 else { return 1 }
        let p = min(max(elapsed / duration, 0), 1)
        switch curve {
        case .radial:
            return 1 - pow(1 - p, 3)
        case .settle:
            // Critically damped spring response, normalised so it lands on 1.
            let w = 6.5
            let raw = 1 - (1 + w * p) * exp(-w * p)
            let end = 1 - (1 + w) * exp(-w)
            return raw / end
        }
    }
}

/// The checking state's thought process: the ring splits into one segment per evidence step;
/// a segment locks when its step resolves. Never a percentage.
struct DialThinking: Equatable {
    var steps: Int
    var resolved: Int

    var isComplete: Bool { steps > 0 && resolved >= steps }

    /// Segment of a ray (0-based, clockwise from 12 o'clock), given its angle from 3 o'clock.
    static func segment(ofDegrees degrees: Double, steps: Int) -> Int {
        guard steps > 0 else { return 0 }
        let fromTop = (degrees + 90).truncatingRemainder(dividingBy: 360)
        let positive = fromTop < 0 ? fromTop + 360 : fromTop
        return min(Int(positive / (360 / Double(steps))), steps - 1)
    }
}

/// What one ray looks like in one frame, in dial points (228-point box) before scaling.
struct RaySample: Equatable {
    var inner: Double
    var outer: Double
    var opacity: Double
}

/// Where one bar wants to be this frame. `rest` is its length without any voice, so the voice's
/// extension can be pointed inwards (listening) or outwards (speaking).
struct RayTarget: Equatable {
    var rest: Double
    var length: Double
    var opacity: Double
}

/// The per-frame field: where every bar wants to be. Pure, so its rules are tested; the springs in
/// `DialBars` follow these targets with their own lag and overshoot. `lockAges[j]` is how long ago
/// segment j locked (nil while open).
enum DialField {
    /// How long a lock takes to sweep across its segment, bar by bar, seconds.
    static let lockCascade: Double = 0.22
    static let lockedLength: Double = 17

    static func target(index i: Int, pose p: DialPose, time t: Double, voice: VoiceBands,
                       thinking: DialThinking? = nil, lockAges: [Double?] = [], bursts: [DialBurst] = []) -> RayTarget {
        let ray = DialGeometry.rays[i]
        let count = DialGeometry.rays.count
        let degrees = Double(i) * DialGeometry.stepDegrees
        let di = Double(i)
        let sustain = clamp(voice.sustain), sibilance = clamp(voice.sibilance)

        var length = (ray.outer - DialGeometry.inner) * p.reach
        length += (p.tick - length) * p.uniform
        var opacity = ray.opacity * p.brightness

        // Idle life: each bar drifts on its own (layered noise plus its own slow sine).
        if p.drift > 0 {
            let field = DialNoise.ring(i, count: count, time: t, cells: 14, rate: 0.35, seed: 3)
            let own = sin(t * (0.45 + 0.5 * DialNoise.hash(i)) * 2 * .pi + DialNoise.hash(i + 101) * 6.28)
            length *= 1 + p.drift * (0.7 * field + 0.3 * own)
        }
        // Breathing travels around the ring instead of scaling it.
        if p.breath > 0 && p.breathPeriod > 0 {
            length *= 1 + p.breath * 4 * sin(2 * .pi * (t / p.breathPeriod - di / Double(count) * 0.5))
        }

        // Connecting: one wide highlight orbiting once every 1.6 s.
        if p.orbit > 0 {
            let head = (t / 1.6).truncatingRemainder(dividingBy: 1) * 360
            let near = exp(-trail(behind: head, at: degrees) / 90)
            opacity *= (1 - 0.4 * p.orbit) + 0.75 * p.orbit * near
            length *= 1 + 0.25 * p.orbit * near
        }

        // Checking: segments, a searching comet with shimmering bars in the open segment, and locks
        // that cascade across their segment bar by bar.
        if let thinking, thinking.steps > 0, p.segments > 0 || p.scan > 0 {
            let steps = thinking.steps
            let segment = DialThinking.segment(ofDegrees: degrees, steps: steps)
            let span = 360 / Double(steps)
            let fromTop = (degrees + 90).truncatingRemainder(dividingBy: 360)
            let within = fromTop - Double(segment) * span
            if min(within, span - within) < DialGeometry.stepDegrees * 1.5 {
                opacity *= 1 - 0.85 * p.segments
            }
            let age = (segment < lockAges.count ? lockAges[segment] : nil).map { $0 - within / span * lockCascade }
            if let age, age >= 0 {
                length += (lockedLength - length) * p.segments
                opacity += (0.95 * p.brightness - opacity) * p.segments
                opacity *= 1 + 0.6 * exp(-age * 4)
            } else {
                let head = (t / 1.1).truncatingRemainder(dividingBy: 1) * 360 - 90
                let near = exp(-trail(behind: head, at: degrees) / 38)
                let active = segment == thinking.resolved
                let gain = active ? 1.0 : 0.35
                opacity *= (1 - 0.45 * p.scan) + p.scan * gain * 0.95 * near
                length *= 1 + p.scan * gain * 0.45 * near
                if active {
                    let shimmer = DialNoise.ring(i, count: count, time: t, cells: 40, rate: 3.2, seed: 11)
                    length *= 1 + 0.4 * p.scan * shimmer
                    opacity *= 1 + 0.25 * p.scan * (0.5 + 0.5 * shimmer)
                }
            }
        }

        // Error: a wedge broken out, the bars at its edges cut short.
        if p.fracture > 0 {
            let away = fractureDistance(degrees: degrees)
            if away < fractureHalfWidth {
                opacity *= 1 - p.fracture
            } else if away < fractureHalfWidth + 14 {
                let edge = (away - fractureHalfWidth) / 14
                length *= 1 - p.fracture * 0.65 * (1 - edge)
            }
        }

        let rest = max(length, 0)

        // The voice as a pseudo-spectrum mapped around the ring: sustained energy over a moving
        // noise field, a travelling wave (clockwise while CARVIS speaks, anticlockwise while
        // listening), and a fast sibilance jitter on scattered bars. Onsets arrive as kicks.
        let gain = p.listen + p.speak
        if gain > 0 && (sustain > 0 || sibilance > 0) {
            let field = 0.5 + 0.5 * DialNoise.ring(i, count: count, time: t, cells: 9, rate: 1.4, seed: 5)
            let direction = p.speak >= p.listen ? -1.0 : 1.0
            let travel = 0.5 + 0.5 * sin(2 * .pi * 3 * di / Double(count) + direction * 5.5 * t)
            let scatter = DialNoise.hash(i &* 31 &+ Int(t * 22)) > 0.72 ? 1.0 : 0
            let energy = sustain * (0.3 + 0.75 * field + 0.35 * travel) + sibilance * scatter * 0.45
            length += rest * gain * energy * 1.25
            opacity *= 1 + 0.35 * gain * energy
        }
        if gain > 0 && !bursts.isEmpty {
            let burst = min(bursts.reduce(0) { $0 + $1.energy(at: i, count: count, time: t) }, 1.5)
            length += max(rest, 8) * gain * burst * 1.3
            opacity *= 1 + 0.4 * gain * burst
        }

        // Unavailable: a broken ring.
        if p.gap > 0 && i % 2 == 1 { opacity *= 1 - p.gap }

        return RayTarget(rest: rest, length: max(length, 0), opacity: min(max(opacity, 0), 1))
    }

    /// Places a bar of the given (spring) length: the voice's extension reaches inwards while
    /// listening and pushes outwards while speaking. The whole dial is scaled by the pose.
    static func shape(index i: Int, pose p: DialPose, length: Double, rest: Double, opacity: Double,
                      time t: Double) -> RaySample {
        let extension_ = max(length - rest, 0)
        let gain = p.listen + p.speak
        let inwardShare = gain > 0 ? p.listen / gain * 0.6 : 0
        var inner = DialGeometry.inner
        inner -= min(extension_ * inwardShare, 22)
        // Never across the letters: the inward reach stops at the wordmark's edge.
        inner = max(inner, min(DialGeometry.inner, wordmarkClearance(degrees: Double(i) * DialGeometry.stepDegrees)))
        inner += extension_ * (gain > 0 ? p.speak / gain : 0) * 0.12
        var scale = p.scale
        if p.breath > 0 && p.breathPeriod > 0 {
            scale *= 1 + p.breath * 0.3 * sin(2 * .pi * t / p.breathPeriod)
        }
        let outer = inner + max(length, 0)
        return RaySample(inner: inner * scale, outer: outer * scale, opacity: min(max(opacity, 0), 1))
    }

    /// One bar without springs: the target placed directly (Reduce Motion, tests, first frame).
    static func sample(index i: Int, pose p: DialPose, time t: Double, level: Double,
                       thinking: DialThinking? = nil, lockAges: [Double?] = []) -> RaySample {
        let level = clamp(level)
        let target = self.target(index: i, pose: p, time: t, voice: VoiceBands(sustain: level), thinking: thinking,
                                 lockAges: lockAges)
        return shape(index: i, pose: p, length: target.length, rest: target.rest, opacity: target.opacity, time: t)
    }

    private static func clamp(_ value: Double) -> Double { min(max(value.isFinite ? value : 0, 0), 1) }

    /// Where the error wedge is centred (degrees clockwise from 3 o'clock: one o'clock) and its half width.
    static let fractureCenter: Double = -60
    static let fractureHalfWidth: Double = 26

    /// Degrees between a bar and the error wedge's centre, 0...180.
    static func fractureDistance(degrees: Double) -> Double {
        let raw = abs((degrees - fractureCenter).truncatingRemainder(dividingBy: 360))
        return min(raw, 360 - raw)
    }

    /// The wordmark's keep-out, in dial points: an ellipse a little larger than "CARVIS" (52% of the box wide).
    /// Bars that reach inwards while listening stop at its edge, so they never cross the letters.
    static let wordmarkHalfWidth: Double = 65
    static let wordmarkHalfHeight: Double = 19

    /// The least inner radius a bar at this angle may have, so it stays clear of the wordmark.
    static func wordmarkClearance(degrees: Double) -> Double {
        let radians = degrees * .pi / 180
        let a = wordmarkHalfWidth, b = wordmarkHalfHeight
        let denominator = ((b * cos(radians)) * (b * cos(radians)) + (a * sin(radians)) * (a * sin(radians))).squareRoot()
        return denominator > 0 ? a * b / denominator + 3 : a
    }

    /// Degrees from `degrees` back to `head`, going against the direction of travel (0..<360).
    static func trail(behind head: Double, at degrees: Double) -> Double {
        let value = (head - degrees).truncatingRemainder(dividingBy: 360)
        return value < 0 ? value + 360 : value
    }

    /// Whole-field rotation for the pose at a time, degrees.
    static func rotation(pose: DialPose, time: Double) -> Double {
        (pose.spin * time).truncatingRemainder(dividingBy: 360)
    }

    /// Convergence once every step has locked: one inward breath that travels around the ring
    /// (`delay` per bar), 1 before and after.
    static func convergence(sinceComplete age: Double?, delay: Double = 0) -> Double {
        guard let age else { return 1 }
        let local = age - delay
        guard local >= 0 else { return 1 }
        return 1 - 0.05 * exp(-local * 5) * sin(min(local * 10, .pi))
    }
}
