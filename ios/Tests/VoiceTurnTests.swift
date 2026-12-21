import Foundation

/// Run: see the "Voice turns, end of turn and audio claims" step in .github/workflows/ci.yml.
/// The vendor-free voice loop's pure rules (ADR-0013, VC-1 and VC-3): patient end of turn, the session and turn events,
/// late replies discarded (A13), the speech choke point and ticket verification (M6, A8), the protected readout (duck
/// then decide, resume, repeat; §4), the unheard-warning notice (A10), and the shared engine's claims. No audio, clock
/// or network.
@main
struct VoiceTurnTests {
    static var checks = 0

    static func check(_ value: Bool, _ description: String, line: Int = #line) {
        precondition(value, "line \(line): \(description)")
        checks += 1
    }

    static func ended(_ decision: EndOfTurnDecision) -> (text: String, timing: TurnTiming)? {
        if case .ended(let text, let timing) = decision { return (text, timing) }
        return nil
    }

    static func deadline(_ decision: EndOfTurnDecision) -> Double? {
        if case .waiting(let deadline) = decision { return deadline }
        return nil
    }

    static func main() {
        endOfTurnWords()
        endOfTurnTimings()
        turnEvents()
        lateReplies()
        speechChokePoint()
        ticketVerification()
        cryptoKitInterop()
        readoutRules()
        replayRule()
        warningLedger()
        deliveryReports()
        claims()
        sources()
        print("VoiceTurnTests: \(checks) checks passed")
    }

    // MARK: End of turn: words

    static func endOfTurnWords() {
        check(TurnText.shape("") == .empty, "nothing said")
        check(TurnText.shape("what's the torque on the front caliper bolts") == .complete, "a complete question")
        check(TurnText.shape("what's the torque for the") == .incomplete, "trailing article: incomplete")
        check(TurnText.shape("torque") == .incomplete, "one word: incomplete")
        check(TurnText.shape("check the brakes and") == .incomplete, "trailing conjunction: incomplete")
        check(TurnText.shape("what's the torque um") == .filler, "trailing hesitation: filler")
        check(TurnText.shape("uh") == .filler, "hesitation only: filler")
        check(TurnText.shape("find the bolt spec hold on") == .filler, "trailing hold phrase: filler")
        check(TurnText.shape("Hang on") == .filler, "hold phrase alone, any case")
        check(TurnText.shape("how long should I wait") == .complete, "'wait' inside a question is not a filler")
        check(TurnText.endsWithExplicitEnd("front caliper torque go ahead"), "explicit end at the end")
        check(!TurnText.endsWithExplicitEnd("go ahead and check the pads"), "explicit end only at the end")

        check(TurnText.cleaned("um what's the uh torque, go ahead") == "what's the torque", "fillers and the end phrase removed")
        check(TurnText.cleaned("hang on what's the torque hold on") == "what's the torque", "hold phrases at both ends removed")
        check(TurnText.cleaned("Um, front caliper torque") == "front caliper torque", "dangling punctuation dropped")
        check(TurnText.cleaned("um uh") == "", "only fillers: nothing to send")
        check(TurnText.cleaned("how long should I wait") == "how long should I wait", "wording otherwise unchanged")
    }

    // MARK: End of turn: timings

    static func endOfTurnTimings() {
        let config = EndOfTurnConfig.initial
        check(config.isValid, "initial configuration is valid")
        check(config.completeSilence == 0.7 && config.incompleteSilence == 2.5, "ADR-0013 initial values")
        var bad = config
        bad.completeSilence = 3
        check(!bad.isValid, "a complete window longer than the incomplete one is invalid")

        // Complete utterance: 0.7 s after the last word.
        var d = EndOfTurnDetector(config: config, startedAt: 100)
        check(deadline(d.tick(at: 100)) == 108, "no speech yet: the no-speech deadline")
        check(deadline(d.heard("what's the torque on the", isFinal: false, at: 101)) == 101 + 2.5,
              "a partial ending in a preposition waits the incomplete window")
        check(deadline(d.heard("what's the torque on the front caliper bolts", isFinal: false, at: 102)) == 102.7,
              "the completed utterance shortens the window")
        check(deadline(d.tick(at: 102.5)) == 102.7, "before the deadline it keeps waiting")
        guard let complete = ended(d.tick(at: 102.7)) else { return check(false, "complete turn ends") }
        check(complete.text == "what's the torque on the front caliper bolts", "submitted text")
        check(complete.timing.reason == .complete && complete.timing.silenceWindow == 0.7, "reason and window logged")
        check(complete.timing.firstSpeechAt == 101 && complete.timing.lastSpeechAt == 102, "device timestamps")
        check(abs((complete.timing.endOfTurnDelay ?? 0) - 0.7) < 1e-9 && complete.timing.words == 8, "delay and word count")
        check(d.isFinished && deadline(d.tick(at: 200)) == .infinity, "it ends exactly once")

        // A pause after an incomplete fragment does not end the turn; the next fragment merges into it.
        d = EndOfTurnDetector(config: config, startedAt: 0)
        _ = d.heard("what's the torque for the", isFinal: true, at: 1)
        check(deadline(d.tick(at: 2.0)) == 3.5, "a 1 s pause after an incomplete fragment is not the end")
        _ = d.heard("front caliper bolts", isFinal: false, at: 3.0)
        guard let merged = ended(d.tick(at: 3.7)) else { return check(false, "merged turn ends") }
        check(merged.text == "what's the torque for the front caliper bolts", "fragments merged in order")
        check(merged.timing.fragments == 2, "two fragments recorded")

        // Fillers extend the wait; only fillers ask again (empty text).
        d = EndOfTurnDetector(config: config, startedAt: 0)
        _ = d.heard("what's the torque on the uh", isFinal: false, at: 1)
        check(deadline(d.tick(at: 1)) == 1 + config.fillerSilence, "a trailing filler waits the filler window")
        d = EndOfTurnDetector(config: config, startedAt: 0)
        _ = d.heard("um", isFinal: true, at: 1)
        guard let filler = ended(d.tick(at: 1 + config.fillerSilence)) else { return check(false, "filler turn ends") }
        check(filler.text.isEmpty && filler.timing.reason == .filler, "only a filler: nothing to send")

        // Explicit end: "go ahead" or a tap, at once, not sent.
        d = EndOfTurnDetector(config: config, startedAt: 0)
        guard let explicit = ended(d.heard("front caliper torque for the go ahead", isFinal: false, at: 2)) else {
            return check(false, "explicit end ends at once")
        }
        check(explicit.text == "front caliper torque for the" && explicit.timing.reason == .explicit, "end phrase removed")
        d = EndOfTurnDetector(config: config, startedAt: 0)
        _ = d.heard("brake fluid type", isFinal: false, at: 1)
        check(ended(d.explicitEnd(at: 1.1))?.timing.reason == .explicit, "a tap ends the turn")

        // Nothing said; the maximum length.
        d = EndOfTurnDetector(config: config, startedAt: 0)
        guard let silent = ended(d.tick(at: config.noSpeech)) else { return check(false, "silent turn ends") }
        check(silent.text.isEmpty && silent.timing.reason == .noSpeech && silent.timing.firstSpeechAt == nil, "no speech")
        d = EndOfTurnDetector(config: config, startedAt: 0)
        var t = 0.0
        while t < config.maxTurn - 1 {
            t += 1
            _ = d.heard("and the and the and \(Int(t))", isFinal: false, at: t)
        }
        check(ended(d.heard("and", isFinal: false, at: config.maxTurn))?.timing.reason == .maxDuration, "maximum length")

        // A wake-phrase remainder seeds the turn.
        d = EndOfTurnDetector(config: config, startedAt: 5, seed: "what's the coolant type")
        check(d.hasSpeech && d.deadline == 5.7, "a seeded complete question ends after the short window")

        // Configurable: a longer complete window applies.
        var slow = config
        slow.completeSilence = 1.2
        d = EndOfTurnDetector(config: slow, startedAt: 0)
        check(deadline(d.heard("what's the coolant type", isFinal: false, at: 1)) == 2.2, "configured window used")

        // The log line has timings and counts, never words.
        let line = complete.timing.logLine(session: 3, turn: 2)
        check(line.contains("session=3 turn=2 reason=complete") && line.contains("eot=0.700") && line.contains("words=8"),
              "log line fields")
        check(!line.contains("torque") && !line.contains("caliper"), "no transcript text in the log")
    }

