import Foundation

/// swiftc V1Contract.swift V1Client.swift V1Vehicles.swift V1Jobs.swift V1Manager.swift Dictation.swift
///        MicrophoneClaims.swift CarvisIcon.swift WorkFlow.swift this file
/// The phase 4 work screens' pure rules: the job track, the dictation dial's face, the next job after a completion,
/// a note's status line, the manager's job filters and landing filter, the team order and names, invitation expiry
/// in words, the greeting, and the repair-order label shown once.
@main
struct WorkFlowTests {
    static var checks = 0

    static func check(_ value: Bool, _ description: String) {
        precondition(value, description)
        checks += 1
    }

    static func decode<T: Decodable>(_ type: T.Type, _ text: String) -> T {
        try! JSONDecoder().decode(T.self, from: Data(text.utf8))
    }

    static func job(_ id: String, _ status: String, assignee: String? = "u-me", created: String = "2026-12-19T10:00:00Z",
                    reference: String? = "1042") -> V1.Job {
        func q(_ s: String?) -> String { s.map { "\"\($0)\"" } ?? "null" }
        return decode(V1.Job.self, #"{"id":"\#(id)","workspace_id":"ws-1","vehicle_id":"veh-1","vehicle_snapshot_id":null,"title":"Front brake service","reference":\#(q(reference)),"assignee_user_id":\#(q(assignee)),"status":"\#(status)","created_by":"u-owner","created_at":"\#(created)","started_at":null,"completed_at":null,"completed_by":null,"completion_summary":null,"version":1,"simulated":true}"#)
    }

    static func observation(_ id: String, job: String, acknowledged: Bool) -> V1.Observation {
        let ack = acknowledged ? #""u-owner""# : "null"
        let ackAt = acknowledged ? #""2026-12-19T10:40:00Z""# : "null"
        return decode(V1.Observation.self, #"{"id":"\#(id)","work_order_id":"\#(job)","author_user_id":"u-tech","text":"Rear pads show wear","text_available":true,"created_at":"2026-12-19T10:05:00Z","acknowledged_by":\#(ack),"acknowledged_at":\#(ackAt),"simulated":true}"#)
    }

    static func member(_ id: String, _ role: String, name: String?, email: String?) -> V1.Member {
        func q(_ s: String?) -> String { s.map { "\"\($0)\"" } ?? "null" }
        return decode(V1.Member.self, #"{"user_id":"\#(id)","email":\#(q(email)),"display_name":\#(q(name)),"role":"\#(role)"}"#)
    }

    static func main() {
        // The job track.
        check(JobLifecycle.stages == ["Scheduled", "In progress", "Completed"], "three stages")
        check(JobLifecycle.reached(.scheduled) == 0 && JobLifecycle.reached(.inProgress) == 1
              && JobLifecycle.reached(.completed) == 2, "stages reached in order")
        check(JobLifecycle.reached(.cancelled) == nil, "a cancelled job leaves the track")

        // The dictation dial: only this field's own session is live.
        check(DictationFace.of(.idle, target: .observation) == .ready, "idle is ready")
        check(DictationFace.of(.requestingPermission(.draft(.observation)), target: .observation) == .starting, "starting")
        check(DictationFace.of(.listening(.draft(.observation)), target: .observation) == .listening, "listening")
        check(DictationFace.of(.finishing(.draft(.observation)), target: .observation) == .finishing, "finishing")
        check(DictationFace.of(.listening(.draft(.summary)), target: .observation) == .elsewhere, "the other field is elsewhere")
        let readBack = DictationReadBack(kind: .observation, text: "Rear pads")
        check(DictationFace.of(.listening(.confirm(readBack)), target: .observation) == .elsewhere,
              "a voice confirmation is elsewhere, not this field listening")
        let denied = DictationFace.of(.unavailable(.microphoneDenied), target: .summary)
        check(denied == .unavailable(message: DictationUnavailable.microphoneDenied.message, canRetry: true),
              "a denial may change: retry offered")
        check(denied.tappable, "a retryable face can be tapped")
        let never = DictationFace.of(.unavailable(.onDeviceUnsupported), target: .summary)
        check(!never.tappable, "an iPhone that can never dictate offers no retry")
        check(!DictationFace.elsewhere.tappable && !DictationFace.finishing.tappable, "busy faces can't be tapped")
        check(DictationFace.ready.tappable && DictationFace.listening.tappable, "ready and listening can be tapped")
        check(DictationFace.listening.isLive && DictationFace.starting.isLive && !DictationFace.ready.isLive, "live faces")
        check(DictationFace.ready.title == "Tap to dictate" && DictationFace.ready.detail == nil, "ready copy: the title alone")
        check(DictationFace.finishedSpeaking(from: .listening, to: .ready), "stopped talking: read back")
        check(DictationFace.finishedSpeaking(from: .finishing, to: .ready), "finished: read back")
        check(!DictationFace.finishedSpeaking(from: .ready, to: .ready), "nothing said: no read-back")
        check(!DictationFace.finishedSpeaking(from: .listening, to: .elsewhere), "mic taken: no read-back")
        check(!DictationFace.finishedSpeaking(from: .listening, to: .unavailable(message: "x", canRetry: true)), "failed: no read-back")

        // The next job after a completion: mine only, in progress first, then the oldest scheduled.
        let done = job("done", "in_progress")
        let open = [
            done,
            job("other", "in_progress", assignee: "u-other"),
            job("later", "scheduled", created: "2026-12-19T12:00:00Z"),
            job("sooner", "scheduled", created: "2026-12-19T09:00:00Z"),
        ]
        check(JobFlowNext.after(done, open: open, me: "u-me")?.id == "sooner", "the oldest scheduled of mine")
        check(JobFlowNext.after(done, open: open + [job("going", "in_progress")], me: "u-me")?.id == "going",
              "one in progress comes first")
        check(JobFlowNext.after(done, open: [done, job("other", "scheduled", assignee: "u-other")], me: "u-me") == nil,
              "never someone else's job")
        check(JobFlowNext.after(done, open: open, me: nil) == nil, "no caller, no next job")

        // A note's status line.
        check(NoteStatus.text(observation("o1", job: "j", acknowledged: false)) == "Waiting for review", "waiting")
        check(NoteStatus.text(observation("o2", job: "j", acknowledged: true)) == "Read by your manager", "read")

        // The manager's filters.
        let jobs = [job("a", "in_progress"), job("b", "scheduled"), job("c", "completed"), job("d", "cancelled")]
        let notes = ["a": [observation("o1", job: "a", acknowledged: true)],
                     "b": [observation("o2", job: "b", acknowledged: false)]]
        check(ManagerJobFilter.active.jobs(jobs, observations: notes).map(\.id) == ["a"], "in progress")
        check(ManagerJobFilter.upcoming.jobs(jobs, observations: notes).map(\.id) == ["b"], "upcoming")
        check(ManagerJobFilter.review.jobs(jobs, observations: notes).map(\.id) == ["b"], "only unread notes need review")
        check(ManagerJobFilter.done.jobs(jobs, observations: notes).map(\.id) == ["c", "d"], "done holds closed jobs")
        check(ManagerJobFilter.all.jobs(jobs, observations: notes).count == 4, "all")
        check(ManagerJobFilter.landing(jobs) == .active, "lands on in progress")
        check(ManagerJobFilter.landing([job("b", "scheduled")]) == .upcoming, "else upcoming")
        check(ManagerJobFilter.landing([job("c", "completed")]) == .all, "else all")
        check(ManagerJobFilter.landing([]) == .all, "no jobs: all")

        // The team: owners, managers, technicians; you first among equals; names never invented.
        let members = [
            member("t2", "member", name: "Sam Patel", email: nil),
            member("t1", "member", name: nil, email: "alex.kim@shop.example"),
            member("a1", "admin", name: "Morgan Reyes", email: nil),
            member("o2", "owner", name: "Zed Owner", email: nil),
            member("me", "owner", name: "Dana Ortiz", email: nil),
        ]
        check(TeamRoster.ordered(members, me: "me").map(\.userID) == ["me", "o2", "a1", "t1", "t2"], "team order")
        check(TeamRoster.name(members[1]) == "Alex Kim", "the email's tidy local part when there is no name")
        check(TeamRoster.name(member("x", "member", name: nil, email: "j_99@shop.example")) == "j_99",
              "an untidy local part is shown as it is")
        check(TeamRoster.name(member("x", "member", name: "  ", email: nil)) == "", "no name and no email: nothing invented")

        // Invitation expiry in words.
        let now = V1.date("2026-12-20T09:00:00Z")!
        check(InvitationExpiry.text("2026-12-26T10:00:00Z", now: now) == "Expires in 6 days", "days")
        check(InvitationExpiry.text("2026-12-21T10:00:00Z", now: now) == "Expires tomorrow", "tomorrow")
        check(InvitationExpiry.text("2026-12-20T18:00:00Z", now: now) == "Expires today", "today")
        check(InvitationExpiry.text("2026-12-20T08:00:00Z", now: now) == "Expired", "expired")
        check(InvitationExpiry.text("not a date", now: now) == nil, "an unreadable date says nothing")

        // The greeting.
        check(Greeting.text(hour: 8, name: "Dana Ortiz") == "Good morning, Dana", "morning, first name only")
        check(Greeting.text(hour: 14, name: "Dana") == "Good afternoon, Dana", "afternoon")
        check(Greeting.text(hour: 21, name: nil) == "Good evening", "no name, no comma")
        check(Greeting.text(hour: 2, name: "") == "Good evening", "small hours, empty name")

        // The repair order shown once: "RO" is added only when the reference doesn't already carry it.
        check(V1.Job.roLabel("1042") == "RO 1042", "a bare number gains RO")
        check(V1.Job.roLabel("SIM-RO-1005") == "SIM-RO-1005", "a reference with RO stays as it is")
        check(V1.Job.roLabel("RO-77") == "RO-77" && V1.Job.roLabel("ro 12") == "ro 12", "RO first, any case")
        check(V1.Job.roLabel("  ") == nil && V1.Job.roLabel(nil) == nil, "no reference, no label")
        check(job("h", "scheduled", reference: "SIM-RO-1005").heading == "SIM-RO-1005 · Front brake service", "heading, RO once")
        check(job("h", "scheduled", reference: nil).heading == "Front brake service", "no reference: the title alone")

        print("WorkFlowTests: \(checks) checks passed")
    }
}
