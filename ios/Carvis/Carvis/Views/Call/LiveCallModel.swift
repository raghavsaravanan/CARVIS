import Foundation

/// What the live call screen shows, independent of where it comes from. The Design Lab fills it
/// from a script; the real call will fill it from the conversation coordinator.
/// Pure Foundation so it is tested with `swiftc` (ios/Tests/DesignLabTests.swift).
struct LiveCallContent: Equatable {
    var vehicle: String
    var vehicleDetail: String
    var job: String
    var route: String
    var turns: [LiveCallTurn]
}

/// One question and its answer. The same turn is drawn as spoken words, then a query card with
/// its evidence steps, then the answer sheet, then a history row: one object that changes shape.
struct LiveCallTurn: Equatable, Identifiable {
    var id: Int
    /// The technician's words, as heard.
    var question: [String]
    /// The question condensed to its subject ("Front wheel nut torque").
    var topic: String
    var steps: [EvidenceStep]
    /// The verified value, revealed character by character as it is spoken ("100 N·m").
    var value: String
    /// The condition that goes with the value ("Star pattern · Two passes").
    var condition: String
    var source: String
    var sourceDetail: String
    /// What CARVIS said, as a call's transcript carries it (digits, not words): what the stage shows. The fields
    /// `topic`, `steps`, `condition`, `source` and `sourceDetail` are illustrative only. A real voice turn carries no
    /// evidence, so the stage no longer draws them (fix pass A, C10); the script keeps them for its timing.
    var transcript: String = ""
}

struct EvidenceStep: Equatable {
    enum Kind: Equatable { case vehicle, manual, value }
    var kind: Kind
    /// While the step is being checked ("Checking vehicle").
    var active: String
    /// Once it resolved ("Vehicle confirmed").
    var done: String
    var detail: String
}

enum StepStatus: Equatable { case hidden, active, done }

/// The state of the call at one instant. Only these values change over time; everything
/// textual lives in `LiveCallContent`.
struct LiveCallSnapshot: Equatable {
    var stage: CallStage = .connecting
    /// The turn currently in the foreground (nil before the first question).
    var turn: Int?
    /// Words of the current question heard so far.
    var heardWords: Int = 0
    var steps: [StepStatus] = []
    /// Characters of the value revealed so far, and whether the condition and source are shown.
    var valueCharacters: Int = 0
    var conditionShown = false
    var sourceShown = false
    /// Turns whose answers are complete; they live on as history rows.
    var answered: Int = 0
    /// Which voice is producing sound, for the dial's envelope.
    var voice: Voice = .none

    enum Voice: Equatable { case none, technician, carvis }

    var resolvedSteps: Int { steps.filter { $0 == .done }.count }

    /// The dial's checking segments for this instant, when checking.
    var thinking: DialThinking? {
        guard stage == .checking || stage == .speaking, !steps.isEmpty else { return nil }
        return DialThinking(steps: steps.count, resolved: resolvedSteps)
    }

    /// How a turn is drawn right now.
    func form(of turn: Int) -> TurnForm {
        if turn == self.turn {
            switch stage {
            // The whole question is laid out from the start, so words appear without reflow.
            case .listening: return .words
            case .checking: return .query
            case .speaking: return .answer
            case .connecting: return .hidden
            case .ending, .ended: break
            }
        }
        guard turn < answered else { return .hidden }
        return stage == .ended ? .summaryRow : .historyRow
    }
}

enum TurnForm: Equatable { case hidden, words, query, answer, historyRow, summaryRow }
