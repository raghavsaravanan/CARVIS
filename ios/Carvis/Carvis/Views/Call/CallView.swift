import AVKit
import SwiftUI

/// The Call tab: phase 1's live stage on the app's real state (Figma 16:286, 32:644, V1–V8, P07–P09).
///
/// - **The dial** comes only from real state: the conversation coordinator's (`callDialState`) in a call, Bay Mode's
///   while it is on and no call holds the audio, and a typed question's own request (checking while it is in flight).
/// - **The turns** are `StageTurn`s from the call's transcript (`VapiAgent.lines`, `partial`) or from the typed
///   questions (`AnswerStore`), drawn as phase 1's card objects: words, query card, answer sheet, refusal, row.
/// - **Typed questions** (M4-6a) are asked on the same stage: the composer docks above the keyboard, which a swipe,
///   a tap on the stage or the chevron puts away.
///
/// The call itself is unchanged: its audio session, networking and Vapi behaviour belong to the coordinator.
struct CallView: View {
    /// Typed questions of the selected workspace; nil in the local mode.
    var answers: AnswerStore?
    var openGarage: () -> Void = {}
    @Environment(CarvisConversationCoordinator.self) private var assistant
    @Environment(BayModeController.self) private var bay
    @Environment(\.dynamicTypeSize) private var typeSize
    @Environment(\.carvisBarInset) private var barInset
    @Environment(\.carvisTalk) private var talk
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var showBaySetup = false
    @State private var composing = false
    @State private var draft = ""
    @FocusState private var fieldFocused: Bool
    @State private var keyboardUp = false
    /// Typed turns whose record step has locked, and those whose result may show (`TypedPacing`).
    @State private var locked: Set<String> = []
    /// Typed turns whose vehicle step has locked (a beat after sending, with the Dial's first segment).
    @State private var vehicleLocked: Set<String> = []
    @State private var shown: Set<String> = []
    @State private var pacing: Set<String> = []
    @State private var sentAt: [String: Date] = [:]
    /// A row tapped to read again; cleared when a new turn arrives.
    @State private var focusOverride: String?
    @State private var stepTicks = 0
    /// Reconnect was tapped: the lost call is released, then a new one starts the usual way.
    @State private var reconnecting = false
    @State private var answerTicks = 0
    @Namespace private var shapes

