import SwiftUI

// The card objects of a question, shared by the Call stage and the History replay (phase 1's shapes, on real data):
// the words as heard, the query card with its checking steps, the answer sheet, the refusal, the failure and the
// compact row. Each turn keeps one matched-geometry identity through every form, so it changes shape instead of
// being replaced.

// MARK: Words

/// The technician's words as they are heard. Unchanged words keep their place; only a revised tail fades and
/// sharpens in again (`TranscriptRevision.stablePrefix`), so a recogniser's revisions never make the line jump.
struct LiveWords: View {
    let text: String
    var ink: Color = CarvisColor.onVoice
    var size: CGFloat = 27
    /// Reveal from the first word when the view appears (a typed question being "said"); else show what is there.
    var revealOnAppear = true
    @State private var shown: [String] = []
    @State private var revealed = 0

    var body: some View {
        let words = TranscriptRevision.words(text)
        RevealText(tokens: words.isEmpty ? [" "] : words, revealed: revealed)
            .font(CarvisFont.heading(size, relativeTo: .title))
            .lineSpacing(3)
            .foregroundStyle(ink)
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityLabel(text)
            .onAppear {
                shown = words
                guard revealOnAppear else { revealed = words.count; return }
                revealed = 0
                Task { @MainActor in
                    for index in words.indices {
                        try? await Task.sleep(for: .milliseconds(55))
                        revealed = index + 1
                    }
                }
            }
            .onChange(of: words) { old, new in
                let stable = TranscriptRevision.stablePrefix(old, new)
                shown = new
                if stable < revealed {
                    // The revised tail fades back to the stable words, then the new words arrive.
                    revealed = stable
                    Task { @MainActor in
                        try? await Task.sleep(for: .milliseconds(90))
                        revealed = new.count
                    }
                } else {
                    revealed = new.count
                }
            }
    }
}

// MARK: Query card

/// The question condensed onto a card while CARVIS works: the vehicle step (true as soon as a question is sent, which
/// needs the confirmed vehicle) and the records step, which resolves only when the reply arrives.
struct StageQueryCard: View {
    let turn: StageTurn
    let vehicle: String?
    /// The record step has resolved (the reply is in).
    let recordsDone: Bool
    var fill: Color = CarvisColor.background

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(verbatim: turn.question)
                .font(CarvisFont.heading(22, relativeTo: .title2))
                .lineLimit(3)
                .fixedSize(horizontal: false, vertical: true)
            VStack(alignment: .leading, spacing: 11) {
                StageStepRow(kind: .vehicle, done: true, title: "Vehicle confirmed", detail: vehicle)
                    .transition(.carvisText)
                StageStepRow(kind: .records, done: recordsDone, title: recordsDone ? "Records checked" : "Checking records",
                             detail: nil)
                    .transition(.carvisText)
            }
        }
        .foregroundStyle(CarvisColor.text)
        .padding(18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(fill, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        .accessibilityElement(children: .combine)
    }
}

struct StageStepRow: View {
    enum Kind { case vehicle, records }
    let kind: Kind
    let done: Bool
    let title: String
    let detail: String?

    var body: some View {
        HStack(spacing: 11) {
            StageStepGlyph(symbol: kind == .vehicle ? "car.side.fill" : "book.closed.fill", done: done)
            Text(title)
                .font(CarvisFont.ui(15, weight: done ? .semibold : .medium, relativeTo: .subheadline))
                .foregroundStyle(done ? CarvisColor.text : CarvisColor.muted)
                .contentTransition(.opacity)
                .animation(.carvisStep, value: done)
            Spacer(minLength: 6)
            if let detail, done {
                Text(detail)
                    .font(CarvisFont.ui(13, weight: .medium, relativeTo: .footnote))
                    .foregroundStyle(CarvisColor.muted)
                    .lineLimit(1)
                    .transition(.carvisText)
            }
        }
        .frame(minHeight: 26)
    }
}

