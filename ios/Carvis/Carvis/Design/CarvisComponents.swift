import SwiftUI

/// Shared building blocks of design system v2 (Figma pages 01, 03, 05–08, improved). Each is a plain view with real
/// state passed in; none fakes a status. The rules they carry, so screens don't have to:
/// - open layouts: rows, headers and type instead of boxes; a card only for an object you can tap or that moves;
/// - icons on buttons, rows and statuses, one weight;
/// - a press state on everything tappable, with a light haptic on touch-down;
/// - Reduce Motion turns movement into fades.

// MARK: Headers

/// The title at the top of a screen, with an optional one-line subtitle. Its title also drives the navigation bar's
/// collapsed title (`CarvisScreen`), so a pushed screen never shows the same title twice.
struct CarvisScreenHeader: View {
    let title: String
    var subtitle: String?

    var body: some View {
        VStack(alignment: .leading, spacing: CarvisSpace.xs) {
            Text(title)
                .font(CarvisType.display)
                .foregroundStyle(CarvisColor.text)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityAddTraits(.isHeader)
            if let subtitle, !subtitle.isEmpty {
                Text(subtitle)
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.bottom, CarvisSpace.xxs)
        .preference(key: CarvisHeaderTitleKey.self, value: title)
    }
}

/// A quiet section label above a group of rows ("Needs attention"). An optional trailing action ("See all").
struct CarvisSectionHeader: View {
    let title: String
    var actionTitle: String?
    var action: (() -> Void)?

    var body: some View {
        HStack(alignment: .firstTextBaseline) {
            Text(title)
                .font(CarvisType.label)
                .foregroundStyle(CarvisColor.muted)
                .accessibilityAddTraits(.isHeader)
            Spacer(minLength: CarvisSpace.s)
            if let actionTitle, let action {
                Button(actionTitle, action: action)
                    .buttonStyle(.carvisQuiet)
            }
        }
        .padding(.top, CarvisSpace.s)
    }
}

struct CarvisHeaderTitleKey: PreferenceKey {
    static let defaultValue: String? = nil
    static func reduce(value: inout String?, nextValue: () -> String?) {
        value = value ?? nextValue()
    }
}

// MARK: Status

/// The tone of a status: its colour and its icon.
enum CarvisStatusTone: Equatable {
    case positive, neutral, negative, warning

    var color: Color {
        switch self {
        case .positive: CarvisColor.green
        case .neutral: CarvisColor.muted
        case .negative: CarvisColor.red
        case .warning: CarvisColor.petrol   // attention, never amber (phase 4)
        }
    }

    /// Neutral statuses carry no icon: they are information, not a signal.
    var icon: String? {
        switch self {
        case .positive: CarvisIcon.confirmed
        case .neutral: nil
        case .negative: CarvisIcon.error
        case .warning: CarvisIcon.attention
        }
    }
}

/// A short status line with its tone's icon ("Vehicle confirmed"). Changes animate in place.
struct CarvisStatusLine: View {
    let text: String
    var tone: CarvisStatusTone = .positive

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            if let icon = tone.icon {
                Image(systemName: icon)
                    .font(.system(size: 12, weight: .semibold))
                    .accessibilityHidden(true)
            }
            Text(text)
                .font(CarvisType.label)
                .fixedSize(horizontal: false, vertical: true)
        }
        .foregroundStyle(tone.color)
        .carvisStatusChange(text)
    }
}

/// A compact status chip (job and invitation states): icon and one or two words on a soft tint.
struct CarvisStatusChip: View {
    let text: String
    var icon: String?
    var tone: CarvisStatusTone = .neutral
    /// The glyph keeps pace with the caption (G11), capped at about accessibility 2.
    @ScaledMetric(relativeTo: .caption) private var glyph: CGFloat = 11

    var body: some View {
        HStack(spacing: 5) {
            if let symbol = icon ?? tone.icon {
                Image(systemName: symbol)
                    .font(.system(size: min(glyph, 22), weight: .semibold))
                    .contentTransition(.symbolEffect(.replace))
                    .accessibilityHidden(true)
            }
            Text(text)
                .font(CarvisType.caption)
                .lineLimit(1)
        }
        .foregroundStyle(tone == .neutral ? CarvisColor.text : tone.color)
        .padding(.horizontal, 9)
        .padding(.vertical, 5)
        .background((tone == .neutral ? CarvisColor.surface2 : tone.color.opacity(0.12)), in: Capsule())
        .carvisStatusChange(text)
        .accessibilityElement(children: .combine)
    }
}

