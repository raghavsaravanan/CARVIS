#if DEBUG
import Foundation

/// The Design Lab's fixture world: the people, workspaces, vehicles, jobs, observations, invitations and conversations
/// the fixture backend (`LabFixtureServer`) serves. Every value is simulated. Names and values come from the repository's
/// synthetic fixtures where they exist (`backend/brain/fixtures/simmotors-shop.jobs.json`, `sim-one.draft.json`); people
/// and the rest are invented and use `.example` addresses. Pure Foundation, Debug only (ios/Tests/LabFixtureTests.swift).

/// Whose session the lab opens (`-CARVISLabPersona`).
nonisolated enum LabPersona: String, CaseIterable, Sendable {
    case technician, owner, personal
}

/// What the fixture backend answers (`-CARVISLabState`).
nonisolated enum LabState: String, CaseIterable, Sendable {
    case normal, empty, offline, error
}

/// Deterministic UUID-shaped IDs from a tag (FNV-1a), so every launch and every test sees the same IDs.
nonisolated enum LabID {
    static func make(_ tag: String) -> String {
        func fnv(_ seed: UInt64) -> UInt64 {
            var hash = seed
            for byte in tag.utf8 {
                hash ^= UInt64(byte)
                hash = hash &* 0x0000_0100_0000_01b3
            }
            return hash
        }
        let digits = Array(hex(fnv(0xcbf2_9ce4_8422_2325)) + hex(fnv(0x8422_2325_cbf2_9ce4)))
        func part(_ range: Range<Int>) -> String { String(digits[range]) }
        return "\(part(0..<8))-\(part(8..<12))-7\(part(13..<16))-8\(part(17..<20))-\(part(20..<32))"
    }

    private static func hex(_ value: UInt64) -> String {
        let text = String(value, radix: 16)
        return String(repeating: "0", count: 16 - text.count) + text
    }
}

nonisolated enum LabTime {
    static func iso(_ date: Date) -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.string(from: date)
    }

    static func ago(_ now: Date, days: Double = 0, hours: Double = 0, minutes: Double = 0) -> String {
        iso(now.addingTimeInterval(-(minutes * 60 + hours * 3600 + days * 86_400)))
    }

    static func ahead(_ now: Date, days: Double) -> String { iso(now.addingTimeInterval(days * 86_400)) }
}

// MARK: People and workspaces

nonisolated struct LabPerson: Equatable, Sendable {
    let key: String
    let id: String
    let email: String
    let displayName: String?
}

nonisolated enum LabPeople {
    static let dana = person("dana", "dana.ortiz@simmotors.example", "Dana Ortiz")
    static let jordan = person("jordan", "jordan.lee@simmotors.example", "Jordan Lee")
    static let riley = person("riley", "riley.chen@personal.example", "Riley Chen")
    static let sam = person("sam", "sam.patel@simmotors.example", "Sam Patel")
    static let morgan = person("morgan", "morgan.reyes@simmotors.example", "Morgan Reyes")
    /// No display name: the app shows the email.
    static let alex = person("alex", "alex.kim@simmotors.example", nil)

    static func of(_ persona: LabPersona) -> LabPerson {
        switch persona {
        case .technician: jordan
        case .owner: dana
        case .personal: riley
        }
    }

    private static func person(_ key: String, _ email: String, _ name: String?) -> LabPerson {
        LabPerson(key: key, id: LabID.make("user/\(key)"), email: email, displayName: name)
    }
}

nonisolated struct LabWorkspace: Equatable, Sendable {
    let id: String
    let kind: String
    let name: String
    let simulated: Bool
    let demonstration: Bool
    let createdAt: String
}

nonisolated struct LabMembership: Equatable, Sendable {
    let workspaceID: String
    let userID: String
    var role: String
}

nonisolated enum LabWorkspaces {
    static let shopID = LabID.make("workspace/simmotors")
    static func personalID(_ person: LabPerson) -> String { LabID.make("workspace/personal/\(person.key)") }

    /// `-CARVISLabDemoShop YES` makes SimMotors a demonstration shop, which takes invitations (for the invite flow).
    static var shop: LabWorkspace {
        LabWorkspace(id: shopID, kind: "shop", name: "SimMotors", simulated: true,
                     demonstration: UserDefaults.standard.bool(forKey: "CARVISLabDemoShop"), createdAt: "2026-09-01T08:00:00Z")
    }

    static func personal(_ person: LabPerson) -> LabWorkspace {
        LabWorkspace(id: personalID(person), kind: "personal", name: "Personal", simulated: true, demonstration: false,
                     createdAt: "2026-09-01T08:00:00Z")
    }
}

