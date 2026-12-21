import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The vendor-free voice session end to end with fakes (ADR-0013, VC-1 and VC-3): `VoiceSessionController` driving a
/// `VoiceTurnEngine` over a fake recognizer, player, clock, audio claim and question transaction. Checks that capture
/// is released on End, sign-out and an interruption; that late replies are discarded (A13) after End, sign-out, a
/// vehicle switch, an interruption or for a stale generation, and expired tickets are not read; that only a verified
/// ticket of the shown turn or a bundled phrase is spoken (M6, A9); the protected readout one segment at a time, a
/// ducked value read again, "repeat" and "continue" (protocol 13 §5, case 29) and the unheard-warning notice (A10);
/// the follow-up window, idle, wake-only and barge-in; and per-turn timings. Tickets are signed with a test stand-in
/// (`Tests/Support/TestSpeech.swift`), not Ed25519. No audio, no network.
/// Run: see the "Voice session" step in .github/workflows/ci.yml.

@MainActor
final class FakeSTT: STTStream {
    var onResult: ((String, Bool) -> Void)?
    var onFailure: ((String) -> Void)?
    var starts = 0
    var stops = 0
    var running = false
    func start() { starts += 1; running = true }
    func stop() { stops += 1; running = false }
    func say(_ text: String, final: Bool = false) { if running { onResult?(text, final) } }
}

@MainActor
final class FakePlayer: SpeechPlayer {
    var spoken: [ApprovedSpeech] = []
    var completion: (@MainActor () -> Void)?
    var cancels = 0
    var ducks: [Bool] = []
    func speak(_ speech: ApprovedSpeech, completion: @escaping @MainActor () -> Void) {
        spoken.append(speech)
        self.completion = completion
    }
    func cancel() {
        cancels += 1
        let done = completion
        completion = nil
        done?()
    }
    func duck(_ on: Bool) { ducks.append(on) }
    func finish() {
        let done = completion
        completion = nil
        done?()
    }
}

@MainActor
final class FakeEarcons: EarconPlayer {
    var played: [Earcon] = []
    var thinking: [Bool] = []
    func play(_ earcon: Earcon) { played.append(earcon) }
    func thinking(_ on: Bool) { thinking.append(on) }
}

@MainActor
final class FakeClock: VoiceScheduler {
    final class Timer: VoiceTimerHandle {
        let at: Double
        let action: @MainActor () -> Void
        var cancelled = false
        init(at: Double, action: @escaping @MainActor () -> Void) { self.at = at; self.action = action }
        func cancel() { cancelled = true }
    }
    var now: Double = 1_000
    var timers: [Timer] = []
    func after(_ seconds: Double, _ action: @escaping @MainActor () -> Void) -> any VoiceTimerHandle {
        let timer = Timer(at: now + seconds, action: action)
        timers.append(timer)
        return timer
    }
    /// Moves time forward, firing due timers in order.
    func advance(_ seconds: Double) {
        let end = now + seconds
        while let next = timers.filter({ !$0.cancelled && $0.at <= end }).min(by: { $0.at < $1.at }) {
            now = max(now, next.at)
            next.cancelled = true
            next.action()
        }
        now = end
        timers.removeAll { $0.cancelled }
    }
}

@MainActor
final class FakeSubmitter: VoiceQuestionSubmitter {
    var asked: [String] = []
    var hold = false
    var held: [CheckedContinuation<VoiceAnswer, Never>] = []
    var answer: (String) -> VoiceAnswer = { _ in voiced(id: "t1", ["Simulated data. Coolant: SimMotors long-life."]) }
    var again: [(transcript: String, key: String)] = []
    var answerAgain: (String) -> VoiceAnswer = { key in voiced(id: "t1", ["Simulated data. Coolant: SimMotors long-life."], key: key) }
    func askByVoice(_ text: String) async -> VoiceAnswer {
        asked.append(text)
        if hold { return await withCheckedContinuation { held.append($0) } }
        return answer(text)
    }
    func askAgain(_ transcript: String, key: String) async -> VoiceAnswer {
        again.append((transcript, key))
        return answerAgain(key)
    }
    func release(_ value: VoiceAnswer) { held.removeFirst().resume(returning: value) }
}

@MainActor
final class FakeAudio: VoiceSessionAudio {
    var acquireError: Error?
    var holdAcquire = false
    var acquireContinuation: CheckedContinuation<Void, Never>?
    var acquired = 0
    var released = 0
    /// True while a completed acquire's claim is held, as `VoiceAudioEngine` would hold it. A release before the
    /// acquire completes releases nothing (the real engine's release is a no-op for a claim not yet taken).
    var holding = false
    var current: VoiceRouteStatus = .ready
    var interrupt: ((String) -> Void)?
    var routeChange: (() -> Void)?
    func acquire(onInterrupted: @escaping @MainActor (String) -> Void,
                 onRouteChange: @escaping @MainActor () -> Void) async throws {
        acquired += 1
        interrupt = onInterrupted
        routeChange = onRouteChange
        if holdAcquire { await withCheckedContinuation { acquireContinuation = $0 } }
        if let acquireError { throw acquireError }
        // Worst case: the acquire completes even when its task was cancelled meanwhile.
        holding = true
    }
    func status() -> VoiceRouteStatus { current }
    func release() async {
        released += 1
        holding = false
    }
}

struct AudioDenied: LocalizedError { var errorDescription: String? { "Allow microphone access for CARVIS in Settings." } }

func reply(id: String?, text: String, recorded: String? = nil, status: String = "answered") -> V1.QuestionReply {
    let turn = id.map { id in
        """
        {"id":"\(id)","conversation_id":"c1","created_at":"2026-12-20T10:00:00Z","outcome":"\(status == "answered" ? "answered" : "refused")",
         "refusal_reason":\(status == "answered" ? "null" : "\"\(status)\""),"question_text":"q","answer_text":"\(recorded ?? text)",
         "text_available":true,"evidence":[],"simulated":true}
        """
    } ?? "null"
    let json = #"{"status":"\#(status)","text":"\#(text)","simulated":true,"turn":\#(turn)}"#
    return try! JSONDecoder().decode(V1.QuestionReply.self, from: Data(json.utf8))
}

/// A voice-session reply with a valid (test-signed) ticket over `texts`, one segment each; the card shows the joined
/// text. `recorded` makes the turn record differ from the reply; `expired` dates the ticket two minutes back.
func voiced(id: String?, _ texts: [String], kinds: [SegmentKind]? = nil, values: [Bool]? = nil,
            status: String = "answered", key: String = "k1", transcript: String = "the question",
            recorded: String? = nil, expired: Bool = false) -> VoiceAnswer {
    let segments = TestTickets.segments(texts, kinds: kinds, values: values)
    let text = texts.joined(separator: " ")
    var fields = TestTickets.fields(segments: segments, turn: id, key: key, status: status)
    if expired {
        fields.iat -= 120
        fields.exp -= 120
    }
    return .spoken(VoiceReply(kind: .answer, reply: reply(id: id, text: text, recorded: recorded, status: status),
                              text: text, speech: TestTickets.speech(segments, ticket: TestTickets.ticket(fields)),
                              trust: TestTickets.trust(key: key), transcript: transcript))
}

