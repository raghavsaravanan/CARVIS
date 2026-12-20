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

// MARK: One object per turn

/// The one object a turn is, whatever its form (fix pass A, C3 and C7). The words, the thinking card, the checking
/// card, the answer and the refusal all draw *inside* it, so as the form changes the same paper grows, shrinks and
/// rounds on a spring while the old content leaves and the new one arrives: the question morphs into the card, the
/// card into the answer, instead of one being swapped for another. Bare (no paper) for the words as heard.
struct TurnMorph<Content: View>: View {
    var paper: Bool
    var fill: Color = CarvisColor.background
    var padding: CGFloat = 20
    @ViewBuilder var content: () -> Content

    var body: some View {
        ZStack(alignment: .topLeading) {
            content()
        }
        .padding(paper ? padding : 4)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background {
            RoundedRectangle(cornerRadius: paper ? 24 : 34, style: .continuous)
                .fill(fill.opacity(paper ? 1 : 0))
                .shadow(color: .black.opacity(paper ? 0.12 : 0), radius: 18, y: 8)
        }
    }
}

extension AnyTransition {
    /// Content changing inside a `TurnMorph`: the old leaves quickly and blurred, the new sharpens in a beat later.
    static func turnContent(reduceMotion: Bool) -> AnyTransition {
        reduceMotion ? .opacity : .carvisHandoff(.carvisText)
    }
}

// MARK: Thinking (voice)

/// A spoken question, final, with CARVIS not yet speaking: the question condenses onto the card and a quiet line
/// breathes under it. No steps and no sources: a voice turn reports no evidence to the app, so none is shown.
struct ThinkingCard: View {
    let question: String
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(verbatim: question)
                .font(CarvisFont.heading(22, relativeTo: .title2))
                .lineLimit(4)
                .fixedSize(horizontal: false, vertical: true)
            ThinkingLine()
        }
        .foregroundStyle(CarvisColor.text)
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(question). CARVIS is answering.")
    }
}

/// Three soft bars that rise and fall in turn: CARVIS is working on it. Still with Reduce Motion.
struct ThinkingLine: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        TimelineView(.animation(paused: reduceMotion)) { timeline in
            let t = timeline.date.timeIntervalSinceReferenceDate
            HStack(spacing: 5) {
                ForEach(0..<3, id: \.self) { index in
                    let phase = reduceMotion ? 0.5 : 0.5 + 0.5 * sin(t * 5.2 - Double(index) * 0.9)
                    Capsule()
                        .fill(CarvisColor.petrol.opacity(0.35 + 0.55 * phase))
                        .frame(width: 5, height: 8 + 10 * phase)
                }
            }
            .frame(height: 18, alignment: .center)
        }
        .accessibilityHidden(true)
    }
}

// MARK: Query card

/// The question condensed onto a card while CARVIS checks it (typed questions: the server's real lookup). The steps
/// arrive in order and each locks in step with a segment of the Dial: the vehicle (true as soon as a question is
/// sent, which needs the confirmed vehicle), then the records, which lock only when the reply arrives.
struct StageQueryCard: View {
    let turn: StageTurn
    let vehicle: String?
    /// The vehicle step has locked (a beat after sending, with the Dial's first segment).
    var vehicleDone = true
    /// The record step has resolved (the reply is in).
    let recordsDone: Bool
    var fill: Color = CarvisColor.background
    var chrome = true
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(verbatim: turn.question)
                .font(CarvisFont.heading(22, relativeTo: .title2))
                .lineLimit(3)
                .fixedSize(horizontal: false, vertical: true)
            VStack(alignment: .leading, spacing: 11) {
                StageStepRow(kind: .vehicle, done: vehicleDone,
                             title: vehicleDone ? "Vehicle confirmed" : "Checking the vehicle", detail: nil)
                    .transition(.carvisText(reduceMotion: reduceMotion))
                if vehicleDone {
                    StageStepRow(kind: .records, done: recordsDone,
                                 title: recordsDone ? "Records checked" : "Checking records", detail: nil)
                        .transition(.carvisText(reduceMotion: reduceMotion))
                }
            }
        }
        .foregroundStyle(CarvisColor.text)
        .padding(chrome ? 18 : 0)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(chrome ? fill : .clear, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        .animation(.carvisStep, value: vehicleDone)
        .animation(.carvisStep, value: recordsDone)
        .accessibilityElement(children: .combine)
    }
}