// MARK: Vehicles

nonisolated struct LabAttribute: Equatable, Sendable {
    let state: String
    let value: String?

    static let unknown = LabAttribute(state: "unknown", value: nil)
    static let notApplicable = LabAttribute(state: "not_applicable", value: nil)
    static func known(_ value: String) -> LabAttribute { LabAttribute(state: "known", value: value) }
}

nonisolated struct LabVehicle: Equatable, Sendable {
    let id: String
    let workspaceID: String
    var vin: String?
    var year: Int
    var make: String
    var model: String
    var attributes: [String: LabAttribute]
    var source: String
    var version: Int
    var archivedAt: String?

    static let attributeNames = ["engine", "drivetrain", "transmission", "trim", "market", "wheel_size",
                                 "production_date", "production_plant"]

    static func attributes(_ known: [String: String] = [:], notApplicable: Set<String> = []) -> [String: LabAttribute] {
        var result: [String: LabAttribute] = [:]
        for name in attributeNames {
            if let value = known[name] {
                result[name] = .known(value)
            } else {
                result[name] = notApplicable.contains(name) ? .notApplicable : .unknown
            }
        }
        return result
    }

    var trim: String? { attributes["trim"].flatMap { $0.state == "known" ? $0.value : nil } }
}

nonisolated struct LabSnapshot: Equatable, Sendable {
    let id: String
    let workspaceID: String
    let vehicleID: String
    let vehicleVersion: Int
    let year: Int
    let make: String
    let model: String
    let trim: String?
    let confirmedAt: String
}

// MARK: Jobs, observations, invitations

nonisolated struct LabJob: Equatable, Sendable {
    let id: String
    let workspaceID: String
    let vehicleID: String
    var vehicleSnapshotID: String?
    let title: String
    let reference: String?
    var assigneeUserID: String?
    var status: String
    let createdBy: String
    let createdAt: String
    var startedAt: String?
    var completedAt: String?
    var completedBy: String?
    var completionSummary: String?
    var version: Int
    let simulated: Bool
}

nonisolated struct LabObservation: Equatable, Sendable {
    let id: String
    let workspaceID: String
    let workOrderID: String
    let authorUserID: String
    let text: String?
    let createdAt: String
    var acknowledgedBy: String?
    var acknowledgedAt: String?
    let simulated: Bool
}

nonisolated struct LabInvitation: Equatable, Sendable {
    let id: String
    let workspaceID: String
    var status: String
    let createdBy: String
    let createdAt: String
    let expiresAt: String
    var revokedAt: String?
    var acceptedBy: String?
    var acceptedAt: String?
    let simulated: Bool
}

// MARK: Conversations

/// One cited source of the synthetic Sim One manual (`backend/brain/fixtures/sim-one.draft.json`).
nonisolated struct LabSource: Equatable, Sendable {
    let key: String
    let page: Int
    let section: String
    let table: String?
    let conditions: [String]?

    var evidenceID: String { LabID.make("evidence/\(key)") }

    static let title = "SimMotors Sim One service manual (simulated, not a real vehicle)"
    static let publisher = "SimMotors (fictional)"
    static let revision = "1"

    static let wheelTorqueFront = LabSource(key: "wheel-torque-front", page: 12, section: "Wheels", table: "Tightening torques",
                                            conditions: nil)
    static let wheelTorqueRear = LabSource(key: "wheel-torque-rear", page: 12, section: "Wheels", table: "Tightening torques",
                                           conditions: nil)
    static let wheelInstallation = LabSource(key: "wheel-installation", page: 13, section: "Front wheel installation",
                                             table: nil, conditions: nil)
    static let rideHeightSport = LabSource(key: "ride-height-sport", page: 20, section: "Suspension", table: "Ride height",
                                           conditions: ["Sim Sport"])
}

nonisolated struct LabFeedback: Equatable, Sendable {
    let id: String
    let kind: String
    let comment: String?
    let createdAt: String
}

