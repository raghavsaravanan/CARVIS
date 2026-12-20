import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// swiftc V1Contract.swift V1Client.swift V1Answers.swift V1Vehicles.swift V1Jobs.swift CallFeed.swift WorkContext.swift
/// this file. The Call stage's turns come only from real data (the transcript, a typed reply, a recorded turn); the
/// headline value is found verbatim in the reply; partial transcripts keep their stable words; and the home's work
/// context and next step follow the caller's jobs and the confirmed vehicle.
@main
struct CallFeedTests {
    static func main() {
        var checks = 0
        func check(_ value: Bool, _ description: String) {
            precondition(value, description)
            checks += 1
        }

        // MARK: The headline value

        let front = AnswerValue.find(in: "Simulated data. The front wheel nut installation torque for the 2021 SimMotors Sim One is 143 newton meters. Tighten the nuts in a star pattern.")
        check(front == AnswerValue(number: "143", unit: "N·m", original: "143 newton meters"), "spelled-out torque")
        check(front?.display == "143 N·m", "display with a space")
        check(AnswerValue.find(in: "Torque to 98 Nm.")?.display == "98 N·m", "Nm")
        check(AnswerValue.find(in: "Use 12.5 N·m, then 90 degrees.")?.number == "12.5", "decimal, first value wins")
        check(AnswerValue.find(in: "Ride height is 731 millimeters.")?.display == "731 mm", "millimeters")
        check(AnswerValue.find(in: "Fill to 4.5 liters")?.display == "4.5 L", "liters")
        check(AnswerValue.find(in: "Set to 35 psi cold")?.display == "35 psi", "psi")
        check(AnswerValue.find(in: "About 80 lb-ft")?.unit == "lb·ft", "pound-feet")
        check(AnswerValue.find(in: "Charge to 100%")?.display == "100%", "percent has no space")
        check(AnswerValue.find(in: "Front or rear axle? The wheel nut torque differs.") == nil, "no number, no value")
        check(AnswerValue.find(in: "See step 4 of 6 on page 12.") == nil, "a number without a unit is not a value")
        check(AnswerValue.find(in: "Part 1234mmX is not a value") == nil, "a unit must end at a word boundary")
        check(AnswerValue.find(in: "Version2 3mm") == AnswerValue(number: "3", unit: "mm", original: "3mm"), "no space")

        // MARK: Partial transcripts

        let a = TranscriptRevision.words("What's the torque on the front")
        let b = TranscriptRevision.words("What's the torque on the front wheel nuts?")
        check(TranscriptRevision.stablePrefix(a, b) == 6, "growing transcript keeps every word")
        let c = TranscriptRevision.words("What's the torque on the front wheel nut torque")
        check(TranscriptRevision.stablePrefix(b, c) == 7, "a revised tail re-reveals only from the change")
        check(TranscriptRevision.stablePrefix(["Front"], ["front,"]) == 1, "case and punctuation are not a revision")
        check(TranscriptRevision.stablePrefix([], b) == 0, "nothing heard yet")
        check(TranscriptRevision.words("  two   words ") == ["two", "words"], "whitespace collapses")

        // MARK: Voice turns

        let lines = [CallFeed.VoiceLine(fromCarvis: true, text: "Hi, what can I help with?"),
                     CallFeed.VoiceLine(fromCarvis: false, text: "Front wheel nut torque?"),
                     CallFeed.VoiceLine(fromCarvis: true, text: "One hundred forty-three newton meters,"),
                     CallFeed.VoiceLine(fromCarvis: true, text: "143 newton meters in a star pattern.")]
        let voice = CallFeed.voice(lines: lines, partial: "And the rear")
        check(voice.count == 2, "a greeting is not a turn; the partial is the next")
        check(voice[0].status == .spoken && voice[0].question == "Front wheel nut torque?", "question then spoken reply")
        check(voice[0].reply == "One hundred forty-three newton meters, 143 newton meters in a star pattern.", "lines join")
        check(voice[0].value?.display == "143 N·m", "the spoken value is highlighted from the text")
        check(voice[0].evidence.isEmpty && voice[0].origin == .voice, "a call carries no evidence to the app")
        check(voice[1].status == .hearing && voice[1].words == ["And", "the", "rear"], "the partial is being heard")
        let asked = CallFeed.voice(lines: Array(lines.prefix(2)), partial: " ")
        check(asked.count == 1 && asked[0].status == .asked && !asked[0].isSettled, "final question waits; never checking")
        check(CallFeed.voice(lines: [], partial: "").isEmpty, "nothing said")

        // MARK: Typed turns

        let reply = try! JSONDecoder().decode(V1.QuestionReply.self, from: Data(#"""
        {"status":"answered","text":"Simulated data. The front wheel nut torque is 143 newton meters.","simulated":true,
         "turn":{"id":"t1","conversation_id":"c1","created_at":"2026-12-19T10:00:00Z","outcome":"answered",
                 "refusal_reason":null,"question_text":"front torque","answer_text":"Simulated data. The front wheel nut torque is 143 newton meters.",
                 "text_available":true,"simulated":true,
                 "evidence":[{"ordinal":1,"evidence_id":"e1","version":2,"status":"simulated","title":"Manual",
                              "publisher":"SimMotors","revision":"1","page":12,"section":"Wheels","table":null,
                              "conditions":["Dry threads","Steel wheels"]},
                             {"ordinal":2,"evidence_id":"e2","version":1,"status":"simulated","title":"Manual",
                              "publisher":null,"revision":null,"page":13,"section":null,"table":null,
                              "conditions":["Dry threads"]}]}}
        """#.utf8))
        let refusal = try! JSONDecoder().decode(V1.QuestionReply.self, from: Data(#"""
        {"status":"unsupported","text":"Simulated data. CARVIS has no record that answers this, 5 mm or otherwise.","simulated":true,"turn":null}
        """#.utf8))
        var machine = TypedQuestionMachine()
        let first = machine.submit("front torque", key: "k1")!
        let checking = CallFeed.typed(machine)
        check(checking.count == 1 && checking[0].status == .checking && checking[0].id == "k1", "in flight is checking")
        machine.receive(reply, for: first)
        let answered = CallFeed.typed(machine)
        check(answered[0].status == .answered && answered[0].value?.display == "143 N·m", "answered with its value")
        check(answered[0].reply == reply.text && answered[0].simulated, "reply verbatim, simulated kept")
        check(answered[0].evidence.count == 2 && answered[0].conditions == ["Dry threads", "Steel wheels"], "conditions once")
        let second = machine.submit("cylinder head", key: "k2")!
        machine.receive(refusal, for: second)
        let refused = CallFeed.typed(machine)
        check(refused[1].status == .refused(.unsupported) && refused[1].value == nil, "a refusal never has a value")
        check(refused[1].reply == refusal.text, "refusal text verbatim")
        let third = machine.submit("rotor", key: "k3")!
        machine.fail(QuestionProblem.question(.transport), for: third)
        let failed = CallFeed.typed(machine)
        check(failed.count == 3, "the failed question stays on the stage")
        if case .failed(let problem) = failed[2].status { check(problem.isRetryable, "offline can be retried") }
        else { check(false, "failed status") }

        // A recorded turn whose text is gone keeps its outcome and sources.
        let recorded = CallFeed.recorded(reply.turn!, status: .answered)
        check(recorded.origin == .recorded && recorded.value?.number == "143" && recorded.textAvailable, "recorded answer")
        let recall = HistoryRecall.of([reply.turn!], status: { _ in .answered })
        check(recall?.value == "143 N·m" && recall?.refused == false, "History recalls the first answer's value")
        check(HistoryRecall.of([reply.turn!], status: { _ in .refused(.clarification) })?.refused == true,
              "a refusal is recalled as one, with no value")
        check(HistoryRecall.of([], status: { _ in .answered }) == nil, "nothing read, nothing recalled")

        // MARK: Pacing

        check(TypedPacing.lockDelay(sentAt: 0, arrived: 0.3) == TypedPacing.minimumChecking - 0.3, "fast reply waits")
        check(TypedPacing.vehicleLock < TypedPacing.minimumChecking, "the vehicle step locks before the records step")

        // Home reach: the Dial never invites "Tap to talk" when a call could not work.
        check(HomeReach.from(problems: [nil, nil]) == .reachable && HomeReach.reachable.dialState == nil, "reachable")
        check(HomeReach.from(problems: ["You're offline. Connect and try again.", nil]) == .offline, "offline")
        check(HomeReach.from(problems: [nil, "CARVIS can't be reached right now. Try again in a moment."]) == .fault, "fault")
        check(HomeReach.from(problems: ["CARVIS could not do this", "You're offline."]) == .offline, "offline wins")
        check(HomeReach.from(problems: [""]) == .reachable, "an empty notice is no problem")
        check(HomeReach.offline.dialState == .unavailable("Offline") && HomeReach.fault.dialState == .error(nil),
              "offline is the broken ring, a fault the fractured one")
        check(HomeReach.offline.title == "Offline" && HomeReach.fault.title == "CARVIS can't be reached", "short titles")
        check(TypedPacing.lockDelay(sentAt: 0, arrived: 4) == 0, "slow reply locks at once")

        // The Dial's flight from Home to the call stage.
        let screen = CGRect(x: 0, y: 0, width: 400, height: 800)
        check(DialFlightMath.coverDiameter(from: CGPoint(x: 0, y: 0), in: screen) == 2 * hypot(400, 800),
              "from a corner the iris reaches the far corner")
        check(abs(DialFlightMath.coverDiameter(from: CGPoint(x: 200, y: 400), in: screen) - hypot(400, 800)) < 0.001,
              "from the centre half that")
        let hero = CGRect(x: 100, y: 100, width: 200, height: 200)
        let stage = CGRect(x: 80, y: 200, width: 240, height: 240)
        check(DialFlightMath.waypoint(from: hero, to: stage, at: 0) == hero, "starts on the hero")
        check(DialFlightMath.waypoint(from: hero, to: stage, at: 1) == stage, "lands on the stage")
        check(DialFlightMath.waypoint(from: hero, to: stage, at: 0.5) == CGRect(x: 90, y: 150, width: 220, height: 220),
              "position and size move together")
        check(DialFlightMath.waypoint(from: hero, to: stage, at: 2) == stage, "never overshoots")

        // MARK: Work context

        func job(_ id: String, _ vehicle: String, _ status: String, _ ref: String?, assignee: String? = "me",
                 _ title: String = "Brake service") -> V1.Job {
            try! JSONDecoder().decode(V1.Job.self, from: Data("""
            {"id":"\(id)","workspace_id":"w","vehicle_id":"\(vehicle)","vehicle_snapshot_id":null,"title":"\(title)",
             "reference":\(ref.map { "\"\($0)\"" } ?? "null"),"assignee_user_id":\(assignee.map { "\"\($0)\"" } ?? "null"),
             "status":"\(status)","created_by":"m","created_at":"2026-12-19T08:00:00Z","started_at":null,
             "completed_at":null,"completed_by":null,"completion_summary":null,"version":1,"simulated":true}
            """.utf8))
        }
        let scheduled = job("j1", "v1", "scheduled", "1042")
        let progress = job("j2", "v2", "in_progress", "1043", "Front wheel refit")
        let others = job("j3", "v1", "in_progress", "1044", assignee: "sam")
        let open = [scheduled, progress, others]
        check(WorkContext.current(open, me: "me", activeVehicleID: "v1", picked: nil)?.id == "j1",
              "the job on the confirmed vehicle comes first")
        check(WorkContext.current(open, me: "me", activeVehicleID: nil, picked: nil)?.id == "j2", "else my job in progress")
        check(WorkContext.current(open, me: "me", activeVehicleID: "v2", picked: "j1")?.id == "j1", "a pick is kept")
        check(WorkContext.current(open, me: "me", activeVehicleID: nil, picked: "gone")?.id == "j2", "a stale pick is dropped")
        check(WorkContext.current([others], me: "me", activeVehicleID: "v1", picked: nil) == nil, "never someone else's job")
        let resume = WorkContext.next(current: progress, open: open, me: "me")
        check(resume?.verb == .resume && resume?.job.id == "j2", "resume the job in progress")
        check(WorkContext.next(current: scheduled, open: open, me: "me")?.verb == .start, "start a scheduled one")
        check(WorkContext.next(current: nil, open: [scheduled], me: "me")?.job.id == "j1", "else the first of mine")
        check(WorkContext.next(current: nil, open: [others], me: "me") == nil, "nothing of mine, nothing suggested")
        check(WorkContext.label(progress) == "RO 1043 · Front wheel refit", "short label with the RO")
        check(WorkContext.label(job("j4", "v", "scheduled", nil, "Cabin filter (simulated job)")) == "Cabin filter (simulated job)",
              "titles stay verbatim")
        check(WorkContext.label(job("j5", "v", "scheduled", "SIM-RO-1005", "Refit")) == "SIM-RO-1005 · Refit", "RO said once")
        check(WorkContext.reference(progress) == "RO 1043", "reference alone")
        check(WorkContext.needsConfirmation(scheduled, activeVehicleID: "v2"), "choosing a job on another vehicle confirms it")
        check(!WorkContext.needsConfirmation(scheduled, activeVehicleID: "v1"), "same vehicle, nothing to do")

        check(CallFeed.finalized("What's the torque on the front wheel") == "What's the torque on the front wheel?", "a question gets its mark")
        check(CallFeed.finalized("How tight.") == "How tight.", "punctuation kept as transcribed")
        check(CallFeed.finalized("Front left caliper seized") == "Front left caliper seized", "a statement stays a statement")
        check(CallFeed.finalized("") == "", "empty")

        print("Call feed, value, transcript and work context checks passed: \(checks)")
    }
}
