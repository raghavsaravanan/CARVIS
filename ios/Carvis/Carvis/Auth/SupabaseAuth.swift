import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// Supabase Auth (ADR-0002: the OIDC issuer only) over its REST API, so the app needs no SDK.
/// Only the public project URL and publishable key are in the app; the backend validates the JWT.
/// Email one-time code works on the free plan; Sign in with Apple needs the paid Apple Developer
/// Program and is enabled by configuration only (roadmap 15).
/// Pure Foundation: requests are built and responses parsed here, sent by `AuthService`.
nonisolated struct SupabaseAuth: Equatable {
    let projectURL: URL
    let publishableKey: String

    /// The access and refresh tokens of one session.
    struct Tokens: Codable, Equatable {
        let accessToken: String
        let refreshToken: String
        let expiresAt: Date

        /// Refresh a minute early, so a request never leaves with a token about to expire.
        func needsRefresh(now: Date) -> Bool { expiresAt.timeIntervalSince(now) < 60 }
    }

    enum Failure: Error, Equatable {
        /// Wrong or expired code, unknown account (sign-ups are off), rejected Apple token.
        case rejected
        case rateLimited
        case unavailable
        case malformed
    }

    // MARK: Requests

    /// Sends a 6-digit code by email. `create_user: false`: accounts are provisioned, not self-created.
    func requestCode(email: String) -> URLRequest {
        post("otp", body: ["email": email, "create_user": false])
    }

    func verify(email: String, code: String) -> URLRequest {
        post("verify", body: ["type": "email", "email": email, "token": code])
    }

    func refresh(_ refreshToken: String) -> URLRequest {
        post("token?grant_type=refresh_token", body: ["refresh_token": refreshToken])
    }

    /// Sign in with Apple: the identity token and the raw nonce whose SHA-256 Apple signed.
    func appleSignIn(idToken: String, rawNonce: String) -> URLRequest {
        post("token?grant_type=id_token", body: ["provider": "apple", "id_token": idToken, "nonce": rawNonce])
    }

    func signOut(accessToken: String) -> URLRequest {
        var request = post("logout", body: [:])
        request.setValue("Bearer \(accessToken)", forHTTPHeaderField: "Authorization")
        return request
    }

    private func post(_ path: String, body: [String: Any]) -> URLRequest {
        var request = URLRequest(url: URL(string: "auth/v1/\(path)", relativeTo: projectURL)!.absoluteURL)
        request.httpMethod = "POST"
        request.timeoutInterval = 20
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(publishableKey, forHTTPHeaderField: "apikey")
        request.httpBody = try? JSONSerialization.data(withJSONObject: body, options: [.sortedKeys])
        return request
    }

    // MARK: Responses

    /// A token response (`verify`, `token`): `access_token`, `refresh_token`, `expires_in` seconds.
    static func tokens(status: Int, body: Data, now: Date) throws -> Tokens {
        try check(status: status)
        struct Raw: Decodable {
            let access_token: String
            let refresh_token: String
            let expires_in: Double
        }
        guard let raw = try? JSONDecoder().decode(Raw.self, from: body),
              !raw.access_token.isEmpty, !raw.refresh_token.isEmpty, raw.expires_in > 0 else {
            throw Failure.malformed
        }
        return Tokens(accessToken: raw.access_token, refreshToken: raw.refresh_token,
                      expiresAt: now.addingTimeInterval(raw.expires_in))
    }

    static func check(status: Int) throws {
        switch status {
        case 200...299: return
        case 429: throw Failure.rateLimited
        case 400...499: throw Failure.rejected
        default: throw Failure.unavailable
        }
    }

    // MARK: Input rules

    /// A plausible address; the server decides the rest.
    static func isPlausibleEmail(_ text: String) -> Bool {
        let value = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard value.count <= 254, let at = value.firstIndex(of: "@") else { return false }
        let local = value[..<at], domain = value[value.index(after: at)...]
        return !local.isEmpty && domain.contains(".") && !domain.hasPrefix(".") && !domain.hasSuffix(".")
            && !value.contains(" ") && value.filter { $0 == "@" }.count == 1
    }

    /// Supabase email codes are 6 digits (8 on some projects); accept 6–8 ASCII digits only.
    static func normalizedCode(_ text: String) -> String? {
        let digits = text.filter { !$0.isWhitespace }
        guard (6...8).contains(digits.count), digits.allSatisfy({ $0.isASCII && $0.isNumber }) else { return nil }
        return digits
    }
}

/// The sign-in flow as states and events (Figma P01, E01, E08), with no network in it.
nonisolated enum SignInPhase: Equatable {
    case restoring
    case signedOut(message: String?)
    case sendingCode(email: String)
    case awaitingCode(email: String, message: String?)
    case verifying(email: String)
    /// Tokens held; `/v1/me` and `/v1/workspaces` are being read.
    case loadingAccount
    case signedIn

    enum Event: Equatable {
        case restored(hasSession: Bool)
        case sendCode(email: String)
        case codeSent
        case codeFailed(SupabaseAuth.Failure)
        case submit(code: String)
        case verified
        case verifyFailed(SupabaseAuth.Failure)
        case accountLoaded
        case accountFailed(V1.Failure)
        case changeEmail
        case signOut
    }

    /// The next phase. Events that do not apply in a phase are ignored (no state jumps).
    func next(_ event: Event) -> SignInPhase {
        switch (self, event) {
        case (_, .signOut):
            return .signedOut(message: nil)
        case (.restoring, .restored(let has)):
            return has ? .loadingAccount : .signedOut(message: nil)
        case (.signedOut, .sendCode(let email)), (.awaitingCode(_, _), .sendCode(let email)):
            return .sendingCode(email: email)
        case (.sendingCode(let email), .codeSent):
            return .awaitingCode(email: email, message: nil)
        case (.sendingCode, .codeFailed(let failure)):
            return .signedOut(message: Self.text(for: failure, sending: true))
        case (.awaitingCode(let email, _), .submit):
            return .verifying(email: email)
        case (.awaitingCode, .changeEmail):
            return .signedOut(message: nil)
        case (.verifying, .verified):
            return .loadingAccount
        case (.verifying(let email), .verifyFailed(let failure)):
            return .awaitingCode(email: email, message: Self.text(for: failure, sending: false))
        case (.loadingAccount, .accountLoaded):
            return .signedIn
        case (.loadingAccount, .accountFailed(let failure)):
            return .signedOut(message: Self.text(for: failure))
        default:
            return self
        }
    }

    var isBusy: Bool {
        switch self {
        case .restoring, .sendingCode, .verifying, .loadingAccount: true
        default: false
        }
    }

    static func text(for failure: SupabaseAuth.Failure, sending: Bool) -> String {
        switch failure {
        case .rejected:
            sending ? "That address cannot sign in. CARVIS accounts are set up for you; check the address."
                : "That code did not work. Check it, or send a new one."
        case .rateLimited: "Too many attempts. Wait a minute and try again."
        case .unavailable, .malformed: "Sign-in is unavailable right now. Try again shortly."
        }
    }

    static func text(for failure: V1.Failure) -> String {
        switch failure {
        case .unauthorized: "Your session ended. Sign in again."
        case .unsupportedClient: "This version of CARVIS is no longer supported. Update the app."
        case .transport: "You appear to be offline. Connect and try again."
        default: "CARVIS is unavailable right now. Try again shortly."
        }
    }
}