nonisolated struct LabTurn: Equatable, Sendable {
    let id: String
    let createdAt: String
    let outcome: String
    let refusalReason: String?
    let question: String?
    let answer: String?
    let textAvailable: Bool
    let sources: [LabSource]
    var feedback: LabFeedback?

    /// The `status` of a question reply for this turn.
    var replyStatus: String {
        switch outcome {
        case "answered": "answered"
        case "clarification": "clarification"
        default: refusalReason ?? outcome
        }
    }
}

nonisolated struct LabConversation: Equatable, Sendable {
    let id: String
    let userID: String
    let workspaceID: String
    let snapshotID: String
    var status: String
    var endReason: String?
    let createdAt: String
    var lastActivityAt: String
    var endedAt: String?
    var turns: [LabTurn]
}

/// What CARVIS answers in the lab. Values are the synthetic manual's own (front 143 N·m, rear 151 N·m, Sim Sport front
/// ride height 731 mm); every text starts with the server's "Simulated data. " label.
nonisolated enum LabAnswers {
    static let label = "Simulated data. "

    struct Reply {
        let outcome: String
        let refusalReason: String?
        let text: String
        let sources: [LabSource]
    }

    static func reply(to question: String, vehicle: String) -> Reply {
        let text = question.lowercased()
        if text.contains("refuse") {
            return Reply(outcome: "refused", refusalReason: "unsupported",
                         text: label + "CARVIS has no record that answers this for the \(vehicle), so it did not answer.",
                         sources: [])
        }
        if text.contains("clarify") {
            return Reply(outcome: "clarification", refusalReason: nil,
                         text: label + "Front or rear axle? The wheel nut torque differs between them.", sources: [])
        }
        if text.contains("torque") {
            if text.contains("rear") {
                return Reply(outcome: "answered", refusalReason: nil,
                             text: label + "The rear wheel nut installation torque for the \(vehicle) is 151 newton meters.",
                             sources: [.wheelTorqueRear])
            }
            return Reply(outcome: "answered", refusalReason: nil,
                         text: label + "The front wheel nut installation torque for the \(vehicle) is 143 newton meters. "
                            + "Tighten the nuts in a star pattern with a torque wrench.",
                         sources: [.wheelTorqueFront, .wheelInstallation])
        }
        if text.contains("height") {
            return Reply(outcome: "answered", refusalReason: nil,
                         text: label + "The front ride height of the \(vehicle) Sim Sport is 731 millimeters.",
                         sources: [.rideHeightSport])
        }
        return Reply(outcome: "refused", refusalReason: "unsupported",
                     text: label + "CARVIS has no record that answers this for the \(vehicle), so it did not answer.",
                     sources: [])
    }
}

// MARK: The world

