import SwiftUI

/// The four-tab, role-aware shell (Figma 19:848; contract D-05, revision 1.8). Native `TabView`, so the
/// selected trait, VoiceOver order and Dynamic Type behave as the system's.
///
/// Until sign-in arrives (roadmap 15, M4-3) every user is a technician, Workspace hosts the existing
/// local dashboard, and Garage and History say plainly that they are not available yet.
struct AppShell<Workspace: View>: View {
    var role: ShellRole = .technician
    @Binding var selection: ShellTab
    /// The signed-in Garage (M4-4); nil keeps the pending state of the local mode.
    var garage: (() -> AnyView)?
    @ViewBuilder var workspace: () -> Workspace
    @State private var requestedView: ShellView = .manageShop

    var body: some View {
        let view = ShellTab.effectiveView(role: role, requested: requestedView)
        TabView(selection: $selection) {
            ForEach(ShellTab.tabs(role: role, view: view)) { tab in
                content(for: tab)
                    .tabItem { TabLabel(tab: tab) }
                    .tag(tab)
            }
        }
        .tint(CarvisColor.text)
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
            CallView()
        case .garage:
            if let garage {
                garage()
            } else {
                localGarage
            }
        case .history:

            PendingDestination(
                title: "History",
                message: "Your conversation history, with each answer's source, comes with CARVIS accounts."
            )
        case .jobs:
            PendingDestination(title: "Jobs", message: "Shop jobs need a shop workspace and sign-in.")
        case .team:
            PendingDestination(title: "Team", message: "Team members and invitations need a shop workspace and sign-in.")
        }
    }
}

private struct TabLabel: View {
    let tab: ShellTab

    var body: some View {
        if let asset = tab.assetName {
            Label { Text(tab.title) } icon: { Image(asset).renderingMode(.template) }
        } else {
            Label(tab.title, systemImage: tab.systemImage)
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
