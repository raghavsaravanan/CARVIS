#if DEBUG
import SwiftUI

/// Debug only: `-CARVISLabScreen <name>` opens a screen directly, for screenshots. The fixture backend prepares the
/// session (`LabBackend`); this drives the real flow the rest of the way, through the real stores.
///
/// Access: `launch`, `signin`, `signedout`, `code`, `codeerror`, `youresin`, `workspaces`, `coverage`, `deletion`.
/// Tabs: `workspace`, `garage`, `call`, `history`, `jobs`, `team`.
/// Pushed screens: `profile`, `switchview`, `ask`, `baysetup`, `invite`, `setupshop`, `join`.
enum LabScreens {
    static var screen: String? { LabBackend.screen }

    /// The tab a pushed screen lives in.
    static var tab: ShellTab? {
        switch screen {
        case "ask", "baysetup": .call
        case "invite": .team
        default: screen.flatMap(ShellTab.init(rawValue:))
        }
    }

    /// True once for `name`: the screen that should push itself on appear.
    @MainActor static func wants(_ name: String) -> Bool {
        guard screen == name || ["tab", "email", "typecode"].contains(name), !consumed.contains(name) else { return false }
        consumed.insert(name)
        return true
    }

    @MainActor private static var consumed: Set<String> = []

    /// The sign-in screens play themselves through the real UI: the email is typed and sent, then the code is typed
    /// digit by digit and sends itself (`youresin` with the right code, `codeerror` with a wrong one).
    @MainActor static func drive(_ store: SessionStore) async {}

    private static var types: Bool { ["code", "codeerror", "youresin"].contains(screen ?? "") }

    @MainActor static func typeEmail(into email: Binding<String>, focus: (Bool) -> Void, send: () -> Void) async {
        guard types, wants("email") || screen == nil else { return }
        try? await Task.sleep(for: .seconds(1.2))
        focus(true)
        try? await Task.sleep(for: .seconds(0.5))
        for character in LabPeople.of(LabBackend.persona).email {
            email.wrappedValue.append(character)
            try? await Task.sleep(for: .milliseconds(45))
        }
        try? await Task.sleep(for: .seconds(0.5))
        send()
    }

    @MainActor static func typeCode(into code: Binding<String>) async {
        guard screen == "codeerror" || screen == "youresin", wants("typecode") else { return }
        try? await Task.sleep(for: .seconds(1.3))
        for digit in screen == "youresin" ? "123456" : "120456" {
            code.wrappedValue.append(digit)
            try? await Task.sleep(for: .milliseconds(190))
        }
    }
}
#endif

#if DEBUG
/// Debug only: `-CARVISLabTour tabs` taps the tab bar by itself, for recordings (the simulator has no tap automation).
/// It re-taps the first tab to pop a pushed screen (start with `-CARVISLabScreen profile`), then visits each tab.
enum LabTour {
    @MainActor static func play(tabs: [ShellTab], tap: (ShellTab) -> Void) async {
        guard UserDefaults.standard.string(forKey: "CARVISLabTour") == "tabs", !played, let first = tabs.first else { return }
        played = true
        try? await Task.sleep(for: .seconds(3))
        tap(first)  // re-tap: pops the pushed screen
        try? await Task.sleep(for: .seconds(1.6))
        for tab in tabs.dropFirst() + [first] {
            tap(tab)
            try? await Task.sleep(for: .seconds(1.8))
        }
    }

    @MainActor private static var played = false
}
#endif
