import AVKit
import SwiftUI

/// The Call destination (Figma 16:286, 32:644, V1–V8): the signature dial, the state in words, and
/// the call controls. It drives the existing conversation coordinator unchanged; the dial state comes
/// only from the coordinator's real state (`DialState.from`), or, while Bay Mode is on and no call holds
/// the audio, from Bay Mode's own state (V1 standby, V2 activating, V7 paused, on the voice surface).
/// Signed in, "Type a question" opens typed questions over `/v1` (M4-6a). Voice uses `/v1` only with the M4-6b switch on
/// (unvalidated until B5e); the dial shows a muted call, and End call stays reachable in every in-call state.
struct CallView: View {
    /// Typed questions of the selected workspace; nil in the local mode.
    var answers: AnswerStore?
    var openGarage: () -> Void = {}
    @Environment(CarvisConversationCoordinator.self) private var assistant
    @Environment(BayModeController.self) private var bay
    @Environment(\.dynamicTypeSize) private var typeSize
    @State private var showBaySetup = false
    @State private var typing = false

    var body: some View {
        let bayState = bayDialState
        let state = bayState ?? dialState
        let dark = bayState != nil || state.usesVoiceSurface
        let ink = dark ? CarvisColor.onVoice : CarvisColor.text
        VStack(spacing: 0) {
            header(ink: ink)
            Spacer(minLength: 12)
            CarvisDial(state: state, tint: ink, size: dialSize)
                // Apple loop (VC-1): tap the dial to talk, or to stop CARVIS speaking.
                .onTapGesture { assistant.tapToTalk() }
                .accessibilityAction(named: "Talk to CARVIS") { assistant.tapToTalk() }
            VStack(spacing: 8) {
                Text(state.title)
                    .font(CarvisFont.dialTitle)
                    .foregroundStyle(ink)
                    .accessibilityAddTraits(.isHeader)
                Text(state.detail)
                    .font(CarvisFont.ui(15, relativeTo: .body))
                    .foregroundStyle(dark ? CarvisColor.onVoice : CarvisColor.muted)
                    .multilineTextAlignment(.center)
            }
            .padding(.top, 20)
            .accessibilityElement(children: .combine)
            .accessibilityLabel("\(state.title). \(state.detail)")
            if let reply = assistant.voiceExchange?.reply {
                // The spoken turn shown as current, built from its turn record: the development voice reads only the
                // verified ticket of this same turn (ADR-0013 M7). The full text stays when the readout was stopped.
                ScrollView {
                    VStack(alignment: .leading, spacing: 8) {
                        if case .interrupted(_, _, let unheardWarning) = assistant.voiceDelivery {
                            ReadoutNotice(unheardWarning: unheardWarning)
                        }
                        ReplyCard(reply: reply)
                    }
                }
                    .frame(maxHeight: 220)
                    .padding(.top, 12)
            } else if let problem = assistant.voiceProblem {
                Text(problem)
                    .font(CarvisFont.ui(15, relativeTo: .body))
                    .foregroundStyle(ink)
                    .multilineTextAlignment(.center)
                    .padding(.top, 12)
            }
            Spacer(minLength: 12)
            if canType {
                Button {
                    typing = true
                } label: {
                    Label("Type a question", systemImage: "keyboard")
                }
                .buttonStyle(.carvisSecondary)
                .padding(.bottom, 10)
                .accessibilityHint("Ask CARVIS in writing about the confirmed vehicle.")
                .accessibilityIdentifier("carvisTypeQuestion")
            }
            if bayState != nil {
                bayControls
                    .padding(.bottom, 12)
            } else {
                controls(for: state)
                    .padding(.bottom, 12)
            }
        }
        .padding(.horizontal, CarvisMetrics.inset)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background((dark ? CarvisColor.petrol : CarvisColor.background).ignoresSafeArea())
        .animation(.easeInOut(duration: DialMotion.radialDuration), value: dark)
        .sheet(isPresented: $typing) {
            if let answers {
                TypedQuestionsView(store: answers, openGarage: openGarage)
            }
        }
        .sensoryFeedback(trigger: state) { old, new in
            CarvisCue.forTransition(from: old, to: new).map { cue in
                switch cue.haptic {
                case .selection: .selection
                case .success: .success
                case .error: .error
                }
            }
        }
        .sheet(isPresented: $showBaySetup) { BayModeSetupSheet().environment(bay) }
    }

    // MARK: State

    /// Typing needs no microphone, so Bay Mode's standby allows it; never while Bay Mode is handing off to a
    /// call or a call holds the audio session.
    private var canType: Bool {
        answers != nil && !assistant.isPhoneCallVisible && !(bay.isOn && bay.state == .activating)
    }

    /// Bay Mode's dial while it is on and no call holds the audio; nil otherwise.
    private var bayDialState: DialState? {
        guard bay.isOn, !assistant.isPhoneCallVisible else { return nil }
        return bay.machine.dialState
    }

    /// The line under the wordmark on the voice surface (V1, V2, V7).
    private var bayLine: String? {
        let input = bay.inputDescription ?? "Microphone"
        switch bay.state {
        case .standby: return "\(input) · Local wake-word detection"
        case .activating: return "\(input) · Connecting"
        case .waiting, .paused: return "No audio captured"
        case .off, .inCall: return nil
        }
    }

    /// The coordinator's machine phase plus, in a call, the Apple loop's turn or what the Vapi agent reports.
    private var dialState: DialState {
        if !assistant.isInConversation, case .failed(let reason) = assistant.phoneCallState {
            return .unavailable(reason)
        }
        return DialState.from(phase: assistant.conversationPhase, activity: assistant.callActivity,
                              callMuted: assistant.isCallMuted)
    }

