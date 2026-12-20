import Foundation

// On-device voice drafting for the job journey (roadmap 15, M4-9b; ADR-0012 "Voice-first drafts"). The rules only, with
// no audio, Speech or UI, so they are tested with `swiftc` (ios/Tests/DictationTests.swift). `DictationController`
// reports what happened and carries out the effects; `DictationRecognizer` is the only part that touches audio.
//
// Guarantees:
// - capture starts only on the job screen, in the foreground, when no call holds the audio and Bay Mode is not
//   listening, activating or in a call; never twice;
// - the background, leaving the screen, a call starting, Bay Mode taking the audio and the time limit stop it and
//   release the microphone at once; nothing restarts it except the technician;
// - dictated text only fills the local draft field; it is never stored or sent from here. A draft is stored only by the
//   job screen's confirmation, after the exact read-back;
// - a voice confirmation counts only inside a window the technician opened on the read-back that is on screen, only
//   when the settled utterance is exactly "confirm", and only for that read-back. Speech while drafting confirms
//   nothing.

/// Which draft field dictation fills.
nonisolated enum DictationTarget: Equatable, Sendable {
    case observation
    case summary
}

/// The read-back a voice confirmation is for: what is on screen, exactly as it would be stored.
nonisolated struct DictationReadBack: Equatable, Sendable {
    enum Kind: Equatable, Sendable { case observation, completion }
    let kind: Kind
    /// The text read back; nil for a completion without a summary.
    let text: String?
}

nonisolated enum DictationPurpose: Equatable, Sendable {
    /// Speech fills this draft field.
    case draft(DictationTarget)
    /// A short window that listens only for the confirm phrase on this read-back.
    case confirm(DictationReadBack)

    /// Seconds before the capture stops by itself.
    var limit: Double {
        switch self {
        case .draft: DictationMachine.draftLimit
        case .confirm: DictationMachine.confirmWindow
        }
    }
}

/// Why voice drafting cannot be used. Typing is always available instead.
nonisolated enum DictationUnavailable: Equatable, Sendable {
    case onDeviceUnsupported
    case speechDenied
    case microphoneDenied
    case recognizerUnavailable
    case noMicrophone
    case failed(String)

    var message: String {
        switch self {
        case .onDeviceUnsupported: "This iPhone can't recognize speech on the device, so voice drafting is off. Type instead."
        case .speechDenied: "Allow speech recognition for CARVIS in Settings to dictate, or type instead."
        case .microphoneDenied: "Allow microphone access for CARVIS in Settings to dictate, or type instead."
        case .recognizerUnavailable: "On-device speech recognition isn't available right now. Type instead, or try again."
        case .noMicrophone: "No microphone is available. Type instead."
        case .failed(let reason): reason
        }
    }

    /// False only where this iPhone can never dictate; everything else may change (Settings, a reconnected microphone).
    var mayChange: Bool { self != .onDeviceUnsupported }
}

/// Why a start did not happen this time. The state stays idle and the reason is shown.
nonisolated enum DictationRefusal: Equatable, Sendable {
    case notOnScreen
    case callHoldsAudio
    case bayModeHoldsAudio
    case alreadyListening
    case noReadBack
    /// A read-back is on screen: confirm it or go back to edit first.
    case reviewing

    var message: String {
        switch self {
        case .notOnScreen: "Dictation works only while this job is on screen."
        case .callHoldsAudio: "A call is using the microphone. Dictate after it ends, or type."
        case .bayModeHoldsAudio: "Bay Mode is using the microphone. Pause Bay Mode to dictate, or type."
        case .alreadyListening: "Already listening."
        case .noReadBack: "Voice confirmation works only while the read-back is on screen."
        case .reviewing: "Confirm this read-back or go back to edit before dictating."
        }
    }
}

nonisolated enum DictationState: Equatable, Sendable {
    case idle
    /// Permission prompts and the microphone are starting.
    case requestingPermission(DictationPurpose)
    /// The microphone is captured and recognized on the device.
    case listening(DictationPurpose)
    /// The microphone is already released; the last recognized words are still arriving.
    case finishing(DictationPurpose)
    /// Typing only, with the reason shown.
    case unavailable(DictationUnavailable)
}