/// The server heard a control word ("repeat", "continue") rather than a question.
func control(_ word: String) -> VoiceAnswer {
    .spoken(VoiceReply(kind: .control(word), reply: nil, text: "",
                       speech: VoiceSpeech(ticket: nil, spokenText: "", spokenForm: "carvis-spoken-1", segments: []),
                       trust: TestTickets.trust(key: "control"), transcript: word))
}

@main
@MainActor
struct VoiceSessionTests {
    static var checks = 0
    static func check(_ value: Bool, _ label: String, line: Int = #line) {
        precondition(value, "line \(line): \(label)")
        checks += 1
    }
    static func until(_ label: String = "state", _ condition: @escaping @MainActor () -> Bool) async {
        for _ in 0..<2000 {
            if condition() { return }
            await Task.yield()
        }
        preconditionFailure("timed out waiting for \(label)")
    }

    @MainActor
    final class Rig {
        let stt = FakeSTT()
        let player = FakePlayer()
        let earcons = FakeEarcons()
        let clock = FakeClock()
        let submitter = FakeSubmitter()
        let audio = FakeAudio()
        let engine: VoiceTurnEngine
        let controller: VoiceSessionController
        var events: [VoiceSessionEvent] { recorder.events }
        var phases: [VoiceTurnPhase] { recorder.phases }
        var presented: [VoiceExchange] { recorder.presented }
        let recorder = Recorder()

        init(config: VoiceSessionConfig = .initial) {
            engine = VoiceTurnEngine(config: config, stt: stt, player: player, earcons: earcons, scheduler: clock,
                                     submitter: submitter)
            engine.speechVerifier = SpeechTicketVerifier(crypto: TestSpeechCrypto(), now: { TestTickets.now })
            controller = VoiceSessionController(audio: audio, engine: engine)
            let recorder = recorder
            engine.onDelivery = { turn, delivery in recorder.deliveries.append((turn, delivery)) }
            engine.onReport = { turn, report in recorder.reports.append((turn, report)) }
            controller.onEvent = { recorder.events.append($0) }
            controller.onTurn = { recorder.phases.append($0) }
            engine.onPresent = { recorder.presented.append($0) }
        }

        /// Start, acquire, verify the route: the first turn is listening.
        func live() async {
            let recorder = recorder
            controller.start()
            await until("connected") { recorder.events.contains(.connected) }
            controller.verifyRoute()
            await until("route ready") { recorder.events.contains(.routeReady) }
        }

        func endedCount() -> Int { events.filter { if case .ended = $0 { true } else { false } }.count }
    }

    @MainActor
    final class Recorder {
        var events: [VoiceSessionEvent] = []
        var phases: [VoiceTurnPhase] = []
        var presented: [VoiceExchange] = []
        var deliveries: [(turn: String?, delivery: Readout.Delivery)] = []
        /// What the app sends to the server's record of each turn (VC-4a).
        var reports: [(turn: String, report: DeliveryReport)] = []
        func reported(_ turn: String) -> [DeliveryReport] { reports.filter { $0.turn == turn }.map(\.report) }
    }

    static func main() async {
        await fullLoop()
        await lateAfterEnd()
        await lateAfterSignOutVehicleSwitchInterruption()
        await staleGeneration()
        await speechOnlyForShownTurn()
        await idleWakeAndBargeIn()
        await startFailureAndAbandon()
        await abandonedAcquireReleases()
        await vehicleChangedInFlight()
        await tapEndsTheTurn()
        await muteAndRoute()
        await protectedReadout()
        await duckedValueReadAgain()
        await repeatAndContinue()
        await duckedFinalValue()
        await stopDuringNotice()
        await warningInterruption()
        await warningBackgroundNoise()
        await warningSessionTermination()
        await warningResumption()
        await warningReportsAndRestore()
        serverContract()
        print("VoiceSessionTests: \(checks) checks passed")
    }

    // MARK: A whole turn, follow-up, idle and wake

    static func fullLoop() async {
        let rig = Rig()
        await rig.live()
        check(rig.audio.acquired == 1 && rig.engine.isOpen && rig.engine.phase == .listening, "first turn listening")
        check(rig.stt.running && rig.earcons.played == [.listening], "recognizer on, listening earcon")

        rig.stt.say("what's the coolant type for the")
        check(rig.engine.phase == .heard, "heard")
        rig.clock.advance(1.0)
        check(rig.engine.phase == .heard, "a 1 s pause after an incomplete fragment keeps the turn")
        rig.stt.say("what's the coolant type for the", final: true)
        rig.stt.say("engine")
        rig.clock.advance(0.7)
        check(rig.engine.phase == .thinking, "the end of turn submitted it")
        await until("submitted") { rig.submitter.asked.count == 1 }
        check(rig.submitter.asked == ["what's the coolant type for the engine"], "merged text into the typed transaction")
        await until("presented") { rig.presented.count == 1 }
        check(rig.engine.phase == .speaking, "speaking")
        let text = "Simulated data. Coolant: SimMotors long-life."
        check(rig.player.spoken.last?.text == text && rig.player.spoken.last?.source == .turn("t1"),
              "the reply's recorded text, verbatim, from the presented turn")
        check(rig.earcons.thinking == [true, false], "thinking tick on, then off")
        check(rig.engine.timings.count == 1 && rig.engine.timings[0].reason == .complete
              && rig.engine.timings[0].fragments == 2, "per-turn timing recorded")

        rig.player.finish()
        check(rig.engine.phase == .followUp && rig.stt.running, "follow-up window listens without the wake phrase")
        rig.clock.advance(10)
        check(rig.engine.phase == .idle && rig.engine.mode == .wakeOnly, "after the window: idle, wake phrase only")

        // Idle drops everything that is not the wake phrase.
        rig.stt.say("check the torque spec", final: true)
        check(rig.engine.phase == .idle && rig.submitter.asked.count == 1, "no wake: nothing heard, nothing sent")
        rig.stt.say("hey carvis what brake fluid does it take")
        check(rig.engine.phase == .heard, "wake opens a turn with the words after it")
        rig.clock.advance(0.7)
        await until("second") { rig.submitter.asked.count == 2 }
        check(rig.submitter.asked[1] == "what brake fluid does it take", "wake phrase removed, words kept")

        // End releases the capture once.
        await until("second presented") { rig.presented.count == 2 }
        rig.controller.end()
        check(rig.endedCount() == 1 && !rig.engine.isOpen && rig.player.cancels >= 1, "End closes and stops speech")
        rig.controller.shutdown()
        await until("shutdown") { rig.events.contains(.shutdownComplete) }
        check(rig.audio.released == 1 && !rig.stt.running, "capture released on End")
        rig.controller.end()
        check(rig.endedCount() == 1, "a second End reports nothing")
    }

    // MARK: A13

