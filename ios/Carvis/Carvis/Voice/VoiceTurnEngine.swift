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
/// (`TurnTiming.logLine`) without text. Nothing here sends audio anywhere; the only network use is the submitter's (the
/// voice session's utterance route, or the typed-question transaction), which receives the finished turn's text.
///
/// Protected speech (VC-3): a reply is spoken only from a verified speech ticket (`ApprovedSpeech`), one compiler
/// segment at a time, so a readout is tracked by segment (`Readout`): duck then decide, a ducked value or warning read
/// again from its segment's start, "repeat" and "continue" only on the server's unchanged evaluation (`Replay`), and each
/// turn's warning state with the unheard-warning notice before the next technical reply in the same vehicle or job
/// (`WarningLedger`). End is silent: the ledger outlives the session, so an unresolved warning is surfaced next time.
/// Each state is reported for the server's turn record (`onReport`, VC-4a), which restores it after a restart.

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

/// What a spoken turn got back.
nonisolated enum VoiceAnswer: Equatable, Sendable {
    /// The typed-question transaction's reply (voice sessions are off on the server): shown, never spoken.
    case reply(V1.QuestionReply)
    /// The voice session's utterance reply, with its speech and the app's own trust context (VC-3).
    case spoken(VoiceReply)
    case problem(QuestionProblem)
}

/// An utterance reply (`POST /v1/voice-sessions/{id}/utterances`) as the loop uses it.
nonisolated struct VoiceReply: Equatable, Sendable {
    nonisolated enum Kind: Equatable, Sendable {
        /// The Brain's turn: an answer or a refusal; `reply` holds it for the card.
        case answer
        case clarification
        case phrase
        /// A control word the server heard: `stop`, `wait`, `repeat`, `continue` or `end`.
        case control(String?)
    }

    let kind: Kind
    /// For `.answer`: the status, text and recorded turn, as a typed reply has them (the card).
    let reply: V1.QuestionReply?
    /// What is shown, verbatim.
    let text: String
    let speech: VoiceSpeech
    let trust: SpeechTrust
    /// The transcript as it was sent, so "repeat" and "continue" send it again with the same key.
    let transcript: String
}

/// The question transaction of a spoken turn: the voice session's utterance route, or the typed-question route.
@MainActor
protocol VoiceQuestionSubmitter: AnyObject {
    func askByVoice(_ text: String) async -> VoiceAnswer
    /// The same utterance again with its own key ("repeat", "continue"): the server evaluates it again (protocol 13 §5).
    func askAgain(_ transcript: String, key: String) async -> VoiceAnswer
}

