import Foundation

/// swiftc ios/Carvis/Carvis/Speech/MicrophoneClaims.swift ios/Carvis/Carvis/Jobs/Dictation.swift this file
@main
struct DictationTests {
    static var checks = 0

    static func check(_ value: Bool, _ description: String) {
        precondition(value, description)
        checks += 1
    }

    static let observationReadBack = DictationReadBack(kind: .observation, text: "Rear pads show wear")
    static let completionReadBack = DictationReadBack(kind: .completion, text: nil)

    /// On the job screen, in the foreground, nothing else holding audio.
    static func ready() -> DictationMachine {
        var machine = DictationMachine()
        check(machine.handle(.foreground) == [] && machine.handle(.screenAppeared) == [], "screen reports do nothing")
        return machine
    }

    /// Listening for an observation, session returned.
    static func dictating(_ target: DictationTarget = .observation) -> (DictationMachine, Int) {
        var machine = ready()
        let effects = machine.handle(.startDraft(target))
        let session = machine.session
        check(effects == [.startCapture(.draft(target), session: session, limit: 60)], "a start captures once, 60 s limit")
        check(machine.state == .requestingPermission(.draft(target)) && machine.holdsMicrophone, "permission first")
        check(machine.handle(.captureStarted(session: session)) == [], "capture started")
        check(machine.state == .listening(.draft(target)), "listening")
        return (machine, session)
    }

    /// A confirmation window open on the observation read-back.
    static func confirming() -> (DictationMachine, Int) {
        var machine = ready()
        _ = machine.handle(.readBackShown(observationReadBack))
        let effects = machine.handle(.openConfirmWindow)
        let session = machine.session
        check(effects == [.startCapture(.confirm(observationReadBack), session: session, limit: 8)],
              "the window the technician opens is short")
        _ = machine.handle(.captureStarted(session: session))
        check(machine.state == .listening(.confirm(observationReadBack)), "listening for confirm")
        return (machine, session)
    }

    static func main() {
        claims()
        startGate()
        stopsAndReleases()
        cannotStartTwice()
        fillsOnlyTheDraft()
        lateResults()
        unavailable()
        voiceConfirmation()
        phrase()
        text()
        print("\(checks) dictation checks passed")
    }

    // MARK: One local microphone user at a time

    static func claims() {
        var claims = MicrophoneClaims()
        check(claims.holder == nil && claims.isFree(for: .bayMode) && claims.isFree(for: .dictation), "starts free")
        check(claims.claim(.dictation) && claims.holder == .dictation, "dictation takes it")
        check(claims.claim(.dictation), "the holder may claim again")
        check(!claims.isFree(for: .bayMode) && !claims.claim(.bayMode), "Bay Mode is refused while dictation listens")
        check(claims.holder == .dictation, "a refused claim changes nothing")
        claims.release(.bayMode)
        check(claims.holder == .dictation, "only the holder can release")
        claims.release(.dictation)
        check(claims.holder == nil, "released")
        check(claims.claim(.bayMode) && !claims.claim(.dictation), "dictation is refused while Bay Mode listens")
        claims.release(.dictation)
        check(claims.holder == .bayMode, "dictation cannot release Bay Mode's claim")
        claims.release(.bayMode)
        check(claims.claim(.dictation), "free again after Bay Mode releases")
    }

    // MARK: Start only in the foreground, on screen, with nobody else holding audio

    static func startGate() {
        var machine = DictationMachine()
        check(machine.handle(.startDraft(.observation)) == [] && machine.refusal == .notOnScreen, "fails closed at launch")
        _ = machine.handle(.screenAppeared)
        check(machine.handle(.startDraft(.observation)) == [] && machine.refusal == .notOnScreen,
              "on screen but not reported in the foreground: no capture")
        machine = DictationMachine()
        _ = machine.handle(.foreground)
        check(machine.handle(.startDraft(.observation)) == [] && machine.refusal == .notOnScreen,
              "foreground but not on the job screen: no capture")

        machine = ready()
        _ = machine.handle(.background)
        check(machine.handle(.startDraft(.summary)) == [] && machine.state == .idle, "no capture in the background")
        _ = machine.handle(.foreground)
        _ = machine.handle(.screenLeft)
        check(machine.handle(.startDraft(.summary)) == [] && machine.refusal == .notOnScreen, "no capture off the screen")

        machine = ready()
        _ = machine.handle(.callStarted)
        check(machine.handle(.startDraft(.observation)) == [] && machine.refusal == .callHoldsAudio,
              "never while a call or VoiceSessionController holds audio")
        _ = machine.handle(.callReleased)
        check(machine.state == .idle, "a released call does not start dictation by itself")
        check(machine.handle(.startDraft(.observation)).count == 1 && machine.refusal == nil, "after the call, a start works")

        machine = ready()
        _ = machine.handle(.bayModeHoldsAudio(true))
        check(machine.handle(.startDraft(.observation)) == [] && machine.refusal == .bayModeHoldsAudio,
              "never while Bay Mode is in standby, activating or in a call")
        _ = machine.handle(.bayModeHoldsAudio(false))
        check(machine.handle(.startDraft(.observation)).count == 1, "Bay Mode paused: a start works")

        // The audio owner may still refuse at the last moment (the shared microphone claim, a call taking audio).
        machine = ready()
        _ = machine.handle(.startDraft(.observation))
        let session = machine.session
        check(machine.handle(.refused(.bayModeHoldsAudio, session: session)) == [.stopCapture], "a refused start releases")
        check(machine.state == .idle && machine.refusal == .bayModeHoldsAudio && !machine.holdsMicrophone, "and says why")
        check(machine.handle(.captureStarted(session: session)) == [] && machine.state == .idle,
              "a capture that starts after the refusal is not adopted")
    }

