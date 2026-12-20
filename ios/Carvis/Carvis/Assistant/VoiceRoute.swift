import Foundation

/// What both voice transports report to the coordinator, which turns it into `ConversationMachine` events: the
/// vendor-free Apple loop (`VoiceSessionController`, ADR-0013 VC-1) and the dormant Vapi path (`VapiCallController`,
/// removed in VC-13). Pure Foundation.
enum VoiceRouteStatus: Equatable {
    case ready
    case unavailable(String)
}

enum VoiceSessionEvent: Equatable {
    /// The call (Vapi) or the session's capture (Apple loop) is live.
    case connected
    case ended(String?)
    case startFailed(String)
    case routeReady
    case routeLost(String)
    case shutdownComplete
}

enum ConversationSetupError: LocalizedError {
    case message(String)
    var errorDescription: String? {
        switch self {
        case .message(let text): text
        }
    }
}