nonisolated enum DictationEvent: Equatable, Sendable {
    case foreground
    case background
    /// The job screen is shown (with the read-back on it, if any) or left (another screen, another tab, sign-out).
    case screenAppeared(DictationReadBack?)
    case screenLeft
    /// A call or `VoiceSessionController` holds the audio, or is about to take it.
    case callStarted
    case callReleased
    /// Bay Mode is in standby, activating, waiting or in a call.
    case bayModeHoldsAudio(Bool)
    /// A read-back is on screen (or gone). Only its own confirmation window can confirm it.
    case readBackShown(DictationReadBack)
    case readBackHidden
    /// "Dictate" on a draft field.
    case startDraft(DictationTarget)
    /// "Confirm by voice" on the read-back.
    case openConfirmWindow
    /// "Done" or "Stop listening".
    case stop
    /// Known before any start (for example at launch): this iPhone cannot dictate now.
    case availability(DictationUnavailable)
    case captureStarted(session: Int)
    case captureFailed(DictationUnavailable, session: Int)
    /// The start was refused by the audio's current owner.
    case refused(DictationRefusal, session: Int)
    /// Recognized text for the session so far. `settled` after a pause in speech or at the end.
    case heard(String, settled: Bool, session: Int)
    case timeLimit(session: Int)
    /// The recognizer delivered its last words (or gave up).
    case captureEnded(session: Int)
}

nonisolated enum DictationEffect: Equatable, Sendable {
    /// Request permission if needed, then capture on the device only.
    case startCapture(DictationPurpose, session: Int, limit: Double)
    /// Immediately: cancel recognition, stop the microphone and release it.
    case stopCapture
    /// Stop the microphone now and release it; let the recognizer deliver its last words.
    case finishCapture
    /// Replace this session's dictated text in the draft field.
    case fill(DictationTarget, String)
    /// The technician said the confirm phrase on this read-back.
    case confirm(DictationReadBack)
}