    // MARK: Session and turn events

    static func open() -> (VoiceTurnMachine, [VoiceTurnEffect]) {
        var m = VoiceTurnMachine()
        let effects = m.handle(.open)
        return (m, effects)
    }

    static func ticket(_ effects: [VoiceTurnEffect]) -> TurnTicket? {
        for effect in effects { if case .submit(let t) = effect { return t } }
        return nil
    }

    static func utterance(_ effects: [VoiceTurnEffect]) -> (VoiceUtterance, Int)? {
        for effect in effects { if case .speak(let u, let id) = effect { return (u, id) } }
        return nil
    }

    static func turnEvents() {
        var m = VoiceTurnMachine()
        check(m.handle(.tap) == [] && m.handle(.turnEnded(hasText: true)) == [], "nothing happens before the session opens")
        var (opened, effects) = open()
        m = opened
        check(m.phase == .listening && m.isOpen && m.session == 1, "open: listening")
        check(effects == [.listen(.turn), .earcon(.listening), .startTimer(.idle, seconds: 300)], "open effects")
        check(m.handle(.open) == [], "a second open does nothing")

        check(m.handle(.speechDetected) == [] && m.phase == .heard, "speech: heard")
        effects = m.handle(.turnEnded(hasText: true))
        let t1 = TurnTicket(session: 1, turn: 1)
        check(m.phase == .thinking && m.pending == t1, "end of turn: thinking, one ticket pending")
        check(effects == [.cancelTimer(.followUp), .stopListening, .earcon(.heard), .thinking(true), .submit(t1),
                          .startTimer(.idle, seconds: 300)], "submit effects")
        check(m.handle(.tap) == [] && m.handle(.speechDetected) == [], "no second turn while one is in flight")

        effects = m.handle(.replied(t1))
        guard let (spoken, id) = utterance(effects) else { return check(false, "reply is spoken") }
        check(m.phase == .speaking && m.pending == nil, "reply: speaking")
        check(spoken == .reply(t1) && effects.prefix(2) == [.thinking(false), .present(t1)],
              "shown before it is spoken, the thinking tick stopped")
        check(effects.contains(.listen(.bargeIn)), "listening for barge-in while speaking")

        // Barge-in: onset ducks; the decision timer restores; a genuine one stops.
        check(m.handle(.bargeIn) == [.duck(true), .startTimer(.bargeIn, seconds: 1.5)] && m.phase == .ducked, "ducked")
        check(m.handle(.timerFired(.bargeIn)) == [.duck(false), .onsetDismissed] && m.phase == .speaking,
              "not genuine: volume returns, and a ducked value is read again")
        check(m.handle(.speechFinished(id + 1)) == [] && m.phase == .speaking, "another utterance's completion ignored")
        effects = m.handle(.speechFinished(id))
        check(m.phase == .followUp, "spoken: follow-up window")
        check(effects == [.cancelTimer(.bargeIn), .duck(false), .listen(.followUp), .startTimer(.followUp, seconds: 10)],
              "follow-up effects")

        // Follow-up speech is a turn without the wake phrase.
        check(m.handle(.speechDetected) == [.cancelTimer(.followUp)] && m.phase == .heard, "follow-up speech: heard")
        effects = m.handle(.turnEnded(hasText: true))
        let t2 = TurnTicket(session: 1, turn: 2)
        check(ticket(effects) == t2, "second ticket")
        effects = m.handle(.failed(t2))
        check(utterance(effects)?.0 == .phrase(.noAnswer) && effects.contains(.present(t2)), "a failure: shown, fixed phrase")
        guard let failID = utterance(effects)?.1 else { return }

        // A genuine barge-in stops CARVIS; a new turn follows.
        _ = m.handle(.bargeIn)
        effects = m.handle(.bargeInConfirmed)
        check(m.phase == .stopped && effects == [.cancelSpeech, .duck(false), .cancelTimer(.bargeIn), .listen(.turn)],
              "stopped, listening again")
        check(m.handle(.speechFinished(failID)) == [], "the stopped utterance's completion is ignored")
        _ = m.handle(.speechDetected)
        check(m.phase == .heard, "stopped → heard")

        // Only fillers: ask again. Nothing at all: idle.
        effects = m.handle(.turnEnded(hasText: false))
        check(utterance(effects)?.0 == .phrase(.sayAgain) && m.phase == .speaking, "fillers only: 'say that again'")
        guard let againID = utterance(effects)?.1 else { return }
        _ = m.handle(.speechFinished(againID))
        check(m.handle(.timerFired(.followUp)) == [.cancelTimer(.followUp), .listen(.wakeOnly)] && m.phase == .idle,
              "follow-up window over: idle, wake phrase only")
        check(m.handle(.speechDetected) == [] && m.handle(.turnEnded(hasText: true)) == [], "idle hears nothing but the wake")
        check(m.handle(.wake) == [.listen(.turn), .earcon(.listening), .startTimer(.idle, seconds: 300)]
              && m.phase == .listening, "wake: a turn opens")
        check(m.handle(.turnEnded(hasText: false)) == [.cancelTimer(.followUp), .listen(.wakeOnly)] && m.phase == .idle,
              "nothing said: back to idle")
        check(m.handle(.tap) == [.listen(.turn), .earcon(.listening), .startTimer(.idle, seconds: 300)], "tap opens a turn")

        // Tap while speaking stops it.
        _ = m.handle(.speechDetected)
        let t3 = ticket(m.handle(.turnEnded(hasText: true)))!
        _ = m.handle(.replied(t3))
        check(m.handle(.tap) == [.cancelSpeech, .duck(false), .cancelTimer(.bargeIn), .listen(.turn), .earcon(.listening)],
              "tap while speaking: stop and listen")

        // Idle timeout closes the session only when no turn is under way.
        check(m.handle(.timerFired(.idle)) == [.startTimer(.idle, seconds: 300)] && m.isOpen, "a turn in progress keeps it")
        _ = m.handle(.turnEnded(hasText: false))
        effects = m.handle(.timerFired(.idle))
        check(!m.isOpen && effects.last == .closed(.idleTimeout), "idle timeout closes the session")
        check(effects.contains(.cancelSpeech) && effects.contains(.stopListening), "closing releases speech and listening")

        // A configured follow-up window and idle timeout are used.
        var config = VoiceSessionConfig.initial
        config.followUpWindow = 6
        config.idleTimeout = 60
        var custom = VoiceTurnMachine(config: config)
        check(custom.handle(.open).contains(.startTimer(.idle, seconds: 60)), "configured idle timeout")
        _ = custom.handle(.speechDetected)
        let ct = ticket(custom.handle(.turnEnded(hasText: true)))!
        let cid = utterance(custom.handle(.replied(ct)))!.1
        check(custom.handle(.speechFinished(cid)).contains(.startTimer(.followUp, seconds: 6)), "configured follow-up window")

        // ConversationMachine carries the turn only while the session is live.
        var conversation = ConversationMachine()
        _ = conversation.handle(.startDirectCall)
        _ = conversation.handle(.wakeReleased)
        check(conversation.handle(.turn(.thinking)) == [] && conversation.turn == .idle, "no turns before the session is live")
        _ = conversation.handle(.callConnected)
        _ = conversation.handle(.routeVerified)
        _ = conversation.handle(.turn(.thinking))
        check(conversation.turn == .thinking, "turn carried in a live session")
        _ = conversation.handle(.userEnded)
        check(conversation.turn == .idle && conversation.handle(.turn(.speaking)) == [] && conversation.turn == .idle,
              "End resets the turn; a late turn report changes nothing")
    }

