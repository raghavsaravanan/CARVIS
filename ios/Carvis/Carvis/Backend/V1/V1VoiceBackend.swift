import Foundation

/// Voice over `/v1` (roadmap 15, M4-6b), used only when `V1VoiceSwitch` is on; off, the legacy `ConversationClient`
/// carries voice unchanged. The call goes on the conversation typed questions use (`AnswerStore`, the Garage-confirmed
/// snapshot), so spoken and typed turns share it. Start is sent once without an `Idempotency-Key`; bind and end name the
/// call by its ID; the nonce is held in memory in the call value (`ConversationCall`) for the whole call, redacted. Every failure becomes a `V1VoiceError` with
/// visible copy. Unvalidated against live Vapi: that is release gate B5e, with the owner's approval.
final class V1VoiceBackend: VoiceSessionBackend {
    private let answers: AnswerStore
    private let client: V1Client

    init(answers: AnswerStore, client: V1Client) {
        self.answers = answers
        self.client = client
    }

    /// The Garage-confirmed vehicle, for the call screen and the readiness check. Nothing of it is sent: the
    /// conversation holds the confirmed snapshot on the server.
    var vehicle: Vehicle? {
        answers.vehicle.map { Vehicle(year: String($0.year), make: $0.make, model: $0.model) }
    }

    func createSession(ownerName: String, vehicle: Vehicle) async throws -> ConversationHandle {
        ConversationHandle(sessionID: try await answers.voiceConversationID(), deviceToken: "")
    }

    /// Nothing to update: every start resolves the conversation of the currently confirmed snapshot.
    func updateVehicle(_ handle: ConversationHandle, vehicle: Vehicle) async throws {}

    /// The opening question is not sent: `/v1` starts a call with no body, and Vapi receives only the server's variables.
    func startCall(_ handle: ConversationHandle, openingQuestion: String?) async throws -> ConversationCall {
        let conversationID = try await answers.voiceConversationID()
        do {
            let start = try await client.startCall(conversationID: conversationID)
            return ConversationCall(generation: start.generation, variableValues: start.vapiVariables,
                                    binding: CallBinding(callID: start.callID, nonce: start.bindNonce))
        } catch let failure as V1.Failure {
            throw await mapped(failure)
        }
    }

    func bindCall(_ handle: ConversationHandle, call: ConversationCall, vapiCallID: String) async throws {
        guard let binding = call.binding else { throw V1VoiceError.call(.malformedResponse) }
        do {
            try await client.bindCall(callID: binding.callID, vapiCallID: vapiCallID, nonce: binding.nonce)
        } catch let failure as V1.Failure {
            throw await mapped(failure)
        }
    }

    func endCall(_ handle: ConversationHandle, call: ConversationCall, reason: String) async throws {
        guard let binding = call.binding else { return }
        try await client.endCall(callID: binding.callID)
    }

    /// `/v1` has no legacy session state; the Call screen shows only what Vapi and the server's turns say.
    func state(_ handle: ConversationHandle) async throws -> ConversationState {
        throw V1.Failure.notFound
    }

    private func mapped(_ failure: V1.Failure) async -> V1VoiceError {
        let error = V1VoiceError.call(failure)
        await answers.voiceFailed(error)
        return error
    }
}
