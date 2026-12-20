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

    /// True when nothing in the pose depends on time: the dial can stop drawing frames.
    var isStatic: Bool {
        breath == 0 && drift == 0 && listen == 0 && speak == 0 && scan == 0 && orbit == 0 && spin == 0
    }

    /// The contracted pose a call collapses into (and a lab call blooms out of).
    static let dormant = DialPose(scale: 0.8, reach: 0.12, brightness: 0.3)

    static func pose(for state: DialState, reduceMotion: Bool = false) -> DialPose {
        var pose: DialPose
        switch state {
        case .ready:
            pose = DialPose()
        case .standby:
            pose = DialPose(brightness: 0.9, breath: 0.025, breathPeriod: DialMotion.breathPeriod, drift: 0.04)
        case .activating:
            pose = DialPose(reach: 1, brightness: 0.95, drift: 0.05, orbit: 1, glow: 0.25)
        case .listening:
            pose = DialPose(reach: 0.92, drift: 0.08, listen: 1, glow: 0.45)
        case .checking:
            pose = DialPose(reach: 0.78, brightness: 0.92, drift: 0.03, scan: 1, segments: 1, glow: 0.2)
        case .speaking:
            pose = DialPose(reach: 0.9, drift: 0.04, speak: 1, glow: 0.6)
        case .waiting:
            pose = DialPose(reach: 0.62, brightness: 0.8, breath: 0.03, breathPeriod: 4.2, drift: 0.06, spin: 5)
        case .muted:
            pose = DialPose(scale: 0.96, uniform: 1, tick: 9, brightness: 0.62, breath: 0.012, breathPeriod: 4.2)
        case .paused:
            pose = DialPose(scale: 0.94, uniform: 1, tick: 5, brightness: 0.42)
        case .ending:
            pose = DialPose.dormant
        case .unavailable:
            pose = DialPose(reach: 0.62, brightness: 0.85, gap: 1)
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
        return still
    }

    static func mix(_ a: DialPose, _ b: DialPose, _ t: Double) -> DialPose {
        let t = min(max(t.isFinite ? t : 1, 0), 1)
        func m(_ x: Double, _ y: Double) -> Double { x + (y - x) * t }
        return DialPose(
            scale: m(a.scale, b.scale), reach: m(a.reach, b.reach), uniform: m(a.uniform, b.uniform),
            tick: m(a.tick, b.tick), brightness: m(a.brightness, b.brightness), breath: m(a.breath, b.breath),
            breathPeriod: m(a.breathPeriod, b.breathPeriod), drift: m(a.drift, b.drift), listen: m(a.listen, b.listen),
            speak: m(a.speak, b.speak), scan: m(a.scan, b.scan), segments: m(a.segments, b.segments),
            orbit: m(a.orbit, b.orbit), gap: m(a.gap, b.gap), glow: m(a.glow, b.glow), spin: m(a.spin, b.spin))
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

/// The per-frame field: pure, so its rules are tested. `lockAges[j]` is how long ago segment j
/// locked (nil while open). `level` is the enveloped 0...1 voice level.
enum DialField {
    static func sample(index i: Int, pose p: DialPose, time t: Double, level: Double,
                       thinking: DialThinking? = nil, lockAges: [Double?] = []) -> RaySample {
        let ray = DialGeometry.rays[i]
        let degrees = Double(i) * DialGeometry.stepDegrees
        let level = min(max(level.isFinite ? level : 0, 0), 1)
        let base = ray.outer - DialGeometry.inner
        let di = Double(i)

        var length = base * p.reach
        length += (p.tick - length) * p.uniform
        var inner = DialGeometry.inner
        var opacity = ray.opacity * p.brightness

        // Organic shimmer: two slow incommensurate waves, different per ray.
        if p.drift > 0 {
            let wave = 0.5 * sin(0.8 * t + di * 0.61) + 0.5 * sin(1.3 * t + di * 1.37)
            length *= 1 + p.drift * wave
        }

        // The technician's voice: an uneven field that reaches inwards, as if the dial is taking it in.
        if p.listen > 0 && level > 0 {
            let field = 0.5 + 0.5 * sin(3.1 * t + di * 0.9) * cos(1.7 * t - di * 0.23)
            length *= 1 + p.listen * level * (0.3 + 1.15 * field)
            inner *= 1 - 0.045 * p.listen * level
            opacity *= 1 + 0.45 * p.listen * level
        }

        // CARVIS's voice: an even pulse outwards.
        if p.speak > 0 && level > 0 {
            let even = 0.82 + 0.18 * sin(di * 0.5 + 2 * t)
            length *= 1 + p.speak * level * 0.75 * even
            inner *= 1 + 0.03 * p.speak * level
            opacity *= 1 + 0.3 * p.speak * level
        }

        // Connecting: one wide highlight orbiting once every 1.6 s.
        if p.orbit > 0 {
            let head = (t / 1.6).truncatingRemainder(dividingBy: 1) * 360
            let near = exp(-trail(behind: head, at: degrees) / 90)
            opacity *= (1 - 0.4 * p.orbit) + 0.75 * p.orbit * near
            length *= 1 + 0.18 * p.orbit * near
        }

        // Checking: segments, a searching comet in the open segment, and locks.
        if let thinking, thinking.steps > 0, p.segments > 0 || p.scan > 0 {
            let steps = thinking.steps
            let segment = DialThinking.segment(ofDegrees: degrees, steps: steps)
            let span = 360 / Double(steps)
            let fromTop = (degrees + 90).truncatingRemainder(dividingBy: 360)
            let withinSegment = fromTop - Double(segment) * span
            // Two rays dim at each boundary so the ring reads as segments.
            let edge = min(withinSegment, span - withinSegment)
            if edge < DialGeometry.stepDegrees * 1.5 {
                opacity *= 1 - 0.85 * p.segments
            }
            let age = segment < lockAges.count ? lockAges[segment] : nil
            if let age {
                // Locked: rays settle to one clean length with a springy overshoot and a brief flash.
                let settle = 1 - exp(-age * 9) * cos(age * 14)
                let lockedLength = 17.0
                length += (lockedLength - length) * min(max(settle, 0), 1.25) * p.segments
                opacity += (0.95 * p.brightness - opacity) * p.segments
                opacity *= 1 + 0.6 * exp(-age * 4)
            } else {
                // Open: the comet sweeps every 1.1 s; the active segment shimmers.
                let head = (t / 1.1).truncatingRemainder(dividingBy: 1) * 360 - 90
                let near = exp(-trail(behind: head, at: degrees) / 38)
                let active = segment == thinking.resolved
                let gain = active ? 1.0 : 0.35
                opacity *= (1 - 0.45 * p.scan) + p.scan * gain * 0.95 * near
                length *= 1 + p.scan * gain * 0.4 * near
                if active {
                    opacity *= 1 + 0.25 * p.scan * (0.5 + 0.5 * sin(9 * t + di))
                }
            }
        }

        // Unavailable: a broken ring.
        if p.gap > 0 && i % 2 == 1 {
            opacity *= 1 - p.gap
        }

        // Breathing and whole-dial scale.
        var scale = p.scale
        if p.breath > 0 && p.breathPeriod > 0 {
            scale *= 1 + p.breath * sin(2 * .pi * t / p.breathPeriod)
        }
        if p.speak > 0 { scale *= 1 + 0.035 * p.speak * level }

        let outer = inner + max(length, 0)
        return RaySample(inner: inner * scale, outer: outer * scale, opacity: min(max(opacity, 0), 1))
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

    /// Convergence squeeze once every step has locked: a single inward breath, 0 afterwards.
    static func convergence(sinceComplete age: Double?) -> Double {
        guard let age, age >= 0 else { return 1 }
        return 1 - 0.05 * exp(-age * 5) * sin(min(age * 10, .pi))
    }
}