    static func lateAfterEnd() async {
        let rig = Rig()
        rig.submitter.hold = true
        await rig.live()
        rig.stt.say("what's the coolant type")
        rig.clock.advance(0.7)
        await until("held") { rig.submitter.held.count == 1 }
        rig.controller.end()
        rig.submitter.release(.reply(reply(id: "t9", text: "Simulated data. Late.")))
        for _ in 0..<50 { await Task.yield() }
        check(rig.presented.isEmpty && rig.player.spoken.isEmpty, "a reply after End is never shown or spoken")
        rig.controller.shutdown()
        await until("shutdown") { rig.events.contains(.shutdownComplete) }
        check(rig.audio.released == 1, "released")
    }

    static func lateAfterSignOutVehicleSwitchInterruption() async {
        for (label, close) in [("sign-out", 0), ("vehicle switch", 1), ("interruption", 2)] {
            let rig = Rig()
            rig.submitter.hold = true
            await rig.live()
            rig.stt.say("what's the coolant type")
            rig.clock.advance(0.7)
            await until("held") { rig.submitter.held.count == 1 }
            switch close {
            case 0: rig.controller.close(.signedOut)
            case 1: rig.controller.close(.vehicleSwitched)
            default: rig.audio.interrupt?("another app or a call")
            }
            check(rig.endedCount() == 1 && !rig.engine.isOpen, "\(label): the session ends once")
            if close == 1 {
                check(rig.events.contains(.ended("The vehicle changed. Start a new session for the confirmed vehicle.")),
                      "vehicle switch says why")
            }
            if close == 2 {
                check(rig.events.contains(.ended("Audio was interrupted, so the session ended.")), "interruption says why")
            }
            rig.submitter.release(.reply(reply(id: "t9", text: "Simulated data. Late.")))
            for _ in 0..<50 { await Task.yield() }
            check(rig.presented.isEmpty && rig.player.spoken.isEmpty, "\(label): the late reply is dropped")
            check(!rig.stt.running, "\(label): recognition stopped")
            rig.controller.shutdown()
            await until("shutdown") { rig.events.contains(.shutdownComplete) }
            check(rig.audio.released == 1, "\(label): capture released")
        }
    }

    static func staleGeneration() async {
        let rig = Rig()
        rig.submitter.hold = true
        await rig.live()
        rig.stt.say("first question here")
        rig.clock.advance(0.7)
        await until("first held") { rig.submitter.held.count == 1 }
        // The session closes and a new one opens on the same engine (a new generation).
        rig.engine.close(.ended)
        rig.engine.open()
        check(rig.engine.machine.session == 2, "second generation")
        rig.stt.say("second question here")
        rig.clock.advance(0.7)
        await until("second held") { rig.submitter.held.count == 2 }
        rig.submitter.release(voiced(id: "old", ["Simulated data. Old."]))
        for _ in 0..<50 { await Task.yield() }
        check(rig.presented.isEmpty && rig.engine.phase == .thinking, "the stale generation's reply is ignored")
        rig.submitter.release(voiced(id: "new", ["Simulated data. New."]))
        await until("new presented") { rig.presented.count == 1 }
        check(rig.presented[0].reply?.turn?.id == "new" && rig.player.spoken.last?.text == "Simulated data. New.",
              "only the current turn is shown and spoken")
    }

    // MARK: M6, M7, A9: what is spoken

    static func speechOnlyForShownTurn() async {
        // The screen shows another turn: only "It's on screen."
        var rig = Rig()
        rig.engine.shownTurnID = { "something-else" }
        await rig.live()
        rig.stt.say("what's the coolant type")
        rig.clock.advance(0.7)
        await until("presented") { rig.presented.count == 1 }
        check(rig.player.spoken.last == .phrase(.onScreen), "not the shown turn: a fixed phrase only")

        // A reply whose text is not its turn's record: only "It's on screen."
        rig = Rig()
        rig.submitter.answer = { _ in voiced(id: "t1", ["Simulated data. Shown."], recorded: "Simulated data. Stored.") }
        await rig.live()
        rig.stt.say("what's the coolant type")
        rig.clock.advance(0.7)
        await until("presented") { rig.presented.count == 1 }
        check(rig.player.spoken.last == .phrase(.onScreen), "text differing from the record is not spoken")

        // A refusal recorded as a turn is spoken verbatim; a problem gets the fixed phrase and is shown.
        rig = Rig()
        rig.submitter.answer = { _ in voiced(id: "t2", ["Simulated data. The records disagree."], status: "conflict") }
        await rig.live()
        rig.stt.say("what's the coolant type")
        rig.clock.advance(0.7)
        await until("refusal") { rig.presented.count == 1 }
        check(rig.player.spoken.last?.text == "Simulated data. The records disagree.", "refusal text verbatim")
        check(rig.player.spoken.last?.source == .turn("t2") && rig.presented[0].reply?.turn?.id == "t2",
              "A9: the readout's turn is the turn on screen")

        // A refusal without a turn, under a refusal ticket, is read.
        rig = Rig()
        rig.submitter.answer = { _ in voiced(id: nil, ["Simulated data. I cannot confirm that right now."], status: "unverified") }
        await rig.live()
        rig.stt.say("what's the coolant type")
        rig.clock.advance(0.7)
        await until("turnless refusal") { rig.presented.count == 1 }
        check(rig.player.spoken.last?.source == .refusal, "a turn-less refusal under its ticket")

        // Not read: an expired ticket (A13), no verifier, a ticket of another utterance, the typed path's reply.
        for (label, answer, verifier) in [
            ("an expired ticket", voiced(id: "t1", ["Simulated data. Late."], expired: true), true),
            ("no verifier", voiced(id: "t1", ["Simulated data. Coolant."]), false),
            ("the typed path", VoiceAnswer.reply(reply(id: "t1", text: "Simulated data. Typed.")), true),
        ] {
            rig = Rig()
            if !verifier { rig.engine.speechVerifier = nil }
            rig.submitter.answer = { _ in answer }
            await rig.live()
            rig.stt.say("what's the coolant type")
            rig.clock.advance(0.7)
            await until(label) { rig.presented.count == 1 }
            check(rig.player.spoken.last == .phrase(.onScreen) && rig.presented[0].reply?.turn?.id == "t1",
                  "\(label): shown, and only \"It's on screen.\"")
        }
        rig = Rig()
        rig.submitter.answer = { _ in
            guard case .spoken(let r) = voiced(id: "t1", ["Simulated data. Coolant."], key: "k1") else { fatalError() }
            return .spoken(VoiceReply(kind: r.kind, reply: r.reply, text: r.text, speech: r.speech,
                                      trust: TestTickets.trust(key: "k2"), transcript: r.transcript))
        }
        await rig.live()
        rig.stt.say("what's the coolant type")
        rig.clock.advance(0.7)
        await until("other utterance") { rig.presented.count == 1 }
        check(rig.player.spoken.last == .phrase(.onScreen), "a ticket for another utterance is not read")

        rig = Rig()
        let problem = QuestionProblem(message: "You appear to be offline. Connect, then try again.", next: .retry)
        rig.submitter.answer = { _ in .problem(problem) }
        await rig.live()
        rig.stt.say("what's the coolant type")
        rig.clock.advance(0.7)
        await until("problem") { rig.presented.count == 1 }
        check(rig.presented[0].answer == .problem(problem) && rig.player.spoken.last == .phrase(.noAnswer),
              "a failure is shown, and only a fixed phrase is spoken")

        // Only fillers: "Sorry, say that again?"
        rig = Rig()
        await rig.live()
        rig.stt.say("um", final: true)
        rig.clock.advance(EndOfTurnConfig.initial.fillerSilence)
        check(rig.player.spoken.last == .phrase(.sayAgain) && rig.submitter.asked.isEmpty, "fillers only: ask again, send nothing")
        check(rig.player.spoken.allSatisfy { if case .phrase = $0.source { true } else { false } }, "nothing else synthesized")
    }

