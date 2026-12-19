import SwiftUI
import UIKit

/// The approved CARVIS visual system: Figma variable collection "CARVIS / Website light" and the
/// M4 handoff (22 pt inset, 12–18 pt gaps, 18 pt cards, controls 54 pt or more). The older `Theme`
/// stays only for screens that have not moved to this system yet.
enum CarvisColor {
    static let background = Color(hex: 0xF4F3EF)   // warm paper
    static let surface = Color(hex: 0xFBFBF9)
    static let surface2 = Color(hex: 0xE8E7E0)
    static let line = Color(hex: 0xC2C7BB)
    static let petrol = Color(hex: 0x414842)       // primary actions and the voice surface
    static let text = Color(hex: 0x0B100E)
    static let muted = Color(hex: 0x4E554F)
    static let green = Color(hex: 0x276B51)        // confirmed, saved, available
    static let red = Color(hex: 0xA63B30)          // end call, errors
    static let board = Color(hex: 0xD6D5CC)
    static let warning = Color(hex: 0x7A5F14)
    static let accentSoft = Color(hex: 0xE0E6DD)
    static let white = Color.white

    /// Text and dial rays on the voice surface.
    static let onVoice = Color.white
}

/// Archivo Medium for headings, Inter for interface text, IBM Plex Mono only for aligned technical
/// values. Every style scales with Dynamic Type relative to a system text style.
enum CarvisFont {
    static func heading(_ size: CGFloat, relativeTo style: Font.TextStyle = .title) -> Font {
        .custom("Archivo", size: size, relativeTo: style).weight(.medium)
    }

    static func ui(_ size: CGFloat, weight: Font.Weight = .regular, relativeTo style: Font.TextStyle = .body) -> Font {
        .custom("Inter", size: size, relativeTo: style).weight(weight)
    }

    static func value(_ size: CGFloat, relativeTo style: Font.TextStyle = .largeTitle) -> Font {
        .custom("IBM Plex Mono", size: size, relativeTo: style).weight(.medium)
    }

    /// Screen titles ("Ready for work", "Front brake service").
    static let screenTitle = heading(30, relativeTo: .largeTitle)
    /// The dial state title on the voice surface ("Listening").
    static let dialTitle = heading(40, relativeTo: .largeTitle)
    static let sectionTitle = heading(24, relativeTo: .title2)
    static let cardTitle = ui(15, weight: .semibold, relativeTo: .headline)
    static let body = ui(15, relativeTo: .body)
    static let detail = ui(13, weight: .medium, relativeTo: .subheadline)
    static let caption = ui(12, weight: .medium, relativeTo: .caption)
    static let button = ui(15, weight: .semibold, relativeTo: .headline)
}

enum CarvisMetrics {
    static let inset: CGFloat = 22
    static let gap: CGFloat = 14
    static let tightGap: CGFloat = 12
    static let looseGap: CGFloat = 18
    static let cardRadius: CGFloat = 18
    static let buttonRadius: CGFloat = 12
    /// Workshop- and glove-sized; Figma draws 50 pt, the handoff requires 54 or more.
    static let control: CGFloat = 54
    static let callControl: CGFloat = 57
    static let navGlyph: CGFloat = 24
    /// The dial's reference size on the voice surface; it scales down with the available width.
    static let dial: CGFloat = 228
}

/// The UIKit appearance the native tab bar needs: Inter Medium 12, muted unselected, near-black
/// selected, surface background. Called once at launch.
enum CarvisAppearance {
    @MainActor
    static func configure() {
        let tab = UITabBarAppearance()
        tab.configureWithOpaqueBackground()
        tab.backgroundColor = UIColor(CarvisColor.surface)
        tab.shadowColor = UIColor(CarvisColor.line)
        let font = UIFont(name: "Inter-Regular_Medium", size: 12) ?? .systemFont(ofSize: 12, weight: .medium)
        for item in [tab.stackedLayoutAppearance, tab.inlineLayoutAppearance, tab.compactInlineLayoutAppearance] {
            item.normal.iconColor = UIColor(CarvisColor.muted)
            item.normal.titleTextAttributes = [.font: font, .foregroundColor: UIColor(CarvisColor.muted)]
            item.selected.iconColor = UIColor(CarvisColor.text)
            item.selected.titleTextAttributes = [.font: font, .foregroundColor: UIColor(CarvisColor.text)]
        }
        UITabBar.appearance().standardAppearance = tab
        UITabBar.appearance().scrollEdgeAppearance = tab
    }
}