// MARK: Cards and rows

/// An information block: title, optional detail and status, optional icon and accessory. v2 draws it open, on a soft
/// surface with no outline, so a stack of them reads as content, not as boxes inside boxes.
struct CarvisCard<Accessory: View>: View {
    let title: String
    var detail: String?
    var status: String?
    var tone: CarvisStatusTone = .positive
    var icon: String?
    @ViewBuilder var accessory: () -> Accessory

    var body: some View {
        HStack(alignment: .top, spacing: CarvisSpace.s) {
            if let icon {
                CarvisIconBadge(symbol: icon)
            }
            VStack(alignment: .leading, spacing: 5) {
                Text(title)
                    .font(CarvisType.headline)
                    .foregroundStyle(CarvisColor.text)
                    .fixedSize(horizontal: false, vertical: true)
                if let detail, !detail.isEmpty {
                    Text(detail)
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let status {
                    CarvisStatusLine(text: status, tone: tone)
                        .padding(.top, 2)
                }
            }
            Spacer(minLength: 0)
            accessory()
        }
        .padding(CarvisSpace.m)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous))
        .accessibilityElement(children: .combine)
    }
}

extension CarvisCard where Accessory == EmptyView {
    init(title: String, detail: String? = nil, status: String? = nil, tone: CarvisStatusTone = .positive,
         icon: String? = nil) {
        self.init(title: title, detail: detail, status: status, tone: tone, icon: icon) { EmptyView() }
    }
}

/// A tappable object (a vehicle, a job): a surface card whose content you supply. Use it inside a Button or
/// NavigationLink with `.buttonStyle(.carvisObject)` for the press state.
struct CarvisObjectCard<Content: View>: View {
    @ViewBuilder var content: () -> Content

    var body: some View {
        content()
            .padding(CarvisSpace.m)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous))
            .contentShape(RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous))
    }
}

/// What sits at the trailing end of a row.
enum CarvisRowAccessory: Equatable {
    case none
    /// Opens something: a chevron.
    case chevron
    /// A short value ("2 open").
    case value(String)
    /// A selected option: a check.
    case selected(Bool)
    /// An outbound action (share, open elsewhere).
    case external
}

/// An open list row: icon, title, optional detail and an accessory, with a hairline under it. No box. Put it in a
/// Button or NavigationLink with `.buttonStyle(.carvisRow)` for the press highlight.
struct CarvisRow: View {
    var icon: String?
    let title: String
    var detail: String?
    var status: String?
    var tone: CarvisStatusTone = .positive
    var accessory: CarvisRowAccessory = .none
    var divider = true
    var titleColor: Color = CarvisColor.text
    /// Row glyphs grow with the title (G11), capped near accessibility 2.
    @ScaledMetric(relativeTo: .headline) private var glyph: CGFloat = 19
    @Environment(\.dynamicTypeSize) private var typeSize

    /// At accessibility sizes a trailing value moves under the title, so neither breaks mid-word.
    private var stackedValue: String? {
        if typeSize.isAccessibilitySize, case .value(let text) = accessory { return text }
        return nil
    }

