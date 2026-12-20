import Foundation

/// Run: swiftc ios/Carvis/Carvis/Assistant/ConversationMachine.swift ios/Carvis/Carvis/Voice/EndOfTurn.swift \
///        ios/Carvis/Carvis/Voice/VoiceTurnMachine.swift ios/Carvis/Carvis/Voice/ApprovedSpeech.swift \
///        ios/Carvis/Carvis/Voice/AudioClaims.swift ios/Tests/VoiceTurnTests.swift -o /tmp/t && /tmp/t
/// The vendor-free voice loop's pure rules (ADR-0013, VC-1): patient end of turn, the session and turn events, late
/// replies discarded (A13), the speech choke point, and the shared engine's claims. No audio, clock or network.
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
        check(m.handle(.timerFired(.bargeIn)) == [.duck(false)] && m.phase == .speaking, "not genuine: volume returns")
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

    // MARK: The speech choke point (N10)

    static func speechChokePoint() {
        let text = "Simulated data. 2030 SimMotors QZX front caliper bolt: 98 newton meters."
        let ok = ApprovedSpeech.reply(text: text, turnID: "t1", turnText: text, shownTurnID: "t1")
        check(ok.text == text && ok.source == .turn("t1"), "the shown turn's recorded text, verbatim")
        let onScreen = ApprovedSpeech.phrase(.onScreen)
        check(ApprovedSpeech.reply(text: text, turnID: "t1", turnText: text, shownTurnID: "t2") == onScreen,
              "another turn on screen: only 'it's on screen'")
        check(ApprovedSpeech.reply(text: text, turnID: nil, turnText: nil, shownTurnID: nil) == onScreen,
              "text that is not a recorded turn's is never spoken")
        check(ApprovedSpeech.reply(text: text, turnID: "t1", turnText: "Simulated data. Other.", shownTurnID: "t1") == onScreen,
              "text that differs from the turn record is never spoken")
        check(ApprovedSpeech.reply(text: text, turnID: "t1", turnText: nil, shownTurnID: "t1") == onScreen,
              "a turn whose text is not available is not spoken")
        check(ApprovedSpeech.reply(text: " ", turnID: "t1", turnText: " ", shownTurnID: "t1") == onScreen, "blank text")

        // Bundled phrases carry no technical content: no digits, units, number words or part-like tokens.
        let banned = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "newton",
                      "meter", "metre", "psi", "torque", "degree", "volt", "amp", "inch", "mm", "nm", "warning",
                      "safe", "tighten", "loosen", "part"]
        for phrase in BundledPhrase.allCases {
            let words = phrase.text.lowercased().split { !$0.isLetter }.map(String.init)
            check(!phrase.text.contains(where: \.isNumber), "no digits: \(phrase)")
            check(words.allSatisfy { !banned.contains($0) }, "no technical words: \(phrase)")
            check(ApprovedSpeech.phrase(phrase).source == .phrase(phrase), "phrase source: \(phrase)")
        }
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