nonisolated struct DictationMachine: Equatable, Sendable {
    static let draftLimit = 60.0
    static let confirmWindow = 8.0

    private(set) var state: DictationState = .idle
    /// Fails closed: nothing captures until the app reports the foreground and the screen.
    private(set) var isForeground = false
    private(set) var onScreen = false
    private(set) var callActive = false
    private(set) var bayModeActive = false
    private(set) var readBack: DictationReadBack?
    /// Why the last start did not happen; cleared by the next start.
    private(set) var refusal: DictationRefusal?
    /// Each start moves to a new session; results are taken only for the current session while it captures, so a late
    /// result from a stopped one is ignored.
    private(set) var session = 0

    var purpose: DictationPurpose? {
        switch state {
        case .requestingPermission(let purpose), .listening(let purpose), .finishing(let purpose): purpose
        case .idle, .unavailable: nil
        }
    }

    /// The microphone may be in use (starting or listening). Finishing has already released it.
    var holdsMicrophone: Bool {
        switch state {
        case .requestingPermission, .listening: true
        case .idle, .finishing, .unavailable: false
        }
    }

    var isAvailable: Bool { if case .unavailable = state { false } else { true } }

    var unavailableReason: DictationUnavailable? { if case .unavailable(let reason) = state { reason } else { nil } }

    /// What stops a start right now, if anything.
    var blocker: DictationRefusal? {
        if !isForeground || !onScreen { return .notOnScreen }
        if callActive { return .callHoldsAudio }
        if bayModeActive { return .bayModeHoldsAudio }
        return nil
    }

    mutating func handle(_ event: DictationEvent) -> [DictationEffect] {
        switch event {
        case .foreground:
            isForeground = true
            // Settings may have changed while CARVIS was away; the next start checks again.
            if case .unavailable(let reason) = state, reason.mayChange { state = .idle }
            return []

        case .background:
            isForeground = false
            return halt()

        case .screenAppeared(let shown):
            onScreen = true
            // Leaving forgot the read-back; one still on screen when the technician returns may be confirmed again.
            readBack = shown
            return []

        case .screenLeft:
            onScreen = false
            readBack = nil
            return halt()

        case .callStarted:
            callActive = true
            return halt()

        case .callReleased:
            // Never resumes by itself: the technician starts again.
            callActive = false
            return []

        case .bayModeHoldsAudio(let active):
            bayModeActive = active
            return active ? halt() : []

        case .readBackShown(let shown):
            readBack = shown
            switch purpose {
            case .draft?:
                // The draft is being reviewed: drafting stops, so speech can only reach the confirmation window.
                return halt()
            case .confirm(let open)?:
                return open == shown ? [] : halt()
            case nil:
                return []
            }

        case .readBackHidden:
            readBack = nil
            if case .confirm? = purpose { return halt() }
            return []

        case .startDraft(let target):
            // Not while a read-back is on screen: there, speech can only reach the confirmation window.
            guard readBack == nil else {
                refusal = .reviewing
                return []
            }
            return begin(.draft(target))

        case .openConfirmWindow:
            guard let readBack else {
                refusal = .noReadBack
                return []
            }
            return begin(.confirm(readBack))

        case .stop:
            switch state {
            case .listening(.draft(let target)):
                state = .finishing(.draft(target))
                return [.finishCapture]
            case .requestingPermission, .listening:
                return halt()
            case .idle, .finishing, .unavailable:
                return []
            }

        case .availability(let reason):
            switch state {
            case .idle, .unavailable:
                state = .unavailable(reason)
            default:
                break
            }
            return []

        case .captureStarted(let started):
            guard started == session, case .requestingPermission(let purpose) = state else { return [] }
            state = .listening(purpose)
            return []

        case .captureFailed(let reason, let failed):
            guard failed == session, holdsMicrophone else { return [] }
            state = .unavailable(reason)
            return [.stopCapture]

        case .refused(let reason, let refused):
            guard refused == session, case .requestingPermission = state else { return [] }
            state = .idle
            refusal = reason
            return [.stopCapture]

        case .heard(let text, let settled, let heard):
            guard heard == session else { return [] }
            switch state {
            case .listening(.draft(let target)), .finishing(.draft(let target)):
                return [.fill(target, text)]
            case .listening(.confirm(let open)):
                // Only a settled, exact "confirm", on the read-back still on screen, with nothing else holding audio.
                guard settled, open == readBack, blocker == nil, ConfirmPhrase.matches(text) else { return [] }
                state = .idle
                return [.stopCapture, .confirm(open)]
            default:
                return []
            }

        case .timeLimit(let timed):
            guard timed == session else { return [] }
            switch state {
            case .listening(.draft(let target)):
                state = .finishing(.draft(target))
                return [.finishCapture]
            case .requestingPermission, .listening:
                return halt()
            default:
                return []
            }

        case .captureEnded(let ended):
            guard ended == session else { return [] }
            switch state {
            case .requestingPermission, .listening, .finishing:
                return halt()
            default:
                return []
            }
        }
    }

    private mutating func begin(_ purpose: DictationPurpose) -> [DictationEffect] {
        refusal = nil
        switch state {
        case .idle:
            break
        case .unavailable(let reason):
            guard reason.mayChange else { return [] }
        case .requestingPermission, .listening, .finishing:
            refusal = .alreadyListening
            return []
        }
        if let blocker {
            refusal = blocker
            return []
        }
        session += 1
        state = .requestingPermission(purpose)
        return [.startCapture(purpose, session: session, limit: purpose.limit)]
    }

    /// Stops at once from any capturing state.
    private mutating func halt() -> [DictationEffect] {
        switch state {
        case .requestingPermission, .listening, .finishing:
            state = .idle
            return [.stopCapture]
        case .idle, .unavailable:
            return []
        }
    }
}

/// The only phrase that confirms: "confirm", alone. Case and punctuation are ignored; any other word, before or after,
/// means it is not a confirmation.
nonisolated enum ConfirmPhrase {
    static let phrase = "confirm"

    static func matches(_ text: String) -> Bool {
        let words = text.lowercased().split { !$0.isLetter && !$0.isNumber }
        return words.count == 1 && words[0] == phrase
    }
}

nonisolated enum DictationText {
    /// The draft field while dictating: what was there before, then this session's words.
    static func merge(base: String, heard: String) -> String {
        let spoken = heard.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !spoken.isEmpty else { return base }
        let before = base.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !before.isEmpty else { return spoken }
        return base.last?.isWhitespace == true ? base + spoken : base + " " + spoken
    }

    /// Joins recognizer segments of one session (the recognizer may finish a segment after a pause).
    static func join(_ committed: String, _ next: String) -> String {
        let next = next.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !next.isEmpty else { return committed }
        return committed.isEmpty ? next : committed + " " + next
    }
}
