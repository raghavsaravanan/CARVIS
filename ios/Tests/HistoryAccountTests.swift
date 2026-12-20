import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// swiftc V1Contract.swift V1Client.swift V1Answers.swift V1Vehicles.swift V1Jobs.swift V1Manager.swift V1History.swift V1Account.swift HistoryJourney.swift
///        AccountJourney.swift this file
/// History, feedback and the account of M4-7: every request as sent, every reply decoded, `text_available: false` as
/// neutral copy, one report per answer with no automatic retry, the deletion and restore states (the 401 → deletion
/// status path included), the owner confirmation, every 401/403/404/409/422 mapped, no double submit, and late replies
/// ignored after leaving a screen or changing workspace or account. No network: a URLProtocol stub answers.
@main
struct HistoryAccountTests {
    static func main() async {
        var checks = 0
        func check(_ value: Bool, _ description: String) {
            precondition(value, description)
            checks += 1
        }
        func decode<T: Decodable>(_ type: T.Type, _ text: String) -> T {
            try! JSONDecoder().decode(T.self, from: Data(text.utf8))
        }
        func json(_ request: URLRequest) -> [String: Any] {
            try! JSONSerialization.jsonObject(with: request.httpBody!) as! [String: Any]
        }

        let summaryJSON = #"{"id":"conv-2","status":"ended","end_reason":"superseded","created_at":"2026-12-19T10:00:00Z","last_activity_at":"2026-12-19T10:05:00Z","ended_at":"2026-12-19T10:06:00Z","vehicle":{"vehicle_id":"veh-1","snapshot_id":"snap-1","year":2030,"make":"SimMotors","model":"QZX"},"turn_count":2,"preview":"Front wheel nut torque","simulated":true,"extra":1}"#
        let turnJSON = #"{"id":"turn-1","conversation_id":"conv-2","created_at":"2026-12-19T10:01:00Z","outcome":"answered","refusal_reason":null,"question_text":"Front wheel nut torque?","answer_text":"Simulated data. 100 newton meters.","text_available":true,"evidence":[{"ordinal":1,"evidence_id":"e1","version":2,"status":"simulated","title":"Synthetic service manual","publisher":null,"revision":"Demo revision 1","page":12,"section":null,"table":null,"conditions":null}],"feedback":{"id":"fb-1","kind":"incorrect","comment":null,"created_at":"2026-12-19T10:02:00Z"},"simulated":true}"#
        let expiredJSON = #"{"id":"turn-2","conversation_id":"conv-2","created_at":"2026-09-12T10:01:00Z","outcome":"refused","refusal_reason":"unsupported","question_text":null,"answer_text":null,"text_available":false,"evidence":[],"feedback":null,"simulated":false}"#
        // The snapshot config exactly as the server builds it (migration 0005): variants under `attributes` as {state, value}.
        let serverConfig = #"{"schema_version":1,"vin":null,"year":2030,"make":"SimMotors","model":"QZX","attributes":{"trim":{"state":"known","value":"Standard"},"engine":{"state":"known","value":"2.0 L"},"market":{"state":"not_applicable"},"wheel_size":{"state":"unknown"}}}"#
        func detailJSON(id: String = "conv-2", turns: String, cursor: String? = nil, config: String = serverConfig) -> String {
            let next = cursor.map { "\"\($0)\"" } ?? "null"
            return #"{"id":"\#(id)","status":"ended","end_reason":"user","created_at":"2026-12-19T10:00:00Z","last_activity_at":"2026-12-19T10:05:00Z","ended_at":null,"vehicle":{"id":"snap-1","vehicle_id":"veh-1","vehicle_version":3,"schema_version":1,"config":\#(config),"config_hash":"h","source":"manual","confirmed_at":"2026-12-19T09:59:00Z"},"turns":{"items":[\#(turns)],"next_cursor":\#(next)},"simulated":true}"#
        }

        // MARK: Decoding

        let page = decode(V1.Page<V1.ConversationSummary>.self, #"{"items":[\#(summaryJSON)],"next_cursor":"cur-2"}"#)
        let summary = page.items[0]
        check(summary.id == "conv-2" && !summary.isOpen && summary.endReason == "superseded", "summary status")
        check(summary.vehicle.title == "2030 SimMotors QZX" && summary.turnCount == 2 && summary.simulated == true, "summary vehicle")
        check(HistoryText.preview(summary) == "Front wheel nut torque" && page.nextCursor == "cur-2", "preview and cursor")
        let noPreview = decode(V1.ConversationSummary.self, summaryJSON.replacingOccurrences(of: #""Front wheel nut torque""#, with: "null"))
        check(HistoryText.preview(noPreview) == HistoryText.textUnavailable, "no preview: neutral copy")
        let empty = decode(V1.ConversationSummary.self, summaryJSON
            .replacingOccurrences(of: #""Front wheel nut torque""#, with: "null")
            .replacingOccurrences(of: #""turn_count":2"#, with: #""turn_count":0"#))
        check(HistoryText.preview(empty) == HistoryText.noTurns, "no turns")
        let older = decode(V1.ConversationSummary.self, summaryJSON.replacingOccurrences(of: #","simulated":true"#, with: ""))
        check(older.simulated == nil, "simulated absent from an older server")

        let detail = decode(V1.ConversationDetail.self, detailJSON(turns: turnJSON + "," + expiredJSON, cursor: "AAAAAQAAAAI"))
        check(detail.vehicle.title == "2030 SimMotors QZX Standard" && detail.vehicle.vehicleVersion == 3, "snapshot title")
        func snapshotTitle(_ config: String) -> String { decode(V1.ConversationDetail.self, detailJSON(turns: "", config: config)).vehicle.title }
        check(snapshotTitle(#"{"year":2030,"make":"SimMotors","model":"QZX","attributes":{"trim":{"state":"unknown"}}}"#)
              == "2030 SimMotors QZX", "an unknown trim is not shown")
        check(snapshotTitle(#"{"year":2030,"make":"SimMotors","model":"QZX","attributes":{"trim":{"state":"not_applicable"}}}"#)
              == "2030 SimMotors QZX", "a not-applicable trim is not shown")
        check(snapshotTitle(#"{"year":2030,"make":"SimMotors","model":"QZX","attributes":{"trim":{"state":"unknown","value":"Guess"}}}"#)
              == "2030 SimMotors QZX", "only a known trim is shown, whatever else the attribute carries")
        check(snapshotTitle(#"{"year":2030,"make":"SimMotors","model":"QZX","attributes":{"trim":{"state":"known","value":"  "}}}"#)
              == "2030 SimMotors QZX", "a blank trim is not shown")
        check(snapshotTitle(#"{"year":2030,"make":"SimMotors","model":"QZX","trim":"Top level","attributes":{}}"#)
              == "2030 SimMotors QZX", "a top-level trim is not the server's shape and is not read")
        check(snapshotTitle(#"{"year":2030,"make":"SimMotors","model":"QZX"}"#) == "2030 SimMotors QZX", "no attributes")
        check(snapshotTitle(#"{"year":2030,"make":"SimMotors","model":"QZX","attributes":{"trim":{"state":"known","value":7}}}"#)
              == "2030 SimMotors QZX", "a non-text trim is not shown, and the snapshot still decodes")
        check(detail.turns.items.count == 2 && detail.turns.nextCursor == "AAAAAQAAAAI", "turn page")
        let answered = detail.turns.items[0]
        check(answered.turn.answerText == "Simulated data. 100 newton meters.", "answer verbatim")
        check(answered.feedback?.kind == .incorrect && answered.feedback?.comment == nil, "feedback on a turn")
        check(answered.turn.evidence.count == 1 && answered.turn.evidence[0].status == .simulated, "evidence reused")
        check(HistoryText.status(answered.turn) == .answered, "answered status")

        // text_available false: neutral copy, never an error; the outcome and its reason stay.
        let expired = detail.turns.items[1]
        check(!expired.turn.textAvailable && expired.turn.questionText == nil && expired.turn.answerText == nil, "text not held")
        check(HistoryText.status(expired.turn) == .refused(.unsupported), "refusal reason kept without text")
        check(HistoryText.textUnavailable == "Text no longer available", "neutral copy")
        for word in ["error", "failed", "expired", "deleted"] {
            check(!(HistoryText.textUnavailable + HistoryText.textUnavailableDetail).lowercased().contains(word),
                  "neutral copy claims nothing: \(word)")
        }
        let clarifying = decode(V1.Turn.self, expiredJSON.replacingOccurrences(of: #""outcome":"refused","refusal_reason":"unsupported""#,
                                                                               with: #""outcome":"clarification","refusal_reason":null"#))
        check(HistoryText.status(clarifying) == .refused(.clarification), "clarification")
        let errored = decode(V1.Turn.self, expiredJSON.replacingOccurrences(of: #""outcome":"refused","refusal_reason":"unsupported""#,
                                                                            with: #""outcome":"error","refusal_reason":null"#))
        check(HistoryText.status(errored) == .refused(.other("error")), "error outcome is a refusal, never an answer")
        let unknownKind = decode(V1.TurnFeedback.self, #"{"id":"f","kind":"rude","comment":"x","created_at":"2026-12-19T10:00:00Z"}"#)
        check(unknownKind.kind == .other("rude") && unknownKind.kind.title == "Reported", "unknown feedback kind kept")
        check(HistoryText.endReason("vehicle_archived") == "Ended when the vehicle was archived" && HistoryText.endReason(nil) == nil,
              "end reasons")

        let members = decode(V1.Page<V1.Member>.self, #"{"items":[{"user_id":"u-owner","email":"o@x","display_name":"Ana","role":"owner"},{"user_id":"u-tech","email":"t@x","display_name":null,"role":"member"},{"user_id":"u-admin","email":null,"display_name":null,"role":"admin"}],"next_cursor":null}"#)
        check(members.items[0].isOwner && members.items[1].name == "t@x" && members.items[2].name == "Team member", "members")
        let deleting = decode(V1.Deletion.self, #"{"status":"deleting","delete_after":"2027-01-18T10:00:00Z"}"#)
        let active = decode(V1.Deletion.self, #"{"status":"active","delete_after":null}"#)
        check(deleting.isDeleting && !active.isDeleting, "deletion status")
        check(ExportDocument.isComplete(Data(#"{"exported_at":"2026-12-19T10:00:00Z","profile":{},"workspaces":[]}"#.utf8)), "export")
        check(!ExportDocument.isComplete(Data(#"{"exported_at":"2026"#.utf8)) && !ExportDocument.isComplete(Data("[]".utf8)),
              "a partial export is refused")
        check(!ExportDocument.isComplete(Data(#"{"profile":{},"workspaces":[]}"#.utf8))
              && !ExportDocument.isComplete(Data(#"{"error":{"code":"server_error"}}"#.utf8)), "not the export document")

        // MARK: Requests

        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [HistoryStub.self]
        var client = V1Client(baseURL: URL(string: "https://api.example")!, tokens: HistoryTokens(), clientVersion: "1.2.0")
        client.session = URLSession(configuration: configuration)

        let list = try! client.conversationsRequest(workspace: "ws-1", cursor: nil, token: "t")
        check(list.httpMethod == "GET" && list.url?.path == "/v1/conversations" && list.url?.query == "limit=50", "list request")
        check(list.value(forHTTPHeaderField: "X-Workspace-Id") == "ws-1" && list.httpBody == nil, "list workspace header")
        check(try! client.conversationsRequest(workspace: "ws-1", cursor: "c2", token: "t").url?.query == "limit=50&cursor=c2",
              "list cursor")
        let read = try! client.conversationDetailRequest(id: "conv-2", workspace: "ws-1", cursor: "AAAAAQAAAAI", token: "t")
        check(read.url?.path == "/v1/conversations/conv-2" && read.url?.query == "limit=50&cursor=AAAAAQAAAAI", "detail request")
        check((try? client.conversationDetailRequest(id: "../me", workspace: nil, cursor: nil, token: "t")) == nil, "unsafe id refused")

        let body = FeedbackBody(kind: .incorrect, comment: "  Wrong value  ", commentsAllowed: true)!
        let post = try! client.createFeedbackRequest(turnID: "turn-1", body: body, key: "key-1", workspace: "ws-1", token: "t")
        check(post.httpMethod == "POST" && post.url?.path == "/v1/turns/turn-1/feedback", "feedback path")
        check(post.value(forHTTPHeaderField: "Idempotency-Key") == "key-1" && post.value(forHTTPHeaderField: "X-Workspace-Id") == "ws-1",
              "feedback headers")
        let sent = json(post)
        check(sent.count == 2 && sent["kind"] as? String == "incorrect" && sent["comment"] as? String == "Wrong value", "feedback body")
        let bare = json(try! client.createFeedbackRequest(turnID: "turn-1", body: FeedbackBody(kind: .missing, comment: "  ",
                                                                                                commentsAllowed: false)!,
                                                          key: "k", workspace: nil, token: "t"))
        check(bare.count == 1 && bare["kind"] as? String == "missing", "no comment: no comment key")
        check(FeedbackBody(kind: .unhelpful, comment: "x", commentsAllowed: false) == nil, "comment refused while comments are off")
        check(FeedbackBody(kind: .unhelpful, comment: String(repeating: "a", count: 501), commentsAllowed: true) == nil, "501 chars")
        check(FeedbackBody(kind: .unhelpful, comment: String(repeating: "a", count: 500), commentsAllowed: true) != nil, "500 chars")
        check(FeedbackBody(kind: .other("rude"), comment: nil, commentsAllowed: true) == nil, "unknown kind is never sent")
        check((try? client.createFeedbackRequest(turnID: "turn-1", body: body, key: "bad key", workspace: nil, token: "t")) == nil,
              "invalid key refused")
        let remove = try! client.deleteFeedbackRequest(turnID: "turn-1", workspace: "ws-1", token: "t")
        check(remove.httpMethod == "DELETE" && remove.httpBody == nil && remove.value(forHTTPHeaderField: "Idempotency-Key") == nil,
              "feedback delete")

        let export = try! client.exportRequest(token: "t")
        check(export.httpMethod == "GET" && export.url?.path == "/v1/me/export" && export.timeoutInterval == 330, "export waits 5 min")
        check(export.value(forHTTPHeaderField: "X-Workspace-Id") == nil, "export is user-scoped")
        let deleteMe = try! client.deleteAccountRequest(token: "t")
        check(deleteMe.httpMethod == "DELETE" && deleteMe.url?.path == "/v1/me" && deleteMe.httpBody == nil
              && deleteMe.value(forHTTPHeaderField: "Idempotency-Key") == nil, "DELETE /v1/me: no body, no key")
        check(try! client.deletionRequest(token: "t").url?.path == "/v1/me/deletion", "deletion status")
        let restore = try! client.restoreRequest(token: "t")
        check(restore.httpMethod == "POST" && restore.url?.path == "/v1/me/restore" && restore.httpBody == nil, "restore")
        let membersRequest = try! client.membersRequest(workspaceID: "ws-shop", cursor: nil, token: "t")
        check(membersRequest.url?.path == "/v1/workspaces/ws-shop/members" && membersRequest.url?.query == "limit=100"
              && membersRequest.value(forHTTPHeaderField: "X-Workspace-Id") == nil, "members: the path names the shop")
        let owner = try! client.nameOwnerRequest(workspaceID: "ws-shop", userID: "u-tech", token: "t")
        check(owner.httpMethod == "PUT" && owner.url?.path == "/v1/workspaces/ws-shop/owners/u-tech" && owner.httpBody == nil
              && owner.value(forHTTPHeaderField: "Idempotency-Key") == nil, "name owner: PUT, no body")
        check((try? client.nameOwnerRequest(workspaceID: "ws-shop", userID: "u/x", token: "t")) == nil, "unsafe member id")

        // MARK: Sends through the stub: one request each, a 401 on a write is never resent

        HistoryStub.reset([(201, #"{"id":"fb-2","turn_id":"turn-2","kind":"missing","created_at":"2026-12-19T10:03:00Z"}"#)])
        let created = try! await client.createFeedback(turnID: "turn-2", body: FeedbackBody(kind: .missing, comment: nil,
                                                                                            commentsAllowed: true)!,
                                                       key: "k-2", workspace: "ws-1")
        check(created.kind == .missing && HistoryStub.seen.count == 1 && HistoryStub.seen[0].key == "k-2", "feedback sent once")

        HistoryStub.reset([(401, "{}"), (200, #"{"status":"deleting","delete_after":"2027-01-18T10:00:00Z"}"#)])
        do {
            _ = try await client.requestDeletion()
            check(false, "a 401 on DELETE /v1/me fails")
        } catch {
            check(error as? V1.Failure == .unauthorized && HistoryStub.seen.count == 1, "DELETE /v1/me is never resent by itself")
        }
        // A 401 counts only in the session its request was sent in (SessionLedger): it may end that session once; a 401
        // of a request sent before a sign-out never ends the session that started since.
        check(client.sessions.takeUnauthorized(), "a 401 of the current session may end it")
        check(!client.sessions.takeUnauthorized(), "and only once")
        HistoryStub.reset([(401, "{}")])
        _ = try? await client.requestDeletion()
        client.sessions.end()
        check(!client.sessions.takeUnauthorized(), "a sign-out drops the ended session's 401")
        let ledger = SessionLedger()
        let lateClient = V1Client(baseURL: client.baseURL, tokens: SigningOutTokens(ledger: ledger), clientVersion: "1.2.0",
                              session: client.session, sessions: ledger)
        HistoryStub.reset([(401, "{}")])
        _ = try? await lateClient.requestDeletion()
        check(!ledger.takeUnauthorized(), "signed out while the request was in flight: its late 401 ends nothing")
        let ledgerUnit = SessionLedger()
        ledgerUnit.recordUnauthorized(sentIn: ledgerUnit.current)
        check(ledgerUnit.takeUnauthorized(), "recorded in the current session")
        let old = ledgerUnit.current
        ledgerUnit.end()
        ledgerUnit.recordUnauthorized(sentIn: old)
        check(!ledgerUnit.takeUnauthorized(), "a 401 sent in an ended session is not recorded in the new one")

        HistoryStub.reset([(401, "{}"), (401, "{}")])
        do {
            try await client.restoreAccount()
            check(false, "restore 401")
        } catch {
            check(error as? V1.Failure == .unauthorized && HistoryStub.seen.count == 1, "restore is never resent by itself")
        }
        HistoryStub.reset([(401, "{}"), (200, #"{"status":"deleting","delete_after":"2027-01-18T10:00:00Z"}"#)])
        let probed = try! await client.deletionStatus()
        check(probed.isDeleting && HistoryStub.seen.count == 2, "the deletion status is read with a fresh token")
        HistoryStub.reset([(409, #"{"error":{"code":"shop_needs_owner","message":"m","request_id":"r","retryable":false,"details":{"workspace_id":"ws-shop"}}}"#)])
        do {
            _ = try await client.requestDeletion()
        } catch {
            let problem = AccountProblem.deletion(error as? V1.Failure ?? .transport)
            check(problem.next == .nameOwner(workspaceID: "ws-shop"), "shop_needs_owner names the shop")
            check(problem.message.contains("Deletion has not been scheduled"), "a refusal ends nothing, and says so")
        }
        HistoryStub.reset([(200, #"{"exported_at":"2026-12-19T10:00:00Z","profile":{"id":"u"}}"#)])
        let document = try! await client.exportAccount()
        check(ExportDocument.isComplete(document), "export document")
        HistoryStub.reset([(200, #"{"profile":{}"#)])
        do {
            _ = try await client.exportAccount()
            check(false, "partial export")
        } catch {
            check(error as? V1.Failure == .malformedResponse, "a partial document is never shared")
        }
        HistoryStub.reset([(204, "")])
        try! await client.nameOwner(workspaceID: "ws-shop", userID: "u-tech")
        check(HistoryStub.seen.count == 1 && HistoryStub.seen[0].method == "PUT", "owner named once")

        // MARK: Error mapping

        func conflict(_ code: String, _ details: [String: String] = [:]) -> V1.Failure { .conflict(code: code, details: details) }
        func invalid(_ code: String) -> V1.Failure { .invalid(code: code, details: [:]) }
        check(HistoryProblem.read(.unauthorized).next == .signedOut, "read 401")
        check(HistoryProblem.read(.forbidden).next == .none && HistoryProblem.read(.forbidden).message.contains("not allowed"), "read 403")
        check(HistoryProblem.read(.notFound).next == .gone, "read 404")
        check(HistoryProblem.read(invalid("validation_failed")).next == .none, "read 422")
        check(HistoryProblem.read(.transport).isRetryable && HistoryProblem.read(.rateLimited).isRetryable, "read retry offered")
        check(HistoryProblem.read(.unavailable(code: "x", retryable: true)).isRetryable, "read 503")
        check(!HistoryProblem.read(.unavailable(code: "server_error", retryable: false)).isRetryable, "read 500 not retried")
        check(HistoryProblem.feedback(conflict("feedback_exists")).next == .reload, "409 feedback_exists reloads")
        check(HistoryProblem.feedback(conflict("other")).next == .reload, "other 409")
        check(HistoryProblem.feedback(invalid("feedback_comment_disabled")).next == .dropComment, "422 comments off")
        check(HistoryProblem.feedback(invalid("idempotency_key_reused")).next == .none, "422 key reused: a new key")
        check(HistoryProblem.feedback(invalid("validation_failed")).message.contains("500"), "422 comment length")
        check(HistoryProblem.feedback(.notFound).next == .gone && HistoryProblem.feedback(.unauthorized).next == .signedOut, "404, 401")
        check(HistoryProblem.feedback(.forbidden).next == .none, "feedback 403")
        check(HistoryProblem.removeFeedback(.notFound).next == .gone && HistoryProblem.removeFeedback(.transport).isRetryable,
              "remove errors")
        check(AccountProblem.deletion(conflict("shop_needs_owner", ["workspace_id": "../x"])).next == .none,
              "an unusable shop ID is never followed")
        check(AccountProblem.deletion(.rateLimited).isRetryable && AccountProblem.deletion(.unauthorized).next == .signedOut,
              "deletion 429, 401")
        check(AccountProblem.deletion(.forbidden).next == .none && AccountProblem.deletion(.notFound).next == .none, "deletion 403, 404")
        check(AccountProblem.deletion(invalid("validation_failed")).next == .none, "deletion 422")
        check(AccountProblem.restore(conflict("account_deletion_started")).next == .restoreEnded, "restore too late")
        check(AccountProblem.restore(.unauthorized).next == .signedOut, "restore 401")
        check(AccountProblem.export(.rateLimited).isRetryable && AccountProblem.export(.unavailable(code: "service_unavailable",
                                                                                                    retryable: true)).isRetryable,
              "export 429, 503")
        check(AccountProblem.export(.unavailable(code: "x", retryable: true)).message.contains("No partial export"), "no partial")
        check(AccountProblem.export(.unauthorized).next == .signedOut, "export 401")
        check(AccountProblem.members(.forbidden).next == .none && AccountProblem.members(.notFound).next == .none, "members 403, 404")
        check(AccountProblem.members(invalid("validation_failed")).next == .none, "members 422")
        check(AccountProblem.nameOwner(.forbidden).next == .reload && AccountProblem.nameOwner(.notFound).next == .reload,
              "name owner 403, 404 reload")
        check(AccountProblem.nameOwner(invalid("validation_failed")).next == .reload, "name owner 422")
        check(AccountProblem.nameOwner(conflict("x")).next == .none, "name owner 409")
        check(AccountProblem.nameOwner(.unauthorized).next == .signedOut, "name owner 401")

        // A write with no readable answer (offline, timed out, unreadable reply): the outcome is unknown, so the copy
        // never says it was not done, and Try again (an idempotent resend) settles it.
        let unknownWrites: [(String, (V1.Failure) -> (message: String, retry: Bool, unknown: Bool, title: String))] = [
            ("deletion", { let p = AccountProblem.deletion($0); return (p.message, p.isRetryable, p.outcomeUnknown, p.title("Not scheduled")) }),
            ("restore", { let p = AccountProblem.restore($0); return (p.message, p.isRetryable, p.outcomeUnknown, p.title("Not restored")) }),
            ("owner", { let p = AccountProblem.nameOwner($0); return (p.message, p.isRetryable, p.outcomeUnknown, p.title("Not changed")) }),
            ("feedback", { let p = HistoryProblem.feedback($0); return (p.message, p.isRetryable, p.outcomeUnknown, p.title("Not sent")) }),
            ("remove", { let p = HistoryProblem.removeFeedback($0); return (p.message, p.isRetryable, p.outcomeUnknown, p.title("Not removed")) }),
        ]
        for (name, problem) in unknownWrites {
            for failure in [V1.Failure.transport, .malformedResponse] {
                let shown = problem(failure)
                check(shown.unknown && shown.retry && shown.title == "Not confirmed", "\(name) \(failure): outcome unknown, Try again")
                check(shown.message.contains("cannot tell whether"), "\(name) \(failure): says the outcome is unknown")
                for claim in ["not scheduled", "not restored", "Nobody was made", "not sent", "not removed", "Nothing changed"] {
                    check(!shown.message.contains(claim), "\(name) \(failure): claims no outcome (\(claim))")
                }
            }
            // A server answer is known: the refusal says so and the title keeps its plain wording.
            let known = problem(.forbidden)
            check(!known.unknown && known.title != "Not confirmed", "\(name) 403: the outcome is known")
        }
        check(AccountProblem.deletion(.transport).message.contains("timed out"), "a timeout is named as possible")
        check(!AccountProblem.export(.transport).outcomeUnknown && AccountProblem.export(.transport).message.contains("No partial export"),
              "the export is a read: nothing changed on the server, and no partial export was shared")
        check(!AccountProblem.deletionStatus(.transport).outcomeUnknown && AccountProblem.deletionStatus(.transport).isRetryable
              && !AccountProblem.deletionStatus(.transport).message.contains("restored"),
              "Check status is a read: it never talks about restoring")
        check(AccountProblem.deletionStatus(.unauthorized).next == .signedOut, "Check status 401")

        // MARK: The list: late replies, workspace and account changes

        let alice = HistoryScope(userID: "u-a", workspaceID: "ws-1")
        var listMachine = HistoryListMachine()
        check(listMachine.beginReload() == nil, "no scope, no read")
        listMachine.reset(to: alice)
        let first = listMachine.beginReload()!
        let superseding = listMachine.beginReload()!
        check(!listMachine.receive(page, for: first), "a superseded read is ignored")
        check(listMachine.receive(page, for: superseding) && listMachine.items.count == 1 && listMachine.canLoadMore, "first page")
        let more = listMachine.beginMore()!
        check(more.cursor == "cur-2" && listMachine.beginMore() == nil, "one page at a time")
        let second = decode(V1.Page<V1.ConversationSummary>.self,
                            #"{"items":[\#(summaryJSON),\#(summaryJSON.replacingOccurrences(of: "conv-2", with: "conv-1"))],"next_cursor":null}"#)
        check(listMachine.receive(second, for: more.ticket) && listMachine.items.map(\.id) == ["conv-2", "conv-1"], "appended, no dups")
        check(!listMachine.canLoadMore, "last page")
        let pending = listMachine.beginReload()!
        listMachine.reset(to: HistoryScope(userID: "u-a", workspaceID: "ws-2"))
        check(listMachine.items.isEmpty && !listMachine.loaded, "a workspace change drops the list")
        check(!listMachine.receive(page, for: pending) && listMachine.items.isEmpty, "a late reply of the old workspace is ignored")
        let bobTicket = listMachine.beginReload()!
        listMachine.reset(to: HistoryScope(userID: "u-b", workspaceID: "ws-2"))
        check(!listMachine.fail(HistoryProblem.read(.transport), for: bobTicket) && listMachine.problem == nil,
              "a late failure of another account is ignored")
        listMachine.reset(to: nil)
        check(listMachine.beginReload() == nil && listMachine.items.isEmpty, "signed out: nothing held, nothing read")
        var filterMachine = HistoryListMachine()
        filterMachine.reset(to: alice)
        _ = filterMachine.receive(second, for: filterMachine.beginReload()!)
        check(filterMachine.filtered("qzx").count == 2 && filterMachine.filtered("wheel nut").count == 2
              && filterMachine.filtered("brakes").isEmpty && filterMachine.filtered("  ").count == 2, "find a loaded conversation")
        check(filterMachine.sections(filterMachine.items).count == 1, "grouped by day")

        // MARK: The detail: closed screens ignore late replies

        var detailMachine = HistoryDetailMachine(conversationID: "conv-2", scope: alice)
        let open = detailMachine.beginReload()!
        check(!detailMachine.receive(detail, for: open, current: HistoryScope(userID: "u-a", workspaceID: "ws-9")),
              "a reply after a workspace change is ignored")
        let open2 = detailMachine.beginReload()!
        check(detailMachine.receive(detail, for: open2, current: alice) && detailMachine.turns.count == 2, "detail read")
        check(detailMachine.canLoadMore, "more turns")
        let moreTurns = detailMachine.beginMore()!
        detailMachine.close()
        check(!detailMachine.receive(detail, for: moreTurns.ticket, current: alice), "a reply after leaving the screen is ignored")
        check(detailMachine.beginReload() == nil && detailMachine.beginMore() == nil, "a closed screen reads nothing")
        check(!detailMachine.reopen() && detailMachine.turns.count == 2, "back on screen: what was held stays")
        check(!detailMachine.receive(detail, for: moreTurns.ticket, current: alice), "the read from before stays dropped")
        detailMachine.close()
        var other = HistoryDetailMachine(conversationID: "conv-9", scope: alice)
        let otherTicket = other.beginReload()!
        check(!other.receive(detail, for: otherTicket, current: alice), "a reply for another conversation is ignored")
        check(other.fail(HistoryProblem.read(.notFound), for: otherTicket, current: alice) && other.gone, "404: gone, shown in place")
        detailMachine = HistoryDetailMachine(conversationID: "conv-2", scope: alice)
        _ = detailMachine.receive(detail, for: detailMachine.beginReload()!, current: alice)
        detailMachine.setFeedback(nil, turnID: "turn-1")
        check(detailMachine.turns[0].feedback == nil, "the feedback on the screen follows the server")

        // MARK: Feedback: one report, no double submit, manual retry with the same key

        var keys = 0
        func nextKey() -> String { keys += 1; return "key-\(keys)" }
        var feedback = FeedbackMachine(turnID: "turn-2", existing: nil)
        let draftBody = FeedbackBody(kind: .incorrect, comment: nil, commentsAllowed: true)!
        let draft = feedback.submit(draftBody, newKey: nextKey)!
        check(draft.key == "key-1" && feedback.isBusy, "sending")
        check(feedback.submit(draftBody, newKey: nextKey) == nil, "no double submit while sending")
        check(!feedback.beginRemove(), "no removal while sending")
        feedback.fail(HistoryProblem.feedback(.transport), for: draft)
        check(feedback.canRetry, "a retry is offered, not sent")
        let again = feedback.retry()!
        check(again.key == "key-1" && keys == 1, "the retry reuses the key")
        feedback.fail(HistoryProblem.feedback(.rateLimited), for: again)
        let resend = feedback.submit(draftBody, newKey: nextKey)!
        check(resend.key == "key-1", "the same draft resent keeps its key")
        feedback.fail(HistoryProblem.feedback(.transport), for: resend)
        let changed = feedback.submit(FeedbackBody(kind: .missing, comment: nil, commentsAllowed: true)!, newKey: nextKey)!
        check(changed.key == "key-2", "another draft gets another key")
        let late = V1.FeedbackCreated.self
        let wrongTurn = decode(late, #"{"id":"fb","turn_id":"turn-1","kind":"missing","created_at":"2026-12-19T10:00:00Z"}"#)
        check(!feedback.receive(wrongTurn, for: changed), "a reply for another turn is ignored")
        check(!feedback.receive(created, for: draft), "a late reply of an earlier draft is ignored")
        check(feedback.receive(created, for: changed) && feedback.existing?.id == "fb-2" && !feedback.isBusy, "report sent")
        check(feedback.submit(draftBody, newKey: nextKey) == nil, "one report per answer")
        check(feedback.beginRemove() && !feedback.beginRemove(), "one removal at a time")
        feedback.removeFailed(HistoryProblem.removeFeedback(.transport))
        check(feedback.existing != nil && feedback.problem != nil, "a failed removal keeps the report")
        check(feedback.beginRemove(), "remove again, by hand")
        feedback.removed()
        check(feedback.existing == nil && feedback.submit(draftBody, newKey: nextKey)?.key == "key-3",
              "after a removal a new report gets a new key: the waiting retry was discarded")
        var exists = FeedbackMachine(turnID: "turn-1", existing: nil)
        let racing = exists.submit(draftBody, newKey: nextKey)!
        exists.fail(HistoryProblem.feedback(.conflict(code: "feedback_exists", details: [:])), for: racing)
        check(!exists.canRetry && exists.retry() == nil, "feedback_exists is never resent")
        exists.sync(answered.feedback)
        check(exists.existing?.id == "fb-1" && exists.problem == nil, "the reload shows the existing report")
        var off = FeedbackMachine(turnID: "turn-1", existing: nil)
        let withComment = off.submit(FeedbackBody(kind: .incorrect, comment: "c", commentsAllowed: true)!, newKey: nextKey)!
        off.fail(HistoryProblem.feedback(invalid("feedback_comment_disabled")), for: withComment)
        check(off.retry() == nil && off.problem?.next == .dropComment, "comments off: not resent, the comment is dropped by hand")
        off.dismissProblem()
        check(off.phase == .idle, "back to the form")

        // MARK: Deletion: the 401 → deletion-status path, schedule, restore

        check(DeletionGate.after401(.success(deleting)) == .pendingDeletion(deleting), "401 while deleting: show the status")
        check(DeletionGate.after401(.success(active)) == .signOut, "401 while active: sign in again")
        check(DeletionGate.after401(.failure(.unauthorized)) == .signOut, "401 again: sign in again")
        check(DeletionGate.after401(.failure(.transport)) == .signOut, "probe offline: sign in again")

        // The probe's reply belongs to the session that asked: dropped after a sign-out or a change of user, so it never
        // shows a deletion screen once signed out, nor signs out a session that started since.
        let asked = SessionStamp(epoch: 3, userID: "u-alice", active: true)
        check(DeletionGate.after401(.success(deleting), asked: asked, now: asked) == .pendingDeletion(deleting),
              "same session: the status is shown")
        check(DeletionGate.after401(.success(active), asked: asked, now: asked) == .signOut, "same session: sign in again")
        let signedOut = SessionStamp(epoch: 4, userID: nil, active: false)
        check(DeletionGate.after401(.success(deleting), asked: asked, now: signedOut) == nil, "signed out meanwhile: dropped")
        check(DeletionGate.after401(.failure(.unauthorized), asked: asked, now: signedOut) == nil,
              "signed out meanwhile: no second sign-out")
        check(DeletionGate.after401(.success(deleting), asked: asked, now: SessionStamp(epoch: 3, userID: "u-alice", active: false))
              == nil, "the session is no longer active: dropped")
        check(DeletionGate.after401(.success(deleting), asked: asked, now: SessionStamp(epoch: 3, userID: "u-bob", active: true))
              == nil, "another user: dropped")
        check(DeletionGate.after401(.failure(.unauthorized), asked: asked, now: SessionStamp(epoch: 4, userID: "u-alice", active: true))
              == nil, "signed out and in again as the same user: the new session is not signed out")
        check(!SessionStamp(epoch: 3, userID: nil, active: false).admits(replyTo: SessionStamp(epoch: 3, userID: nil, active: false)),
              "nothing is applied while signed out")
        check(SessionStamp(epoch: 0, userID: nil, active: true).admits(replyTo: SessionStamp(epoch: 0, userID: nil, active: true)),
              "loading the account (no user yet) applies its own reply")
        // A `DELETE /v1/me` reply shows the deletion status only in the session that sent it (it must not show A's deletion
        // after sign-out, nor clear B's session).
        check(DeletionGate.enters(deleting, asked: asked, now: asked), "same session: the deletion status is shown")
        check(!DeletionGate.enters(active, asked: asked, now: asked), "an active account shows no deletion status")
        check(!DeletionGate.enters(deleting, asked: asked, now: signedOut), "signed out meanwhile: no deletion status")
        check(!DeletionGate.enters(deleting, asked: asked, now: SessionStamp(epoch: 4, userID: "u-bob", active: true)),
              "another user signed in meanwhile: their session is left alone")

        var request = DeletionRequestMachine()
        check(!request.canSubmit("delete") && !request.canSubmit("DELET") && !request.canSubmit(""), "typed confirmation required")
        check(DeletionRequestMachine.confirms("  DELETE "), "spaces ignored")
        check(request.submit("DELETE") && request.isSending, "sending")
        check(!request.submit("DELETE"), "no double submit")
        request.fail(AccountProblem.deletion(conflict("shop_needs_owner", ["workspace_id": "ws-shop"])))
        check(request.phase == .failed(AccountProblem.deletion(conflict("shop_needs_owner", ["workspace_id": "ws-shop"]))),
              "the refusal is shown")
        check(request.submit("DELETE"), "sent again only by hand")
        check(!request.receive(active), "a reply that is not deleting is not a scheduled deletion")
        check(request.submit("DELETE") && request.receive(deleting) && request.phase == .scheduled(deleting), "scheduled")
        check(!request.submit("DELETE"), "nothing after scheduling")

        var status = DeletionStatusMachine(deleting)
        let now = ISO8601DateFormatter().date(from: "2026-12-19T10:00:00Z")!
        check(status.daysLeft(now: now) == 30, "days left")
        check(status.beginRestore() && !status.beginRestore() && !status.beginRefresh(), "one restore at a time")
        status.restoreFailed(AccountProblem.restore(.transport))
        check(status.problem?.isRetryable == true && status.canRestore, "a failed restore is offered again by hand")
        check(status.beginRestore(), "restore again")
        status.restoreFailed(AccountProblem.restore(conflict("account_deletion_started")))
        check(status.phase == .ended && !status.canRestore && !status.beginRestore(), "too late: only sign out")
        var restoring = DeletionStatusMachine(deleting)
        _ = restoring.beginRestore()
        restoring.restored()
        check(restoring.phase == .restored, "restored")
        var refreshing = DeletionStatusMachine(deleting)
        check(refreshing.beginRefresh(), "check status")
        refreshing.refreshed(active)
        check(refreshing.phase == .restored, "restored elsewhere")
        check(DeletionStatusMachine(active).daysLeft(now: now) == nil, "no date, no count")

        // MARK: Export

        var exportMachine = ExportMachine()
        let ticket = exportMachine.start()!
        check(exportMachine.start() == nil, "one export at a time")
        exportMachine.clear()
        check(!exportMachine.receive(document, ticket: ticket) && exportMachine.phase == .idle, "a reply after Cancel is dropped")
        let ticket2 = exportMachine.start()!
        check(exportMachine.receive(document, ticket: ticket2) && exportMachine.phase == .ready(document), "ready")
        exportMachine.clear()
        check(exportMachine.phase == .idle, "the document is not held after Done or sign-out")
        let ticket3 = exportMachine.start()!
        check(exportMachine.fail(AccountProblem.export(.rateLimited), ticket: ticket3), "a failure is shown")
        check(exportMachine.start() != nil, "try again by hand")

        // MARK: Owner promotion: an explicit confirmation of exactly one person

        var promotion = OwnerPromotionMachine(workspaceID: "ws-shop", callerID: "u-owner")
        let owner0 = members.items[0], tech = members.items[1], admin = members.items[2]
        check(!promotion.eligible(owner0) && promotion.eligible(tech) && promotion.eligible(admin), "eligible members")
        check(!promotion.choose(owner0), "an owner is not offered")
        let selfMember = decode(V1.Member.self, #"{"user_id":"u-owner","email":null,"display_name":null,"role":"admin"}"#)
        check(!promotion.eligible(selfMember), "never the caller")
        check(promotion.confirm("u-tech") == nil, "nothing is sent without the confirmation")
        check(promotion.choose(tech) && promotion.phase == .confirming(tech), "confirmation names the person")
        check(promotion.confirm("u-admin") == nil, "a confirmation for someone else sends nothing")
        promotion.cancel()
        check(promotion.phase == .idle && promotion.confirm("u-tech") == nil, "cancel sends nothing")
        _ = promotion.choose(tech)
        check(promotion.confirm("u-tech") == tech && promotion.isSending, "sent once")
        check(promotion.confirm("u-tech") == nil && !promotion.choose(admin), "no double submit")
        check(!promotion.named("u-admin"), "a reply for someone else is ignored")
        promotion.fail(AccountProblem.nameOwner(.notFound), userID: "u-tech")
        check(promotion.phase == .failed(tech, AccountProblem.nameOwner(.notFound)), "404 shown")
        promotion.dismiss()
        _ = promotion.choose(tech)
        _ = promotion.confirm("u-tech")
        check(promotion.named("u-tech") && promotion.phase == .named(tech), "named")

        print("History and account checks passed: \(checks)")
    }
}

/// Ends the session while the request is in flight (after the request read its session), like a sign-out mid-request.
struct SigningOutTokens: AccessTokenProvider {
    let ledger: SessionLedger
    func accessToken(forceRefresh: Bool) async throws -> String {
        ledger.end()
        return "t0"
    }
}

actor HistoryTokens: AccessTokenProvider {
    func accessToken(forceRefresh: Bool) async throws -> String { forceRefresh ? "t1" : "t0" }
}

final class HistoryStub: URLProtocol, @unchecked Sendable {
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
