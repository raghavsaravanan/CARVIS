import SwiftUI

/// What the mini live-call bar shows: the call's dial state and its words, and whether the microphone is off.
struct LiveCallBarModel: Equatable {
    var state: DialState
    var title: String
    var detail: String?
    var muted: Bool
    /// Mute is offered only once the call is live (`CallControls.inCall`); End call always is.
    var canMute = true
}

/// The mini live-call bar (design system v2): while a call is live and another tab is showing, a petrol bar rides
/// above the tab bar with a tiny live dial, the call's state and Mute and End call. Tapping it returns to the call.
/// It rises in with a spring; Reduce Motion fades it.
struct MiniCallBar: View {
    let model: LiveCallBarModel
    /// The live level for the tiny dial (the Design Lab's simulated voices); nil follows the dial state alone.
    var levelSource: ((Date) -> Double)?
    let open: () -> Void
    let toggleMute: () -> Void
    let end: () -> Void
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        HStack(spacing: 12) {
            Button(action: open) {
                HStack(spacing: 12) {
                    CarvisDial(state: model.muted ? .muted : model.state, tint: CarvisColor.onVoice, size: 40,
                               levelSource: levelSource, glyph: true)
                        .frame(width: 40, height: 40)
                        .dialFlightSlot(.mini)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(model.muted ? "Muted" : model.title)
                            .font(CarvisFont.heading(17, relativeTo: .headline))
                            .foregroundStyle(CarvisColor.onVoice)
                            .contentTransition(.opacity)
                            .lineLimit(1)
                        if let detail = model.detail, !typeSize.isAccessibilitySize {
                            Text(detail)
                                .font(CarvisType.caption)
                                .foregroundStyle(CarvisColor.onVoice.opacity(0.75))
                                .lineLimit(1)
                        }
                    }
                    .animation(.carvisStatus, value: model)
                    Spacer(minLength: 4)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Call in progress. \(model.muted ? "Muted" : model.title)")
            .accessibilityHint("Returns to the call")
            .accessibilityIdentifier("carvisMiniCallBar")

            if model.canMute {
                round(symbol: model.muted ? CarvisIcon.muted : CarvisIcon.microphone,
                      fill: model.muted ? CarvisColor.onVoice : CarvisColor.onVoice.opacity(0.14),
                      ink: model.muted ? CarvisColor.petrol : CarvisColor.onVoice, action: toggleMute)
                    .accessibilityLabel(model.muted ? "Unmute" : "Mute")
                    .transition(.scale.combined(with: .opacity))
            }
            round(symbol: CarvisIcon.endCall, fill: CarvisColor.red, ink: CarvisColor.onVoice, action: end)
                .accessibilityLabel("End call")
                .accessibilityIdentifier("carvisMiniEndCall")
        }
        .padding(.leading, 12)
        .padding(.trailing, 8)
        .padding(.vertical, 8)
        .background(CarvisColor.petrol, in: RoundedRectangle(cornerRadius: 22, style: .continuous))
        .shadow(color: .black.opacity(0.16), radius: 14, y: 6)
        .padding(.horizontal, 10)
        .padding(.bottom, 6)
        .accessibilityElement(children: .contain)
    }

    private func round(symbol: String, fill: Color, ink: Color, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: symbol)
                .font(.system(size: 17, weight: .semibold))
                .foregroundStyle(ink)
                .contentTransition(.symbolEffect(.replace))
                .frame(width: 44, height: 44)
                .background(fill, in: Circle())
        }
        .buttonStyle(.carvisObject)
    }
}
