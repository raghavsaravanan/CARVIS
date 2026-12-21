#if canImport(CryptoKit)
import CryptoKit
import Foundation

/// The speech ticket primitives on Apple platforms (ADR-0013 M6; VC-3): SHA-256 and Ed25519 (`Curve25519.Signing`).
/// The rules that use them are in `ApprovedSpeech.swift`.
nonisolated struct CryptoKitSpeechCrypto: SpeechCrypto {
    func sha256Hex(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    func isValidSignature(_ signature: Data, of message: Data, publicKey: Data) -> Bool {
        guard let key = try? Curve25519.Signing.PublicKey(rawRepresentation: publicKey) else { return false }
        return key.isValidSignature(signature, for: message)
    }
}

/// The key that verifies speech tickets. A release build verifies only with the key bundled in Info.plist
/// (`CarvisSpeechPublicKey`, base64url of the raw 32-byte Ed25519 public key); a development build without one trusts
/// the key that its authenticated voice session start returned. Without a key no ticket is spoken (only bundled phrases).
nonisolated enum SpeechKeyPolicy {
    static let infoKey = "CarvisSpeechPublicKey"

    static func key(bundled: String?, served: Data?) -> Data? {
        if let bundled = bundled?.trimmingCharacters(in: .whitespacesAndNewlines), !bundled.isEmpty {
            return SpeechTicketVerifier.base64url(bundled)
        }
        #if DEBUG
        return served
        #else
        return nil
        #endif
    }
}
#endif
