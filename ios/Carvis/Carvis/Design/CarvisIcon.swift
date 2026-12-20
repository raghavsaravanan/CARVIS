import Foundation

/// The icon set (design system v2): SF Symbols chosen to sit with Figma's 1.35 pt line glyphs (outlined, not filled,
/// except where a filled form carries meaning: a confirmed check, a live call). One name per meaning, so the same idea
/// always has the same icon. Rows draw them at 19 pt regular, buttons at 16 pt semibold, statuses at 12 pt semibold.
/// Pure Foundation, so the names are checked with `swiftc` (ios/Tests/DesignSystemTests.swift).
enum CarvisIcon {
    // Places
    static let workspace = "house"
    static let garage = "door.garage.closed"
    static let history = "clock.arrow.circlepath"
    static let jobs = "wrench.and.screwdriver"
    static let team = "person.2"
    static let shop = "building.2"
    static let personal = "person"
    static let profile = "person.crop.circle"

    // Objects
    static let vehicle = "car"
    static let vin = "barcode.viewfinder"
    static let job = "wrench.adjustable"
    static let observation = "text.bubble"
    static let source = "book.closed"
    static let conversation = "bubble.left.and.text.bubble.right"
    static let coverage = "checklist"
    static let invitation = "envelope.open"
    static let owners = "person.badge.key"
    static let tools = "puzzlepiece.extension"
    static let headset = "headphones"
    static let microphone = "mic"
    static let keyboard = "keyboard"
    static let mail = "envelope"
    static let code = "number"

    // Actions
    static let add = "plus"
    static let forward = "arrow.right"
    static let chevron = "chevron.right"
    static let retry = "arrow.clockwise"
    static let share = "square.and.arrow.up"
    static let copy = "doc.on.doc"
    static let switchView = "arrow.left.arrow.right"
    static let join = "person.badge.plus"
    static let signOut = "rectangle.portrait.and.arrow.right"
    static let delete = "trash"
    static let export = "square.and.arrow.up.on.square"
    static let privacy = "hand.raised"
    static let feedback = "exclamationmark.bubble"
    static let startCall = "phone"
    static let endCall = "phone.down.fill"
    static let bayMode = "ear"
    static let help = "questionmark.circle"
    static let paste = "doc.on.clipboard"

    // States
    static let confirmed = "checkmark.circle.fill"
    static let attention = "exclamationmark.triangle"
    static let error = "exclamationmark.circle"
    static let offline = "wifi.slash"
    static let empty = "tray"
    static let unavailable = "minus.circle"
    static let simulated = "circle.dashed"
    static let live = "waveform"
    /// Talk to CARVIS: not an SF Symbol. Views that see it draw the Dial mark (`CarvisDialMark`), the one symbol for
    /// starting a conversation (G8).
    static let talk = "carvis.dial"
    static let muted = "mic.slash"

    /// Every symbol name, for the test that they are distinct per meaning and spelled as SF Symbols.
    static let all: [String] = [
        workspace, garage, history, jobs, team, shop, personal, profile, vehicle, vin, job, observation, source,
        conversation, coverage, invitation, owners, tools, headset, microphone, keyboard, mail, code, add, forward,
        chevron, retry, share, copy, switchView, join, signOut, delete, export, privacy, feedback, startCall, endCall,
        bayMode, help, paste, confirmed, attention, error, offline, empty, unavailable, simulated, live, muted,
    ]
}

/// How a person is shown: their display name, else the tidy local part of their email ("dana.ortiz@…" → "Dana Ortiz").
/// A name is never invented: a local part that is not plain words ("tech42") is shown as it is.
enum PersonName {
    static func display(name: String?, email: String?) -> String {
        if let name = name?.trimmingCharacters(in: .whitespacesAndNewlines), !name.isEmpty { return name }
        guard let email, let local = email.split(separator: "@").first, !local.isEmpty else { return email ?? "" }
        let words = local.split(whereSeparator: { ".-_+".contains($0) }).filter { !$0.isEmpty }
        guard !words.isEmpty, words.allSatisfy({ $0.allSatisfy(\.isLetter) }) else { return String(local) }
        return words.map { $0.prefix(1).uppercased() + $0.dropFirst().lowercased() }.joined(separator: " ")
    }

    /// Up to two initials ("Dana Ortiz" → "DO"); "·" when there is nothing to show.
    static func initials(_ name: String?) -> String {
        let words = (name ?? "").split(whereSeparator: { $0 == " " || $0 == "@" || $0 == "." }).prefix(2)
        let letters = words.compactMap(\.first).map { String($0).uppercased() }.joined()
        return letters.isEmpty ? "·" : letters
    }
}

/// Vocabulary keys as words a mechanic reads ("sim_one" → "Sim One", "simmotors" → "SimMotors"). Already readable
/// text ("Sim One", "2.0 L") passes through unchanged.
enum VocabularyWords {
    private static let known = ["simmotors": "SimMotors"]

    static func title(_ key: String) -> String {
        if let word = known[key.lowercased()] { return word }
        guard key.contains("_") || key == key.lowercased() else { return key }
        return key.split(separator: "_").map { word in
            known[word.lowercased()] ?? (word.prefix(1).uppercased() + word.dropFirst())
        }.joined(separator: " ")
    }
}
