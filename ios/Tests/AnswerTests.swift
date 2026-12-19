import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// swiftc V1Contract.swift V1Client.swift V1Answers.swift this file
/// Typed questions and answers: the reply and its turn decode as sent (null provenance, unknown values), refusals
/// keep the server's text and add a reason, the request is strict, and a retry reuses the question's key.
@main
struct AnswerTests {
    static func main() async {
        var checks = 0
        func check(_ value: Bool, _ description: String) {
            precondition(value, description)
            checks += 1
        }
        func data(_ text: String) -> Data { Data(text.utf8) }

        // An answered reply with its turn and full provenance.
        let answered = try! JSONDecoder().decode(V1.QuestionReply.self, from: data(#"""
        {"status":"answered","text":"Simulated data. 2030 SimMotors QZX front caliper bolt: 98 newton meters.","simulated":true,
         "turn":{"id":"t1","conversation_id":"c1","created_at":"2026-12-19T10:00:00Z","outcome":"answered",
                 "refusal_reason":null,"question_text":"caliper bolt torque","answer_text":"Simulated data. 2030 SimMotors QZX front caliper bolt: 98 newton meters.",
                 "text_available":true,"feedback":null,"simulated":true,"extra":1,
                 "evidence":[{"ordinal":1,"evidence_id":"e1","version":2,"status":"simulated","title":"SimMotors Service Manual",
                              "publisher":"SimMotors","revision":"Rev B","page":112,"section":"Brakes","table":"T4",
                              "conditions":["Dry threads"]}]}}
        """#))
        check(answered.status == .answered && answered.isSimulated, "answered and simulated")
        check(answered.text.hasPrefix("Simulated data.") && answered.text == answered.turn?.answerText, "text verbatim, same turn")
        let full = answered.evidence[0]
        check(full.status == .simulated && full.title == "SimMotors Service Manual" && full.page == 112, "provenance")
        check(full.conditions == ["Dry threads"] && full.section == "Brakes" && full.table == "T4", "locator and conditions")

        // A refusal: null provenance everywhere, an unknown evidence status, no feedback field at all.
        let refused = try! JSONDecoder().decode(V1.QuestionReply.self, from: data(#"""
        {"status":"conflict","text":"Simulated data. The records disagree.","simulated":true,
         "turn":{"id":"t2","conversation_id":"c1","created_at":"2026-12-19T10:01:00Z","outcome":"refused",
                 "refusal_reason":"conflict","question_text":null,"answer_text":null,"text_available":false,"simulated":true,
                 "evidence":[{"ordinal":1,"evidence_id":"e2","version":1,"status":"unresolved","title":null,"publisher":null,
                              "revision":null,"page":null,"section":null,"table":null,"conditions":null},
                             {"ordinal":2,"evidence_id":"e3","version":4,"status":"reviewed_later"}]}}
        """#))
        check(refused.status == .refused(.conflict), "conflict refusal")
        check(refused.evidence.count == 2 && refused.evidence[0].title == nil && refused.evidence[0].conditions == nil, "null provenance")
        check(refused.evidence[1].status == .other("reviewed_later") && refused.evidence[1].page == nil, "unknown status kept, never verified")
        check(refused.turn?.textAvailable == false, "text availability")

        // Source wording: only what was sent; never "verified".
        check(SourceLocator.line(full) == "SimMotors · Rev B · page 112", "locator line")
        check(SourceLocator.line(refused.evidence[0]) == nil, "no locator without provenance")
        check(EvidenceStatusText.text(.simulated, simulated: false) == "Simulated source · Not for repair", "simulated source")
        check(EvidenceStatusText.text(.unresolved, simulated: true).hasPrefix("Simulated"), "a simulated turn's source")
        for status in [V1.Evidence.Status.unresolved, .other("verified"), .other("x")] {
            check(!EvidenceStatusText.text(status, simulated: false).lowercased().contains("verified"), "never verified")
        }

        // A reply that is not a recorded turn's; an unknown status is a refusal.
        let unavailable = try! JSONDecoder().decode(V1.QuestionReply.self, from: data(
            #"{"status":"brain_unavailable","text":"Simulated data. Answers are not available.","simulated":true,"turn":null}"#))
        check(unavailable.turn == nil && unavailable.evidence.isEmpty && unavailable.status == .refused(.brainUnavailable), "no turn")
        let novel = try! JSONDecoder().decode(V1.QuestionReply.self, from: data(
            #"{"status":"something_new","text":"x","simulated":false}"#))
        check(novel.status == .refused(.other("something_new")) && !novel.isSimulated, "unknown status is a refusal")
        let turnOnly = try! JSONDecoder().decode(V1.QuestionReply.self, from: data(
            #"{"status":"unsupported","text":"x","simulated":false,"turn":{"id":"t","conversation_id":"c","created_at":"x","outcome":"refused","refusal_reason":"unsupported","question_text":"q","answer_text":"x","text_available":true,"evidence":[],"simulated":true}}"#))
        check(turnOnly.isSimulated, "a simulated turn keeps the label even if the reply flag is false")
        check((try? JSONDecoder().decode(V1.QuestionReply.self, from: data(#"{"status":"answered","simulated":true}"#))) == nil,
              "a reply without text is malformed")

        // Refusal reasons: each known one has its own words; all add to, never replace, the server text.
        let reasons: [RefusalReason] = [.clarification, .unsupported, .incomplete, .conflict, .unverified, .brainUnavailable, .other("x")]
        check(Set(reasons.map(\.title)).count == reasons.count, "distinct titles")
        check(reasons.allSatisfy { !$0.explanation.isEmpty && !$0.title.lowercased().contains("verified answer") }, "plain words")
        for raw in ["clarification", "unsupported", "incomplete", "conflict", "unverified", "brain_unavailable"] {
            if case .other = RefusalReason(rawValue: raw) { check(false, "known reason \(raw)") } else { checks += 1 }
        }
        check(AnswerStatus(rawValue: "answered") == .answered && AnswerStatus(rawValue: "") == .refused(.other("")), "status mapping")

        // The body: trimmed text and nothing else; 1–2000 scalars, not blank.
        check(QuestionBody("  ") == nil && QuestionBody("") == nil, "blank refused")
        check(QuestionBody(String(repeating: "a", count: 2000)) != nil && QuestionBody(String(repeating: "a", count: 2001)) == nil, "length")
        check(QuestionBody(String(repeating: "é", count: 2000)) != nil, "precomposed scalars count once")
        let body = QuestionBody(" front caliper bolt torque \n")!
        let encoded = try! JSONSerialization.jsonObject(with: try! JSONEncoder().encode(body)) as! [String: Any]
        check(encoded.count == 1 && encoded["text"] as? String == "front caliper bolt torque", "strict body")

        // Keys: required format; fresh keys are valid and distinct.
        check(QuestionBody.isValidKey("a.B_c:1-2") && !QuestionBody.isValidKey("") && !QuestionBody.isValidKey("a b"), "key format")
        check(!QuestionBody.isValidKey(String(repeating: "k", count: 129)) && QuestionBody.isValidKey(String(repeating: "k", count: 128)), "key length")
        let k1 = QuestionBody.newKey(), k2 = QuestionBody.newKey()
        check(QuestionBody.isValidKey(k1) && k1 != k2, "fresh keys")

        // The request: the key, no workspace header, the path of the conversation.
        let client = V1Client(baseURL: URL(string: "https://api.example")!, tokens: AnswerTokens(), clientVersion: "1.0.0")
        let request = try! client.questionRequest(conversationID: "c1", body: body, key: "k-1", token: "t")
        check(request.url?.absoluteString == "https://api.example/v1/conversations/c1/questions", "path")
        check(request.httpMethod == "POST" && request.value(forHTTPHeaderField: "Idempotency-Key") == "k-1", "key header")
        check(request.value(forHTTPHeaderField: "X-Workspace-Id") == nil, "no workspace header")
        check(request.value(forHTTPHeaderField: "Authorization") == "Bearer t", "bearer")
        let sent = try! JSONSerialization.jsonObject(with: request.httpBody!) as! [String: Any]
        check(sent.keys.sorted() == ["text"], "only text is sent")
        do {
            _ = try await client.ask(conversationID: "c1", body: body, key: "bad key")
            check(false, "an invalid key is never sent")
        } catch {
            check(error as? V1.Failure == .invalid(code: "validation_failed", details: [:]), "invalid key refused locally")
        }

        // Failures: what each means and whether the same question may be tried again.
        let timeout = QuestionProblem.question(.from(status: 503, body: data(
            #"{"error":{"code":"service_unavailable","message":"x","request_id":"r","retryable":true}}"#)))
        check(timeout.next == .retry, "503 retryable offers Try again")
        check(QuestionProblem.question(.unavailable(code: "server_error", retryable: false)).next == .none, "non-retryable 5xx")
        check(QuestionProblem.question(.conflict(code: "snapshot_stale", details: [:])).next == .reconfirmVehicle, "stale snapshot")
        check(QuestionProblem.question(.conflict(code: "vehicle_archived", details: [:])).next == .reconfirmVehicle, "archived")
        check(QuestionProblem.question(.conflict(code: "conversation_ended", details: [:])).next == .newConversation, "ended")
        check(QuestionProblem.question(.notFound).next == .newConversation, "404")
        let inCall = QuestionProblem.question(.conflict(code: "call_in_progress", details: [:]))
        check(inCall.next == .none && inCall.message == "A call is connecting or has stopped answering. End it, then ask again.",
              "call in progress: neutral, no retry")
        check(!QuestionProblem.question(.conflict(code: "stale_generation", details: [:])).isRetryable, "stale generation: no retry")
        let off = QuestionProblem.question(.conflict(code: "answers_unavailable", details: [:]))
        check(off.next == .none && off.message.contains("not a problem with your question"), "answers unavailable is neutral")
        check(QuestionProblem.question(.invalid(code: "idempotency_key_reused", details: [:])).next == .none, "key reused")
        check(QuestionProblem.question(.rateLimited).isRetryable && QuestionProblem.question(.transport).isRetryable, "429, offline")
        check(QuestionProblem.question(.unauthorized).next == .signedOut, "401")
        check(QuestionProblem.conversation(.conflict(code: "snapshot_stale", details: [:])).next == .reconfirmVehicle, "start: stale")
        check(QuestionProblem.conversation(.conflict(code: "vehicle_archived", details: [:])).next == .reconfirmVehicle, "start: archived")
        check(QuestionProblem.conversation(.notFound).next == .reconfirmVehicle, "start: unknown snapshot")
        check(QuestionProblem.conversation(.conflict(code: "conversation_conflict", details: [:])).next == .none, "start: conflict")
        check(QuestionProblem.conversation(.transport).isRetryable, "start: offline")

        // Conversation reuse: only the newest, open, of the same snapshot.
        func conversation(_ id: String, _ status: String, _ snapshot: String) -> V1.Conversation {
            try! JSONDecoder().decode(V1.Conversation.self, from: data(
                #"{"id":"\#(id)","status":"\#(status)","end_reason":null,"created_at":"x","last_activity_at":"x","ended_at":null,"vehicle":{"vehicle_id":"v","snapshot_id":"\#(snapshot)","year":2030,"make":"SimMotors","model":"QZX"},"turn_count":0,"preview":null,"simulated":true}"#))
        }
        check(ConversationChoice.reusable([conversation("c1", "open", "s1")], snapshotID: "s1")?.id == "c1", "reuse open")
        check(ConversationChoice.reusable([conversation("c1", "ended", "s1")], snapshotID: "s1") == nil, "not ended")
        check(ConversationChoice.reusable([conversation("c1", "open", "s0")], snapshotID: "s1") == nil, "not another snapshot")
        check(ConversationChoice.reusable([conversation("c2", "ended", "s1"), conversation("c1", "open", "s1")], snapshotID: "s1") == nil,
              "only the newest")
        check(ConversationChoice.reusable([], snapshotID: "s1") == nil, "none")

        // The screen: idle → sending → replied / failed → retry with the same key.
        var machine = TypedQuestionMachine()
        check(machine.phase == .idle && !machine.canRetry, "idle")
        check(machine.submit("   ", key: "k1") == nil && machine.phase == .idle, "blank is not sent")
        check(machine.submit("torque?", key: "bad key") == nil, "a bad key is not sent")
        let first = machine.submit("torque?", key: "k1")!
        check(machine.isSending && first.key == "k1", "sending")
        check(machine.submit("another", key: "k2") == nil, "one question in flight")
        check(machine.retry() == nil, "no retry while sending")
        machine.fail(QuestionProblem.question(.unavailable(code: "service_unavailable", retryable: true)), for: first)
        check(machine.canRetry && machine.failedQuestion == nil, "retryable failure")
        let again = machine.retry()!
        check(again == first && again.key == "k1" && machine.isSending, "retry reuses the same key and question")
        machine.receive(unavailable, for: Pending(text: "other", key: "zz"))
        check(machine.isSending, "a reply of another question is ignored")
        machine.receive(answered, for: again)
        if case .replied(let exchange) = machine.phase {
            check(exchange.isAnswered && exchange.question == "torque?" && exchange.reply.text == answered.text, "replied")
        } else { check(false, "replied") }
        check(machine.exchanges.count == 1 && !machine.canRetry, "one exchange, nothing to retry")
        check(machine.retry() == nil, "no retry after a reply")

        let second = machine.submit("rotor thickness", key: "k2")!
        check(second.key != first.key, "a new question has a new key")
        machine.fail(QuestionProblem.question(.conflict(code: "answers_unavailable", details: [:])), for: second)
        check(!machine.canRetry && machine.retry() == nil && machine.failedQuestion == "rotor thickness", "not retryable")
        // A stale generation: never the same key again; the question goes back to the field and is sent with a new key.
        let stale = machine.submit("rotor thickness", key: "k2b")!
        machine.fail(QuestionProblem.question(.conflict(code: "stale_generation", details: [:])), for: stale)
        check(machine.retry() == nil && !machine.canRetry, "stale generation is not retried with its key")
        check(machine.failedQuestion == "rotor thickness", "stale generation puts the question back")
        let third = machine.submit("rotor thickness", key: "k3")!
        check(third.key != stale.key, "asked again with a new key")
        machine.receive(refused, for: third)
        check(machine.exchanges.count == 2 && machine.exchanges[1].reply.status == .refused(.conflict), "refusal is a reply")
        check(machine.exchanges.map(\.id) == ["k1", "k3"], "exchanges keyed by question")
        machine.fail(QuestionProblem.question(.transport), for: third)
        check(!machine.canRetry, "a late failure after a reply changes nothing")

        print("Answer, refusal and typed question checks passed: \(checks)")
    }

    static func Pending(text: String, key: String) -> TypedQuestionMachine.Pending {
        TypedQuestionMachine.Pending(body: QuestionBody(text)!, key: key)
    }
}

actor AnswerTokens: AccessTokenProvider {
    func accessToken(forceRefresh: Bool) async throws -> String { "t" }
}
