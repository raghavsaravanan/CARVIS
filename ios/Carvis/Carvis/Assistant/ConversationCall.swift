import Foundation

/// One server call generation, as `VoiceSessionController` holds it from the start until the call is ended.
/// On `/v1` (M4-6b) the contract puts the one-time bind nonce inside `vapi_variables`, so both `variableValues` and
/// `binding` hold it, in memory, for the whole call (it is passed to the Vapi SDK as `variableValues` and to the bind).
/// It is never written to disk or logged: every description, debug description and mirror (so `dump`) of these types
/// leaves out the variable values and the nonce. Pure Foundation (ios/Tests/V1CallTests.swift).
struct ConversationCall: Sendable, CustomStringConvertible, CustomDebugStringConvertible, CustomReflectable {
    let generation: Int
    let variableValues: [String: String]
    /// Only a `/v1` call has one (M4-6b); the legacy path leaves it nil.
    var binding: CallBinding? = nil

    var description: String {
        "ConversationCall(generation: \(generation), variableValues: <redacted>, binding: \(binding.map(\.description) ?? "nil"))"
    }
    var debugDescription: String { description }
    var customMirror: Mirror { Mirror(self, children: ["generation": generation, "binding": binding as Any]) }
}

/// A `/v1` call's ID and its one-time bind nonce. A call with a binding is started on Vapi with its `variableValues`
/// alone and bound only after Vapi reports it connected. Every textual form redacts the nonce.
struct CallBinding: Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible, CustomReflectable {
    let callID: String
    let nonce: String

    var description: String { "CallBinding(callID: \(callID), nonce: <redacted>)" }
    var debugDescription: String { description }
    var customMirror: Mirror { Mirror(self, children: ["callID": callID]) }
}