    private var dialSize: CGFloat {
        typeSize.isAccessibilitySize ? 150 : CarvisMetrics.dial
    }

    // MARK: Parts

    private func header(ink: Color) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            if bayDialState != nil, let bayLine {
                Text(bayLine)
                    .font(CarvisFont.ui(14, weight: .medium, relativeTo: .subheadline))
                    .foregroundStyle(ink)
            }
            Image("CarvisWordmark")
                .resizable()
                .renderingMode(.template)
                .scaledToFit()
                .frame(width: 128)
                .foregroundStyle(ink)
                .accessibilityLabel("CARVIS")
            if let vehicle = assistant.vehicle {
                Text(vehicle.displayName)
                    .font(CarvisFont.heading(22, relativeTo: .title2))
                    .foregroundStyle(ink)
            } else {
                Text("No vehicle selected")
                    .font(CarvisFont.ui(14, weight: .medium))
                    .foregroundStyle(ink)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.top, 12)
    }

    @ViewBuilder
    private func controls(for state: DialState) -> some View {
        switch CallControls.for(state: state, callVisible: assistant.isPhoneCallVisible) {
        case .inCall:
            HStack(spacing: 7) {
                CallControl(title: assistant.isCallMuted ? "Unmute" : "Mute", asset: "IconMic",
                            kind: assistant.isCallMuted ? .active : .plain, action: assistant.toggleCallMute)
                    .accessibilityValue(assistant.isCallMuted ? "Microphone muted" : "Microphone on")
                    .accessibilityHint(assistant.isCallMuted ? "Turns your microphone back on." : "Turns your microphone off. End call stays available.")
                    .accessibilityIdentifier("carvisCallMute")
                AudioRouteControl()
                endCall
            }
        case .endOnly:
            endCall
        case .releasing:
            Button("Ending call", action: {})
                .buttonStyle(CarvisButtonStyle(kind: .secondary))
                .disabled(true)
        case .start(let retry):
            VStack(spacing: CarvisMetrics.tightGap) {
                Button {
                    assistant.startPhoneConversation()
                } label: {
                    Label(retry ? "Retry" : "Start call", systemImage: "phone")
                }
                .buttonStyle(.carvisPrimary)
                .accessibilityIdentifier("carvisPhoneCallAction")
                if !retry, !bay.isOn {
                    Button("Enable Bay Mode") { showBaySetup = true }
                        .buttonStyle(.carvisSecondary)
                        .accessibilityIdentifier("bayModeOpenSetupFromCall")
                }
            }
        }
    }

    /// One action per Bay Mode state (V1 Start call, V2 Cancel, V7 Resume Bay Mode), surface-coloured on petrol.
    @ViewBuilder
    private var bayControls: some View {
        switch bay.state {
        case .standby:
            Button("Start call", action: bay.startCall)
                .buttonStyle(.carvisSecondary)
                .accessibilityIdentifier("bayModeStartCallFromCall")
        case .activating:
            Button("Cancel", action: bay.cancel)
                .buttonStyle(.carvisSecondary)
        case .paused:
            Button("Resume Bay Mode", action: bay.resume)
                .buttonStyle(.carvisSecondary)
                .accessibilityIdentifier("bayModeResumeFromCall")
        case .waiting:
            Button("End shift", action: bay.disable)
                .buttonStyle(.carvisSecondary)
        case .off, .inCall:
            EmptyView()
        }
    }

    private var endCall: some View {
        CallControl(title: "End call", asset: "IconEndCall", kind: .end, action: assistant.endConversation)
            .accessibilityIdentifier("carvisEndPhoneCall")
    }
}

/// One of the three round-rect call controls on the voice surface (Mute, Audio, End call).
/// "Not read to the end" over a readout that was stopped, and the unheard-warning highlight (ADR-0013 §4, A10). The
/// redesigned call screen (VC-6) replaces this with the Figma treatment.
private struct ReadoutNotice: View {
    let unheardWarning: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Not read to the end")
                .font(CarvisFont.detail)
                .foregroundStyle(CarvisColor.muted)
            if unheardWarning {
                Label("This answer has a warning you haven't heard. Read it below.", systemImage: "exclamationmark.triangle.fill")
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.warning)
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("carvisReadoutNotice")
    }
}

private struct CallControl: View {
    enum Kind { case plain, active, end }
    let title: String
    let asset: String
    let kind: Kind
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            CallControlLabel(title: title, asset: asset, kind: kind)
        }
        .buttonStyle(.plain)
    }
}

private struct CallControlLabel: View {
    let title: String
    let asset: String
    let kind: CallControl.Kind
    @Environment(\.isEnabled) private var isEnabled

    var body: some View {
        VStack(spacing: 3) {
            Image(asset)
                .renderingMode(.template)
                .accessibilityHidden(true)
            Text(title)
                .font(CarvisFont.ui(13, weight: .semibold, relativeTo: .footnote))
                .lineLimit(1)
                .minimumScaleFactor(0.8)
        }
        .foregroundStyle(kind == .plain ? CarvisColor.text : CarvisColor.white)
        .frame(maxWidth: .infinity, minHeight: CarvisMetrics.callControl)
        .background(background, in: Capsule())
        .opacity(isEnabled ? 1 : 0.5)
        .contentShape(Capsule())
    }

    private var background: Color {
        switch kind {
        case .plain: CarvisColor.surface2
        case .active: CarvisColor.text
        case .end: CarvisColor.red
        }
    }
}

/// "Audio": the system route picker, so the technician changes the route with Apple's own UI.
private struct AudioRouteControl: View {
    var body: some View {
        CallControlLabel(title: "Audio", asset: "IconAudio", kind: .plain)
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