    var body: some View {
        HStack(alignment: .center, spacing: CarvisSpace.m) {
            if let icon {
                Image(systemName: icon)
                    .font(.system(size: min(glyph, 34), weight: .regular))
                    .foregroundStyle(titleColor == CarvisColor.text ? CarvisColor.muted : titleColor)
                    .frame(width: max(26, min(glyph, 34) * 1.35))
                    .accessibilityHidden(true)
            }
            VStack(alignment: .leading, spacing: 3) {
                Text(title)
                    .font(CarvisType.headline)
                    .foregroundStyle(titleColor)
                    .fixedSize(horizontal: false, vertical: true)
                if let detail, !detail.isEmpty {
                    Text(detail)
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let status {
                    CarvisStatusLine(text: status, tone: tone)
                }
                if let stackedValue {
                    Text(stackedValue)
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.muted)
                }
            }
            Spacer(minLength: CarvisSpace.xs)
            if stackedValue == nil { accessoryView }
        }
        .padding(.vertical, 13)
        .frame(minHeight: 56)
        .contentShape(Rectangle())
        .overlay(alignment: .bottom) {
            if divider {
                Rectangle()
                    .fill(CarvisColor.line.opacity(0.7))
                    .frame(height: 0.5)
                    .padding(.leading, icon == nil ? 0 : 42)
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(isSelected ? .isSelected : [])
    }

    private var isSelected: Bool {
        if case .selected(true) = accessory { return true }
        return false
    }

    @ViewBuilder
    private var accessoryView: some View {
        switch accessory {
        case .none:
            EmptyView()
        case .chevron:
            Image(systemName: CarvisIcon.chevron)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(CarvisColor.muted.opacity(0.7))
                .accessibilityHidden(true)
        case .value(let text):
            Text(text)
                .font(CarvisType.detail)
                .foregroundStyle(CarvisColor.muted)
        case .selected(let on):
            Image(systemName: on ? "checkmark.circle.fill" : "circle")
                .font(.system(size: 22, weight: .regular))
                .foregroundStyle(on ? CarvisColor.petrol : CarvisColor.line)
                .contentTransition(.symbolEffect(.replace))
                .accessibilityHidden(true)
        case .external:
            Image(systemName: "arrow.up.right")
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(CarvisColor.muted.opacity(0.7))
                .accessibilityHidden(true)
        }
    }
}

/// An icon in a soft round badge: the lead of a card or a state.
struct CarvisIconBadge: View {
    let symbol: String
    var size: CGFloat = 36
    var tint: Color = CarvisColor.text
    var fill: Color = CarvisColor.surface2

    var body: some View {
        Group {
            if symbol == CarvisIcon.talk {
                CarvisDialMark(size: size * 0.6)
            } else {
                Image(systemName: symbol)
                    .font(.system(size: size * 0.45, weight: .regular))
            }
        }
        .foregroundStyle(tint)
        .frame(width: size, height: size)
        .background(fill, in: Circle())
        .accessibilityHidden(true)
    }
}

/// The initials avatar (Figma 32:421). People are shown by name where one exists, else the email's local part;
/// a name is never invented.
struct CarvisAvatar: View {
    let name: String?
    var size: CGFloat = 44
    /// Grows with the name beside it (G11), capped so the circle never crowds its row.
    @ScaledMetric(relativeTo: .body) private var scale: CGFloat = 1

    var body: some View {
        let size = self.size * min(max(scale, 1), 1.6)
        let initials = PersonName.initials(name)
        Group {
            if initials == "·" {
                Image(systemName: "person.fill").font(.system(size: size * 0.4, weight: .medium))
            } else {
                // Fixed to the circle: initials never grow past it (the name beside them carries Dynamic Type).
                Text(initials).font(.system(size: size * 0.36, weight: .semibold))
                    .lineLimit(1)
                    .minimumScaleFactor(0.6)
            }
        }
            .foregroundStyle(CarvisColor.text)
            .frame(width: size, height: size)
            .background(CarvisColor.surface2, in: Circle())
            .accessibilityHidden(true)
    }
}

// MARK: Buttons

/// Primary (petrol pill), secondary (filled surface pill), quiet (text with icon) and destructive. Each presses in
/// with a light haptic on touch-down; titles may carry an icon through `Label`.
struct CarvisButtonStyle: ButtonStyle {
    enum Kind { case primary, secondary, quiet, quietDestructive, destructive, onVoice }
    private var quiet: Bool { kind == .quiet || kind == .quietDestructive }
    var kind: Kind = .primary
    /// Full width (the default for primary and secondary); quiet buttons hug their content.
    var expands: Bool?

    @Environment(\.isEnabled) private var isEnabled
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func makeBody(configuration: Configuration) -> some View {
        let pressed = configuration.isPressed
        let wide = expands ?? (!quiet)
        return configuration.label
            .labelStyle(CarvisButtonLabelStyle())
            .font(quiet ? CarvisType.label : CarvisType.button)
            .multilineTextAlignment(.center)
            .foregroundStyle(foreground)
            .frame(maxWidth: wide ? .infinity : nil, minHeight: quiet ? 44 : CarvisMetrics.control)
            .padding(.horizontal, quiet ? 4 : 20)
            .background {
                if !quiet {
                    Capsule().fill(background)
                }
            }
            .contentShape(Capsule())
            .scaleEffect(pressed && !reduceMotion && !quiet ? Choreography.pressedButtonScale : 1)
            .opacity(isEnabled ? (pressed ? (quiet ? 0.5 : 0.88) : 1) : 0.4)
            .animation(pressed ? .carvisPress : .carvisRelease, value: pressed)
            .sensoryFeedback(.impact(flexibility: .soft, intensity: 0.55), trigger: pressed) { _, new in new }
    }

    private var foreground: Color {
        switch kind {
        case .primary, .destructive: CarvisColor.white
        case .secondary: CarvisColor.text
        case .quiet: CarvisColor.muted
        case .quietDestructive: CarvisColor.red
        case .onVoice: CarvisColor.petrol
        }
    }

    private var background: Color {
        switch kind {
        case .primary: CarvisColor.petrol
        case .secondary: CarvisColor.surface2
        case .quiet, .quietDestructive: .clear
        case .destructive: CarvisColor.red
        case .onVoice: CarvisColor.surface
        }
    }
}

/// Icon then title, the icon a step lighter, with consistent spacing.
struct CarvisButtonLabelStyle: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 8) {
            configuration.icon
                .font(.system(size: 16, weight: .semibold))
                .imageScale(.medium)
            configuration.title
        }
    }
}

