import Foundation

/// The Garage part of `/v1` (05-api-v1.md: vehicles, decode, confirm, restore) and the rules the screens
/// keep: a decode is a proposal only, a confirmation binds to the version the technician saw, and each 409
/// says what happened. Pure Foundation (ios/Tests/GarageTests.swift).
nonisolated extension V1 {
    /// One attribute: `known` with a value, or `unknown` / `not_applicable` without one.
    struct Attribute: Codable, Equatable, Hashable {
        enum State: String, Codable, Equatable { case known, unknown, notApplicable = "not_applicable" }
        let state: State
        let value: String?

        static let unknown = Attribute(state: .unknown, value: nil)
        static func known(_ value: String) -> Attribute { Attribute(state: .known, value: value) }

        init(state: State, value: String?) {
            self.state = state
            self.value = state == .known ? value : nil
        }

        func encode(to encoder: Encoder) throws {
            var c = encoder.container(keyedBy: CodingKeys.self)
            try c.encode(state, forKey: .state)
            if state == .known { try c.encode(value ?? "", forKey: .value) }
        }

        private enum CodingKeys: String, CodingKey { case state, value }
    }

    struct Vehicle: Decodable, Equatable, Identifiable, Hashable {
        let id: String
        let workspaceID: String
        let vin: String?
        let year: Int
        let make: String
        let model: String
        let attributes: [String: Attribute]
        let source: String
        let version: Int
        let archivedAt: String?

        enum CodingKeys: String, CodingKey {
            case id, vin, year, make, model, attributes, source, version
            case workspaceID = "workspace_id"
            case archivedAt = "archived_at"
        }

        var isArchived: Bool { archivedAt != nil }
        var title: String { "\(year) \(make) \(model)" }
        /// The model alone ("Sim One"), where the full title would truncate (accessibility sizes, C9 and H6).
        var shortTitle: String { model }

        /// "2.0 L · FWD": known engine and drivetrain only, never a guess.
        var summary: String? {
            let parts = ["engine", "drivetrain"].compactMap { attributes[$0].flatMap { $0.state == .known ? $0.value : nil } }
            return parts.isEmpty ? nil : parts.joined(separator: " · ")
        }
    }

    /// The immutable confirmed configuration (`POST /v1/vehicles/{id}/confirm`).
    struct Snapshot: Decodable, Equatable {
        let id: String
        let vehicleID: String
        let vehicleVersion: Int
        let confirmedAt: String

        enum CodingKeys: String, CodingKey {
            case id
            case vehicleID = "vehicle_id"
            case vehicleVersion = "vehicle_version"
            case confirmedAt = "confirmed_at"
        }
    }

    /// `POST /v1/vehicles/decode`: always provisional; nothing is saved.
    struct DecodeResult: Decodable, Equatable {
        struct Proposal: Decodable, Equatable {
            let year: Int?
            let make: String?
            let model: String?
            let attributes: [String: Attribute]
        }
        struct Warning: Decodable, Equatable {
            let code: String
            let message: String
        }
        let vin: String
        let provider: String
        let provisional: Bool
        let proposal: Proposal
        let warnings: [Warning]
    }
}

/// The attributes a technician can see and set, in display order (05-api-v1.md, B3b).
nonisolated enum VehicleAttribute: String, CaseIterable, Identifiable {
    case engine, drivetrain, transmission, trim, market, wheelSize = "wheel_size",
         productionDate = "production_date", productionPlant = "production_plant"

    var id: String { rawValue }

    var title: String {
        switch self {
        case .engine: "Engine"
        case .drivetrain: "Drivetrain"
        case .transmission: "Transmission"
        case .trim: "Trim"
        case .market: "Market"
        case .wheelSize: "Wheel size"
        case .productionDate: "Production date (YYYY-MM)"
        case .productionPlant: "Production plant"
        }
    }
}

