import Foundation

/// The dictation Dial follows the real microphone (critique J8, Figma 52:1014 "audio-driven ray envelope"): the input
/// tap measures each buffer's loudness on the audio thread, and the Dial reads a smoothed envelope at draw time with a
/// 70 ms attack and a 180 ms release. Nothing here recognises speech, so the rays never imply recognition; they move
/// because sound reached the microphone. No sample is kept: each buffer is reduced to one number and dropped.
nonisolated enum MicLevel {
    /// Quiet room floor and a loud voice close to the phone, in dBFS.
    static let floor: Double = -55
    static let ceiling: Double = -10

    /// The root mean square of one buffer of samples.
    static func rms(_ samples: UnsafeBufferPointer<Float>) -> Double {
        guard !samples.isEmpty else { return 0 }
        var sum: Double = 0
        for sample in samples { sum += Double(sample) * Double(sample) }
        return (sum / Double(samples.count)).squareRoot()
    }

    /// Loudness 0...1 from an RMS amplitude: decibels mapped between the floor and the ceiling, so speech fills the
    /// range and silence reads as zero.
    static func level(rms: Double) -> Double {
        guard rms > 0 else { return 0 }
        let decibels = 20 * log10(rms)
        return min(1, max(0, (decibels - floor) / (ceiling - floor)))
    }
}

/// A one-pole envelope follower: rises toward a louder input with the attack time constant, falls toward a quieter one
/// with the release time constant.
nonisolated struct MicEnvelope: Equatable {
    static let attack: Double = 0.070
    static let release: Double = 0.180

    private(set) var value: Double = 0

    /// Moves the envelope `dt` seconds toward `target` and returns it.
    @discardableResult
    mutating func follow(_ target: Double, dt: Double) -> Double {
        guard dt > 0 else { return value }
        let tau = target > value ? Self.attack : Self.release
        value += (target - value) * (1 - exp(-dt / tau))
        return value
    }
}

/// Carries the latest level from the audio thread to the Dial's frames. Written by the input tap, read by the Dial's
/// `levelSource` at each frame; the envelope advances by the real time between frames.
nonisolated final class MicLevelMeter: @unchecked Sendable {
    private let lock = NSLock()
    private var latest: Double = 0
    private var latestAt: Date = .distantPast
    private var envelope = MicEnvelope()
    private var lastFrame: Date?

    /// From the audio thread: one buffer's loudness.
    func push(level: Double, at date: Date = Date()) {
        lock.withLock {
            latest = level
            latestAt = date
        }
    }

    /// From a frame: the smoothed level. An input older than a quarter second counts as silence (the tap stopped).
    func level(at date: Date) -> Double {
        lock.withLock {
            let target = date.timeIntervalSince(latestAt) > 0.25 ? 0 : latest
            let dt = lastFrame.map { min(0.1, max(0, date.timeIntervalSince($0))) } ?? 0
            lastFrame = date
            return envelope.follow(target, dt: dt)
        }
    }

    func reset() {
        lock.withLock {
            latest = 0
            latestAt = .distantPast
            envelope = MicEnvelope()
            lastFrame = nil
        }
    }
}
