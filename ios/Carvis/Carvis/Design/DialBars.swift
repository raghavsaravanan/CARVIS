import Foundation

/// Every bar of the dial is alive on its own: a damped spring with its own length, velocity and
/// stiffness, coupled to its two neighbours so energy ripples from bar to bar around the ring.
/// The field (`DialField.target`) sets where each bar wants to be; the springs add the lag,
/// overshoot and travel. Pure Foundation so the math is tested with `swiftc`.
struct DialBars: Equatable {
    /// Bar lengths (outer minus inner radius), dial points.
    private(set) var length: [Double]
    /// Bar velocities, dial points per second.
    private(set) var velocity: [Double]

    /// Base angular frequency of a bar's spring (rad/s): about 2.1 Hz, lively but not twitchy.
    static let omega: Double = 13
    /// Damping ratio: under-damped, so a bar overshoots once and settles.
    static let damping: Double = 0.5
    /// Neighbour coupling (1/s²): how strongly a bar is pulled towards the bars beside it.
    static let coupling: Double = 180
    /// Largest integration step; longer frames are split so the springs stay stable.
    static let maxStep: Double = 1.0 / 240
    /// A frame longer than this (app paused, debugger) is treated as this long.
    static let maxFrame: Double = 1.0 / 20

    init(count: Int, length: Double = 0) {
        self.length = Array(repeating: length, count: count)
        velocity = Array(repeating: 0, count: count)
    }

    init(lengths: [Double]) {
        length = lengths
        velocity = Array(repeating: 0, count: lengths.count)
    }

    var count: Int { length.count }

    /// Each bar's own stiffness multiplier, 0.75...1.25, fixed per bar so no two move in sync.
    static func stiffness(of index: Int) -> Double {
        0.75 + 0.5 * DialNoise.hash(index &* 7919 &+ 13)
    }

    /// Advances every spring towards its target by `elapsed` seconds.
    mutating func step(towards targets: [Double], elapsed: Double) {
        guard targets.count == count, count > 0 else { return }
        let frame = min(max(elapsed.isFinite ? elapsed : 0, 0), Self.maxFrame)
        guard frame > 0 else { return }
        let steps = max(Int((frame / Self.maxStep).rounded(.up)), 1)
        let h = frame / Double(steps)
        for _ in 0..<steps {
            var acceleration = [Double](repeating: 0, count: count)
            for i in 0..<count {
                let w = Self.omega * Self.stiffness(of: i)
                let left = length[(i + count - 1) % count]
                let right = length[(i + 1) % count]
                let spring = w * w * (targets[i] - length[i])
                let damp = 2 * Self.damping * w * velocity[i]
                let neighbours = Self.coupling * (left + right - 2 * length[i])
                acceleration[i] = spring - damp + neighbours
            }
            for i in 0..<count {
                // Semi-implicit Euler: velocity first, then position. Stable at these steps.
                velocity[i] += acceleration[i] * h
                length[i] += velocity[i] * h
                if length[i] < 0 { length[i] = 0; velocity[i] = max(velocity[i], 0) }
            }
        }
    }

    /// Puts every bar exactly on its target, at rest (Reduce Motion, first frame).
    mutating func settle(on targets: [Double]) {
        guard targets.count == count else { return }
        length = targets
        velocity = Array(repeating: 0, count: count)
    }

    /// A burst: a Gaussian push of velocity centred on a bar, wrapping around the ring.
    mutating func kick(at center: Int, width: Double, speed: Double) {
        guard count > 0, width > 0 else { return }
        for i in 0..<count {
            let raw = abs(i - center) % count
            let distance = Double(min(raw, count - raw))
            velocity[i] += speed * exp(-(distance * distance) / (2 * width * width))
        }
    }
}

/// Smooth, deterministic noise for the bars: value noise on a lattice that wraps around the ring.
enum DialNoise {
    /// 0..<1 from an integer, well mixed.
    static func hash(_ n: Int) -> Double {
        var x = UInt64(bitPattern: Int64(n)) &+ 0x9E37_79B9_7F4A_7C15
        x = (x ^ (x >> 30)) &* 0xBF58_476D_1CE4_E5B9
        x = (x ^ (x >> 27)) &* 0x94D0_49BB_1331_11EB
        x ^= x >> 31
        return Double(x >> 11) / Double(1 << 53)
    }