/// What the technician is editing: from a decode proposal, a saved vehicle, or nothing.
/// Empty text is `unknown`; nothing the technician did not see is sent as known.
nonisolated struct VehicleDraft: Equatable {
    var vin = ""
    var year = ""
    var make = ""
    var model = ""
    var values: [VehicleAttribute: String] = [:]
    var notApplicable: Set<VehicleAttribute> = []
    /// The VIN a decode identified. The vehicle is recorded as decoded only while the VIN is still that one.
    var decodedVIN: String?
    /// A saved vehicle identified by decode keeps a VIN (the server refuses to clear it: provenance).
    var keepsVIN = false

    init() {}

    var source: String {
        if let decodedVIN, Self.normalizedVIN(vin) == decodedVIN { return "vin_decode" }
        return "manual"
    }

    /// A proposal fills the form; the technician still reviews and saves it.
    init(decode: V1.DecodeResult) {
        vin = decode.vin
        year = decode.proposal.year.map(String.init) ?? ""
        make = decode.proposal.make ?? ""
        model = decode.proposal.model ?? ""
        for attribute in VehicleAttribute.allCases {
            if let a = decode.proposal.attributes[attribute.rawValue], a.state == .known, let value = a.value {
                values[attribute] = value
            }
        }
        decodedVIN = Self.normalizedVIN(decode.vin)
    }

    init(vehicle: V1.Vehicle) {
        vin = vehicle.vin ?? ""
        year = String(vehicle.year)
        make = vehicle.make
        model = vehicle.model
        for attribute in VehicleAttribute.allCases {
            guard let a = vehicle.attributes[attribute.rawValue] else { continue }
            switch a.state {
            case .known: values[attribute] = a.value
            case .notApplicable: notApplicable.insert(attribute)
            case .unknown: break
            }
        }
        keepsVIN = vehicle.source == "vin_decode"
    }

    static func normalizedVIN(_ text: String) -> String {
        text.uppercased().filter { !$0.isWhitespace && $0 != "-" }
    }

    /// 17 characters of A–Z and 0–9 without I, O and Q. The server checks the rest (check digit).
    static func isPlausibleVIN(_ text: String) -> Bool {
        let vin = normalizedVIN(text)
        return vin.count == 17 && vin.allSatisfy { $0.isASCII && ($0.isNumber || $0.isUppercase) && !"IOQ".contains($0) }
    }

    var yearValue: Int? {
        guard let value = Int(year.trimmingCharacters(in: .whitespaces)), (1900...2100).contains(value) else { return nil }
        return value
    }

    /// Why the draft cannot be saved yet, or nil.
    var problem: String? {
        let trimmedVIN = Self.normalizedVIN(vin)
        if !trimmedVIN.isEmpty && !Self.isPlausibleVIN(trimmedVIN) { return "A VIN has 17 letters and digits (no I, O or Q)." }
        if keepsVIN && trimmedVIN.isEmpty { return "A vehicle identified by its VIN keeps a VIN." }
        if yearValue == nil { return "Enter the model year." }
        let make = make.trimmingCharacters(in: .whitespaces), model = model.trimmingCharacters(in: .whitespaces)
        if make.isEmpty || make.count > 64 { return "Enter the make." }
        if model.isEmpty || model.count > 64 { return "Enter the model." }
        for (attribute, value) in values where !value.trimmingCharacters(in: .whitespaces).isEmpty {
            let text = value.trimmingCharacters(in: .whitespaces)
            if text.count > 100 { return "\(attribute.title) is too long." }
            if attribute == .productionDate, text.range(of: #"^[0-9]{4}-(0[1-9]|1[0-2])$"#, options: .regularExpression) == nil {
                return "Production date is YYYY-MM."
            }
        }
        return nil
    }

    var attributes: [String: V1.Attribute] {
        var result: [String: V1.Attribute] = [:]
        for attribute in VehicleAttribute.allCases {
            let text = values[attribute]?.trimmingCharacters(in: .whitespaces) ?? ""
            if notApplicable.contains(attribute) {
                result[attribute.rawValue] = V1.Attribute(state: .notApplicable, value: nil)
            } else if !text.isEmpty {
                result[attribute.rawValue] = .known(text)
            } else {
                result[attribute.rawValue] = .unknown
            }
        }
        return result
    }

    struct Create: Encodable {
        let vin: String?
        let year: Int
        let make: String
        let model: String
        let attributes: [String: V1.Attribute]
        let source: String
    }

    struct Patch: Encodable {
        let version: Int
        let vin: String?
        let year: Int
        let make: String
        let model: String
        let attributes: [String: V1.Attribute]

        func encode(to encoder: Encoder) throws {
            var c = encoder.container(keyedBy: CodingKeys.self)
            try c.encode(version, forKey: .version)
            try c.encode(vin, forKey: .vin)   // null clears the VIN
            try c.encode(year, forKey: .year)
            try c.encode(make, forKey: .make)
            try c.encode(model, forKey: .model)
            try c.encode(attributes, forKey: .attributes)
        }
        private enum CodingKeys: String, CodingKey { case version, vin, year, make, model, attributes }
    }

    func create() -> Create? {
        guard problem == nil, let year = yearValue else { return nil }
        let vin = Self.normalizedVIN(vin)
        return Create(vin: vin.isEmpty ? nil : vin, year: year, make: make.trimmingCharacters(in: .whitespaces),
                      model: model.trimmingCharacters(in: .whitespaces), attributes: attributes, source: source)
    }

    func patch(version: Int) -> Patch? {
        guard problem == nil, let year = yearValue else { return nil }
        let vin = Self.normalizedVIN(vin)
        return Patch(version: version, vin: vin.isEmpty ? nil : vin, year: year,
                     make: make.trimmingCharacters(in: .whitespaces), model: model.trimmingCharacters(in: .whitespaces),
                     attributes: attributes)
    }
}

