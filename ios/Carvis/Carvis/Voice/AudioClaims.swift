import Foundation

/// Who may use the shared audio engine's microphone tap (ADR-0013, VC-1: one session and one engine for wake,
/// dictation and the voice session). Pure, tested by ios/Tests/VoiceTurnTests.swift.
///
/// Rules:
/// - one claimant at a time; buffers go only to the holder;
/// - the voice session preempts the wake listener and dictation (the technician asked to talk);
/// - the wake listener and dictation never preempt anyone: the first holder keeps it (as `MicrophoneClaims`);
/// - only the holder can release; an interruption revokes the claim, whoever holds it.
nonisolated enum AudioClaimant: Hashable, Sendable {
    case wake
    case dictation
    case session
}

nonisolated enum AudioClaimOutcome: Equatable, Sendable {
    case granted
    /// Granted; the earlier holder lost the tap and must stop.
    case preempted(AudioClaimant)
    /// Refused; this claimant holds the tap.
    case refused(AudioClaimant)
}

nonisolated struct AudioClaims: Equatable, Sendable {
    private(set) var holder: AudioClaimant?

    var isCapturing: Bool { holder != nil }

    mutating func claim(_ who: AudioClaimant) -> AudioClaimOutcome {
        guard let current = holder, current != who else {
            holder = who
            return .granted
        }
        guard who == .session else { return .refused(current) }
        holder = who
        return .preempted(current)
    }

    /// True when `who` held the tap and gave it back, so the capture stops.
    @discardableResult
    mutating func release(_ who: AudioClaimant) -> Bool {
        guard holder == who else { return false }
        holder = nil
        return true
    }

    /// An audio interruption (a phone call, Siri, another app): the capture stops whoever held it.
    mutating func revoke() -> AudioClaimant? {
        defer { holder = nil }
        return holder
    }
}
