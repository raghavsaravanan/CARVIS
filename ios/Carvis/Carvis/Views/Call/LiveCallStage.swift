import SwiftUI

/// The live call, drawn from a `LiveCallSnapshot` (Figma "02 · Listening", "03 · Checking evidence",
/// "04 · Answer surfaced", "P07connecting", "P07ended"). Each turn is one object that changes shape:
/// the technician's words condense into the query card, the card grows into the answer sheet, the
/// sheet shrinks into a history row, and the rows gather into the summary when the call ends.
/// The dial gives way to the cards as they grow (228 → 185 → 132 points).
/// Presentational only: the Design Lab drives it from a script; the real call will drive it later.
struct LiveCallStage: View {
    /// The shell's floating tab bar: the controls sit above it (0 outside the shell, as in the Design Lab).
    @Environment(\.carvisBarInset) private var barInset
    /// A state shown instead of the script's (muted, or the lab's dial showcase).
    struct Override: Equatable {
        var dial: DialState
        var title: String
        var detail: String?
    }

    let content: LiveCallContent
    let snapshot: LiveCallSnapshot
    var override: Override?
    var muted = false
    var route: String
    var levelSource: ((Date) -> Double)?
    var onMute: () -> Void = {}
    var onAudio: () -> Void = {}
    var onEnd: () -> Void = {}
    var onAgain: () -> Void = {}
    /// The hidden debug control: a long press on the status line.
    var onStatusLongPress: () -> Void = {}
    /// Opens from the launch screen: the dial starts exactly where the launch mark was drawn
    /// (screen centre, rays 213 points across) and glides into place as everything else arrives.
    var continuesFromLaunch = false

    @Namespace private var shapes
    @State private var arrived = false
    @State private var screenCenter: CGPoint?
    @State private var dialCenter: CGPoint?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var stage: CallStage { snapshot.stage }
    private var dialState: DialState { override?.dial ?? stage.dialState }
    private var dark: Bool { Self.usesVoiceSurface(stage: stage, override: override) }

    /// Petrol while a call is live (or the shown state is a voice state); paper otherwise.
    static func usesVoiceSurface(stage: CallStage, override: Override?) -> Bool {
        override.map { $0.dial.usesVoiceSurface } ?? stage.usesVoiceSurface
    }
    private var ink: Color { dark ? CarvisColor.onVoice : CarvisColor.text }
    private var title: String { override?.title ?? stage.title }
    private var detail: String? { override.map { $0.detail } ?? (stage == .ended ? "Microphone off" : nil) }
    private var dialSize: Double {
        override == nil ? stage.dialSize(hasHistory: snapshot.answered > 0) : 228
    }
    private var titleScale: Double { override == nil ? stage.titleScale : 1 }

    var body: some View {
        VStack(spacing: 0) {
            header
                .arrival(arrived, order: 0)
            Spacer(minLength: 10)
            dial
            status
                .padding(.top, stage == .speaking ? 6 : 14)
                .arrival(arrived, order: 1)
            focus
                .padding(.top, 18)
            Spacer(minLength: 10)
            if stage != .ended {
                history
            }
            Group {
                footnote
                controls
            }
            .arrival(arrived, order: 2)
        }
        .padding(.horizontal, CarvisMetrics.inset)
        .padding(.bottom, 8 + barInset)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background((dark ? CarvisColor.petrol : CarvisColor.background).ignoresSafeArea())
        .background {
            GeometryReader { geometry in
                Color.clear.onAppear {
                    let frame = geometry.frame(in: .global)
                    screenCenter = CGPoint(x: frame.midX, y: frame.midY)
                }
            }
            .ignoresSafeArea()
        }
        .opacity(continuesFromLaunch && !reduceMotion && dialCenter == nil ? 0 : 1)
        .animation(.carvisSurface, value: dark)
        .onAppear {
            guard continuesFromLaunch && !reduceMotion else { arrived = true; return }
            Task { @MainActor in
                // One frame to measure where the dial lands, then the glide.
                try? await Task.sleep(for: .milliseconds(60))
                withAnimation(.carvis(Choreography.arrival)) { arrived = true }
            }
        }
    }

    /// Where the dial starts before it has arrived: the launch mark's centre and size.
    private var launchOffset: CGSize {
        guard !arrived, let screenCenter, let dialCenter else { return .zero }
        return CGSize(width: screenCenter.x - dialCenter.x, height: screenCenter.y - dialCenter.y)
    }

    // MARK: Header

