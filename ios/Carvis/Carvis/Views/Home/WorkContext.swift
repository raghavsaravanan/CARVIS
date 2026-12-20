import Foundation

/// The home's one line of context and its next step, from the caller's open jobs and the confirmed vehicle only.
/// Nothing is created or changed here: choosing a job on another vehicle goes through the Garage's confirmation (the
/// contract's vehicle confirmation before technical answers), and the pick itself is a local preference.
/// Pure Foundation, tested with `swiftc` (ios/Tests/CallFeedTests.swift).
nonisolated enum WorkContext {
    enum Verb: Equatable { case resume, start }

    struct Next: Equatable {
        let verb: Verb
        let job: V1.Job
    }

    /// The job the technician is on: their pick while it is still open and theirs, else their job on the confirmed
    /// vehicle (in progress first), else their job in progress. Never someone else's job.
    static func current(_ open: [V1.Job], me: String?, activeVehicleID: String?, picked: String?) -> V1.Job? {
        let mine = open.filter { $0.assigneeUserID == me && me != nil && isOpen($0) }
        if let picked, let job = mine.first(where: { $0.id == picked }) { return job }
        let ranked = mine.sorted { rank($0) < rank($1) }
        if let activeVehicleID, let onVehicle = ranked.first(where: { $0.vehicleID == activeVehicleID }) { return onVehicle }
        return ranked.first { $0.status == .inProgress }
    }

    /// The step the home suggests: resume the current job if it is in progress, start it if scheduled; with no current
    /// job, the first of the caller's open jobs.
    static func next(current: V1.Job?, open: [V1.Job], me: String?) -> Next? {
        let job = current ?? open.filter { $0.assigneeUserID == me && me != nil && isOpen($0) }.sorted { rank($0) < rank($1) }.first
        guard let job else { return nil }
        return Next(verb: job.status == .inProgress ? .resume : .start, job: job)
    }

    /// "RO 1042 · Brake service": the repair order once (a reference that already says RO is not prefixed again) and
    /// the title as the server wrote it.
    static func label(_ job: V1.Job) -> String {
        job.heading
    }

    /// The repair order alone ("RO 1042"), for the context line.
    static func reference(_ job: V1.Job) -> String? {
        job.roLabel
    }

    /// True when choosing this job means confirming its vehicle first.
    static func needsConfirmation(_ job: V1.Job, activeVehicleID: String?) -> Bool {
        job.vehicleID != activeVehicleID
    }

    private static func isOpen(_ job: V1.Job) -> Bool { job.status == .inProgress || job.status == .scheduled }
    private static func rank(_ job: V1.Job) -> Int { job.status == .inProgress ? 0 : 1 }
}

/// Whether the home can reach CARVIS, from the problems its own reads already reported (jobs, Garage). Offline when a
/// read failed for lack of a connection; a fault when CARVIS answered with an error; fine otherwise. The Dial takes
/// the matching pose and the home never invites "Tap to talk" when a call could not work.
nonisolated enum HomeReach: Equatable {
    case reachable
    case offline
    case fault

    static func from(problems: [String?]) -> HomeReach {
        let found = problems.compactMap { $0 }.filter { !$0.isEmpty }
        guard !found.isEmpty else { return .reachable }
        return found.contains { $0.lowercased().contains("offline") } ? .offline : .fault
    }

    /// The Dial's pose for it; nil when reachable (the Dial follows voice state instead).
    var dialState: DialState? {
        switch self {
        case .reachable: nil
        case .offline: .unavailable("Offline")
        case .fault: .error(nil)
        }
    }

    /// One short title under the Dial.
    var title: String? {
        switch self {
        case .reachable: nil
        case .offline: "Offline"
        case .fault: "CARVIS can't be reached"
        }
    }
}
