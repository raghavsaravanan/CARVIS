import Foundation

/// swiftc WorkspaceMemory.swift VINCheck.swift MicLevel.swift DialFlightMath.swift this file. The doing-less-by-hand
/// logic of fix pass B: the remembered workspace, the VIN check digit and scan reader, the dictation Dial's microphone
/// envelope (70 ms attack, 180 ms release), and the mini bar's predicted orb.
@main
struct LessManualTests {
    static func main() {
        var checks = 0
        func check(_ value: Bool, _ description: String) {
            precondition(value, description)
            checks += 1
        }
        func near(_ a: Double, _ b: Double, _ tolerance: Double = 0.01) -> Bool { abs(a - b) <= tolerance }

        // MARK: The remembered workspace

        check(WorkspaceMemory.key(userID: "u1") == "carvis.lastWorkspace.u1", "per user")
        check(WorkspaceMemory.opening(current: nil, remembered: "w2", listed: ["w1", "w2"]) == "w2",
              "sign-in opens the last workspace without the picker")
        check(WorkspaceMemory.opening(current: "w1", remembered: "w2", listed: ["w1", "w2"]) == "w1",
              "a restart keeps this session's choice")
        check(WorkspaceMemory.opening(current: nil, remembered: "gone", listed: ["w1", "w2"]) == nil,
              "a workspace no longer listed is never opened: the picker shows")
        check(WorkspaceMemory.opening(current: "gone", remembered: "w2", listed: ["w1", "w2"]) == "w2",
              "a stale selection falls back to the remembered one")
        check(WorkspaceMemory.opening(current: nil, remembered: nil, listed: ["only"]) == "only", "the only workspace opens")
        check(WorkspaceMemory.opening(current: nil, remembered: nil, listed: ["w1", "w2"]) == nil, "first time with two: the picker")
        check(WorkspaceMemory.opening(current: nil, remembered: "w1", listed: []) == nil, "no memberships: nothing opens")

        // MARK: The VIN check digit

        check(VINCheck.isValid("1M8GDM9AXKP042788"), "the reference VIN (check digit X)")
        check(VINCheck.expectedCheckDigit("1M8GDM9AXKP042788") == "X", "remainder 10 is X")
        check(VINCheck.isValid("SMLAB9Z807X6W5V4U"), "the lab fixture VIN")
        check(!VINCheck.isValid("SMLAB9Z8Y7X6W5V4U"), "a wrong position 9 fails")
        check(!VINCheck.isValid("1M8GDM9AXKP04278"), "16 characters")
        check(!VINCheck.isWellFormed("1M8GDM9AXKP04278O"), "O is never in a VIN")
        check(VINCheck.expectedCheckDigit("1HGCM82633A00435") == nil, "malformed has no check digit")
        check(VINCheck.isValid("11111111111111111"), "all ones carries check digit 1")

        // MARK: Reading a VIN from text

        check(VINCheck.candidates(in: "VIN: 1M8GDM9AXKP042788") == ["1M8GDM9AXKP042788"], "a label and a colon")
        check(VINCheck.candidates(in: "1M8 GDM9AX KP0-42788").first == "1M8GDM9AXKP042788", "spaces and dashes")
        check(VINCheck.candidates(in: "1M8GDM9AXKPO42788").first == "1M8GDM9AXKP042788", "O read as 0")
        check(VINCheck.candidates(in: "SMLAB9Z8I7X6W5V4U").first == "SMLAB9Z817X6W5V4U", "I read as 1")
        check(VINCheck.candidates(in: "MADE IN SIMLAND").isEmpty, "no VIN in a sentence")
        check(VINCheck.candidates(in: "X1M8GDM9AXKP042788").first == "1M8GDM9AXKP042788",
              "in a longer run, the window with a valid check digit comes first")

        var reader = VINScanReader()
        check(reader.read(["SMLAB9Z8O7X6W5V4"]) == nil, "16 characters: nothing")
        check(reader.read(["VIN 1M8GDM9AXKP042788"]) == "1M8GDM9AXKP042788", "a valid check digit locks at once")
        check(reader.read(["SMLAB9Z807X6W5V4U"]) == "1M8GDM9AXKP042788", "locked stays locked")
        var foreign = VINScanReader()
        check(foreign.read(["WVWZZZ1JZXW000001"]) == nil, "no check digit: not on one read")
        check(foreign.read(["WVWZZZ1JZXW000001"]) == nil, "nor two")
        check(foreign.read(["WVWZZZ1JZXW000001"]) == "WVWZZZ1JZXW000001", "three identical reads lock it")
        var noisy = VINScanReader()
        _ = noisy.read(["WVWZZZ1JZXW000001"]); _ = noisy.read(["WVWZZZ1JZXW000007"])
        check(noisy.read(["WVWZZZ1JZXW000003"]) == nil, "three different misreads never lock")

        // MARK: The microphone envelope

        check(MicLevel.level(rms: 0) == 0, "silence")
        check(MicLevel.level(rms: pow(10, -60.0 / 20)) == 0, "below the floor is zero")
        check(MicLevel.level(rms: 1) == 1, "full scale is one")
        check(near(MicLevel.level(rms: pow(10, -32.5 / 20)), 0.5), "midway in decibels is a half")
        let loud: [Float] = Array(repeating: 0.5, count: 512) + Array(repeating: -0.5, count: 512)
        let rms = loud.withUnsafeBufferPointer { MicLevel.rms($0) }
        check(near(rms, 0.5, 0.0001), "RMS of a square wave")
        check([Float]().withUnsafeBufferPointer { MicLevel.rms($0) } == 0, "an empty buffer")

        var envelope = MicEnvelope()
        envelope.follow(1, dt: MicEnvelope.attack)
        check(near(envelope.value, 1 - exp(-1)), "one attack time constant reaches 63%")
        var rising = MicEnvelope()
        for _ in 0..<7 { rising.follow(1, dt: 0.01) }
        check(near(rising.value, 1 - exp(-1), 0.001), "the same in 10 ms frames")
        var falling = MicEnvelope()
        falling.follow(1, dt: 10)
        falling.follow(0, dt: MicEnvelope.release)
        check(near(falling.value, exp(-1)), "one release time constant falls to 37%")
        check(MicEnvelope.release > MicEnvelope.attack, "fast attack, slower release")
        var held = MicEnvelope()
        check(held.follow(1, dt: 0) == 0, "no time, no change")

        let meter = MicLevelMeter()
        let start = Date(timeIntervalSinceReferenceDate: 1000)
        check(meter.level(at: start) == 0, "nothing heard")
        meter.push(level: 0.8, at: start)
        let after = meter.level(at: start.addingTimeInterval(0.07))
        check(near(after, 0.8 * (1 - exp(-1)), 0.02), "rises with the attack: 63% after 70 ms")
        let next = meter.level(at: start.addingTimeInterval(0.14))
        check(near(next, 0.8 * (1 - exp(-2)), 0.02), "86% after 140 ms")
        let stale = meter.level(at: start.addingTimeInterval(1.0))
        check(stale < next, "an input older than a quarter second decays to silence")
        meter.reset()
        check(meter.level(at: start.addingTimeInterval(2)) == 0, "reset")

        // MARK: The mini bar's orb

        let screen = CGRect(x: 0, y: 0, width: 402, height: 874)
        let orb = DialFlightMath.predictedOrb(in: screen)
        check(orb.width == 40 && orb.height == 40, "the orb is the glyph size")
        check(orb.minX < screen.midX && orb.maxY < screen.maxY - 84, "left, above the tab bar")

        print("Less manual: workspace memory, VIN, scan reader, mic envelope and orb checks passed: \(checks)")
    }
}
