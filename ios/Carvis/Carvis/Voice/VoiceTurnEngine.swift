import Foundation

/// Runs the turns of one voice session (ADR-0013 §4, roadmap 15 VC-1): feeds `VoiceTurnMachine` and
/// `EndOfTurnDetector` what the recognizer, the player and the clock report, and carries out their effects.
///
/// It has no audio, network or SwiftUI dependency of its own: the recognizer (`STTStream`), the development voice
/// (`SpeechPlayer`), the earcons, the clock and the question transaction (`VoiceQuestionSubmitter`) are injected, so
/// it is tested with fakes on macOS (ios/Tests/VoiceSessionTests.swift).
///
/// Privacy: recognized text lives only in memory for the turn that is being collected and the question in flight.
/// In the wake-only mode every result is matched against the wake phrase and dropped. Timings are logged per turn
/// (`TurnTiming.logLine`) without text. Nothing here sends audio anywhere; the only network use is the typed-question
/// transaction, which receives the finished turn's text.

/// On-device speech recognition as the engine sees it. `start()` begins a fresh recognition (dropping any current
/// one); results are cumulative within one recognition, and a final result closes it.
@MainActor
protocol STTStream: AnyObject {
    var onResult: ((_ text: String, _ isFinal: Bool) -> Void)? { get set }
    var onFailure: ((String) -> Void)? { get set }
    func start()
    func stop()
}

/// The development voice. It speaks only `ApprovedSpeech`; `completion` runs once, when the line finished or was
/// cancelled.
@MainActor
protocol SpeechPlayer: AnyObject {
    func speak(_ speech: ApprovedSpeech, completion: @escaping @MainActor () -> Void)
    func cancel()
    func duck(_ on: Bool)
}

@MainActor
protocol EarconPlayer: AnyObject {
    func play(_ earcon: Earcon)
    func thinking(_ on: Bool)
}

@MainActor
protocol VoiceTimerHandle: AnyObject {
    func cancel()
}

/// Device time in seconds (monotonic) and one-shot timers.
@MainActor
protocol VoiceScheduler: AnyObject {
    var now: Double { get }
    func after(_ seconds: Double, _ action: @escaping @MainActor () -> Void) -> any VoiceTimerHandle
}

/// What the typed-question transaction returned for a spoken turn.
nonisolated enum VoiceAnswer: Equatable, Sendable {
    case reply(V1.QuestionReply)
    case problem(QuestionProblem)
}

/// The existing typed-question transaction (`POST /v1/conversations/{id}/questions`), used for every spoken turn.
@MainActor
protocol VoiceQuestionSubmitter: AnyObject {
    func askByVoice(_ text: String) async -> VoiceAnswer
}

/// One finished turn as the screen shows it: the question as submitted and what the server returned.
nonisolated struct VoiceExchange: Equatable, Sendable, Identifiable {
    let ticket: TurnTicket
    let question: String
    let answer: VoiceAnswer
    var id: TurnTicket { ticket }

    var reply: V1.QuestionReply? {
        if case .reply(let reply) = answer { reply } else { nil }
    }
}

@MainActor
final class VoiceTurnEngine {
    var onPhase: ((VoiceTurnPhase) -> Void)?
    /// A reply (or its problem) became the current turn. Called before anything of it is spoken.
    var onPresent: ((VoiceExchange) -> Void)?
    var onClosed: ((VoiceSessionCloseReason) -> Void)?
    /// The turn the screen shows now; speech is approved only for that turn. Nil means the last presented one.
    var shownTurnID: (() -> String?)?
    /// Whether the session's confirmed vehicle snapshot is still the confirmed one. Checked when a reply arrives,
    /// before anything of it is shown, recorded or spoken; false drops the reply and closes the session
    /// (`.vehicleSwitched`). Nil means always current.
    var isVehicleCurrent: (() -> Bool)?

    private(set) var machine: VoiceTurnMachine
    private(set) var presented: VoiceExchange?
    private(set) var mode: VoiceListenMode?
    private(set) var isMuted = false
    /// Every per-turn timing of this engine, in memory (no text). The log has the same lines.
    private(set) var timings: [TurnTiming] = []

    var phase: VoiceTurnPhase { machine.phase }
    var isOpen: Bool { machine.isOpen }

    private let stt: any STTStream
    private let player: any SpeechPlayer
    private let earcons: any EarconPlayer
    private let scheduler: any VoiceScheduler
    private let submitter: any VoiceQuestionSubmitter
    private var detector: EndOfTurnDetector?
    private var endOfTurnTimer: (any VoiceTimerHandle)?
    private var timers: [VoiceTimer: any VoiceTimerHandle] = [:]
    /// Words that opened the next turn (after the wake phrase, or a confirmed barge-in).
    private var seed = ""
    private var finishedText = ""
    private var questions: [TurnTicket: String] = [:]
    private var answers: [TurnTicket: VoiceAnswer] = [:]
    private var submissions: [TurnTicket: Task<Void, Never>] = [:]
    private var queue: [VoiceTurnEvent] = []
    private var draining = false