    // MARK: Gate A13: late replies discarded

    static func lateReplies() {
        // A stale generation: the reply of session 1 after the session reopened as session 2.
        var (m, _) = open()
        _ = m.handle(.speechDetected)
        let old = ticket(m.handle(.turnEnded(hasText: true)))!
        _ = m.handle(.close(.ended))
        check(m.handle(.replied(old)) == [], "after End: nothing shown or spoken")
        _ = m.handle(.open)
        check(m.session == 2 && m.pending == nil, "a new session generation")
        check(m.handle(.replied(old)) == [] && m.phase == .listening, "the stale generation's reply is ignored")
        _ = m.handle(.speechDetected)
        let current = ticket(m.handle(.turnEnded(hasText: true)))!
        check(current == TurnTicket(session: 2, turn: 1), "tickets are per generation")
        check(m.handle(.replied(old)) == [] && m.phase == .thinking, "the old ticket never answers the new turn")
        check(m.handle(.failed(old)) == [], "nor fails it")
        check(utterance(m.handle(.replied(current)))?.0 == .reply(current), "the current one is presented")
        check(m.handle(.replied(current)) == [], "a duplicate reply is ignored")

        for reason in [VoiceSessionCloseReason.signedOut, .vehicleSwitched, .interrupted, .ended] {
            var (s, _) = open()
            _ = s.handle(.speechDetected)
            let t = ticket(s.handle(.turnEnded(hasText: true)))!
            let effects = s.handle(.close(reason))
            check(effects.last == .closed(reason) && effects.contains(.thinking(false)), "close releases: \(reason)")
            check(s.handle(.replied(t)) == [] && s.handle(.failed(t)) == [], "a reply after \(reason) is dropped")
            check(s.handle(.close(reason)) == [], "closing twice does nothing")
        }

        // A reply arriving while CARVIS speaks a phrase (not thinking) is dropped.
        var (p, _) = open()
        _ = p.handle(.speechDetected)
        let t = ticket(p.handle(.turnEnded(hasText: true)))!
        _ = p.handle(.failed(t))
        check(p.handle(.replied(t)) == [], "a reply after its failure is dropped")
    }

