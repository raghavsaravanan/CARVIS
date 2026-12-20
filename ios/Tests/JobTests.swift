import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// swiftc V1Contract.swift V1Client.swift V1Vehicles.swift V1Jobs.swift JobJourney.swift this file
/// The technician's job journey of M4-9a: every job request as sent, every reply decoded, start gated on the job's
/// confirmed vehicle, nothing stored before the explicit confirmation of the text read back, one write at a time,
/// every 404, 409 and 422 shown, no write sent twice by itself, and the shop-system status never claiming a sync.
/// No network: a URLProtocol stub answers.
@main
struct JobTests {
    static func main() async {
        var checks = 0
        func check(_ value: Bool, _ description: String) {
            precondition(value, description)
            checks += 1
        }
        func json(_ request: URLRequest) -> [String: Any] {
            try! JSONSerialization.jsonObject(with: request.httpBody!) as! [String: Any]
        }
        func decode<T: Decodable>(_ type: T.Type, _ text: String) -> T {
            try! JSONDecoder().decode(T.self, from: Data(text.utf8))
        }
        func jobJSON(status: String = "scheduled", version: Int = 2, assignee: String? = "u-tech",
                     snapshot: String? = nil, started: String? = nil, completed: String? = nil,
                     summary: String? = nil, simulated: Bool = true) -> String {
            func q(_ s: String?) -> String { s.map { "\"\($0)\"" } ?? "null" }
            return #"{"id":"job-1","workspace_id":"ws-1","vehicle_id":"veh-1","vehicle_snapshot_id":\#(q(snapshot)),"title":"Front brake service","reference":"1042","assignee_user_id":\#(q(assignee)),"status":"\#(status)","created_by":"u-tech","created_at":"2026-12-19T10:00:00Z","started_at":\#(q(started)),"completed_at":\#(q(completed)),"completed_by":null,"completion_summary":\#(q(summary)),"version":\#(version),"simulated":\#(simulated),"extra":1}"#
        }
        func job(_ status: String = "scheduled", version: Int = 2, assignee: String? = "u-tech", simulated: Bool = true,
                 started: String? = nil, completed: String? = nil, summary: String? = nil) -> V1.Job {
            decode(V1.Job.self, jobJSON(status: status, version: version, assignee: assignee,
                                        snapshot: status == "scheduled" ? nil : "snap-1", started: started,
                                        completed: completed, summary: summary, simulated: simulated))
        }
        let vehicle = decode(V1.Vehicle.self, #"{"id":"veh-1","workspace_id":"ws-1","vin":null,"year":2030,"make":"SimMotors","model":"QZX","attributes":{},"source":"manual","version":3,"archived_at":null}"#)
        let observationJSON = #"{"id":"obs-1","work_order_id":"job-1","author_user_id":"u-tech","text":"Rear pads show wear","text_available":true,"created_at":"2026-12-19T10:05:00Z","acknowledged_by":null,"acknowledged_at":null,"simulated":true}"#

        // MARK: Decoding

        let scheduled = job()
        check(scheduled.status == .scheduled && scheduled.version == 2 && scheduled.simulated, "job decodes")
        check(scheduled.heading == "RO 1042 · Front brake service" && scheduled.vehicleSnapshotID == nil, "heading and no snapshot")
        check(decode(V1.Job.self, jobJSON(status: "in_progress")).status == .inProgress, "in_progress")
        check(decode(V1.Job.self, jobJSON(status: "completed")).status == .completed, "completed")
        check(decode(V1.Job.self, jobJSON(status: "cancelled")).status == .cancelled, "cancelled")
        let unknown = decode(V1.Job.self, jobJSON(status: "on_hold"))
        check(unknown.status == .other("on_hold") && unknown.status.title == "Status not shown", "unknown status is not guessed")
        check((try? JSONDecoder().decode(V1.Job.self, from: Data(#"{"id":"job-1"}"#.utf8))) == nil, "incomplete job refused")
        let page = decode(V1.Page<V1.Job>.self, #"{"items":[\#(jobJSON())],"next_cursor":"c2"}"#)
        check(page.items.count == 1 && page.nextCursor == "c2", "job page")
        let observation = decode(V1.Observation.self, observationJSON)
        check(observation.text == "Rear pads show wear" && observation.textAvailable && !observation.isAcknowledged, "observation")
        let purged = decode(V1.Observation.self, #"{"id":"obs-2","work_order_id":"job-1","author_user_id":"u","text":null,"text_available":false,"created_at":"2026-12-19T10:06:00Z","acknowledged_by":"u-m","acknowledged_at":"2026-12-19T10:07:00Z","simulated":false}"#)
        check(purged.text == nil && !purged.textAvailable && purged.isAcknowledged, "purged observation")
        let observationPage = decode(V1.Page<V1.Observation>.self, #"{"items":[\#(observationJSON)],"next_cursor":null}"#)
        check(observationPage.items == [observation] && observationPage.nextCursor == nil, "observation page")

        // MARK: Requests

        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [JobStub.self]
        var client = V1Client(baseURL: URL(string: "https://api.example")!, tokens: JobTokens(), clientVersion: "1.2.0")
        client.session = URLSession(configuration: configuration)

        let list = try! client.jobsRequest(workspaceID: "ws-1", cursor: nil, token: "t")
        check(list.httpMethod == "GET" && list.url?.path == "/v1/workspaces/ws-1/jobs", "list path")
        check(list.url?.query == "limit=100", "list limit")
        check(list.value(forHTTPHeaderField: "X-Workspace-Id") == nil && list.value(forHTTPHeaderField: "Idempotency-Key") == nil,
              "list headers: the path names the shop")
        check(list.value(forHTTPHeaderField: "Authorization") == "Bearer t" && list.httpBody == nil, "list authenticated, no body")
        let next = try! client.jobsRequest(workspaceID: "ws-1", cursor: "c2", token: "t")
        check(next.url?.query == "limit=100&cursor=c2", "list cursor")

        let read = try! client.jobRequest(id: "job-1", token: "t")
        check(read.httpMethod == "GET" && read.url?.path == "/v1/jobs/job-1" && read.httpBody == nil, "job read")

        let createBody = JobCreateBody(vehicleID: "veh-1", title: "  Front brake service ", reference: " 1042 ")!
        let create = try! client.createJobRequest(workspaceID: "ws-1", body: createBody, key: "key-1", token: "t")
        check(create.httpMethod == "POST" && create.url?.path == "/v1/workspaces/ws-1/jobs", "create path")
        check(create.value(forHTTPHeaderField: "Idempotency-Key") == "key-1", "create sends its key")
        let createJSON = json(create)
        check(createJSON.count == 3 && createJSON["vehicle_id"] as? String == "veh-1"
              && createJSON["title"] as? String == "Front brake service" && createJSON["reference"] as? String == "1042",
              "create body: trimmed, three fields")
        check(createJSON["assignee_user_id"] == nil, "a technician never names an assignee")
        let noReference = json(try! client.createJobRequest(workspaceID: "ws-1",
                                                            body: JobCreateBody(vehicleID: "veh-1", title: "Inspection", reference: "  ")!,
                                                            key: "k", token: "t"))
        check(noReference.count == 2 && noReference["reference"] == nil, "an empty reference is omitted")
        check((try? client.createJobRequest(workspaceID: "ws-1", body: createBody, key: "bad key", token: "t")) == nil,
              "an invalid key is refused before sending")

        let start = try! client.startJobRequest(id: "job-1", body: JobStartBody(version: 2, vehicleSnapshotID: "snap-1"), token: "t")
        check(start.httpMethod == "POST" && start.url?.path == "/v1/jobs/job-1/start", "start path")
        check(start.value(forHTTPHeaderField: "Idempotency-Key") == nil, "start takes no key")
        let startJSON = json(start)
        check(startJSON.count == 2 && startJSON["version"] as? Int == 2 && startJSON["vehicle_snapshot_id"] as? String == "snap-1",
              "start body")

        let complete = try! client.completeJobRequest(id: "job-1", body: JobCompleteBody(version: 3, summary: "Pads replaced"), token: "t")
        check(complete.httpMethod == "POST" && complete.url?.path == "/v1/jobs/job-1/complete", "complete path")
        check(complete.value(forHTTPHeaderField: "Idempotency-Key") == nil, "complete takes no key")
        let completeJSON = json(complete)
        check(completeJSON.count == 3 && completeJSON["version"] as? Int == 3 && completeJSON["confirmed"] as? Bool == true
              && completeJSON["summary"] as? String == "Pads replaced", "complete body: confirmed true and the summary")
        let bare = json(try! client.completeJobRequest(id: "job-1", body: JobCompleteBody(version: 3, summary: nil), token: "t"))
        check(bare.count == 2 && bare["confirmed"] as? Bool == true && bare["summary"] == nil, "no summary is omitted, not null")

        let observations = try! client.observationsRequest(jobID: "job-1", cursor: nil, token: "t")
        check(observations.httpMethod == "GET" && observations.url?.path == "/v1/jobs/job-1/observations", "observations path")
        let observe = try! client.createObservationRequest(jobID: "job-1", body: ObservationBody(text: "Rear pads show wear"),
                                                           key: "obs-key", token: "t")
        check(observe.httpMethod == "POST" && observe.url?.path == "/v1/jobs/job-1/observations", "observe path")
        check(observe.value(forHTTPHeaderField: "Idempotency-Key") == "obs-key", "observation sends its key")
        check(json(observe) as? [String: String] == ["text": "Rear pads show wear"], "observation body is the text only")

        for bad in ["", "a/b", "..", "a b", "x?y", String(repeating: "a", count: 129)] {
            check((try? client.jobRequest(id: bad, token: "t")) == nil, "unsafe job ID: \(bad)")
            check((try? client.jobsRequest(workspaceID: bad, cursor: nil, token: "t")) == nil, "unsafe workspace ID: \(bad)")
            check((try? client.startJobRequest(id: bad, body: JobStartBody(version: 1, vehicleSnapshotID: "s"), token: "t")) == nil,
                  "unsafe start ID: \(bad)")
        }
        check(JobCreateBody(vehicleID: "a/b", title: "x", reference: "") == nil, "unsafe vehicle ID refused")

        // MARK: Sending: once, and never again by itself

        JobStub.reset([(409, #"{"error":{"code":"job_version_conflict","message":"m","request_id":"r","retryable":false}}"#), (200, jobJSON())])
        do {
            _ = try await client.startJob(id: "job-1", body: JobStartBody(version: 2, vehicleSnapshotID: "snap-1"))
            check(false, "a 409 start throws")
        } catch {
            check(error as? V1.Failure == .conflict(code: "job_version_conflict", details: [:]) && JobStub.seen.count == 1,
                  "a refused start is not sent again")
        }
        JobStub.reset([(401, "{}"), (200, jobJSON(status: "completed"))])
        do {
            _ = try await client.completeJob(id: "job-1", body: JobCompleteBody(version: 3, summary: nil))
            check(false, "a 401 completion throws")
        } catch {
            check(error as? V1.Failure == .unauthorized && JobStub.seen.count == 1, "a completion without a key is never sent twice")
        }
        JobStub.reset([(503, "{}"), (201, observationJSON)])
        do {
            _ = try await client.createObservation(jobID: "job-1", body: ObservationBody(text: "x"), key: "obs-key")
            check(false, "a 503 observation throws")
        } catch {
            check(JobStub.seen.count == 1 && JobStub.seen[0].key == "obs-key", "an unavailable server is not retried automatically")
        }
        JobStub.reset([(201, observationJSON)])
        let sent = try? await client.createObservation(jobID: "job-1", body: ObservationBody(text: "Rear pads show wear"), key: "obs-key")
        check(sent == observation && JobStub.seen.count == 1 && JobStub.seen[0].method == "POST", "observation sent once")
        JobStub.reset([(200, #"{"items":[\#(jobJSON())],"next_cursor":null}"#)])
        let listed = try? await client.jobsPage(workspaceID: "ws-1", cursor: nil)
        check(listed?.items.map(\.id) == ["job-1"] && JobStub.seen[0].path == "/v1/workspaces/ws-1/jobs", "list read")
        JobStub.reset([(201, jobJSON())])
        let created = try? await client.createJob(workspaceID: "ws-1", body: createBody, key: "key-1")
        check(created?.id == "job-1" && JobStub.seen[0].key == "key-1", "create sent with its key")

        // MARK: Text rules

        check(JobText.stored("  Rear pads  ", limit: 500) == "Rear pads", "trimmed as stored")
        check(JobText.stored(" \n\t ", limit: 500) == nil, "blank refused")
        check(JobText.stored(String(repeating: "a", count: 500), limit: 500) != nil, "at the limit")
        check(JobText.stored(String(repeating: "a", count: 501), limit: 500) == nil, "over the limit")
        check(JobText.stored(String(repeating: "é", count: 300), limit: 500) != nil, "scalars, not bytes")
        check(JobText.stored("a\u{0}b", limit: 500) == nil, "NUL refused")
        check(JobCreateBody(vehicleID: "veh-1", title: String(repeating: "t", count: 121), reference: "") == nil, "title limit")
        check(JobCreateBody(vehicleID: "veh-1", title: "ok", reference: String(repeating: "9", count: 41)) == nil, "reference limit")

        // MARK: Start gate

        let active = ActiveVehicle(vehicleID: "veh-1", snapshotID: "snap-1", vehicleVersion: 3)
        check(JobStartGate.evaluate(job: scheduled, userID: "u-tech", active: active, vehicle: vehicle) == .ready(snapshotID: "snap-1"),
              "confirmed current vehicle: ready with its snapshot")
        if case .needsConfirmation = JobStartGate.evaluate(job: scheduled, userID: "u-tech", active: nil, vehicle: vehicle) {} else {
            check(false, "no confirmation: needs confirmation")
        }
        checks += 1
        let other = ActiveVehicle(vehicleID: "veh-2", snapshotID: "snap-9", vehicleVersion: 1)
        if case .needsConfirmation(let why) = JobStartGate.evaluate(job: scheduled, userID: "u-tech", active: other, vehicle: vehicle) {
            check(why.contains("not this job's vehicle"), "another vehicle's confirmation is not used")
        } else { check(false, "another vehicle's confirmation") }
        let edited = decode(V1.Vehicle.self, #"{"id":"veh-1","workspace_id":"ws-1","vin":null,"year":2030,"make":"SimMotors","model":"QZX","attributes":{},"source":"manual","version":4,"archived_at":null}"#)
        if case .needsConfirmation(let why) = JobStartGate.evaluate(job: scheduled, userID: "u-tech", active: active, vehicle: edited) {
            check(why.contains("changed since you confirmed"), "an edited vehicle needs a new confirmation")
        } else { check(false, "stale confirmation") }
        let archived = decode(V1.Vehicle.self, #"{"id":"veh-1","workspace_id":"ws-1","vin":null,"year":2030,"make":"SimMotors","model":"QZX","attributes":{},"source":"manual","version":3,"archived_at":"2026-12-01T00:00:00Z"}"#)
        if case .needsConfirmation = JobStartGate.evaluate(job: scheduled, userID: "u-tech", active: active, vehicle: archived) {} else {
            check(false, "an archived vehicle cannot start")
        }
        checks += 1
        if case .needsConfirmation = JobStartGate.evaluate(job: scheduled, userID: "u-tech", active: active, vehicle: nil) {} else {
            check(false, "a vehicle missing from Garage cannot start")
        }
        checks += 1
        if case .notStartable = JobStartGate.evaluate(job: job(assignee: "u-other"), userID: "u-tech", active: active, vehicle: vehicle) {} else {
            check(false, "another technician's job")
        }
        checks += 1
        if case .notStartable = JobStartGate.evaluate(job: scheduled, userID: nil, active: active, vehicle: vehicle) {} else {
            check(false, "unknown user")
        }
        checks += 1
        if case .notStartable = JobStartGate.evaluate(job: job("in_progress"), userID: "u-tech", active: active, vehicle: vehicle) {} else {
            check(false, "a started job cannot start again")
        }
        checks += 1

        // MARK: Detail machine: start

        var machine = JobDetailMachine(job: scheduled)
        check(machine.start(.needsConfirmation("x")) == nil && machine.phase == .idle, "no start without a confirmed vehicle")
        check(machine.start(.notStartable("x")) == nil, "no start when not startable")
        let startWrite = machine.start(.ready(snapshotID: "snap-1"))
        check(startWrite == .start(JobStartBody(version: 2, vehicleSnapshotID: "snap-1")), "start sends the version on screen")
        check(machine.start(.ready(snapshotID: "snap-1")) == nil, "no double start")
        machine.succeeded(.start(JobStartBody(version: 9, vehicleSnapshotID: "x")), job: job("in_progress", version: 3))
        check(machine.isSending, "a reply for another write is ignored")
        machine.succeeded(startWrite!, job: job("in_progress", version: 3, started: "2026-12-19T10:04:00Z"))
        check(machine.job.status == .inProgress && machine.job.version == 3 && machine.done == .started, "started")

        // MARK: Detail machine: observation (nothing stored before the confirmation)

        check(machine.confirmObservation(key: "k1") == nil, "no observation without its read-back")
        check(!machine.reviewObservation(JobDraft(text: "   ")), "a blank observation is not reviewed")
        check(!machine.reviewObservation(JobDraft(text: String(repeating: "x", count: 501))), "too long is not reviewed")
        check(machine.reviewObservation(JobDraft(text: "  Rear pads show wear \n")), "reviewed")
        check(machine.phase == .reviewingObservation(text: "Rear pads show wear", source: .typed),
              "the read-back is the exact stored text, and nothing is in flight")
        check(!machine.isSending, "reviewing sends nothing")
        check(machine.confirmObservation(key: "bad key") == nil, "a bad key sends nothing")
        let observeWrite = machine.confirmObservation(key: "k1")
        check(observeWrite == .observe(ObservationBody(text: "Rear pads show wear"), key: "k1"), "the confirmed text is sent")
        check(machine.confirmObservation(key: "k2") == nil, "no double send")
        check(!machine.reviewObservation(JobDraft(text: "other")), "no new review while one is in flight")
        check(machine.reviewCompletion(JobDraft()) == false && machine.confirmCompletion() == nil, "no completion while sending")
        let offline = JobProblem.from(.transport, during: .observe)
        machine.failed(observeWrite!, offline)
        check(machine.problem == offline && machine.canRetry, "offline is shown with Try again")
        check(machine.retry() == observeWrite, "Try again resends the same text with the same key")
        check(machine.retry() == nil, "no second retry while in flight")
        machine.failed(observeWrite!, JobProblem.from(.conflict(code: "job_state_conflict", details: [:]), during: .observe))
        check(!machine.canRetry && machine.retry() == nil, "a 409 is never retried")
        machine.cancelReview()
        check(machine.phase == .idle, "back to the draft")
        _ = machine.reviewObservation(JobDraft(text: "Rear pads show wear"))
        let second = machine.confirmObservation(key: "k3")!
        check(second == .observe(ObservationBody(text: "Rear pads show wear"), key: "k3"),
              "after a refusal (409) the same text is a new attempt with a new key")
        // A retryable failure, then Edit and confirm the same text again: the same key, so the server stores it once.
        machine.failed(second, offline)
        machine.cancelReview()
        _ = machine.reviewObservation(JobDraft(text: " Rear pads show wear "))
        check(machine.confirmObservation(key: "k4") == second, "the same confirmed text after a retryable failure reuses its key")
        machine.failed(second, JobProblem.from(.unavailable(code: "x", retryable: true), during: .observe))
        machine.cancelReview()
        _ = machine.reviewObservation(JobDraft(text: "Rear pads show heavy wear"))
        let editedWrite = machine.confirmObservation(key: "k5")!
        check(editedWrite == .observe(ObservationBody(text: "Rear pads show heavy wear"), key: "k5"), "an edited draft gets a new key")
        machine.failed(editedWrite, offline)
        machine.cancelReview()
        _ = machine.reviewObservation(JobDraft(text: "Rear pads show wear"))
        let back = machine.confirmObservation(key: "k6")!
        check(back == .observe(ObservationBody(text: "Rear pads show wear"), key: "k6"),
              "only the last unresolved draft keeps its key; an earlier text is a new draft")
        machine.failed(back, offline)
        machine.cancelReview()
        _ = machine.reviewObservation(JobDraft(text: "Rear pads show wear"))
        check(machine.confirmObservation(key: "k6b") == back, "confirmed again after a timeout: still its key")
        machine.succeeded(back, job: nil)
        check(machine.done == .observationSent && machine.phase == .idle && machine.job.version == 3, "observation sent")
        _ = machine.reviewObservation(JobDraft(text: "Rear pads show wear"))
        let afterSuccess = machine.confirmObservation(key: "k7")!
        check(afterSuccess == .observe(ObservationBody(text: "Rear pads show wear"), key: "k7"),
              "after a success the same text again is a new observation with a new key")
        machine.succeeded(afterSuccess, job: nil)

        // MARK: Detail machine: completion (explicit confirmation of the exact summary)

        check(machine.confirmCompletion() == nil, "no completion without its read-back")
        check(!machine.reviewCompletion(JobDraft(text: String(repeating: "s", count: 1001))), "summary limit")
        check(machine.reviewCompletion(JobDraft(text: "  Replaced front pads.  ")), "completion reviewed")
        check(machine.phase == .reviewingCompletion(summary: "Replaced front pads.", source: .typed), "summary read back exactly")
        check(!machine.isSending, "reviewing a completion sends nothing")
        let completeWrite = machine.confirmCompletion()
        check(completeWrite == .complete(JobCompleteBody(version: 3, summary: "Replaced front pads.")), "confirmed summary sent")
        check(machine.confirmCompletion() == nil, "no double completion")
        machine.succeeded(completeWrite!, job: job("completed", version: 4, completed: "2026-12-19T11:18:00Z",
                                                   summary: "Replaced front pads."))
        check(machine.job.status == .completed && machine.done == .completed, "completed")
        check(!machine.canObserve && !machine.reviewObservation(JobDraft(text: "late")), "no observation on a completed job")
        check(!machine.reviewCompletion(JobDraft()), "no second completion")

        var noSummary = JobDetailMachine(job: job("in_progress", version: 5))
        check(noSummary.reviewCompletion(JobDraft(text: " \n ")), "a blank summary is none")
        check(noSummary.phase == .reviewingCompletion(summary: nil, source: .typed), "read back as no summary")
        check(noSummary.confirmCompletion() == .complete(JobCompleteBody(version: 5, summary: nil)), "completion without summary")

        var cancelled = JobDetailMachine(job: job("in_progress", version: 5))
        _ = cancelled.reviewCompletion(JobDraft(text: "done"))
        cancelled.cancelReview()
        check(cancelled.phase == .idle && cancelled.confirmCompletion() == nil, "Keep job open stores nothing")
        _ = cancelled.reviewCompletion(JobDraft(text: "done"))
        cancelled.reloaded(job("completed", version: 6))
        check(cancelled.phase == .idle && cancelled.confirmCompletion() == nil, "a review is dropped when the job is no longer in progress")
        var stillOpen = JobDetailMachine(job: job("in_progress", version: 5))
        _ = stillOpen.reviewObservation(JobDraft(text: "seen"))
        stillOpen.reloaded(job("in_progress", version: 6))
        check(stillOpen.phase == .reviewingObservation(text: "seen", source: .typed) && stillOpen.job.version == 6, "reload keeps a valid review")
        var scheduledOnly = JobDetailMachine(job: scheduled)
        check(!scheduledOnly.reviewObservation(JobDraft(text: "x")) && !scheduledOnly.reviewCompletion(JobDraft(text: "x")),
              "a scheduled job takes no observation or completion")

        // MARK: New job: one create, a retry replays

        var create1 = JobCreateMachine()
        var keys = ["key-a", "key-b", "key-c"]
        let draft = JobCreateBody(vehicleID: "veh-1", title: "Front brake service", reference: "1042")!
        check(create1.submit(nil) == nil, "an invalid draft sends nothing")
        let first = create1.submit(draft, newKey: { keys.removeFirst() })!
        check(first.key == "key-a" && create1.isSending, "first create")
        check(create1.submit(draft, newKey: { keys.removeFirst() }) == nil, "no double create")
        create1.fail(JobProblem.from(.transport, during: .create), for: first)
        let again = create1.submit(draft, newKey: { keys.removeFirst() })!
        check(again.key == "key-a", "the same draft retries with its key (the server replays)")
        create1.fail(JobProblem.from(.transport, during: .create), for: again)
        let changed = JobCreateBody(vehicleID: "veh-1", title: "Rear brake service", reference: "1042")!
        let third = create1.submit(changed, newKey: { keys.removeFirst() })!
        check(third.key == "key-b", "a changed draft gets a new key")
        create1.fail(JobProblem.from(.invalid(code: "idempotency_key_reused", details: [:]), during: .create), for: third)
        let fourth = create1.submit(changed, newKey: { keys.removeFirst() })!
        check(fourth.key == "key-c", "a refused key is not sent again")
        create1.receive(job(), for: fourth)
        check(create1.submit(changed) == nil, "nothing more after the job was created")

        // MARK: Problems: every 404, 409 and 422 is shown

        func problem(_ failure: V1.Failure, _ operation: JobProblem.Operation) -> JobProblem { JobProblem.from(failure, during: operation) }
        func conflict(_ code: String) -> V1.Failure { .conflict(code: code, details: [:]) }
        check(problem(.notFound, .start).next == .leave && problem(.notFound, .read).next == .leave, "404 leaves the job")
        check(problem(.notFound, .observe).message.contains("no longer available"), "404 says so")
        check(problem(.notFound, .list).message.contains("shop workspace"), "404 on the list: not a shop")
        check(problem(.notFound, .create).message.contains("Garage"), "404 on create: the vehicle")
        check(problem(conflict("job_version_conflict"), .complete).next == .reload, "version conflict reloads")
        check(problem(conflict("job_state_conflict"), .start).message.contains("can no longer be started"), "state conflict on start")
        check(problem(conflict("job_state_conflict"), .observe).message.contains("in progress"), "state conflict on observe")
        check(problem(conflict("job_state_conflict"), .complete).message.contains("not completed"), "state conflict on complete")
        check(problem(conflict("snapshot_mismatch"), .start).next == .reconfirmVehicle, "mismatch: confirm in Garage")
        check(problem(conflict("snapshot_stale"), .start).next == .reconfirmVehicle, "stale: confirm again")
        check(problem(conflict("vehicle_archived"), .create).next == .reconfirmVehicle, "archived")
        check(problem(conflict("something_new"), .start).next == .reload, "unknown 409 reloads")
        check(problem(.invalid(code: "validation_failed", details: [:]), .observe).message.contains("500"), "422 observe")
        check(problem(.invalid(code: "validation_failed", details: [:]), .complete).message.contains("1,000"), "422 complete")
        check(problem(.invalid(code: "validation_failed", details: [:]), .create).message.contains("120"), "422 create")
        check(problem(.invalid(code: "idempotency_key_reused", details: [:]), .observe).next == .none, "key reused")
        check(problem(.invalid(code: "assignee_invalid", details: [:]), .create).next == .none, "assignee invalid")
        for code in ["job_version_conflict", "job_state_conflict", "snapshot_mismatch", "snapshot_stale", "vehicle_archived", "x"] {
            for operation in [JobProblem.Operation.start, .observe, .complete, .create] {
                let mapped = problem(conflict(code), operation)
                check(!mapped.isRetryable && !mapped.message.isEmpty, "409 \(code) is shown and never retried")
            }
        }
        for operation in [JobProblem.Operation.start, .observe, .complete, .create] {
            check(!problem(.invalid(code: "validation_failed", details: [:]), operation).isRetryable, "422 is never retried")
            check(!problem(.notFound, operation).isRetryable, "404 is never retried")
            check(!problem(.forbidden, operation).isRetryable, "403 is never retried")
        }
        check(problem(.unauthorized, .start).next == .signedOut, "401 signs out")
        check(problem(.transport, .complete).isRetryable && problem(.rateLimited, .observe).isRetryable, "offline and 429: Try again")
        check(problem(.unavailable(code: "x", retryable: true), .start).isRetryable, "retryable 503")
        check(!problem(.unavailable(code: "x", retryable: false), .start).isRetryable, "non-retryable 500")
        check(problem(.forbidden, .complete).message.contains("manager"), "403 on complete")

        // MARK: Shop-system status never claims a sync

        let claims = ["synced", "synchronized", "sync succeeded", "succeeded", "updated in", "sent to the shop system",
                      "written to"]
        for status in [JobSyncStatus(simulated: true), JobSyncStatus(simulated: false)] {
            let text = [status.title, status.detail, status.label].joined(separator: " ").lowercased()
            for claim in claims { check(!text.contains(claim), "sync text never says \(claim)") }
            check(text.contains("no external update is sent"), "it says nothing was sent")
        }
        check(JobSyncStatus(simulated: true) == .simulated && JobSyncStatus(simulated: true).label == "Simulated", "simulated")
        check(JobSyncStatus(simulated: false) == .none && JobSyncStatus(simulated: false).label == "None", "none")

        // MARK: Activity

        let done = job("completed", version: 4, started: "2026-12-19T10:04:00Z", completed: "2026-12-19T11:18:00Z",
                       summary: "Replaced front pads.")
        let timeline = JobActivity.timeline(job: done, observations: [purged, observation])
        check(timeline.map(\.kind) == [.created, .started, .observation, .observation, .completed], "in time order")
        check(timeline[2].title == "Rear pads show wear" && timeline[2].detail == "Sent to your manager for review", "observation line")
        check(timeline[3].title == "Observation (text no longer available)" && timeline[3].detail == "Read by a manager",
              "a purged text is not invented")
        check(timeline.last?.detail == "Replaced front pads.", "completion carries the stored summary")
        check(JobActivity.timeline(job: scheduled, observations: []).map(\.kind) == [.created], "a new job has only its creation")

        // MARK: A late create reply never navigates

        var late = JobCreateMachine()
        let latePending = late.submit(draft, newKey: { "key-l" })!
        late = JobCreateMachine()   // the screen was left and opened again: `beginCreate()`
        check(!late.receive(job(), for: latePending) && late.phase == .editing, "a reply for a reset attempt is ignored")
        var current = JobCreateMachine()
        let currentPending = current.submit(draft, newKey: { "key-m" })!
        check(current.receive(job(), for: currentPending), "the current attempt's reply is accepted")
        check(!current.receive(job(), for: currentPending), "a second reply is ignored")
        let newJob = job()
        check(JobNavigation.afterCreate([.new], created: newJob, accepted: true) == [.job(newJob)], "new job replaces the form")
        check(JobNavigation.afterCreate([.all, .new], created: newJob, accepted: true) == [.all, .job(newJob)], "only the top")
        check(JobNavigation.afterCreate([], created: newJob, accepted: true) == nil, "Back pressed: an empty path is left alone")
        check(JobNavigation.afterCreate([.all], created: newJob, accepted: true) == nil, "another screen on top is left alone")
        check(JobNavigation.afterCreate([.new, .all], created: newJob, accepted: true) == nil, "the form not on top")
        check(JobNavigation.afterCreate([.new], created: newJob, accepted: false) == nil, "an ignored reply never navigates")

        // MARK: Managers see every job, with true copy

        let tech = JobViewer(userID: "u-tech", membershipRole: "member")
        let owner = JobViewer(userID: "u-owner", membershipRole: "owner")
        let admin = JobViewer(userID: "u-admin", membershipRole: "admin")
        check(!tech.isManager && owner.isManager && admin.isManager, "manager roles")
        check(tech.assignment(job(assignee: "u-tech")) == "Assigned to you" && tech.isAssignee(job(assignee: "u-tech")), "own job")
        check(owner.assignment(job(assignee: "u-tech")) == "Assigned to another technician" && !owner.isAssignee(job(assignee: "u-tech")),
              "a manager is not told another's job is theirs")
        check(owner.assignment(job(assignee: nil)) == "Not assigned" && !owner.isAssignee(job(assignee: nil)), "unassigned")
        check(owner.assignment(job(assignee: "u-owner")) == "Assigned to you", "a manager's own assigned job")
        check(!JobViewer(userID: nil, membershipRole: "member").isAssignee(job(assignee: nil)), "no user is nobody's assignee")
        check(tech.canCreate && tech.createUnavailable == nil, "a technician starts jobs")
        check(!owner.canCreate && !admin.canCreate && owner.createUnavailable != nil, "a manager is not offered Start a job")
        for viewer in [owner, admin] {
            let copy = [viewer.sectionTitle, viewer.listSubtitle, viewer.emptyText].joined(separator: " ").lowercased()
            check(!copy.contains("assigned to you") && !copy.contains("your work") && !copy.contains("start a job"),
                  "manager copy makes no technician promise")
        }
        check(tech.listSubtitle == "Jobs assigned to you in this shop" && tech.sectionTitle == "Your work today", "technician copy")

        // MARK: Draft seam

        check(JobDraft().source == .typed && JobDraft(text: "x").text == "x", "a new draft is typed")

        // A dictated draft (M4-9b) goes through the same read-back and confirmation; only the reviewed text is sent.
        var dictated = JobDetailMachine(job: job("in_progress", version: 4, started: "2026-12-19T10:04:00Z"))
        check(dictated.confirmObservation(key: "k-d") == nil, "nothing dictated is stored without the read-back")
        check(dictated.reviewObservation(JobDraft(text: " rear pads show wear ", source: .dictated)), "dictated draft reviewed")
        check(dictated.phase == .reviewingObservation(text: "rear pads show wear", source: .dictated),
              "the read-back is the exact dictated text and says it was dictated")
        check(dictated.readBack == DictationReadBack(kind: .observation, text: "rear pads show wear"),
              "the voice window's read-back is the reviewed text")
        check(dictated.confirmObservation(key: "k-d") == .observe(ObservationBody(text: "rear pads show wear"), key: "k-d"),
              "the confirmed dictated text is the one write")
        check(dictated.readBack == nil, "nothing to confirm by voice while sending")
        var dictatedSummary = JobDetailMachine(job: job("in_progress", version: 4, started: "2026-12-19T10:04:00Z"))
        check(dictatedSummary.reviewCompletion(JobDraft(text: "replaced pads", source: .dictated)), "dictated summary reviewed")
        check(dictatedSummary.phase == .reviewingCompletion(summary: "replaced pads", source: .dictated), "summary read back")
        check(dictatedSummary.readBack == DictationReadBack(kind: .completion, text: "replaced pads"), "completion read-back")
        dictatedSummary.cancelReview()
        check(dictatedSummary.readBack == nil, "Keep job open: nothing left to confirm by voice")
        _ = dictatedSummary.reviewCompletion(JobDraft(text: " ", source: .dictated))
        check(dictatedSummary.readBack == DictationReadBack(kind: .completion, text: nil), "no summary is its own read-back")
        _ = dictatedSummary.reviewCompletion(JobDraft(text: "replaced pads", source: .dictated))
        check(dictatedSummary.confirmCompletion() == .complete(JobCompleteBody(version: 4, summary: "replaced pads")),
              "completion only by its explicit confirmation")
        let input = await MainActor.run { TypedDraftInput() }
        let available = await MainActor.run { input.isAvailable && input.source == .typed }
        check(available, "typing is always available")

        print("Job journey checks passed: \(checks)")
    }
}

actor JobTokens: AccessTokenProvider {
    func accessToken(forceRefresh: Bool) async throws -> String { forceRefresh ? "t1" : "t0" }
}

final class JobStub: URLProtocol, @unchecked Sendable {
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
