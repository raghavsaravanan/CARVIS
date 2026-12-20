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
    @Environment(\.carvisBarInset) private var barInset
    @State private var showBaySetup = false
    @State private var typing = false

    var body: some View {
        let bayState = bayDialState
        let state = bayState ?? assistant.callDialState
        let dark = bayState != nil || state.usesVoiceSurface
        let ink = dark ? CarvisColor.onVoice : CarvisColor.text
        VStack(spacing: 0) {
            header(ink: ink)
            Spacer(minLength: 12)
            CarvisDial(state: state, tint: ink, size: dialSize)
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
        .padding(.bottom, barInset)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background((dark ? CarvisColor.petrol : CarvisColor.background).ignoresSafeArea())
        .animation(.easeInOut(duration: DialMotion.radialDuration), value: dark)
        // Pushed screens (Figma draws Type a question and Bay Mode setup as pushes in the tab's stack).
        .navigationDestination(isPresented: $typing) {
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
        .task { await answers?.loadVehicle() }
        .navigationDestination(isPresented: $showBaySetup) { BayModeSetupSheet().environment(bay) }
        #if DEBUG
        .onAppear {
            if LabScreens.wants("ask") { typing = true }
            if LabScreens.wants("baysetup") { showBaySetup = true }
        }
        #endif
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
            // Signed in, the confirmed vehicle of the workspace's Garage; in the local mode, the local profile's.
            if let confirmed = answers?.vehicle {
                Text(confirmed.title)
                    .font(CarvisFont.heading(22, relativeTo: .title2))
                    .foregroundStyle(ink)
            } else if let vehicle = assistant.vehicle {
                Text(vehicle.displayName)
                    .font(CarvisFont.heading(22, relativeTo: .title2))
                    .foregroundStyle(ink)
            } else if answers?.garage.loaded == false {
                Text(" ")
                    .font(CarvisFont.ui(14, weight: .medium))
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
        CallPill(title: "End call", asset: "IconEndCall", kind: .end, action: assistant.endConversation)
            .accessibilityIdentifier("carvisEndPhoneCall")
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