    // MARK: Barge-in, tap, idle timeout

    static func idleWakeAndBargeIn() async {
        var config = VoiceSessionConfig.initial
        config.idleTimeout = 60
        let rig = Rig(config: config)
        await rig.live()
        rig.stt.say("what's the coolant type")
        rig.clock.advance(0.7)
        await until("speaking") { rig.engine.phase == .speaking }
        rig.stt.say("hmm")
        check(rig.engine.phase == .ducked && rig.player.ducks.last == true, "onset ducks")
        rig.clock.advance(1.5)
        check(rig.engine.phase == .speaking && rig.player.ducks.last == false, "not genuine: volume returns")
        rig.stt.say("stop")
        check(rig.engine.phase == .stopped && rig.player.cancels >= 1, "a control word stops CARVIS")
        rig.stt.say("which coolant for the radiator")
        rig.clock.advance(0.7)
        await until("asked") { rig.submitter.asked.count == 2 }
        check(rig.submitter.asked[1] == "which coolant for the radiator", "the next turn after a barge-in")
        await until("speaking again") { rig.engine.phase == .speaking }
        rig.controller.tap()
        check(rig.engine.phase == .listening, "tap while speaking: stop and listen")
        rig.clock.advance(EndOfTurnConfig.initial.noSpeech)
        check(rig.engine.phase == .idle, "nothing said: idle")
        rig.controller.tap()
        check(rig.engine.phase == .listening, "tap opens a turn")
        rig.clock.advance(EndOfTurnConfig.initial.noSpeech)
        rig.clock.advance(60)
        check(!rig.engine.isOpen && rig.endedCount() == 1 && rig.events.last == .ended(nil), "idle timeout closes the session")
        rig.controller.shutdown()
        await until("shutdown") { rig.events.contains(.shutdownComplete) }
        check(rig.audio.released == 1, "released after the idle timeout")
    }

    // MARK: Start failure, End during start

    static func startFailureAndAbandon() async {
        var rig = Rig()
        rig.audio.acquireError = AudioDenied()
        rig.controller.start()
        await until("failed") { rig.events.contains { if case .startFailed = $0 { true } else { false } } }
        check(!rig.engine.isOpen && !rig.stt.running, "no session without the microphone")
        rig.controller.shutdown()
        await until("shutdown") { rig.events.contains(.shutdownComplete) }

        rig = Rig()
        rig.audio.holdAcquire = true
        rig.controller.start()
        await until("acquiring") { rig.audio.acquireContinuation != nil }
        rig.controller.end()
        check(rig.endedCount() == 1, "End while acquiring ends at once")
        rig.controller.shutdown()
        rig.audio.acquireContinuation?.resume()
        await until("shutdown") { rig.events.contains(.shutdownComplete) }
        await until("abandoned start settled") { !rig.controller.isBusy }
        check(!rig.events.contains(.connected) && !rig.audio.holding && !rig.engine.isOpen,
              "an abandoned start never connects and holds no claim")
    }

    // MARK: B1: an acquire that completes after End and shutdown is released, and the controller starts again

    static func abandonedAcquireReleases() async {
        for endFirst in [true, false] {
            let label = endFirst ? "End then shutdown" : "shutdown alone"
            let rig = Rig()
            rig.audio.holdAcquire = true
            rig.controller.start()
            await until("acquiring") { rig.audio.acquireContinuation != nil }
            if endFirst {
                rig.controller.end()
                check(rig.endedCount() == 1, "\(label): End while acquiring ends at once")
            }
            rig.controller.shutdown()
            await until("shutdown") { rig.events.contains(.shutdownComplete) }
            check(!rig.audio.holding, "\(label): nothing held yet")
            rig.audio.holdAcquire = false
            let continuation = rig.audio.acquireContinuation
            rig.audio.acquireContinuation = nil
            continuation?.resume()   // the acquire finishes after shutdown: it took the claim
            await until("released") { !rig.controller.isBusy }
            check(!rig.audio.holding, "\(label): the late claim is released at once")
            check(!rig.events.contains(.connected) && !rig.engine.isOpen && !rig.stt.running,
                  "\(label): the stale start never connects or opens a turn")
            rig.controller.start()
            await until("connected again") { rig.events.contains(.connected) }
            check(rig.audio.holding && rig.audio.acquired == 2, "\(label): the controller can start again")
            rig.controller.end()
            rig.controller.shutdown()
            await until("second shutdown") { rig.events.filter { $0 == .shutdownComplete }.count == 2 }
            check(!rig.audio.holding, "\(label): released after the second session")
        }
    }

    // MARK: N1: a vehicle switch while a question is in flight

    static func vehicleChangedInFlight() async {
        let rig = Rig()
        var current = true
        rig.engine.isVehicleCurrent = { current }
        rig.submitter.hold = true
        await rig.live()
        rig.stt.say("what's the coolant type")
        rig.clock.advance(0.7)
        await until("held") { rig.submitter.held.count == 1 }
        current = false
        rig.submitter.release(.reply(reply(id: "t1", text: "Simulated data. Old vehicle.")))
        await until("ended") { rig.endedCount() == 1 }
        check(rig.presented.isEmpty && rig.player.spoken.isEmpty, "a reply for the old vehicle is never shown or spoken")
        check(rig.events.contains(.ended("The vehicle changed. Start a new session for the confirmed vehicle.")),
              "the session closes as a vehicle switch")
        rig.controller.shutdown()
        await until("shutdown") { rig.events.contains(.shutdownComplete) }
        check(!rig.audio.holding, "released")
    }

    // MARK: N2: a tap while words are being collected ends the turn at once

    static func tapEndsTheTurn() async {
        let rig = Rig()
        await rig.live()
        rig.stt.say("what's the torque for the")
        rig.controller.tap()
        check(rig.engine.phase == .thinking, "tap during heard ends the turn without waiting")
        await until("asked") { rig.submitter.asked.count == 1 }
        check(rig.submitter.asked == ["what's the torque for the"] && rig.engine.timings.last?.reason == .explicit,
              "submitted as an explicit end")
        await until("speaking") { rig.engine.phase == .speaking }
        rig.player.finish()
        check(rig.engine.phase == .followUp, "follow-up window")
        rig.controller.tap()
        check(rig.engine.phase == .followUp, "a tap in a silent follow-up window changes nothing")
        rig.stt.say("and the rear")
        rig.controller.tap()
        check(rig.engine.phase == .thinking, "a tap after follow-up words ends that turn")
        await until("asked twice") { rig.submitter.asked.count == 2 }
        await until("speaking again") { rig.engine.phase == .speaking }
        rig.player.finish()
        rig.clock.advance(10)
        rig.controller.tap()
        check(rig.engine.phase == .listening, "idle: a tap opens a turn")
        rig.controller.tap()
        check(rig.engine.phase == .idle, "a tap with nothing said ends the empty turn")
    }

