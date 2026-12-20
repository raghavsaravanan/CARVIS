import Foundation

/// The app's view of the signed-in member, from the server's membership role (`/v1/workspaces`:
/// owner, admin, member). Never chosen by the user to gain access; the role switch (Figma M11) only
/// lets a manager look at their own work, which needs no extra authority.
enum ShellRole: Equatable {
    case technician
    case manager

    /// `isShop` false (a personal workspace, whose membership role is always `owner`) is the technician shell:
    /// there is no shop to manage there.
    init(membershipRole: String?, isShop: Bool = true) {
        guard isShop else { self = .technician; return }
        switch membershipRole {
        case "owner", "admin": self = .manager
        default: self = .technician
        }
    }
}

/// Which view a manager has chosen (M11). A technician always has `.myWork`.
enum ShellView: Equatable {
    case manageShop
    case myWork
}

/// The four equally spaced tabs (Figma 19:848). Profile is reached from the Workspace avatar.
enum ShellTab: String, CaseIterable, Identifiable {
    case workspace, garage, call, history, jobs, team

    var id: String { rawValue }

    var title: String {
        switch self {
        case .workspace: "Workspace"
        case .garage: "Garage"
        case .call: "Call"
        case .history: "History"
        case .jobs: "Jobs"
        case .team: "Team"
        }
    }

    /// Asset names (Assets.xcassets, Figma 19:848 line glyphs); Jobs and Team have no Figma glyph (51:65 is text only),
    /// so they use SF Symbols drawn at the same light line weight. Call is drawn live as the CARVIS dial glyph.
    var assetName: String? {
        switch self {
        case .workspace: "NavWorkspace"
        case .garage: "NavGarage"
        case .call: "NavCall"
        case .history: "NavHistory"
        case .jobs, .team: nil
        }
    }

    var systemImage: String {
        switch self {
        case .workspace: "house"
        case .garage: "car"
        case .call: "waveform"
        case .history: "clock.arrow.circlepath"
        case .jobs: "wrench.and.screwdriver"
        case .team: "person.2"
        }
    }

    /// Technician: Workspace, Garage, Call, History. Manager managing the shop: Workspace, Jobs, Call,
    /// Team (Figma M01–M12). A manager in "My work" sees the technician tabs.
    static func tabs(role: ShellRole, view: ShellView) -> [ShellTab] {
        switch (role, view) {
        case (.manager, .manageShop): [.workspace, .jobs, .call, .team]
        default: [.workspace, .garage, .call, .history]
        }
    }

    /// What a tap on a tab does: another tab is selected; the selected tab pops to its root (and, at the root, scrolls
    /// to the top), as on every iOS tab bar.
    enum Tap: Equatable {
        case select(ShellTab)
        case reselect(ShellTab)
    }

    static func tap(_ tab: ShellTab, selected: ShellTab) -> Tap {
        tab == selected ? .reselect(tab) : .select(tab)
    }

    /// The view actually in force: a technician cannot be in `.manageShop`, whatever was stored.
    static func effectiveView(role: ShellRole, requested: ShellView) -> ShellView {
        role == .manager ? requested : .myWork
    }
}
