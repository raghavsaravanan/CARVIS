import Foundation

/// The sound vocabulary of the HCI specification (Figma node 52:1014): a few distinct cues,
/// no continuous beeps, never louder than safety signals. Every cue has a visual equivalent
/// (the dial state and its title), so a silenced phone loses no information.
///
/// This decides *which* cue a change deserves; `CueSynthesis` defines how each one sounds.
/// Tone playback shares the audio session with the call, so the real call path plays only the
/// matching haptic until physical-device validation; the Design Lab plays the tones.
enum CarvisCue: Hashable, CaseIterable {
    /// Wake or tap accepted: a rising two-note cue, about 180 ms.
    case activation
    /// The call is live (optional, soft).
    case connected
    /// An observation was saved: a quiet click.
    case saved
    /// The connection or route was lost: a descending cue.
    case connectionLost
    /// The call ended normally: a brief resolving cue.
    case end
    /// An evidence step locked while checking: the quietest tick, never more than one per step.
    case step

    enum Haptic: Equatable { case selection, success, error }

    var haptic: Haptic {
        switch self {
        case .activation, .connected, .step: .selection
        case .saved, .end: .success
        case .connectionLost: .error
        }
    }

    /// The cue for a dial change, or nil when the change deserves none.
    static func forTransition(from old: DialState, to new: DialState) -> CarvisCue? {
        guard old != new else { return nil }
        switch (old, new) {
        case (.ready, .activating), (.standby, .activating), (.paused, .activating), (.unavailable, .activating):
            return .activation
        case (.activating, .listening):
            return .connected
        case (_, .unavailable) where old.usesVoiceSurface:
            return .connectionLost
        case (_, .ending) where old != .ending:
            return .end
        default:
            return nil
        }
    }
}