    init(config: VoiceSessionConfig = .initial, stt: any STTStream, player: any SpeechPlayer,
         earcons: any EarconPlayer, scheduler: any VoiceScheduler, submitter: any VoiceQuestionSubmitter) {
        precondition(config.endOfTurn.isValid, "invalid end-of-turn configuration")
        machine = VoiceTurnMachine(config: config)
        self.stt = stt
        self.player = player
        self.earcons = earcons
        self.scheduler = scheduler
        self.submitter = submitter
        stt.onResult = { [weak self] text, isFinal in self?.heard(text, isFinal: isFinal) }
        stt.onFailure = { [weak self] reason in self?.close(.failed(reason)) }
    }

    // MARK: Controls

    func open() {
        presented = nil
        send(.open)
    }

    func close(_ reason: VoiceSessionCloseReason) { send(.close(reason)) }

    /// Tap: while a turn is collecting words it ends the turn at once (explicit end); otherwise it opens a turn or
    /// stops CARVIS speaking.
    func tap() {
        switch machine.phase {
        case .listening, .heard, .stopped:
            endTurnNow()
        case .followUp:
            // Already listening without the wake phrase; a tap ends the turn only once words have arrived.
            if detector?.hasSpeech == true { endTurnNow() }
        default:
            send(.tap)
        }
    }

    /// The technician ended the turn explicitly (the headset button, or a tap while speaking).
    func endTurnNow() {
        guard var detector else { return }
        let decision = detector.explicitEnd(at: scheduler.now)
        self.detector = detector
        apply(decision)
    }

    /// The technician's mute: no audio reaches the recognizer while it is on.
    func setMuted(_ muted: Bool) {
        guard muted != isMuted else { return }
        isMuted = muted
        if muted {
            stt.stop()
        } else if mode != nil {
            stt.start()
        }
    }

    // MARK: Events

    private func send(_ event: VoiceTurnEvent) {
        queue.append(event)
        guard !draining else { return }
        draining = true
        defer { draining = false }
        while !queue.isEmpty {
            let next = queue.removeFirst()
            let before = machine.phase
            let effects = machine.handle(next)
            effects.forEach(run)
            if machine.phase != before { onPhase?(machine.phase) }
        }
    }

    private func run(_ effect: VoiceTurnEffect) {
        switch effect {
        case .listen(let next):
            listen(next)
        case .stopListening:
            mode = nil
            detector = nil
            endOfTurnTimer?.cancel()
            endOfTurnTimer = nil
            stt.stop()
        case .submit(let ticket):
            submit(ticket)
        case .present(let ticket):
            guard let question = questions.removeValue(forKey: ticket),
                  let answer = answers.removeValue(forKey: ticket) else { return }
            let exchange = VoiceExchange(ticket: ticket, question: question, answer: answer)
            presented = exchange
            onPresent?(exchange)
        case .speak(let utterance, let id):
            guard let speech = approved(utterance) else {
                send(.speechFinished(id))
                return
            }
            player.speak(speech) { [weak self] in self?.send(.speechFinished(id)) }
        case .cancelSpeech:
            player.cancel()
        case .duck(let on):
            player.duck(on)
        case .earcon(let earcon):
            earcons.play(earcon)
        case .thinking(let on):
            earcons.thinking(on)
        case .startTimer(let timer, let seconds):
            timers[timer]?.cancel()
            timers[timer] = scheduler.after(seconds) { [weak self] in self?.timerFired(timer) }
        case .cancelTimer(let timer):
            timers.removeValue(forKey: timer)?.cancel()
        case .closed(let reason):
            mode = nil
            detector = nil
            seed = ""
            finishedText = ""
            endOfTurnTimer?.cancel()
            endOfTurnTimer = nil
            timers.values.forEach { $0.cancel() }
            timers = [:]
            submissions.values.forEach { $0.cancel() }
            submissions = [:]
            questions = [:]
            answers = [:]
            stt.stop()
            earcons.play(.end)
            onClosed?(reason)
        }
    }

    // MARK: Listening

    private func listen(_ next: VoiceListenMode) {
        mode = next
        endOfTurnTimer?.cancel()
        endOfTurnTimer = nil
        detector = nil
        if !isMuted { stt.start() }   // a fresh recognition: nothing of the previous mode carries over
        switch next {
        case .turn, .followUp:
            let opening = seed
            seed = ""
            detector = EndOfTurnDetector(config: machine.config.endOfTurn, startedAt: scheduler.now, seed: opening)
            if !opening.isEmpty { send(.speechDetected) }
            scheduleEndOfTurn()
        case .wakeOnly, .bargeIn:
            break
        }
    }

