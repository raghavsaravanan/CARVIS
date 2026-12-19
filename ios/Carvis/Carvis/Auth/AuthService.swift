import Foundation
import Security

/// Keeps the session tokens in the Keychain, this device only, readable after first unlock
/// (ios/AGENTS.md: credentials in Keychain, local files are caches only).
nonisolated struct KeychainTokenStore: Sendable {
    var service = "app.carvis.session"
    var account = "tokens"

    func load() -> SupabaseAuth.Tokens? { read() }

    func save(_ tokens: SupabaseAuth.Tokens) { write(tokens) }

    func clear() {
        SecItemDelete(base as CFDictionary)
    }

    /// The same service under another account (the pending sign-in link's verifier).
    func item(_ name: String) -> KeychainTokenStore { KeychainTokenStore(service: service, account: name) }

    func read<T: Decodable>(_ type: T.Type = T.self) -> T? {
        var query = base
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &item) == errSecSuccess, let data = item as? Data else { return nil }
        return try? JSONDecoder().decode(T.self, from: data)
    }

    func write<T: Encodable>(_ value: T) {
        guard let data = try? JSONEncoder().encode(value) else { return }
        let update = [kSecValueData as String: data]
        if SecItemUpdate(base as CFDictionary, update as CFDictionary) == errSecItemNotFound {
            var add = base
            add[kSecValueData as String] = data
            add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            SecItemAdd(add as CFDictionary, nil)
        }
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
    private var pendingStore: KeychainTokenStore { store.item("pending-link") }
    /// Incremented whenever a session ends, so a refresh begun in an earlier session never touches a later one.
    private var generation = 0
    private var refreshing: (id: UUID, generation: Int, task: Task<SupabaseAuth.Tokens, Error>)?

    init(auth: SupabaseAuth, store: KeychainTokenStore = KeychainTokenStore(), session: URLSession = .shared) {
        self.auth = auth
        self.store = store
        self.session = session
        self.tokens = store.load()
    }

    var hasSession: Bool { tokens != nil }

    /// Sends the sign-in email with a fresh PKCE challenge; the verifier stays in this device's Keychain,
    /// so the link still works if the app is closed while the user reads the email.
    func requestCode(email: String) async throws {
        var bytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else {
            throw SupabaseAuth.Failure.unavailable
        }
        let verifier = SupabaseAuth.base64URL(Data(bytes))
        let challenge = SupabaseAuth.codeChallenge(for: verifier)
        let (_, status) = try await perform(auth.requestCode(email: email, codeChallenge: challenge))
        try SupabaseAuth.check(status: status)
        pendingStore.write(SupabaseAuth.PendingLink(email: email, codeVerifier: verifier, sentAt: Date()))
    }

    /// The address a usable emailed link was sent to, if one is pending on this device.
    func pendingLinkEmail() -> String? {
        guard let pending: SupabaseAuth.PendingLink = pendingStore.read() else { return nil }
        guard pending.isUsable(now: Date()) else { pendingStore.clear(); return nil }
        return pending.email
    }

    /// Exchanges the link's auth code with the pending verifier. One use: the verifier is cleared either way.
    func completeLink(authCode: String) async throws {
        guard let pending: SupabaseAuth.PendingLink = pendingStore.read(), pending.isUsable(now: Date()) else {
            pendingStore.clear()
            throw SupabaseAuth.Failure.rejected
        }
        let (data, status) = try await perform(auth.exchange(authCode: authCode, codeVerifier: pending.codeVerifier))
        pendingStore.clear()
        adopt(try SupabaseAuth.tokens(status: status, body: data, now: Date()))
    }

    func verify(email: String, code: String) async throws {
        let (data, status) = try await perform(auth.verify(email: email, code: code))
        if (200...299).contains(status) { pendingStore.clear() }
        adopt(try SupabaseAuth.tokens(status: status, body: data, now: Date()))
    }

    func signInWithApple(idToken: String, rawNonce: String) async throws {
        let (data, status) = try await perform(auth.appleSignIn(idToken: idToken, rawNonce: rawNonce))
        adopt(try SupabaseAuth.tokens(status: status, body: data, now: Date()))
    }

    /// Ends the session on this device at once and returns the access token to revoke, if any.
    func endLocally() -> String? {
        let access = tokens?.accessToken
        refreshing?.task.cancel()
        refreshing = nil
        tokens = nil
        generation += 1
        store.clear()
        pendingStore.clear()
        return access
    }

    /// Tells the issuer, best effort; the session is already over here.
    func revoke(_ accessToken: String) async {
        _ = try? await perform(auth.signOut(accessToken: accessToken))
    }

    func signOut() async {
        if let access = endLocally() { await revoke(access) }
    }

    nonisolated func accessToken(forceRefresh: Bool) async throws -> String {
        try await current(forceRefresh: forceRefresh).accessToken
    }

    private func current(forceRefresh: Bool) async throws -> SupabaseAuth.Tokens {
        guard let held = tokens else { throw V1.Failure.unauthorized }
        guard forceRefresh || held.needsRefresh(now: Date()) else { return held }
        let flight: (id: UUID, generation: Int, task: Task<SupabaseAuth.Tokens, Error>)
        if let refreshing, refreshing.generation == generation {
            flight = refreshing
        } else {
            let task = Task { [auth, session] () throws -> SupabaseAuth.Tokens in
                let (data, response) = try await session.data(for: auth.refresh(held.refreshToken))
                let status = (response as? HTTPURLResponse)?.statusCode ?? 0
                return try SupabaseAuth.tokens(status: status, body: data, now: Date())
            }
            flight = (UUID(), generation, task)
            refreshing = flight
        }
        // Every waiter, not only the first, gets the same mapped result.
        defer { if refreshing?.id == flight.id { refreshing = nil } }
        do {
            let fresh = try await flight.task.value
            // Signed out (or signed in again) while the refresh was in flight: never bring that session back.
            guard flight.generation == generation, tokens != nil else { throw V1.Failure.unauthorized }
            if tokens != fresh { adopt(fresh) }
            return fresh
        } catch let failure as V1.Failure {
            throw failure
        } catch SupabaseAuth.Failure.rejected {
            // The refresh token is no longer valid: the session is over.
            if flight.generation == generation { _ = endLocally() }
            throw V1.Failure.unauthorized
        } catch is SupabaseAuth.Failure {
            throw V1.Failure.unavailable(code: "auth_unavailable", retryable: true)
        } catch is CancellationError {
            throw V1.Failure.unauthorized
        } catch {
            if flight.generation != generation { throw V1.Failure.unauthorized }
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
