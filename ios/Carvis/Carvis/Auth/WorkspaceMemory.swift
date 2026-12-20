import Foundation

/// The last workspace you opened, remembered on this iPhone per user so sign-in skips the picker (critique A2).
///
/// It is a convenience, never authority: the server's list of memberships decides. A remembered workspace opens only
/// while that list still has it; otherwise the only workspace opens, or the picker shows. Only the workspace's ID is
/// kept, under the user's ID, in the app's own defaults; it survives signing out (that is its point) and is forgotten
/// when the account is deleted.
nonisolated enum WorkspaceMemory {
    static func key(userID: String) -> String { "carvis.lastWorkspace.\(userID)" }

    /// The workspace to open after sign-in, or nil for the picker.
    /// - Parameters:
    ///   - current: the selection of this session, when the app restarted while signed in;
    ///   - remembered: the last workspace this user opened on this iPhone;
    ///   - listed: the workspaces the server lists now.
    static func opening(current: String?, remembered: String?, listed: [String]) -> String? {
        for candidate in [current, remembered] {
            if let candidate, listed.contains(candidate) { return candidate }
        }
        return listed.count == 1 ? listed.first : nil
    }
}
