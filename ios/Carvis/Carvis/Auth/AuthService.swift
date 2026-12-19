import Foundation
import Security

/// Keeps the session tokens in the Keychain, this device only, readable after first unlock
/// (ios/AGENTS.md: credentials in Keychain, local files are caches only).
nonisolated struct KeychainTokenStore: Sendable {
    var service = "app.carvis.session"
    var account = "tokens"

    func load() -> SupabaseAuth.Tokens? {
        var query = base
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &item) == errSecSuccess, let data = item as? Data else { return nil }
        return try? JSONDecoder().decode(SupabaseAuth.Tokens.self, from: data)
    }

    func save(_ tokens: SupabaseAuth.Tokens) {
        guard let data = try? JSONEncoder().encode(tokens) else { return }
        let update = [kSecValueData as String: data]
        if SecItemUpdate(base as CFDictionary, update as CFDictionary) == errSecItemNotFound {
            var add = base
            add[kSecValueData as String] = data
            add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            SecItemAdd(add as CFDictionary, nil)
        }
    }

    func clear() {
        SecItemDelete(base as CFDictionary)
    }

    private var base: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: account]
    }
}

/// The session's owner: sends sign-in requests, keeps tokens, refreshes them (once, however many
/// requests ask at the same time) and gives `/v1` its bearer token.
actor AuthService: AccessTokenProvider {
    private let auth: SupabaseAuth
    private let store: KeychainTokenStore
    private let session: URLSession
    private var tokens: SupabaseAuth.Tokens?
    private var refreshing: Task<SupabaseAuth.Tokens, Error>?

    init(auth: SupabaseAuth, store: KeychainTokenStore = KeychainTokenStore(), session: URLSession = .shared) {
        self.auth = auth
        self.store = store
        self.session = session
        self.tokens = store.load()
    }

    var hasSession: Bool { tokens != nil }

    func requestCode(email: String) async throws {
        let (_, status) = try await perform(auth.requestCode(email: email))
        try SupabaseAuth.check(status: status)
    }

    func verify(email: String, code: String) async throws {
        let (data, status) = try await perform(auth.verify(email: email, code: code))
        adopt(try SupabaseAuth.tokens(status: status, body: data, now: Date()))
    }

    func signInWithApple(idToken: String, rawNonce: String) async throws {
        let (data, status) = try await perform(auth.appleSignIn(idToken: idToken, rawNonce: rawNonce))
        adopt(try SupabaseAuth.tokens(status: status, body: data, now: Date()))
    }

    /// Ends the session here at once; tells the issuer too, best effort.
    func signOut() async {
        let access = tokens?.accessToken
        refreshing?.cancel()
        refreshing = nil
        tokens = nil
        store.clear()
        if let access { _ = try? await perform(auth.signOut(accessToken: access)) }
    }

    nonisolated func accessToken(forceRefresh: Bool) async throws -> String {
        try await current(forceRefresh: forceRefresh).accessToken
    }

    private func current(forceRefresh: Bool) async throws -> SupabaseAuth.Tokens {
        guard let held = tokens else { throw V1.Failure.unauthorized }
        guard forceRefresh || held.needsRefresh(now: Date()) else { return held }
        if let refreshing { return try await refreshing.value }
        let task = Task { [auth, session] () throws -> SupabaseAuth.Tokens in
            let (data, response) = try await session.data(for: auth.refresh(held.refreshToken))
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            return try SupabaseAuth.tokens(status: status, body: data, now: Date())
        }
        refreshing = task
        defer { refreshing = nil }
        do {
            let fresh = try await task.value
            // Signed out while the refresh was in flight: do not bring the session back.
            guard tokens != nil else { throw V1.Failure.unauthorized }
            adopt(fresh)
            return fresh
        } catch let failure as V1.Failure {
            throw failure
        } catch SupabaseAuth.Failure.rejected {
            // The refresh token is no longer valid: the session is over.
            tokens = nil
            store.clear()
            throw V1.Failure.unauthorized
        } catch is SupabaseAuth.Failure {
            throw V1.Failure.unavailable(code: "auth_unavailable", retryable: true)
        } catch {
            throw V1.Failure.transport
        }
    }

    private func adopt(_ fresh: SupabaseAuth.Tokens) {
        tokens = fresh
        store.save(fresh)
    }

    private func perform(_ request: URLRequest) async throws -> (Data, Int) {
        do {
            let (data, response) = try await session.data(for: request)
            return (data, (response as? HTTPURLResponse)?.statusCode ?? 0)
        } catch {
            throw SupabaseAuth.Failure.unavailable
        }
    }
}
