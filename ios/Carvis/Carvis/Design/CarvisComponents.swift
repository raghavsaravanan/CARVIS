import SwiftUI

/// Shared building blocks of the approved design (Figma pages 01, 05–08). Each is a plain view with
/// real state passed in; none fakes a status.

/// Title and subtitle at the top of a screen ("Ready for work" / "Bay Mode on · Headset connected").
struct CarvisScreenHeader: View {
    let title: String
    var subtitle: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(CarvisFont.screenTitle)
                .foregroundStyle(CarvisColor.text)
                .accessibilityAddTraits(.isHeader)
            if let subtitle {
                Text(subtitle)
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// The tone of a short status line under a card's text.
enum CarvisStatusTone {
    case positive, neutral, negative, warning

    var color: Color {
        switch self {
        case .positive: CarvisColor.green
        case .neutral: CarvisColor.muted
        case .negative: CarvisColor.red
        case .warning: CarvisColor.warning
        }
    }
}

/// A white card with a title, optional detail and an optional status line ("Saved", "Needs review").
struct CarvisCard<Accessory: View>: View {
    let title: String
    var detail: String?
    var status: String?
    var tone: CarvisStatusTone = .positive
    @ViewBuilder var accessory: () -> Accessory

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text(title)
                    .font(CarvisFont.cardTitle)
                    .foregroundStyle(CarvisColor.text)
                if let detail {
                    Text(detail)
                        .font(CarvisFont.detail)
                        .foregroundStyle(CarvisColor.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let status {
                    Text(status)
                        .font(CarvisFont.caption)
                        .foregroundStyle(tone.color)
                }
            }
            Spacer(minLength: 0)
            accessory()
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous)
            .strokeBorder(CarvisColor.line, lineWidth: 1))
        .accessibilityElement(children: .combine)
    }
}

extension CarvisCard where Accessory == EmptyView {
    init(title: String, detail: String? = nil, status: String? = nil, tone: CarvisStatusTone = .positive) {
        self.init(title: title, detail: detail, status: status, tone: tone) { EmptyView() }
    }
}

/// Primary (petrol fill) and secondary (outlined surface) actions, at least 54 pt tall.
struct CarvisButtonStyle: ButtonStyle {
    enum Kind { case primary, secondary, destructive }
    var kind: Kind = .primary

    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(CarvisFont.button)
            .multilineTextAlignment(.center)
            .foregroundStyle(foreground)
            .frame(maxWidth: .infinity, minHeight: CarvisMetrics.control)
            .padding(.horizontal, 12)
            .background(background, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
            .overlay {
                if kind == .secondary {
                    RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous)
                        .strokeBorder(CarvisColor.line, lineWidth: 1)
                }
            }
            .opacity(isEnabled ? (configuration.isPressed ? 0.82 : 1) : 0.45)
            .contentShape(Rectangle())
    }

    private var foreground: Color {
        switch kind {
        case .primary, .destructive: CarvisColor.white
        case .secondary: CarvisColor.text
        }
    }

    private var background: Color {
        switch kind {
        case .primary: CarvisColor.petrol
        case .secondary: CarvisColor.surface
        case .destructive: CarvisColor.red
        }
    }
}

extension ButtonStyle where Self == CarvisButtonStyle {
    static var carvisPrimary: CarvisButtonStyle { CarvisButtonStyle(kind: .primary) }
    static var carvisSecondary: CarvisButtonStyle { CarvisButtonStyle(kind: .secondary) }
    static var carvisDestructive: CarvisButtonStyle { CarvisButtonStyle(kind: .destructive) }
}

/// "Simulated data · Not for repair": shown on every synthetic (Stage S) surface, including the call.
struct SimulatedDataLabel: View {
    var onVoiceSurface = false
    var text = "Simulated data · Not for repair"

    var body: some View {
        Text(text)
            .font(CarvisFont.detail)
            .foregroundStyle(onVoiceSurface ? CarvisColor.onVoice : CarvisColor.muted)
            .multilineTextAlignment(.center)
            .frame(maxWidth: .infinity)
    }
}

/// An honest unavailable or empty state: what is missing, why, and the one action that helps (if any).
struct CarvisUnavailableView: View {
    let title: String
    let message: String
    var actionTitle: String?
    var action: (() -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: CarvisMetrics.gap) {
            CarvisCard(title: title, detail: message)
            if let actionTitle, let action {
                Button(actionTitle, action: action)
                    .buttonStyle(.carvisPrimary)
            }
        }
    }
}

/// Standard screen container: warm paper background, 22 pt side inset, scrolling content.
struct CarvisScreen<Content: View>: View {
    var simulated = false
    @ViewBuilder var content: () -> Content

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: CarvisMetrics.gap) {
                content()
            }
            .padding(.horizontal, CarvisMetrics.inset)
            .padding(.top, 12)
            .padding(.bottom, 24)
        }
        .background(CarvisColor.background.ignoresSafeArea())
        .safeAreaInset(edge: .bottom) {
            if simulated {
                SimulatedDataLabel(text: "Simulated workspace · Not for repair")
                    .padding(.vertical, 8)
                    .background(CarvisColor.background)
            }
        }
    }
}
