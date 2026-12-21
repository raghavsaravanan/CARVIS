import Foundation

/// Test support for speech tickets (VC-3), compiled into VoiceTurnTests and VoiceSessionTests (see ci.yml).
///
/// `TestSpeechCrypto` uses a real SHA-256 (written here in pure Swift, so it runs on Linux, where CryptoKit is absent)
/// and a stand-in signature: 64 bytes, `SHA-256(key ‖ message) ‖ SHA-256(message ‖ key)`. It is not Ed25519; it lets the
/// verifier's rules (binding, expiry, replay, hashes, forgery by another key or an altered payload) run anywhere. The
/// real Ed25519 path is `CryptoKitSpeechCrypto`, checked against a server-signed ticket on Apple platforms
/// (`VoiceTurnTests.cryptoKitInterop`).
nonisolated enum SHA256Test {
    private static let k: [UInt32] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01,
        0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc,
        0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,
        0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
        0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08,
        0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
        0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2]

    static func digest(_ data: Data) -> [UInt8] {
        var h: [UInt32] = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19]
        var bytes = [UInt8](data)
        let bits = UInt64(bytes.count) * 8
        bytes.append(0x80)
        while bytes.count % 64 != 56 { bytes.append(0) }
        for shift in stride(from: 56, through: 0, by: -8) { bytes.append(UInt8((bits >> UInt64(shift)) & 0xff)) }
        func rotr(_ x: UInt32, _ n: UInt32) -> UInt32 { (x >> n) | (x << (32 - n)) }
        for chunk in stride(from: 0, to: bytes.count, by: 64) {
            var w = [UInt32](repeating: 0, count: 64)
            for i in 0..<16 {
                let j = chunk + i * 4
                w[i] = UInt32(bytes[j]) << 24 | UInt32(bytes[j + 1]) << 16 | UInt32(bytes[j + 2]) << 8 | UInt32(bytes[j + 3])
            }
            for i in 16..<64 {
                let s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3)
                let s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10)
                w[i] = w[i - 16] &+ s0 &+ w[i - 7] &+ s1
            }
            var (a, b, c, d, e, f, g, hh) = (h[0], h[1], h[2], h[3], h[4], h[5], h[6], h[7])
            for i in 0..<64 {
                let s1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)
                let t1 = hh &+ s1 &+ ((e & f) ^ (~e & g)) &+ k[i] &+ w[i]
                let s0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)
                let t2 = s0 &+ ((a & b) ^ (a & c) ^ (b & c))
                (hh, g, f, e, d, c, b, a) = (g, f, e, d &+ t1, c, b, a, t1 &+ t2)
            }
            for (i, v) in [a, b, c, d, e, f, g, hh].enumerated() { h[i] = h[i] &+ v }
        }
        return h.flatMap { v in [24, 16, 8, 0].map { UInt8((v >> UInt32($0)) & 0xff) } }
    }

    static func hex(_ data: Data) -> String { digest(data).map { String(format: "%02x", $0) }.joined() }
}

nonisolated struct TestSpeechCrypto: SpeechCrypto {
    func sha256Hex(_ data: Data) -> String { SHA256Test.hex(data) }

    func isValidSignature(_ signature: Data, of message: Data, publicKey: Data) -> Bool {
        signature == Self.sign(message, key: publicKey)
    }

    static func sign(_ message: Data, key: Data) -> Data {
        Data(SHA256Test.digest(key + message) + SHA256Test.digest(message + key))
    }
}

/// Mints tickets the way `backend/voice/tickets.py` does (with the stand-in signature).
nonisolated enum TestTickets {
    static let now: Double = 1_900_000_000
    static let key = Data(repeating: 7, count: 32)
    static let otherKey = Data(repeating: 9, count: 32)
    static let user = "0b5f0a5e-1111-4c4c-9a9a-000000000001"
    static let session = "5e551011-2222-4c4c-9a9a-000000000002"
    static let generation = 4

    static func b64url(_ data: Data) -> String {
        data.base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    static func json(_ value: Any?) -> String {
        switch value {
        case nil: return "null"
        case let s as String: return "\"\(s)\""
        case let b as Bool: return b ? "true" : "false"
        case let i as Int: return String(i)
        case let a as [Any]: return "[" + a.map(json).joined(separator: ",") + "]"
        default: return "null"
        }
    }

    struct Fields {
        var v = 1
        var kind = "answer"
        var status = "answered"
        var user = TestTickets.user
        var session = TestTickets.session
        var generation = TestTickets.generation
        var turn: String?
        var utterance: String
        var spokenSHA256: String
        var segments: [[Any]]
        var iat = Int(TestTickets.now)
        var exp = Int(TestTickets.now) + 60
        var nonce = UUID().uuidString
    }

    /// The fields of a valid ticket for `segments`, `turn` and the utterance `key`.
    static func fields(segments: [SpeechSegment], turn: String?, key: String, status: String = "answered") -> Fields {
        let joined = segments.map(\.spoken).joined(separator: " ")
        let signed: [[Any]] = segments.map { [wire($0.kind), $0.values, SHA256Test.hex(Data($0.spoken.utf8))] }
        return Fields(kind: turn == nil ? "refusal" : "answer", status: status, turn: turn,
                      utterance: SHA256Test.hex(Data(key.utf8)), spokenSHA256: SHA256Test.hex(Data(joined.utf8)),
                      segments: signed)
    }

    static func wire(_ kind: SegmentKind) -> String {
        switch kind {
        case .statement: "statement"
        case .condition: "condition"
        case .warning: "warning"
        case .caution: "caution"
        }
    }

    static func ticket(_ f: Fields, signingKey: Data = TestTickets.key) -> String {
        let body = "{" + [("conversation", json("c1")), ("exp", json(f.exp)), ("generation", json(f.generation)),
                          ("iat", json(f.iat)), ("kid", json("k")), ("kind", json(f.kind)), ("nonce", json(f.nonce)),
                          ("segments", json(f.segments)), ("session", json(f.session)), ("spoken_form", json("carvis-spoken-1")),
                          ("spoken_sha256", json(f.spokenSHA256)), ("status", json(f.status)), ("turn", json(f.turn)),
                          ("user", json(f.user)), ("utterance", json(f.utterance)), ("v", json(f.v))]
            .map { "\"\($0.0)\":\($0.1)" }.joined(separator: ",") + "}"
        let data = Data(body.utf8)
        return b64url(data) + "." + b64url(TestSpeechCrypto.sign(data, key: signingKey))
    }

    static func speech(_ segments: [SpeechSegment], ticket: String?) -> VoiceSpeech {
        VoiceSpeech(ticket: ticket, spokenText: segments.map(\.spoken).joined(separator: " "), spokenForm: "carvis-spoken-1",
                    segments: segments)
    }

    static func trust(key: String, publicKey: Data? = TestTickets.key, user: String? = TestTickets.user) -> SpeechTrust {
        SpeechTrust(publicKey: publicKey, userID: user, sessionID: session, generation: generation, utteranceKey: key)
    }

    static func segments(_ texts: [String], kinds: [SegmentKind]? = nil, values: [Bool]? = nil) -> [SpeechSegment] {
        texts.enumerated().map { i, text in
            SpeechSegment(spoken: text, kind: kinds?[i] ?? .statement, values: values?[i] ?? false)
        }
    }
}
