import Foundation

/// The CARVIS cues as synthesized tones: no recorded or licensed assets. Each cue is a few soft
/// bell-like notes (a sine with quiet upper partials, each partial decaying faster than the one
/// below, as struck metal does). Energy sits between 600 Hz and 2.6 kHz, where a voice and a cue
/// carry over compressors and impact guns without the shrillness above 3 kHz.
/// Activation and end are mirror images (E5 → B5 rising, B5 → E5 falling home), so the start and
/// the close of a call sound like one phrase; connection lost falls a tritone, which never resolves.
/// Pure Foundation so the exact numbers are tested with `swiftc` (ios/Tests/DesignLabTests.swift).
struct CueTone: Equatable {
    /// Seconds from the start of the cue.
    var start: Double
    var frequency: Double
    /// Seconds until the note has decayed to about -40 dB.
    var duration: Double
    /// Relative loudness inside the cue, before the cue is normalised to its peak.
    var gain: Double = 1
    /// Raised-cosine attack, seconds. Short enough to be crisp, long enough not to click.
    var attack: Double = 0.004
    /// Partials as (frequency ratio, relative gain).
    var partials: [Partial] = CueTone.bell

    struct Partial: Equatable {
        var ratio: Double
        var gain: Double
    }

    /// Warm bell: fundamental, a soft octave, a quieter twelfth and a faint inharmonic shimmer.
    static let bell = [Partial(ratio: 1, gain: 1), Partial(ratio: 2, gain: 0.22),
                       Partial(ratio: 3, gain: 0.07), Partial(ratio: 4.2, gain: 0.03)]
    /// Airy: a stronger octave, for the soft "connected" confirmation.
    static let airy = [Partial(ratio: 1, gain: 1), Partial(ratio: 2, gain: 0.34), Partial(ratio: 4, gain: 0.05)]
    /// Reedy: odd partials only, so the failure cue has its own colour.
    static let reedy = [Partial(ratio: 1, gain: 1), Partial(ratio: 3, gain: 0.13), Partial(ratio: 5, gain: 0.04)]
    /// Wood: a short inharmonic knock for clicks and ticks.
    static let wood = [Partial(ratio: 1, gain: 1), Partial(ratio: 2.76, gain: 0.3), Partial(ratio: 5.4, gain: 0.1)]
}

struct CueSpec: Equatable {
    var tones: [CueTone]
    /// Peak sample amplitude after normalisation, 0...1. All cues stay well below full scale.
    var peak: Double

    /// Total length in seconds: until the last note has decayed.
    var length: Double { tones.map { $0.start + $0.duration }.max() ?? 0 }
}

enum CueSynthesis {
    static let sampleRate: Double = 48_000

    /// Note frequencies, equal temperament, A4 = 440 Hz.
    enum Note {
        static let d5 = 587.33
        static let e5 = 659.26
        static let eFlat5 = 622.25
        static let g5 = 783.99
        static let a5 = 880.0
        static let b5 = 987.77
        static let c7 = 2093.0
        static let g7 = 3135.96
    }

    static func spec(for cue: CarvisCue) -> CueSpec {
        switch cue {
        case .activation:
            // Rising perfect fifth, about 180 ms in total.
            return CueSpec(tones: [CueTone(start: 0, frequency: Note.e5, duration: 0.1, gain: 0.85),
                                   CueTone(start: 0.07, frequency: Note.b5, duration: 0.11)],
                           peak: 0.5)
        case .connected:
            // One soft, airy note: optional confirmation that the line is open.
            return CueSpec(tones: [CueTone(start: 0, frequency: Note.g5, duration: 0.16, attack: 0.008,
                                           partials: CueTone.airy)],
                           peak: 0.26)
        case .saved:
            // A quiet wooden click.
            return CueSpec(tones: [CueTone(start: 0, frequency: Note.g7, duration: 0.03, attack: 0.001,
                                           partials: CueTone.wood),
                                   CueTone(start: 0.004, frequency: Note.g7 / 2, duration: 0.035, gain: 0.5,
                                           attack: 0.001, partials: CueTone.wood)],
                           peak: 0.22)
        case .step:
            // The quietest sound: a tick as an evidence step locks. Three in a turn at most.
            return CueSpec(tones: [CueTone(start: 0, frequency: Note.c7, duration: 0.028, attack: 0.001,
                                           partials: CueTone.wood)],
                           peak: 0.12)
        case .connectionLost:
            // Falling tritone with a reedy colour: unmistakably not the end cue.
            return CueSpec(tones: [CueTone(start: 0, frequency: Note.a5, duration: 0.12, partials: CueTone.reedy),
                                   CueTone(start: 0.11, frequency: Note.eFlat5, duration: 0.2, gain: 0.9,
                                           partials: CueTone.reedy)],
                           peak: 0.45)
        case .end:
            // The activation cue mirrored: B5 falls home to E5, with a longer tail.
            return CueSpec(tones: [CueTone(start: 0, frequency: Note.b5, duration: 0.1, gain: 0.8),
                                   CueTone(start: 0.08, frequency: Note.e5, duration: 0.26)],
                           peak: 0.4)
        }
    }

    /// Renders a cue to mono samples, normalised to its peak, starting and ending on silence.
    static func render(_ spec: CueSpec, sampleRate: Double = sampleRate) -> [Float] {
        let count = Int((spec.length * sampleRate).rounded(.up)) + 1
        guard count > 1 else { return [] }
        var samples = [Double](repeating: 0, count: count)
        for tone in spec.tones {
            let first = Int(tone.start * sampleRate)
            let length = Int(tone.duration * sampleRate)
            guard length > 1 else { continue }
            // -40 dB at the end of the note: exp(-4.6).
            let decay = 4.6 / tone.duration
            let fade = min(0.008, tone.duration / 4)
            for n in 0..<length where first + n < count {
                let t = Double(n) / sampleRate
                let attack = t < tone.attack ? 0.5 - 0.5 * cos(.pi * t / tone.attack) : 1
                let tail = tone.duration - t
                let release = tail < fade ? 0.5 - 0.5 * cos(.pi * tail / fade) : 1
                var value = 0.0
                for partial in tone.partials {
                    // Higher partials die away faster, as struck metal does.
                    let envelope = exp(-decay * t * partial.ratio.squareRoot())
                    value += partial.gain * envelope * sin(2 * .pi * tone.frequency * partial.ratio * t)
                }
                samples[first + n] += tone.gain * attack * release * value
            }
        }
        let loudest = samples.map(abs).max() ?? 0
        let scale = loudest > 0 ? spec.peak / loudest : 0
        return samples.map { Float($0 * scale) }
    }
}
