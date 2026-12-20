#if DEBUG
import Foundation

/// The Design Lab's fixture backend, switched on by launch arguments: `-CARVISLabPersona technician|owner|personal`,
/// `-CARVISLabScreen <name>`, `-CARVISLabState normal|empty|offline|error`, `-CARVISLabLatency <ms>`. `install()` points
/// the app at fixture hosts served by `LabURLProtocol`, so the real stores and views run unmodified with no server.
/// Its session lives in its own Keychain item and UserDefaults suite, cleared on every launch, so a lab run never
/// touches a real sign-in. Lab sign-in: any address (one containing "unknown" is refused), code 123456 or 12345678.
/// Debug only: compiled out of Release.
enum LabBackend {
    private static let personaKey = "CARVISLabPersona"
    private static let screenKey = "CARVISLabScreen"
    private static let stateKey = "CARVISLabState"
    private static let latencyKey = "CARVISLabLatency"
    static let suiteName = "carvis.designlab"
    static let keychainService = "app.carvis.designlab"

    /// True when any of -CARVISLabPersona, -CARVISLabScreen or -CARVISLabState is given.
    static var isActive: Bool {
        [personaKey, screenKey, stateKey].contains { UserDefaults.standard.object(forKey: $0) != nil }
    }

    static var persona: LabPersona {
        LabPersona(rawValue: UserDefaults.standard.string(forKey: personaKey)?.lowercased() ?? "") ?? .technician
    }

    static var state: LabState {
        LabState(rawValue: UserDefaults.standard.string(forKey: stateKey)?.lowercased() ?? "") ?? .normal
    }

    /// The raw -CARVISLabScreen value, lowercased.
    static var screen: String? {
        UserDefaults.standard.string(forKey: screenKey)?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    /// -CARVISLabLatency in milliseconds, when given.
    static var latency: Int? {
        UserDefaults.standard.object(forKey: latencyKey) == nil ? nil : max(0, UserDefaults.standard.integer(forKey: latencyKey))
    }

    /// The token store SessionStore uses in the lab.
    static var tokenStore: KeychainTokenStore { KeychainTokenStore(service: keychainService, account: "tokens") }

    /// The UserDefaults SessionStore uses in the lab (cleared by `install()`).
    static var defaults: UserDefaults { labDefaults }
    private static let labDefaults = UserDefaults(suiteName: suiteName)!

    /// The running fixture backend, once installed.
    static var server: LabFixtureServer? { LabURLProtocol.server }

    @MainActor private static var config: CarvisConfig?

    /// Registers the URL protocol, resets the lab's defaults and Keychain item, prepares the session for the screen, and
    /// returns the configuration pointing at the fixture hosts. Idempotent.
    @MainActor static func install() -> CarvisConfig {
        if let config { return config }
        let persona = persona, screen = screen
        let server = LabFixtureServer(persona: persona, state: state, screen: screen)
        LabURLProtocol.install(server, latency: latency)
        URLProtocol.registerClass(LabURLProtocol.self)

        labDefaults.removePersistentDomain(forName: suiteName)
        let tokens = tokenStore
        tokens.clear()
        tokens.item("pending-link").clear()
        // Set after clearing, so SessionStore does not clear the lab's Keychain item again as a "fresh install".
        labDefaults.set(true, forKey: LabSessionPlan.installedKey)

        let plan = LabSessionPlan(persona: persona, screen: screen, world: server.current)
        if plan.signedIn {
            tokens.save(SupabaseAuth.Tokens(accessToken: "lab-access-\(persona.rawValue)-0",
                                            refreshToken: "lab-refresh-\(persona.rawValue)-0",
                                            expiresAt: Date().addingTimeInterval(LabFixtureServer.tokenLifetime)))
        }
        if let selected = plan.selectedWorkspaceID { labDefaults.set(selected, forKey: LabSessionPlan.selectionKey) }
        for key in plan.acknowledgedCoverageKeys { labDefaults.set(true, forKey: key) }
        // `-CARVISLabRemembered YES`: this iPhone remembers the shop from an earlier sign-in (the picker is skipped).
        if UserDefaults.standard.bool(forKey: "CARVISLabRemembered") {
            let me = server.current.me
            let remembered = persona == .personal ? LabWorkspaces.personalID(me) : LabWorkspaces.shopID
            labDefaults.set(remembered, forKey: WorkspaceMemory.key(userID: me.id))
        }

        // GarageStore keeps the active vehicle in UserDefaults.standard: reset the lab people's keys only.
        let standard = UserDefaults.standard
        for key in standard.dictionaryRepresentation().keys where LabSessionPlan.isLabActiveVehicleKey(key) {
            standard.removeObject(forKey: key)
        }
        // Also for the signed-out screens: a lab sign-in yields the same persona, whose Call tab then has its vehicle.
        for (key, active) in plan.activeVehicles {
            if let data = try? JSONEncoder().encode(active) { standard.set(data, forKey: key) }
        }

        let made = CarvisConfig(apiBaseURL: LabFixtureServer.apiBaseURL,
                                auth: SupabaseAuth(projectURL: LabFixtureServer.authURL,
                                                   publishableKey: LabFixtureServer.publishableKey),
                                signInWithApple: false)
        config = made
        return made
    }
}
#endif