    // MARK: Stops and releases at once

    static func stopsAndReleases() {
        let stops: [(DictationEvent, String)] = [
            (.background, "background"),
            (.screenLeft, "leaving the screen"),
            (.callStarted, "a call starting"),
            (.bayModeHoldsAudio(true), "Bay Mode activating"),
        ]
        for (event, name) in stops {
            var (machine, session) = dictating()
            check(machine.handle(event) == [.stopCapture], "\(name) stops and releases at once")
            check(machine.state == .idle && !machine.holdsMicrophone, "\(name): idle, no microphone")
            check(machine.handle(.heard("late words", settled: false, session: session)) == [], "\(name): late text dropped")

            // The same while the permission or the microphone is still starting.
            var starting = ready()
            _ = starting.handle(.startDraft(.summary))
            let pending = starting.session
            check(starting.handle(event) == [.stopCapture] && starting.state == .idle, "\(name) abandons a start")
            check(starting.handle(.captureStarted(session: pending)) == [] && starting.state == .idle,
                  "\(name): the abandoned start never listens")

            // And during finishing, so the last words cannot land after the stop.
            var finishing = dictating().0
            _ = finishing.handle(.stop)
            check(finishing.handle(event) == [.stopCapture] && finishing.state == .idle, "\(name) ends finishing")
        }

        // Time limit: the microphone is released at once; the last words still fill the draft.
        var (machine, session) = dictating()
        check(machine.handle(.timeLimit(session: session - 1)) == [], "an old session's limit does nothing")
        check(machine.handle(.timeLimit(session: session)) == [.finishCapture], "the time limit releases the microphone")
        check(machine.state == .finishing(.draft(.observation)) && !machine.holdsMicrophone, "finishing holds no microphone")
        check(machine.handle(.heard("rear pads", settled: true, session: session)) == [.fill(.observation, "rear pads")],
              "the last words fill the draft")
        check(machine.handle(.captureEnded(session: session)) == [.stopCapture] && machine.state == .idle, "then idle")

        // Done: the same graceful finish.
        (machine, session) = dictating(.summary)
        check(machine.handle(.stop) == [.finishCapture] && machine.state == .finishing(.draft(.summary)), "Done finishes")
        check(machine.handle(.stop) == [], "a second Done does nothing")

        // A stop while still starting abandons the start.
        machine = ready()
        _ = machine.handle(.startDraft(.observation))
        check(machine.handle(.stop) == [.stopCapture] && machine.state == .idle, "stop while starting")

        // A recognizer that ends by itself releases too.
        (machine, session) = dictating()
        check(machine.handle(.captureEnded(session: session)) == [.stopCapture] && machine.state == .idle, "ended by itself")

        // A capture failure: typing only, with the reason, and released.
        (machine, session) = dictating()
        check(machine.handle(.captureFailed(.failed("The microphone stopped."), session: session)) == [.stopCapture],
              "a failure releases")
        check(machine.state == .unavailable(.failed("The microphone stopped.")), "and shows the reason")

        // Stopping states never change what the machine knows about the screen.
        machine = dictating().0
        _ = machine.handle(.callStarted)
        _ = machine.handle(.callReleased)
        check(machine.state == .idle && !machine.holdsMicrophone, "a call never hands the microphone back by itself")
    }

