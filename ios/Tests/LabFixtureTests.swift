import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The Design Lab's fixture backend answers every route the app calls with the shape the app's own decoders read, for
/// every persona and state: each reply here is decoded with the exact type the store or view uses.
/// swiftc -D DEBUG V1Contract.swift V1Client.swift V1Answers.swift V1Vehicles.swift V1Jobs.swift V1Manager.swift
///   V1History.swift V1Account.swift V1Calls.swift SupabaseAuth.swift HistoryJourney.swift AccountJourney.swift
///   LabFixtureData.swift LabFixtureServer.swift this file
private struct LabTestTokens: AccessTokenProvider {
    func accessToken(forceRefresh: Bool) async throws -> String { "lab-access-test-0" }
}

@main
struct LabFixtureTests {
    static func main() {
        var checks = 0
        func check(_ value: Bool, _ description: String) {
            precondition(value, description)
            checks += 1
        }

        let now = ISO8601DateFormatter().date(from: "2026-12-20T10:00:00Z")!
        let client = V1Client(baseURL: LabFixtureServer.apiBaseURL, tokens: LabTestTokens(), clientVersion: "1.0.0")

        func request(_ method: V1Client.Method, _ path: String, query: [URLQueryItem] = [], body: Encodable? = nil,
                     workspace: String? = nil, key: String? = nil, token: String = "lab-access-test-0") -> URLRequest {
            try! client.makeRequest(method, path, query: query, body: body, workspace: workspace, idempotencyKey: key,
                                    token: token, timeout: 20)
        }
        func send(_ server: LabFixtureServer, _ request: URLRequest) -> LabHTTPReply {
            server.handle(LabHTTPRequest(request))
        }
        func text(_ reply: LabHTTPReply) -> String {
            switch reply {
            case .offline: "offline"
            case .response(let status, let body): "\(status) \(String(decoding: body, as: UTF8.self))"
            }
        }
        func decode<T: Decodable>(_ type: T.Type, _ reply: LabHTTPReply, _ what: String,
                                  status expected: ClosedRange<Int> = 200...201) -> T {
            guard let status = reply.status, expected.contains(status), let body = reply.body else {
                preconditionFailure("\(what): unexpected reply \(text(reply))")
            }
            do {
                let value = try JSONDecoder().decode(T.self, from: body)
                checks += 1
                return value
            } catch {
                preconditionFailure("\(what): \(T.self) does not decode: \(error)\n\(text(reply))")
            }
        }
        func failure(_ reply: LabHTTPReply) -> V1.Failure? {
            guard let status = reply.status, !(200...299).contains(status) else { return nil }
            return V1.Failure.from(status: status, body: reply.body)
        }
        let limit = [URLQueryItem(name: "limit", value: "100")]
        let historyLimit = HistoryPath.pageQuery(nil)

        // MARK: Reads, for every persona and state

        for persona in LabPersona.allCases {
            for state in LabState.allCases {
                let tag = "\(persona.rawValue)/\(state.rawValue)"
                let server = LabFixtureServer(persona: persona, state: state, screen: nil, now: now, clock: { now })
                let world = server.current

                // The account reads answer in every state, so the shell appears.
                let me = decode(V1.Me.self, send(server, request(.get, "/v1/me")), "\(tag) me")
                check(me.id == world.me.id && me.features?.feedbackComment == true, "\(tag): me")
                let workspaces = decode(V1.Page<V1.Workspace>.self, send(server, request(.get, "/v1/workspaces", query: limit)),
                                        "\(tag) workspaces").items
                check(workspaces.count == (persona == .personal ? 1 : 2), "\(tag): workspace count")
                check(workspaces.allSatisfy { $0.simulated == true }, "\(tag): every workspace is simulated")
                if persona == .owner {
                    check(ShellRole(membershipRole: workspaces[0].role, isShop: workspaces[0].kind == .shop) == .manager,
                          "owner opens the manager shell")
                } else if persona == .technician {
                    check(workspaces[0].kind == .shop && workspaces[0].role == "member", "technician is a shop member")
                }

                let reads: [(String, URLRequest)] = workspaces.flatMap { workspace -> [(String, URLRequest)] in
                    [("coverage", request(.get, "/v1/coverage", workspace: workspace.id)),
                     ("vehicles", request(.get, "/v1/vehicles", query: limit, workspace: workspace.id)),
                     ("conversations", request(.get, HistoryPath.conversations, query: historyLimit, workspace: workspace.id)),
                     ("integrations", try! client.integrationsRequest(workspaceID: workspace.id, token: "lab-access-test-0"))]
                }
                switch state {
                case .offline:
                    for (name, read) in reads { check(send(server, read) == .offline, "\(tag): \(name) is offline") }
                    check(send(server, request(.get, "/v1/me/deletion")) == .offline, "\(tag): deletion is offline")
                    continue
                case .error:
                    for (name, read) in reads {
                        check(failure(send(server, read)) == .unavailable(code: "service_unavailable", retryable: true),
                              "\(tag): \(name) is a retryable 503 envelope")
                    }
                    continue
                case .normal, .empty:
                    break
                }
                let empty = state == .empty

                for workspace in workspaces {
                    let w = "\(tag) \(workspace.name)"
                    let coverage = decode(V1.Coverage.self, send(server, request(.get, "/v1/coverage", workspace: workspace.id)),
                                          "\(w) coverage")
                    check(empty ? coverage.items.isEmpty : (coverage.items.count == 4 && coverage.anySimulated),
                          "\(w): coverage")
                    let vehicles = decode(V1.Page<V1.Vehicle>.self,
                                          send(server, request(.get, "/v1/vehicles", query: limit, workspace: workspace.id)),
                                          "\(w) vehicles").items
                    let archived = decode(V1.Page<V1.Vehicle>.self,
                                          send(server, request(.get, "/v1/vehicles",
                                                               query: limit + [URLQueryItem(name: "include_archived", value: "true")],
                                                               workspace: workspace.id)), "\(w) archived vehicles").items
                    check(vehicles.allSatisfy { !$0.isArchived } && archived.count >= vehicles.count, "\(w): archived filter")
                    check(empty == vehicles.isEmpty, "\(w): vehicles")
                    for vehicle in vehicles {
                        let one = decode(V1.Vehicle.self, send(server, request(.get, "/v1/vehicles/\(vehicle.id)",
                                                                               workspace: workspace.id)), "\(w) vehicle")
                        check(one == vehicle, "\(w): vehicle read")
                        _ = decode(V1.Page<V1.Job>.self,
                                   send(server, try! client.vehicleJobsRequest(vehicleID: vehicle.id, workspaceID: workspace.id,
                                                                               cursor: nil, token: "lab-access-test-0")),
                                   "\(w) vehicle jobs")
                    }

                    let summaries = decode(V1.Page<V1.ConversationSummary>.self,
                                           send(server, request(.get, HistoryPath.conversations, query: historyLimit,
                                                                workspace: workspace.id)), "\(w) history").items
                    let newest = decode(V1.Page<V1.Conversation>.self,
                                        send(server, request(.get, "/v1/conversations",
                                                             query: [URLQueryItem(name: "limit", value: "1")],
                                                             workspace: workspace.id)), "\(w) newest conversation").items
                    check(newest.count <= 1 && newest.first?.id == summaries.first?.id, "\(w): newest conversation")
                    for summary in summaries {
                        let detail = decode(V1.ConversationDetail.self,
                                            send(server, request(.get, try! HistoryPath.conversation(summary.id),
                                                                 query: historyLimit, workspace: workspace.id)),
                                            "\(w) conversation detail")
                        check(detail.turns.items.count == summary.turnCount && detail.vehicle.id == summary.vehicle.snapshotID,
                              "\(w): detail matches its summary")
                        for turn in detail.turns.items.map(\.turn) where turn.textAvailable {
                            check(turn.answerText?.hasPrefix(LabAnswers.label) == true, "\(w): answers are labelled simulated")
                            check(turn.evidence.allSatisfy { $0.status == .simulated }, "\(w): evidence is simulated")
                        }
                    }
                    let integrations = decode(V1.Integrations.self,
                                              send(server, try! client.integrationsRequest(workspaceID: workspace.id,
                                                                                           token: "lab-access-test-0")),
                                              "\(w) integrations")
                    check(integrations.items.map(\.id) == ["nhtsa_vpic", "shop_system", "motor", "carvis_brain"],
                          "\(w): integrations")

                    if workspace.kind == .shop {
                        let jobs = decode(V1.Page<V1.Job>.self,
                                          send(server, try! client.jobsRequest(workspaceID: workspace.id, cursor: nil,
                                                                               token: "lab-access-test-0")), "\(w) jobs").items
                        check(empty == jobs.isEmpty, "\(w): jobs")
                        check(jobs.allSatisfy(\.simulated), "\(w): jobs are simulated")
                        for job in jobs {
                            check(decode(V1.Job.self, send(server, try! client.jobRequest(id: job.id, token: "lab-access-test-0")),
                                         "\(w) job") == job, "\(w): job read")
                            _ = decode(V1.Page<V1.Observation>.self,
                                       send(server, try! client.observationsRequest(jobID: job.id, cursor: nil,
                                                                                    token: "lab-access-test-0")),
                                       "\(w) observations")
                        }
                        if !empty {
                            let statuses = Set(jobs.map(\.status))
                            check(statuses.isSuperset(of: [.scheduled, .inProgress, .completed, .cancelled]),
                                  "\(w): every job status")
                            if persona == .technician {
                                check(jobs.allSatisfy { $0.assigneeUserID == me.id }, "technician sees only their jobs")
                            }
                            if persona == .owner {
                                check(Set(jobs.compactMap(\.assigneeUserID)).count >= 3 && jobs.contains { $0.assigneeUserID == nil },
                                      "owner sees several technicians and an unassigned job")
                                let unacknowledged = jobs.flatMap { job in
                                    decode(V1.Page<V1.Observation>.self,
                                           send(server, try! client.observationsRequest(jobID: job.id, cursor: nil,
                                                                                        token: "lab-access-test-0")),
                                           "observations").items.filter { !$0.isAcknowledged }
                                }
                                check(unacknowledged.count >= 2, "owner has unacknowledged observations")
                            }
                        }
                    }
                    let members = send(server, try! client.membersRequest(workspaceID: workspace.id, cursor: nil,
                                                                          token: "lab-access-test-0"))
                    let invitations = send(server, try! client.invitationsRequest(workspaceID: workspace.id, cursor: nil,
                                                                                  token: "lab-access-test-0"))
                    if workspace.role == "owner" {
                        let list = decode(V1.Page<V1.Member>.self, members, "\(w) members").items
                        check(empty || list.contains { $0.isOwner }, "\(w): members")
                        if workspace.kind == .shop {
                            let pending = decode(V1.Page<V1.Invitation>.self, invitations, "\(w) invitations").items
                            check(empty == pending.isEmpty, "\(w): invitations")
                            if !empty {
                                check(list.count >= 4 && list.contains { $0.displayName == nil && $0.name.contains("@") },
                                      "\(w): team with a member shown by email")
                                check(Set(pending.map(\.status)).isSuperset(of: ["pending", "accepted", "revoked", "expired"]),
                                      "\(w): every invitation status")
                            }
                        }
                    } else {
                        check(failure(members) == .forbidden, "\(w): members are for owners")
                    }
                }

                if !empty {
                    let shop = workspaces.first { $0.kind == .shop }
                    let home = shop ?? workspaces[0]
                    let history = decode(V1.Page<V1.ConversationSummary>.self,
                                         send(server, request(.get, HistoryPath.conversations, query: historyLimit,
                                                              workspace: home.id)), "history").items
                    if persona != .owner {
                        check((3...5).contains(history.count), "\(tag): 3 to 5 conversations")
                        var outcomes: [AnswerStatus] = []
                        for summary in history {
                            let detail = decode(V1.ConversationDetail.self,
                                                send(server, request(.get, try! HistoryPath.conversation(summary.id),
                                                                     query: historyLimit, workspace: home.id)), "detail")
                            outcomes += detail.turns.items.map { HistoryText.status($0.turn) }
                        }
                        check(outcomes.contains(.answered) && outcomes.contains(.refused(.unsupported))
                              && outcomes.contains(.refused(.clarification)), "\(tag): answers, a refusal and a clarification")
                        check(history.first?.isOpen == true, "\(tag): the newest conversation is open")
                    }
                }
                let deletion = decode(V1.Deletion.self, send(server, request(.get, "/v1/me/deletion")), "\(tag) deletion")
                check(!deletion.isDeleting, "\(tag): account active")
                let export = send(server, request(.get, AccountPath.export))
                check(export.status == 200 && ExportDocument.isComplete(export.body ?? Data()), "\(tag): export")
            }
        }

        // MARK: Writes, normal state

        for persona in LabPersona.allCases {
            let tag = persona.rawValue
            let server = LabFixtureServer(persona: persona, state: .normal, screen: nil, now: now, clock: { now })
            let world = server.current
            let me = world.me
            let plan = LabSessionPlan(persona: persona, screen: nil, world: world)
            guard let home = plan.selectedWorkspaceID else { preconditionFailure("\(tag): a workspace is selected") }
            check(plan.signedIn && plan.acknowledgedCoverageKeys.contains("carvis.coverageAcknowledged.\(me.id).\(home)"),
                  "\(tag): signed in, coverage acknowledged")

            // The active vehicle GarageStore reads is current for the served vehicle (Call tab has a vehicle).
            let vehicles = decode(V1.Page<V1.Vehicle>.self,
                                  send(server, request(.get, "/v1/vehicles", query: limit, workspace: home)), "vehicles").items
            guard let active = plan.activeVehicles["carvis.activeVehicle.\(me.id).\(home)"],
                  let car = vehicles.first(where: { active.isCurrent(for: $0) }) else {
                preconditionFailure("\(tag): an active confirmed vehicle")
            }
            check(vehicles.contains { $0.id != car.id }, "\(tag): another vehicle in the Garage")

            // Garage
            let proposal = decode(V1.DecodeResult.self,
                                  send(server, request(.post, "/v1/vehicles/decode", body: ["vin": "SMLAB9A8B7C6D5E4F"],
                                                       workspace: home)), "decode")
            check(proposal.provisional && VehicleDraft(decode: proposal).source == "vin_decode", "decode is a proposal")
            var draft = VehicleDraft()
            draft.year = "2020"
            draft.make = "SimMotors"
            draft.model = "Sim Van"
            let created = decode(V1.Vehicle.self, send(server, request(.post, "/v1/vehicles", body: draft.create()!,
                                                                        workspace: home, key: "lab-create-1")), "create")
            check(decode(V1.Vehicle.self, send(server, request(.post, "/v1/vehicles", body: draft.create()!, workspace: home,
                                                               key: "lab-create-1")), "replay") == created,
                  "a create replays with its key")
            var edit = VehicleEdit(vehicle: created)
            edit.draft.model = "Sim Van LWB"
            let updated = decode(V1.Vehicle.self, send(server, request(.patch, "/v1/vehicles/\(created.id)", body: edit.patch()!,
                                                                        workspace: home)), "update")
            check(updated.version == created.version + 1 && updated.model == "Sim Van LWB", "update bumps the version")
            check(failure(send(server, request(.patch, "/v1/vehicles/\(created.id)", body: edit.patch()!, workspace: home)))
                  == .conflict(code: "vehicle_version_conflict", details: ["vehicle_id": created.id]), "a stale edit conflicts")
            struct Version: Encodable { let version: Int }
            let snapshot = decode(V1.Snapshot.self, send(server, request(.post, "/v1/vehicles/\(updated.id)/confirm",
                                                                          body: Version(version: updated.version),
                                                                          workspace: home, key: "lab-confirm-1")), "confirm")
            check(snapshot.vehicleID == updated.id && snapshot.vehicleVersion == updated.version, "confirm binds the version")
            check(send(server, request(.delete, "/v1/vehicles/\(updated.id)", workspace: home)).status == 204, "archive")
            let restored = decode(V1.Vehicle.self, send(server, request(.post, "/v1/vehicles/\(updated.id)/restore",
                                                                         body: Version(version: updated.version),
                                                                         workspace: home)), "restore")
            check(!restored.isArchived && restored.version == updated.version + 1, "restore")

            // Typed questions on the active vehicle's open conversation, then a new one.
            let open = decode(V1.Page<V1.Conversation>.self,
                              send(server, request(.get, "/v1/conversations", query: [URLQueryItem(name: "limit", value: "1")],
                                                   workspace: home)), "open conversation").items
            let reusable = ConversationChoice.reusable(open, snapshotID: active.snapshotID)
            check(persona == .owner ? reusable == nil : reusable != nil, "\(tag): the open conversation is reused")
            struct Start: Encodable {
                let vehicleSnapshotID: String
                enum CodingKeys: String, CodingKey { case vehicleSnapshotID = "vehicle_snapshot_id" }
            }
            let conversation = decode(V1.Conversation.self,
                                      send(server, request(.post, "/v1/conversations",
                                                           body: Start(vehicleSnapshotID: active.snapshotID),
                                                           workspace: home, key: "lab-conversation-1")), "new conversation")
            check(conversation.isOpen && conversation.vehicle.snapshotID == active.snapshotID, "new conversation")
            if let reusable {
                let old = decode(V1.ConversationDetail.self, send(server, request(.get, try! HistoryPath.conversation(reusable.id),
                                                                                  workspace: home)), "superseded")
                check(old.status == "ended" && old.endReason == "superseded", "a new conversation supersedes the open one")
            }
            func ask(_ question: String, key: String) -> V1.QuestionReply {
                decode(V1.QuestionReply.self, send(server, try! client.questionRequest(
                    conversationID: conversation.id, body: QuestionBody(question)!, key: key, token: "lab-access-test-0")),
                    "ask \(question)")
            }
            let answered = ask("What is the front wheel nut torque?", key: "lab-q-1")
            check(answered.status == .answered && answered.isSimulated && !answered.evidence.isEmpty
                  && answered.text.contains("143") && answered.turn?.answerText == answered.text, "torque is answered with a source")
            check(answered.evidence.allSatisfy { EvidenceStatusText.text($0.status, simulated: true).hasPrefix("Simulated") }
                  && SourceLocator.line(answered.evidence[0]) == "SimMotors (fictional) · 1 · page 12", "source locator")
            check(ask("What is the front wheel nut torque?", key: "lab-q-1") == answered, "a question replays with its key")
            let refused = ask("Please refuse this one", key: "lab-q-2")
            check(refused.status == .refused(.unsupported) && refused.evidence.isEmpty && refused.turn?.outcome == "refused",
                  "a refusal")
            check(ask("Can you clarify?", key: "lab-q-3").status == .refused(.clarification), "a clarification")

            // Voice call routes.
            let call = decode(V1.CallStart.self, send(server, try! client.callStartRequest(conversationID: conversation.id,
                                                                                            token: "lab-access-test-0")),
                              "call start")
            check(V1CallPath.isSafeID(call.callID) && !call.vapiVariables.isEmpty, "call start")
            check(send(server, try! client.callBindRequest(callID: call.callID,
                                                           body: V1.BindBody(vapiCallID: "lab-vapi", bindNonce: call.bindNonce),
                                                           token: "lab-access-test-0")).status == 204, "call bind")
            check(send(server, try! client.callEndRequest(callID: call.callID, token: "lab-access-test-0")).status == 204,
                  "call end")

            // Feedback on the new turn, then the detail shows the turns and the report.
            let turnID = answered.turn!.id
            let body = FeedbackBody(kind: .missing, comment: "Lab report", commentsAllowed: true)!
            let report = decode(V1.FeedbackCreated.self, send(server, try! client.createFeedbackRequest(
                turnID: turnID, body: body, key: "lab-feedback-1", workspace: home, token: "lab-access-test-0")), "feedback")
            check(report.turnID == turnID && report.kind == .missing, "feedback created")
            check(failure(send(server, try! client.createFeedbackRequest(turnID: turnID, body: body, key: "lab-feedback-2",
                                                                         workspace: home, token: "lab-access-test-0")))
                  == .conflict(code: "feedback_exists", details: [:]), "a second report conflicts")
            let detail = decode(V1.ConversationDetail.self, send(server, request(.get, try! HistoryPath.conversation(conversation.id),
                                                                                 workspace: home)), "detail after")
            check(detail.turns.items.count == 3 && detail.turns.items[0].feedback?.comment == "Lab report", "detail reflects writes")
            check(send(server, try! client.deleteFeedbackRequest(turnID: turnID, workspace: home, token: "lab-access-test-0"))
                  .status == 204, "feedback removed")

            // Jobs
            if persona == .technician {
                let jobs = decode(V1.Page<V1.Job>.self, send(server, try! client.jobsRequest(workspaceID: home, cursor: nil,
                                                                                             token: "lab-access-test-0")),
                                  "jobs").items
                guard let job = jobs.first(where: { $0.status == .scheduled && $0.vehicleID == car.id }) else {
                    preconditionFailure("a scheduled job on the active vehicle")
                }
                let started = decode(V1.Job.self, send(server, try! client.startJobRequest(
                    id: job.id, body: JobStartBody(version: job.version, vehicleSnapshotID: active.snapshotID),
                    token: "lab-access-test-0")), "start")
                check(started.status == .inProgress && started.vehicleSnapshotID == active.snapshotID, "job started")
                let observation = decode(V1.Observation.self, send(server, try! client.createObservationRequest(
                    jobID: job.id, body: ObservationBody(text: "Lab observation"), key: "lab-observation-1",
                    token: "lab-access-test-0")), "observation")
                check(observation.text == "Lab observation" && !observation.isAcknowledged, "observation sent")
                let completed = decode(V1.Job.self, send(server, try! client.completeJobRequest(
                    id: job.id, body: JobCompleteBody(version: started.version, summary: "Lab summary"),
                    token: "lab-access-test-0")), "complete")
                check(completed.status == .completed && completed.completionSummary == "Lab summary", "job completed")
                let mine = decode(V1.Job.self, send(server, try! client.createJobRequest(
                    workspaceID: home, body: JobCreateBody(vehicleID: car.id, title: "Lab job", reference: "")!,
                    key: "lab-job-1", token: "lab-access-test-0")), "create job")
                check(mine.assigneeUserID == me.id && mine.status == .scheduled, "a technician's job is their own")
                let deletion = decode(V1.Deletion.self, send(server, request(.delete, AccountPath.me)), "request deletion")
                check(deletion.isDeleting, "deletion scheduled")
                check(failure(send(server, request(.get, "/v1/me"))) == .unauthorized, "a deleting account gets 401")
                check(send(server, request(.post, AccountPath.restore)).status == 204, "restore")
                _ = decode(V1.Me.self, send(server, request(.get, "/v1/me")), "me after restore")
            }
            if persona == .owner {
                let sam = LabPeople.sam.id
                let assigned = decode(V1.Job.self, send(server, try! client.managerCreateJobRequest(
                    workspaceID: home,
                    body: ManagerJobCreateBody(vehicleID: car.id, title: "Lab manager job", reference: "SIM-RO-2001",
                                               assigneeUserID: sam)!, key: "lab-job-2", token: "lab-access-test-0")),
                                      "manager create")
                check(assigned.assigneeUserID == sam, "a manager assigns")
                let unassigned = decode(V1.Job.self, send(server, try! client.patchJobRequest(
                    id: assigned.id, body: .assign(version: assigned.version, assigneeUserID: nil), token: "lab-access-test-0")),
                    "unassign")
                check(unassigned.assigneeUserID == nil && unassigned.version == assigned.version + 1, "unassigned")
                let cancelled = decode(V1.Job.self, send(server, try! client.patchJobRequest(
                    id: assigned.id, body: .cancel(version: unassigned.version), token: "lab-access-test-0")), "cancel")
                check(cancelled.status == .cancelled, "cancelled")
                guard let waiting = world.observations.first(where: { $0.acknowledgedAt == nil }) else {
                    preconditionFailure("an unacknowledged observation")
                }
                let acknowledged = decode(V1.Observation.self, send(server, try! client.acknowledgeRequest(
                    observationID: waiting.id, token: "lab-access-test-0")), "acknowledge")
                check(acknowledged.acknowledgedBy == me.id, "acknowledged")
                let invitation = decode(V1.CreatedInvitation.self, send(server, try! client.createInvitationRequest(
                    workspaceID: home, token: "lab-access-test-0")), "invite")
                check(invitation.token.utf8.count == 43 && invitation.link == "carvis://invite/\(invitation.token)"
                      && invitation.token.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber) }, "an invitation token")
                let revoked = decode(V1.Invitation.self, send(server, try! client.revokeInvitationRequest(
                    id: invitation.invitation.id, token: "lab-access-test-0")), "revoke")
                check(revoked.status == "revoked" && revoked.revokedAt != nil, "revoked")
                check(failure(send(server, request(.delete, AccountPath.me)))
                      == .conflict(code: "shop_needs_owner", details: ["workspace_id": home]), "the only owner names another first")
                check(send(server, try! client.nameOwnerRequest(workspaceID: home, userID: LabPeople.morgan.id,
                                                                token: "lab-access-test-0")).status == 204, "name an owner")
                check(decode(V1.Deletion.self, send(server, request(.delete, AccountPath.me)), "delete").isDeleting,
                      "then deletion is scheduled")
            }
            if persona == .personal {
                let shop = decode(V1.Workspace.self, send(server, try! client.createShopRequest(
                    body: ShopCreateBody(name: "Riley's demo shop", simulated: true)!, key: "lab-shop-1",
                    token: "lab-access-test-0")), "create shop")
                check(shop.kind == .shop && shop.role == "owner" && shop.demonstration, "a demonstration shop")
                let token = String(repeating: "a", count: 43)
                let joined = decode(V1.Workspace.self, send(server, try! client.acceptInvitationRequest(
                    body: InvitationAcceptBody(token: token), token: "lab-access-test-0")), "accept")
                check(joined.role == "member", "joined a shop")
                let now = decode(V1.Page<V1.Workspace>.self, send(server, request(.get, "/v1/workspaces", query: limit)),
                                 "workspaces after").items
                check(now.count == 3, "the new workspaces are listed")
            }
        }

        // MARK: Screens

        for persona in LabPersona.allCases {
            let tag = persona.rawValue
            for screen in ["signin", "code", "codeerror", "youresin", "signedout"] {
                let server = LabFixtureServer(persona: persona, state: .normal, screen: screen, now: now)
                let plan = LabSessionPlan(persona: persona, screen: screen, world: server.current)
                check(!plan.signedIn && plan.selectedWorkspaceID == nil, "\(tag) \(screen): signed out")
                check(!plan.activeVehicles.isEmpty, "\(tag) \(screen): the vehicle is ready for after sign-in")
            }
            let chooser = LabFixtureServer(persona: persona, state: .normal, screen: "workspaces", now: now)
            let choosing = LabSessionPlan(persona: persona, screen: "workspaces", world: chooser.current)
            check(choosing.signedIn && choosing.selectedWorkspaceID == nil, "\(tag): workspace chooser")
            check(decode(V1.Page<V1.Workspace>.self, send(chooser, request(.get, "/v1/workspaces", query: limit)),
                         "chooser").items.count == 2, "\(tag): the chooser has two rows")
            let disclosure = LabSessionPlan(persona: persona, screen: "coverage",
                                            world: LabFixtureServer(persona: persona, state: .normal, screen: "coverage",
                                                                    now: now).current)
            check(disclosure.selectedWorkspaceID != nil && disclosure.acknowledgedCoverageKeys.isEmpty, "\(tag): coverage screen")

            // Deletion: /v1/me answers 401 and the probe a pending deletion, which the app shows.
            let deleting = LabFixtureServer(persona: persona, state: .normal, screen: "deletion", now: now)
            check(failure(send(deleting, request(.get, "/v1/me"))) == .unauthorized, "\(tag): deleting account gets 401")
            check(failure(send(deleting, request(.get, "/v1/workspaces"))) == .unauthorized, "\(tag): all but account routes")
            let pending = decode(V1.Deletion.self, send(deleting, request(.get, "/v1/me/deletion")), "\(tag) deletion probe")
            check(DeletionGate.after401(.success(pending)) == .pendingDeletion(pending)
                  && DeletionStatusMachine(pending).daysLeft(now: now) == 29, "\(tag): the deletion status screen")
            check(send(deleting, request(.post, AccountPath.restore)).status == 204, "\(tag): restore")
            _ = decode(V1.Me.self, send(deleting, request(.get, "/v1/me")), "\(tag) me after restore")

            // No bearer token: 401.
            let server = LabFixtureServer(persona: persona, state: .normal, screen: nil, now: now)
            var anonymous = request(.get, "/v1/me")
            anonymous.setValue(nil, forHTTPHeaderField: "Authorization")
            check(failure(send(server, anonymous)) == .unauthorized, "\(tag): a request without a token is refused")
        }

        // MARK: Sign-in (Supabase Auth REST)

        let server = LabFixtureServer(persona: .technician, state: .offline, screen: "signin", now: now)
        let auth = SupabaseAuth(projectURL: LabFixtureServer.authURL, publishableKey: LabFixtureServer.publishableKey)
        func status(_ request: URLRequest) -> Int { send(server, request).status ?? 0 }
        func tokens(_ request: URLRequest) -> SupabaseAuth.Tokens? {
            let reply = send(server, request)
            return try? SupabaseAuth.tokens(status: reply.status ?? 0, body: reply.body ?? Data(), now: now)
        }
        check(status(auth.requestCode(email: "jordan.lee@simmotors.example", codeChallenge: "challenge")) == 200,
              "send code (state offline does not touch sign-in)")
        check(status(auth.requestCode(email: "jordan.lee@simmotors.example")) == 200, "send code without PKCE")
        check((try? SupabaseAuth.check(status: status(auth.requestCode(email: "unknown@simmotors.example")))) == nil,
              "an unknown address is refused")
        for code in LabFixtureServer.acceptedCodes {
            check(tokens(auth.verify(email: "jordan.lee@simmotors.example", code: code)) != nil, "code \(code) signs in")
        }
        let wrong = send(server, auth.verify(email: "jordan.lee@simmotors.example", code: "654321"))
        do {
            _ = try SupabaseAuth.tokens(status: wrong.status ?? 0, body: wrong.body ?? Data(), now: now)
            preconditionFailure("a wrong code signs in")
        } catch {
            check(error as? SupabaseAuth.Failure == .rejected, "a wrong code is rejected")
        }
        guard let session = tokens(auth.verify(email: "jordan.lee@simmotors.example", code: "123456")) else {
            preconditionFailure("sign in")
        }
        check(!session.needsRefresh(now: now.addingTimeInterval(7 * 86_400)), "tokens last for weeks")
        check(tokens(auth.refresh(session.refreshToken)) != nil, "refresh")
        check(tokens(auth.refresh("not-a-lab-token")) == nil, "an unknown refresh token is refused")
        check(tokens(auth.exchange(authCode: "lab-code", codeVerifier: "verifier")) != nil, "sign-in link exchange")
        check(status(auth.signOut(accessToken: session.accessToken)) == 204, "sign out")
        check(LabFixtureServer.handles(LabFixtureServer.apiBaseURL.appendingPathComponent("v1/me"))
              && !LabFixtureServer.handles(URL(string: "https://api.vapi.ai/call")), "only lab hosts are intercepted")
        let latency = LabFixtureServer.latency(for: LabHTTPRequest(request(.get, "/v1/me")))
        check((250...450).contains(latency)
              && latency == LabFixtureServer.latency(for: LabHTTPRequest(request(.get, "/v1/me"))), "deterministic latency")
        check(LabID.make("a") == LabID.make("a") && LabID.make("a") != LabID.make("b")
              && HistoryPath.isSafeID(LabID.make("a")) && LabID.make("a").count == 36, "lab IDs")

        print("Lab fixture checks passed: \(checks)")
    }
}