    /// Value noise in -1...1 over (x, y), periodic in x with `period` lattice cells.
    static func periodic(_ x: Double, _ y: Double, period: Int, seed: Int = 0) -> Double {
        guard period > 0 else { return 0 }
        let fx = floor(x), fy = floor(y)
        let tx = x - fx, ty = y - fy
        let sx = tx * tx * (3 - 2 * tx), sy = ty * ty * (3 - 2 * ty)
        func cell(_ i: Int, _ j: Int) -> Double {
            let wrapped = ((i % period) + period) % period
            return hash(wrapped &* 73_856_093 ^ j &* 19_349_663 ^ seed &* 83_492_791) * 2 - 1
        }
        let i = Int(fx), j = Int(fy)
        let a = cell(i, j), b = cell(i + 1, j), c = cell(i, j + 1), d = cell(i + 1, j + 1)
        let top = a + (b - a) * sx
        let bottom = c + (d - c) * sx
        return top + (bottom - top) * sy
    }

    /// Two octaves of periodic value noise around a ring of `count` bars, -1...1.
    /// `cells` is how many noise features fit around the ring; `rate` is features per second.
    static func ring(_ index: Int, count: Int, time: Double, cells: Int, rate: Double, seed: Int) -> Double {
        let x = Double(index) / Double(count) * Double(cells)
        let low = periodic(x, time * rate, period: cells, seed: seed)
        let high = periodic(x * 2, time * rate * 1.9, period: cells * 2, seed: seed + 1)
        return (low * 0.68 + high * 0.32) / 1.0
    }
}

/// The simulated voice split into a pseudo-spectrum: the sustained energy (with the 70/180 ms
/// attack/release envelope), syllable onsets (bursts), and a fast sibilance jitter.
struct VoiceBands: Equatable {
    var sustain: Double = 0
    var onset: Double = 0
    var sibilance: Double = 0
}

struct VoiceAnalyzer: Equatable {
    private(set) var bands = VoiceBands()
    /// How many onsets have fired; each one bursts a different region of the ring.
    private(set) var onsets = 0
    private var envelope = AudioEnvelope()
    private var previous = 0.0
    private var armed = true

    /// A rise faster than this (level per second) is a syllable onset; it re-arms below `rearm`.
    static let onsetRise: Double = 3.5
    static let rearm: Double = 0.5
    /// Onset band decay time constant, seconds.
    static let onsetDecay: Double = 0.12

    /// Feeds one frame of raw level; returns the strength (0...1) of a new onset, or nil.
    mutating func update(level raw: Double, elapsed: Double, time: Double) -> Double? {
        let level = min(max(raw.isFinite ? raw : 0, 0), 1)
        let dt = max(elapsed.isFinite ? elapsed : 0, 0)
        let sustain = envelope.update(target: level, elapsed: dt)
        let rise = dt > 0 ? (level - previous) / dt : 0
        previous = level
        var fired: Double?
        if armed && rise > Self.onsetRise {
            armed = false
            onsets += 1
            fired = min(rise / 12, 1)
        } else if rise < Self.rearm {
            armed = true
        }
        let decayed = bands.onset * (dt > 0 ? exp(-dt / Self.onsetDecay) : 1)
        let jitter = 0.5 + 0.5 * sin(time * 47 + 2 * sin(time * 13))
        bands = VoiceBands(sustain: sustain, onset: max(decayed, fired ?? 0), sibilance: sustain * jitter)
        return fired
    }

    mutating func reset() { self = VoiceAnalyzer() }
}

/// One syllable onset as a wavefront around the ring. Speaking: the front leaves the centre and
/// flows outwards in both directions. Listening: it starts wide and gathers in onto the centre.
struct DialBurst: Equatable {
    var start: Double
    var center: Int
    var strength: Double
    /// +1 flows outwards (speaking), -1 gathers inwards (listening).
    var direction: Double

    /// Bars per second the front travels, how wide it is, how long it lives.
    static let speed: Double = 48
    static let width: Double = 3.2
    static let decay: Double = 3.6
    static let gatherFrom: Double = 26
    static let lifetime: Double = 1.2

    /// This burst's energy at a bar, 0...strength.
    func energy(at index: Int, count: Int, time: Double) -> Double {
        let age = time - start
        guard age >= 0, age < Self.lifetime, count > 0 else { return 0 }
        let raw = abs(index - center) % count
        let distance = Double(min(raw, count - raw))
        let front = direction >= 0 ? age * Self.speed : max(Self.gatherFrom - age * Self.speed, 0)
        let offset = distance - front
        return strength * exp(-age * Self.decay) * exp(-(offset * offset) / (2 * Self.width * Self.width))
    }
}
