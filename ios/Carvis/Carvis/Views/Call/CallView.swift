import AVKit
import SwiftUI

/// The Call destination (Figma 16:286, 32:644, V1–V8): the signature dial, the state in words, and
/// the call controls. It drives the existing conversation coordinator unchanged; the dial state comes
/// only from the coordinator's real state (`DialState.from`).
struct CallView: View {
    @Environment(CarvisConversationCoordinator.self) private var assistant
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        let state = dialState
        let dark = state.usesVoiceSurface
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
            controls(for: state)
                .padding(.bottom, 12)
        }
        .padding(.horizontal, CarvisMetrics.inset)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background((dark ? CarvisColor.petrol : CarvisColor.background).ignoresSafeArea())
        .animation(.easeInOut(duration: DialMotion.radialDuration), value: dark)
        .sensoryFeedback(trigger: state) { old, new in
            CarvisCue.forTransition(from: old, to: new).map { cue in
                switch cue.haptic {
                case .selection: .selection
                case .success: .success
                case .error: .error
                }
            }
        }
    }

    // MARK: State

    /// The coordinator's machine phase plus, in a call, what the Vapi agent reports.
    private var dialState: DialState {
        let call = assistant.phoneCallState
        if !assistant.isInConversation, case .failed(let reason) = call {
            return .unavailable(reason)
        }
        let activity: DialState.CallActivity = switch call {
        case .listening: .listening
        case .speaking: .speaking
        case .failed(let reason): .failed(reason)
        default: .connecting
        }
        return DialState.from(phase: assistant.conversationPhase, activity: activity)
    }

    private var dialSize: CGFloat {
        typeSize.isAccessibilitySize ? 150 : CarvisMetrics.dial
    }

    // MARK: Parts

    private func header(ink: Color) -> some View {
        VStack(alignment: .leading, spacing: 14) {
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
        switch state {
        case .listening, .checking, .speaking, .waiting:
            HStack(spacing: 7) {
                CallControl(title: "Mute", asset: "IconMic", kind: .plain, action: {})
                    .disabled(true)
                    .accessibilityHint("Muting during a call is not available in this build.")
                AudioRouteControl()
                CallControl(title: "End call", asset: "IconEndCall", kind: .end, action: assistant.endConversation)
                    .accessibilityIdentifier("carvisEndPhoneCall")
            }
        case .activating, .ending:
            Button("Cancel", action: assistant.endConversation)
                .buttonStyle(CarvisButtonStyle(kind: .secondary))
                .disabled(state == .ending)
        case .ready, .standby, .paused, .unavailable:
            VStack(spacing: CarvisMetrics.tightGap) {
                Button {
                    assistant.startPhoneConversation()
                } label: {
                    Label(state.isRetry ? "Retry" : "Start call", systemImage: "phone")
                }
                .buttonStyle(.carvisPrimary)
                .accessibilityIdentifier("carvisPhoneCallAction")
            }
        }
    }
}

private extension DialState {
    var isRetry: Bool { if case .unavailable = self { true } else { false } }
}

/// One of the three round-rect call controls on the voice surface (Mute, Audio, End call).
private struct CallControl: View {
    enum Kind { case plain, end }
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
        .foregroundStyle(kind == .end ? CarvisColor.white : CarvisColor.text)
        .frame(maxWidth: .infinity, minHeight: CarvisMetrics.callControl)
        .background(kind == .end ? CarvisColor.red : CarvisColor.surface2, in: Capsule())
        .opacity(isEnabled ? 1 : 0.5)
        .contentShape(Capsule())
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