    // MARK: Mute and route

    static func muteAndRoute() async {
        let rig = Rig()
        rig.audio.current = .unavailable("Waiting for an audio input and output.")
        rig.controller.start()
        await until("connected") { rig.events.contains(.connected) }
        rig.controller.verifyRoute()
        for _ in 0..<20 { await Task.yield() }
        check(!rig.engine.isOpen, "no turn until the route is good")
        rig.audio.current = .ready
        rig.audio.routeChange?()
        check(rig.events.contains(.routeReady) && rig.engine.isOpen, "the first good route opens the session")
        rig.controller.setMicrophoneMuted(true)
        check(!rig.stt.running, "mute stops the recognizer")
        rig.stt.onResult?("what's the coolant type", false)
        rig.clock.advance(1)
        check(rig.engine.phase == .listening && rig.submitter.asked.isEmpty, "nothing heard while muted")
        rig.controller.setMicrophoneMuted(false)
        check(rig.stt.running, "unmute restarts it")
        rig.audio.current = .unavailable("This microphone route is unavailable for calls.")
        rig.audio.routeChange?()
        check(rig.events.last == .routeLost("This microphone route is unavailable for calls."), "route lost reported")
        rig.controller.end()
        rig.controller.shutdown()
        await until("shutdown") { rig.events.contains(.shutdownComplete) }
        check(rig.audio.released == 1, "released")
    }
}

extension VoiceSessionTests {
    static let torque = ["Simulated data.", "The caliper bolt is ninety eight newton meters.", "Warning: Support the car on stands."]
    static func torqueReply(id: String? = "t1", key: String = "k1") -> VoiceAnswer {
        voiced(id: id, torque, kinds: [.statement, .statement, .warning], values: [false, true, false], key: key,
               transcript: "what's the caliper bolt torque")
    }

    /// Asks one question in an open session and waits until CARVIS speaks.
    static func ask(_ rig: Rig, _ words: String, presented: Int) async {
        rig.stt.say(words)
        rig.clock.advance(0.7)
        await until("presented \(presented)") { rig.presented.count == presented && rig.engine.phase == .speaking }
    }

    // MARK: ADR-0013 §4: one segment at a time; a stop records where; the notice before the next reply (A10)

    static func protectedReadout() async {
        let rig = Rig()
        rig.submitter.answer = { _ in torqueReply() }
        await rig.live()
        await ask(rig, "what's the caliper bolt torque", presented: 1)
        check(rig.player.spoken.map(\.text) == [torque[0]], "one segment at a time")
        check(rig.recorder.deliveries.last?.turn == "t1" && rig.recorder.deliveries.last?.delivery == .reading, "reading")
        rig.player.finish()
        check(rig.player.spoken.last?.text == torque[1], "the next segment")
        rig.controller.tap()
        check(rig.recorder.deliveries.last?.delivery == .interrupted(segment: 1, of: 3, unheardWarning: true),
              "stopped in segment 2 of 3 with the warning unheard")
        rig.submitter.answer = { _ in voiced(id: "t2", ["Simulated data. Coolant: SimMotors long-life."], key: "k2") }
        await ask(rig, "what coolant does it take", presented: 2)
        check(rig.player.spoken.last == .phrase(.unheardWarning), "the reviewed notice before the next reply")
        rig.player.finish()
        check(rig.player.spoken.last?.text == "Simulated data. Coolant: SimMotors long-life.", "then the next reply")
        rig.player.finish()
        check(rig.recorder.deliveries.last?.turn == "t2" && rig.recorder.deliveries.last?.delivery == .complete, "complete")
        check(rig.player.spoken.filter { $0 == .phrase(.unheardWarning) }.count == 1, "the notice once")

        // A whole readout: complete, no notice afterwards.
        let calm = Rig()
        calm.submitter.answer = { _ in torqueReply() }
        await calm.live()
        await ask(calm, "what's the caliper bolt torque", presented: 1)
        for _ in 0..<3 { calm.player.finish() }
        check(calm.player.spoken.map(\.text) == torque && calm.recorder.deliveries.last?.delivery == .complete,
              "read to the end")
        calm.controller.end()
        check(calm.recorder.deliveries.last?.delivery == .complete, "End after the readout changes nothing")
    }

    // MARK: Duck, then decide: a ducked segment with a value is read again

    static func duckedValueReadAgain() async {
        let rig = Rig()
        rig.submitter.answer = { _ in torqueReply() }
        await rig.live()
        await ask(rig, "what's the caliper bolt torque", presented: 1)
        rig.stt.say("hmm")
        rig.clock.advance(1.5)
        check(rig.engine.phase == .speaking && rig.player.spoken.count == 1, "a duck over no value: carry on")
        rig.player.finish()
        check(rig.player.spoken.last?.text == torque[1], "the value segment")
        rig.stt.say("hmm")
        check(rig.engine.phase == .ducked, "ducked over the value")
        rig.clock.advance(1.5)
        check(rig.engine.phase == .speaking && rig.player.spoken.map(\.text).suffix(2) == [torque[1], torque[1]],
              "not genuine: the value segment again from its start")
        rig.player.finish()
        check(rig.player.spoken.last?.text == torque[2], "then on")
        rig.player.finish()
        check(rig.recorder.deliveries.last?.delivery == .complete, "complete")
    }

    // MARK: Protocol 13 §5 and case 29: "repeat" and "continue" re-evaluate under the same key

    static func repeatAndContinue() async {
        enum Next { case unchanged, refusal, otherAnswer }
        for (word, next) in [("continue", Next.unchanged), ("repeat", .unchanged), ("continue", .refusal),
                             ("repeat", .otherAnswer)] {
            let label = "\(word), \(next)"
            let rig = Rig()
            rig.submitter.answer = { text in text.contains(word) ? control(word) : torqueReply() }
            switch next {
            case .unchanged: rig.submitter.answerAgain = { key in torqueReply(key: key) }
            case .refusal:
                rig.submitter.answerAgain = { key in
                    voiced(id: nil, ["Simulated data.", "I cannot confirm my information on that right now."],
                           status: "unverified", key: key)
                }
            case .otherAnswer:
                rig.submitter.answerAgain = { key in
                    voiced(id: "t1", ["Simulated data.", "The caliper bolt is one hundred newton meters.", torque[2]],
                           kinds: [.statement, .statement, .warning], values: [false, true, false], key: key)
                }
            }
            await rig.live()
            await ask(rig, "what's the caliper bolt torque", presented: 1)
            rig.player.finish()
            check(rig.player.spoken.last?.text == torque[1], "\(label): reading the value")
            rig.stt.say(word)
            check(rig.engine.phase != .speaking, "\(label): the control word stops CARVIS")
            rig.clock.advance(3.0)
            await until("\(label): presented again") { rig.presented.count == 2 }
            check(rig.submitter.asked.count == 2 && rig.submitter.asked[1].contains(word), "\(label): the word is sent")
            check(rig.submitter.again.count == 1 && rig.submitter.again[0].transcript == "what's the caliper bolt torque"
                  && rig.submitter.again[0].key == "k1", "\(label): the stored utterance again, same key")
            let spoken = rig.player.spoken.dropFirst(2)
            switch next {
            case .unchanged where word == "continue":
                check(spoken.first?.text == torque[1] && !spoken.contains(.phrase(.unheardWarning)),
                      "\(label): resumes at the stopped segment; the warning is still ahead, no notice")
            case .unchanged:
                check(spoken.first?.text == torque[0] && !spoken.contains(.phrase(.unheardWarning)),
                      "\(label): from the start")
            case .refusal:
                check(spoken.first == .phrase(.unheardWarning), "\(label): the notice first")
                rig.player.finish()
                check(rig.player.spoken.last?.text == "Simulated data." && rig.player.spoken.last?.source == .refusal,
                      "\(label): the new refusal in full")
            case .otherAnswer:
                rig.player.finish()
                check(rig.player.spoken.contains(.phrase(.onScreen))
                      && !rig.player.spoken.contains { $0.text.contains("one hundred") },
                      "\(label): never a different answer; it is on screen")
            }
        }
    }

