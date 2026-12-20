import SwiftUI

/// A live call as the shell sees it: what the mini bar shows and its two actions.
struct ShellCall {
    var model: LiveCallBarModel
    /// A per-frame level for the tiny dial (the Design Lab); nil when the transport reports none.
    var level: ((Date) -> Double)?
    var toggleMute: () -> Void
    var end: () -> Void
}

/// The four-tab, role-aware shell (Figma 19:848 and 51:65; contract D-05, revision 1.8). A `TabView` keeps each tab's
/// state; its system bar is hidden and replaced by the design's bar: line glyphs for every tab, the Call tab drawn as a
/// live CARVIS dial, a sliding selection mark, and re-tap to pop to the root. While a call is live and another tab
/// shows, the mini call bar rides above the tab bar.
///
/// Until sign-in arrives (roadmap 15, M4-3) every user is a technician, Workspace hosts the existing
/// local dashboard, and Garage and History say plainly that they are not available yet.
struct AppShell<Workspace: View>: View {
    var role: ShellRole = .technician
    @Binding var selection: ShellTab
    /// The signed-in Garage (M4-4); nil keeps the pending state of the local mode.
    var garage: (() -> AnyView)?
    /// Typed questions on the Call tab (M4-6a); nil in the local mode.
    var answers: AnswerStore?
    /// The signed-in History (M4-7); nil keeps the pending state of the local mode.
    var history: HistoryStore?
    /// The manager's chosen view (M11, `RoleSwitchView`); ignored for a technician.
    var requestedView: ShellView = .manageShop
    /// The manager's Jobs and Team tabs (M4-10); nil keeps their unavailable state.
    var jobs: (() -> AnyView)?
    var team: (() -> AnyView)?
    /// The live call, when there is one: the mini bar above the tab bar and the Call tab's dial glyph follow it.
    var call: ShellCall?
    /// Replaces the Call tab's content while a call is live (the Design Lab's scripted call).
    var callScreen: (() -> AnyView)?
    @ViewBuilder var workspace: () -> Workspace
    /// The system bar sits under the keyboard; this one would ride above it, so it steps aside instead.
    @State private var keyboardShown = false
    /// Re-tapping the selected tab bumps its token; the tab's screens pop to the root (`TabRootReach`).
    @State private var reselects: [ShellTab: Int] = [:]
    @State private var barHeight: CGFloat = 60
    /// The one Dial that flies from the Home hero into the call stage.
    @State private var flight = DialFlight()
    /// The live call's Dial pose, kept in state so a tap captured earlier (the lab tour) still sees the current call.
    @State private var livePose: DialState?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let view = ShellTab.effectiveView(role: role, requested: requestedView)
        let tabs = ShellTab.tabs(role: role, view: view)
        TabView(selection: $selection) {
            ForEach(tabs) { tab in
                content(for: tab)
                    // The bar floats over the pages (a TabView does not pass an outer inset to its pages), so each
                    // page reserves its height: lists end above the bar and footers sit on it.
                    // Plus the Call disc's rise above the bar, so nothing on a page sits under it.
                    .environment(\.carvisBarInset, keyboardShown ? 0 : barHeight + CallTabDisc.rise)
                    .environment(\.carvisTabReselect, reselects[tab, default: 0])
                    .environment(\.carvisDialFlight, flight)
                    .toolbar(.hidden, for: .tabBar)
                    .tag(tab)
            }
        }
        .tint(CarvisColor.text)
        .overlay(alignment: .bottom) {
            if !keyboardShown {
                VStack(spacing: 0) {
                    if let call, selection != .call {
                        MiniCallBar(model: call.model, levelSource: call.level, open: { openCall(call) },
                                    toggleMute: call.toggleMute, end: call.end)
                            // Clear of the Call disc that rises out of the bar.
                            .padding(.bottom, CallTabDisc.rise)
                            .transition(.carvisRise(reduceMotion: reduceMotion))
                    }
                    CarvisTabBar(tabs: tabs, selection: selection, call: call?.model, tap: tap)
                }
                .animation(reduceMotion ? .carvisFade : .carvisMiniBar, value: call != nil && selection != .call)
                .environment(\.carvisDialFlight, flight)
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { barHeight = $0 }
            }
        }
        .overlay { DialFlightOverlay(flight: flight) }
        .onChange(of: call?.model, initial: true) { _, model in
            livePose = model.map { $0.muted ? .muted : $0.state }
        }
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillShowNotification)) { _ in
            keyboardShown = true
        }
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillHideNotification)) { _ in
            keyboardShown = false
        }
        #if DEBUG
        .task { await LabTour.play(tabs: tabs, tap: tap) }
        .task { if let first = tabs.first { await LabTour.returnHome { tap(first) } } }
        #endif
    }

    private func tap(_ tapped: ShellTab) {
        switch ShellTab.tap(tapped, selected: selection) {
        case .select(let tab): select(tab)
        case .reselect(let tab): reselects[tab, default: 0] += 1
        }
    }

    private func select(_ tab: ShellTab) {
        // Leaving a live call: the stage closes into the mini bar's orb (one Dial, never redrawn). Reduce Motion fades.
        if selection == .call, tab != .call, let livePose, !reduceMotion {
            flight.dock(pose: livePose) { selection = tab }
            return
        }
        selection = tab
    }

    /// The mini bar's orb opens back into the call stage.
    private func openCall(_ call: ShellCall) {
        guard !reduceMotion else { select(.call); return }
        flight.returnToCall(pose: call.model.muted ? .muted : call.model.state) { selection = .call }
    }

    private var localGarage: some View {
        PendingDestination(
            title: "Garage",
            icon: CarvisIcon.garage,
            message: "Comes with CARVIS accounts. Until then, set your car from Workspace."
        )
    }

    @ViewBuilder
    private func content(for tab: ShellTab) -> some View {
        switch tab {
        case .workspace:
            workspace()
        case .call:
            if call != nil, let callScreen {
                callScreen()
            } else {
                NavigationStack {
                    CallView(answers: answers) { select(.garage) }
                        .toolbar(.hidden, for: .navigationBar)
                }
            }
        case .garage:
            if let garage {
                garage()
            } else {
                localGarage
            }
        case .history:
            if let history {
                HistoryView(store: history) { select(.call) }
            } else {
                PendingDestination(title: "History", icon: CarvisIcon.history,
                                   message: "Comes with CARVIS accounts.")
            }
        case .jobs:
            if let jobs {
                jobs()
            } else {
                PendingDestination(title: "Jobs", icon: CarvisIcon.jobs, message: "Needs a shop workspace and sign-in.")
            }
        case .team:
            if let team {
                team()
            } else {
                PendingDestination(title: "Team", icon: CarvisIcon.team, message: "Needs a shop workspace and sign-in.")
            }
        }
    }
}

