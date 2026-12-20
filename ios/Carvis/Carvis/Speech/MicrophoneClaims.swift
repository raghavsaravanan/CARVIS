import Foundation

/// The app's own local captures that use the iPhone microphone outside a call: Bay Mode's wake listener (M4-11) and
/// job dictation (M4-9b). A call is not a local user: it owns the audio through `AudioOwnership` and every local
/// capture yields to it.
nonisolated enum MicrophoneUser: Equatable, Sendable {
    case bayMode
    case dictation
}

/// Which local capture may hold the microphone. One at a time: a claim by the other user is refused until the holder
/// releases it, so Bay Mode and dictation can never both capture. Pure, tested by `ios/Tests/DictationTests.swift`.
nonisolated struct MicrophoneClaims: Equatable, Sendable {
    private(set) var holder: MicrophoneUser?

    /// True when `user` could take the microphone now (no one holds it, or `user` already does).
    func isFree(for user: MicrophoneUser) -> Bool { holder == nil || holder == user }

    /// Takes the microphone for `user`. False, and nothing changes, when the other user holds it.
    mutating func claim(_ user: MicrophoneUser) -> Bool {
        guard isFree(for: user) else { return false }
        holder = user
        return true
    }

    /// True when `user`, stopping or abandoning a start, may deactivate the shared audio session: no one holds the
    /// microphone, or `user` does. A user whose claim was refused, or whose stopped start finishes after the other user
    /// claimed, must leave the session alone, because it is the other user's.
    func mayDeactivateSession(_ user: MicrophoneUser) -> Bool { holder == nil || holder == user }

    /// Gives the microphone back. Only the holder can release it; a release by anyone else does nothing.
    mutating func release(_ user: MicrophoneUser) {
        if holder == user { holder = nil }
    }
}

/// The one shared record, used by `BayModeController` and `DictationController` on the main actor.
@MainActor
enum LocalMicrophone {
    static var claims = MicrophoneClaims()
}
