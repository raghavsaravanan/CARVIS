#if DEBUG
import Foundation

/// The Design Lab's scripted call: a deterministic timeline of beats plus simulated voice
/// envelopes for the technician and for CARVIS. Nothing here touches the network or a real
/// microphone. Debug builds only. Pure Foundation so it is tested with `swiftc -D DEBUG`.
struct LabTimeline {
    enum Change: Equatable {
        case stage(CallStage)
        case turn(Int)
        case heard(Int)
        case steps([StepStatus])
        case step(Int, StepStatus)
        case valueCharacters(Int)
        case condition
        case source
        case answered(Int)
        case voice(LiveCallSnapshot.Voice)
    }

    struct Beat: Equatable {
        var time: Double
        var change: Change
    }

    struct Mark: Equatable {
        var label: String
        var time: Double
    }

    let beats: [Beat]
    let utterances: [Utterance]
    let marks: [Mark]
    /// When the script has nothing more to do (the ended screen holds).
    let duration: Double

    /// The call at `time` seconds after the lab started: every beat up to then, applied in order.
    func snapshot(at time: Double) -> LiveCallSnapshot {
        var snapshot = LiveCallSnapshot()
        for beat in beats where beat.time <= time {
            switch beat.change {
            case .stage(let stage): snapshot.stage = stage
            case .turn(let turn):
                snapshot.turn = turn
                snapshot.heardWords = 0
                snapshot.steps = []
                snapshot.valueCharacters = 0
                snapshot.conditionShown = false
                snapshot.sourceShown = false
            case .heard(let count): snapshot.heardWords = count
            case .steps(let steps): snapshot.steps = steps
            case .step(let index, let status):
                if index < snapshot.steps.count { snapshot.steps[index] = status }
            case .valueCharacters(let count): snapshot.valueCharacters = count
            case .condition: snapshot.conditionShown = true
            case .source: snapshot.sourceShown = true
            case .answered(let count): snapshot.answered = count
            case .voice(let voice): snapshot.voice = voice
            }
        }
        return snapshot
    }

    /// The raw (unsmoothed) level of whichever voice is sounding, 0...1.
    func level(at time: Double) -> Double {
        for utterance in utterances where time >= utterance.start && time < utterance.end {
            return utterance.level(at: time)
        }
        return 0
    }

    /// Steps that lock between two instants: the lab plays one quiet tick per lock.
    func locks(after old: Double, through new: Double) -> Int {
        beats.filter { $0.time > old && $0.time <= new && $0.change.isLock }.count
    }
}

private extension LabTimeline.Change {
    var isLock: Bool {
        if case .step(_, .done) = self { return true }
        return false
    }
}

/// One stretch of speech. Each word is a run of syllable-shaped bumps, so the envelope moves at a
/// speaking rate (about 4 to 6 syllables a second) with real gaps between words and sentences.
struct Utterance: Equatable {
    struct Word: Equatable {
        var text: String
        var start: Double
        var end: Double
        var syllables: Int
    }

    var voice: LiveCallSnapshot.Voice
    var words: [Word]
    var start: Double { words.first?.start ?? 0 }
    var end: Double { words.last?.end ?? 0 }

    /// Lays words out from `start`: duration from length, longer pauses after punctuation.
    static func spoken(_ sentence: String, by voice: LiveCallSnapshot.Voice, from start: Double) -> Utterance {
        var time = start
        var words: [Word] = []
        // The technician talks a little faster and less evenly than CARVIS.
        let perSyllable = voice == .technician ? 0.15 : 0.17
        for raw in sentence.split(separator: " ") {
            let text = String(raw)
            let syllables = Self.syllables(in: text)
            let duration = 0.07 + perSyllable * Double(syllables)
            words.append(Word(text: text, start: time, end: time + duration, syllables: syllables))
            time += duration
            if text.hasSuffix(".") || text.hasSuffix("?") {
                time += 0.3
            } else if text.hasSuffix(",") {
                time += 0.16
            } else {
                time += 0.05
            }
        }
        return Utterance(voice: voice, words: words)
    }