    // MARK: B1: a duck over the last segment, which carries a value

    static func duckedFinalValue() async {
        let texts = ["Simulated data.", "The caliper bolt is ninety eight newton meters."]
        for genuine in [false, true] {
            let label = genuine ? "genuine" : "not genuine"
            let rig = Rig()
            rig.submitter.answer = { _ in voiced(id: "t1", texts, values: [false, true]) }
            await rig.live()
            await ask(rig, "what's the caliper bolt torque", presented: 1)
            rig.player.finish()
            check(rig.player.spoken.last?.text == texts[1], "\(label): the last segment, with a value")
            rig.stt.say("hmm")
            check(rig.engine.phase == .ducked, "\(label): ducked")
            rig.player.finish()
            check(rig.engine.phase == .ducked && rig.recorder.deliveries.last?.delivery == .reading,
                  "\(label): heard only ducked, so not complete; waiting for the decision")
            if genuine {
                rig.stt.say("stop")
                check(rig.recorder.deliveries.last?.delivery == .interrupted(segment: 1, of: 2, unheardWarning: false),
                      "\(label): a stop interrupts at the value segment")
            } else {
                rig.clock.advance(1.5)
                check(rig.player.spoken.map(\.text).suffix(2) == [texts[1], texts[1]] && rig.engine.phase == .speaking,
                      "\(label): the value segment again from its start")
                rig.player.finish()
                check(rig.recorder.deliveries.last?.delivery == .complete && rig.engine.phase == .followUp,
                      "\(label): then complete")
            }
        }
    }

    // MARK: B2: a stop during the unheard-warning notice

    static func stopDuringNotice() async {
        for warned in [true, false] {
            let label = warned ? "next reply has a warning" : "next reply has none"
            let rig = Rig()
            rig.submitter.answer = { _ in torqueReply() }
            await rig.live()
            await ask(rig, "what's the caliper bolt torque", presented: 1)
            rig.player.finish()
            rig.controller.tap()
            check(rig.recorder.deliveries.last?.delivery == .interrupted(segment: 1, of: 3, unheardWarning: true),
                  "\(label): t1 stopped with its warning unheard")
            rig.submitter.answer = { _ in
                warned ? voiced(id: "t2", ["Simulated data.", "Warning: Let the coolant cool."], kinds: [.statement, .warning],
                                key: "k2")
                       : voiced(id: "t2", ["Simulated data. Coolant: SimMotors long-life."], key: "k2")
            }
            await ask(rig, "what coolant does it take", presented: 2)
            check(rig.player.spoken.last == .phrase(.unheardWarning), "\(label): the notice first")
            rig.controller.tap()
            check(rig.recorder.deliveries.last?.turn == "t2"
                  && rig.recorder.deliveries.last?.delivery == .interrupted(segment: 0, of: warned ? 2 : 1,
                                                                             unheardWarning: warned),
                  "\(label): the queued readout is recorded as not read to the end")
            rig.submitter.answer = { _ in voiced(id: "t3", ["Simulated data. Fluid: SimMotors DOT 4."], key: "k3") }
            await ask(rig, "what brake fluid", presented: 3)
            check(rig.player.spoken.last == .phrase(.unheardWarning)
                  && rig.player.spoken.filter { $0 == .phrase(.unheardWarning) }.count == 2,
                  "\(label): the notice is owed again and said before t3")
            rig.player.finish()
            check(rig.player.spoken.last?.text == "Simulated data. Fluid: SimMotors DOT 4.", "\(label): then t3")
        }
    }

    // MARK: Interrupted safety warnings (ADR-0013 §4 and the owner's rules of 2026-12-20)

    /// Reaches the warning segment (the third) of `torqueReply`.
    static func atWarning(_ rig: Rig) {
        rig.player.finish()
        rig.player.finish()
        check(rig.player.spoken.last?.text == torque[2], "reading the warning")
    }

    static func warningInterruption() async {
        for (label, stop) in [("tap", 0), ("barge-in", 1)] {
            let rig = Rig()
            rig.submitter.answer = { _ in torqueReply() }
            await rig.live()
            await ask(rig, "what's the caliper bolt torque", presented: 1)
            check(rig.engine.warnings.state("t1") == .generated, "\(label): generated")
            atWarning(rig)
            if stop == 0 { rig.controller.tap() } else { rig.stt.say("stop") }
            check(rig.engine.warnings.state("t1") == .partial, "\(label): mid-warning gives partial")
            check(rig.recorder.deliveries.last?.delivery == .interrupted(segment: 2, of: 3, unheardWarning: true),
                  "\(label): not read to the end")
            check(rig.recorder.reported("t1") == [.playback(complete: false, segment: 3, of: 3, warning: .partial)],
                  "\(label): VC-4a reports partial, stopped in segment 3 of 3")
            rig.submitter.answer = { _ in voiced(id: "t2", ["Simulated data. Coolant: SimMotors long-life."], key: "k2") }
            await ask(rig, "what coolant does it take", presented: 2)
            check(rig.player.spoken.last == .phrase(.unheardWarning), "\(label): the notice is owed before guidance")
        }
    }

    static func warningBackgroundNoise() async {
        let rig = Rig()
        rig.submitter.answer = { _ in torqueReply() }
        await rig.live()
        await ask(rig, "what's the caliper bolt torque", presented: 1)
        atWarning(rig)
        rig.stt.say("hmm")
        rig.player.finish()
        check(rig.engine.phase == .ducked && rig.engine.warnings.state("t1") == .generated,
              "the warning was heard only ducked: not played yet")
        rig.clock.advance(1.5)
        check(rig.player.spoken.map(\.text).suffix(2) == [torque[2], torque[2]], "the ducked warning is read again")
        rig.player.finish()
        check(rig.engine.warnings.state("t1") == .played && rig.recorder.deliveries.last?.delivery == .complete,
              "then played in full, and not acknowledged")
        check(rig.recorder.reported("t1") == [.playback(complete: true, segment: 3, of: 3, warning: .played)],
              "VC-4a: reported played once, never acknowledged")

        // The reread is stopped too: partial, and reported as such (the server keeps it unresolved).
        let noisy = Rig()
        noisy.submitter.answer = { _ in torqueReply() }
        await noisy.live()
        await ask(noisy, "what's the caliper bolt torque", presented: 1)
        atWarning(noisy)
        noisy.stt.say("hmm")
        noisy.player.finish()
        noisy.clock.advance(1.5)
        check(noisy.player.spoken.map(\.text).suffix(2) == [torque[2], torque[2]], "noise: the warning is read again")
        noisy.controller.tap()
        check(noisy.engine.warnings.state("t1") == .partial
              && noisy.recorder.reported("t1") == [.playback(complete: false, segment: 3, of: 3, warning: .partial)],
              "noise, then the reread stopped: partial, reported")
    }