/// Working: the step's icon inside a turning arc. Resolved: a filled petrol seal with a check that pops in.
struct StageStepGlyph: View {
    let symbol: String
    let done: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        ZStack {
            if done {
                Circle()
                    .fill(CarvisColor.petrol)
                    .transition(.scale(scale: 0.4).combined(with: .opacity))
                Image(systemName: "checkmark")
                    .font(.system(size: 11, weight: .bold))
                    .foregroundStyle(CarvisColor.white)
                    .transition(.scale(scale: 0.2).combined(with: .opacity))
            } else {
                Circle().stroke(CarvisColor.line, lineWidth: 1.5)
                TimelineView(.animation(paused: reduceMotion)) { timeline in
                    let turn = timeline.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: 0.9) / 0.9
                    Circle()
                        .trim(from: 0, to: 0.3)
                        .stroke(CarvisColor.petrol, style: StrokeStyle(lineWidth: 1.8, lineCap: .round))
                        .rotationEffect(.degrees(reduceMotion ? -90 : turn * 360))
                }
                Image(systemName: symbol)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(CarvisColor.petrol)
            }
        }
        .frame(width: 26, height: 26)
        .animation(.carvisStep, value: done)
        .accessibilityHidden(true)
    }
}

// MARK: Answer sheet

/// The answer: the value first (found verbatim in the reply, revealed character by character), then the reply as
/// sent, the conditions, and the sources, each a row that opens the source.
struct StageAnswerCard: View {
    let turn: StageTurn
    var fill: Color = CarvisColor.background
    /// Reveal the value character by character when the card appears (live); History replays it the same way.
    var reveal = true
    var showSimulatedTag = true
    @State private var characters = 0
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // At accessibility sizes the tag takes its own line, so the card never grows past the screen.
            let header = typeSize.isAccessibilitySize
                ? AnyLayout(VStackLayout(alignment: .leading, spacing: 6))
                : AnyLayout(HStackLayout(alignment: .firstTextBaseline, spacing: 8))
            header {
                Text(verbatim: turn.question.isEmpty ? "CARVIS" : turn.question)
                    .font(CarvisFont.ui(15, weight: .semibold, relativeTo: .subheadline))
                    .foregroundStyle(CarvisColor.muted)
                    .lineLimit(typeSize.isAccessibilitySize ? 4 : 2)
                if !typeSize.isAccessibilitySize { Spacer(minLength: 4) }
                if turn.simulated && showSimulatedTag { SimulatedTag(compact: true) }
            }
            if let value = turn.value {
                // The number in large monospace, character by character; the unit settles in beside it.
                HStack(alignment: .firstTextBaseline, spacing: value.unit == "%" ? 2 : 8) {
                    RevealText(tokens: value.number.map(String.init), revealed: characters, separator: "")
                        .font(CarvisFont.value(56, relativeTo: .largeTitle))
                    Text(value.unit)
                        .font(CarvisFont.value(28, relativeTo: .title))
                        .foregroundStyle(CarvisColor.muted)
                        .opacity(characters >= value.number.count ? 1 : 0)
                        .offset(y: characters >= value.number.count || reduceMotion ? 0 : 6)
                        .animation(.carvisWord, value: characters)
                }
                .lineLimit(1)
                .minimumScaleFactor(0.5)
                // Already display-sized: past xxxLarge it would only push the card past the screen.
                .dynamicTypeSize(...DynamicTypeSize.xxxLarge)
                .padding(.top, 8)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(value.original)
            }
            if turn.value != nil {
                // Value first, then the condition it holds under; CARVIS's full words stay one tap away, verbatim.
                conditionsLine
                if let reply = turn.reply {
                    SaidLine(reply: reply)
                        .padding(.top, 12)
                }
            } else {
                if let reply = turn.reply {
                    Text(verbatim: reply)
                        .font(CarvisFont.heading(21, relativeTo: .title3))
                        .foregroundStyle(CarvisColor.text)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                        .padding(.top, 8)
                } else if !turn.textAvailable {
                    Text(HistoryText.textUnavailable)
                        .font(CarvisType.body)
                        .foregroundStyle(CarvisColor.muted)
                        .padding(.top, 8)
                }
                conditionsLine
            }
            if !turn.evidence.isEmpty {
                Rectangle().fill(CarvisColor.line.opacity(0.8)).frame(height: 0.5).padding(.top, 16)
                VStack(spacing: 0) {
                    ForEach(Array(turn.evidence.enumerated()), id: \.element.id) { index, evidence in
                        NavigationLink(value: SourceRoute(evidence: evidence, simulated: turn.simulated)) {
                            EvidenceRow(evidence: evidence, simulated: turn.simulated, divider: index < turn.evidence.count - 1)
                        }
                        .buttonStyle(.carvisRow)
                        .carvisArrival(index + 1)
                    }
                }
            }
        }
        .foregroundStyle(CarvisColor.text)
        .padding(20)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(fill, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
        .onAppear {
            let count = turn.value?.number.count ?? 0
            guard reveal, !reduceMotion else { characters = count; return }
            characters = 0
            Task { @MainActor in
                try? await Task.sleep(for: .milliseconds(160))
                for index in 0..<count {
                    characters = index + 1
                    try? await Task.sleep(for: .seconds(Choreography.characterStagger * 1.6))
                }
            }
        }
    }
}