/// The tab bar: a flat bar on the surface colour (Figma 19:848) with a hairline above. Every tab has its line glyph
/// over an Inter Medium 12 label; the selected tab is in the text colour with a petrol mark above it that slides from
/// tab to tab (Figma 51:65's indicator, now on every bar). The Call tab is the CARVIS dial itself: at rest it is the
/// mark, it blooms when chosen, and during a call it moves with the call.
private struct CarvisTabBar: View {
    let tabs: [ShellTab]
    let selection: ShellTab
    var call: LiveCallBarModel?
    let tap: (ShellTab) -> Void
    @Namespace private var mark
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        HStack(spacing: 0) {
            ForEach(tabs) { tab in
                let selected = tab == selection
                Button {
                    tap(tab)
                } label: {
                    VStack(spacing: 5) {
                        ZStack {
                            if selected && tab != .call {
                                Capsule()
                                    .fill(CarvisColor.petrol)
                                    .matchedGeometryEffect(id: "mark", in: mark)
                                    .frame(width: 22, height: 3)
                            }
                        }
                        .frame(height: 3)
                        TabGlyph(tab: tab, selected: selected, call: call)
                            .frame(width: 28, height: 26)
                        // At accessibility sizes the bar shows glyphs only, as the system bar does; a long press
                        // shows the label large (Large Content Viewer), and VoiceOver reads it.
                        if !typeSize.isAccessibilitySize {
                            Text(tab.title)
                                .font(CarvisFont.ui(12, weight: selected ? .semibold : .medium, relativeTo: .caption2))
                                .lineLimit(1)
                                .minimumScaleFactor(0.8)
                        }
                    }
                    .foregroundStyle(selected ? CarvisColor.text : CarvisColor.muted)
                    .frame(maxWidth: .infinity, minHeight: 48)
                    .contentShape(Rectangle())
                }
                .buttonStyle(TabButtonStyle())
                .accessibilityShowsLargeContentViewer {
                    if tab == .call {
                        CarvisDialMark(size: 40)
                    } else {
                        Image(systemName: tab.systemImage)
                    }
                    Text(tab.title)
                }
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(tab.title)
                .accessibilityValue(tab == .call && call != nil ? "Call in progress" : "")
                .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
                .accessibilityHint(selected ? "Returns to the first screen of \(tab.title)" : "")
                .accessibilityIdentifier("carvisTab-\(tab.rawValue)")
            }
        }
        .animation(reduceMotion ? .carvisFade : .carvisTab, value: selection)
        .padding(.bottom, 2)
        .background {
            CarvisColor.surface
                .overlay(alignment: .top) {
                    Rectangle().fill(CarvisColor.line.opacity(0.6)).frame(height: 0.5)
                }
                .ignoresSafeArea(edges: .bottom)
        }
        .sensoryFeedback(.selection, trigger: selection)
        .accessibilityElement(children: .contain)
        .accessibilityAddTraits(.isTabBar)
    }
}

