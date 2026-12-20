import AVFoundation

/// Synthesized tones, no recordings and no words. The vocabulary follows `CarvisCue` (HCI specification, Figma node
/// 52:1014): rising two notes when a turn opens (activation), a quiet click when the turn is accepted (saved), a
/// resolving cue at the end, a descending cue on a failure (connection lost); the thinking tick is `ThinkingCue`'s
/// tone. Never louder than speech.
nonisolated enum ToneSynth {
    struct Note: Equatable, Sendable {
        let hertz: Double
        let seconds: Double
    }

    static let tick = [Note(hertz: 720, seconds: 0.09)]

    static func notes(for earcon: Earcon) -> [Note] {
        switch earcon {
        case .listening: [Note(hertz: 660, seconds: 0.08), Note(hertz: 880, seconds: 0.1)]
        case .heard: [Note(hertz: 1_200, seconds: 0.03)]
        case .end: [Note(hertz: 784, seconds: 0.09), Note(hertz: 523, seconds: 0.14)]
        case .error: [Note(hertz: 660, seconds: 0.12), Note(hertz: 440, seconds: 0.12)]
        }
    }

    /// Mono samples in -1...1: each note with a sine envelope (no clicks), back to back, then `silence` seconds.
    static func samples(_ notes: [Note], rate: Double, level: Double, silence: Double = 0) -> [Float] {
        var out: [Float] = []
        for note in notes {
            let count = Int(rate * note.seconds)
            for i in 0..<count {
                let envelope = sin(.pi * Double(i) / Double(max(count, 1)))
                out.append(Float(level * envelope * sin(2 * .pi * note.hertz * Double(i) / rate)))
            }
        }
        out.append(contentsOf: repeatElement(0, count: Int(rate * silence)))
        return out
    }
}

/// Plays earcons and the thinking tick on the shared engine's earcon node.
@MainActor
final class AppleEarcons: EarconPlayer {
    private let engine: VoiceAudioEngine
    private var thinkingOn = false

    init(engine: VoiceAudioEngine) { self.engine = engine }

    func play(_ earcon: Earcon) {
        guard engine.isRunning, let buffer = buffer(ToneSynth.notes(for: earcon), level: 0.3) else { return }
        engine.earconNode.play()
        engine.earconNode.scheduleBuffer(buffer, at: nil, options: .interrupts)
    }

    /// The thinking tick loops while a turn waits for its reply; it stops at once when that changes.
    func thinking(_ on: Bool) {
        guard on != thinkingOn else { return }
        thinkingOn = on
        guard on else {
            engine.earconNode.stop()
            return
        }
        guard engine.isRunning, let buffer = buffer(ToneSynth.tick, level: 0.2, silence: 0.81) else { return }
        engine.earconNode.play()
        engine.earconNode.scheduleBuffer(buffer, at: nil, options: [.loops, .interrupts])
    }

    private func buffer(_ notes: [ToneSynth.Note], level: Double, silence: Double = 0) -> AVAudioPCMBuffer? {
        let format = engine.playbackFormat
        let samples = ToneSynth.samples(notes, rate: format.sampleRate, level: level, silence: silence)
        guard let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(samples.count)),
              let channel = buffer.floatChannelData?[0] else { return nil }
        buffer.frameLength = AVAudioFrameCount(samples.count)
        samples.withUnsafeBufferPointer { source in
            channel.update(from: source.baseAddress!, count: samples.count)
        }
        return buffer
    }
}