    /// Vowel groups, at least one: close enough to pace a simulated voice.
    static func syllables(in word: String) -> Int {
        var count = 0
        var previousVowel = false
        for character in word.lowercased() {
            let vowel = "aeiouy".contains(character)
            if vowel && !previousVowel { count += 1 }
            previousVowel = vowel
        }
        if word.lowercased().hasSuffix("e") && count > 1 && !word.lowercased().hasSuffix("le") { count -= 1 }
        return max(count, 1)
    }

    func level(at time: Double) -> Double {
        guard let index = words.firstIndex(where: { time >= $0.start && time < $0.end }) else { return 0 }
        let word = words[index]
        let span = (word.end - word.start) / Double(word.syllables)
        let position = (time - word.start) / span
        let syllable = min(Int(position), word.syllables - 1)
        let within = position - Double(syllable)
        let shape = pow(sin(.pi * min(max(within, 0), 1)), 1.4)
        let seed = Double(index * 7 + syllable * 3 + 1)
        let random = (sin(seed * 12.9898) * 43_758.5453).truncatingRemainder(dividingBy: 1)
        let jitter = abs(random)
        let (floor, range, tremor) = voice == .technician ? (0.55, 0.45, 0.07) : (0.62, 0.23, 0.03)
        let amplitude = floor + range * jitter
        let flutter = 1 + tremor * sin(2 * .pi * 31 * time)
        return min(max(shape * amplitude * flutter, 0), 1)
    }
}

enum DesignLabScript {
    /// Synthetic vehicle, job and answers. Shown with "Simulated data · Not for repair".
    /// Illustrative only: the evidence steps, conditions and sources below pace the script (its checking beats), but a
    /// real voice turn carries no evidence, so the stage draws what a real call can show: the words, the thinking
    /// card, then CARVIS's transcript with the value found in it (fix pass A, C10).
    static let content = LiveCallContent(
        vehicle: "2021 SimMotors Sim One",
        vehicleDetail: "2021 · 2.0 L · FWD",
        job: "SIM-RO-1005 · Front wheel refit",
        route: "Headset",
        turns: [
            LiveCallTurn(
                id: 0,
                question: words("What's the torque on the front wheel nuts?"),
                topic: "Front wheel nut torque",
                steps: [
                    EvidenceStep(kind: .vehicle, active: "Checking vehicle", done: "Vehicle confirmed", detail: "2021 Sim One"),
                    EvidenceStep(kind: .manual, active: "Finding the section", done: "Manual section", detail: "Wheels · Page 12"),
                    EvidenceStep(kind: .value, active: "Reading the value", done: "Value found", detail: "As written")
                ],
                value: "143 N·m", condition: "Star pattern · Torque wrench",
                source: "SimMotors Sim One service manual", sourceDetail: "Wheels · Page 12",
                transcript: "Simulated data. 143 newton meters. Star pattern, with a torque wrench."),
            LiveCallTurn(
                id: 1,
                question: words("And the caliper bracket bolts?"),
                topic: "Caliper bracket bolts",
                steps: [
                    EvidenceStep(kind: .vehicle, active: "Checking vehicle", done: "Same vehicle", detail: "2021 Sim One"),
                    EvidenceStep(kind: .manual, active: "Finding the section", done: "Manual section", detail: "Brakes · Page 31"),
                    EvidenceStep(kind: .value, active: "Reading the value", done: "Value found", detail: "As written")
                ],
                value: "120 N·m", condition: "New bolts · Threadlocker",
                source: "SimMotors Sim One service manual", sourceDetail: "Front brakes · Page 31",
                transcript: "Simulated data. 120 newton meters. New bolts, with threadlocker."),
            LiveCallTurn(
                id: 2,
                question: words("That's all, thanks."),
                topic: "", steps: [], value: "", condition: "", source: "", sourceDetail: "")
        ])

    private struct Reply {
        var sentence: String
        /// Words spoken while the value appears, and the word that brings the condition in.
        var valueWords: Range<Int>
        var conditionWord: Int
    }

