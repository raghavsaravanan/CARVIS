import Foundation
import Observation

/// Typed questions on the Call tab over `/v1` (roadmap 15, M4-6a): the conversation of the confirmed vehicle and
/// one question at a time. The text shown is the reply's own; nothing is composed here. With the `/v1` voice switch on
/// (M4-6b, `V1VoiceBackend`), voice calls go on the same conversation; off, voice keeps its legacy path.
@Observable
@MainActor
final class AnswerStore {
    private(set) var machine = TypedQuestionMachine()
    private(set) var conversation: V1.Conversation?

    let garage: GarageStore
    @ObservationIgnored private let session: SessionStore

    init(session: SessionStore, garage: GarageStore) {
        self.session = session
        self.garage = garage
    }

    /// The confirmed vehicle questions are about; nil sends the technician to Garage.
    var vehicle: V1.Vehicle? { garage.activeVehicle }
    var simulatedWorkspace: Bool { session.selectedWorkspace?.simulated == true }

    func loadVehicle() async {
        if !garage.loaded { await garage.reload() }
    }

    /// Sends a new question with a fresh key. Returns false when nothing was sent (blank, too long, or one in flight).
    @discardableResult
    func ask(_ text: String) async -> Bool {
        guard let pending = machine.submit(text, key: QuestionBody.newKey()) else { return false }
        await send(pending)
        return true
    }

    /// The manual "Try again" after a retryable failure: the same question with the same key.
    func retry() async {
        guard let pending = machine.retry() else { return }
        await send(pending)
    }

    // MARK: Voice (M4-6b)

    /// The conversation a `/v1` voice call goes on: the same one typed questions use, for the confirmed snapshot.
    func voiceConversationID() async throws -> String {
        guard let active = garage.active, let vehicle = garage.activeVehicle, active.vehicleID == vehicle.id else {
            throw V1VoiceError(QuestionProblem(message: "Choose and confirm the vehicle in Garage first.", next: .reconfirmVehicle))
        }
        do {
            return try await openConversation(snapshotID: active.snapshotID)
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            let mapped = V1VoiceError.conversation(error as? V1.Failure ?? .transport)
            await follow(mapped.problem.next)
            throw mapped
        }
    }

    /// A call failure's consequence, as for a typed question: a new conversation, the Garage, or signing out.
    func voiceFailed(_ error: V1VoiceError) async {
        await follow(error.problem.next)
    }

    // MARK: Private

    private func send(_ pending: TypedQuestionMachine.Pending) async {
        guard let active = garage.active, let vehicle = garage.activeVehicle, active.vehicleID == vehicle.id else {
            machine.fail(QuestionProblem(message: "Choose and confirm the vehicle in Garage first.", next: .reconfirmVehicle),
                         for: pending)
            return
        }
        let conversationID: String
        do {
            conversationID = try await openConversation(snapshotID: active.snapshotID)
        } catch {
            await fail(QuestionProblem.conversation(error as? V1.Failure ?? .transport), pending)
            return
        }
        do {
            let reply = try await session.client.ask(conversationID: conversationID, body: pending.body, key: pending.key)
            machine.receive(reply, for: pending)
        } catch is CancellationError {
            machine.fail(QuestionProblem(message: "The question was interrupted. Try again.", next: .retry), for: pending)
        } catch {
            await fail(QuestionProblem.question(error as? V1.Failure ?? .transport), pending)
        }
    }

    /// The open conversation of this snapshot: the one held, the newest open one on the server, or a new one.
    /// Creating one ends the caller's other open conversations (05-api-v1.md), so it happens only to send a question.
    private func openConversation(snapshotID: String) async throws -> String {
        if let conversation, conversation.isOpen, conversation.vehicle.snapshotID == snapshotID { return conversation.id }
        conversation = nil
        let workspace = session.selectedWorkspaceID
        let page: V1.Page<V1.Conversation> = try await session.client.send(
            .get, "/v1/conversations", query: [URLQueryItem(name: "limit", value: "1")], workspace: workspace)
        if let open = ConversationChoice.reusable(page.items, snapshotID: snapshotID) {
            conversation = open
            return open.id
        }
        struct Body: Encodable {
            let vehicleSnapshotID: String
            enum CodingKeys: String, CodingKey { case vehicleSnapshotID = "vehicle_snapshot_id" }
        }
        let created: V1.Conversation = try await session.client.send(
            .post, "/v1/conversations", body: Body(vehicleSnapshotID: snapshotID), workspace: workspace,
            idempotencyKey: QuestionBody.newKey())
        conversation = created
        return created.id
    }

    private func fail(_ problem: QuestionProblem, _ pending: TypedQuestionMachine.Pending) async {
        machine.fail(problem, for: pending)
        await follow(problem.next)
    }

    private func follow(_ next: QuestionProblem.Next) async {
        switch next {
        case .signedOut:
            await session.handle(.unauthorized)
        case .newConversation:
            conversation = nil
        case .reconfirmVehicle:
            conversation = nil
            await garage.reload()   // a changed or archived vehicle is no longer the active one
        case .retry, .none:
            break
        }
    }
}
