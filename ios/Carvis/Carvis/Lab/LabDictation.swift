#if DEBUG
import SwiftUI

/// Debug only: the simulator has no on-device speech recognizer, so `-CARVISLabDictate "<words>"` (a note) and
/// `-CARVISLabDictateSummary "<words>"` (a completion summary) stand in for it. Tapping the dial plays the real
/// dictation faces (starting, listening, finishing) and types the words into the draft one by one, marked dictated,
/// bumping the dial's word pulse as each arrives. It touches no audio and sends nothing. Compiled out of Release.
@Observable
@MainActor
final class LabDictation {
    private(set) var face: DictationFace?
    private let words: [String]
    private var running = false

    init(key: String) {
        let text = UserDefaults.standard.string(forKey: key) ?? ""
        words = text.split(separator: " ").map(String.init)
    }

    var active: Bool { !words.isEmpty }

    func tap(into draft: Binding<JobDraft>, pulse: WordPulse) {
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
                text = text.isEmpty ? word : text + " " + word
                draft.wrappedValue = JobDraft(text: text, source: .dictated)
                pulse.bump()
                let syllables = max(1, word.filter { "aeiouy".contains($0.lowercased()) }.count)
                try? await Task.sleep(for: .milliseconds(140 + syllables * 70 + (word.hasSuffix(",") ? 160 : 0)))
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