    var body: some View {
        let scene = scene
        GeometryReader { geometry in
            ScrollView {
                VStack(spacing: 0) {
                    header(scene)
                    Spacer(minLength: keyboardUp ? 6 : 12)
                    dial(scene)
                    status(scene)
                        .padding(.top, scene.dialSize < 140 ? 4 : 14)
                    focus(scene)
                        .padding(.top, 16)
                    Spacer(minLength: 12)
                    history(scene)
                }
                .padding(.horizontal, CarvisMetrics.inset)
                // Pinned to the screen's width: no card can widen the stage past the margins (XXL text).
                .frame(width: geometry.size.width)
                .frame(minHeight: geometry.size.height)
                .contentShape(Rectangle())
                .onTapGesture { fieldFocused = false }
            }
            .scrollDismissesKeyboard(.interactively)
            .scrollBounceBehavior(.basedOnSize)
            .defaultScrollAnchor(.bottom)
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            VStack(spacing: 0) {
                if showsFooter(scene) {
                    SimulatedDataLabel(onVoiceSurface: scene.dark)
                        .padding(.vertical, 8)
                        .transition(.opacity)
                }
                bottom(scene)
                    .padding(.horizontal, CarvisMetrics.inset)
                    .padding(.bottom, 10)
            }
            .padding(.bottom, barInset)
        }
        .foregroundStyle(scene.ink)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background((scene.dark ? CarvisColor.petrol : CarvisColor.background).ignoresSafeArea())
        .animation(.carvisSurface, value: scene.dark)
        .animation(reduceMotion ? .carvisFade : .carvisCard, value: scene.formKey)
        .animation(reduceMotion ? .carvisFade : .carvisCard, value: keyboardUp)
        .carvisPetrolSurface(scene.dark && !showBaySetup)  // the pushed setup screen is paper; its push keeps this view "on screen"
        .navigationDestination(for: SourceRoute.self) { route in
            SourceDetailView(evidence: route.evidence, simulated: route.simulated)
        }
        .navigationDestination(isPresented: $showBaySetup) { BayModeSetupSheet().environment(bay) }
        .sensoryFeedback(trigger: scene.dial) { old, new in
            CarvisCue.forTransition(from: old, to: new).map { cue in
                switch cue.haptic {
                case .selection: .selection
                case .success: .success
                case .error: .error
                }
            }
        }
        .sensoryFeedback(.selection, trigger: stepTicks)
        .sensoryFeedback(.success, trigger: answerTicks)
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillShowNotification)) { _ in keyboardUp = true }
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillHideNotification)) { _ in keyboardUp = false }
        .onChange(of: answers?.machine) { _, new in typedChanged(to: new) }
        .onChange(of: callVisible) { _, visible in
            guard !visible, reconnecting else { return }
            reconnecting = false
            talk()
        }
        .onChange(of: answers?.machine.failedQuestion) { _, text in
            // A question that cannot be retried as it is goes back into the field, to edit and send again.
            if let text, draft.isEmpty { draft = text; composing = true }
        }
        .onChange(of: fieldFocused) { _, focused in
            if !focused && draft.trimmingCharacters(in: .whitespaces).isEmpty {
                withAnimation(.carvisCard) { composing = false }
            }
        }
        .task {
            await answers?.loadVehicle()
            // What was answered before this screen appeared shows as it is; only new replies are paced.
            for turn in typedTurns where turn.isSettled {
                shown.insert(turn.id); locked.insert(turn.id); vehicleLocked.insert(turn.id)
            }
        }
        #if DEBUG
        .task {
            if LabScreens.wants("ask") { compose() }
            if LabScreens.wants("baysetup") { showBaySetup = true }
            await LabScreens.askQuestion(into: $draft, compose: compose, send: send)
        }
        #endif
    }

    // MARK: The scene

    /// Everything the stage draws at this instant, from real state only.
    private struct Scene {
        var dial: DialState
        var dialSize: CGFloat
        var thinking: DialThinking?
        var dark: Bool
        var title: String?
        var detail: String?
        var titleScale: CGFloat
        var turns: [StageTurn]
        var focus: StageTurn?
        var form: Form
        var callVisible: Bool
        var bay: BayModeState?

        enum Form: Equatable { case none, words, thinking, query, answer, refusal, failure }

        var ink: Color { dark ? CarvisColor.onVoice : CarvisColor.text }
        var cardFill: Color { dark ? CarvisColor.background : CarvisColor.surface }
        var formKey: String { "\(focus?.id ?? "-")-\(form)-\(dialSize)" }
    }

    private var callVisible: Bool { assistant.isPhoneCallVisible }

    private var typedTurns: [StageTurn] { answers.map { CallFeed.typed($0.machine) } ?? [] }

    private var voiceTurns: [StageTurn] {
        guard let agent = assistant.agent else { return [] }
        return CallFeed.voice(lines: agent.lines.map { CallFeed.VoiceLine(fromCarvis: $0.fromCarvis, text: $0.text) },
                              partial: agent.partial)
    }

    private var scene: Scene {
        let visible = callVisible
        let bayState: BayModeState? = bay.isOn && !visible ? bay.state : nil
        let turns = visible ? voiceTurns : typedTurns
        let focus = focusOverride.flatMap { id in turns.first { $0.id == id } } ?? turns.last
        let form = self.form(of: focus)
        var dial: DialState
        var thinking: DialThinking?
        if visible {
            dial = assistant.callDialState
        } else if bayState != nil, let state = bay.machine.dialState {
            dial = state
        } else {
            dial = .ready
        }
        if !visible, form == .query, let focus {
            // A typed question in flight: the server is checking it, so the dial may say so.
            // Each step locks a Dial segment as it locks on the card.
            thinking = DialThinking(steps: 2, resolved: locked.contains(focus.id) ? 2 : vehicleLocked.contains(focus.id) ? 1 : 0)
            dial = .checking
        }
        // The Call tab *is* the stage: petrol always, idle included, so it never switches colour mid-call (G3).
        let dark = true
        var size: CGFloat
        switch form {
        // The Dial's sizes (C11): hero at rest, compact beside a card, small under an answer.
        case .none: size = DialSize.hero
        case .words: size = turns.count > 1 ? DialSize.compact : DialSize.hero
        case .thinking, .query: size = DialSize.compact
        case .answer, .refusal, .failure: size = DialSize.small
        }
        if visible, dial == .activating || dial == .ending { size = DialSize.hero }
        if keyboardUp { size = min(size, 96) }
        if typeSize.isAccessibilitySize { size = min(size, DialSize.compact) }
        let words = words(dial: dial, form: form, bay: bayState, visible: visible)
        let scale: CGFloat = switch form {
        case .none, .words: 1
        case .thinking, .query: 0.74
        case .answer, .refusal, .failure: 0.5
        }
        return Scene(dial: dial, dialSize: size, thinking: thinking, dark: dark, title: words.title, detail: words.detail,
                     titleScale: keyboardUp ? min(scale, 0.6) : scale, turns: turns, focus: focus, form: form,
                     callVisible: visible, bay: bayState)
    }

    private func form(of turn: StageTurn?) -> Scene.Form {
        guard let turn else { return .none }
        switch turn.status {
        case .hearing: return .words
        // A spoken question, final, before CARVIS speaks: the thinking card, never a checklist (no evidence reaches
        // the app during a call).
        case .asked: return .thinking
        case .checking: return .query
        case .answered, .spoken, .refused, .failed:
            if turn.origin == .typed, !shown.contains(turn.id) { return .query }
            switch turn.status {
            case .refused: return .refusal
            case .failed: return .failure
            default: return .answer
            }
        }
    }

    /// The status line: the state in one or two words, and a detail only when it helps (why it is paused, how to
    /// start). A settled answer needs no title: the card says it.
    private func words(dial: DialState, form: Scene.Form, bay: BayModeState?, visible: Bool) -> (title: String?, detail: String?) {
        if visible {
            switch dial {
            case .muted, .paused, .unavailable, .waiting: return (dial.title, dial.detail)
            case .activating: return ("Connecting", nil)
            default:
                if form == .thinking { return (nil, nil) }
                return (form == .answer ? "Speaking" : dial.title, nil)
            }
        }
        if composing && keyboardUp { return (nil, nil) }
        switch form {
        case .query: return ("Checking", nil)
        case .answer, .refusal, .failure, .thinking: return (nil, nil)
        case .none, .words: break
        }
        switch bay {
        case .standby: return ("Say \u{201C}Hey CARVIS\u{201D}", "or tap the dial")
        case .activating: return ("Activating", nil)
        case .paused, .waiting: return ("Bay Mode paused", dial.detail)
        case .off, .inCall, nil: break
        }
        if case .unavailable(let reason) = assistant.callDialState { return ("Call failed", reason) }
        return ("Tap to talk", nil)
    }

    // MARK: Header

    private func header(_ scene: Scene) -> some View {
        HStack(alignment: .center, spacing: 10) {
            Button(action: openGarage) {
                HStack(spacing: 8) {
                    Image(systemName: "car.side.fill")
                        .font(.system(size: 15, weight: .semibold))
                        .opacity(0.8)
                    Text(vehicleTitle)
                        .font(CarvisFont.heading(19, relativeTo: .title3))
                        .lineLimit(typeSize.isAccessibilitySize ? 2 : 1)
                        .minimumScaleFactor(0.8)
                    if vehicleConfirmed {
                        Image(systemName: "checkmark.seal.fill")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(scene.dark ? CarvisColor.onVoice : CarvisColor.green)
                            .accessibilityLabel("Confirmed")
                    }
                    Image(systemName: CarvisIcon.chevron)
                        .font(.system(size: 12, weight: .semibold))
                        .opacity(0.55)
                }
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(answers == nil || callVisible)
            .accessibilityHint("Opens Garage to change the vehicle")
            Spacer(minLength: 6)
            if scene.callVisible {
                routeChip
            } else if scene.bay == nil || scene.bay == .off {
                // Bay Mode is a mode, not a way to talk: a quiet round button, as on Home.
                Button { showBaySetup = true } label: {
                    Image(systemName: CarvisIcon.bayMode)
                        .font(.system(size: 17, weight: .medium))
                        .frame(width: 40, height: 40)
                        .background(Color.white.opacity(0.12), in: Circle())
                        .frame(width: 44, height: 44)
                        .contentShape(Circle())
                }
                .buttonStyle(CallPillStyle())
                .accessibilityLabel("Bay Mode")
                .accessibilityHint("Hands-free: say Hey CARVIS to start a call.")
                .accessibilityIdentifier("bayModeOpenSetupFromCall")
                .transition(.opacity)
            }
        }
        .foregroundStyle(scene.ink)
        .padding(.top, 6)
        .overlay(alignment: .bottom) {
            Rectangle().fill(scene.ink.opacity(0.14)).frame(height: 0.5)
        }
    }

    private var vehicleTitle: String {
        if let confirmed = answers?.vehicle { return typeSize.isAccessibilitySize ? confirmed.shortTitle : confirmed.title }
        if let vehicle = assistant.vehicle { return vehicle.displayName }
        if answers?.garage.loaded == false { return " " }
        return "Choose a vehicle"
    }

    private var vehicleConfirmed: Bool { answers?.vehicle != nil }

    private var routeChip: some View {
        let muted = assistant.isCallMuted
        return Label(muted ? "Mic off" : "Audio", systemImage: muted ? "mic.slash.fill" : CarvisIcon.headset)
            .font(CarvisFont.ui(13, weight: .medium, relativeTo: .footnote))
            .labelStyle(.titleAndIcon)
            .opacity(0.85)
            .contentTransition(.opacity)
            .animation(.carvisStep, value: muted)
    }

    // MARK: Dial and status

    private func dial(_ scene: Scene) -> some View {
        Button(action: dialTapped) {
            CarvisDial(state: scene.dial, tint: scene.ink, size: CarvisMetrics.dial, thinking: scene.thinking,
                       pondering: scene.form == .thinking)
                .scaleEffect(scene.dialSize / CarvisMetrics.dial)
                .frame(width: scene.dialSize, height: scene.dialSize)
                .dialFlightSlot(.stage)
        }
        .buttonStyle(DialPressStyle())
        .disabled(!dialStartsCall)
        .accessibilityLabel(dialStartsCall ? "Talk to CARVIS" : "CARVIS, \(scene.dial.title)")
        .accessibilityHint(dialStartsCall ? "Starts a call" : "")
        .accessibilityIdentifier("carvisCallDial")
    }

    /// Tapping the dial starts a call when nothing else holds it.
    private var dialStartsCall: Bool {
        guard !callVisible, !answersBusy else { return false }
        if bay.isOn { return bay.state == .standby }
        if case .start = CallControls.for(state: assistant.callDialState, callVisible: false) { return true }
        return false
    }

    private var answersBusy: Bool { answers?.machine.isSending == true }

    /// A new call once the lost one is released: End, then the usual start when the call is no longer visible.
    private func reconnect() {
        reconnecting = true
        assistant.endConversation()
    }

    private func dialTapped() {
        fieldFocused = false
        composing = false
        talk()
    }

    @ViewBuilder
    private func status(_ scene: Scene) -> some View {
        VStack(spacing: 6) {
            if let title = scene.title {
                Text(title)
                    .font(CarvisFont.heading(40, relativeTo: .largeTitle))
                    .lineLimit(1)
                    .minimumScaleFactor(0.6)
                    .id(title)
                    .transition(.carvisHandoff(.carvisText(reduceMotion: reduceMotion)))
                    .scaleEffect(scene.titleScale)
                    .frame(height: 48 * scene.titleScale)
            }
            if let detail = scene.detail, scene.form == .none || scene.form == .words {
                Text(detail)
                    .font(CarvisFont.ui(15, relativeTo: .body))
                    .multilineTextAlignment(.center)
                    .opacity(0.75)
                    .id(detail)
                    .transition(.carvisText(reduceMotion: reduceMotion))
            }
        }
        .frame(maxWidth: .infinity)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }

    // MARK: The focused turn

    /// The focused turn is one object (`TurnMorph`) through every form: the words as heard become the card, the card
    /// grows into the answer. Only its content changes; the paper morphs on the card spring.
    @ViewBuilder
    private func focus(_ scene: Scene) -> some View {
        if let turn = scene.focus, scene.form != .none {
            TurnMorph(paper: scene.form != .words, fill: scene.cardFill) {
                focusContent(turn, scene)
                    .id(scene.form)
                    .transition(.turnContent(reduceMotion: reduceMotion))
            }
            .matchedGeometryEffect(id: turn.id, in: shapes)
            .transition(.carvisHandoff())
            .id(turn.id)
        }
    }

    @ViewBuilder
    private func focusContent(_ turn: StageTurn, _ scene: Scene) -> some View {
        switch scene.form {
        case .words:
            LiveWords(text: turn.question, ink: scene.ink, revealOnAppear: false)
        case .thinking:
            ThinkingCard(question: turn.question)
        case .query:
            StageQueryCard(turn: turn, vehicle: nil, vehicleDone: vehicleLocked.contains(turn.id) || reduceMotion,
                           recordsDone: locked.contains(turn.id), chrome: false)
        case .answer:
            StageAnswerCard(turn: turn, chrome: false)
        case .refusal:
            if case .refused(let reason) = turn.status {
                StageRefusalCard(turn: turn, reason: reason, reply: compose, chrome: false)
            }
        case .failure:
            if case .failed(let problem) = turn.status {
                StageFailureCard(turn: turn, problem: problem, retry: { Task { await answers?.retry() } },
                                 openGarage: openGarage, chrome: false)
            }
        case .none:
            EmptyView()
        }
    }

    /// Earlier answers of this screen as rows, newest last; tap one to read it again.
    @ViewBuilder
    private func history(_ scene: Scene) -> some View {
        let earlier = scene.turns.filter { $0.id != scene.focus?.id && $0.isSettled && form(of: $0) != .query }.suffix(3)
        if !earlier.isEmpty && !keyboardUp {
            VStack(spacing: 8) {
                ForEach(Array(earlier)) { turn in
                    Button {
                        withAnimation(.carvisCard) { focusOverride = turn.id }
                    } label: {
                        StageTurnRow(turn: turn, onVoice: scene.dark)
                    }
                    .buttonStyle(.carvisObject)
                    .matchedGeometryEffect(id: turn.id, in: shapes)
                    .transition(.carvisHandoff())
                    .accessibilityHint("Shows this answer again")
                }
            }
            .padding(.bottom, 6)
        }
    }

    private func showsFooter(_ scene: Scene) -> Bool {
        guard answers?.simulatedWorkspace == true, !keyboardUp else { return false }
        // A simulated answer or refusal carries its own tag; the footer is not said twice.
        if let focus = scene.focus, focus.simulated, scene.form == .answer || scene.form == .refusal { return false }
        return true
    }

    // MARK: Bottom: pills or the composer

    @ViewBuilder
    private func bottom(_ scene: Scene) -> some View {
        if composing && canType {
            composer(scene)
                .transition(.move(edge: .bottom).combined(with: .opacity))
        } else if scene.callVisible {
            callControls(scene)
                .transition(.move(edge: .bottom).combined(with: .opacity))
        } else if let state = scene.bay {
            bayControls(state)
        } else {
            idleControls(scene)
        }
    }

    /// Typing needs no microphone, so Bay Mode's standby allows it; never while Bay Mode is handing off to a call or a
    /// call holds the audio session.
    private var canType: Bool {
        answers != nil && !callVisible && !(bay.isOn && bay.state == .activating)
    }

    private var retryCall: Bool {
        if case .start(let retry) = CallControls.for(state: assistant.callDialState, callVisible: false) { return retry }
        return false
    }

    /// At rest the Dial is the way to talk; the only other action is typing, quiet and secondary. After a failed call,
    /// Retry is the one primary.
    @ViewBuilder
    private func idleControls(_ scene: Scene) -> some View {
        if retryCall {
            CallPill(title: "Retry", asset: "", systemImage: CarvisIcon.retry, kind: .primaryOnVoice, action: dialTapped)
                .disabled(answersBusy)
                .accessibilityIdentifier("carvisPhoneCallAction")
        } else if canType {
            typeButton
        }
    }

    /// "Type a question": a quiet capsule under the stage, not a pill row.
    private var typeButton: some View {
        Button(action: compose) {
            Label("Type a question", systemImage: CarvisIcon.keyboard)
                .font(CarvisFont.ui(15, weight: .semibold, relativeTo: .subheadline))
                .labelStyle(.titleAndIcon)
                .foregroundStyle(CarvisColor.onVoice.opacity(0.9))
                .padding(.horizontal, 18)
                .frame(minHeight: 48)
                .background(Color.white.opacity(0.1), in: Capsule())
                .contentShape(Capsule())
                .lineLimit(1)
                .minimumScaleFactor(0.7)
                .dynamicTypeSize(...DynamicTypeSize.accessibility1)
        }
        .buttonStyle(CallPillStyle())
        .disabled(answers?.vehicle == nil)
        .opacity(answers?.vehicle == nil ? 0.5 : 1)
        .accessibilityHint("Ask CARVIS in writing about the confirmed vehicle.")
        .accessibilityIdentifier("carvisTypeQuestion")
    }

    /// One row per Bay Mode state (V1 standby, V2 activating, V7 paused).
    @ViewBuilder
    private func bayControls(_ state: BayModeState) -> some View {
        HStack(spacing: 7) {
            switch state {
            case .standby:
                // The Dial says "Hey CARVIS · or tap the dial"; the row only pauses.
                CallPill(title: "Pause", asset: "", systemImage: "pause.fill", action: bay.pause)
                    .accessibilityIdentifier("bayModePauseFromCall")
            case .activating:
                CallPill(title: "Cancel", asset: "", systemImage: "xmark", action: bay.cancel)
            case .paused:
                CallPill(title: "Resume", asset: "", systemImage: "play.fill", kind: .primaryOnVoice, action: bay.resume)
                    .accessibilityIdentifier("bayModeResumeFromCall")
                CallPill(title: "End shift", asset: "", systemImage: "moon.fill", action: bay.disable)
            case .waiting:
                CallPill(title: "End shift", asset: "", systemImage: "moon.fill", action: bay.disable)
            case .off, .inCall:
                EmptyView()
            }
        }
    }

    @ViewBuilder
    private func callControls(_ scene: Scene) -> some View {
        switch CallControls.for(state: scene.dial, callVisible: true) {
        case .inCall:
            HStack(spacing: 7) {
                CallPill(title: assistant.isCallMuted ? "Unmute" : "Mute", asset: "IconMic",
                         kind: assistant.isCallMuted ? .active : .plain, slashed: assistant.isCallMuted,
                         action: assistant.toggleCallMute)
                    .accessibilityValue(assistant.isCallMuted ? "Microphone muted" : "Microphone on")
                    .accessibilityHint(assistant.isCallMuted ? "Turns your microphone back on." : "Turns your microphone off. End call stays available.")
                    .accessibilityIdentifier("carvisCallMute")
                AudioRouteControl()
                endCall
            }
        case .endOnly:
            endCall
        case .reconnect:
            HStack(spacing: 7) {
                CallPill(title: reconnecting ? "Reconnecting" : "Reconnect", asset: "", kind: .primaryOnVoice,
                         dialMark: true, action: reconnect)
                    .disabled(reconnecting)
                    .accessibilityHint("Ends this call and starts a new one")
                    .accessibilityIdentifier("carvisReconnect")
                endCall
            }
        case .releasing:
            CallPill(title: "Ending call", asset: "IconEndCall", kind: .plain, action: {})
                .disabled(true)
        case .start:
            EmptyView()
        }
    }

    private var endCall: some View {
        CallPill(title: "End call", asset: "IconEndCall", kind: .end, action: assistant.endConversation)
            .accessibilityIdentifier("carvisEndPhoneCall")
    }

    /// The composer, docked above the keyboard: a chevron that puts the keyboard away, the field, and Send.
    private func composer(_ scene: Scene) -> some View {
        let canSend = answers?.vehicle != nil && !answersBusy && QuestionBody(draft) != nil
        return HStack(alignment: .bottom, spacing: 8) {
            Button {
                fieldFocused = false
                if draft.trimmingCharacters(in: .whitespaces).isEmpty { withAnimation(.carvisCard) { composing = false } }
            } label: {
                Image(systemName: "chevron.down")
                    .font(.system(size: 16, weight: .semibold))
                    .frame(width: 48, height: 48)
                    .background(scene.dark ? Color.white.opacity(0.12) : CarvisColor.surface2, in: Circle())
            }
            .buttonStyle(CallPillStyle())
            .accessibilityLabel("Hide keyboard")
            TextField("Ask about this vehicle", text: $draft, axis: .vertical)
                .font(CarvisType.body)
                .foregroundStyle(CarvisColor.text)
                .lineLimit(1...4)
                .focused($fieldFocused)
                .submitLabel(.send)
                .onSubmit(send)
                .padding(.horizontal, 16)
                .padding(.vertical, 13)
                .frame(minHeight: 48)
                .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
                .accessibilityLabel("Question")
                .accessibilityHint("Up to 2,000 characters. CARVIS answers about the confirmed vehicle.")
                .accessibilityIdentifier("carvisQuestionField")
            Button(action: send) {
                Image(systemName: answersBusy ? "ellipsis" : "arrow.up")
                    .font(.system(size: 17, weight: .bold))
                    .foregroundStyle(scene.dark ? CarvisColor.petrol : CarvisColor.white)
                    .frame(width: 48, height: 48)
                    .background(scene.dark ? CarvisColor.white : CarvisColor.petrol, in: Circle())
                    .opacity(canSend ? 1 : 0.4)
                    .symbolEffect(.pulse, isActive: answersBusy)
            }
            .buttonStyle(CallPillStyle())
            .disabled(!canSend)
            .accessibilityLabel(answersBusy ? "Sending" : "Send")
            .accessibilityIdentifier("carvisQuestionSend")
        }
    }

    // MARK: Typed questions

    private func compose() {
        guard canType else { return }
        withAnimation(.carvisCard) { composing = true }
        Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(60))
            fieldFocused = true
        }
    }

    private func send() {
        guard let answers, QuestionBody(draft) != nil, !answersBusy else { return }
        let text = draft
        draft = ""
        focusOverride = nil
        fieldFocused = false
        stepTicks += 1
        Task {
            if !(await answers.ask(text)) { draft = text }
        }
    }

    /// Paces a typed reply: the record step locks no sooner than `minimumChecking` after sending, then the result
    /// shows `lockToAnswer` later. A failure shows at once (nothing was checked).
    private func typedChanged(to new: TypedQuestionMachine?) {
        guard let new else { return }
        if case .sending(let pending) = new.phase, sentAt[pending.key] == nil {
            sentAt[pending.key] = Date()
            focusOverride = nil
            // The vehicle is already confirmed (a question is only sent for it): it locks first, with one tick.
            let key = pending.key
            Task { @MainActor in
                try? await Task.sleep(for: .seconds(reduceMotion ? 0 : TypedPacing.vehicleLock))
                withAnimation(.carvisStep) { _ = vehicleLocked.insert(key) }
                stepTicks += 1
                MomentCues.play(.step)
            }
        }
        for turn in CallFeed.typed(new) where turn.isSettled && !shown.contains(turn.id) && !pacing.contains(turn.id) {
            pacing.insert(turn.id)
            let id = turn.id
            let failed: Bool = if case .failed = turn.status { true } else { false }
            let sent = sentAt[id]?.timeIntervalSinceReferenceDate ?? Date().timeIntervalSinceReferenceDate
            let delay = TypedPacing.lockDelay(sentAt: sent, arrived: Date().timeIntervalSinceReferenceDate)
            Task { @MainActor in
                if failed {
                    withAnimation(.carvisCard) { _ = shown.insert(id) }
                    return
                }
                vehicleLocked.insert(id)
                try? await Task.sleep(for: .seconds(reduceMotion ? 0 : delay))
                withAnimation(.carvisStep) { _ = locked.insert(id) }
                stepTicks += 1
                MomentCues.play(.step)
                try? await Task.sleep(for: .seconds(reduceMotion ? 0.1 : TypedPacing.lockToAnswer))
                withAnimation(.carvisCard) { _ = shown.insert(id) }
                answerTicks += 1
            }
        }
    }
}