    static func cannotStartTwice() {
        var (machine, session) = dictating()
        check(machine.handle(.startDraft(.observation)) == [] && machine.refusal == .alreadyListening, "no second start")
        check(machine.handle(.startDraft(.summary)) == [], "not for the other field either")
        check(machine.session == session, "the session is unchanged")
        _ = machine.handle(.stop)
        check(machine.handle(.startDraft(.observation)) == [], "not while finishing")
        var starting = ready()
        _ = starting.handle(.startDraft(.observation))
        check(starting.handle(.startDraft(.observation)) == [], "not while starting")
        check(starting.handle(.captureStarted(session: starting.session)) == [], "started")
        check(starting.handle(.captureStarted(session: starting.session)) == [], "a second start report changes nothing")
    }

    // MARK: Dictated text only fills the draft; speech while drafting confirms nothing

    static func fillsOnlyTheDraft() {
        var (machine, session) = dictating()
        check(machine.handle(.heard("rear pads", settled: false, session: session)) == [.fill(.observation, "rear pads")],
              "partial text fills the observation draft")
        check(machine.handle(.heard("confirm", settled: true, session: session)) == [.fill(.observation, "confirm")],
              "\"confirm\" while drafting is just text: nothing is confirmed or sent")
        _ = machine.handle(.readBackShown(observationReadBack))
        check(machine.state == .idle, "the read-back stops drafting")
        check(machine.handle(.heard("confirm", settled: true, session: session)) == [],
              "a drafting session's speech never reaches the read-back")
        // No drafting while a read-back is on screen, so draft speech can never meet a read-back.
        var reviewing = ready()
        _ = reviewing.handle(.readBackShown(observationReadBack))
        check(reviewing.handle(.startDraft(.observation)) == [] && reviewing.refusal == .reviewing,
              "no dictation into a draft while its read-back is shown")
        _ = reviewing.handle(.readBackHidden)
        check(reviewing.handle(.startDraft(.observation)).count == 1, "back to editing: dictation works")
        var summary = dictating(.summary)
        check(summary.0.handle(.heard("done", settled: false, session: summary.1)) == [.fill(.summary, "done")],
              "fills the field it was started for")
    }

    static func lateResults() {
        var (machine, session) = dictating()
        _ = machine.handle(.background)
        _ = machine.handle(.foreground)
        _ = machine.handle(.startDraft(.observation))
        let next = machine.session
        check(next != session, "a new start is a new session")
        check(machine.handle(.captureStarted(session: session)) == [], "an old start report is ignored")
        check(machine.handle(.captureStarted(session: next)) == [], "the new one is adopted")
        check(machine.handle(.heard("old", settled: false, session: session)) == [], "old text is ignored")
        check(machine.handle(.captureEnded(session: session)) == [] && machine.state == .listening(.draft(.observation)),
              "an old end does not stop the new session")
        check(machine.handle(.captureFailed(.noMicrophone, session: session)) == [], "an old failure is ignored")
        check(machine.handle(.refused(.callHoldsAudio, session: next)) == [], "a refusal only applies while starting")
    }

    // MARK: Typing fallback

    static func unavailable() {
        var machine = ready()
        _ = machine.handle(.availability(.onDeviceUnsupported))
        check(!machine.isAvailable && machine.unavailableReason == .onDeviceUnsupported, "unsupported: typing only")
        check(machine.handle(.startDraft(.observation)) == [], "no server recognition fallback: no capture at all")
        _ = machine.handle(.foreground)
        check(machine.state == .unavailable(.onDeviceUnsupported), "unsupported never changes")
        check(!DictationUnavailable.onDeviceUnsupported.mayChange, "unsupported is permanent")

        machine = ready()
        _ = machine.handle(.startDraft(.observation))
        check(machine.handle(.captureFailed(.speechDenied, session: machine.session)) == [.stopCapture], "denied releases")
        check(machine.state == .unavailable(.speechDenied) && machine.unavailableReason?.message.contains("Settings") == true,
              "denied shows the reason")
        _ = machine.handle(.foreground)
        check(machine.state == .idle, "returning from Settings checks again")
        _ = machine.handle(.availability(.microphoneDenied))
        check(machine.handle(.startDraft(.observation)).count == 1, "a denied permission may be asked again")

        var listening = dictating().0
        _ = listening.handle(.availability(.speechDenied))
        check(listening.state == .listening(.draft(.observation)), "an availability report never interrupts a capture")

        for reason in [DictationUnavailable.onDeviceUnsupported, .speechDenied, .microphoneDenied, .recognizerUnavailable,
                       .noMicrophone] {
            check(!reason.message.isEmpty && reason.message.lowercased().contains("type"), "every reason offers typing")
        }
    }

    // MARK: Voice confirmation only in its window