extension ButtonStyle where Self == CarvisButtonStyle {
    static var carvisPrimary: CarvisButtonStyle { CarvisButtonStyle(kind: .primary) }
    static var carvisSecondary: CarvisButtonStyle { CarvisButtonStyle(kind: .secondary) }
    static var carvisQuiet: CarvisButtonStyle { CarvisButtonStyle(kind: .quiet) }
    static var carvisDestructive: CarvisButtonStyle { CarvisButtonStyle(kind: .destructive) }
    /// A text-only destructive action, set apart at the end of a screen; it always asks first.
    static var carvisQuietDestructive: CarvisButtonStyle { CarvisButtonStyle(kind: .quietDestructive) }
    /// A light pill on the petrol voice surface.
    static var carvisOnVoice: CarvisButtonStyle { CarvisButtonStyle(kind: .onVoice) }
}

/// The press state of a row: a soft highlight behind it and a light haptic.
struct CarvisRowButtonStyle: ButtonStyle {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func makeBody(configuration: Configuration) -> some View {
        let pressed = configuration.isPressed
        return configuration.label
            .background {
                RoundedRectangle(cornerRadius: CarvisRadius.small, style: .continuous)
                    .fill(CarvisColor.surface2.opacity(pressed ? 0.9 : 0))
                    .padding(.horizontal, -10)
            }
            .scaleEffect(pressed && !reduceMotion ? Choreography.pressedRowScale : 1)
            .animation(pressed ? .carvisPress : .carvisRelease, value: pressed)
            .sensoryFeedback(.selection, trigger: pressed) { _, new in new }
    }
}

/// The press state of a tappable object card: it presses in and dims slightly.
struct CarvisObjectButtonStyle: ButtonStyle {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func makeBody(configuration: Configuration) -> some View {
        let pressed = configuration.isPressed
        return configuration.label
            .scaleEffect(pressed && !reduceMotion ? Choreography.pressedButtonScale : 1)
            .brightness(pressed ? -0.025 : 0)
            .animation(pressed ? .carvisPress : .carvisRelease, value: pressed)
            .sensoryFeedback(.impact(flexibility: .soft, intensity: 0.5), trigger: pressed) { _, new in new }
    }
}

extension ButtonStyle where Self == CarvisRowButtonStyle {
    static var carvisRow: CarvisRowButtonStyle { CarvisRowButtonStyle() }
}

extension ButtonStyle where Self == CarvisObjectButtonStyle {
    static var carvisObject: CarvisObjectButtonStyle { CarvisObjectButtonStyle() }
}

// MARK: Fields

private struct CarvisField: ViewModifier {
    var focused: Bool

    func body(content: Content) -> some View {
        content
            .padding(.horizontal, CarvisSpace.m)
            .frame(minHeight: CarvisMetrics.control)
            .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisRadius.small, style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: CarvisRadius.small, style: .continuous)
                    .strokeBorder(focused ? CarvisColor.petrol : CarvisColor.line.opacity(0), lineWidth: 1.5)
            }
            .animation(.carvisStatus, value: focused)
    }
}

extension View {
    /// A text field's surface: filled, no box line, a petrol ring while focused.
    func carvisField(focused: Bool = false) -> some View {
        modifier(CarvisField(focused: focused))
    }
}

// MARK: Footer

