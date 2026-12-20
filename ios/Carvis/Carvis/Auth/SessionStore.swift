import Foundation
import Observation

/// Where CARVIS accounts live, from Info.plist. Without a Supabase project configured the app keeps
/// its local, pre-account mode (the dashboard and the local server), so development builds still run.
struct CarvisConfig: Equatable {
    let apiBaseURL: URL?
    let auth: SupabaseAuth?
    let signInWithApple: Bool

    var accountsEnabled: Bool { apiBaseURL != nil && auth != nil }

    static func fromInfoPlist(_ bundle: Bundle = .main) -> CarvisConfig {
        func string(_ key: String) -> String? {
            (bundle.object(forInfoDictionaryKey: key) as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
                .nilIfEmpty
        }
        let api = (string("CarvisAPIBaseURL") ?? string("CarvisBaseURL")).flatMap(URL.init(string:))
        var auth: SupabaseAuth?
        if let text = string("CarvisSupabaseURL"), let url = URL(string: text), url.scheme == "https",
           let key = string("CarvisSupabasePublishableKey") {
            auth = SupabaseAuth(projectURL: url, publishableKey: key)
        }
        let apple = (bundle.object(forInfoDictionaryKey: "CarvisSignInWithApple") as? Bool) ?? false
        return CarvisConfig(apiBaseURL: api.flatMap(Self.acceptedAPI), auth: auth, signInWithApple: apple)
    }

    /// Bearer tokens go over https only; Debug builds may use the developer's Mac over the local network.
    static func acceptedAPI(_ url: URL) -> URL? {
        if url.scheme == "https" { return url }
        #if DEBUG
        return url.scheme == "http" ? url : nil
        #else
        return nil
        #endif
    }
}

/// The signed-in user, their memberships and the selected workspace, read from `/v1`.
/// Membership and role are server state; the saved selection is only a convenience and is dropped
/// when the server no longer lists that workspace.
@Observable
@MainActor
final class SessionStore {
    private(set) var phase: SignInPhase = .restoring
    private(set) var me: V1.Me?
    private(set) var workspaces: [V1.Workspace] = []
    private(set) var selectedWorkspaceID: String?
    private(set) var coverageAcknowledged = false

    let client: V1Client
    let appleSignInEnabled: Bool
    @ObservationIgnored private let auth: AuthService
    @ObservationIgnored private let defaults: UserDefaults
    /// Ends any call and clears protected caches when the session ends (set by the app root).
    @ObservationIgnored var onSessionEnded: (() -> Void)?

    private static let selectionKey = "carvis.selectedWorkspace"
    private static let installedKey = "carvis.accountsInstalled"
    private static let coverageKey = "carvis.coverageAcknowledged"

    init(apiBaseURL: URL, auth supabase: SupabaseAuth, signInWithApple: Bool, defaults: UserDefaults = .standard,
         bundleVersion: String? = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String) {
        // Keychain items outlive an uninstall: a fresh install must not restore the previous user's session.
        if !defaults.bool(forKey: Self.installedKey) {
            KeychainTokenStore().clear()
            KeychainTokenStore().item("pending-link").clear()
            defaults.set(true, forKey: Self.installedKey)
        }
        let service = AuthService(auth: supabase)
        auth = service
        client = V1Client(baseURL: apiBaseURL, tokens: service, clientVersion: V1.clientVersion(from: bundleVersion))
        appleSignInEnabled = signInWithApple
        self.defaults = defaults
    }

    var selectedWorkspace: V1.Workspace? { workspaces.first { $0.id == selectedWorkspaceID } }
    var role: ShellRole {
        ShellRole(membershipRole: selectedWorkspace?.role, isShop: selectedWorkspace?.kind == .shop)
    }
    var needsWorkspaceChoice: Bool { phase == .signedIn && selectedWorkspace == nil }
    var needsCoverage: Bool { phase == .signedIn && selectedWorkspace != nil && !coverageAcknowledged }
    var isReady: Bool { phase == .signedIn && selectedWorkspace != nil && coverageAcknowledged }

    // MARK: Flow

    func start() async {
        guard phase == .restoring else { return }
        let has = await auth.hasSession
        apply(.restored(hasSession: has))
        if has { await loadAccount() }
        // A sign-in link that launched the app arrived before the session was known.
        if let link = linkOpenedWhileRestoring {
            linkOpenedWhileRestoring = nil
            await open(link)
        }
    }

    @ObservationIgnored private var linkOpenedWhileRestoring: SupabaseAuth.LinkResult?

    /// A URL opened in the app. Returns false when it is not a sign-in link (another handler may want it).
    @discardableResult
    func openURL(_ url: URL) async -> Bool {
        guard let link = SupabaseAuth.linkResult(url) else { return false }
        if phase == .restoring {
            linkOpenedWhileRestoring = link
        } else {
            await open(link)
        }
        return true
    }

    private func open(_ link: SupabaseAuth.LinkResult) async {
        // Only while signing in: a link never replaces a session or interrupts a request in flight.
        guard acceptsLink else { return }
        let email: String? = if case .code = link { await auth.pendingLinkEmail() } else { nil }
        // Checked again after the wait: a second link or a new email may have started meanwhile.
        guard acceptsLink else { return }
        guard case .code(let code) = link, let email else {
            apply(.linkFailed)
            return
        }
        apply(.linkOpened(email: email))
        guard case .verifying = phase else { return }
        do {
            try await auth.completeLink(authCode: code)
            apply(.verified)
            await loadAccount()
        } catch let failure as SupabaseAuth.Failure {
            apply(failure == .rejected ? .linkFailed : .verifyFailed(failure))
        } catch {
            apply(.verifyFailed(.unavailable))
        }
    }