/// One finished turn as the screen shows it: the question as submitted and what the server returned.
nonisolated struct VoiceExchange: Equatable, Sendable, Identifiable {
    let ticket: TurnTicket
    let question: String
    let answer: VoiceAnswer
    var id: TurnTicket { ticket }

    var reply: V1.QuestionReply? {
        switch answer {
        case .reply(let reply): reply
        case .spoken(let spoken): spoken.reply
        case .problem: nil
        }
    }

    /// The utterance reply, when the voice session answered.
    var spoken: VoiceReply? {
        if case .spoken(let spoken) = answer { spoken } else { nil }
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
    /// Verifies speech tickets before anything protected is spoken (VC-3). Nil: no reply is spoken, only shown.
    var speechVerifier: SpeechTicketVerifier?
    /// The delivery of a protected readout changed: complete, or interrupted with or without an unheard warning. The
    /// turn ID is the readout's (nil for a turn-less refusal).
    var onDelivery: ((_ turnID: String?, _ delivery: Readout.Delivery) -> Void)?
    /// The vehicle and job the session's replies belong to (the pinned snapshot). Nil: unknown, which matches any.
    var warningContext: (() -> WarningContext)?
    /// The warning states changed (a readout, a stop, the notice, an acknowledgement).
    var onWarnings: ((WarningLedger) -> Void)?
    /// A report for the server's record of a spoken turn (VC-4a): its playback, the notice, an acknowledgement.
    var onReport: ((_ turnID: String, _ report: DeliveryReport) -> Void)?
    /// Each turn's warning state; it outlives a session (End leaves a warning unresolved) until `resetWarnings`.
    private(set) var warnings = WarningLedger()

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

    // Protected readout (VC-3).
    private struct Playback {
        let id: Int
        var parts: [ApprovedSpeech]
        var part: Int
        var segment: Int
        /// The turns whose unheard warning the leading notice surfaces.
        var surfacing: [String] = []
    }

    /// The last protected readout, for "repeat" and "continue".
    private struct LastReadout {
        let question: String
        let transcript: String
        let key: String
        let verified: VerifiedReadout
        var readout: Readout?
    }

    private var playback: Playback?
    private var token = 0
    /// The readout being spoken (or last spoken) and its turn.
    private(set) var readout: Readout?
    private var readoutTurn: String?
    private var last: LastReadout?
    private var replays: [TurnTicket: Replay] = [:]
    private var readoutContext = WarningContext()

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
            // A10: before technical guidance in the same vehicle or job, the reviewed notice for any unresolved
            // warning first, unless this reads that warning itself.
            let reads: String?? = speech.readsTurn
            let owed = isGuidance(utterance)
                ? warnings.owed(in: warningContext?() ?? WarningContext(), reading: reads ?? nil,
                                from: reads == nil ? nil : speech.start)
                : []
            play(owed.isEmpty ? [speech] : [.phrase(.unheardWarning), speech], id: id, surfacing: owed)
        case .cancelSpeech:
            stopPlayback()
        case .duck(let on):
            player.duck(on)
            if on { readout?.duck() }
        case .onsetDismissed:
            // Not a genuine interruption: a ducked segment with a value is read again from its start.
            guard var current = readout, current.isReading else { return }
            let restart = current.undock()
            readout = current
            guard let restart, var p = playback, p.parts[p.part].readsTurn != nil else { return }
            token += 1
            player.cancel()
            p.segment = restart
            playback = p
            speakSegment()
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
            replays = [:]
            last = nil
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
            // "repeat" and "continue" are kept as the next turn's words: the server hears them and the readout is
            // sent again (VC-3). Other control words only stop.
            let again = words.contains { Self.replayWords.contains($0) }
            seed = control && words.count <= 2 && !again ? "" : text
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
    static let replayWords: Set<String> = ["repeat", "continue"]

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
        // "Repeat" or "continue" heard by the server: the last readout's utterance is sent again with its own key,
        // under this same ticket, and only its reply is presented (protocol 13 §5).
        if case .spoken(let spoken) = answer, case .control(let control?) = spoken.kind, replays[ticket] == nil,
           let last, let mode: Replay = control == "repeat" ? .repeatAll : control == "continue" ? .resume : nil {
            replays[ticket] = mode
            questions[ticket] = last.question
            submissions[ticket] = Task { [weak self, submitter] in
                let again = await submitter.askAgain(last.transcript, key: last.key)
                self?.received(again, for: ticket)
            }
            return
        }
        answers[ticket] = answer
        switch answer {
        case .reply, .spoken: send(.replied(ticket))
        case .problem: send(.failed(ticket))
        }
        questions[ticket] = nil
        answers[ticket] = nil
    }

    // MARK: What may be spoken

    /// The only way to `ApprovedSpeech` in the loop: a verified ticket of the presented turn's reply, or a bundled
    /// phrase. A reply without a valid ticket for the turn on screen is shown and "It's on screen." is said.
    private func approved(_ utterance: VoiceUtterance) -> ApprovedSpeech? {
        switch utterance {
        case .phrase(let phrase):
            return .phrase(phrase)
        case .reply(let ticket):
            guard let presented, presented.ticket == ticket else { return nil }
            let mode = replays.removeValue(forKey: ticket)
            switch presented.answer {
            case .problem:
                return nil
            case .reply:
                return .phrase(.onScreen)  // the typed path: no ticket
            case .spoken(let spoken):
                switch spoken.kind {
                case .clarification: return .phrase(.sayAgain)
                case .phrase: return .phrase(.onScreen)
                case .control: return nil
                case .answer: break
                }
                // The card shows the turn record; its text must be the reply's, or nothing is read (M7).
                guard spoken.reply?.turn.map({ $0.answerText == spoken.text }) ?? true,
                      let verifier = speechVerifier,
                      case .success(let verified) = verifier.verify(spoken.speech, trust: spoken.trust,
                                                                    turnID: spoken.reply?.turn?.id) else {
                    return .phrase(.onScreen)
                }
                let shown = shownTurnID.map { $0() } ?? spoken.reply?.turn?.id
                guard let speech = ApprovedSpeech.readout(verified, shownTurnID: shown) else { return .phrase(.onScreen) }
                var start = 0
                if let mode, let original = last {
                    guard let from = Replay.start(mode, original: original.verified, interrupted: original.readout,
                                                  new: verified) else { return .phrase(.onScreen) }
                    start = from
                }
                last = LastReadout(question: presented.question, transcript: spoken.transcript,
                                   key: spoken.trust.utteranceKey, verified: verified, readout: nil)
                return speech.from(start)
            }
        }
    }

    // MARK: Playback, one segment at a time

    private func play(_ parts: [ApprovedSpeech], id: Int, surfacing: [String] = []) {
        token += 1
        playback = Playback(id: id, parts: parts, part: 0, segment: parts[0].start, surfacing: surfacing)
        beginPart()
    }

    /// A reply to a technical question (an answer or refusal, read or only shown), as opposed to a conversational phrase,
    /// a clarification or a failure.
    private func isGuidance(_ utterance: VoiceUtterance) -> Bool {
        guard case .reply(let ticket) = utterance, let presented, presented.ticket == ticket else { return false }
        switch presented.answer {
        case .reply: return true
        case .spoken(let spoken): return spoken.kind == .answer
        case .problem: return false
        }
    }

    /// The technician acknowledged a turn's warning (a tap on the card) and the server recorded it: the only way to
    /// `acknowledged`. The caller sends the tap and calls this only after the server's 200, so the app never shows
    /// acknowledged unless it was saved. `known`: the state the server holds for a turn this app did not read (History).
    func acknowledgeWarning(_ turnID: String, known: WarningState? = nil) {
        guard warnings.acknowledge(turnID, known: known) != nil else { return }
        onWarnings?(warnings)
    }

    /// The server's unresolved warnings at session start (VC-4a): after a restart, the notice comes before the next
    /// technical reply in the same context, as for a warning interrupted in this app session.
    func restoreWarnings(_ restored: [RestoredWarning]) {
        guard !restored.isEmpty else { return }
        warnings.restore(restored)
        onWarnings?(warnings)
    }

    /// Sign-out or a workspace change: the warning states belong to the signed-in user.
    func resetWarnings() {
        warnings = WarningLedger()
        onWarnings?(warnings)
    }

    private func beginPart() {
        guard let p = playback else { return }
        let part = p.parts[p.part]
        if let turn = part.readsTurn {
            readout = Readout(segments: part.segments, start: part.start)
            readoutTurn = turn
            readoutContext = warningContext?() ?? WarningContext()
            delivered { _ in }
        }
        speakSegment()
    }

    private func speakSegment() {
        guard let p = playback else { return }
        let part = p.parts[p.part]
        if part.readsTurn != nil { readout?.reached(p.segment) }
        let current = token
        player.speak(part.only(p.segment)) { [weak self] in self?.segmentDone(current) }
    }

    private func segmentDone(_ finished: Int) {
        guard finished == token, var p = playback else { return }
        let part = p.parts[p.part]
        if p.segment + 1 < part.end {
            p.segment += 1
            playback = p
            speakSegment()
            return
        }
        if part.readsTurn != nil {
            // ADR-0013 §4 step 2: a duck still overlaps a value segment, so it was heard only ducked, even if it is
            // the last one. Hold here until the barge-in decision: `.onsetDismissed` reads it again, a stop interrupts.
            if readout?.pendingRestart != nil { return }
            delivered { $0.complete() }
        }
        if part.source == .phrase(.unheardWarning), !p.surfacing.isEmpty {
            for turn in warnings.surfaced(p.surfacing) { onReport?(turn, .notice) }  // heard in full
            onWarnings?(warnings)
        }
        if p.part + 1 < p.parts.count {
            p.part += 1
            p.segment = p.parts[p.part].start
            playback = p
            beginPart()
            return
        }
        playback = nil
        send(.speechFinished(p.id))
    }

    /// Any stop: End, a tap, a genuine interruption. A readout still being read is interrupted there.
    private func stopPlayback() {
        token += 1
        let stopped = playback
        let wasReading = stopped.map { $0.parts[$0.part].readsTurn != nil } ?? false
        playback = nil
        player.cancel()
        if let stopped, !wasReading {
            stoppedBeforeReadout(stopped)
            return
        }
        guard wasReading, readout?.isReading == true else { return }
        delivered { $0.stop() }
    }

    /// §4 steps 3–4: a stop during the unheard-warning notice. Its turns stay unsurfaced, so the notice is owed again,
    /// and the readout queued after it is interrupted at its first segment, so it is recorded ("Not read to the end")
    /// and can be continued.
    private func stoppedBeforeReadout(_ stopped: Playback) {
        guard stopped.parts[stopped.part].source == .phrase(.unheardWarning),
              let queued = stopped.parts[(stopped.part + 1)...].first(where: { $0.readsTurn != nil }),
              let turn = queued.readsTurn else { return }
        readout = Readout(segments: queued.segments, start: queued.start)
        readoutTurn = turn
        readoutContext = warningContext?() ?? WarningContext()
        delivered { $0.stop() }
    }

    private func delivered(_ change: (inout Readout) -> Void) {
        guard var current = readout else { return }
        change(&current)
        readout = current
        if last?.verified.turnID == readoutTurn { last?.readout = current }
        let report = warnings.delivered(current, turnID: readoutTurn, context: readoutContext)
        if let report, let turn = readoutTurn { onReport?(turn, report) }
        onDelivery?(readoutTurn, current.delivery)
        onWarnings?(warnings)
    }
}

private extension ApprovedSpeech {
    /// The turn a protected readout reads: `.some(turnID)` (nil inside for a turn-less refusal); nil for a phrase.
    var readsTurn: String?? {
        switch source {
        case .turn(let id): .some(id)
        case .refusal: .some(nil)
        case .phrase: nil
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
