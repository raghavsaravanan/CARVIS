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
    /// Set while the account is being deleted (M4-7): the deletion status replaces every other screen until the user
    /// restores the account or signs out. Tokens are kept, because the three account routes still admit the user.
    private(set) var deletionStatus: DeletionStatusMachine?
    /// When this device restored the account (P4): Home says "Restored" once, on its first appearance after it.
    private(set) var restoredAt: Date?

    let client: V1Client
    let appleSignInEnabled: Bool
    @ObservationIgnored private let auth: AuthService
    @ObservationIgnored private let defaults: UserDefaults
    /// Ends any call and clears protected caches when the session ends (set by the app root).
    @ObservationIgnored var onSessionEnded: (() -> Void)?

    private static let selectionKey = "carvis.selectedWorkspace"
    private static let installedKey = "carvis.accountsInstalled"
    private static let coverageKey = "carvis.coverageAcknowledged"

    /// `tokenStore` is the Keychain item the session lives in; only the Debug Design Lab passes its own.
    init(apiBaseURL: URL, auth supabase: SupabaseAuth, signInWithApple: Bool, defaults: UserDefaults = .standard,
         tokenStore: KeychainTokenStore = KeychainTokenStore(),
         bundleVersion: String? = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String) {
        // Keychain items outlive an uninstall: a fresh install must not restore the previous user's session.
        if !defaults.bool(forKey: Self.installedKey) {
            tokenStore.clear()
            tokenStore.item("pending-link").clear()
            defaults.set(true, forKey: Self.installedKey)
        }
        let service = AuthService(auth: supabase, store: tokenStore)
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
    var isReady: Bool { phase == .signedIn && deletionStatus == nil && selectedWorkspace != nil && coverageAcknowledged }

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
        if let user = me?.id { defaults.set(workspace.id, forKey: WorkspaceMemory.key(userID: user)) }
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
        let asked = stamp
        do {
            let page: V1.Page<V1.Workspace> = try await client.send(.get, "/v1/workspaces",
                                                                     query: [URLQueryItem(name: "limit", value: "100")])
            // Signed out (or another user) meanwhile: this list is not the current session's.
            guard stamp.admits(replyTo: asked) else { return false }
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
        client.sessions.end()
        onSessionEnded?()
        let access = await auth.endLocally()
        deletionStatus = nil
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

    /// Any `/v1` call that answers 401 comes here. A 401 also means the account is being deleted (05-api-v1.md,
    /// "Signing in during and after deletion"), so `GET /v1/me/deletion` is asked first (with a refreshed token after its
    /// own 401): a pending deletion shows its status and restore; anything else ends the session.
    /// Only a 401 of a request sent in the current session acts (`SessionLedger`): a late 401 of an earlier session
    /// (signed out, or another user signed in since) is dropped, so it never signs out or replaces the current one.
    func handle(_ failure: V1.Failure) async {
        guard failure == .unauthorized, client.sessions.takeUnauthorized() else { return }
        guard deletionStatus == nil, !probingDeletion, stamp.active else { return }
        let asked = stamp
        let probe = await probeDeletion()
        // Signed out, or another user signed in, while the probe was in flight: its reply is not this session's.
        guard deletionStatus == nil else { return }
        switch DeletionGate.after401(probe, asked: asked, now: stamp) {
        case .pendingDeletion(let deletion):
            enterDeletion(deletion, asked: asked)
        case .signOut:
            await signOut(message: SignInPhase.text(for: .unauthorized))
        case nil:
            return
        }
    }

    // MARK: Account deletion (M4-7)

    @ObservationIgnored private var probingDeletion = false
    /// Taken by every caller before it awaits a `/v1` request, and handed back with the reply (`handle`, `enterDeletion`).
    var stamp: SessionStamp {
        let active = switch phase {
        case .signedIn, .loadingAccount: true
        default: false
        }
        return SessionStamp(epoch: client.sessions.current, userID: me?.id, active: active)
    }

    private func probeDeletion() async -> Result<V1.Deletion, V1.Failure> {
        probingDeletion = true
        defer { probingDeletion = false }
        do {
            return .success(try await client.deletionStatus())
        } catch {
            return .failure(error as? V1.Failure ?? .transport)
        }
    }

    /// `DELETE /v1/me` answered: the account is being deleted. Any call ends and every protected screen and cache is
    /// dropped; only the deletion status remains. `asked` is `stamp` from before the request: a reply that arrives after
    /// the session ended or changed user is dropped (it must not show A's deletion, or clear B's session).
    func enterDeletion(_ deletion: V1.Deletion, asked: SessionStamp) {
        guard DeletionGate.enters(deletion, asked: asked, now: stamp) else { return }
        onSessionEnded?()
        if let user = me?.id { defaults.removeObject(forKey: WorkspaceMemory.key(userID: user)) }
        me = nil
        workspaces = []
        selectedWorkspaceID = nil
        coverageAcknowledged = false
        deletionStatus = DeletionStatusMachine(deletion)
        // A busy phase: nothing but the deletion status is shown, and no sign-in link is accepted meanwhile.
        phase = .loadingAccount
    }

    /// Keeps the account (`POST /v1/me/restore`), sent once per tap. On success the account loads again as usual.
    func restoreAccount() async {
        guard var status = deletionStatus, status.beginRestore() else { return }
        deletionStatus = status
        let asked = stamp
        do {
            try await client.restoreAccount()
            // Signed out while restoring: the reply belongs to that ended session.
            guard stamp.admits(replyTo: asked), deletionStatus != nil else { return }
            status.restored()
            deletionStatus = nil
            restoredAt = Date()
            phase = .loadingAccount
            await loadAccount()
        } catch {
            guard stamp.admits(replyTo: asked), deletionStatus != nil else { return }
            let problem = AccountProblem.restore(error as? V1.Failure ?? .transport)
            if problem.next == .signedOut {
                await signOut(message: SignInPhase.text(for: .unauthorized))
                return
            }
            status.restoreFailed(problem)
            if deletionStatus != nil { deletionStatus = status }
        }
    }

    /// Reads the deletion status again ("Check status"); an account restored elsewhere loads as usual.
    func refreshDeletion() async {
        guard var status = deletionStatus, status.beginRefresh() else { return }
        deletionStatus = status
        let asked = stamp
        do {
            let deletion = try await client.deletionStatus()
            guard stamp.admits(replyTo: asked), deletionStatus != nil else { return }
            status.refreshed(deletion)
            if status.phase == .restored {
                deletionStatus = nil
                phase = .loadingAccount
                await loadAccount()
            } else {
                deletionStatus = status
            }
        } catch {
            guard stamp.admits(replyTo: asked), deletionStatus != nil else { return }
            let problem = AccountProblem.deletionStatus(error as? V1.Failure ?? .transport)
            if problem.next == .signedOut {
                await signOut(message: SignInPhase.text(for: .unauthorized))
                return
            }
            status.refreshFailed(problem)
            if deletionStatus != nil { deletionStatus = status }
        }
    }

    // MARK: Private

    private func loadAccount() async {
        let asked = stamp
        do {
            let me: V1.Me = try await client.send(.get, "/v1/me")
            let page: V1.Page<V1.Workspace> = try await client.send(.get, "/v1/workspaces",
                                                                     query: [URLQueryItem(name: "limit", value: "100")])
            // Signed out while loading: the account read belongs to that ended session.
            guard stamp.admits(replyTo: asked) else { return }
            self.me = me
            workspaces = page.items
            // The last workspace this user opened here opens again, while the server still lists it (A2).
            let opening = WorkspaceMemory.opening(current: defaults.string(forKey: Self.selectionKey),
                                                  remembered: defaults.string(forKey: WorkspaceMemory.key(userID: me.id)),
                                                  listed: page.items.map(\.id))
            if let opening, let match = page.items.first(where: { $0.id == opening }) {
                select(match)
            } else {
                selectedWorkspaceID = nil
            }
            canRetryAccount = false
            apply(.accountLoaded)
        } catch let failure as V1.Failure {
            guard stamp.admits(replyTo: asked) else { return }
            // A 401 may be an account being deleted: its status is shown instead of the sign-in screen (M4-7).
            if failure == .unauthorized, !probingDeletion {
                let asked = stamp
                let probe = await probeDeletion()
                // Signed out (or another account loaded) while the probe was in flight: drop this load entirely.
                guard deletionStatus == nil, let decision = DeletionGate.after401(probe, asked: asked, now: stamp) else { return }
                if case .pendingDeletion(let deletion) = decision {
                    enterDeletion(deletion, asked: asked)
                    return
                }
            }
            if failure == .unauthorized || failure == .unsupportedClient {
                client.sessions.end()
                await auth.signOut()
            }
            canRetryAccount = failure != .unauthorized && failure != .unsupportedClient
            apply(.accountFailed(failure))
        } catch {
            guard stamp.admits(replyTo: asked) else { return }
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