    // MARK: The speech choke point (M6, M7)

    static let text = ["Simulated data.", "For the twenty thirty SimMotors QZX, the front caliper bolt is ninety eight newton meters.",
                       "Warning: Support the car on stands."]
    static let kinds: [SegmentKind] = [.statement, .statement, .warning]
    static let values = [false, true, false]

    static func verifier(at now: Double = TestTickets.now) -> SpeechTicketVerifier {
        SpeechTicketVerifier(crypto: TestSpeechCrypto(), now: { now })
    }

    static func speechChokePoint() {
        check(SHA256Test.hex(Data("abc".utf8)) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
              "the test SHA-256 is SHA-256")
        let segments = TestTickets.segments(text, kinds: kinds, values: values)
        let f = TestTickets.fields(segments: segments, turn: "t1", key: "k1")
        let speech = TestTickets.speech(segments, ticket: TestTickets.ticket(f))
        guard case .success(let verified) = verifier().verify(speech, trust: TestTickets.trust(key: "k1"), turnID: "t1") else {
            return check(false, "a valid ticket verifies")
        }
        let ok = ApprovedSpeech.readout(verified, shownTurnID: "t1")
        check(ok?.text == text.joined(separator: " ") && ok?.source == .turn("t1"), "the shown turn's verified text")
        check(ApprovedSpeech.readout(verified, shownTurnID: "t2") == nil, "another turn on screen: nothing of it")
        check(ApprovedSpeech.readout(verified, shownTurnID: nil) == nil, "nothing on screen: nothing of it")
        check(ok?.from(1).text == text[1...].joined(separator: " ") && ok?.from(1).start == 1, "resume at a segment start")
        check(ok?.only(2).text == text[2] && ok?.from(9).text == "", "one segment; past the end is nothing")

        // Bundled phrases carry no technical content: no digits, units, number words or part-like tokens. The
        // unheard-warning notice names that a warning exists, never its content.
        let banned = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "newton",
                      "meter", "metre", "psi", "torque", "degree", "volt", "amp", "inch", "mm", "nm", "warning",
                      "safe", "tighten", "loosen", "part"]
        for phrase in BundledPhrase.allCases {
            let words = phrase.text.lowercased().split { !$0.isLetter }.map(String.init)
            let allowed: Set<String> = phrase == .unheardWarning ? ["warning"] : []
            check(!phrase.text.contains(where: \.isNumber), "no digits: \(phrase)")
            check(words.allSatisfy { !banned.contains($0) || allowed.contains($0) }, "no technical words: \(phrase)")
            check(ApprovedSpeech.phrase(phrase).source == .phrase(phrase), "phrase source: \(phrase)")
        }
        check(BundledPhrase.unheardWarning.text == "This answer has a warning you haven't heard. It's on screen.",
              "ADR-0013 §4's reviewed notice, verbatim")
    }

    // MARK: A8 on the device: forged, altered, expired, replayed, other-user tickets

    static func ticketVerification() {
        let segments = TestTickets.segments(text, kinds: kinds, values: values)
        let valid = TestTickets.fields(segments: segments, turn: "t1", key: "k1")
        let trust = TestTickets.trust(key: "k1")
        func refused(_ f: TestTickets.Fields, speech: [SpeechSegment]? = nil, spokenText: String? = nil,
                     trust: SpeechTrust = trust, turn: String? = "t1", signingKey: Data = TestTickets.key,
                     at now: Double = TestTickets.now, raw: String? = nil) -> TicketRefusal? {
            let shown = speech ?? segments
            let ticket = raw ?? TestTickets.ticket(f, signingKey: signingKey)
            let s = VoiceSpeech(ticket: ticket, spokenText: spokenText ?? shown.map(\.spoken).joined(separator: " "),
                                spokenForm: "carvis-spoken-1", segments: shown)
            if case .failure(let reason) = verifier(at: now).verify(s, trust: trust, turnID: turn) { return reason }
            return nil
        }
        check(refused(valid) == nil, "valid")
        check(refused(valid, signingKey: TestTickets.otherKey) == .forged, "signed by another key")
        check(refused(valid, trust: TestTickets.trust(key: "k1", publicKey: TestTickets.otherKey)) == .forged,
              "another server's key")
        // An altered payload under the original signature.
        let original = TestTickets.ticket(valid)
        let signature = String(original.split(separator: ".")[1])
        var altered = valid
        altered.status = "unverified"
        let body = String(TestTickets.ticket(altered).split(separator: ".")[0])
        check(refused(valid, raw: "\(body).\(signature)") == .forged, "altered payload, original signature")
        check(refused(valid, raw: "\(body).") == .malformed && refused(valid, raw: "abc") == .malformed
              && refused(valid, raw: "a.b.c") == .malformed && refused(valid, raw: "!!.??") == .malformed, "malformed")
        // Altered speech beside a valid ticket.
        var changed = segments
        changed[1] = SpeechSegment(spoken: "For the twenty thirty SimMotors QZX, the front caliper bolt is eighty nine newton meters.",
                                   kind: .statement, values: true)
        check(refused(valid, speech: changed) == .altered, "an altered segment")
        changed = segments
        changed[2] = SpeechSegment(spoken: segments[2].spoken, kind: .statement, values: false)
        check(refused(valid, speech: changed) == .altered, "a warning relabelled as a statement")
        check(refused(valid, speech: Array(segments.prefix(2))) == .altered, "a dropped segment")
        check(refused(valid, spokenText: "Simulated data.") == .altered, "spoken text not the segments")
        // Expiry and lifetime.
        check(refused(valid, at: TestTickets.now + 60) == .expired && refused(valid, at: TestTickets.now + 3600) == .expired,
              "expired")
        var long = valid
        long.exp = long.iat + 61
        check(refused(long) == .malformed, "a lifetime over 60 s")
        var format = valid
        format.v = 2
        check(refused(format) == .malformed, "another format")
        // Binding.
        var other = valid
        other.user = "another-user"
        check(refused(other) == .otherUser, "another user's ticket")
        check(refused(valid, trust: TestTickets.trust(key: "k1", user: nil)) == .otherUser, "no signed-in user")
        var session = valid
        session.session = "another-session"
        check(refused(session) == .otherSession, "another session")
        var generation = valid
        generation.generation += 1
        check(refused(generation) == .otherSession, "another generation (A13)")
        check(refused(valid, trust: TestTickets.trust(key: "k2")) == .otherUtterance, "another utterance")
        check(refused(valid, turn: "t2") == .otherTurn && refused(valid, turn: nil) == .otherTurn, "another turn")
        let turnless = TestTickets.fields(segments: segments, turn: nil, key: "k1", status: "unverified")
        check(refused(turnless, turn: nil) == nil && refused(turnless, turn: "t1") == .otherTurn,
              "a refusal ticket only for a reply without a turn")
        var phrase = valid
        phrase.kind = "phrase"
        check(refused(phrase) == .unknownKind, "only answer and refusal tickets are spoken")
        check(refused(valid, trust: TestTickets.trust(key: "k1", publicKey: nil)) == .noKey, "no key: nothing spoken")
        let none = VoiceSpeech(ticket: nil, spokenText: "x", spokenForm: "carvis-spoken-1", segments: segments)
        if case .failure(let reason) = verifier().verify(none, trust: trust, turnID: "t1") {
            check(reason == .noTicket, "no ticket: nothing spoken")
        } else { check(false, "no ticket: nothing spoken") }
        // Single use.
        let once = verifier()
        let s = TestTickets.speech(segments, ticket: original)
        if case .success = once.verify(s, trust: trust, turnID: "t1") {} else { check(false, "first use") }
        if case .failure(let reason) = once.verify(s, trust: trust, turnID: "t1") {
            check(reason == .replayed, "replayed")
        } else { check(false, "replayed") }
    }

    /// A real Ed25519 ticket signed by the server's code (`backend/voice/tickets.py`, a test-only seed) verifies with
    /// CryptoKit. Apple platforms only: Linux has no CryptoKit (the CI job runs on Linux and skips this part).
    static func cryptoKitInterop() {
        #if canImport(CryptoKit)
        let ticket = "eyJjb252ZXJzYXRpb24iOiI0NzU1ZWI4MC1mYTJjLTQzOGUtOThhNy1iODk5NTYzMjBkNWIiLCJleHAiOjE5MDAwMDAwNjAsImdlbmVyYXRpb24iOjQsImlhdCI6MTkwMDAwMDAwMCwia2lkIjoiNTY0NzVhYTc1NDYzNDc0YyIsImtpbmQiOiJhbnN3ZXIiLCJub25jZSI6IjllMjBhYTVhMDUzMmM3ZGY3ZjBlZWQxZDhmY2JjMWNlIiwic2VnbWVudHMiOltbInN0YXRlbWVudCIsZmFsc2UsIjYzYzcwMmU5OTc4ODQyMDY1MzEwOWZjODQ3NWZjZjhiY2VhMzkyMjYzOTAxNzY5MmM3NzJhZmM2ZDE2MTE0ZWQiXSxbInN0YXRlbWVudCIsdHJ1ZSwiNDAyZDJhZWEyZDFkOTUxZDU5OTNmMGZjNDAzMDBiOTljZmU3MWE5YjM3YTM5MDMxM2RlZmE5NTUzMDQxYTQ0NSJdLFsid2FybmluZyIsZmFsc2UsIjFjMjg1ZjZkMWFmM2NlNWUyNTc0NjA1MTllNjZlNTg3YTE2ZWU4MTEwMDdjMzRkZDljZTBjODRkYmQ3MTZiZTkiXV0sInNlc3Npb24iOiI1ZTU1MTAxMS0yMjIyLTRjNGMtOWE5YS0wMDAwMDAwMDAwMDIiLCJzcG9rZW5fZm9ybSI6ImNhcnZpcy1zcG9rZW4tMSIsInNwb2tlbl9zaGEyNTYiOiJmOTJjODU3NTc5ODU5NzhkZmYyNDEwNzRiNDNlN2YxMzJkODUwZDdlMGM5YjQ3NTM1YzQzZmY3MmVkODFlZmI2Iiwic3RhdHVzIjoiYW5zd2VyZWQiLCJ0dXJuIjoiN2QxZTBjM2EtMDAwMC00MDAwLTgwMDAtMDAwMDAwMDAwMGFhIiwidXNlciI6IjBiNWYwYTVlLTExMTEtNGM0Yy05YTlhLTAwMDAwMDAwMDAwMSIsInV0dGVyYW5jZSI6ImFjZTNlYTU2NjM2NmRjMDRkZGU1NGFkNzgxNzcyMmE2MGZlNDBkMjFjYWFlZmFlMzAyMjFlN2M3ZTFjMGVmNDQiLCJ2IjoxfQ.NEKLW2zhPNdgAIt05YQI8A--NUdPxZt7zzmIHRug53bH2kikynSQeMr7ryX4x8-PP6n2_EezB9sZ5rkZzlB0Bw"
        let segments = [
            SpeechSegment(spoken: "Simulated data.", kind: .statement, values: false),
            SpeechSegment(spoken: "For the two thousand twenty one SimMotors Sim One, the front wheel fastener torque is one hundred three newton meters.",
                          kind: .statement, values: true),
            SpeechSegment(spoken: "Warning: Support the car on stands.", kind: .warning, values: false)]
        let key = SpeechTicketVerifier.base64url("A6EHv_POEL4dcN0Y50vAmWfk1jCbpQ1fHdyGZBJVMbg")
        let trust = SpeechTrust(publicKey: key, userID: TestTickets.user, sessionID: TestTickets.session,
                                generation: 4, utteranceKey: "interop-key")
        let speech = TestTickets.speech(segments, ticket: ticket)
        let real = SpeechTicketVerifier(crypto: CryptoKitSpeechCrypto(), now: { 1_900_000_001 })
        if case .success(let verified) = real.verify(speech, trust: trust, turnID: "7d1e0c3a-0000-4000-8000-0000000000aa") {
            check(verified.segments == segments && verified.kind == "answer", "a server-signed ticket verifies with CryptoKit")
        } else {
            check(false, "a server-signed ticket verifies with CryptoKit")
        }
        var flipped = Array(ticket)
        flipped[flipped.count - 5] = flipped[flipped.count - 5] == "A" ? "B" : "A"
        let forged = TestTickets.speech(segments, ticket: String(flipped))
        if case .failure(let reason) = real.verify(forged, trust: trust, turnID: "7d1e0c3a-0000-4000-8000-0000000000aa") {
            check(reason == .forged || reason == .malformed, "a changed signature fails with CryptoKit")
        } else { check(false, "a changed signature fails with CryptoKit") }
        check(CryptoKitSpeechCrypto().sha256Hex(Data("abc".utf8)) == SHA256Test.hex(Data("abc".utf8)), "same SHA-256")
        #else
        print("VoiceTurnTests: CryptoKit interop skipped (no CryptoKit on this platform)")
        #endif
    }

    // MARK: Protected readout: duck then decide, stop, resume (ADR-0013 §4)

    static func readoutRules() {
        let s = TestTickets.segments(["Simulated data.", "Torque is ninety eight newton meters.", "Warning: hot.",
                                      "With dry threads.", "Warning: stands."],
                                     kinds: [.statement, .statement, .warning, .condition, .caution],
                                     values: [false, true, false, false, false])
        var r = Readout(segments: s)
        r.reached(1)
        r.duck()
        r.reached(2)
        check(r.undock() == 1, "a duck over a value: that segment again from its start")
        check(r.undock() == nil && r.isReading, "undocked once; still reading")
        r.duck()
        check(r.undock() == 2, "background noise over a warning: the warning again from its start")
        r.reached(3)
        r.duck()
        check(r.undock() == nil, "a duck over neither a value nor a warning: carry on")
        r.reached(4)
        r.complete()
        check(r.delivery == .complete && !r.hasUnheardWarning, "complete")
        r.stop()
        check(r.delivery == .complete, "a finished readout is not interrupted afterwards")

        r = Readout(segments: s)
        r.reached(1)
        r.stop()
        check(r.delivery == .interrupted(segment: 1, of: 5, unheardWarning: true) && r.hasUnheardWarning,
              "stopped at segment 1 of 5 with warnings unheard")
        check(r.resumeIndex == 1, "continue: the start of the stopped segment")

        r = Readout(segments: s)
        r.reached(2)
        r.duck()
        r.reached(3)
        r.stop()
        check(r.delivery == .interrupted(segment: 3, of: 5, unheardWarning: true),
              "the warning under the duck counts as unheard")
        check(r.resumeIndex == 2, "continue: the earlier unheard warning first")

        r = Readout(segments: s, start: 3)
        r.reached(3)
        r.stop()
        check(r.resumeIndex == 3 && r.hasUnheardWarning, "a later caution is unheard")
        // A duck over the last segment, which carries a value: not complete until duck-then-decide.
        r = Readout(segments: s, start: 0)
        r.reached(1)
        r.duck()
        check(r.pendingRestart == 1 && !r.complete() && r.isReading, "a ducked value segment holds completion")
        check(r.undock() == 1 && r.pendingRestart == nil, "read again from its start")
        check(r.complete() && r.delivery == .complete, "then complete")
        r = Readout(segments: s)
        r.reached(2)
        r.duck()
        check(r.pendingRestart == 2 && !r.complete(), "a ducked warning holds completion too")
        r = Readout(segments: s)
        r.reached(3)
        r.duck()
        check(r.pendingRestart == nil && r.complete(), "a duck over a plain condition does not hold completion")
        let noWarning = TestTickets.segments(["Simulated data.", "Torque is ninety eight newton meters."])
        r = Readout(segments: noWarning)
        r.reached(1)
        r.stop()
        check(r.delivery == .interrupted(segment: 1, of: 2, unheardWarning: false), "no warning left unheard")
    }

    // MARK: Repeat and continue (protocol 13 §5, case 29)

    static func replayRule() {
        let segments = TestTickets.segments(text, kinds: kinds, values: values)
        func verified(_ turn: String?, _ texts: [String], status: String = "answered", key: String) -> VerifiedReadout {
            let s = TestTickets.segments(texts, kinds: Array(kinds.prefix(texts.count)), values: Array(values.prefix(texts.count)))
            let f = TestTickets.fields(segments: s, turn: turn, key: key, status: status)
            guard case .success(let v) = verifier().verify(TestTickets.speech(s, ticket: TestTickets.ticket(f)),
                                                           trust: TestTickets.trust(key: key), turnID: turn) else {
                preconditionFailure("fixture ticket")
            }
            return v
        }
        let original = verified("t1", text, key: "k1")
        var stopped = Readout(segments: segments)
        stopped.reached(1)
        stopped.stop()
        let same = verified("t1", text, key: "k1")
        check(Replay.start(.repeatAll, original: original, interrupted: stopped, new: same) == 0, "repeat: from the start")
        check(Replay.start(.resume, original: original, interrupted: stopped, new: same) == 1, "continue: the stopped segment")
        let refusal = verified(nil, ["Simulated data.", "I cannot confirm my information on that right now."],
                               status: "unverified", key: "k1")
        check(Replay.start(.resume, original: original, interrupted: stopped, new: refusal) == 0,
              "changed: the new refusal in full")
        let another = verified("t1", ["Simulated data.", "For the twenty thirty SimMotors QZX, the front caliper bolt is one hundred newton meters.",
                                      "Warning: Support the car on stands."], key: "k1")
        check(Replay.start(.repeatAll, original: original, interrupted: stopped, new: another) == nil,
              "never a different answer")
        let otherTurn = verified("t9", text, key: "k1")
        check(Replay.start(.repeatAll, original: original, interrupted: stopped, new: otherTurn) == nil,
              "another turn's answer is never read as the repeat")
    }

    // MARK: VC-4a: the reports for the server's record, and the restore after a restart

    static func deliveryReports() {
        let s = TestTickets.segments(["Simulated data.", "Torque is ninety eight newton meters.", "Warning: hot."],
                                     kinds: [.statement, .statement, .warning], values: [false, true, false])
        let v1 = WarningContext(vehicle: "v1")
        check(WarningState.allRaw == ["generated", "partial", "played", "acknowledged"], "the server's values")
        var ledger = WarningLedger()
        var r = Readout(segments: s)
        check(ledger.delivered(r, turnID: "t1", context: v1) == nil, "nothing while reading")
        var shown = WarningLedger()
        shown.delivered(r, turnID: "t6", context: v1)
        check(shown.acknowledge("t6") == .acknowledge && shown.state("t6") == .acknowledged,
              "a warning shown on screen: the tap acknowledges it from generated")
        r.reached(2)
        r.stop()
        check(ledger.delivered(r, turnID: "t1", context: v1)
              == .playback(complete: false, segment: 3, of: 3, warning: .partial), "interrupted in the warning: partial")
        check(ledger.delivered(r, turnID: "t1", context: v1)
              == .playback(complete: false, segment: 3, of: 3, warning: nil), "the same stop again: no change sent")
        check(ledger.surfaced(["t1", "t7"]) == ["t1"], "the notice: reported for the partial warning only")
        var again = Readout(segments: s, start: 2)
        again.stop()
        check(ledger.delivered(again, turnID: "t1", context: v1)
              == .playback(complete: false, segment: 3, of: 3, warning: .partial), "a new interruption: partial again")
        var heard = Readout(segments: s)
        heard.reached(2)
        _ = heard.complete()
        check(ledger.delivered(heard, turnID: "t1", context: v1)
              == .playback(complete: true, segment: 3, of: 3, warning: .played), "read to the end: played")
        check(ledger.state("t1") == .played, "played, never acknowledged by playback")
        check(ledger.acknowledge("t1") == .acknowledge && ledger.acknowledge("t1") == nil, "the tap, once")
        check(ledger.delivered(heard, turnID: "t1", context: v1)
              == .playback(complete: true, segment: 3, of: 3, warning: nil), "after acknowledgement: unchanged")
        check(ledger.delivered(heard, turnID: nil, context: v1) == nil, "a turn-less refusal: nothing to report")

        // History: a turn this app did not read, with the server's state.
        var history = WarningLedger()
        check(history.acknowledge("h0") == nil, "History: no warning known, nothing to acknowledge")
        check(history.acknowledge("h1", known: .generated) == .acknowledge && history.state("h1") == .acknowledged,
              "History: the tap on a generated warning")
        check(history.acknowledge("h2", known: .partial) == .acknowledge && history.acknowledge("h2", known: .partial) == nil,
              "History: the tap on a partial warning, once")
        check(WarningState.allRaw.map { WarningState(rawValue: $0)!.canAcknowledge } == [true, true, true, false],
              "every state but acknowledged can be acknowledged by the tap")
        check(WarningState.latest(.played, .partial) == .played && WarningState.latest(nil, .partial) == .partial,
              "the later record wins")

        // Restore after a restart.
        var restored = WarningLedger()
        restored.restore([RestoredWarning(turnID: "t0", context: v1, noticed: false),
                          RestoredWarning(turnID: "t8", context: v1, noticed: true)])
        check(restored.owed(in: v1, reading: "t2", from: 0) == ["t0"], "restored: owed for the same vehicle")
        check(restored.owed(in: WarningContext(vehicle: "v2"), reading: "t2", from: 0).isEmpty, "not for another")
        check(restored.state("t8") == .partial, "an already-noticed warning stays unresolved, without a notice")

        // A lost report (the app killed, the network or the server failed): the server returns the warning as generated
        // on an ended session; unresolved, owed the notice like partial, labelled unconfirmed.
        var killed = WarningLedger()
        killed.restore([RestoredWarning(turnID: "t4", context: WarningContext(vehicle: "A"), noticed: false,
                                        unconfirmed: true)])
        check(killed.state("t4") == .generated && killed.unconfirmed("t4"), "restored as generated, unconfirmed")
        check(killed.owed(in: WarningContext(vehicle: "A"), reading: "t2", from: 0) == ["t4"], "owed on its vehicle")
        check(killed.owed(in: WarningContext(vehicle: "B"), reading: "t2", from: 0).isEmpty, "not on another vehicle")
        check(killed.owed(in: WarningContext(vehicle: "A"), reading: "t2", from: 0) == ["t4"],
              "A, then B, then A again (a new snapshot of A): still owed on A")
        check(killed.surfaced(["t4"]) == ["t4"] && killed.owed(in: WarningContext(vehicle: "A"), reading: nil, from: nil).isEmpty,
              "the notice heard: reported, not said again")
        var live = WarningLedger()
        live.delivered(r, turnID: "t5", context: v1)
        live.restore([RestoredWarning(turnID: "t5", context: v1, noticed: false, unconfirmed: true)])
        live.delivered(heard, turnID: "t5", context: v1)
        check(live.state("t5") == .played, "a restored warning read in full is played")
    }

    // MARK: A10 and the owner's warning rules: states, the notice, acknowledgement

    static func warningLedger() {
        let s = TestTickets.segments(["Simulated data.", "Torque is ninety eight newton meters.", "Warning: hot."],
                                     kinds: [.statement, .statement, .warning], values: [false, true, false])
        let v1 = WarningContext(vehicle: "v1"), v2 = WarningContext(vehicle: "v2")
        var ledger = WarningLedger()
        var r = Readout(segments: s)
        ledger.delivered(r, turnID: "t1", context: v1)
        check(ledger.state("t1") == .generated, "generated: in the answer, not yet reached")
        r.reached(1)
        r.stop()
        ledger.delivered(r, turnID: "t1", context: v1)
        check(ledger.state("t1") == .partial, "interruption: partial")
        check(ledger.owed(in: v1, reading: "t2", from: 0) == ["t1"], "owed before guidance for the same vehicle")
        check(ledger.owed(in: v2, reading: "t2", from: 0).isEmpty, "not for another vehicle")
        check(ledger.owed(in: WarningContext(vehicle: "v2", job: "j1"), reading: nil, from: nil).isEmpty,
              "not for another vehicle and job")
        check(ledger.owed(in: v1, reading: "t1", from: 0).isEmpty && ledger.owed(in: v1, reading: "t1", from: 2).isEmpty,
              "a repeat, or a continue at the warning, reads it itself")
        check(ledger.owed(in: WarningContext(), reading: nil, from: nil) == ["t1"], "an unknown context counts as the same")
        ledger.surfaced(["t1"])
        check(ledger.owed(in: v1, reading: "t2", from: 0).isEmpty && ledger.state("t1") == .partial,
              "surfaced once; still unresolved, not acknowledged")
        r.stop()
        var again = Readout(segments: s, start: 1)
        again.reached(1)
        again.stop()
        ledger.delivered(again, turnID: "t1", context: v1)
        check(ledger.owed(in: v1, reading: "t2", from: 0) == ["t1"], "a new interruption owes the notice again")

        // Jobs: the same job matches across vehicles.
        var jobs = WarningLedger()
        jobs.delivered(r, turnID: "t5", context: WarningContext(vehicle: "v1", job: "j1"))
        check(jobs.owed(in: WarningContext(vehicle: "v9", job: "j1"), reading: nil, from: nil) == ["t5"], "same job")
        check(jobs.owed(in: WarningContext(vehicle: "v9", job: "j2"), reading: nil, from: nil).isEmpty, "other job")

        // Played is not acknowledged; only the explicit action acknowledges.
        var heard = Readout(segments: s)
        heard.reached(2)
        check(heard.complete(), "read to the end")
        ledger.delivered(heard, turnID: "t3", context: v1)
        check(ledger.state("t3") == .played, "fully played")
        check(ledger.state("t3") != .acknowledged, "never acknowledged by playback")
        ledger.acknowledge("t3")
        check(ledger.state("t3") == .acknowledged, "acknowledged only by the explicit action")
        ledger.delivered(r, turnID: "t3", context: v1)
        check(ledger.state("t3") == .acknowledged, "a later stop does not undo an acknowledgement")
        ledger.acknowledge("t1")
        check(ledger.state("t1") == .acknowledged && ledger.owed(in: v1, reading: nil, from: nil).isEmpty,
              "an acknowledged warning is resolved")

        // Turns without a warning are not tracked.
        let calm = TestTickets.segments(["Simulated data.", "Torque is ninety eight newton meters."], values: [false, true])
        var quiet = Readout(segments: calm)
        quiet.reached(1)
        quiet.stop()
        ledger.delivered(quiet, turnID: "t4", context: v1)
        check(ledger.state("t4") == nil, "no warning: no state")
        check(WarningContext(vehicle: "v1").matches(WarningContext(vehicle: "v1", job: "j9")), "same vehicle, any job")
    }

    // MARK: Shared engine claims

    static func claims() {
        var c = AudioClaims()
        check(c.claim(.wake) == .granted && c.holder == .wake && c.isCapturing, "wake takes the tap")
        check(c.claim(.wake) == .granted, "a repeat claim is granted")
        check(c.claim(.dictation) == .refused(.wake), "dictation cannot take it from wake")
        check(c.claim(.session) == .preempted(.wake) && c.holder == .session, "the session preempts wake")
        check(c.claim(.wake) == .refused(.session) && c.claim(.dictation) == .refused(.session), "nothing preempts the session")
        check(!c.release(.wake) && c.holder == .session, "only the holder releases")
        check(c.release(.session) && !c.isCapturing, "End releases the capture")
        check(c.claim(.dictation) == .granted && c.claim(.wake) == .refused(.dictation), "dictation first: wake refused")
        check(c.claim(.session) == .preempted(.dictation), "the session preempts dictation")
        check(c.revoke() == .session && c.holder == nil, "an interruption revokes whoever holds it")
        check(c.revoke() == nil, "nothing to revoke")
    }

    // MARK: Source rules: no audio egress, on-device only, no transcript in logs

    /// Run from the repository root. The voice loop's files never open a network connection (the only network use is
    /// the typed-question transaction in `AnswerStore`), recognize on the device only, and log only per-turn timings.
    static func sources() {
        let directory = "ios/Carvis/Carvis/Voice"
        guard let names = try? FileManager.default.contentsOfDirectory(atPath: directory) else {
            return check(false, "run from the repository root so \(directory) can be read")
        }
        let network = ["URLSession", "URLRequest", "NWConnection", "WebSocket", "http://", "https://", "Vapi", "Daily"]
        for name in names where name.hasSuffix(".swift") {
            let source = (try? String(contentsOfFile: "\(directory)/\(name)", encoding: .utf8)) ?? ""
            check(!source.isEmpty, "read \(name)")
            for word in network { check(!source.contains(word), "\(name) must not reference \(word)") }
            let prints = source.components(separatedBy: "print(").count - 1
            let timingPrints = source.components(separatedBy: "print(timing.logLine(").count - 1
            check(prints == timingPrints, "\(name) logs only per-turn timings")
        }
        let stt = (try? String(contentsOfFile: "\(directory)/AppleSTTStream.swift", encoding: .utf8)) ?? ""
        check(stt.contains("requiresOnDeviceRecognition = true") && stt.contains("supportsOnDeviceRecognition"),
              "recognition is on-device only and fails closed")
        let player = (try? String(contentsOfFile: "\(directory)/AppleSpeechPlayer.swift", encoding: .utf8)) ?? ""
        check(player.contains("func speak(_ speech: ApprovedSpeech"), "the development voice accepts only ApprovedSpeech")
        check(player.components(separatedBy: "AVSpeechUtterance(string:").count - 1 == 1
              && player.contains("AVSpeechUtterance(string: speech.text)"), "it synthesizes only the approved text")
    }
}

private extension WarningState {
    static let allRaw = [WarningState.generated, .partial, .played, .acknowledged].map(\.rawValue)
}
