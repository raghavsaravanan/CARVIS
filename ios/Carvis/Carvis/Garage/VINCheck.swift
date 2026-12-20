import Foundation

/// VIN arithmetic for the scanner and the field (critique R1): the 17-character shape and the ISO 3779 / 49 CFR 565
/// check digit (position 9). On-device only; the server still decodes and decides.
nonisolated enum VINCheck {
    /// Letter values of the check-digit calculation (I, O and Q never appear in a VIN).
    private static let values: [Character: Int] = [
        "A": 1, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6, "G": 7, "H": 8,
        "J": 1, "K": 2, "L": 3, "M": 4, "N": 5, "P": 7, "R": 9,
        "S": 2, "T": 3, "U": 4, "V": 5, "W": 6, "X": 7, "Y": 8, "Z": 9,
    ]
    private static let weights = [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2]

    /// 17 characters of A–Z and 0–9 without I, O and Q.
    static func isWellFormed(_ vin: String) -> Bool {
        vin.count == 17 && vin.allSatisfy { $0.isASCII && ($0.isNumber || $0.isUppercase) && !"IOQ".contains($0) }
    }

    /// The check digit a well-formed VIN should carry at position 9 ("0"–"9" or "X"), or nil when it is malformed.
    static func expectedCheckDigit(_ vin: String) -> Character? {
        guard isWellFormed(vin) else { return nil }
        var sum = 0
        for (index, character) in vin.enumerated() {
            let value = character.wholeNumberValue ?? values[character] ?? 0
            sum += value * weights[index]
        }
        let remainder = sum % 11
        return remainder == 10 ? "X" : Character(String(remainder))
    }

    /// The VIN is well formed and its position 9 matches the check digit.
    static func isValid(_ vin: String) -> Bool {
        guard let expected = expectedCheckDigit(vin) else { return false }
        return vin[vin.index(vin.startIndex, offsetBy: 8)] == expected
    }

    /// VIN candidates in a line of recognised text: runs of 17 VIN characters after removing spaces and dashes, with
    /// the usual OCR confusions repaired (O→0, I→1, Q→0, since none of those letters is ever in a VIN).
    static func candidates(in text: String) -> [String] {
        let cleaned = text.uppercased().map { character -> Character in
            switch character {
            case "O", "Q": "0"
            case "I": "1"
            default: character
            }
        }
        var runs: [String] = []
        var current = ""
        for character in cleaned {
            if character == " " || character == "-" { continue }
            if character.isASCII && (character.isNumber || character.isUppercase) {
                current.append(character)
            } else {
                if current.count >= 17 { runs.append(current) }
                current = ""
            }
        }
        if current.count >= 17 { runs.append(current) }
        var found: [String] = []
        for run in runs {
            let characters = Array(run)
            for start in 0...(characters.count - 17) {
                let candidate = String(characters[start..<(start + 17)])
                if isWellFormed(candidate) { found.append(candidate) }
            }
        }
        // A candidate whose check digit holds comes first.
        return found.sorted { isValid($0) && !isValid($1) }
    }
}

/// Decides when a scan has read a VIN. A candidate with a valid check digit locks at once; one without (VINs from
/// outside North America need not carry one) locks only after it has been read the same way three times, so a single
/// misread never fills the field. The technician always reviews the decode before anything is saved.
nonisolated struct VINScanReader: Equatable {
    static let stableReads = 3
    private(set) var locked: String?
    private var counts: [String: Int] = [:]

    /// Feeds one frame's recognised lines; returns the VIN once locked.
    @discardableResult
    mutating func read(_ lines: [String]) -> String? {
        guard locked == nil else { return locked }
        for line in lines {
            for candidate in VINCheck.candidates(in: line) {
                if VINCheck.isValid(candidate) {
                    locked = candidate
                    return candidate
                }
                counts[candidate, default: 0] += 1
                if counts[candidate, default: 0] >= Self.stableReads {
                    locked = candidate
                    return candidate
                }
            }
        }
        return nil
    }
}
