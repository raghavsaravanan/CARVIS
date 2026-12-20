import SwiftUI

/// The Dial as the Home hero, for every role: the one way to talk to CARVIS from Home. Tapping it plays the activation
/// cue and the Dial flies into the call stage under a petrol iris (`DialFlight`); with Reduce Motion, or while Bay Mode
/// owns the microphone, it blooms where it is and the Call tab fades in. During a call, a tap returns to it.
///
/// The Dial has one identity everywhere: petrol rays and the wordmark, no disc behind it (the Call stage draws the same
/// artwork in paper ink). Its size is one of the three Dial sizes (`DialSize`).
struct TalkDial: View {
    /// The pose the screen wants when nobody is tapping (idle, Bay Mode, offline, a call).
    let state: DialState
    var size: CGFloat = DialSize.hero
    /// False when the Dial cannot start a call (offline, fault, Bay Mode handing off).
    var canTalk = true
    /// Bay Mode owns the microphone: no flight, Bay Mode's own hand-off starts the call.
    var bayOwnsMic = false
    @Environment(CarvisConversationCoordinator.self) private var assistant
    @Environment(\.carvisTalk) private var talk
    @Environment(\.carvisDialFlight) private var flight
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var blooming = false

    var body: some View {
        Button(action: tapped) {
            CarvisDial(state: blooming ? .activating : state, tint: CarvisColor.petrol, size: CarvisMetrics.dial)
                .scaleEffect(size / CarvisMetrics.dial)
                .frame(width: size, height: size)
                .dialFlightSlot(.hero)
                .padding(.vertical, 8)
                .contentShape(Circle())
        }
        .buttonStyle(HomeDialStyle())
        .disabled(!canTalk)
        .accessibilityLabel(canTalk ? (assistant.isPhoneCallVisible ? "Return to the call" : "Talk to CARVIS")
                                    : "CARVIS, \(state.title)")
        .accessibilityHint(canTalk && !assistant.isPhoneCallVisible ? "Starts a call" : "")
        .accessibilityIdentifier("carvisHomeDial")
    }

    private func tapped() {
        guard canTalk else { return }
        if assistant.isPhoneCallVisible { talk(); return }
        // The dial blooms where it is, the activation cue plays, then the Call tab takes over.
        MomentCues.play(.activation)
        withAnimation(.carvisStep) { blooming = true }
        if let flight, !reduceMotion, !bayOwnsMic {
            flight.launch { talk() }
            Task { @MainActor in
                try? await Task.sleep(for: .seconds(1.4))
                blooming = false
            }
            return
        }
        Task { @MainActor in
            try? await Task.sleep(for: .seconds(reduceMotion ? 0.05 : 0.32))
            talk()
            try? await Task.sleep(for: .seconds(0.6))
            blooming = false
        }
    }
}

/// The three Dial sizes (critique C11): one artwork, three scales, reused everywhere.
enum DialSize {
    /// Home, the call stage at rest and in a call, Bay Mode.
    static let hero: CGFloat = CarvisMetrics.dial
    /// Beside content: dictation, the manager's Home, the call stage while a card is up, accessibility sizes.
    static let compact: CGFloat = 168
    /// Under an answer on the call stage.
    static let small: CGFloat = 120
    /// The Call tab disc and the mini call bar.
    static let glyph: CGFloat = 40
}

/// The home dial as a button: it sinks under the finger and springs back with a firm tick.
struct HomeDialStyle: ButtonStyle {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed && !reduceMotion ? 0.94 : 1)
            .animation(configuration.isPressed ? .carvisPress : .carvisRelease, value: configuration.isPressed)
            .sensoryFeedback(.impact(weight: .medium, intensity: 0.8), trigger: configuration.isPressed) { _, new in new }
    }
}

/// The small round icon button of a Home top bar (Bay Mode): 44 pt, a line glyph on the soft fill.
struct TopBarIconButton: View {
    let icon: String
    let label: String
    var on = false
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 17, weight: .medium))
                .foregroundStyle(on ? CarvisColor.white : CarvisColor.text)
                .frame(width: 40, height: 40)
                .background(on ? CarvisColor.petrol : CarvisColor.surface2, in: Circle())
                .frame(width: 44, height: 44)
                .contentShape(Circle())
        }
        .buttonStyle(.carvisObject)
        .accessibilityLabel(label)
    }
}

/// The workspace name at the top of Home. With more than one workspace it is the switcher, one tap away: a menu of
/// your workspaces, the current one checked. The choice is remembered on this iPhone (`WorkspaceMemory`), so the next
/// sign-in opens it without asking.
struct WorkspaceSwitcher: View {
    let store: SessionStore

    var body: some View {
        if let workspace = store.selectedWorkspace {
            if store.workspaces.count > 1 {
                Menu {
                    ForEach(store.workspaces) { option in
                        Button {
                            guard option.id != workspace.id else { return }
                            store.select(option)
                        } label: {
                            if option.id == workspace.id {
                                Label(WorkspaceCard.name(option), systemImage: "checkmark")
                            } else {
                                Label(WorkspaceCard.name(option), systemImage: icon(option))
                            }
                        }
                    }
                } label: {
                    HStack(spacing: 6) {
                        name(workspace)
                        Image(systemName: "chevron.down")
                            .font(.system(size: 11, weight: .bold))
                            .foregroundStyle(CarvisColor.muted.opacity(0.8))
                    }
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
                }
                .menuOrder(.fixed)
                .sensoryFeedback(.selection, trigger: store.selectedWorkspaceID)
                .accessibilityLabel("Workspace, \(WorkspaceCard.name(workspace))")
                .accessibilityHint("Switch workspace")
                .accessibilityIdentifier("carvisWorkspaceSwitcher")
            } else {
                name(workspace)
                    .frame(minHeight: 44)
            }
        }
    }

    private func name(_ workspace: V1.Workspace) -> some View {
        Label(WorkspaceCard.name(workspace), systemImage: icon(workspace))
            .font(CarvisFont.ui(15, weight: .semibold, relativeTo: .subheadline))
            .foregroundStyle(CarvisColor.muted)
            .lineLimit(1)
            .dynamicTypeSize(...DynamicTypeSize.accessibility1)
    }

    private func icon(_ workspace: V1.Workspace) -> String {
        workspace.kind == .personal ? CarvisIcon.personal : CarvisIcon.shop
    }
}
