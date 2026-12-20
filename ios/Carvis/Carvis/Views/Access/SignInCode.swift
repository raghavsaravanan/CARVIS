import Foundation

/// The sign-in code field's rules, with no UI in them (tested in ios/Tests/DesignSystemTests.swift).
/// Supabase email codes are 6 digits (8 on some projects): the field shows six boxes and grows to eight when a
/// seventh digit arrives. Typing, pasting and Mail's autofill all pass through `sanitized`.
nonisolated enum SignInCode {
    static let shortLength = 6
    static let longLength = 8

    /// Digits only (ASCII), at most eight; spaces and dashes from a pasted "123 456" or "123-456" drop out.
    static func sanitized(_ text: String) -> String {
        String(text.filter { $0.isASCII && $0.isNumber }.prefix(longLength))
    }

    /// How many boxes to draw for what has been entered.
    static func boxes(for code: String) -> Int {
        code.count > shortLength ? longLength : shortLength
    }

    /// What to do after the code changed from `old` to `new`.
    enum Submit: Equatable {
        /// Not a whole code yet.
        case wait
        /// Eight digits, or a whole code arriving at once (paste, autofill): send it now.
        case now
        /// Six digits typed one at a time: send after a short pause, unless a seventh digit follows (an 8-digit code).
        case afterPause
    }

    static func submit(old: String, new: String) -> Submit {
        switch new.count {
        case longLength: return .now
        case shortLength: return new.count - old.count > 1 ? .now : .afterPause
        default: return .wait
        }
    }

    /// The pause before a typed six-digit code is sent, seconds.
    static let pause: Double = 0.6
}

/// The "Send a new code" countdown: a new email may be asked for 30 seconds after the last one.
nonisolated struct ResendClock: Equatable {
    static let wait: TimeInterval = 30
    let sentAt: Date

    func remaining(now: Date) -> Int {
        max(0, Int((Self.wait - now.timeIntervalSince(sentAt)).rounded(.up)))
    }

    func canResend(now: Date) -> Bool { remaining(now: now) == 0 }

    /// "0:27".
    static func label(_ seconds: Int) -> String {
        "\(seconds / 60):" + String(format: "%02d", seconds % 60)
    }
}
