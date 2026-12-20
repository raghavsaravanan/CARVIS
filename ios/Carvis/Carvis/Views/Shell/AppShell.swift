import SwiftUI

/// The four-tab, role-aware shell (Figma 19:848; contract D-05, revision 1.8). A `TabView` keeps each tab's
/// state; its system bar (on iOS 26 a floating glass capsule with system type) is hidden and replaced by the
/// design's flat bar, which keeps the selected trait, VoiceOver order and Dynamic Type.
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
    /// The manager's chosen view (M11, `RoleSwitchSheet`); ignored for a technician.
    var requestedView: ShellView = .manageShop
    /// The manager's Jobs and Team tabs (M4-10); nil keeps their unavailable state.
    var jobs: (() -> AnyView)?
    var team: (() -> AnyView)?
    @ViewBuilder var workspace: () -> Workspace
    /// The system bar sits under the keyboard; this one would ride above it, so it steps aside instead.
    @State private var keyboardShown = false

    var body: some View {
        let view = ShellTab.effectiveView(role: role, requested: requestedView)
        let tabs = ShellTab.tabs(role: role, view: view)
        TabView(selection: $selection) {
            ForEach(tabs) { tab in
                content(for: tab)
                    .toolbar(.hidden, for: .tabBar)
                    .tag(tab)
            }
        }
        .tint(CarvisColor.text)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            if !keyboardShown {
                CarvisTabBar(tabs: tabs, selection: $selection)
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillShowNotification)) { _ in
            keyboardShown = true
        }
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillHideNotification)) { _ in
            keyboardShown = false
        }
    }

    private var localGarage: some View {
        PendingDestination(
            title: "Garage",
            message: "Your signed-in Garage, with VIN decoding and vehicle confirmation, comes with CARVIS "
                + "accounts. Until then, set your car from Workspace."
        )
    }

    @ViewBuilder
    private func content(for tab: ShellTab) -> some View {
        switch tab {
        case .workspace:
            workspace()
        case .call:
            CallView(answers: answers) { selection = .garage }
        case .garage:
            if let garage {
                garage()
            } else {
                localGarage
            }
        case .history:
            if let history {
                HistoryView(store: history) { selection = .call }
            } else {
                PendingDestination(
                    title: "History",
                    message: "Your conversation history, with each answer's source, comes with CARVIS accounts."
                )
            }
        case .jobs:
            if let jobs {
                jobs()
            } else {
                PendingDestination(title: "Jobs", message: "Shop jobs need a shop workspace and sign-in.")
            }
        case .team:
            if let team {
                team()
            } else {
                PendingDestination(title: "Team", message: "Team members and invitations need a shop workspace and sign-in.")
            }
        }
    }
}

/// Figma 19:848: a flat, full-width bar on the surface colour; 24 pt icons over Inter Medium 12 labels,
/// muted, with the selected tab in the text colour.
private struct CarvisTabBar: View {
    let tabs: [ShellTab]
    @Binding var selection: ShellTab

    var body: some View {
        HStack(spacing: 0) {
            ForEach(tabs) { tab in
                let selected = tab == selection
                Button {
                    selection = tab
                } label: {
                    VStack(spacing: 4) {
                        icon(for: tab)
                            .frame(width: 24, height: 24)
                        Text(tab.title)
                            .font(CarvisFont.ui(12, weight: .medium, relativeTo: .caption2))
                            .lineLimit(1)
                            .minimumScaleFactor(0.8)
                    }
                    .foregroundStyle(selected ? CarvisColor.text : CarvisColor.muted)
                    .frame(maxWidth: .infinity, minHeight: 44)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(tab.title)
                .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
            }
        }
        .padding(.top, 10)
        .padding(.bottom, 4)
        .background(CarvisColor.surface.ignoresSafeArea(edges: .bottom))
        .accessibilityElement(children: .contain)
        .accessibilityAddTraits(.isTabBar)
    }

    @ViewBuilder
    private func icon(for tab: ShellTab) -> some View {
        if let asset = tab.assetName {
            Image(asset).renderingMode(.template).resizable().scaledToFit()
        } else {
            Image(systemName: tab.systemImage).font(.system(size: 20, weight: .regular))
        }
    }
}

/// A destination whose data is not available in this build: says so, offers no fake control.
private struct PendingDestination: View {
    let title: String
    let message: String

    var body: some View {
        NavigationStack {
            CarvisScreen {
                CarvisScreenHeader(title: title)
                CarvisCard(title: "Not available yet", detail: message, status: "Coming with sign-in", tone: .neutral)
            }
            .toolbar(.hidden, for: .navigationBar)
        }
    }
}
