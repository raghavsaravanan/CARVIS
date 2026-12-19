import Foundation

/// swiftc V1Contract.swift V1Vehicles.swift this file
/// Garage rules: a decode is a proposal, nothing unseen is sent as known, confirmation is per version, and
/// every 409 is explained.
@main
struct GarageTests {
    static func main() {
        var checks = 0
        func check(_ value: Bool, _ description: String) {
            precondition(value, description)
            checks += 1
        }
        func data(_ text: String) -> Data { Data(text.utf8) }
        func json(_ value: some Encodable) -> [String: Any] {
            try! JSONSerialization.jsonObject(with: try! JSONEncoder().encode(value)) as! [String: Any]
        }

        let vehicle = try! JSONDecoder().decode(V1.Vehicle.self, from: data(#"""
        {"id":"v1","workspace_id":"w","vin":"1HGCM82633A004352","year":2030,"make":"SimMotors","model":"QZX",
         "attributes":{"engine":{"state":"known","value":"2.0 L"},"drivetrain":{"state":"known","value":"FWD"},
                       "trim":{"state":"unknown","value":null},"market":{"state":"not_applicable"}},
         "source":"vin_decode","version":3,"archived_at":null,"created_at":"x","updated_at":"y","extra":true}
        """#))
        check(vehicle.title == "2030 SimMotors QZX" && vehicle.summary == "2.0 L · FWD", "title and summary")
        check(!vehicle.isArchived && vehicle.version == 3, "decoded")

        // Active vehicle: only the confirmed version, and never an archived vehicle.
        let active = ActiveVehicle(vehicleID: "v1", snapshotID: "s1", vehicleVersion: 3)
        check(active.isCurrent(for: vehicle), "confirmed version is current")
        let edited = try! JSONDecoder().decode(V1.Vehicle.self, from: data(#"{"id":"v1","workspace_id":"w","vin":null,"year":2030,"make":"SimMotors","model":"QZX","attributes":{},"source":"manual","version":4,"archived_at":null,"created_at":"x","updated_at":"y"}"#))
        check(!active.isCurrent(for: edited), "an edit needs a new confirmation")
        check(edited.summary == nil, "no summary without known values")
        let archived = try! JSONDecoder().decode(V1.Vehicle.self, from: data(#"{"id":"v1","workspace_id":"w","vin":null,"year":2030,"make":"SimMotors","model":"QZX","attributes":{},"source":"manual","version":3,"archived_at":"2026-12-01T00:00:00Z","created_at":"x","updated_at":"y"}"#))
        check(!active.isCurrent(for: archived) && archived.isArchived, "archived is never active")
        check(!ActiveVehicle(vehicleID: "v2", snapshotID: "s", vehicleVersion: 3).isCurrent(for: vehicle), "other vehicle")

        // A decode fills the form; empty provider values stay unknown; the source is recorded.
        let decode = try! JSONDecoder().decode(V1.DecodeResult.self, from: data(#"""
        {"vin":"1HGCM82633A004352","provider":"nhtsa_vpic","provisional":true,
         "proposal":{"year":2030,"make":"SimMotors","model":null,
                     "attributes":{"engine":{"state":"known","value":"2.0 L"},"trim":{"state":"unknown","value":null}}},
         "warnings":[{"code":"1","message":"Check digit does not match."}]}
        """#))
        var draft = VehicleDraft(decode: decode)
        check(draft.source == "vin_decode" && draft.make == "SimMotors" && draft.model.isEmpty, "proposal fills the form")
        check(draft.problem == "Enter the model.", "a proposal missing the model cannot be saved as is")
        draft.model = "QZX"
        check(draft.problem == nil, "reviewed proposal is valid")
        let created = json(draft.create()!)
        let attributes = created["attributes"] as! [String: [String: Any]]
        check(attributes["engine"]?["state"] as? String == "known" && attributes["engine"]?["value"] as? String == "2.0 L", "known kept")
        check(attributes["trim"]?["state"] as? String == "unknown" && attributes["trim"]?["value"] == nil, "unknown has no value")
        check(attributes.count == VehicleAttribute.allCases.count, "every attribute is sent with a state")
        check(created["source"] as? String == "vin_decode" && created["vin"] as? String == "1HGCM82633A004352", "source and vin")

        // Manual entry: input rules match the server's.
        var manual = VehicleDraft()
        check(manual.problem == "Enter the model year.", "year first")
        manual.year = "1899"
        check(manual.problem == "Enter the model year.", "year range")
        manual.year = "2031"; manual.make = "SimMotors"; manual.model = "Trail"
        check(manual.problem == nil && manual.create()?.vin == nil, "no VIN is allowed")
        manual.vin = "1hgcm8263-3a004352"
        check(manual.create()?.vin == "1HGCM82633A004352", "VIN normalized")
        manual.vin = "1HGCM82633A00435O"
        check(manual.problem != nil, "O is not a VIN character")
        manual.vin = ""
        manual.values[.productionDate] = "2030-13"
        check(manual.problem == "Production date is YYYY-MM.", "production date format")
        manual.values[.productionDate] = "2030-07"
        manual.notApplicable.insert(.wheelSize)
        let manualBody = json(manual.create()!)
        let manualAttributes = manualBody["attributes"] as! [String: [String: Any]]
        check(manualAttributes["production_date"]?["value"] as? String == "2030-07", "production date sent")
        check(manualAttributes["wheel_size"]?["state"] as? String == "not_applicable"
              && manualAttributes["wheel_size"]?["value"] == nil, "not applicable has no value")
        check(manualBody["source"] as? String == "manual", "manual source")
        manual.make = String(repeating: "x", count: 65)
        check(manual.create() == nil, "an invalid draft is never sent")

        check(VehicleDraft.isPlausibleVIN("1HGCM82633A004352"), "plausible VIN")
        for bad in ["", "1HGCM82633A00435", "1HGCM82633A0043521", "1HGCM82633A00435I", "1HGCM82633A00435Q", "1HGCM82633A00435é"] {
            check(!VehicleDraft.isPlausibleVIN(bad), "bad VIN \(bad)")
        }

        // Edit: round trip keeps states; PATCH sends the seen version and an explicit null to clear the VIN.
        var edit = VehicleDraft(vehicle: vehicle)
        check(edit.values[.engine] == "2.0 L" && edit.notApplicable.contains(.market) && edit.values[.trim] == nil,
              "saved states come back")
        edit.vin = ""
        let patch = json(edit.patch(version: vehicle.version)!)
        check(patch["version"] as? Int == 3, "the version the technician saw")
        check(patch.keys.contains("vin") && patch["vin"] is NSNull, "null clears the VIN")
        check((patch["attributes"] as! [String: [String: Any]])["market"]?["state"] as? String == "not_applicable",
              "not applicable kept")

        // Every 409 is visible and says what to do.
        check(GarageOutcome.from(.conflict(code: "vehicle_version_conflict", details: [:])).isReload, "version conflict reloads")
        check(GarageOutcome.from(.conflict(code: "vehicle_vin_exists", details: ["vehicle_id": "v9"]))
              == .existing(vehicleID: "v9", archived: false, message: "A vehicle with this VIN is already in this Garage."),
              "existing VIN offers the vehicle")
        if case .existing(let id, let archivedVIN, _) = GarageOutcome.from(.conflict(code: "vehicle_archived_vin",
                                                                                      details: ["vehicle_id": "v8"])) {
            check(id == "v8" && archivedVIN, "archived VIN offers restore")
        } else {
            check(false, "archived VIN")
        }
        for code in ["vehicle_archived", "vehicle_not_archived", "something_new"] {
            check(GarageOutcome.from(.conflict(code: code, details: [:])).isReload, "409 \(code) reloads visibly")
        }
        check(GarageOutcome.from(.unauthorized) == .signedOut, "401 signs out")
        check(GarageOutcome.from(.notFound).isReload, "404 reloads")
        check(GarageOutcome.from(.invalid(code: "vin_invalid", details: [:]))
              == .message("That VIN is not valid. Check it, or enter the vehicle manually."), "invalid VIN")
        check(GarageOutcome.from(.unavailable(code: "decoder_unavailable", retryable: true))
              == .message("VIN lookup is unavailable right now. Enter the vehicle manually."), "decoder down")
        check(GarageOutcome.from(.rateLimited) != GarageOutcome.from(.transport), "rate limit and offline differ")

        print("Garage checks passed: \(checks)")
    }
}

extension GarageOutcome {
    var isReload: Bool { if case .reload = self { true } else { false } }
}
