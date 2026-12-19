import AuthenticationServices
import CryptoKit
import SwiftUI

/// The native Sign in with Apple button. Apple receives the SHA-256 of a fresh nonce; the issuer receives
/// the identity token and the raw nonce, and checks one against the other. Shown only when the build sets
/// `CarvisSignInWithApple` (it needs the Apple Developer Program capability and the issuer's Apple provider).
struct AppleSignInButton: View {
    let store: SessionStore
    @State private var nonce = ""

    var body: some View {
        SignInWithAppleButton(.continue) { request in
            nonce = Self.randomNonce()
            request.requestedScopes = [.email]
            request.nonce = Self.sha256(nonce)
        } onCompletion: { result in
            if case .failure(let error) = result {
                if (error as? ASAuthorizationError)?.code != .canceled { store.appleSignInFailed() }
                return
            }
            guard case .success(let authorization) = result,
                  let credential = authorization.credential as? ASAuthorizationAppleIDCredential,
                  let data = credential.identityToken, let token = String(data: data, encoding: .utf8) else {
                store.appleSignInFailed()
                return
            }
            let raw = nonce
            Task { await store.signInWithApple(idToken: token, rawNonce: raw) }
        }
        .signInWithAppleButtonStyle(.black)
        .frame(height: CarvisMetrics.control)
        .clipShape(RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
    }

    static func randomNonce() -> String {
        var bytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else {
            return UUID().uuidString + UUID().uuidString
        }
        return bytes.map { String(format: "%02x", $0) }.joined()
    }

    static func sha256(_ text: String) -> String {
        SHA256.hash(data: Data(text.utf8)).map { String(format: "%02x", $0) }.joined()
    }
}