/// "Simulated data · Not for repair": a safety label, shown once on every synthetic surface, quietly, in the footer.
/// Never remove it where simulated data shows.
struct SimulatedDataLabel: View {
    var onVoiceSurface = false
    var text = "Simulated data · Not for repair"

    var body: some View {
        // Secondary, so it stays one compact line: its type stops growing at xxLarge and shrinks a little if it must.
        // It is short, so it stays legible, and VoiceOver reads it in full (G5).
        Text(text)
            .font(CarvisType.caption)
            .foregroundStyle(onVoiceSurface ? CarvisColor.onVoice.opacity(0.85) : CarvisColor.muted)
            .lineLimit(1)
            .minimumScaleFactor(0.8)
            .dynamicTypeSize(...DynamicTypeSize.xxLarge)
            .multilineTextAlignment(.center)
            .frame(maxWidth: .infinity)
    }
}

extension View {
    /// Content never smears under the status bar or the navigation bar (G4): the top edge is solid paper, with a
    /// hairline under a pushed screen's bar once content scrolls beneath it.
    func carvisSolidTopEdge(_ color: Color = CarvisColor.background) -> some View {
        modifier(SolidTopEdge(color: color))
    }
}

private struct SolidTopEdge: ViewModifier {
    let color: Color

    func body(content: Content) -> some View {
        let solid = content
            .toolbarBackground(color, for: .navigationBar)
            .toolbarBackground(.visible, for: .navigationBar)
            // The status bar's band on screens with a hidden navigation bar: a zero-height strip whose fill reaches up
            // under the status bar.
            .overlay(alignment: .top) {
                Color.clear
                    .frame(height: 0)
                    .background(color.ignoresSafeArea(edges: .top))
                    .allowsHitTesting(false)
            }
        if #available(iOS 26, *) {
            solid.scrollEdgeEffectStyle(.hard, for: .top)
        } else {
            solid
        }
    }
}

// MARK: Screen

/// Standard screen container: warm paper, the side inset, scrolling content, and the simulated-data footer when
/// it applies. On a pushed screen the header's title appears in the navigation bar only once the header has scrolled
/// away (a large title that collapses), so the title never shows twice; the back button is the system's.
struct CarvisScreen<Content: View>: View {
    var simulated = false
    /// Bumping it scrolls back to the top (a screen coming back to show what changed).
    var scrollTop = 0
    @ViewBuilder var content: () -> Content
    @State private var headerTitle: String?
    @State private var collapsed = false
    @Environment(\.carvisBarInset) private var barInset

    var body: some View {
        ScrollViewReader { reader in
        ScrollView {
            Color.clear.frame(height: 0).id("carvisScreenTop")
            VStack(alignment: .leading, spacing: CarvisMetrics.gap) {
                content()
            }
            .padding(.horizontal, CarvisMetrics.inset)
            .padding(.top, 8)
            .padding(.bottom, 28)
            .frame(maxWidth: 640, alignment: .leading)
            .frame(maxWidth: .infinity)
        }
        .onChange(of: scrollTop) { _, _ in
            withAnimation(.carvisCard) { reader.scrollTo("carvisScreenTop", anchor: .top) }
        }
        }
        .scrollDismissesKeyboard(.interactively)
        .background(CarvisColor.background.ignoresSafeArea())
        .carvisSolidTopEdge()
        .onPreferenceChange(CarvisHeaderTitleKey.self) { headerTitle = $0 }
        .modifier(CollapsedTitle(title: headerTitle, collapsed: $collapsed))
        .background(TabRootReach())
        .safeAreaInset(edge: .bottom, spacing: 0) {
            VStack(spacing: 0) {
                if simulated {
                    // The label sits on a solid band with a hairline, like a bar: content ends cleanly at its edge and
                    // never shows half-faded under the words (G7).
                    SimulatedDataLabel(text: "Simulated workspace · Not for repair")
                        .padding(.top, 9)
                        .padding(.bottom, 7)
                        .frame(maxWidth: .infinity)
                        .background(CarvisColor.background)
                        .overlay(alignment: .top) {
                            Rectangle().fill(CarvisColor.line.opacity(0.5)).frame(height: 0.5)
                        }
                }
                // Solid under the mini call bar and the tab bar too, so no row shows around or behind them.
                CarvisColor.background.frame(height: barInset)
            }
        }
    }
}

/// Shows the header's title in the navigation bar once the header has scrolled under it (iOS 18; earlier systems
/// keep the bar's title empty, so the title still shows once).
private struct CollapsedTitle: ViewModifier {
    let title: String?
    @Binding var collapsed: Bool

