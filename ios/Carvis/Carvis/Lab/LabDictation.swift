#if DEBUG
import SwiftUI

/// Debug only: the simulator has no on-device speech recognizer, so `-CARVISLabDictate "<words>"` (a note) and
/// `-CARVISLabDictateSummary "<words>"` (a completion summary) stand in for it. Tapping the dial plays the real
/// dictation faces (starting, listening, finishing) and types the words into the draft one by one, marked dictated.
/// The Dial's level is simulated through the same envelope as the real microphone (`MicLevelMeter`): a burst per
/// syllable while a word is spoken, near silence between words. It touches no audio and sends nothing. Compiled out of
/// Release.
@Observable
@MainActor
final class LabDictation {
    private(set) var face: DictationFace?
    private let words: [String]
    private var running = false
    @ObservationIgnored private let meter = MicLevelMeter()
    /// When the current word started and how many syllables it has (for the simulated level).
    @ObservationIgnored private var wordStart: Date = .distantPast
    @ObservationIgnored private var wordLength: Double = 0
    @ObservationIgnored private var syllables = 1

    init(key: String) {
        let text = UserDefaults.standard.string(forKey: key) ?? ""
        words = text.split(separator: " ").map(String.init)
    }

    var active: Bool { !words.isEmpty }

    /// The simulated microphone, read by the Dial at each frame.
    var level: (Date) -> Double {
        { [weak self] date in
            guard let self else { return 0 }
            return MainActor.assumeIsolated { self.sample(at: date) }
        }
    }

    private func sample(at date: Date) -> Double {
        let t = date.timeIntervalSince(wordStart)
        var raw = 0.04 + 0.03 * sin(date.timeIntervalSinceReferenceDate * 13.7)
        if t >= 0, t < wordLength {
            // One rounded burst per syllable, a little uneven, like speech at arm's length.
            let phase = t / wordLength * Double(syllables)
            let burst = pow(sin(.pi * phase.truncatingRemainder(dividingBy: 1)), 0.7)
            raw = 0.35 + 0.55 * burst * (0.85 + 0.15 * sin(date.timeIntervalSinceReferenceDate * 31))
        }
        meter.push(level: raw, at: date)
        return meter.level(at: date)
    }

    func tap(into draft: Binding<JobDraft>) {
        guard !running else { return }
        running = true
        Task { @MainActor in
            MomentCues.play(.activation)
            face = .starting
            try? await Task.sleep(for: .seconds(0.45))
            face = .listening
            try? await Task.sleep(for: .seconds(0.5))
            var text = ""
            for word in words {
                syllables = max(1, word.filter { "aeiouy".contains($0.lowercased()) }.count)
                wordLength = 0.1 + Double(syllables) * 0.07
                wordStart = Date()
                let pause = 140 + syllables * 70 + (word.hasSuffix(",") ? 160 : 0)
                try? await Task.sleep(for: .milliseconds(Int(wordLength * 1000)))
                text = text.isEmpty ? word : text + " " + word
                draft.wrappedValue = JobDraft(text: text, source: .dictated)
                try? await Task.sleep(for: .milliseconds(max(40, pause - Int(wordLength * 1000))))
            }
            try? await Task.sleep(for: .seconds(0.7))
            face = .finishing
            try? await Task.sleep(for: .seconds(0.5))
            face = nil
            running = false
        }
    }
}
#endif