/// One tab's glyph. Assets are Figma's line glyphs; SF Symbols stand in at the same weight where Figma has none.
/// Choosing a tab gives its glyph a small press-and-settle; the Call tab is a live dial.
private struct TabGlyph: View {
    let tab: ShellTab
    let selected: Bool
    var call: LiveCallBarModel?
    @State private var bloom = false
    @State private var pop = 0
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Group {
            if tab == .call {
                CallTabDisc(state: dialState, selected: selected)
            } else if let asset = tab.assetName {
                Image(asset).renderingMode(.template).resizable().scaledToFit()
                    .frame(width: CarvisMetrics.navGlyph, height: CarvisMetrics.navGlyph)
                    .keyframeAnimator(initialValue: 1.0, trigger: pop) { view, scale in
                        view.scaleEffect(scale)
                    } keyframes: { _ in
                        KeyframeTrack {
                            SpringKeyframe(reduceMotion ? 1.0 : 0.84, duration: 0.1)
                            SpringKeyframe(1.0, duration: 0.4, spring: .bouncy)
                        }
                    }
            } else {
                Image(systemName: tab.systemImage)
                    .font(.system(size: 20, weight: .light))
                    .symbolEffect(.bounce.down, options: .speed(1.4), value: pop)
            }
        }
        .onChange(of: selected) { _, now in
            guard now else { return }
            pop += 1
            guard tab == .call, call == nil, !reduceMotion else { return }
            bloom = true
            Task { @MainActor in
                try? await Task.sleep(for: .seconds(0.55))
                bloom = false
            }
        }
    }

    /// At rest the mark; a brief activation bloom when chosen; the live call's own state during a call.
    private var dialState: DialState {
        if let call { return call.muted ? .muted : call.state }
        return bloom ? .activating : .ready
    }
}

/// The Call tab is the CARVIS Dial: a raised petrol disc that rises above the bar, always in colour, with the living
/// Dial in paper inside it. At rest it breathes; during a call it moves with the call; with Reduce Motion it is still.
/// It is the strongest thing in the bar, because it is the way into voice from every screen.
struct CallTabDisc: View {
    let state: DialState
    let selected: Bool
    @Environment(\.dynamicTypeSize) private var typeSize

    static let diameter: CGFloat = 54
    /// How far the disc rises above the bar's top edge.
    static let rise: CGFloat = 16

    var body: some View {
        ZStack {
            Circle()
                .fill(CarvisColor.petrol)
                .shadow(color: CarvisColor.petrol.opacity(0.28), radius: 8, y: 3)
            Circle()
                .strokeBorder(CarvisColor.surface, lineWidth: 3)
                .padding(-3)
            CarvisDial(state: state, tint: CarvisColor.onVoice, size: 40, glyph: true)
        }
        .frame(width: Self.diameter, height: Self.diameter)
        .scaleEffect(selected ? 1 : 0.94)
        .animation(.carvisRelease, value: selected)
        // Rises above the bar: the slot keeps the other tabs' glyph size, the disc overflows upwards.
        .frame(width: 28, height: 26)
        .offset(y: typeSize.isAccessibilitySize ? -6 : -11)
    }
}

private struct TabButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .opacity(configuration.isPressed ? 0.6 : 1)
            .animation(.carvisPress, value: configuration.isPressed)
    }
}

/// A destination whose data is not available in this build: says so, offers no fake control.
private struct PendingDestination: View {
    let title: String
    let icon: String
    let message: String

    var body: some View {
        NavigationStack {
            CarvisScreen {
                CarvisScreenHeader(title: title)
                CarvisStateView(kind: .unavailable, title: "Not available yet", message: message, icon: icon)
            }
            .toolbar(.hidden, for: .navigationBar)
        }
    }
}
