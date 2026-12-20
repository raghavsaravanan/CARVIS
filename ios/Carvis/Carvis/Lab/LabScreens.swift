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
    /// `-CARVISLabScan YES`: the VIN scanner plays a scan on a stand-in plate (the simulator has no camera).
    static var scanSimulated: Bool { UserDefaults.standard.bool(forKey: "CARVISLabScan") }

    /// The tab a pushed screen lives in.
    static var tab: ShellTab? {
        switch screen {
        case "ask", "baysetup": .call
        case "mywork", "baysetup-home": .workspace
        case let name? where name.hasPrefix("garage-"): .garage
        case let name? where name.hasPrefix("history-"): .history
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

    /// `-CARVISLabAsk "<question>"` on the Call tab: opens the composer, types the question and sends it through the
    /// real `AnswerStore` (the fixture backend answers it). `-CARVISLabAskDelay <s>` waits first (default 2.2).
    @MainActor static func askQuestion(into draft: Binding<String>, compose: () -> Void, send: () -> Void) async {
        guard let question = UserDefaults.standard.string(forKey: "CARVISLabAsk"), !question.isEmpty,
              !consumed.contains("asked") else { return }
        consumed.insert("asked")
        let wait = UserDefaults.standard.object(forKey: "CARVISLabAskDelay") == nil ? 2.2
            : UserDefaults.standard.double(forKey: "CARVISLabAskDelay")
        try? await Task.sleep(for: .seconds(wait))
        compose()
        try? await Task.sleep(for: .seconds(0.9))
        for character in question {
            draft.wrappedValue.append(character)
            try? await Task.sleep(for: .milliseconds(character == " " ? 70 : 42))
        }
        try? await Task.sleep(for: .seconds(0.6))
        send()
    }

    /// Garage pushes: `garage-add` opens Add vehicle (and types a VIN), `garage-confirm` opens the first vehicle that
    /// is not in the bay, `garage-details` the vehicle in the bay.
    @MainActor static func openGarage(_ store: GarageStore, path: Binding<[GarageRoute]>) async {
        guard let screen, screen.hasPrefix("garage-"), !consumed.contains("garage") else { return }
        consumed.insert("garage")
        for _ in 0..<40 where !store.loaded { try? await Task.sleep(for: .milliseconds(100)) }
        try? await Task.sleep(for: .seconds(0.4))
        switch screen {
        case "garage-add", "garage-manual": path.wrappedValue = [.add]
        case "garage-confirm":
            if let vehicle = store.vehicles.first(where: { !store.isActive($0) && !$0.isArchived }) { path.wrappedValue = [.confirm(vehicle)] }
        case "garage-details":
            if let vehicle = store.activeVehicle ?? store.vehicles.first { path.wrappedValue = [.details(vehicle)] }
        default: break
        }
    }

    @MainActor static func fillVIN(into vin: Binding<String>) async {
        guard screen == "garage-add", !consumed.contains("vin") else { return }
        consumed.insert("vin")
        try? await Task.sleep(for: .seconds(1.0))
        for character in "SMLAB9Z807X6W5V4U" {
            vin.wrappedValue.append(character)
            try? await Task.sleep(for: .milliseconds(60))
        }
    }

    /// `-CARVISLabHold YES` presses and holds the confirm control by itself after the screen settles (the simulator
    /// cannot press and hold): the fill runs, then the action fires as a real hold would.
    @MainActor static func hold(press: (Bool) -> Void, complete: () -> Void, duration: Double) async {
        guard UserDefaults.standard.bool(forKey: "CARVISLabHold"), !consumed.contains("hold") else { return }
        consumed.insert("hold")
        try? await Task.sleep(for: .seconds(2.4))
        press(true)
        try? await Task.sleep(for: .seconds(duration))
        complete()
        press(false)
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

    /// `-CARVISLabTour call`: taps the home dial after the screen settles, for the home → answer recording.
    @MainActor static func tapDial(talk: () -> Void) async {
        guard UserDefaults.standard.string(forKey: "CARVISLabTour") == "call", !dialTapped else { return }
        dialTapped = true
        let delay = UserDefaults.standard.double(forKey: "CARVISLabTourDelay")
        try? await Task.sleep(for: .seconds(delay > 0 ? delay : 2.6))
        talk()
    }

    /// `-CARVISLabTour call`: back to the first tab once the answer has landed, so the mini bar shows over home.
    @MainActor static func returnHome(tap: () -> Void) async {
        guard UserDefaults.standard.string(forKey: "CARVISLabTour") == "call" else { return }
        try? await Task.sleep(for: .seconds(17))
        tap()
    }

    @MainActor private static var played = false
    @MainActor private static var dialTapped = false
}
#endif