    static func warningSessionTermination() async {
        for (label, during) in [("End during the warning", true), ("End after an interrupted warning", false)] {
            let rig = Rig()
            rig.submitter.answer = { _ in torqueReply() }
            await rig.live()
            await ask(rig, "what's the caliper bolt torque", presented: 1)
            atWarning(rig)
            if !during { rig.controller.tap() }
            let spoken = rig.player.spoken.count
            rig.controller.end()
            rig.controller.shutdown()
            await until("\(label): shutdown") { rig.events.contains(.shutdownComplete) }
            for _ in 0..<20 { await Task.yield() }
            check(rig.player.spoken.count == spoken && !rig.player.spoken.contains(.phrase(.unheardWarning)),
                  "\(label): no speech after End")
            check(rig.engine.warnings.state("t1") == .partial, "\(label): the warning stays unresolved")
            check(rig.presented.last?.reply?.turn?.id == "t1"
                  && rig.recorder.deliveries.last?.delivery == .interrupted(segment: 2, of: 3, unheardWarning: true),
                  "\(label): the card's turn and its delivery stay intact")
            check(rig.recorder.reported("t1") == [.playback(complete: false, segment: 3, of: 3, warning: .partial)],
                  "\(label): the server is told partial; End itself reports nothing more")
        }
    }

    static func warningResumption() async {
        for (label, vehicle) in [("same vehicle", "v1"), ("different vehicle", "v2")] {
            let rig = Rig()
            var context = WarningContext(vehicle: "v1")
            rig.engine.warningContext = { context }
            rig.submitter.answer = { _ in torqueReply() }
            await rig.live()
            await ask(rig, "what's the caliper bolt torque", presented: 1)
            atWarning(rig)
            rig.controller.tap()
            rig.engine.close(.ended)
            check(!rig.player.spoken.contains(.phrase(.unheardWarning)), "\(label): nothing said at End")
            // A later session in the app.
            context = WarningContext(vehicle: vehicle)
            rig.engine.open()
            rig.submitter.answer = { _ in voiced(id: "t2", ["Simulated data. Coolant: SimMotors long-life."], key: "k2") }
            rig.stt.say("what coolant does it take")
            rig.clock.advance(0.7)
            await until("\(label): presented") { rig.presented.count == 2 && rig.engine.phase == .speaking }
            if vehicle == "v1" {
                check(rig.player.spoken.last == .phrase(.unheardWarning), "\(label): the notice before guidance")
                rig.player.finish()
                check(rig.player.spoken.last?.text == "Simulated data. Coolant: SimMotors long-life.",
                      "\(label): then the guidance")
            } else {
                check(rig.player.spoken.last?.text == "Simulated data. Coolant: SimMotors long-life.",
                      "\(label): no notice for another vehicle")
            }
            check(rig.engine.warnings.state("t1") == .partial, "\(label): still unresolved until acknowledged")
            rig.engine.acknowledgeWarning("t1")
            check(rig.engine.warnings.state("t1") == .acknowledged, "\(label): acknowledged by the explicit action")
        }

        // A fully played warning is not acknowledged until the explicit action.
        let rig = Rig()
        var changes = 0
        rig.engine.onWarnings = { _ in changes += 1 }
        rig.submitter.answer = { _ in torqueReply() }
        await rig.live()
        await ask(rig, "what's the caliper bolt torque", presented: 1)
        for _ in 0..<3 { rig.player.finish() }
        check(rig.engine.warnings.state("t1") == .played, "fully played")
        check(rig.engine.warnings.state("t1") != .acknowledged, "fully played is not acknowledged")
        rig.engine.acknowledgeWarning("t1")
        check(rig.engine.warnings.state("t1") == .acknowledged && changes > 0, "acknowledged only by the action")
        rig.engine.resetWarnings()
        check(rig.engine.warnings.state("t1") == nil, "sign-out clears the states")
    }

