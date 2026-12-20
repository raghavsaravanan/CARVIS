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
    /// What a real call can show. A call reports listening until CARVIS speaks, so the script's checking beat is
    /// drawn as the real thinking pose: the listening Dial with a searching comet, and no segments.
    private var dialState: DialState { override?.dial ?? (stage == .checking ? .listening : stage.dialState) }
    private var pondering: Bool { override == nil && stage == .checking }
    /// Petrol from connecting to ended, in every state: the call never switches colour (fix pass A, G3).
    private var dark: Bool { Self.usesVoiceSurface(stage: stage, override: override) }

    static func usesVoiceSurface(stage: CallStage, override: Override?) -> Bool { true }
    private var ink: Color { dark ? CarvisColor.onVoice : CarvisColor.text }
    private var title: String? {
        if let override { return override.title }
        return stage == .checking ? nil : stage.title
    }
    private var detail: String? { override.map { $0.detail } ?? nil }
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
                // Said once: an answer carries its own tag as its last line, so the footer steps aside.
                if !(override == nil && snapshot.turn.map { snapshot.form(of: $0) == .answer } == true) {
                    footnote
                }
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
        // A route only means something on a live line: hidden when ended, lost, or in Bay Mode standby or paused.
        .opacity(stage == .ended || [DialState.standby, .unavailable(nil), .error(nil), .paused(nil)].contains(where: {
            if case .unavailable = dialState, case .unavailable = $0 { return true }
            if case .error = dialState, case .error = $0 { return true }
            if case .paused = dialState, case .paused = $0 { return true }
            return dialState == $0
        }) ? 0 : 0.85)
        .animation(.carvisStep, value: muted)
        .animation(.carvisStep, value: route)
    }

    // MARK: Dial and status

    private var dial: some View {
        CarvisDial(state: dialState, tint: ink, size: CarvisMetrics.dial, thinking: nil,
                   levelSource: levelSource, opensFrom: continuesFromLaunch ? .ready : .ending, pondering: pondering)
            .scaleEffect(dialSize / CarvisMetrics.dial * (arrived ? 1 : Choreography.launchMarkScale))
            .frame(width: dialSize, height: dialSize)
            .dialFlightSlot(.stage)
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
                if let title {
                    Text(title)
                        .font(CarvisFont.heading(42, relativeTo: .largeTitle))
                        .lineLimit(1)
                        .minimumScaleFactor(0.7)
                        .id(title)
                        .transition(.carvisHandoff(.carvisText(reduceMotion: reduceMotion)))
                }
            }
            .scaleEffect(titleScale)
            .frame(height: title == nil ? 0 : 50 * titleScale)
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

    /// One object per turn (`TurnMorph`), drawn with the production cards, so the lab shows what a real call shows:
    /// the words as heard, the thinking card (no steps), then CARVIS's transcript with the value found in it. No
    /// sources: a voice turn carries none.
    @ViewBuilder
    private var focus: some View {
        if stage == .ended {
            summary
        } else if override == nil, let index = snapshot.turn, index < content.turns.count {
            let turn = content.turns[index]
            let form = snapshot.form(of: index)
            if form == .words || form == .query || form == .answer {
                TurnMorph(paper: form != .words) {
                    Group {
                        switch form {
                        case .words:
                            RevealText(tokens: turn.question, revealed: snapshot.heardWords)
                                .font(CarvisFont.heading(27, relativeTo: .title))
                                .multilineTextAlignment(.leading)
                                .lineSpacing(3)
                                .foregroundStyle(ink)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .accessibilityLabel(turn.question.prefix(snapshot.heardWords).joined(separator: " "))
                        case .query:
                            ThinkingCard(question: turn.question.joined(separator: " "))
                        default:
                            StageAnswerCard(turn: Self.stageTurn(turn), chrome: false)
                        }
                    }
                    .id(form)
                    .transition(.turnContent(reduceMotion: reduceMotion))
                }
                .matchedGeometryEffect(id: index, in: shapes)
                .transition(.carvisHandoff())
            }
        }
    }

    /// A scripted turn as a real call would carry it: the words heard, and what CARVIS said.
    static func stageTurn(_ turn: LiveCallTurn) -> StageTurn {
        let reply = turn.transcript.isEmpty ? nil : turn.transcript
        return StageTurn(id: "lab-\(turn.id)", origin: .voice, question: turn.question.joined(separator: " "),
                         status: .spoken, reply: reply, value: reply.flatMap(AnswerValue.find(in:)), simulated: true)
    }

    // MARK: History and summary

    private var history: some View {
        VStack(spacing: 8) {
            ForEach(content.turns.prefix(snapshot.answered).filter { snapshot.form(of: $0.id) == .historyRow }) { turn in
                StageTurnRow(turn: Self.stageTurn(turn), onVoice: true)
                    .matchedGeometryEffect(id: turn.id, in: shapes)
                    .transition(.carvisHandoff())
            }
        }
        .padding(.bottom, snapshot.answered > 0 ? 6 : 0)
    }

    /// Call ended, still on petrol: what was answered as open rows, and the one next step.
    private var summary: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(snapshot.answered == 1 ? "1 answer saved to History" : "\(snapshot.answered) answers saved to History")
                .font(CarvisFont.ui(14, weight: .medium, relativeTo: .subheadline))
                .foregroundStyle(CarvisColor.muted)
                .padding(.bottom, 6)
            ForEach(Array(content.turns.prefix(snapshot.answered).enumerated()), id: \.element.id) { index, turn in
                let made = Self.stageTurn(turn)
                HStack(spacing: 12) {
                    Text(verbatim: made.question)
                        .font(CarvisFont.ui(15, weight: .medium, relativeTo: .subheadline))
                        .lineLimit(2)
                    Spacer(minLength: 8)
                    if let value = made.value {
                        Text(value.display).font(CarvisFont.value(17, relativeTo: .body))
                    }
                }
                .padding(.vertical, 12)
                .overlay(alignment: .bottom) {
                    if index < snapshot.answered - 1 {
                        Rectangle().fill(CarvisColor.line.opacity(0.7)).frame(height: 0.5)
                    }
                }
                .matchedGeometryEffect(id: turn.id, in: shapes)
                .transition(.carvisHandoff())
            }
            Button(action: onAgain) {
                DialMarkLabel(title: "Talk again", tint: CarvisColor.white)
                    .font(CarvisFont.button)
                    .frame(maxWidth: .infinity, minHeight: CarvisMetrics.control)
                    .foregroundStyle(CarvisColor.white)
                    .background(CarvisColor.petrol, in: Capsule())
            }
            .buttonStyle(CallPillStyle())
            .padding(.top, 14)
            .accessibilityIdentifier("carvisLabAgain")
        }
        .foregroundStyle(CarvisColor.text)
        .padding(20)
        .background(CarvisColor.background, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
        .transition(.carvisText(reduceMotion: reduceMotion))
    }

    // MARK: Footer

    private var footnote: some View {
        Text("Simulated data · Not for repair")
            .font(CarvisFont.ui(12, weight: .medium, relativeTo: .caption))
            .foregroundStyle(ink.opacity(0.55))
            .padding(.vertical, 10)
    }

    /// One control set per state, the same as the Call tab's (C4, C5): Bay Mode standby offers Talk and Pause, paused
    /// offers Resume and End shift, a lost line offers Reconnect and End call (no Mute or Audio without a line), and a
    /// live call offers Mute, Audio and End call.
    @ViewBuilder
    private var controls: some View {
        if stage != .ended {
            HStack(spacing: 7) {
                switch dialState {
                case .standby:
                    CallPill(title: "Talk", asset: "", kind: .primaryOnVoice, dialMark: true, action: onAgain)
                    CallPill(title: "Pause", asset: "", systemImage: "pause.fill", action: {})
                case .paused:
                    CallPill(title: "Resume", asset: "", systemImage: "play.fill", kind: .primaryOnVoice, action: {})
                    CallPill(title: "End shift", asset: "", systemImage: "moon.fill", action: onEnd)
                case .unavailable, .error:
                    CallPill(title: "Reconnect", asset: "", kind: .primaryOnVoice, dialMark: true, action: onAgain)
                    CallPill(title: "End call", asset: "IconEndCall", kind: .end, action: onEnd)
                default:
                    CallPill(title: muted ? "Unmute" : "Mute", asset: "IconMic", kind: muted ? .active : .plain,
                             slashed: muted, action: onMute)
                        .disabled(stage == .connecting || stage == .ending)
                        .accessibilityValue(muted ? "Microphone muted" : "Microphone on")
                    CallPill(title: "Audio", asset: "IconAudio", action: onAudio)
                        .accessibilityValue(route)
                    CallPill(title: "End call", asset: "IconEndCall", kind: .end, action: onEnd)
                        .disabled(stage == .ending)
                }
            }
            .transition(.move(edge: .bottom).combined(with: .opacity))
        }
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