    private static let replies = [
        // Answer first: the value, then the condition. Nothing a technician has to wait through.
        Reply(sentence: "One hundred forty-three newton meters. Star pattern, with a torque wrench.",
              valueWords: 0..<5, conditionWord: 5),
        Reply(sentence: "One hundred twenty newton meters. New bolts, with threadlocker.",
              valueWords: 0..<5, conditionWord: 5)
    ]

    static let timeline: LabTimeline = build()

    /// Time order; beats at the same instant keep the order they were written in.
    private static func ordered(_ beats: [LabTimeline.Beat]) -> [LabTimeline.Beat] {
        beats.enumerated()
            .sorted { $0.element.time == $1.element.time ? $0.offset < $1.offset : $0.element.time < $1.element.time }
            .map(\.element)
    }

    static func words(_ sentence: String) -> [String] {
        sentence.split(separator: " ").map(String.init)
    }

    private static func build() -> LabTimeline {
        var beats: [LabTimeline.Beat] = []
        var utterances: [Utterance] = []
        var marks: [LabTimeline.Mark] = []
        func at(_ time: Double, _ change: LabTimeline.Change) { beats.append(.init(time: time, change: change)) }

        // Connecting: the dial blooms, the activation cue plays, the line opens.
        marks.append(.init(label: "Connecting", time: 0))
        at(0, .stage(.connecting))
        var now = 1.8

        for (index, turn) in content.turns.enumerated() {
            // Listening: the technician's words arrive as they are recognised.
            marks.append(.init(label: index == 0 ? "Listening" : index == 1 ? "Follow-up" : "Closing", time: now))
            at(now, .turn(index))
            at(now, .stage(.listening))
            let question = Utterance.spoken(turn.question.joined(separator: " "), by: .technician, from: now + 0.6)
            utterances.append(question)
            at(question.start, .voice(.technician))
            for (count, word) in question.words.enumerated() {
                // A recogniser shows a word shortly after it starts.
                at(word.start + 0.6 * (word.end - word.start), .heard(count + 1))
            }
            at(question.end, .voice(.none))
            now = question.end + 0.55

            guard index < replies.count else {
                // Closing turn: no question to answer; the call ends.
                marks.append(.init(label: "Ended", time: now))
                at(now, .stage(.ending))
                at(now + 0.32, .stage(.ended))
                return LabTimeline(beats: ordered(beats), utterances: utterances, marks: marks,
                                   duration: now + 0.32)
            }

            // Checking: each evidence step appears, works, and locks.
            if index == 0 { marks.append(.init(label: "Checking", time: now)) }
            at(now, .stage(.checking))
            let vehicleKnown = index > 0
            at(now, .steps(turn.steps.indices.map { $0 == 0 && vehicleKnown ? .done : .hidden }))
            var time = now + 0.3
            let workTimes = [0.75, 0.95, 0.75]
            for step in turn.steps.indices where !(step == 0 && vehicleKnown) {
                at(time, .step(step, .active))
                time += workTimes[step]
                at(time, .step(step, .done))
                time += 0.12
            }
            now = time + 0.45

            // Speaking: the answer sheet rises; the value and condition arrive with the words.
            if index == 0 { marks.append(.init(label: "Speaking", time: now)) }
            at(now, .stage(.speaking))
            let reply = replies[index]
            let speech = Utterance.spoken(reply.sentence, by: .carvis, from: now + 0.35)
            utterances.append(speech)
            at(speech.start, .voice(.carvis))
            let valueStart = speech.words[reply.valueWords.lowerBound].start
            let valueEnd = speech.words[reply.valueWords.upperBound - 1].end
            let characters = turn.value.count
            for character in 0..<characters {
                let fraction = Double(character) / Double(max(characters - 1, 1))
                at(valueStart + fraction * (valueEnd - valueStart) * 0.85, .valueCharacters(character + 1))
            }
            at(valueEnd + 0.1, .source)
            at(speech.words[reply.conditionWord].start, .condition)
            at(speech.end, .voice(.none))
            now = speech.end + 0.6
            at(now, .answered(index + 1))
        }
        return LabTimeline(beats: ordered(beats), utterances: utterances, marks: marks, duration: now)
    }
}
#endif