    private var header: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(alignment: .firstTextBaseline) {
                HStack(alignment: .firstTextBaseline, spacing: 7) {
                    Text(content.vehicle)
                        .font(CarvisFont.heading(23, relativeTo: .title2))
                    Image(systemName: "chevron.right")
                        .font(.system(size: 13, weight: .semibold))
                        .opacity(0.6)
                }
                Spacer(minLength: 8)
                Label("Confirmed", systemImage: "checkmark.seal.fill")
                    .font(CarvisFont.ui(13, weight: .medium, relativeTo: .footnote))
                    .labelStyle(TightLabel())
            }
            HStack {
                Text(content.job)
                    .font(CarvisFont.ui(13, weight: .medium, relativeTo: .footnote))
                    .opacity(0.85)
                Spacer(minLength: 8)
                routeChip
            }
            Rectangle()
                .fill(ink.opacity(0.18))
                .frame(height: 1)
                .padding(.top, 9)
        }
        .foregroundStyle(ink)
        .padding(.top, 10)
        .accessibilityElement(children: .combine)
    }

    /// Route and microphone state, always visible in a call (HCI spec: "Show route and mute state").
    private var routeChip: some View {
        HStack(spacing: 5) {
            Image(muted ? "IconMic" : "IconAudio")
                .renderingMode(.template)
                .resizable()
                .scaledToFit()
                .frame(width: 13, height: 13)
            Text(muted ? "Mic off" : route)
                .contentTransition(.opacity)
        }
        .font(CarvisFont.ui(13, weight: .medium, relativeTo: .footnote))
        .opacity(stage == .ended ? 0 : 0.85)
        .animation(.carvisStep, value: muted)
        .animation(.carvisStep, value: route)
    }

    // MARK: Dial and status

    private var dial: some View {
        CarvisDial(state: dialState, tint: ink, size: CarvisMetrics.dial, thinking: snapshot.thinking,
                   levelSource: levelSource, opensFrom: continuesFromLaunch ? .ready : .ending)
            .scaleEffect(dialSize / CarvisMetrics.dial * (arrived ? 1 : Choreography.launchMarkScale))
            .frame(width: dialSize, height: dialSize)
            .background {
                GeometryReader { geometry in
                    Color.clear.onAppear {
                        let frame = geometry.frame(in: .global)
                        dialCenter = CGPoint(x: frame.midX, y: frame.midY)
                    }
                }
            }
            .offset(launchOffset)
            .animation(.carvisCard, value: dialSize)
    }

    private var status: some View {
        VStack(spacing: 6) {
            ZStack {
                Text(title)
                    .font(CarvisFont.heading(42, relativeTo: .largeTitle))
                    .lineLimit(1)
                    .minimumScaleFactor(0.7)
                    .id(title)
                    .transition(.carvisHandoff(.carvisText(reduceMotion: reduceMotion)))
            }
            .scaleEffect(titleScale)
            .frame(height: 50 * titleScale)
            if let detail {
                Text(detail)
                    .font(CarvisFont.ui(15, relativeTo: .body))
                    .opacity(0.8)
                    .id(detail)
                    .transition(.carvisText(reduceMotion: reduceMotion))
            }
        }
        .foregroundStyle(ink)
        .frame(maxWidth: .infinity)
        .contentShape(Rectangle())
        .onLongPressGesture(minimumDuration: 0.6, perform: onStatusLongPress)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
        .accessibilityIdentifier("carvisLabStatus")
    }

    // MARK: The current turn

    @ViewBuilder
    private var focus: some View {
        if stage == .ended {
            summary
        } else if override == nil, let index = snapshot.turn, index < content.turns.count {
            let turn = content.turns[index]
            switch snapshot.form(of: index) {
            case .words:
                RevealText(tokens: turn.question, revealed: snapshot.heardWords)
                    .font(CarvisFont.heading(27, relativeTo: .title))
                    .multilineTextAlignment(.leading)
                    .lineSpacing(3)
                    .foregroundStyle(ink)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 4)
                    .matchedGeometryEffect(id: index, in: shapes)
                    .transition(.carvisHandoff())
                    .accessibilityLabel(turn.question.prefix(snapshot.heardWords).joined(separator: " "))
            case .query:
                QueryCard(turn: turn, steps: snapshot.steps)
                    .matchedGeometryEffect(id: index, in: shapes)
                    .transition(.carvisHandoff())
            case .answer:
                AnswerSheet(turn: turn, snapshot: snapshot)
                    .matchedGeometryEffect(id: index, in: shapes)
                    .transition(.carvisHandoff())
            case .hidden, .historyRow, .summaryRow:
                EmptyView()
            }
        }
    }

    // MARK: History and summary

    private var history: some View {
        VStack(spacing: 8) {
            ForEach(content.turns.prefix(snapshot.answered).filter { snapshot.form(of: $0.id) == .historyRow }) { turn in
                AnswerRow(turn: turn, onVoice: true)
                    .matchedGeometryEffect(id: turn.id, in: shapes)
                    .transition(.carvisHandoff())
            }
        }
        .padding(.bottom, snapshot.answered > 0 ? 6 : 0)
    }

    private var summary: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                Text(content.vehicle)
                    .font(CarvisFont.heading(22, relativeTo: .title2))
                Text(snapshot.answered == 1 ? "1 answer saved to History" : "\(snapshot.answered) answers saved to History")
                    .font(CarvisFont.ui(14, relativeTo: .subheadline))
                    .foregroundStyle(CarvisColor.muted)
            }
            VStack(spacing: 8) {
                ForEach(content.turns.prefix(snapshot.answered)) { turn in
                    AnswerRow(turn: turn, onVoice: false)
                        .matchedGeometryEffect(id: turn.id, in: shapes)
                    .transition(.carvisHandoff())
                }
            }
            Button(action: onAgain) {
                Label("Start another call", systemImage: "phone.fill")
                    .font(CarvisFont.button)
                    .frame(maxWidth: .infinity, minHeight: CarvisMetrics.control)
                    .foregroundStyle(CarvisColor.white)
                    .background(CarvisColor.petrol, in: Capsule())
            }
            .buttonStyle(CallPillStyle())
            .padding(.top, 4)
            .accessibilityIdentifier("carvisLabAgain")
        }
        .foregroundStyle(CarvisColor.text)
        .padding(18)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
        .transition(.carvisText(reduceMotion: reduceMotion))
    }

    // MARK: Footer

    private var footnote: some View {
        Text("Simulated data · Not for repair")
            .font(CarvisFont.ui(12, weight: .medium, relativeTo: .caption))
            .foregroundStyle(ink.opacity(0.55))
            .padding(.vertical, 10)
    }

    @ViewBuilder
    private var controls: some View {
        if stage != .ended {
            HStack(spacing: 7) {
                CallPill(title: muted ? "Unmute" : "Mute", asset: "IconMic", kind: muted ? .active : .plain,
                         slashed: muted, action: onMute)
                    .disabled(stage == .connecting || stage == .ending)
                    .accessibilityValue(muted ? "Microphone muted" : "Microphone on")
                CallPill(title: "Audio", asset: "IconAudio", action: onAudio)
                    .accessibilityValue(route)
                CallPill(title: "End call", asset: "IconEndCall", kind: .end, action: onEnd)
                    .disabled(stage == .ending)
            }
            .transition(.move(edge: .bottom).combined(with: .opacity))
        }
    }
}