nonisolated struct LabWorld: Equatable, Sendable {
    var me: LabPerson
    var workspaces: [LabWorkspace]
    var memberships: [LabMembership]
    var people: [LabPerson]
    var vehicles: [LabVehicle]
    var snapshots: [LabSnapshot]
    var jobs: [LabJob]
    var observations: [LabObservation]
    var invitations: [LabInvitation]
    var conversations: [LabConversation]
    /// The account is being deleted: every route but the three account routes answers 401.
    var deleting: Bool
    var deleteAfter: String?
    /// A sequence for IDs of things created while the lab runs.
    var created = 0

    /// The caller's workspaces, in the order they were added.
    var myWorkspaces: [(workspace: LabWorkspace, role: String)] {
        workspaces.compactMap { workspace in
            memberships.first { $0.workspaceID == workspace.id && $0.userID == me.id }.map { (workspace, $0.role) }
        }
    }

    func role(in workspaceID: String) -> String? {
        memberships.first { $0.workspaceID == workspaceID && $0.userID == me.id }?.role
    }

    func workspace(_ id: String) -> LabWorkspace? { workspaces.first { $0.id == id } }

    func person(_ id: String) -> LabPerson? { people.first { $0.id == id } }

    mutating func newID(_ kind: String) -> String {
        created += 1
        return LabID.make("lab-created/\(kind)/\(created)")
    }

    // MARK: Seed

    static func seed(persona: LabPersona, screen: String?, now: Date) -> LabWorld {
        let me = LabPeople.of(persona)
        let shop = LabWorkspaces.shop
        let dana = LabPeople.dana, jordan = LabPeople.jordan, riley = LabPeople.riley
        let sam = LabPeople.sam, morgan = LabPeople.morgan, alex = LabPeople.alex

        // Workspaces: technician and owner have the shop and their personal workspace; the personal user has only their
        // own, plus the shop as a member on the workspace chooser (so it shows two rows).
        let personalUserInShop = persona == .personal && screen == "workspaces"
        var workspaces: [LabWorkspace]
        switch persona {
        case .technician: workspaces = [shop, LabWorkspaces.personal(jordan)]
        case .owner: workspaces = [shop, LabWorkspaces.personal(dana)]
        case .personal: workspaces = [LabWorkspaces.personal(riley)] + (personalUserInShop ? [shop] : [])
        }
        var memberships = [LabMembership(workspaceID: shop.id, userID: dana.id, role: "owner"),
                           LabMembership(workspaceID: shop.id, userID: morgan.id, role: "admin"),
                           LabMembership(workspaceID: shop.id, userID: jordan.id, role: "member"),
                           LabMembership(workspaceID: shop.id, userID: sam.id, role: "member"),
                           LabMembership(workspaceID: shop.id, userID: alex.id, role: "member")]
        if personalUserInShop { memberships.append(LabMembership(workspaceID: shop.id, userID: riley.id, role: "member")) }
        for person in [dana, jordan, riley] {
            memberships.append(LabMembership(workspaceID: LabWorkspaces.personalID(person), userID: person.id, role: "owner"))
        }

        // Vehicles: the fixture shop's Sim One and Sim Two, plus an unconfirmed and an archived one.
        let simOne = LabVehicle(id: LabFixtureIDs.simOne, workspaceID: shop.id, vin: nil, year: 2021, make: "SimMotors",
                                model: "Sim One",
                                attributes: LabVehicle.attributes(["trim": "Sim Sport", "engine": "2.0 L (simulated)",
                                                                   "drivetrain": "FWD"], notApplicable: ["production_plant"]),
                                source: "manual", version: 1, archivedAt: nil)
        let simTwo = LabVehicle(id: LabFixtureIDs.simTwo, workspaceID: shop.id, vin: "SMLAB1A2B3C4D5E6F", year: 2019,
                                make: "SimMotors", model: "Sim Two", attributes: LabVehicle.attributes(),
                                source: "vin_decode", version: 1, archivedAt: nil)
        let simThree = LabVehicle(id: LabFixtureIDs.simThree, workspaceID: shop.id, vin: nil, year: 2022, make: "SimMotors",
                                  model: "Sim Three", attributes: LabVehicle.attributes(["trim": "Sim Base"]),
                                  source: "manual", version: 2, archivedAt: nil)
        let simClassic = LabVehicle(id: LabID.make("vehicle/shop/sim-classic"), workspaceID: shop.id, vin: nil, year: 2016,
                                    make: "SimMotors", model: "Sim Classic", attributes: LabVehicle.attributes(),
                                    source: "manual", version: 3, archivedAt: "2026-11-02T16:00:00Z")
        var vehicles = [simOne, simTwo, simThree, simClassic]
        var snapshots = [snapshot(simOne, confirmedAt: "2026-12-01T08:01:00Z"),
                         snapshot(simTwo, confirmedAt: "2026-11-05T13:10:00Z")]
        for person in [dana, jordan, riley] {
            let own = LabVehicle(id: LabFixtureIDs.personalCar(person), workspaceID: LabWorkspaces.personalID(person), vin: nil,
                                 year: 2021, make: "SimMotors", model: "Sim One",
                                 attributes: LabVehicle.attributes(["trim": "Sim Sport", "drivetrain": "FWD"]),
                                 source: "manual", version: 1, archivedAt: nil)
            vehicles.append(own)
            snapshots.append(snapshot(own, confirmedAt: "2026-12-02T18:30:00Z"))
        }
        vehicles.append(LabVehicle(id: LabID.make("vehicle/personal/riley/wagon"), workspaceID: LabWorkspaces.personalID(riley),
                                   vin: nil, year: 2018, make: "SimMotors", model: "Sim Wagon",
                                   attributes: LabVehicle.attributes(), source: "manual", version: 1, archivedAt: nil))

        let oneSnap = snapshots[0].id, twoSnap = snapshots[1].id
        var jobs: [LabJob] = []
        var observations: [LabObservation] = []
        func job(_ name: String, _ vehicle: String, _ title: String, _ reference: String?, _ assignee: String?, _ status: String,
                 created: String, started: String? = nil, completed: String? = nil, summary: String? = nil,
                 snapshot: String? = nil, version: Int = 1) {
            jobs.append(LabJob(id: LabID.make("job/\(name)"), workspaceID: shop.id, vehicleID: vehicle,
                               vehicleSnapshotID: started == nil ? nil : snapshot, title: title, reference: reference,
                               assigneeUserID: assignee, status: status, createdBy: dana.id, createdAt: created,
                               startedAt: started, completedAt: completed, completedBy: completed == nil ? nil : assignee,
                               completionSummary: summary, version: version, simulated: true))
        }
        func observe(_ name: String, job: String, author: String, _ text: String?, at: String, acknowledged: String? = nil) {
            observations.append(LabObservation(id: LabID.make("observation/\(name)"), workspaceID: shop.id,
                                               workOrderID: LabID.make("job/\(job)"), authorUserID: author, text: text,
                                               createdAt: at, acknowledgedBy: acknowledged == nil ? nil : dana.id,
                                               acknowledgedAt: acknowledged, simulated: true))
        }
        // The fixture shop's jobs (simmotors-shop.jobs.json), assigned to the technician.
        job("front-brake-pads", simOne.id, "Front brake pads", "SIM-RO-1001", jordan.id, "completed",
            created: "2026-09-14T08:05:00Z", started: "2026-09-14T09:10:00Z", completed: "2026-09-14T11:40:00Z",
            summary: "Simulated: replaced the front brake pads, cleaned the caliper slides and road tested the car.",
            snapshot: oneSnap, version: 3)
        observe("front-pads-worn", job: "front-brake-pads", author: jordan.id,
                "Simulated: the front pads had worn down to the wear indicator.", at: "2026-09-14T09:35:00Z",
                acknowledged: "2026-09-14T10:02:00Z")
        job("oil-service", simOne.id, "Oil and filter service", "SIM-RO-1002", jordan.id, "completed",
            created: "2026-10-20T07:50:00Z", started: "2026-10-20T08:15:00Z", completed: "2026-10-20T09:00:00Z",
            summary: "Simulated: changed the oil and the filter, checked the fluid levels and reset the service reminder.",
            snapshot: oneSnap, version: 3)
        job("battery-check", simTwo.id, "Battery check", "SIM-RO-1003", jordan.id, "completed",
            created: "2026-11-05T13:00:00Z", started: "2026-11-05T13:20:00Z", completed: "2026-11-05T14:05:00Z",
            summary: "Simulated: tested the battery, cleaned both terminals and refitted the clamps.", snapshot: twoSnap,
            version: 3)
        observe("terminal-corrosion", job: "battery-check", author: jordan.id,
                "Simulated: white corrosion on the negative battery terminal.", at: "2026-11-05T13:40:00Z",
                acknowledged: "2026-11-05T13:55:00Z")
        job("wiper-blades", simTwo.id, "Wiper blades", "SIM-RO-1004", jordan.id, "cancelled",
            created: "2026-11-20T10:00:00Z", version: 2)
        job("front-wheel-refit", simOne.id, "Front wheel removal and refit", "SIM-RO-1005", jordan.id,
            "in_progress", created: LabTime.ago(now, hours: 3), started: LabTime.ago(now, hours: 2.5), snapshot: oneSnap,
            version: 2)
        observe("wheel-nuts-loose", job: "front-wheel-refit", author: jordan.id,
                "Simulated: the front left wheel nuts were only hand tight when the car arrived.",
                at: LabTime.ago(now, hours: 2.25))
        job("tyre-rotation", simTwo.id, "Tyre rotation", "SIM-RO-1006", jordan.id, "scheduled",
            created: LabTime.ago(now, hours: 20))
        // More of the shop, so the manager sees several technicians and every status.
        job("brake-fluid-check", simOne.id, "Brake fluid check", "SIM-RO-1007", jordan.id, "scheduled",
            created: LabTime.ago(now, hours: 1))
        job("suspension-noise", simTwo.id, "Suspension noise check", "SIM-RO-1008", sam.id, "in_progress",
            created: LabTime.ago(now, hours: 4), started: LabTime.ago(now, hours: 1.5), snapshot: twoSnap, version: 2)
        observe("rear-knock", job: "suspension-noise", author: sam.id,
                "Simulated: a knock from the rear right over bumps.", at: LabTime.ago(now, hours: 1))
        observe("rear-bush", job: "suspension-noise", author: sam.id,
                "Simulated: the rear right bush looks split.", at: LabTime.ago(now, minutes: 40))
        job("cabin-filter", simThree.id, "Cabin air filter", nil, nil, "scheduled",
            created: LabTime.ago(now, minutes: 30))
        job("headlamp-aim", simThree.id, "Headlamp aim check", "SIM-RO-1009", sam.id, "completed",
            created: LabTime.ago(now, days: 1, hours: 2), started: LabTime.ago(now, days: 1, hours: 1),
            completed: LabTime.ago(now, days: 1), summary: "Simulated: checked and adjusted both headlamps.",
            snapshot: LabID.make("snapshot/sim-three/v1"), version: 3)
        observe("headlamp-note", job: "headlamp-aim", author: sam.id, nil, at: LabTime.ago(now, days: 1, minutes: 30),
                acknowledged: LabTime.ago(now, days: 1, minutes: 10))
        job("pre-delivery", simThree.id, "Pre-delivery inspection", "SIM-RO-1010", alex.id, "scheduled",
            created: LabTime.ago(now, hours: 6))

        let invitations = [
            LabInvitation(id: LabID.make("invitation/pending-1"), workspaceID: shop.id, status: "pending", createdBy: dana.id,
                          createdAt: LabTime.ago(now, days: 1), expiresAt: LabTime.ahead(now, days: 6), simulated: true),
            LabInvitation(id: LabID.make("invitation/pending-2"), workspaceID: shop.id, status: "pending", createdBy: dana.id,
                          createdAt: LabTime.ago(now, hours: 3), expiresAt: LabTime.ahead(now, days: 7), simulated: true),
            LabInvitation(id: LabID.make("invitation/accepted"), workspaceID: shop.id, status: "accepted", createdBy: dana.id,
                          createdAt: "2026-11-08T09:00:00Z", expiresAt: "2026-11-15T09:00:00Z", acceptedBy: alex.id,
                          acceptedAt: "2026-11-10T07:45:00Z", simulated: true),
            LabInvitation(id: LabID.make("invitation/revoked"), workspaceID: shop.id, status: "revoked", createdBy: dana.id,
                          createdAt: "2026-11-28T09:00:00Z", expiresAt: "2026-12-05T09:00:00Z",
                          revokedAt: "2026-12-01T10:00:00Z", simulated: true),
            LabInvitation(id: LabID.make("invitation/expired"), workspaceID: shop.id, status: "expired", createdBy: dana.id,
                          createdAt: "2026-11-01T09:00:00Z", expiresAt: "2026-11-08T09:00:00Z", simulated: true),
        ]

        let world = LabWorld(me: me, workspaces: workspaces, memberships: memberships,
                             people: [dana, jordan, riley, sam, morgan, alex], vehicles: vehicles, snapshots: snapshots,
                             jobs: jobs, observations: observations, invitations: invitations, conversations: [],
                             deleting: screen == "deletion", deleteAfter: screen == "deletion" ? LabTime.ahead(now, days: 29.5) : nil)
        var seeded = world
        seeded.conversations = conversations(world: world, now: now)
        return seeded
    }

    private static func snapshot(_ vehicle: LabVehicle, confirmedAt: String) -> LabSnapshot {
        LabSnapshot(id: LabID.make("snapshot/\(vehicle.id)/v\(vehicle.version)"), workspaceID: vehicle.workspaceID,
                    vehicleID: vehicle.id, vehicleVersion: vehicle.version, year: vehicle.year, make: vehicle.make,
                    model: vehicle.model, trim: vehicle.trim, confirmedAt: confirmedAt)
    }

    private static func conversations(world: LabWorld, now: Date) -> [LabConversation] {
        let shop = LabWorkspaces.shopID
        let oneSnap = world.snapshots[0].id, twoSnap = world.snapshots[1].id
        func personalSnap(_ person: LabPerson) -> String {
            world.snapshots.first { $0.vehicleID == LabFixtureIDs.personalCar(person) }!.id
        }
        func turn(_ tag: String, _ at: String, _ question: String?, vehicle: String = "2021 SimMotors Sim One",
                  answeredAs trigger: String? = nil, textAvailable: Bool = true,
                  feedback: LabFeedback? = nil) -> LabTurn {
            // `trigger` picks the reply without showing the trigger word in the question.
            let reply = LabAnswers.reply(to: trigger ?? question ?? "", vehicle: vehicle)
            return LabTurn(id: LabID.make("turn/\(tag)"), createdAt: at, outcome: reply.outcome,
                           refusalReason: reply.refusalReason, question: textAvailable ? question : nil,
                           answer: textAvailable ? reply.text : nil, textAvailable: textAvailable, sources: reply.sources,
                           feedback: feedback)
        }
        func conversation(_ tag: String, user: LabPerson, workspace: String, snapshot: String, open: Bool,
                          endReason: String? = nil, started: Date, turns: [LabTurn]) -> LabConversation {
            let last = turns.last?.createdAt ?? LabTime.iso(started)
            return LabConversation(id: LabID.make("conversation/\(tag)"), userID: user.id, workspaceID: workspace,
                                   snapshotID: snapshot, status: open ? "open" : "ended", endReason: open ? nil : endReason,
                                   createdAt: LabTime.iso(started), lastActivityAt: last,
                                   endedAt: open ? nil : last, turns: turns)
        }
        func at(_ base: Date, plus minutes: Double) -> String { LabTime.iso(base.addingTimeInterval(minutes * 60)) }

        let jordan = LabPeople.jordan, dana = LabPeople.dana, riley = LabPeople.riley
        let today = now.addingTimeInterval(-50 * 60)
        let yesterday = now.addingTimeInterval(-26 * 3600)
        let lastWeek = now.addingTimeInterval(-5 * 86_400)
        let lastMonth = now.addingTimeInterval(-40 * 86_400)

        // Newest first, as the server lists them.
        return [
            conversation("jordan/today", user: jordan, workspace: shop, snapshot: oneSnap, open: true, started: today, turns: [
                turn("jordan/today/1", at(today, plus: 1), "What is the front wheel nut torque?"),
                turn("jordan/today/2", at(today, plus: 4), "What is the front ride height?"),
                turn("jordan/today/3", at(today, plus: 9), "What is the cylinder head bolt torque sequence?", answeredAs: "refuse"),
            ]),
            conversation("jordan/yesterday", user: jordan, workspace: shop, snapshot: twoSnap, open: false,
                         endReason: "superseded", started: yesterday, turns: [
                turn("jordan/yesterday/1", at(yesterday, plus: 2), "Battery terminal clamp torque on the Sim Two?",
                     vehicle: "2019 SimMotors Sim Two", answeredAs: "refuse"),
            ]),
            conversation("jordan/last-week", user: jordan, workspace: shop, snapshot: oneSnap, open: false, endReason: "user",
                         started: lastWeek, turns: [
                turn("jordan/last-week/1", at(lastWeek, plus: 1), "Wheel nut torque?", answeredAs: "clarify"),
                turn("jordan/last-week/2", at(lastWeek, plus: 2), "Rear axle wheel nut torque",
                     feedback: LabFeedback(id: LabID.make("feedback/jordan/last-week/2"), kind: "unhelpful",
                                           comment: "Wanted the tightening pattern too.", createdAt: at(lastWeek, plus: 20))),
            ]),
            conversation("jordan/last-month", user: jordan, workspace: shop, snapshot: oneSnap, open: false, endReason: "user",
                         started: lastMonth, turns: [
                turn("jordan/last-month/1", at(lastMonth, plus: 1), "Front wheel nut torque", textAvailable: false),
            ]),
            conversation("jordan/personal", user: jordan, workspace: LabWorkspaces.personalID(jordan),
                         snapshot: personalSnap(jordan), open: false, endReason: "user", started: lastWeek, turns: [
                turn("jordan/personal/1", at(lastWeek, plus: 1), "Rear wheel nut torque"),
            ]),
            conversation("dana/today", user: dana, workspace: shop, snapshot: oneSnap, open: false, endReason: "user",
                         started: yesterday, turns: [
                turn("dana/today/1", at(yesterday, plus: 1), "Front wheel nut torque"),
            ]),
            conversation("riley/today", user: riley, workspace: LabWorkspaces.personalID(riley),
                         snapshot: personalSnap(riley), open: true, started: today, turns: [
                turn("riley/today/1", at(today, plus: 1), "What torque for the front wheel nuts?"),
                turn("riley/today/2", at(today, plus: 3), "And the ride height?",
                     feedback: LabFeedback(id: LabID.make("feedback/riley/today/2"), kind: "missing", comment: nil,
                                           createdAt: at(today, plus: 5))),
            ]),
            conversation("riley/last-week", user: riley, workspace: LabWorkspaces.personalID(riley),
                         snapshot: personalSnap(riley), open: false, endReason: "user", started: lastWeek, turns: [
                turn("riley/last-week/1", at(lastWeek, plus: 1), "How much oil does it take?", answeredAs: "refuse"),
                turn("riley/last-week/2", at(lastWeek, plus: 3), "What is the wheel nut torque?", answeredAs: "clarify"),
            ]),
            conversation("riley/last-month", user: riley, workspace: LabWorkspaces.personalID(riley),
                         snapshot: personalSnap(riley), open: false, endReason: "user", started: lastMonth, turns: [
                turn("riley/last-month/1", at(lastMonth, plus: 1), "Rear wheel nut torque", textAvailable: false),
            ]),
        ]
    }
}

