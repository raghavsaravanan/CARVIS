import Foundation

/// swiftc SignInCode.swift CarvisIcon.swift ShellTabs.swift (plus the dial files ShellTabs needs) this file
/// The design system's pure rules: the sign-in code field, the resend clock, how people and vocabulary are shown,
/// the tab re-tap rule and the icon set.
@main
struct DesignSystemTests {
    static func main() {
        var checks = 0
        func check(_ value: Bool, _ description: String) {
            precondition(value, description)
            checks += 1
        }

        // The code field keeps digits only, at most eight; pasted spacing and dashes drop out.
        check(SignInCode.sanitized("123 456") == "123456", "spaces drop out")
        check(SignInCode.sanitized("123-456") == "123456", "dashes drop out")
        check(SignInCode.sanitized("12a3") == "123", "letters drop out")
        check(SignInCode.sanitized("١٢٣") == "", "only ASCII digits count")
        check(SignInCode.sanitized("1234567890") == "12345678", "at most eight digits")
        check(SignInCode.boxes(for: "") == 6, "six boxes to start")
        check(SignInCode.boxes(for: "123456") == 6, "six digits keep six boxes")
        check(SignInCode.boxes(for: "1234567") == 8, "a seventh digit grows to eight boxes")

        // Auto-submit: a whole code at once is sent now; six typed digits wait a moment for a possible seventh.
        check(SignInCode.submit(old: "", new: "12345") == .wait, "five digits wait")
        check(SignInCode.submit(old: "12345", new: "123456") == .afterPause, "a typed sixth digit pauses")
        check(SignInCode.submit(old: "", new: "123456") == .now, "a pasted six-digit code is sent now")
        check(SignInCode.submit(old: "1234567", new: "12345678") == .now, "eight digits are sent now")
        check(SignInCode.submit(old: "123456", new: "1234567") == .wait, "seven digits wait")
        check(SignInCode.pause > 0 && SignInCode.pause < 1.5, "the pause is short")

        // The resend countdown.
        let sent = Date(timeIntervalSince1970: 1_000)
        let clock = ResendClock(sentAt: sent)
        check(clock.remaining(now: sent) == 30, "thirty seconds at the start")
        check(clock.remaining(now: sent.addingTimeInterval(2.5)) == 28, "rounds up")
        check(!clock.canResend(now: sent.addingTimeInterval(29)), "not before thirty seconds")
        check(clock.canResend(now: sent.addingTimeInterval(30)), "after thirty seconds")
        check(clock.remaining(now: sent.addingTimeInterval(90)) == 0, "never negative")
        check(ResendClock.label(27) == "0:27", "label 0:27")
        check(ResendClock.label(5) == "0:05", "label pads seconds")

        // People are shown by name, else a tidy email local part; a name is never invented.
        check(PersonName.display(name: "Dana Ortiz", email: "x@y") == "Dana Ortiz", "the display name wins")
        check(PersonName.display(name: "  ", email: "alex.kim@shop.example") == "Alex Kim", "blank name uses email")
        check(PersonName.display(name: nil, email: "tech42@shop.example") == "tech42", "non-word local part as is")
        check(PersonName.display(name: nil, email: nil) == "", "nothing to show")
        check(PersonName.initials("Dana Ortiz") == "DO", "two initials")
        check(PersonName.initials("Riley") == "R", "one initial")
        check(PersonName.initials(nil) == "·", "a dot when empty")

        // Vocabulary keys read as words; readable text passes through.
        check(VocabularyWords.title("simmotors") == "SimMotors", "known make")
        check(VocabularyWords.title("sim_one") == "Sim One", "snake case to words")
        check(VocabularyWords.title("Sim One") == "Sim One", "readable text unchanged")
        check(VocabularyWords.title("2.0 L") == "2.0 L", "values unchanged")

        // Re-tapping the selected tab pops to its root; another tab is selected.
        check(ShellTab.tap(.garage, selected: .workspace) == .select(.garage), "another tab selects")
        check(ShellTab.tap(.history, selected: .history) == .reselect(.history), "the selected tab reselects")
        for tab in ShellTab.allCases {
            check(ShellTab.tap(tab, selected: tab) == .reselect(tab), "reselect \(tab)")
            check(!tab.systemImage.isEmpty, "every tab has a glyph: \(tab)")
        }

        // The icon set: no symbol name repeats for two meanings, and each is spelled as an SF Symbol name.
        check(Set(CarvisIcon.all).count == CarvisIcon.all.count, "icon names are distinct")
        for name in CarvisIcon.all {
            check(name.allSatisfy { $0.isLetter || $0.isNumber || $0 == "." }, "symbol characters only: \(name)")
        }

        print("Design system checks passed: \(checks)")
    }
}