// MARK: - Cards

/// The question condensed to its subject, with CARVIS's evidence steps appearing and resolving.
private struct QueryCard: View {
    let turn: LiveCallTurn
    let steps: [StepStatus]

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(turn.topic)
                .font(CarvisFont.heading(23, relativeTo: .title2))
                .fixedSize(horizontal: false, vertical: true)
            if steps.contains(where: { $0 != .hidden }) {
                VStack(alignment: .leading, spacing: 11) {
                    ForEach(Array(turn.steps.enumerated()), id: \.offset) { index, step in
                        let status = index < steps.count ? steps[index] : .hidden
                        if status != .hidden {
                            StepRow(step: step, status: status)
                                .transition(.carvisText)
                        }
                    }
                }
            }
        }
        .foregroundStyle(CarvisColor.text)
        .padding(.horizontal, 18)
        .padding(.vertical, 18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.background, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
    }
}

private struct StepRow: View {
    let step: EvidenceStep
    let status: StepStatus

    var body: some View {
        HStack(spacing: 11) {
            StepGlyph(kind: step.kind, done: status == .done)
            ZStack(alignment: .leading) {
                Text(status == .done ? step.done : step.active)
                    .font(CarvisFont.ui(15, weight: status == .done ? .semibold : .medium, relativeTo: .subheadline))
                    .foregroundStyle(status == .done ? CarvisColor.text : CarvisColor.muted)
                    .id(status == .done)
                    .transition(.carvisText)
            }
            Spacer(minLength: 6)
            if status == .done {
                Text(step.detail)
                    .font(CarvisFont.ui(13, weight: .medium, relativeTo: .footnote))
                    .foregroundStyle(CarvisColor.muted)
                    .transition(.carvisText)
            }
        }
        .frame(minHeight: 26)
        .accessibilityElement(children: .combine)
    }
}