extension StageAnswerCard {
    @ViewBuilder
    fileprivate var conditionsLine: some View {
        if !turn.conditions.isEmpty {
            Label(turn.conditions.joined(separator: " · "), systemImage: "info.circle")
                .font(CarvisFont.ui(15, weight: .semibold, relativeTo: .subheadline))
                .foregroundStyle(CarvisColor.text)
                .padding(.top, 10)
        }
    }
}

/// "What CARVIS said": the full reply, verbatim, collapsed to one quiet line under the value. Tap to read it all;
/// the words are never shortened or rewritten, only folded.
struct SaidLine: View {
    let reply: String
    @State private var open = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Button {
            withAnimation(reduceMotion ? .carvisFade : .carvisStatus) { open.toggle() }
        } label: {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) {
                    Image(systemName: "quote.opening")
                        .font(.system(size: 11, weight: .semibold))
                    Text("What CARVIS said")
                        .font(CarvisType.label)
                    Spacer(minLength: 4)
                    Image(systemName: "chevron.down")
                        .font(.system(size: 11, weight: .semibold))
                        .rotationEffect(.degrees(open ? 180 : 0))
                }
                .foregroundStyle(CarvisColor.muted)
                Text(verbatim: reply)
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
                    .lineLimit(open ? nil : 1)
                    .fixedSize(horizontal: false, vertical: open)
                    .multilineTextAlignment(.leading)
            }
            .padding(.vertical, 10)
            .padding(.horizontal, 12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(CarvisColor.surface2.opacity(0.55), in: RoundedRectangle(cornerRadius: CarvisRadius.small, style: .continuous))
            .contentShape(Rectangle())
        }
        .buttonStyle(.carvisRow)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("What CARVIS said: \(reply)")
        .accessibilityHint(open ? "Folds the reply" : "Shows the full reply")
    }
}

// MARK: Refusal

/// A refusal, calm and honest: what CARVIS said (verbatim), why in plain words, and, for a clarification, a way to
/// answer. No warning colours: nothing went wrong; CARVIS declined to guess.
struct StageRefusalCard: View {
    let turn: StageTurn
    let reason: RefusalReason
    var fill: Color = CarvisColor.background
    var reply: (() -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .center, spacing: 12) {
                Image(systemName: symbol)
                    .font(.system(size: 17, weight: .medium))
                    .foregroundStyle(CarvisColor.petrol)
                    .frame(width: 40, height: 40)
                    .background(CarvisColor.surface2, in: Circle())
                    .symbolEffect(.bounce, options: .nonRepeating, value: turn.id)
                VStack(alignment: .leading, spacing: 2) {
                    Text(reason.title)
                        .font(CarvisFont.heading(19, relativeTo: .title3))
                        .fixedSize(horizontal: false, vertical: true)
                    if !turn.question.isEmpty {
                        Text(verbatim: turn.question)
                            .font(CarvisFont.ui(13, weight: .medium, relativeTo: .footnote))
                            .foregroundStyle(CarvisColor.muted)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 0)
            }
            if let text = turn.reply {
                Text(verbatim: text)
                    .font(CarvisType.body)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            } else if !turn.textAvailable {
                Text(HistoryText.textUnavailable).font(CarvisType.body).foregroundStyle(CarvisColor.muted)
            }
            Text(reason.explanation)
                .font(CarvisType.detail)
                .foregroundStyle(CarvisColor.muted)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                if turn.simulated { SimulatedTag(compact: true) }
                Spacer(minLength: 0)
                if reason == .clarification, let reply {
                    Button(action: reply) { Label("Answer", systemImage: "arrowshape.turn.up.left") }
                        .buttonStyle(.carvisQuiet)
                        .accessibilityHint("Type the missing detail")
                }
            }
        }
        .foregroundStyle(CarvisColor.text)
        .padding(20)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(fill, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
        .accessibilityElement(children: .contain)
    }

    private var symbol: String {
        switch reason {
        case .clarification: "questionmark.bubble"
        case .conflict: "arrow.left.arrow.right"
        case .unverified: "checkmark.shield"
        case .incomplete: "doc.text.magnifyingglass"
        case .brainUnavailable: "moon.zzz"
        case .unsupported, .other: "hand.raised"
        }
    }
}