struct StageStepRow: View {
    enum Kind { case vehicle, records }
    let kind: Kind
    let done: Bool
    let title: String
    let detail: String?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        HStack(spacing: 11) {
            StageStepGlyph(symbol: kind == .vehicle ? "car.side.fill" : "book.closed.fill", done: done)
            Text(title)
                .font(CarvisFont.ui(15, weight: done ? .semibold : .medium, relativeTo: .subheadline))
                .foregroundStyle(done ? CarvisColor.text : CarvisColor.muted)
                .carvisShimmer(!done && !reduceMotion)
                .id(title)
                .transition(.carvisText(reduceMotion: reduceMotion))
            Spacer(minLength: 6)
        }
        .frame(minHeight: 26)
        .animation(.carvisStep, value: title)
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
    /// Draws its own paper and padding; false when a morphing container around it already does (`TurnMorph`).
    var chrome = true
    @State private var characters = 0
    /// How much of the card has arrived: 0 the question and the value, 1 the conditions, 2 CARVIS's words,
    /// 3 the sources, 4 the simulated tag. The card grows with each one on a spring; it never reserves space.
    @State private var arrived = 0
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(verbatim: turn.question.isEmpty ? "CARVIS" : turn.question)
                .font(CarvisFont.ui(15, weight: .semibold, relativeTo: .subheadline))
                .foregroundStyle(CarvisColor.muted)
                .lineLimit(typeSize.isAccessibilitySize ? 4 : 2)
                .fixedSize(horizontal: false, vertical: true)
            if let value = turn.value {
                // The number in large monospace, character by character; the unit settles in beside it.
                ValueText(value: value, characters: characters)
                    .padding(.top, 8)
            }
            if turn.value != nil {
                // Value first, then the condition it holds under; CARVIS's full words stay one tap away, verbatim.
                if arrived >= 1 { conditionsLine.transition(.carvisText(reduceMotion: reduceMotion)) }
                if arrived >= 2, let reply = turn.reply {
                    SaidLine(reply: reply)
                        .padding(.top, 12)
                        .transition(.carvisText(reduceMotion: reduceMotion))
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
                if arrived >= 1 { conditionsLine.transition(.carvisText(reduceMotion: reduceMotion)) }
            }
            // Sources only when the answer really has them (typed and recorded answers; a voice turn has none).
            if arrived >= 3, !turn.evidence.isEmpty {
                VStack(spacing: 0) {
                    Rectangle().fill(CarvisColor.line.opacity(0.8)).frame(height: 0.5).padding(.top, 16)
                    ForEach(Array(turn.evidence.enumerated()), id: \.element.id) { index, evidence in
                        NavigationLink(value: SourceRoute(evidence: evidence, simulated: turn.simulated)) {
                            EvidenceRow(evidence: evidence, simulated: turn.simulated, divider: index < turn.evidence.count - 1)
                        }
                        .buttonStyle(.carvisRow)
                        .carvisArrival(index + 1)
                    }
                }
                .transition(.carvisText(reduceMotion: reduceMotion))
            }
            if arrived >= 4, turn.simulated && showSimulatedTag {
                SimulatedTag()
                    .padding(.top, 12)
                    .transition(.opacity)
            }
        }
        .foregroundStyle(CarvisColor.text)
        .padding(chrome ? 20 : 0)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(chrome ? fill : .clear, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
        .onAppear(perform: play)
    }

    private func play() {
        let count = turn.value?.number.count ?? 0
        guard reveal, !reduceMotion else { characters = count; arrived = 4; return }
        characters = 0
        arrived = 0
        Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(160))
            for index in 0..<count {
                characters = index + 1
                try? await Task.sleep(for: .seconds(Choreography.characterStagger * 1.6))
            }
            // Then each part shifts the card as it lands.
            for step in 1...4 {
                try? await Task.sleep(for: .seconds(step == 1 ? 0.12 : 0.22))
                withAnimation(.carvisCard) { arrived = step }
            }
        }
    }
}

/// One way to set a value everywhere (C2): tabular Plex Mono numerals, the unit at half size in Inter Medium,
/// baseline-aligned 4 points after the number. The number reveals character by character.
struct ValueText: View {
    let value: AnswerValue
    var characters: Int
    var size: CGFloat = 56
    var ink: Color = CarvisColor.text
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: value.unit == "%" ? 1 : 4) {
            RevealText(tokens: value.number.map(String.init), revealed: characters, separator: "")
                .font(CarvisFont.value(size, relativeTo: .largeTitle))
                .monospacedDigit()
                .foregroundStyle(ink)
            Text(value.unit)
                .font(CarvisFont.ui(size * 0.5, weight: .medium, relativeTo: .title))
                .foregroundStyle(ink.opacity(0.62))
                .opacity(characters >= value.number.count ? 1 : 0)
                .offset(y: characters >= value.number.count || reduceMotion ? 0 : 6)
                .animation(.carvisWord, value: characters)
        }
        .lineLimit(1)
        .minimumScaleFactor(0.5)
        // Already display-sized: past xxxLarge it would only push the card past the screen.
        .dynamicTypeSize(...DynamicTypeSize.xxxLarge)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(value.original)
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
            .frame(maxWidth: .infinity, alignment: .leading)
            // An inline disclosure row with a hairline, not a box inside the card (Y2).
            .overlay(alignment: .top) {
                Rectangle().fill(CarvisColor.line.opacity(0.7)).frame(height: 0.5)
            }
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
    var chrome = true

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
                        // The question as asked, in quotes: context, not a link (C8).
                        Text(verbatim: "\u{201C}\(turn.question)\u{201D}")
                            .font(CarvisFont.ui(13, relativeTo: .footnote))
                            .italic()
                            .foregroundStyle(CarvisColor.muted)
                            .lineLimit(2)
                            .accessibilityLabel("You asked: \(turn.question)")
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
        .padding(chrome ? 20 : 0)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(chrome ? fill : .clear, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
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
    var chrome = true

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
        .padding(chrome ? 20 : 0)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(chrome ? fill : .clear, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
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
