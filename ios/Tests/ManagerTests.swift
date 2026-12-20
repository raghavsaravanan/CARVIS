import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// swiftc V1Contract.swift V1Client.swift V1Vehicles.swift V1Jobs.swift JobJourney.swift V1Manager.swift ShellTabs.swift
///        ManagerJourney.swift this file
/// The manager's mobile journey of M4-10 and the onboarding demonstration: every manager request as sent, every reply
/// decoded, navigation and controls from the server role only, simulated shops labelled and their invitations scoped,
/// invitation states, every 403, 404, 409 and 422 shown, and no write sent twice by itself. No network: a URLProtocol
/// stub answers.
@main
struct ManagerTests {
    static func main() async {
        var checks = 0
        func check(_ value: Bool, _ description: String) {
            precondition(value, description)
            checks += 1
        }
        func json(_ request: URLRequest) -> [String: Any] {
            try! JSONSerialization.jsonObject(with: request.httpBody!) as! [String: Any]
        }
        /// The same keys with the same string or integer values (Linux-safe: no Objective-C bridging).
        func same(_ a: [String: Any], _ b: [String: Any]) -> Bool {
            Set(a.keys) == Set(b.keys) && a.keys.allSatisfy { "\(a[$0]!)" == "\(b[$0]!)" }
        }
        func decode<T: Decodable>(_ type: T.Type, _ text: String) -> T {
            try! JSONDecoder().decode(T.self, from: Data(text.utf8))
        }
        func jobJSON(id: String = "job-1", status: String = "scheduled", version: Int = 2, assignee: String? = "u-tech",
                     simulated: Bool = true) -> String {
            let a = assignee.map { "\"\($0)\"" } ?? "null"
            return #"{"id":"\#(id)","workspace_id":"ws-1","vehicle_id":"veh-1","vehicle_snapshot_id":null,"title":"Front brake service","reference":"1042","assignee_user_id":\#(a),"status":"\#(status)","created_by":"u-owner","created_at":"2026-12-19T10:00:00Z","started_at":null,"completed_at":null,"completed_by":null,"completion_summary":null,"version":\#(version),"simulated":\#(simulated)}"#
        }
        func job(_ id: String = "job-1", _ status: String = "scheduled", assignee: String? = "u-tech") -> V1.Job {
            decode(V1.Job.self, jobJSON(id: id, status: status, assignee: assignee))
        }
        func observation(_ id: String, job: String = "job-1", at: String = "2026-12-19T10:05:00Z", acknowledged: Bool = false,
                         text: String? = "Rear pads show wear") -> V1.Observation {
            let t = text.map { "\"\($0)\"" } ?? "null"
            let ack = acknowledged ? #""u-owner""# : "null"
            let ackAt = acknowledged ? #""2026-12-19T10:40:00Z""# : "null"
            return decode(V1.Observation.self, #"{"id":"\#(id)","work_order_id":"\#(job)","author_user_id":"u-tech","text":\#(t),"text_available":\#(text != nil),"created_at":"\#(at)","acknowledged_by":\#(ack),"acknowledged_at":\#(ackAt),"simulated":true}"#)
        }
        func workspace(kind: String = "shop", role: String = "owner", simulated: Bool? = false, demonstration: Bool? = false) -> V1.Workspace {
            var fields = [#""id":"ws-1""#, #""kind":"\#(kind)""#, #""name":"Northline Auto""#, #""role":"\#(role)""#,
                          #""created_at":"2026-12-19T09:00:00Z""#]
            if let simulated { fields.append(#""simulated":\#(simulated)"#) }
            if let demonstration { fields.append(#""demonstration":\#(demonstration)"#) }
            return decode(V1.Workspace.self, "{" + fields.joined(separator: ",") + "}")
        }
        let token = String(repeating: "A", count: 40) + "b_-"
        let invitationJSON = #"{"id":"inv-1","workspace_id":"ws-1","role":"member","status":"pending","created_by":"u-owner","created_at":"2026-12-19T10:00:00Z","expires_at":"2026-12-26T10:00:00Z","revoked_at":null,"accepted_by":null,"accepted_at":null,"simulated":true}"#
        let createdJSON = String(invitationJSON.dropLast()) + #","token":"\#(token)","link":"carvis://invite/\#(token)"}"#

        // MARK: Decoding

        let demo = workspace(simulated: true, demonstration: true)
        check(demo.demonstration && demo.simulated == true, "demonstration marker decoded")
        check(!workspace(simulated: nil, demonstration: nil).demonstration, "an older server: not a demonstration")
        let member = decode(V1.Member.self, #"{"user_id":"u-tech","email":"tyler@example.com","display_name":"Tyler","role":"member","x":1}"#)
        check(member.userID == "u-tech" && member.name == "Tyler" && member.role == "member", "member decoded")
        check(decode(V1.Member.self, #"{"user_id":"u","email":"a@b.c","display_name":null,"role":"admin"}"#).name == "a@b.c",
              "member name falls back to the email")
        check(decode(V1.Member.self, #"{"user_id":"u","email":null,"display_name":null,"role":"admin"}"#).name == "Team member",
              "never an ID as a name")
        let invitation = decode(V1.Invitation.self, invitationJSON)
        check(invitation.status == "pending" && invitation.simulated && invitation.expiresAt == "2026-12-26T10:00:00Z", "invitation")
        let created = decode(V1.CreatedInvitation.self, createdJSON)
        check(created.invitation == invitation && created.token == token && created.link == "carvis://invite/\(token)",
              "created invitation carries its token once")
        let integrations = decode(V1.Integrations.self, #"{"items":[{"id":"nhtsa_vpic","status":"available","simulated":false},{"id":"shop_system","status":"not_connected","simulated":true},{"id":"motor","status":"licence_required","simulated":false},{"id":"carvis_brain","status":"synthetic","simulated":true}]}"#)
        check(integrations.items.map(\.id) == ["nhtsa_vpic", "shop_system", "motor", "carvis_brain"], "integrations")
        check(decode(V1.Page<V1.Member>.self, #"{"items":[],"next_cursor":"c"}"#).nextCursor == "c", "member page")

        // MARK: Requests, built as sent

        let client = V1Client(baseURL: URL(string: "https://api.example.test")!, tokens: ManagerTokens(), clientVersion: "1.0.0")
        let shop = ShopCreateBody(name: "  Northline Auto ", simulated: true)!
        let createShop = try! client.createShopRequest(body: shop, key: "k-1", token: "t")
        check(createShop.httpMethod == "POST" && createShop.url?.path == "/v1/workspaces", "create shop route")
        check(createShop.value(forHTTPHeaderField: "Idempotency-Key") == "k-1", "create shop sends a key")
        check(createShop.value(forHTTPHeaderField: "X-Workspace-Id") == nil, "no workspace header on create shop")
        let shopBody = json(createShop)
        check(shopBody["name"] as? String == "Northline Auto" && shopBody["simulated"] as? Bool == true && shopBody.count == 2,
              "create shop body: trimmed name, simulated, nothing else")
        check(ShopCreateBody(name: "   ", simulated: true) == nil, "blank shop name refused")
        check(ShopCreateBody(name: String(repeating: "x", count: 101), simulated: false) == nil, "101 characters refused")
        check(ShopCreateBody(name: String(repeating: "x", count: 100), simulated: false) != nil, "100 characters accepted")
        check((try? client.createShopRequest(body: shop, key: "bad key", token: "t")) == nil, "a bad key is refused")

        let accept = try! client.acceptInvitationRequest(body: InvitationAcceptBody(token: token), token: "t")
        check(accept.httpMethod == "POST" && accept.url?.path == "/v1/invitations/accept", "accept route")
        check(accept.value(forHTTPHeaderField: "Idempotency-Key") == nil, "accept sends no key")
        check(same(json(accept), ["token": token]), "accept body is the token only")

        let assigned = ManagerJobCreateBody(vehicleID: "veh-1", title: " Brake service ", reference: "", assigneeUserID: "u-tech")!
        let createJob = try! client.managerCreateJobRequest(workspaceID: "ws-1", body: assigned, key: "k-2", token: "t")
        check(createJob.url?.path == "/v1/workspaces/ws-1/jobs" && createJob.value(forHTTPHeaderField: "Idempotency-Key") == "k-2",
              "manager create: route and key")
        check(same(json(createJob), ["vehicle_id": "veh-1", "title": "Brake service", "assignee_user_id": "u-tech"]),
              "manager create body: assignee, no empty reference")
        let unassigned = ManagerJobCreateBody(vehicleID: "veh-1", title: "Inspection", reference: "1043", assigneeUserID: nil)!
        let unassignedBody = json(try! client.managerCreateJobRequest(workspaceID: "ws-1", body: unassigned, key: "k", token: "t"))
        check(unassignedBody["assignee_user_id"] == nil && unassignedBody["reference"] as? String == "1043", "unassigned job omits the field")
        check(ManagerJobCreateBody(vehicleID: "veh-1", title: "x", reference: "", assigneeUserID: "../me") == nil, "unsafe assignee")
        check(ManagerJobCreateBody(vehicleID: "veh-1", title: "", reference: "", assigneeUserID: nil) == nil, "blank title")

        let reassign = try! client.patchJobRequest(id: "job-1", body: .assign(version: 3, assigneeUserID: "u-alex"), token: "t")
        check(reassign.httpMethod == "PATCH" && reassign.url?.path == "/v1/jobs/job-1", "assign route")
        check(same(json(reassign), ["version": 3, "assignee_user_id": "u-alex"]), "assign body")
        check(reassign.value(forHTTPHeaderField: "Idempotency-Key") == nil, "assign is guarded by its version, no key")
        let unassign = json(try! client.patchJobRequest(id: "job-1", body: .assign(version: 3, assigneeUserID: nil), token: "t"))
        check(unassign.count == 2 && unassign["assignee_user_id"] is NSNull, "unassign sends an explicit null")
        let cancel = json(try! client.patchJobRequest(id: "job-1", body: .cancel(version: 4), token: "t"))
        check(same(cancel, ["version": 4, "status": "cancelled"]), "cancel body: exactly one change")

        let ack = try! client.acknowledgeRequest(observationID: "obs-1", token: "t")
        check(ack.httpMethod == "POST" && ack.url?.path == "/v1/observations/obs-1/acknowledge" && ack.httpBody == nil,
              "acknowledge: route, no body")
        let history = try! client.vehicleJobsRequest(vehicleID: "veh-1", workspaceID: "ws-1", cursor: "c1", token: "t")
        check(history.url?.path == "/v1/vehicles/veh-1/jobs" && history.value(forHTTPHeaderField: "X-Workspace-Id") == "ws-1",
              "service history: route and workspace header")
        check(history.url?.query == "limit=100&cursor=c1", "service history paging")
        let members = try! client.membersRequest(workspaceID: "ws-1", cursor: nil, token: "t")
        check(members.httpMethod == "GET" && members.url?.path == "/v1/workspaces/ws-1/members" && members.url?.query == "limit=100",
              "members route")
        let invitations = try! client.invitationsRequest(workspaceID: "ws-1", cursor: nil, token: "t")
        check(invitations.url?.path == "/v1/workspaces/ws-1/invitations", "invitations route")
        let invite = try! client.createInvitationRequest(workspaceID: "ws-1", token: "t")
        check(invite.httpMethod == "POST" && invite.httpBody == nil && invite.value(forHTTPHeaderField: "Idempotency-Key") == nil,
              "invite: no body and never a key")
        let revoke = try! client.revokeInvitationRequest(id: "inv-1", token: "t")
        check(revoke.httpMethod == "DELETE" && revoke.url?.path == "/v1/invitations/inv-1", "revoke route")
        let integrationsRequest = try! client.integrationsRequest(workspaceID: "ws-1", token: "t")
        check(integrationsRequest.url?.path == "/v1/workspaces/ws-1/integrations", "integrations route")
        for bad in ["", "../x", "a/b", "a?b", "a b"] {
            check((try? client.membersRequest(workspaceID: bad, cursor: nil, token: "t")) == nil, "unsafe workspace ID refused: \(bad)")
            check((try? client.revokeInvitationRequest(id: bad, token: "t")) == nil, "unsafe invitation ID refused: \(bad)")
            check((try? client.acknowledgeRequest(observationID: bad, token: "t")) == nil, "unsafe observation ID refused: \(bad)")
        }

        // MARK: Sends over a stub: one request each, nothing resent

        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [ManagerStub.self]
        var stubbed = client
        stubbed.session = URLSession(configuration: config)

        ManagerStub.reset([(201, #"{"id":"ws-9","kind":"shop","name":"Demo","role":"owner","created_at":"2026-12-19T10:00:00Z","simulated":true,"demonstration":true}"#)])
        let made = try! await stubbed.createShop(body: shop, key: "k-shop")
        check(made.demonstration && made.role == "owner" && ShopKind(made) == .demonstration, "created demonstration shop")
        check(ManagerStub.seen.map(\.key) == ["k-shop"], "create shop sent once with its key")

        ManagerStub.reset([(201, createdJSON)])
        let invited = try! await stubbed.createInvitation(workspaceID: "ws-1")
        check(invited.token == token && ManagerStub.seen.count == 1 && ManagerStub.seen[0].key == nil, "invite once, no key")

        ManagerStub.reset([(503, #"{"error":{"code":"service_unavailable","message":"m","request_id":"r","retryable":true}}"#)])
        do { _ = try await stubbed.createInvitation(workspaceID: "ws-1"); check(false, "a 503 must fail") } catch {
            check(error as? V1.Failure == .unavailable(code: "service_unavailable", retryable: true), "503 surfaces")
        }
        check(ManagerStub.seen.count == 1, "a failed invite is not resent")

        ManagerStub.reset([(401, "{}"), (200, jobJSON())])
        do { _ = try await stubbed.patchJob(id: "job-1", body: .cancel(version: 2)); check(false, "401 must fail") } catch {
            check(error as? V1.Failure == .unauthorized, "401 on a write")
        }
        check(ManagerStub.seen.count == 1, "a 401 on a keyless write is never retried")

        ManagerStub.reset([(409, #"{"error":{"code":"invitation_unavailable","message":"m","request_id":"r","retryable":false,"details":{"reason":"expired"}}}"#)])
        do { _ = try await stubbed.acceptInvitation(body: InvitationAcceptBody(token: token)); check(false, "409 must fail") } catch {
            let failure = error as? V1.Failure
            check(failure == .conflict(code: "invitation_unavailable", details: ["reason": "expired"]), "accept 409 decoded with reason")
            check(ManagerProblem.from(failure!, during: .accept).message.contains("expired"), "expired invitation copy")
        }

        ManagerStub.reset([(200, #"{"id":"obs-1","work_order_id":"job-1","author_user_id":"u-tech","text":"Rear pads","text_available":true,"created_at":"2026-12-19T10:05:00Z","acknowledged_by":"u-owner","acknowledged_at":"2026-12-19T10:40:00Z","simulated":true}"#)])
        let acknowledged = try! await stubbed.acknowledge(observationID: "obs-1")
        check(acknowledged.isAcknowledged && ManagerStub.seen.map(\.method) == ["POST"], "acknowledged once")

        ManagerStub.reset([(200, #"{"items":[\#(jobJSON(status: "completed"))],"next_cursor":null}"#)])
        let page = try! await stubbed.vehicleJobsPage(vehicleID: "veh-1", workspaceID: "ws-1", cursor: nil)
        check(page.items.count == 1 && page.items[0].status == .completed && ManagerStub.seen[0].workspace == "ws-1", "history page")

        // MARK: Role navigation and control visibility

        check(ShellTab.tabs(role: ShellRole(membershipRole: "owner"), view: .manageShop) == [.workspace, .jobs, .call, .team], "owner")
        check(ShellTab.tabs(role: ShellRole(membershipRole: "admin"), view: .manageShop) == [.workspace, .jobs, .call, .team], "admin")
        check(ShellTab.tabs(role: ShellRole(membershipRole: "member"), view: .manageShop) == [.workspace, .garage, .call, .history],
              "a member never gets the manager tabs, whatever view was asked for")
        check(ShellTab.tabs(role: .manager, view: .myWork) == [.workspace, .garage, .call, .history], "My work: technician tabs")
        check(ShellTab.effectiveView(role: .technician, requested: .manageShop) == .myWork, "a technician is always in My work")
        let shopOwner = ManagerAccess(userID: "u", role: "owner", kind: .real)
        let personalOwner = ManagerAccess(userID: "u", role: "owner", kind: .personal)
        check(RoleSwitchCopy.choices(for: .manager, access: shopOwner) == [.manageShop, .myWork], "a manager can switch")
        check(RoleSwitchCopy.choices(for: .technician, access: ManagerAccess(userID: "u", role: "member", kind: .real)).isEmpty,
              "a technician has no switch")
        check(RoleSwitchCopy.choices(for: .manager, access: personalOwner).isEmpty, "no switch where canSwitchView is false")

        // A personal workspace: its membership role is always `owner`, but there is no shop to manage.
        check(ShellRole(membershipRole: "owner", isShop: false) == .technician, "personal owner gets the technician shell")
        check(ShellRole(membershipRole: "admin", isShop: false) == .technician, "never a manager outside a shop")
        check(ShellRole(membershipRole: "owner", isShop: true) == .manager && ShellRole(membershipRole: "member", isShop: true) == .technician,
              "shop roles unchanged")
        for view in [ShellView.manageShop, .myWork] {
            check(ShellTab.tabs(role: ShellRole(membershipRole: "owner", isShop: false), view: view) == [.workspace, .garage, .call, .history],
                  "personal workspace: no Jobs or Team tab")
        }
        check(!personalOwner.canManageJobs && !personalOwner.canSwitchView && !personalOwner.canSeeIntegrations, "personal manages nothing")
        check(ManagerUnavailable.status(.personal) == "Not available in a personal workspace", "personal copy restored")
        check(ManagerUnavailable.jobs(.personal).contains("shop workspace") && ManagerUnavailable.team(.personal).contains("shop"),
              "personal copy says why")
        check(ManagerUnavailable.status(.real) == "Not available to your role", "a member is told it is the role")
        check(!RoleSwitchCopy.footer.lowercased().contains("permission"), "the switch claims no authority")

        let owner = ManagerAccess(userID: "u-owner", role: "owner", kind: .real)
        let admin = ManagerAccess(userID: "u-admin", role: "admin", kind: .real)
        let tech = ManagerAccess(userID: "u-tech", role: "member", kind: .real)
        let personal = ManagerAccess(userID: "u-owner", role: "owner", kind: .personal)
        check(owner.canManageJobs && owner.canAcknowledge && owner.canListMembers && owner.canInvite && owner.canSwitchView, "owner")
        check(admin.canManageJobs && admin.canAcknowledge && !admin.canListMembers && admin.canInvite && admin.assigneeLimitNote != nil,
              "admin: no member list, told why")
        check(!tech.canManageJobs && !tech.canAcknowledge && !tech.canListMembers && !tech.canInvite && !tech.canSeeInvitations
              && !tech.canSwitchView && tech.assigneeLimitNote == nil, "a technician gets no manager control")
        check(!personal.isManager && !personal.canInvite, "the owner of a personal workspace manages nothing")
        check(ManagerAccess(userID: "u", role: "owner", kind: .fixture).canManageJobs
              && !ManagerAccess(userID: "u", role: "owner", kind: .fixture).canInvite, "fixture shop: jobs yes, invitations no")
        check(ManagerAccess(userID: "u", role: "owner", kind: .demonstration).canInvite, "demonstration shop: invitations work")
        let team = [decode(V1.Member.self, #"{"user_id":"u-owner","email":null,"display_name":"George","role":"owner"}"#), member]
        check(owner.assigneeChoices(members: team) == [.nobody, .member(id: "u-owner", name: "You"), .member(id: "u-tech", name: "Tyler")],
              "owner chooses among the team")
        check(owner.assigneeChoices(members: nil) == [.nobody, .member(id: "u-owner", name: "You")], "members not loaded: self or nobody")
        check(admin.assigneeChoices(members: team) == [.nobody, .member(id: "u-admin", name: "You")], "admin: self or nobody")
        check(tech.assigneeChoices(members: team) == [.nobody], "a technician is offered no one")
        check(AssigneeChoice.nobody.userID == nil && AssigneeChoice.member(id: "u", name: "x").userID == "u", "choice IDs")
        check(AssigneeText.text(nil, me: "u-owner", members: team) == "Unassigned", "unassigned")
        check(AssigneeText.text("u-owner", me: "u-owner", members: nil) == "You", "you")
        check(AssigneeText.text("u-tech", me: "u-owner", members: team) == "Tyler", "named from the team list")
        check(AssigneeText.text("u-tech", me: "u-admin", members: nil) == "A technician", "no list: never a guessed name")

        let myJobs = MyWork.jobs([job("a", "completed", assignee: "u-owner"), job("b", "scheduled", assignee: "u-owner"),
                                  job("c", "in_progress", assignee: "u-tech"), job("d", "in_progress", assignee: "u-owner")],
                                 me: "u-owner")
        check(myJobs.map(\.id) == ["d", "b", "a"], "My work: only my jobs, open first")
        check(MyWork.jobs([job()], me: nil).isEmpty, "no user: no jobs")

        // MARK: Simulated label and invitation scope

        check(ShopKind(workspace(simulated: true, demonstration: true)) == .demonstration, "demonstration")
        check(ShopKind(workspace(simulated: true, demonstration: false)) == .fixture, "fixture")
        check(ShopKind(workspace(simulated: false, demonstration: false)) == .real, "real")
        check(ShopKind(workspace(simulated: nil, demonstration: nil)) == .real, "older server: real shop, not labelled simulated")
        check(ShopKind(workspace(kind: "personal", simulated: false)) == .personal && ShopKind(nil) == .personal, "personal")
        check(ShopKind.demonstration.label?.contains("Simulated") == true && ShopKind.fixture.label?.contains("Simulated") == true,
              "every simulated shop is labelled")
        check(ShopKind.real.label == nil && !ShopKind.real.isSimulated, "a real shop is never labelled simulated")
        let counts = ["a": 2, "b": 0, "c": 0, "all": 2]
        check(FilterVisibility.shown(["a", "b", "c", "all"], count: { counts[$0] }, selected: "c", always: "all") == ["a", "c", "all"],
              "empty filters hide, except the selected one and All")
        check(FilterVisibility.shown(["a", "b"], count: { _ in nil }, selected: "a", always: "b") == ["a", "b"],
              "before counts are known every filter shows")
        let scope = ShopKind.demonstration.invitationScope(shopName: "Demo")
        check(scope.contains("Demo only") && scope.contains("simulated") && scope.contains("never gives access to a real shop"),
              "a demonstration invitation says it admits only to that shop")
        check(ShopKind.fixture.invitationsUnavailableReason != nil && !ShopKind.fixture.invitationsAvailable, "fixture: unavailable, why")
        let demoShare = InviteShare.message(shopName: "Demo", created: created, kind: .demonstration)
        check(demoShare.contains("simulated") && demoShare.contains(created.link) && demoShare.contains(token), "share text")
        check(!InviteShare.message(shopName: "N", created: created, kind: .real).contains("simulated"), "a real invite is not simulated")
        for text in [demoShare, scope] {
            for claim in ["sent to", "emailed", "notified", "verified"] { check(!text.lowercased().contains(claim), "no claim: \(claim)") }
        }

        // MARK: Invitation state and codes

        check(InvitationState("pending").canRevoke && InvitationState("pending").title == "Pending", "pending can be revoked")
        for raw in ["accepted", "revoked", "expired", "weird"] { check(!InvitationState(raw).canRevoke, "\(raw) cannot be revoked") }
        check(InvitationState("weird") == .other && InvitationState("expired").title == "Expired", "states")
        check(InviteToken.parse(token) == token && InviteToken.parse("  \(token)\n") == token, "a bare code")
        check(InviteToken.parse("carvis://invite/\(token)") == token, "a pasted link")
        check(InviteToken.parse("CARVIS://INVITE/\(token)") == token, "scheme and host are case-insensitive")
        for bad in ["", "short", token + "x", String(token.dropLast()) + "!", "https://carvis.app/invite/\(token)",
                    "carvis://auth-callback/\(token)", "carvis://invite/\(token)/x", "carvis://invite/\(token)?a=1",
                    "carvis://invite/\(token)#x", "carvis://invite/"] {
            check(InviteToken.parse(bad) == nil, "refused before any request: \(bad)")
        }
        check(InviteToken.fromURL(URL(string: "carvis://auth-callback?code=abc")!) == nil, "the sign-in callback is not an invitation")
        check(InviteToken.fromURL(URL(string: "carvis://invite/\(token)")!) == token, "an opened link")

        // MARK: Job links (M4-13): carvis://job/<id>, an opaque ID only, opened after sign-in

        let jobID = "0f8fad5b-d9cb-469f-a165-70867728950e"
        check(JobLink.fromURL(URL(string: "carvis://job/\(jobID)")!) == jobID, "a job link")
        check(JobLink.fromURL(URL(string: "CARVIS://JOB/\(jobID)")!) == jobID, "scheme and host are case-insensitive")
        for bad in ["carvis://job/", "carvis://job", "carvis://job/\(jobID)/x", "carvis://job/\(jobID)?token=abc",
                    "carvis://job/\(jobID)#x", "carvis://user:pw@job/\(jobID)", "carvis://job:80/\(jobID)",
                    "carvis://job//\(jobID)", "carvis://job/a.b", "carvis://invite/\(token)", "carvis://auth-callback?code=abc",
                    "https://carvis.app/job/\(jobID)", "carvis://job/\(String(repeating: "a", count: 129))"] {
            check(JobLink.fromURL(URL(string: bad)!) == nil, "not a job link: \(bad)")
        }
        check(InviteToken.fromURL(URL(string: "carvis://job/\(jobID)")!) == nil, "a job link is not an invitation")
        let shops = [workspace(), workspace(kind: "personal")]
        check(JobLink.destination(jobWorkspaceID: "ws-1", selected: "ws-1", workspaces: shops) == .here, "the selected shop")
        check(JobLink.destination(jobWorkspaceID: "ws-1", selected: "other", workspaces: shops)
              == .switchTo(workspaceID: "ws-1", name: "Northline Auto"), "another of the user's shops")
        check(JobLink.destination(jobWorkspaceID: "ws-9", selected: "ws-1", workspaces: shops) == .notAvailable,
              "a shop the user is not in is never opened")
        check(JobLink.problem(.notFound) == JobLink.problem(.forbidden), "404 and 403 read the same")
        check(JobLink.problem(.unauthorized).contains("Sign in"), "401 says sign in")

        // MARK: Integrations never claim a sync

        for item in integrations.items + [V1.Integration(id: "shop_system", status: "not_connected", simulated: false),
                                         V1.Integration(id: "carvis_brain", status: "unavailable", simulated: false),
                                         V1.Integration(id: "new", status: "new", simulated: false)] {
            let text = [IntegrationCopy.name(item), IntegrationCopy.category(item), IntegrationCopy.status(item)]
                .joined(separator: " ").lowercased()
            for claim in ["synced", "synchronized", "up to date", "imported", "sent to tekmetric"] {
                check(!text.contains(claim), "integration text never says \(claim): \(text)")
            }
            check(!IntegrationCopy.status(item).hasPrefix("Connected"), "never claims a connection: \(text)")
        }
        check(IntegrationCopy.status(integrations.items[1]).contains("simulated"), "simulated shop system says so")
        check(IntegrationCopy.status(integrations.items[2]).contains("License required"), "MOTOR license")
        check(IntegrationCopy.tone(integrations.items[0]) == .positive && IntegrationCopy.tone(integrations.items[3]) == .warning, "tones")
        check(IntegrationCopy.footer.contains("Nothing is synced"), "footer says nothing syncs")

        // MARK: Overview and groups

        let jobs = [job("a", "in_progress"), job("b", "in_progress"), job("c", "scheduled"), job("d", "completed"),
                    job("e", "cancelled")]
        let overview = ManagerOverview(jobs: jobs, observations: [
            "a": [observation("o2", job: "a", at: "2026-12-19T10:36:00Z"), observation("o1", job: "a", acknowledged: true)],
            "b": [observation("o3", job: "b", at: "2026-12-19T10:06:00Z", text: nil)],
        ])
        check(overview.inProgress == 2 && overview.scheduled == 1 && overview.completed == 1, "counts")
        check(overview.needsReview == 2 && overview.attention.map(\.id) == ["o3", "o2"], "unacknowledged only, oldest first")
        check(ManagerOverview.jobsToScan(jobs).map(\.id) == ["a", "b", "c"], "only open jobs are scanned")
        check(ManagerOverview.jobsToScan(jobs, limit: 1).count == 1, "the scan is capped")
        let groups = ManagerJobGroups(jobs)
        check(groups.inProgress.map(\.id) == ["a", "b"] && groups.upcoming.map(\.id) == ["c"] && groups.completed.map(\.id) == ["d"]
              && groups.cancelled.map(\.id) == ["e"], "groups")
        check(ObservationCopy.text(observation("x", text: nil)) == "Text no longer available", "a purged text is not invented")
        check(ObservationCopy.status(observation("x", acknowledged: true)) == "Acknowledged", "acknowledged")
        check(ObservationCopy.authorization.contains("approves no additional work"), "acknowledging authorizes nothing")

        // MARK: Error mapping: every 403, 404, 409 and 422 is shown; only safe ones are retried

        let operations: [ManagerProblem.Operation] = [.listJobs, .readJob, .createJob, .assign, .cancel, .acknowledge, .history,
                                                      .members, .invitations, .invite, .revoke, .accept, .createShop, .integrations]
        func conflict(_ code: String, _ reason: String? = nil) -> V1.Failure {
            .conflict(code: code, details: reason.map { ["reason": $0] } ?? [:])
        }
        let shown: [V1.Failure] = [.forbidden, .notFound, conflict("job_version_conflict"), conflict("job_state_conflict"),
                                   conflict("vehicle_archived"), conflict("demonstration_limit"), conflict("already_member"),
                                   conflict("invitation_unavailable", "expired"), conflict("invitation_unavailable", "revoked"),
                                   conflict("invitation_unavailable", "used"), conflict("invitation_unavailable", "shop_unavailable"),
                                   conflict("invitation_unavailable"), conflict("x"),
                                   .invalid(code: "validation_failed", details: [:]), .invalid(code: "assignee_invalid", details: [:]),
                                   .invalid(code: "idempotency_key_reused", details: [:])]
        for failure in shown {
            for operation in operations {
                let problem = ManagerProblem.from(failure, during: operation)
                check(!problem.message.isEmpty && !problem.isRetryable, "\(failure) during \(operation): shown, never retried")
            }
        }
        check(ManagerProblem.from(conflict("job_version_conflict"), during: .assign).next == .reload, "version conflict reloads")
        check(ManagerProblem.from(conflict("demonstration_limit"), during: .createShop).message.contains("three"), "limit copy")
        check(ManagerProblem.from(conflict("already_member"), during: .accept).message.contains("already a member"), "member copy")
        check(ManagerProblem.from(conflict("invitation_unavailable", "used"), during: .revoke).next == .reload, "revoke used reloads")
        check(ManagerProblem.from(conflict("invitation_unavailable", "used"), during: .accept).message.contains("already been used"),
              "used copy")
        check(ManagerProblem.from(.notFound, during: .accept).message.contains("not valid"), "unknown code")
        check(ManagerProblem.from(.forbidden, during: .members).message.contains("owner"), "403 members")
        check(ManagerProblem.from(.invalid(code: "assignee_invalid", details: [:]), during: .assign).next == .reload, "assignee reloads")
        check(ManagerProblem.from(.unauthorized, during: .invite).next == .signedOut, "401 signs out")
        for operation in operations where operation != .invite {
            check(ManagerProblem.from(.transport, during: operation).isRetryable, "\(operation): offline offers Try again")
            check(ManagerProblem.from(.rateLimited, during: operation).isRetryable, "\(operation): 429 offers Try again")
        }
        for failure in [V1.Failure.transport, .rateLimited, .unavailable(code: "x", retryable: true)] {
            let problem = ManagerProblem.from(failure, during: .invite)
            check(!problem.isRetryable && problem.next == .reload && problem.message.contains("revoke"),
                  "an unanswered invite is never resent; the list is read")
        }
        check(!ManagerProblem.from(.unavailable(code: "x", retryable: false), during: .assign).isRetryable, "500 not retried")

        // MARK: No double submit

        var gate = WriteGate()
        check(gate.begin("ack-o1") && gate.isSending, "first write goes")
        check(!gate.begin("ack-o1") && !gate.begin("assign"), "a second tap while sending does nothing")
        gate.succeed("other")
        check(gate.isSending, "a reply for another write is ignored")
        gate.fail("ack-o1", ManagerProblem.from(.transport, during: .acknowledge))
        check(!gate.isSending && gate.canRetry("ack-o1") && !gate.canRetry("assign"), "manual retry of the same write only")
        check(gate.begin("ack-o1") && !gate.canRetry("ack-o1"), "retry is one send")
        gate.fail("ack-o1", ManagerProblem.from(.forbidden, during: .acknowledge))
        check(!gate.canRetry("ack-o1") && gate.problem != nil, "a 403 is shown and not retryable")
        check(gate.begin("assign") && gate.problem == nil, "a new write clears the old problem")
        gate.succeed("assign")
        check(!gate.isSending, "done")

        var shopCreate = KeyedCreate<ShopCreateBody, V1.Workspace>()
        let first = shopCreate.submit(shop, newKey: { "key-a" })!
        check(shopCreate.submit(shop, newKey: { "key-b" }) == nil, "no second create while one is in flight")
        shopCreate.fail(ManagerProblem.from(.transport, during: .createShop), for: first)
        let again = shopCreate.submit(shop, newKey: { "key-c" })!
        check(again.key == "key-a", "the same draft is retried with the same key")
        shopCreate.fail(ManagerProblem.from(conflict("demonstration_limit"), during: .createShop), for: again)
        check(shopCreate.submit(shop, newKey: { "key-d" })!.key == "key-d", "after a refusal, a new key")
        var renamed = KeyedCreate<ShopCreateBody, V1.Workspace>()
        let one = renamed.submit(shop, newKey: { "key-e" })!
        renamed.fail(ManagerProblem.from(.transport, during: .createShop), for: one)
        check(renamed.submit(ShopCreateBody(name: "Other", simulated: true), newKey: { "key-f" })!.key == "key-f", "a changed draft")
        var late = KeyedCreate<ShopCreateBody, V1.Workspace>()
        let latePending = late.submit(shop, newKey: { "key-g" })!
        late.reset()
        check(!late.receive(made, for: latePending) && late.created == nil, "a late reply after reset is ignored")
        var current = KeyedCreate<ShopCreateBody, V1.Workspace>()
        let currentPending = current.submit(shop, newKey: { "key-h" })!
        check(current.receive(made, for: currentPending) && current.created == made, "the current reply is accepted")
        check(current.submit(shop) == nil, "nothing more after it was created")

        var inviting = InviteMachine()
        let attempt = inviting.begin()!
        check(inviting.begin() == nil, "one invite at a time")
        check(inviting.receive(created, attempt: attempt) && inviting.created?.token == token, "token shown")
        inviting.clear()
        check(inviting.created == nil && inviting.phase == .idle, "closing forgets the token")
        let next = inviting.begin()!
        inviting.clear()
        check(!inviting.receive(created, attempt: next) && inviting.created == nil, "a reply after closing is not shown")
        let failedAttempt = inviting.begin()!
        inviting.fail(ManagerProblem.invitationUncertain, attempt: failedAttempt)
        check(inviting.problem == ManagerProblem.invitationUncertain && !inviting.isSending, "failure shown, nothing resent")

        check(MemberRole.title("owner") == "Owner" && MemberRole.title("admin") == "Manager" && MemberRole.title("member") == "Technician"
              && MemberRole.title(nil) == "Technician", "role words")

        print("Manager journey checks passed: \(checks)")
    }
}

actor ManagerTokens: AccessTokenProvider {
    func accessToken(forceRefresh: Bool) async throws -> String { forceRefresh ? "t1" : "t0" }
}

final class ManagerStub: URLProtocol, @unchecked Sendable {
    struct Seen { let method: String?; let path: String; let key: String?; let workspace: String? }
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
                              key: request.value(forHTTPHeaderField: "Idempotency-Key"),
                              workspace: request.value(forHTTPHeaderField: "X-Workspace-Id")))
        let (status, body) = Self.script.isEmpty ? (500, "{}") : Self.script.removeFirst()
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1", headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