    func sendCode(to email: String) async {
        let address = email.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        apply(.sendCode(email: address))
        do {
            try await auth.requestCode(email: address)
            apply(.codeSent)
        } catch let failure as SupabaseAuth.Failure {
            apply(.codeFailed(failure))
        } catch {
            apply(.codeFailed(.unavailable))
        }
    }

    func verify(code: String) async {
        guard case .awaitingCode(let email, _) = phase, let digits = SupabaseAuth.normalizedCode(code) else { return }
        apply(.submit(code: digits))
        do {
            try await auth.verify(email: email, code: digits)
            apply(.verified)
            await loadAccount()
        } catch let failure as SupabaseAuth.Failure {
            apply(.verifyFailed(failure))
        } catch {
            apply(.verifyFailed(.unavailable))
        }
    }

    func signInWithApple(idToken: String, rawNonce: String) async {
        guard case .signedOut = phase else { return }
        phase = .loadingAccount
        do {
            try await auth.signInWithApple(idToken: idToken, rawNonce: rawNonce)
            await loadAccount()
        } catch let failure as SupabaseAuth.Failure {
            phase = .signedOut(message: SignInPhase.text(for: failure, sending: false))
        } catch {
            phase = .signedOut(message: SignInPhase.text(for: .unavailable, sending: false))
        }
    }

    func changeEmail() { apply(.changeEmail) }

    /// True when tokens are kept after a failed account load (offline, server down): Try again reloads.
    private(set) var canRetryAccount = false

    func retryAccount() async {
        guard case .signedOut = phase, canRetryAccount, await auth.hasSession else { return }
        phase = .loadingAccount
        await loadAccount()
    }

    func select(_ workspace: V1.Workspace) {
        guard workspaces.contains(workspace) else { return }
        if selectedWorkspaceID != workspace.id { onSessionEnded?() }
        selectedWorkspaceID = workspace.id
        defaults.set(workspace.id, forKey: Self.selectionKey)
        coverageAcknowledged = defaults.bool(forKey: coverageKey(workspace.id))
    }

    /// Back to the workspace list (Profile → Switch workspace).
    func chooseAnotherWorkspace() {
        onSessionEnded?()
        selectedWorkspaceID = nil
        defaults.removeObject(forKey: Self.selectionKey)
    }

    /// Reads the memberships again after creating or joining a shop (M4-10). The selection is kept while it is still
    /// listed; nothing is selected for the user. False when the list could not be read (the old list stays).
    @discardableResult
    func refreshWorkspaces() async -> Bool {
        guard phase == .signedIn else { return false }
        do {
            let page: V1.Page<V1.Workspace> = try await client.send(.get, "/v1/workspaces",
                                                                     query: [URLQueryItem(name: "limit", value: "100")])
            workspaces = page.items
            if let selected = selectedWorkspaceID, !page.items.contains(where: { $0.id == selected }) {
                chooseAnotherWorkspace()
            }
            return true
        } catch let failure as V1.Failure {
            await handle(failure)
            return false
        } catch {
            return false
        }
    }

    func acknowledgeCoverage() {
        guard let id = selectedWorkspaceID else { return }
        defaults.set(true, forKey: coverageKey(id))
        coverageAcknowledged = true
    }

    func signOut(message: String? = nil) async {
        onSessionEnded?()
        let access = await auth.endLocally()
        me = nil
        workspaces = []
        selectedWorkspaceID = nil
        coverageAcknowledged = false
        canRetryAccount = false
        defaults.removeObject(forKey: Self.selectionKey)
        // The active vehicle (IDs only) belongs to this user's session on this device.
        for key in defaults.dictionaryRepresentation().keys where key.hasPrefix("carvis.activeVehicle.") {
            defaults.removeObject(forKey: key)
        }
        phase = .signedOut(message: message)
        // The screens are gone before the issuer is told (best effort, up to its timeout).
        if let access { Task { [auth] in await auth.revoke(access) } }
    }

    /// Sign in with Apple failed (cancelling is not a failure and says nothing).
    func appleSignInFailed() {
        guard case .signedOut = phase else { return }
        phase = .signedOut(message: SignInPhase.text(for: .unavailable, sending: false))
    }

    /// Any `/v1` call that answers 401 ends the session here.
    func handle(_ failure: V1.Failure) async {
        if failure == .unauthorized { await signOut(message: SignInPhase.text(for: .unauthorized)) }
    }

    // MARK: Private

    private func loadAccount() async {
        do {
            let me: V1.Me = try await client.send(.get, "/v1/me")
            let page: V1.Page<V1.Workspace> = try await client.send(.get, "/v1/workspaces",
                                                                     query: [URLQueryItem(name: "limit", value: "100")])
            self.me = me
            workspaces = page.items
            let saved = defaults.string(forKey: Self.selectionKey)
            if let saved, let match = page.items.first(where: { $0.id == saved }) {
                select(match)
            } else if page.items.count == 1, let only = page.items.first {
                select(only)
            } else {
                selectedWorkspaceID = nil
            }
            canRetryAccount = false
            apply(.accountLoaded)
        } catch let failure as V1.Failure {
            if failure == .unauthorized || failure == .unsupportedClient { await auth.signOut() }
            canRetryAccount = failure != .unauthorized && failure != .unsupportedClient
            apply(.accountFailed(failure))
        } catch {
            canRetryAccount = true
            apply(.accountFailed(.transport))
        }
    }

    private var acceptsLink: Bool {
        switch phase {
        case .signedOut, .awaitingCode: true
        default: false
        }
    }

    private func apply(_ event: SignInPhase.Event) {
        phase = phase.next(event)
    }

    private func coverageKey(_ workspace: String) -> String {
        "\(Self.coverageKey).\(me?.id ?? "unknown").\(workspace)"
    }
}
