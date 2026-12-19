import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// swiftc V1Contract.swift V1Client.swift V1Answers.swift V1Calls.swift this file
/// The `/v1` voice calls of M4-6b: request shapes of start, bind and end, the start never sent twice, the nonce never
/// printed, every error mapped to visible copy, and the switch off by default. No network: a URLProtocol stub answers.
@main
struct V1CallTests {
    static func main() async {
        var checks = 0
        func check(_ value: Bool, _ description: String) {
            precondition(value, description)
            checks += 1
        }
        let nonce = "k2abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO"
        let startJSON = #"{"call_id":"01JDCALL","generation":3,"bind_nonce":"\#(nonce)","bind_expires_at":"2026-11-16T14:01:00Z","vapi_variables":{"carvis_call_id":"01JDCALL","bind_nonce":"\#(nonce)"},"extra":1}"#

        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [CallStub.self]
        var client = V1Client(baseURL: URL(string: "https://api.example")!, tokens: CallTokens(), clientVersion: "1.2.0")
        client.session = URLSession(configuration: configuration)

        // Start: POST, no Idempotency-Key, no workspace header, no body.
        let start = try! client.callStartRequest(conversationID: "conv-7f", token: "t")
        check(start.httpMethod == "POST" && start.url?.absoluteString == "https://api.example/v1/conversations/conv-7f/calls",
              "start path")
        check(start.value(forHTTPHeaderField: "Idempotency-Key") == nil, "start has no Idempotency-Key")
        check(start.value(forHTTPHeaderField: "X-Workspace-Id") == nil, "start has no workspace header")
        check(start.httpBody == nil && start.value(forHTTPHeaderField: "Content-Type") == nil, "start has no body")
        check(start.value(forHTTPHeaderField: "Authorization") == "Bearer t"
              && start.value(forHTTPHeaderField: "X-Client-Version") == "1.2.0", "start is authenticated")

        // Bind: exactly {vapi_call_id, bind_nonce}.
        let bind = try! client.callBindRequest(callID: "01JDCALL", body: V1.BindBody(vapiCallID: "vapi-1", bindNonce: nonce),
                                               token: "t")
        check(bind.httpMethod == "POST" && bind.url?.path == "/v1/calls/01JDCALL/bind", "bind path")
        let bindBody = try! JSONSerialization.jsonObject(with: bind.httpBody!) as! [String: String]
        check(bindBody == ["vapi_call_id": "vapi-1", "bind_nonce": nonce], "bind body is the two fields only")
        check(bind.value(forHTTPHeaderField: "Idempotency-Key") == nil && bind.value(forHTTPHeaderField: "X-Workspace-Id") == nil,
              "bind headers")
        check(bind.timeoutInterval == V1Client.bindTimeout && V1Client.bindTimeout > 10, "bind waits past the server's 10 s")

        // End: POST, no body.
        let end = try! client.callEndRequest(callID: "01JDCALL", token: "t")
        check(end.httpMethod == "POST" && end.url?.path == "/v1/calls/01JDCALL/end" && end.httpBody == nil, "end shape")

        // IDs that could change the path are refused.
        for bad in ["", "a/b", "..", "a b", "x?y", String(repeating: "a", count: 129)] {
            check((try? client.callStartRequest(conversationID: bad, token: "t")) == nil, "unsafe conversation ID: \(bad)")
            check((try? client.callEndRequest(callID: bad, token: "t")) == nil, "unsafe call ID: \(bad)")
        }

        // The reply decodes; the nonce is never in a description, a debug description or a dump.
        let decoded = try! JSONDecoder().decode(V1.CallStart.self, from: Data(startJSON.utf8))
        check(decoded.callID == "01JDCALL" && decoded.generation == 3 && decoded.bindNonce == nonce, "start reply")
        check(decoded.vapiVariables == ["carvis_call_id": "01JDCALL", "bind_nonce": nonce], "vapi variables as sent")
        var dumped = ""
        dump(decoded, to: &dumped)
        var dumpedBody = ""
        dump(V1.BindBody(vapiCallID: "vapi-1", bindNonce: nonce), to: &dumpedBody)
        for text in [String(describing: decoded), String(reflecting: decoded), dumped, "\(decoded)", dumpedBody,
                     String(describing: V1.BindBody(vapiCallID: "vapi-1", bindNonce: nonce))] {
            check(!text.contains(nonce) && !text.contains("k2abc"), "nonce redacted: \(text)")
        }

        // Every holder of the nonce or the Vapi variables redacts them: the call value kept for the whole call too.
        let held = ConversationCall(generation: 1, variableValues: decoded.vapiVariables,
                                    binding: CallBinding(callID: decoded.callID, nonce: decoded.bindNonce))
        for holder: Any in [held, held.binding!, decoded, V1.BindBody(vapiCallID: "vapi-1", bindNonce: nonce)] {
            var text = ""
            dump(holder, to: &text)
            for form in [String(describing: holder), String(reflecting: holder), text] {
                check(!form.contains(nonce) && !form.contains("k2abc"), "holder redacts the nonce: \(form)")
            }
        }
        check(String(describing: held).contains("generation: 1"), "the call is still described")

        // Start over the wire: sent once, even after a 401; a 503 is voice unavailable.
        CallStub.reset([(201, startJSON)])
        let started = try? await client.startCall(conversationID: "conv-7f")
        check(started?.callID == "01JDCALL" && CallStub.seen.count == 1, "start sent once")
        check(CallStub.seen.first?.key == nil && CallStub.seen.first?.method == "POST", "no key on the wire")

        CallStub.reset([(401, "{}"), (201, startJSON)])
        do {
            _ = try await client.startCall(conversationID: "conv-7f")
            check(false, "a 401 start is not retried")
        } catch {
            check(error as? V1.Failure == .unauthorized && CallStub.seen.count == 1, "start never sent twice")
        }

        let ingress = #"{"error":{"code":"ingress_not_v2","message":"Unavailable","request_id":"r","retryable":true}}"#
        CallStub.reset([(503, ingress), (201, startJSON)])
        do {
            _ = try await client.startCall(conversationID: "conv-7f")
            check(false, "503 fails")
        } catch {
            let failure = error as? V1.Failure
            check(failure == .unavailable(code: "ingress_not_v2", retryable: true) && CallStub.seen.count == 1,
                  "503 ingress_not_v2, one attempt")
            let mapped = V1VoiceError.call(failure!)
            check(mapped.voiceUnavailable && mapped.errorDescription == V1VoiceError.unavailableMessage, "voice unavailable")
            check(mapped.problem.next == .none, "no automatic retry offered")
        }

        CallStub.reset([(201, #"{"call_id":"a/b","generation":1,"bind_nonce":"n","vapi_variables":{"x":"y"}}"#)])
        check((try? await client.startCall(conversationID: "conv-7f")) == nil, "an unsafe call ID in the reply is refused")

        CallStub.reset([(200, #"{"status":"bound"}"#)])
        do {
            try await client.bindCall(callID: "01JDCALL", vapiCallID: "vapi-1", nonce: nonce)
            check(CallStub.seen.count == 1 && CallStub.seen[0].path == "/v1/calls/01JDCALL/bind", "bind sent")
        } catch { check(false, "bind 200") }

        CallStub.reset([(204, "")])
        do {
            try await client.endCall(callID: "01JDCALL")
            check(CallStub.seen.count == 1 && CallStub.seen[0].path == "/v1/calls/01JDCALL/end", "end 204")
        } catch { check(false, "end 204") }

        // Every call failure has visible copy; none asks for an automatic retry.
        func mapped(_ failure: V1.Failure) -> V1VoiceError { V1VoiceError.call(failure) }
        func conflict(_ code: String) -> V1.Failure { .conflict(code: code, details: [:]) }
        check(mapped(conflict("conversation_ended")).problem.next == .newConversation, "conversation ended: new one")
        check(mapped(conflict("snapshot_stale")).problem.next == .reconfirmVehicle, "snapshot stale: Garage")
        check(mapped(conflict("vehicle_archived")).problem.next == .reconfirmVehicle, "archived: Garage")
        check(mapped(conflict("snapshot_stale")).problem.message == QuestionProblem.question(conflict("snapshot_stale")).message,
              "snapshot stale reads as in M4-6a")
        check(mapped(conflict("vehicle_archived")).problem.message == QuestionProblem.question(conflict("vehicle_archived")).message,
              "archived reads as in M4-6a")
        check(mapped(conflict("stale_generation")).problem.message.contains("Start a new call"), "stale generation")
        check(mapped(conflict("bind_conflict")).problem.message.contains("already connected"), "bind conflict")
        check(mapped(.forbidden).problem.message.contains("could not confirm"), "bind unverified")
        check(mapped(.rateLimited).problem.message.contains("Too many calls"), "429")
        check(mapped(.unauthorized).problem.next == .signedOut, "401")
        check(mapped(.notFound).problem.next == .newConversation, "404")
        check(mapped(.unavailable(code: "server_error", retryable: false)).voiceUnavailable, "any 5xx: voice unavailable")
        for failure in [conflict("conversation_ended"), conflict("stale_generation"), conflict("bind_conflict"), conflict("x"),
                        .forbidden, .rateLimited, .unauthorized, .notFound, .transport, .unsupportedClient,
                        .invalid(code: "validation_failed", details: [:]), .malformedResponse,
                        .unavailable(code: "ingress_not_v2", retryable: true)] {
            let error = mapped(failure)
            check(error.problem.next != .retry && !(error.errorDescription ?? "").isEmpty, "visible, not retried: \(failure)")
            check(!(error.errorDescription ?? "").contains("nonce"), "copy never mentions the nonce")
        }
        check(V1VoiceError.conversation(conflict("snapshot_stale")).problem.next == .reconfirmVehicle, "conversation open fails")

        // The switch: off unless the build says so.
        check(!V1VoiceSwitch.isOn(nil), "absent: off (legacy voice)")
        for off: Any in [false, "NO", "", "0", "off", 1] { check(!V1VoiceSwitch.isOn(off), "off: \(off)") }
        for on: Any in [true, "YES", "true", " 1 "] { check(V1VoiceSwitch.isOn(on), "on: \(on)") }

        print("V1 voice call checks passed: \(checks)")
    }
}

actor CallTokens: AccessTokenProvider {
    func accessToken(forceRefresh: Bool) async throws -> String { forceRefresh ? "t1" : "t0" }
}

final class CallStub: URLProtocol, @unchecked Sendable {
    struct Seen { let method: String?; let path: String; let key: String? }
    nonisolated(unsafe) static var script: [(Int, String)] = []
    nonisolated(unsafe) static var seen: [Seen] = []

    static func reset(_ replies: [(Int, String)]) {
        script = replies
        seen = []
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        Self.seen.append(Seen(method: request.httpMethod, path: request.url?.path ?? "",
                              key: request.value(forHTTPHeaderField: "Idempotency-Key")))
        let (status, body) = Self.script.isEmpty ? (500, "{}") : Self.script.removeFirst()
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1", headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