/// Working: the step's icon inside a turning arc. Resolved: a filled seal with a check.
private struct StepGlyph: View {
    let kind: EvidenceStep.Kind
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
                Circle()
                    .stroke(CarvisColor.line, lineWidth: 1.5)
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
                    .transition(.opacity)
            }
        }
        .frame(width: 26, height: 26)
        .animation(.carvisStep, value: done)
    }

    private var symbol: String {
        switch kind {
        case .vehicle: "car.side.fill"
        case .manual: "book.closed.fill"
        case .value: "gauge.with.needle.fill"
        }
    }
}

/// The verified answer: subject, value, condition and source, each arriving as it is spoken.
private struct AnswerSheet: View {
    let turn: LiveCallTurn
    let snapshot: LiveCallSnapshot

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(turn.topic)
                .font(CarvisFont.heading(24, relativeTo: .title2))
            RevealText(tokens: turn.value.map(String.init), revealed: snapshot.valueCharacters, separator: "")
                .font(CarvisFont.value(56, relativeTo: .largeTitle))
                .lineLimit(1)
                .minimumScaleFactor(0.6)
                .padding(.top, 10)
                .accessibilityLabel(String(turn.value.prefix(snapshot.valueCharacters)))
            ZStack(alignment: .leading) {
                Text(turn.condition).hidden()
                if snapshot.conditionShown {
                    Text(turn.condition)
                        .transition(.carvisText)
                }
            }
            .font(CarvisFont.ui(15, weight: .medium, relativeTo: .subheadline))
            .foregroundStyle(CarvisColor.muted)
            .padding(.top, 4)
            Rectangle()
                .fill(CarvisColor.line)
                .frame(height: 1)
                .padding(.vertical, 16)
            ZStack(alignment: .leading) {
                sourceRow.hidden()
                if snapshot.sourceShown {
                    sourceRow.transition(.carvisText)
                }
            }
        }
        .foregroundStyle(CarvisColor.text)
        .padding(20)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.background, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
    }

    private var sourceRow: some View {
        HStack(spacing: 12) {
            Image(systemName: "book.closed.fill")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(CarvisColor.petrol)
                .frame(width: 34, height: 34)
                .background(CarvisColor.surface2, in: Circle())
            VStack(alignment: .leading, spacing: 2) {
                Text(turn.source)
                    .font(CarvisFont.ui(15, weight: .semibold, relativeTo: .subheadline))
                Text(turn.sourceDetail)
                    .font(CarvisFont.ui(13, weight: .medium, relativeTo: .footnote))
                    .foregroundStyle(CarvisColor.muted)
            }
            Spacer(minLength: 6)
            Image(systemName: "chevron.right")
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(CarvisColor.muted)
        }
        .accessibilityElement(children: .combine)
        .accessibilityHint("Source details")
    }
}

/// An answered turn, compact: on the voice surface during the call, on paper in the summary.
private struct AnswerRow: View {
    let turn: LiveCallTurn
    let onVoice: Bool

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "checkmark.seal.fill")
                .font(.system(size: 13, weight: .semibold))
                .opacity(0.75)
            Text(turn.topic)
                .font(CarvisFont.ui(14, weight: .medium, relativeTo: .subheadline))
                .lineLimit(1)
            Spacer(minLength: 8)
            Text(turn.value)
                .font(CarvisFont.value(17, relativeTo: .body))
        }
        .foregroundStyle(onVoice ? CarvisColor.onVoice : CarvisColor.text)
        .padding(.horizontal, 16)
        .frame(minHeight: 46)
        .background(onVoice ? Color.white.opacity(0.1) : CarvisColor.surface2,
                    in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .accessibilityElement(children: .combine)
    }
}

private extension View {
    /// Fades and lifts into place after the dial, in order (header, status, controls).
    func arrival(_ arrived: Bool, order: Int) -> some View {
        opacity(arrived ? 1 : 0)
            .offset(y: arrived ? 0 : 14)
            .animation(.carvis(Choreography.arrival).delay(Double(order) * Choreography.stagger * 2 + 0.12), value: arrived)
    }
}

private struct TightLabel: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 5) {
            configuration.icon.font(.system(size: 12, weight: .semibold))
            configuration.title
        }
    }
}