// MARK: Failure

/// A question that was not answered: what happened in one line, and the one next step.
struct StageFailureCard: View {
    let turn: StageTurn
    let problem: QuestionProblem
    var fill: Color = CarvisColor.background
    var retry: () -> Void = {}
    var openGarage: () -> Void = {}

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                Image(systemName: problem.message.contains("offline") ? CarvisIcon.offline : CarvisIcon.error)
                    .font(.system(size: 17, weight: .medium))
                    .foregroundStyle(CarvisColor.red)
                    .frame(width: 40, height: 40)
                    .background(CarvisColor.red.opacity(0.1), in: Circle())
                VStack(alignment: .leading, spacing: 2) {
                    Text("Not answered")
                        .font(CarvisFont.heading(19, relativeTo: .title3))
                    Text(verbatim: turn.question)
                        .font(CarvisFont.ui(13, weight: .medium, relativeTo: .footnote))
                        .foregroundStyle(CarvisColor.muted)
                        .lineLimit(1)
                }
            }
            Text(problem.message)
                .font(CarvisType.body)
                .fixedSize(horizontal: false, vertical: true)
            switch problem.next {
            case .retry:
                Button(action: retry) { Label("Try again", systemImage: CarvisIcon.retry) }
                    .buttonStyle(.carvisPrimary)
                    .accessibilityHint("Sends the same question again. It is answered once.")
            case .reconfirmVehicle:
                Button(action: openGarage) { Label("Confirm vehicle", systemImage: CarvisIcon.garage) }
                    .buttonStyle(.carvisPrimary)
            case .newConversation, .signedOut, .none:
                EmptyView()
            }
        }
        .foregroundStyle(CarvisColor.text)
        .padding(20)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(fill, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
    }
}

// MARK: Row

/// A settled turn, compact: the question, and the value in monospace (or the refusal's reason). On the voice surface
/// during a call, on paper elsewhere.
struct StageTurnRow: View {
    let turn: StageTurn
    var onVoice = false

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: icon)
                .font(.system(size: 13, weight: .semibold))
                .opacity(0.75)
                .frame(width: 18)
            Text(verbatim: turn.question.isEmpty ? HistoryText.questionUnavailable : turn.question)
                .font(CarvisFont.ui(14, weight: .medium, relativeTo: .subheadline))
                .lineLimit(1)
            Spacer(minLength: 8)
            trailing
        }
        .foregroundStyle(onVoice ? CarvisColor.onVoice : CarvisColor.text)
        .padding(.horizontal, 16)
        .frame(minHeight: 46)
        .background(onVoice ? Color.white.opacity(0.1) : CarvisColor.surface,
                    in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .accessibilityElement(children: .combine)
    }

    private var icon: String {
        switch turn.status {
        case .answered, .spoken: "checkmark.seal.fill"
        case .refused: "hand.raised.fill"
        case .failed: CarvisIcon.error
        case .hearing, .asked, .checking: "ellipsis"
        }
    }

    @ViewBuilder
    private var trailing: some View {
        if let value = turn.value {
            Text(value.display).font(CarvisFont.value(17, relativeTo: .body))
        } else if case .refused = turn.status {
            Text("No answer").font(CarvisFont.ui(13, weight: .medium, relativeTo: .footnote)).opacity(0.7)
        }
    }
}