/// The dial as a button: it sinks a little under the finger and springs back.
private struct DialPressStyle: ButtonStyle {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed && !reduceMotion ? 0.95 : 1)
            .animation(configuration.isPressed ? .carvisPress : .carvisRelease, value: configuration.isPressed)
            .sensoryFeedback(.impact(weight: .medium, intensity: 0.7), trigger: configuration.isPressed) { _, new in new }
    }
}

extension CarvisConversationCoordinator {
    /// The coordinator's machine phase plus, in a call, what the Vapi agent reports: the one dial state the Call tab,
    /// its tab glyph and the mini call bar all show.
    var callDialState: DialState {
        let call = phoneCallState
        if !isInConversation, case .failed(let reason) = call {
            return .unavailable(reason)
        }
        let activity: DialState.CallActivity = switch call {
        case .listening: .listening
        case .speaking: .speaking
        case .failed(let reason): .failed(reason)
        default: .connecting
        }
        return DialState.from(phase: conversationPhase, activity: activity, callMuted: isCallMuted)
    }

    /// The mini call bar's model while a phone call is visible; nil otherwise.
    var liveCallBar: LiveCallBarModel? {
        guard isPhoneCallVisible else { return nil }
        let state = callDialState
        return LiveCallBarModel(state: state, title: state.title, detail: vehicle?.displayName, muted: isCallMuted,
                                canMute: CallControls.for(state: state, callVisible: true) == .inCall)
    }
}

/// "Audio": the system route picker, so the technician changes the route with Apple's own UI.
private struct AudioRouteControl: View {
    var body: some View {
        CallPillLabel(title: "Audio", asset: "IconAudio", kind: .plain)
            .overlay { RoutePicker().opacity(0.02) }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Audio route")
            .accessibilityAddTraits(.isButton)
    }
}

private struct RoutePicker: UIViewRepresentable {
    func makeUIView(context: Context) -> AVRoutePickerView {
        let view = AVRoutePickerView()
        view.prioritizesVideoDevices = false
        return view
    }

    func updateUIView(_ uiView: AVRoutePickerView, context: Context) {}
}
