import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The vendor-free voice session end to end with fakes (ADR-0013, VC-1): `VoiceSessionController` driving a
/// `VoiceTurnEngine` over a fake recognizer, player, clock, audio claim and question transaction. Checks that capture
/// is released on End, sign-out and an interruption; that late replies are discarded (A13) after End, sign-out, a
/// vehicle switch, an interruption or for a stale generation; that only the shown turn's recorded text or a bundled
/// phrase is spoken; the follow-up window, idle, wake-only and barge-in; and per-turn timings. No audio, no network.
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
    var answer: (String) -> VoiceAnswer = { _ in .reply(reply(id: "t1", text: "Simulated data. Coolant: SimMotors long-life.")) }
    func askByVoice(_ text: String) async -> VoiceAnswer {
        asked.append(text)
        if hold { return await withCheckedContinuation { held.append($0) } }
        return answer(text)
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
            controller = VoiceSessionController(audio: audio, engine: engine)
            let recorder = recorder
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
        rig.submitter.release(.reply(reply(id: "old", text: "Simulated data. Old.")))
        for _ in 0..<50 { await Task.yield() }
        check(rig.presented.isEmpty && rig.engine.phase == .thinking, "the stale generation's reply is ignored")
        rig.submitter.release(.reply(reply(id: "new", text: "Simulated data. New.")))
        await until("new presented") { rig.presented.count == 1 }
        check(rig.presented[0].reply?.turn?.id == "new" && rig.player.spoken.last?.text == "Simulated data. New.",
              "only the current turn is shown and spoken")
    }

    // MARK: N10: what VC-1 speaks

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
        rig.submitter.answer = { _ in .reply(reply(id: "t1", text: "Simulated data. Shown.", recorded: "Simulated data. Stored.")) }
        await rig.live()
        rig.stt.say("what's the coolant type")
        rig.clock.advance(0.7)
        await until("presented") { rig.presented.count == 1 }
        check(rig.player.spoken.last == .phrase(.onScreen), "text differing from the record is not spoken")

        // A refusal recorded as a turn is spoken verbatim; a problem gets the fixed phrase and is shown.
        rig = Rig()
        rig.submitter.answer = { _ in .reply(reply(id: "t2", text: "Simulated data. The records disagree.", status: "conflict")) }
        await rig.live()
        rig.stt.say("what's the coolant type")
        rig.clock.advance(0.7)
        await until("refusal") { rig.presented.count == 1 }
        check(rig.player.spoken.last?.text == "Simulated data. The records disagree.", "refusal text verbatim")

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