    func body(content: Content) -> some View {
        if #available(iOS 18, *) {
            content
                .onScrollGeometryChange(for: Bool.self) { geometry in
                    geometry.contentOffset.y + geometry.contentInsets.top > 46
                } action: { _, new in
                    withAnimation(.easeOut(duration: 0.18)) { collapsed = new }
                }
                .toolbar {
                    ToolbarItem(placement: .principal) {
                        Text(title ?? "")
                            .font(CarvisFont.ui(16, weight: .semibold, relativeTo: .headline))
                            .foregroundStyle(CarvisColor.text)
                            .lineLimit(1)
                            .opacity(collapsed ? 1 : 0)
                            .offset(y: collapsed ? 0 : 6)
                            .accessibilityHidden(!collapsed)
                    }
                }
        } else {
            content.toolbar {
                ToolbarItem(placement: .principal) { Text("") }
            }
        }
    }
}

// MARK: States

/// Loading, empty, offline and error, designed: an icon, one short title, one calm line, one action.
struct CarvisStateView: View {
    enum Kind: Equatable { case empty, offline, error, unavailable }
    var kind: Kind = .empty
    let title: String
    var message: String?
    var icon: String?
    var actionTitle: String?
    var actionIcon: String?
    var action: (() -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: CarvisSpace.s) {
            CarvisIconBadge(symbol: icon ?? defaultIcon, size: 44, tint: tint)
            Text(title)
                .font(CarvisType.title3)
                .foregroundStyle(CarvisColor.text)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityAddTraits(.isHeader)
            // Offline says it in the title; the reason is not repeated underneath.
            if let message, !message.isEmpty, kind != .offline {
                Text(message)
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let actionTitle, let action {
                Button(action: action) {
                    if actionIcon == CarvisIcon.talk {
                        DialMarkLabel(title: actionTitle)
                    } else {
                        Label(actionTitle, systemImage: actionIcon ?? defaultActionIcon)
                    }
                }
                .buttonStyle(.carvisPrimary)
                .padding(.top, CarvisSpace.xs)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, CarvisSpace.l)
        .accessibilityElement(children: .contain)
        .carvisArrival()
    }

    private var defaultIcon: String {
        switch kind {
        case .empty: CarvisIcon.empty
        case .offline: CarvisIcon.offline
        case .error: CarvisIcon.error
        case .unavailable: CarvisIcon.unavailable
        }
    }

    private var defaultActionIcon: String {
        switch kind {
        case .offline, .error: CarvisIcon.retry
        case .empty, .unavailable: CarvisIcon.forward
        }
    }

    private var tint: Color {
        switch kind {
        case .error: CarvisColor.red
        default: CarvisColor.text
        }
    }
}

/// Placeholder rows while a list loads: the shapes of what is coming, with a shimmer.
struct CarvisSkeleton: View {
    var rows = 3
    var label = "Loading"

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(0..<rows, id: \.self) { index in
                HStack(spacing: CarvisSpace.m) {
                    Circle().fill(CarvisColor.surface2).frame(width: 26, height: 26)
                    VStack(alignment: .leading, spacing: 7) {
                        Capsule().fill(CarvisColor.surface2)
                            .frame(width: index.isMultiple(of: 2) ? 190 : 150, height: 12)
                        Capsule().fill(CarvisColor.surface2.opacity(0.7))
                            .frame(width: index.isMultiple(of: 2) ? 120 : 170, height: 10)
                    }
                    Spacer()
                }
                .padding(.vertical, 15)
            }
        }
        .carvisShimmer()
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label)
    }
}

/// An honest unavailable or empty state (the v1 API, kept for every screen): what is missing, why, and the one
/// action that helps. Drawn as `CarvisStateView`.
struct CarvisUnavailableView: View {
    let title: String
    let message: String
    var actionTitle: String?
    var kind: CarvisStateView.Kind = .unavailable
    var action: (() -> Void)?

    var body: some View {
        CarvisStateView(kind: kind, title: title, message: message, actionTitle: actionTitle, action: action)
    }
}

/// A screen that must stay a sheet (it can arrive over any screen, from a link) wrapped in its own stack with Close.
struct CarvisSheetStack<Content: View>: View {
    @ViewBuilder var content: () -> Content
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            content()
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Close") { dismiss() }
                    }
                }
        }
    }
}