    /// VC-4a: what the app reports, and the server's unresolved warnings restored after a restart.
    static func warningReportsAndRestore() async {
        // Playback to the end: played, then only the tap reports acknowledge (once).
        let rig = Rig()
        rig.submitter.answer = { _ in torqueReply() }
        await rig.live()
        await ask(rig, "what's the caliper bolt torque", presented: 1)
        for _ in 0..<3 { rig.player.finish() }
        check(rig.recorder.reported("t1") == [.playback(complete: true, segment: 3, of: 3, warning: .played)],
              "played to the end: played, not acknowledged")
        rig.engine.acknowledgeWarning("t1")
        check(rig.engine.warnings.state("t1") == .acknowledged && !rig.recorder.reported("t1").contains(.acknowledge),
              "the tap, once the server saved it: acknowledged; the coordinator sent it, playback reports never do")

        // A warning shown on screen, its readout not yet at the warning: the tap acknowledges it from generated.
        let shown = Rig()
        shown.submitter.answer = { _ in torqueReply() }
        await shown.live()
        await ask(shown, "what's the caliper bolt torque", presented: 1)
        check(shown.engine.warnings.state("t1") == .generated, "shown, not yet read")
        shown.engine.acknowledgeWarning("t1")
        check(shown.engine.warnings.state("t1") == .acknowledged, "acknowledged from generated by the tap")
        for _ in 0..<3 { shown.player.finish() }
        check(shown.engine.warnings.state("t1") == .acknowledged
              && !shown.recorder.reports.contains { $0.report == .acknowledge
                || $0.report == .playback(complete: true, segment: 3, of: 3, warning: .acknowledged) },
              "playback after it never changes or reports acknowledged")

        // The notice heard in full is reported; a reply without a warning reports its playback with no warning.
        let noticed = Rig()
        noticed.engine.warningContext = { WarningContext(vehicle: "v1") }
        noticed.submitter.answer = { _ in torqueReply() }
        await noticed.live()
        await ask(noticed, "what's the caliper bolt torque", presented: 1)
        atWarning(noticed)
        noticed.controller.tap()
        noticed.submitter.answer = { _ in voiced(id: "t2", ["Simulated data. Coolant: SimMotors long-life."], key: "k2") }
        await ask(noticed, "what coolant does it take", presented: 2)
        noticed.player.finish()  // the notice, heard in full
        noticed.player.finish()  // the guidance
        check(noticed.recorder.reported("t1").last == .notice, "the notice heard in full is reported")
        check(noticed.recorder.reported("t2") == [.playback(complete: true, segment: 1, of: 1, warning: nil)],
              "a reply without a warning: its playback only")

        // After a restart: the server's unresolved warning, restored. The notice comes before guidance about the same
        // vehicle, not another; a warning whose notice was already heard is not noticed again.
        for (label, vehicle, alreadyNoticed) in [("same vehicle", "v1", false), ("different vehicle", "v2", false),
                                                 ("notice already heard", "v1", true)] {
            let fresh = Rig()
            fresh.engine.warningContext = { WarningContext(vehicle: vehicle) }
            fresh.engine.restoreWarnings([RestoredWarning(turnID: "t0", context: WarningContext(vehicle: "v1"),
                                                          noticed: alreadyNoticed)])
            check(fresh.engine.warnings.state("t0") == .partial, "\(label): restored as partial")
            fresh.submitter.answer = { _ in voiced(id: "t2", ["Simulated data. Coolant: SimMotors long-life."], key: "k2") }
            await fresh.live()
            await ask(fresh, "what coolant does it take", presented: 1)
            let noticeFirst = fresh.player.spoken.last == .phrase(.unheardWarning)
            check(noticeFirst == (vehicle == "v1" && !alreadyNoticed), "\(label): the notice only where it is owed")
            if noticeFirst {
                fresh.player.finish()
                check(fresh.recorder.reported("t0") == [.notice], "\(label): the notice reported once heard")
            }
            fresh.engine.acknowledgeWarning("t0")
            check(fresh.engine.warnings.state("t0") == .acknowledged, "\(label): a restored warning is acknowledged by the tap")
        }

        // A lost report: the app killed mid-readout (or the report 429 or 5xx). The server returns the warning as
        // generated on an ended session; after the restart the notice comes before guidance on that vehicle, also
        // after switching A → B → A (a new snapshot of A), and never on B.
        for (label, vehicles) in [("same vehicle", ["A"]), ("other vehicle", ["B"]), ("A, B, then A again", ["B", "A"])] {
            let fresh = Rig()
            var current = vehicles[0]
            fresh.engine.warningContext = { WarningContext(vehicle: current) }
            fresh.engine.restoreWarnings([RestoredWarning(turnID: "t0", context: WarningContext(vehicle: "A"),
                                                          noticed: false, unconfirmed: true)])
            fresh.submitter.answer = { _ in voiced(id: "t2", ["Simulated data. Coolant: SimMotors long-life."], key: "k2") }
            await fresh.live()
            await ask(fresh, "what coolant does it take", presented: 1)
            check((fresh.player.spoken.last == .phrase(.unheardWarning)) == (vehicles.last == "A" && vehicles.count == 1),
                  "\(label): first reply")
            if vehicles.count > 1 {
                fresh.player.finish()
                current = vehicles[1]
                fresh.submitter.answer = { _ in voiced(id: "t3", ["Simulated data. Oil: SimMotors 5W-30."], key: "k3") }
                await ask(fresh, "and the oil", presented: 2)
                check(fresh.player.spoken.last == .phrase(.unheardWarning), "\(label): the notice back on A")
            }
            check(fresh.engine.warnings.state("t0") == .generated && fresh.engine.warnings.unconfirmed("t0"),
                  "\(label): unresolved, not confirmed as read")
        }

        // A state this app holds that is further on wins over a late restore.
        var ledger = WarningLedger()
        _ = ledger.acknowledge("t9", known: .played)
        ledger.restore([RestoredWarning(turnID: "t9", context: WarningContext(vehicle: "v1"), noticed: false)])
        check(ledger.state("t9") == .acknowledged, "a restore never moves a warning back")
    }

    /// VC-4a wire format: the report bodies, and session start's unresolved warnings.
    static func serverContract() {
        // Values compared as their JSON text: Linux bridges numbers to NSNumber, which is not equal to Int there.
        func json(_ report: DeliveryReport) -> [String: AnyHashable] {
            let data = try! JSONEncoder().encode(DeliveryBody(report))
            let object = try! JSONSerialization.jsonObject(with: data) as! [String: Any]
            return object.mapValues { value -> AnyHashable in
                if let text = value as? String { return text }
                if let number = Int("\(value)") { return number }
                return "\(value)"
            }
        }
        check(json(.playback(complete: false, segment: 2, of: 3, warning: .partial))
              == ["kind": "playback", "delivery": "interrupted", "segment": 2, "segments": 3, "warning": "partial"],
              "an interrupted playback")
        check(json(.playback(complete: true, segment: 3, of: 3, warning: nil))
              == ["kind": "playback", "delivery": "complete", "segment": 3, "segments": 3], "no warning: left out")
        check(json(.playback(complete: true, segment: 3, of: 3, warning: .acknowledged))
              == ["kind": "playback", "delivery": "complete", "segment": 3, "segments": 3],
              "playback can never carry acknowledged")
        check(json(.notice) == ["kind": "notice"] && json(.acknowledge) == ["kind": "acknowledge", "via": "tap"],
              "the notice, and the tap")
        check(VoiceSessionPath.delivery(turnID: "t1") == "/v1/turns/t1/delivery", "the route")

        let start = #"{"session_id": "s1", "generation": 2, "policy": {"follow_up_window_s": 10, "idle_timeout_s": 300}, "speech_key": {"algorithm": "Ed25519", "key_id": "k", "public_key": "p"}, "unresolved_warnings": [{"turn_id": "t0", "state": "partial", "vehicle_id": "A", "vehicle_snapshot_id": "v1", "segment": 3, "noticed": false}, {"turn_id": "t9", "state": "generated", "vehicle_id": "A", "vehicle_snapshot_id": "v2", "segment": null, "noticed": true}]}"#
        let decoded = try? JSONDecoder().decode(V1.VoiceSessionStart.self, from: Data(start.utf8))
        check(decoded?.restored == [RestoredWarning(turnID: "t0", context: WarningContext(vehicle: "A"), noticed: false),
                                    RestoredWarning(turnID: "t9", context: WarningContext(vehicle: "A"), noticed: true,
                                                    unconfirmed: true)],
              "session start's unresolved warnings, for the turn's vehicle (not its snapshot)")
        let older = #"{"session_id": "s1", "generation": 2, "speech_key": {"algorithm": "Ed25519", "key_id": "k", "public_key": "p"}}"#
        check((try? JSONDecoder().decode(V1.VoiceSessionStart.self, from: Data(older.utf8)))?.restored == [],
              "an older server: nothing to restore")
        let turn = #"{"id": "t1", "conversation_id": "c1", "created_at": "2026-12-20T10:00:00Z", "outcome": "answered", "text_available": true, "evidence": [], "simulated": true, "resolved_question": null, "delivery": {"playback": "interrupted", "segment": 2, "segments": 3, "warning": "partial", "noticed": false}}"#
        let t = try? JSONDecoder().decode(V1.Turn.self, from: Data(turn.utf8))
        check(t?.delivery?.playback == "interrupted" && t?.delivery?.warning.flatMap(WarningState.init(rawValue:)) == .partial,
              "a turn's recorded delivery (History reads it)")
    }
}
