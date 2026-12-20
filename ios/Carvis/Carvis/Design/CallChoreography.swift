import Foundation

/// Every duration, curve and stagger of the live call in one place. SwiftUI animations are built
/// from these numbers (`Animation.carvis…` in CallMotion.swift) so the motion is specified once.
/// Pure Foundation so it is tested with `swiftc` (ios/Tests/DesignLabTests.swift).
enum Choreography {
    /// A spring as SwiftUI's `spring(duration:bounce:)` takes it: perceptual duration and bounce.
    struct Spring: Equatable {
        let duration: Double
        let bounce: Double
    }

    /// Call stage changes: the dial resizing, the status line moving, cards reflowing.
    static let stage = Spring(duration: 0.62, bounce: 0)
    /// A card rising into place or morphing into its next form (query → answer → history chip).
    static let card = Spring(duration: 0.58, bounce: 0.1)
    /// An evidence step appearing or resolving.
    static let step = Spring(duration: 0.42, bounce: 0.18)
    /// One streamed word or character fading, rising and sharpening into place.
    static let word = Spring(duration: 0.36, bounce: 0)
    /// The opening glide from the launch screen into the call layout.
    static let arrival = Spring(duration: 0.7, bounce: 0)
    /// The launch mark's rays span 213 points; the dial's span 205.7 at its 228-point size.
    static let launchMarkScale: Double = 213 / 205.72

    /// Press-down on a control: immediate and firm.
    static let press = Spring(duration: 0.16, bounce: 0)
    /// Release of a control: a small, satisfying return.
    static let release = Spring(duration: 0.34, bounce: 0.32)
    /// The voice surface turning from petrol to paper when a call ends (ease in-out, seconds).
    static let surface: Double = 0.55

    /// A shape handing over to its next form (words → card, title → title): the old one leaves
    /// quickly, the new one arrives just after, so the two never read as a muddle.
    static let handoffOut: Double = 0.14
    static let handoffIn: Double = 0.26
    static let handoffDelay: Double = 0.1

    /// Delay between items entering together (evidence steps, summary rows), seconds.
    static let stagger: Double = 0.07
    /// Delay between characters of a revealed value ("100 N·m"), seconds.
    static let characterStagger: Double = 0.045
    /// How far streamed text rises and how blurred it starts, points.
    static let wordRise: Double = 7
    static let wordBlur: Double = 5
    /// Pressed control scale.
    static let pressedScale: Double = 0.94

    // MARK: App-wide motion (design system v2)

    /// Rows and cards arriving as a list first appears: each rises `listRise` points and fades in, one after another.
    static let list = Spring(duration: 0.5, bounce: 0)
    static let listStagger: Double = 0.045
    static let listRise: Double = 10
    /// Only the first rows stagger; the rest arrive with the last staggered one, so a long list never trickles in.
    static let listStaggerLimit = 8
    /// In-place content changes that read as a push or pop (a form handing over to its result).
    static let push = Spring(duration: 0.5, bounce: 0)
    static let pushDistance: Double = 28
    /// A pressed row or card (lighter than a call control).
    static let pressedRowScale: Double = 0.985
    static let pressedButtonScale: Double = 0.97
    /// A number rolling to its new value (counts, the resend countdown).
    static let number = Spring(duration: 0.6, bounce: 0)
    /// A status chip changing (icon swaps, colour blends).
    static let status = Spring(duration: 0.42, bounce: 0.12)
    /// The skeleton shimmer's sweep, seconds per pass.
    static let shimmerPeriod: Double = 1.35
    /// The tab bar's selection indicator sliding between tabs.
    static let tab = Spring(duration: 0.42, bounce: 0.16)
    /// The mini live-call bar rising above the tab bar.
    static let miniBar = Spring(duration: 0.5, bounce: 0.12)
    /// "You're in": how long the signed-in moment holds before it hands off, seconds.
    static let signedInHold: Double = 1.15
    /// The surface turning petrol to paper (and back) in the access flow, seconds.
    static let accessSurface: Double = 0.6

    /// When item `index` of a list starts arriving, seconds after the list appears.
    static func listDelay(_ index: Int) -> Double {
        Double(min(max(index, 0), listStaggerLimit)) * listStagger
    }
}

/// Where the live call is. The lab drives this from a script; a future pass drives it from the
/// conversation coordinator through `dialState`.
enum CallStage: String, CaseIterable, Equatable {
    case connecting, listening, checking, speaking, ending, ended

    var dialState: DialState {
        switch self {
        case .connecting: .activating
        case .listening: .listening
        case .checking: .checking
        case .speaking: .speaking
        case .ending: .ending
        case .ended: .ready
        }
    }

    /// The petrol voice surface until the call has ended.
    /// The call surface is petrol from connecting to ended: it never switches colour mid-call (fix pass A, G3).
    var usesVoiceSurface: Bool { true }

    /// The dial's on-screen size: it gives way to the cards as the answer takes over (Figma 228 → 185 → 132).
    func dialSize(hasHistory: Bool) -> Double {
        switch self {
        case .connecting: 228
        case .listening: hasHistory ? 185 : 228
        case .checking: 185
        case .speaking: 132
        case .ending: 185
        case .ended: 150
        }
    }

    /// Scale of the 42-point status title (Figma: 42 listening, 31 checking, 17 speaking).
    var titleScale: Double {
        switch self {
        case .connecting, .listening, .ending, .ended: 1
        case .checking: 0.74
        case .speaking: 0.5
        }
    }

    var title: String {
        switch self {
        case .connecting: "Connecting"
        case .listening: "Listening"
        case .checking: "Checking"
        case .speaking: "Speaking"
        case .ending: "Ending call"
        case .ended: "Call ended"
        }
    }
}
