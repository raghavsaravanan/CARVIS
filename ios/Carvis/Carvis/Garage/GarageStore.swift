import Foundation
import Observation

/// The selected workspace's Garage over `/v1` (roadmap 15, M4-4). Every write sends the version the
/// technician saw; every conflict reloads and says so. The active vehicle is the snapshot the technician
/// confirmed, kept per user and workspace on this device.
@Observable
@MainActor
final class GarageStore {
    private(set) var vehicles: [V1.Vehicle] = []
    private(set) var loaded = false
    private(set) var loading = false
    private(set) var notice: String?
    private(set) var active: ActiveVehicle?
    var showArchived = false

    @ObservationIgnored private let session: SessionStore
    @ObservationIgnored private let defaults: UserDefaults

    init(session: SessionStore, defaults: UserDefaults = .standard) {
        self.session = session
        self.defaults = defaults
    }

    private var workspace: String? { session.selectedWorkspaceID }
    private var activeKey: String { "carvis.activeVehicle.\(session.me?.id ?? "unknown").\(workspace ?? "none")" }

    var activeVehicle: V1.Vehicle? {
        guard let active else { return nil }
        return vehicles.first { active.isCurrent(for: $0) }
    }

    func isActive(_ vehicle: V1.Vehicle) -> Bool { active?.isCurrent(for: vehicle) == true }

    func clearNotice() { notice = nil }

    // MARK: Reads

    func reload() async {
        guard let workspace else { return }
        loading = true
        defer { loading = false }
        do {
            var items: [V1.Vehicle] = []
            var cursor: String?
            repeat {
                var query = [URLQueryItem(name: "limit", value: "100")]
                if showArchived { query.append(URLQueryItem(name: "include_archived", value: "true")) }
                if let cursor { query.append(URLQueryItem(name: "cursor", value: cursor)) }
                let page: V1.Page<V1.Vehicle> = try await session.client.send(.get, "/v1/vehicles", query: query,
                                                                               workspace: workspace)
                items += page.items
                cursor = page.nextCursor
            } while cursor != nil && items.count < 1000
            vehicles = items
            loaded = true
            loadActive()
        } catch {
            await present(error)
        }
    }

    // MARK: Writes

    func decode(vin: String) async -> V1.DecodeResult? {
        struct Body: Encodable { let vin: String }
        do {
            return try await session.client.send(.post, "/v1/vehicles/decode",
                                                 body: Body(vin: VehicleDraft.normalizedVIN(vin)), workspace: workspace)
        } catch {
            await present(error)
            return nil
        }
    }

    /// Saves a new vehicle. Returns it, or nil with `notice` set (an existing VIN offers that vehicle).
    /// `attemptKey` is held by the screen for this exact draft, so a retry after a timeout replays.
    func create(_ draft: VehicleDraft, attemptKey: String) async -> V1.Vehicle? {
        guard let body = draft.create() else { return nil }
        do {
            let vehicle: V1.Vehicle = try await session.client.send(.post, "/v1/vehicles", body: body, workspace: workspace,
                                                                     idempotencyKey: attemptKey)
            await reload()
            return vehicle
        } catch {
            await present(error)
            return nil
        }
    }

    /// Sends the version the edit was built from, never a newer one read since.
    func update(_ edit: VehicleEdit) async -> V1.Vehicle? {
        guard let body = edit.patch() else { return nil }
        do {
            let updated: V1.Vehicle = try await session.client.send(.patch, "/v1/vehicles/\(edit.base.id)", body: body,
                                                                     workspace: workspace)
            await reload()
            return updated
        } catch {
            await present(error)
            return nil
        }
    }

    /// Confirms the version the technician reviewed and makes it the active vehicle.
    func confirm(_ vehicle: V1.Vehicle, attemptKey: String) async -> Bool {
        struct Body: Encodable { let version: Int }
        let key = activeKey   // the workspace and user of this request, even if they change while it runs
        do {
            let snapshot: V1.Snapshot = try await session.client.send(.post, "/v1/vehicles/\(vehicle.id)/confirm",
                                                                       body: Body(version: vehicle.version),
                                                                       workspace: workspace,
                                                                       idempotencyKey: attemptKey)
            setActive(ActiveVehicle(vehicleID: snapshot.vehicleID, snapshotID: snapshot.id,
                                    vehicleVersion: snapshot.vehicleVersion), key: key)
            return true
        } catch {
            await present(error)
            return false
        }
    }

    func archive(_ vehicle: V1.Vehicle) async {
        do {
            try await session.client.sendEmpty(.delete, "/v1/vehicles/\(vehicle.id)", workspace: workspace)
            if active?.vehicleID == vehicle.id { setActive(nil, key: activeKey) }
            await reload()
        } catch {
            await present(error)
        }
    }

    func restore(_ vehicle: V1.Vehicle) async -> V1.Vehicle? {
        struct Body: Encodable { let version: Int }
        do {
            let restored: V1.Vehicle = try await session.client.send(.post, "/v1/vehicles/\(vehicle.id)/restore",
                                                                      body: Body(version: vehicle.version),
                                                                      workspace: workspace)
            await reload()
            return restored
        } catch {
            await present(error)
            return nil
        }
    }

    /// The vehicle an existing-VIN conflict points at, read fresh (it may be archived).
    func vehicle(id: String) async -> V1.Vehicle? {
        do {
            return try await session.client.send(.get, "/v1/vehicles/\(id)", workspace: workspace)
        } catch {
            await present(error)
            return nil
        }
    }

    func latest(_ vehicle: V1.Vehicle) -> V1.Vehicle {
        vehicles.first { $0.id == vehicle.id } ?? vehicle
    }

    /// The last failure's outcome, for screens that offer a next step (open the existing vehicle).
    private(set) var lastOutcome: GarageOutcome?

    // MARK: Private

    private func present(_ error: Error) async {
        let failure = error as? V1.Failure ?? .transport
        let outcome = GarageOutcome.from(failure)
        lastOutcome = outcome
        switch outcome {
        case .signedOut:
            await session.handle(.unauthorized)
        case .reload(let message):
            notice = message
            if !loading { await reload() }   // a failed reload never reloads itself
            notice = message
        case .message(let message), .existing(_, _, let message):
            notice = message
        }
    }

    private func loadActive() {
        guard let data = defaults.data(forKey: activeKey),
              let saved = try? JSONDecoder().decode(ActiveVehicle.self, from: data) else {
            active = nil
            return
        }
        active = saved
    }

    private func setActive(_ value: ActiveVehicle?, key: String) {
        if key == activeKey { active = value }
        if let value, let data = try? JSONEncoder().encode(value) {
            defaults.set(data, forKey: key)
        } else {
            defaults.removeObject(forKey: key)
        }
    }
}