/// An edit of a saved vehicle: the version the form was built from is the version sent. After a conflict
/// the form is rebuilt from the vehicle as it now is, so nothing saved elsewhere is overwritten unseen.
nonisolated struct VehicleEdit: Equatable {
    private(set) var base: V1.Vehicle
    var draft: VehicleDraft

    init(vehicle: V1.Vehicle) {
        base = vehicle
        draft = VehicleDraft(vehicle: vehicle)
    }

    func patch() -> VehicleDraft.Patch? { draft.patch(version: base.version) }

    /// The technician sees the fresh values before saving again; their unsaved changes are dropped.
    mutating func rebase(on fresh: V1.Vehicle) {
        guard fresh.id == base.id else { return }
        base = fresh
        draft = VehicleDraft(vehicle: fresh)
    }
}

/// The vehicle the technician is working on in this workspace: the snapshot they confirmed and the vehicle
/// version it binds to. Kept on the device only; the server is the record of the snapshot.
nonisolated struct ActiveVehicle: Codable, Equatable {
    let vehicleID: String
    let snapshotID: String
    let vehicleVersion: Int

    /// Confirmed only while the vehicle is unchanged and not archived; any edit or restore needs a new confirmation.
    func isCurrent(for vehicle: V1.Vehicle) -> Bool {
        vehicle.id == vehicleID && vehicle.version == vehicleVersion && !vehicle.isArchived
    }
}

/// What each Garage failure tells the technician, and what the screen should do next.
nonisolated enum GarageOutcome: Equatable {
    /// Someone else changed the vehicle: reload and review again.
    case reload(String)
    /// Show the message; nothing else to do.
    case message(String)
    /// The VIN belongs to a saved vehicle (`vehicle_id`): offer to open it.
    case existing(vehicleID: String?, archived: Bool, message: String)
    /// The session is over.
    case signedOut

    static func from(_ failure: V1.Failure) -> GarageOutcome {
        switch failure {
        case .unauthorized:
            return .signedOut
        case .conflict(let code, let details):
            switch code {
            case "vehicle_version_conflict":
                return .reload("This vehicle changed on another device. It has been reloaded; review it and try again.")
            case "vehicle_vin_exists":
                return .existing(vehicleID: details["vehicle_id"], archived: false,
                                 message: "A vehicle with this VIN is already in this Garage.")
            case "vehicle_archived_vin":
                return .existing(vehicleID: details["vehicle_id"], archived: true,
                                 message: "A vehicle with this VIN is archived in this Garage. Restore it instead.")
            case "vehicle_archived":
                return .reload("This vehicle is archived. Restore it to use or change it.")
            case "vehicle_not_archived":
                return .reload("This vehicle is already restored.")
            default:
                return .reload("This vehicle changed. It has been reloaded; try again.")
            }
        case .invalid(let code, _):
            switch code {
            case "vin_invalid": return .message("That VIN is not valid. Check it, or enter the vehicle manually.")
            default: return .message("Some details are not valid. Check them and try again.")
            }
        case .notFound:
            return .reload("This vehicle is no longer in this workspace.")
        case .rateLimited:
            return .message("Too many VIN lookups. Wait a minute, or enter the vehicle manually.")
        case .unavailable(let code, _) where code == "decoder_unavailable":
            return .message("VIN lookup is unavailable right now. Enter the vehicle manually.")
        case .transport:
            return .message("You appear to be offline. Connect and try again.")
        default:
            return .message("CARVIS is unavailable right now. Try again shortly.")
        }
    }
}
