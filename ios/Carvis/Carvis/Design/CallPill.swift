import SwiftUI

/// One of the three call pills on the voice surface (Figma "Action / Mute", "Audio", "End call":
/// 57 points tall, fully rounded, a 21-point icon over a 13-point label).
/// Touch-down squeezes it firmly with a light tick; release springs back with a little life.
struct CallPill: View {
    enum Kind: Equatable {
        /// Paper pill (Mute, Audio).
        case plain
        /// Ink pill: a toggle that is on (Unmute).
        case active
        /// Red pill: End call.
        case end
        /// Petrol pill on paper: the one primary action (Talk).
        case primary
        /// White pill on petrol: the primary action on the voice surface.
        case primaryOnVoice
    }

    let title: String
    let asset: String
    /// An SF Symbol instead of the asset, for pills Figma has no glyph for (Type, Talk, Bay Mode).
    var systemImage: String?
    var kind: Kind = .plain
    /// Draws a slash through the icon (microphone off); animates in and out.
    var slashed = false
    /// The icon is the CARVIS Dial mark: the one symbol for talking to CARVIS (Talk, Reconnect).
    var dialMark = false
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            CallPillLabel(title: title, asset: asset, systemImage: systemImage, kind: kind, slashed: slashed,
                          dialMark: dialMark)
        }
        .buttonStyle(CallPillStyle(kind: kind))
    }
}

struct CallPillLabel: View {
    let title: String
    let asset: String
    var systemImage: String?
    var kind: CallPill.Kind = .plain
    var slashed = false
    var dialMark = false
    @Environment(\.callPillPressed) private var pressed
    @Environment(\.isEnabled) private var isEnabled
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        VStack(spacing: 3) {
            icon
                .frame(width: 21, height: 21)
                .overlay { PillSlash(progress: slashed ? 1 : 0, ink: foreground, under: background) }
                .rotationEffect(.degrees(kind == .end && pressed ? -14 : 0))
                .offset(y: pressed ? 1 : 0)
                .accessibilityHidden(true)
            Text(title)
                .font(CarvisFont.ui(13, weight: .semibold, relativeTo: .footnote))
                // Three pills share one row: the title stays on one line and caps at xxxLarge, so the
                // pill keeps its capsule shape at accessibility sizes.
                .lineLimit(1)
                .multilineTextAlignment(.center)
                .minimumScaleFactor(typeSize.isAccessibilitySize ? 0.6 : 0.8)
                .dynamicTypeSize(...DynamicTypeSize.xxxLarge)
                .contentTransition(.opacity)
        }
        .foregroundStyle(foreground)
        .frame(maxWidth: .infinity, minHeight: CarvisMetrics.callControl)
        .background(background, in: Capsule())
        .overlay { Capsule().fill(Color.black.opacity(pressed ? 0.08 : 0)) }
        .opacity(isEnabled ? 1 : 0.45)
        .contentShape(Capsule())
        .animation(.carvis(Choreography.step), value: slashed)
        .animation(.carvis(Choreography.step), value: kind)
    }

    @ViewBuilder
    private var icon: some View {
        if dialMark {
            CarvisDialMark(size: 23, live: true, tint: foreground)
        } else if let systemImage {
            Image(systemName: systemImage)
                .font(.system(size: 18, weight: .semibold))
        } else {
            Image(asset)
                .renderingMode(.template)
                .resizable()
                .scaledToFit()
        }
    }

    private var foreground: Color {
        switch kind {
        case .plain: CarvisColor.text
        case .primaryOnVoice: CarvisColor.petrol
        case .active, .end, .primary: CarvisColor.white
        }
    }

    private var background: Color {
        switch kind {
        case .plain: CarvisColor.surface2
        case .active: CarvisColor.text
        case .end: CarvisColor.red
        case .primary: CarvisColor.petrol
        case .primaryOnVoice: CarvisColor.white
        }
    }
}

/// Firm press, lively release, a light tick on touch-down.
struct CallPillStyle: ButtonStyle {
    var kind: CallPill.Kind = .plain
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func makeBody(configuration: Configuration) -> some View {
        let pressed = configuration.isPressed
        return PressedLabel(configuration: configuration)
            .scaleEffect(pressed && !reduceMotion ? Choreography.pressedScale : 1)
            .animation(pressed ? .carvis(Choreography.press) : .carvis(Choreography.release), value: pressed)
            .sensoryFeedback(.impact(weight: .light, intensity: 0.6), trigger: pressed) { _, new in new }
    }

    /// Hands the pressed state to a `CallPillLabel` inside, when there is one.
    private struct PressedLabel: View {
        let configuration: Configuration

        var body: some View {
            configuration.label
                .environment(\.callPillPressed, configuration.isPressed)
        }
    }
}

private struct CallPillPressedKey: EnvironmentKey {
    static let defaultValue = false
}

extension EnvironmentValues {
    var callPillPressed: Bool {
        get { self[CallPillPressedKey.self] }
        set { self[CallPillPressedKey.self] = newValue }
    }
}

/// The slash across a muted microphone: an ink line over a gap cut in the pill colour.
private struct PillSlash: View {
    var progress: Double
    let ink: Color
    let under: Color

    var body: some View {
        ZStack {
            SlashLine().trim(from: 0, to: progress).stroke(under, style: StrokeStyle(lineWidth: 4.5, lineCap: .round))
            SlashLine().trim(from: 0, to: progress).stroke(ink, style: StrokeStyle(lineWidth: 1.8, lineCap: .round))
        }
        .frame(width: 22, height: 22)
        .allowsHitTesting(false)
    }

    private struct SlashLine: Shape {
        func path(in rect: CGRect) -> Path {
            var path = Path()
            path.move(to: CGPoint(x: rect.minX + 2, y: rect.minY + 2))
            path.addLine(to: CGPoint(x: rect.maxX - 2, y: rect.maxY - 2))
            return path
        }
    }
}