    private func heard(_ text: String, isFinal: Bool) {
        guard machine.isOpen, !isMuted, let mode else { return }
        switch mode {
        case .wakeOnly:
            // Matched and dropped: only the words after the wake phrase are kept, as the next turn's start.
            guard machine.phase == .idle, let after = WakePhraseMatcher.question(after: text) else { return }
            seed = after
            send(.wake)
        case .bargeIn:
            let words = TurnText.words(text)
            guard !words.isEmpty, machine.phase == .speaking || machine.phase == .ducked else { return }
            if machine.phase == .speaking { send(.bargeIn) }
            let control = words.contains { Self.controlWords.contains($0) }
            guard control || words.count >= 2 else { return }
            seed = control && words.count <= 2 ? "" : text
            send(.bargeInConfirmed)
        case .turn, .followUp:
            guard var detector else { return }
            let hadSpeech = detector.hasSpeech
            let decision = detector.heard(text, isFinal: isFinal, at: scheduler.now)
            self.detector = detector
            if !hadSpeech, detector.hasSpeech { send(.speechDetected) }
            apply(decision)
        }
    }

    /// Words that stop CARVIS at once while it speaks (ADR-0013 §4).
    static let controlWords: Set<String> = ["stop", "wait", "cancel", "carvis", "quiet", "repeat", "continue"]

    private func apply(_ decision: EndOfTurnDecision) {
        switch decision {
        case .waiting:
            scheduleEndOfTurn()
        case .ended(let text, let timing):
            detector = nil
            endOfTurnTimer?.cancel()
            endOfTurnTimer = nil
            timings.append(timing)
            print(timing.logLine(session: machine.session, turn: machine.turn + (text.isEmpty ? 0 : 1)))
            finishedText = text
            send(.turnEnded(hasText: !text.isEmpty))
        }
    }

    private func scheduleEndOfTurn() {
        guard let detector, let mode else { return }
        // In the follow-up window the window itself ends a silent turn; the detector takes over once words arrive.
        if mode == .followUp, !detector.hasSpeech { return }
        endOfTurnTimer?.cancel()
        let delay = max(0, detector.deadline - scheduler.now)
        endOfTurnTimer = scheduler.after(delay) { [weak self] in self?.endOfTurnDue() }
    }

    private func endOfTurnDue() {
        guard var detector else { return }
        let decision = detector.tick(at: scheduler.now)
        self.detector = detector
        apply(decision)
    }

    private func timerFired(_ timer: VoiceTimer) {
        timers[timer] = nil
        send(.timerFired(timer))
    }

    // MARK: The question transaction

    private func submit(_ ticket: TurnTicket) {
        let text = finishedText
        finishedText = ""
        questions[ticket] = text
        submissions[ticket] = Task { [weak self, submitter] in
            let answer = await submitter.askByVoice(text)
            self?.received(answer, for: ticket)
        }
    }

    /// A13: whatever arrives for a ticket that is no longer pending in this open session is dropped here, unseen.
    private func received(_ answer: VoiceAnswer, for ticket: TurnTicket) {
        submissions[ticket] = nil
        guard machine.isOpen, machine.pending == ticket, questions[ticket] != nil else {
            questions[ticket] = nil
            return
        }
        // The vehicle changed while the question was in flight: the reply is for the old vehicle.
        guard isVehicleCurrent?() ?? true else {
            questions[ticket] = nil
            close(.vehicleSwitched)
            return
        }
        answers[ticket] = answer
        switch answer {
        case .reply: send(.replied(ticket))
        case .problem: send(.failed(ticket))
        }
        questions[ticket] = nil
        answers[ticket] = nil
    }

    // MARK: What may be spoken

    /// The only way to `ApprovedSpeech` in the loop: the presented turn's reply, or a bundled phrase.
    private func approved(_ utterance: VoiceUtterance) -> ApprovedSpeech? {
        switch utterance {
        case .phrase(let phrase):
            return .phrase(phrase)
        case .reply(let ticket):
            guard let presented, presented.ticket == ticket, let reply = presented.reply else { return nil }
            let shown = shownTurnID.map { $0() } ?? reply.turn?.id
            return .reply(text: reply.text, turnID: reply.turn?.id, turnText: reply.turn?.answerText, shownTurnID: shown)
        }
    }
}

/// The real clock: device uptime and `Task.sleep` timers.
@MainActor
final class TaskVoiceScheduler: VoiceScheduler {
    var now: Double { ProcessInfo.processInfo.systemUptime }

    func after(_ seconds: Double, _ action: @escaping @MainActor () -> Void) -> any VoiceTimerHandle {
        TaskTimer(Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(Int(max(0, seconds) * 1000)))
            guard !Task.isCancelled else { return }
            action()
        })
    }

    private final class TaskTimer: VoiceTimerHandle {
        private let task: Task<Void, Never>
        init(_ task: Task<Void, Never>) { self.task = task }
        func cancel() { task.cancel() }
    }
}