    static func voiceConfirmation() {
        var machine = ready()
        check(machine.handle(.openConfirmWindow) == [] && machine.refusal == .noReadBack, "no window without a read-back")
        _ = machine.handle(.readBackShown(observationReadBack))
        check(machine.state == .idle, "a read-back alone does not listen: the technician opens the window")

        var (window, session) = confirming()
        check(window.handle(.heard("confirm", settled: false, session: session)) == [], "a partial result is not enough")
        check(window.handle(.heard("confirm that", settled: true, session: session)) == [], "extra words do nothing")
        check(window.handle(.heard("send it", settled: true, session: session)) == [], "another phrase does nothing")
        check(window.handle(.heard("don't confirm", settled: true, session: session)) == [], "a negation does nothing")
        check(window.state == .listening(.confirm(observationReadBack)), "still listening after other speech")
        check(window.handle(.heard("Confirm.", settled: true, session: session)) == [.stopCapture, .confirm(observationReadBack)],
              "exactly \"confirm\" confirms that read-back and releases the microphone")
        check(window.state == .idle, "the window closes")
        check(window.handle(.heard("confirm", settled: true, session: session)) == [], "one confirmation per window")

        (window, session) = confirming()
        check(window.handle(.timeLimit(session: session)) == [.stopCapture] && window.state == .idle, "the window times out")
        check(window.handle(.heard("confirm", settled: true, session: session)) == [], "speech after the window does nothing")

        (window, session) = confirming()
        check(window.handle(.readBackHidden) == [.stopCapture], "the read-back leaving the screen closes the window")
        check(window.handle(.heard("confirm", settled: true, session: session)) == [], "and nothing is confirmed")
        check(window.handle(.openConfirmWindow) == [] && window.refusal == .noReadBack, "no window once it is gone")

        (window, session) = confirming()
        check(window.handle(.readBackShown(completionReadBack)) == [.stopCapture], "a different read-back closes the window")
        check(window.handle(.heard("confirm", settled: true, session: session)) == [], "the old window cannot confirm the new one")

        (window, session) = confirming()
        check(window.handle(.readBackShown(observationReadBack)) == [], "the same read-back keeps its window")
        check(window.handle(.stop) == [.stopCapture] && window.state == .idle, "Stop listening closes at once")

        for event in [DictationEvent.background, .screenLeft, .callStarted, .bayModeHoldsAudio(true)] {
            (window, session) = confirming()
            check(window.handle(event) == [.stopCapture], "the window closes when audio or the screen goes")
            check(window.handle(.heard("confirm", settled: true, session: session)) == [], "and confirms nothing")
        }

        (window, session) = confirming()
        check(window.handle(.startDraft(.observation)) == [], "no drafting while the window is open")
        check(window.handle(.openConfirmWindow) == [], "no second window")

        // A completion read-back is confirmed the same way.
        var completion = ready()
        _ = completion.handle(.readBackShown(completionReadBack))
        _ = completion.handle(.openConfirmWindow)
        let id = completion.session
        _ = completion.handle(.captureStarted(session: id))
        check(completion.handle(.heard("confirm", settled: true, session: id)) == [.stopCapture, .confirm(completionReadBack)],
              "completion confirmed by voice only in its window")

        // Starting but not yet listening: not a window yet.
        var opening = ready()
        _ = opening.handle(.readBackShown(observationReadBack))
        _ = opening.handle(.openConfirmWindow)
        check(opening.handle(.heard("confirm", settled: true, session: opening.session)) == [], "not before it listens")
    }

    static func phrase() {
        for yes in ["confirm", "Confirm", "CONFIRM.", " confirm! ", "confirm?"] {
            check(ConfirmPhrase.matches(yes), "\"\(yes)\" confirms")
        }
        for no in ["", "confirmed", "confirmation", "confirm it", "I confirm", "please confirm", "don't confirm",
                   "send it", "yes", "confirm confirm", "conform", "Hey CARVIS confirm"] {
            check(!ConfirmPhrase.matches(no), "\"\(no)\" does not confirm")
        }
    }

    static func text() {
        check(DictationText.merge(base: "", heard: "rear pads") == "rear pads", "empty draft")
        check(DictationText.merge(base: "Left side:", heard: "rear pads") == "Left side: rear pads", "appends with a space")
        check(DictationText.merge(base: "Left side: ", heard: " rear pads ") == "Left side: rear pads", "no double space")
        check(DictationText.merge(base: "typed", heard: "  ") == "typed", "nothing heard keeps the draft")
        check(DictationText.join("", "one") == "one" && DictationText.join("one", "two") == "one two", "segments join")
        check(DictationText.join("one", " ") == "one", "an empty segment adds nothing")
    }
}