nonisolated enum LabFixtureIDs {
    static let simOne = LabID.make("vehicle/shop/sim-one")
    static let simTwo = LabID.make("vehicle/shop/sim-two")
    static let simThree = LabID.make("vehicle/shop/sim-three")
    static func personalCar(_ person: LabPerson) -> String { LabID.make("vehicle/personal/\(person.key)/sim-one") }
}

// MARK: The session the lab opens

/// What `LabBackend.install()` writes before `SessionStore` starts: tokens or none, the saved workspace, the coverage
/// acknowledgements (SessionStore's defaults) and the active vehicles (GarageStore's `UserDefaults.standard`).
nonisolated struct LabSessionPlan: Equatable {
    static let selectionKey = "carvis.selectedWorkspace"
    static let installedKey = "carvis.accountsInstalled"
    static let coveragePrefix = "carvis.coverageAcknowledged"
    static let activePrefix = "carvis.activeVehicle"

    let signedIn: Bool
    let selectedWorkspaceID: String?
    /// Keys set true in the lab's defaults.
    let acknowledgedCoverageKeys: [String]
    /// `carvis.activeVehicle.<user>.<workspace>` → the confirmed snapshot, for `UserDefaults.standard`.
    let activeVehicles: [String: ActiveVehicle]

    init(persona: LabPersona, screen: String?, world: LabWorld) {
        let me = world.me
        signedIn = !["signin", "code", "codeerror", "youresin", "signedout", "launch"].contains(screen ?? "")
        let mine = world.myWorkspaces.map(\.workspace)
        let preferred = persona == .personal ? LabWorkspaces.personalID(me) : LabWorkspaces.shopID
        selectedWorkspaceID = signedIn && screen != "workspaces" && screen != "deletion" ? preferred : nil
        acknowledgedCoverageKeys = screen == "coverage" ? [] : mine.map { "\(Self.coveragePrefix).\(me.id).\($0.id)" }
        var active: [String: ActiveVehicle] = [:]
        for workspace in mine {
            let carID = workspace.kind == "shop" ? LabFixtureIDs.simOne : LabFixtureIDs.personalCar(me)
            guard let snapshot = world.snapshots.first(where: { $0.vehicleID == carID }) else { continue }
            active["\(Self.activePrefix).\(me.id).\(workspace.id)"] = ActiveVehicle(
                vehicleID: carID, snapshotID: snapshot.id, vehicleVersion: snapshot.vehicleVersion)
        }
        activeVehicles = active
    }

    /// Active-vehicle keys of lab people only, so a lab launch never touches a real user's saved vehicle.
    static func isLabActiveVehicleKey(_ key: String) -> Bool {
        [LabPeople.dana, LabPeople.jordan, LabPeople.riley].contains { key.hasPrefix("\(activePrefix).\($0.id).") }
    }
}
#endif
