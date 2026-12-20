import Foundation

// Pure presentation rules for the phase 4 work screens (technician job flow, manager overview and jobs, team). Nothing
// here sends a request or changes data; the screens read these to decide what to show. Tested with `swiftc`
// (ios/Tests/WorkFlowTests.swift).

// MARK: Job lifecycle

/// Where a job is on its track: scheduled → in progress → completed. A cancelled job leaves the track.
nonisolated enum JobLifecycle {
    static let stages = ["Scheduled", "In progress", "Completed"]

    /// The stage reached (0, 1, 2), or nil when the job is off the track (cancelled, or a status this app can't show).
    static func reached(_ status: V1.Job.Status) -> Int? {
        switch status {
        case .scheduled: 0
        case .inProgress: 1
        case .completed: 2
        case .cancelled, .other: nil
        }
    }
}

// MARK: Dictation on the dial

/// What the dictation dial shows for one draft field, from the dictation machine's state. Only this field's own
/// session counts as listening; another field's or a confirmation window leaves this one waiting.
nonisolated enum DictationFace: Equatable, Sendable {
    case ready
    case starting
    case listening
    case finishing
    /// The microphone is busy elsewhere (the other field, or a voice confirmation).
    case elsewhere
    case unavailable(message: String, canRetry: Bool)

    static func of(_ state: DictationState, target: DictationTarget) -> DictationFace {
        switch state {
        case .idle: return .ready
        case .requestingPermission(let purpose):
            return purpose == .draft(target) ? .starting : .elsewhere
        case .listening(let purpose):
            return purpose == .draft(target) ? .listening : .elsewhere
        case .finishing(let purpose):
            return purpose == .draft(target) ? .finishing : .elsewhere
        case .unavailable(let reason):
            return .unavailable(message: reason.message, canRetry: reason.mayChange)
        }
    }

    var title: String {
        switch self {
        case .ready: "Tap to dictate"
        case .starting: "Starting the mic"
        case .listening: "Listening"
        case .finishing: "Finishing"
        case .elsewhere: "Mic in use"
        case .unavailable: "Dictation off"
        }
    }

    /// One short line under the title; nil when the title says it all.
    var detail: String? {
        switch self {
        case .ready: nil
        case .listening: "Tap the dial when you're done"
        case .unavailable(let message, _): message
        case .starting, .finishing, .elsewhere: nil
        }
    }

    /// The technician stopped talking: a live face ended in `ready`. The words heard become the read-back (J1).
    static func finishedSpeaking(from old: DictationFace, to new: DictationFace) -> Bool {
        old.isLive && new == .ready
    }

    /// The dial can be tapped: to start, to stop, or to try again.
    var tappable: Bool {
        switch self {
        case .ready, .listening, .starting: true
        case .unavailable(_, let canRetry): canRetry
        case .finishing, .elsewhere: false
        }
    }

    var isLive: Bool { self == .listening || self == .starting || self == .finishing }
}

// MARK: After a job

nonisolated enum JobFlowNext {
    /// The caller's next open job once `done` is finished: one in progress first, then the oldest scheduled. Never
    /// someone else's job, never the finished one.
    static func after(_ done: V1.Job, open: [V1.Job], me: String?) -> V1.Job? {
        guard let me else { return nil }
        let mine = open.filter { $0.id != done.id && $0.assigneeUserID == me }
        return mine.first { $0.status == .inProgress }
            ?? mine.filter { $0.status == .scheduled }.sorted { ($0.createdAt, $0.id) < ($1.createdAt, $1.id) }.first
    }
}

/// An observation as its author sees it: waiting for review, or read by a manager.
nonisolated enum NoteStatus {
    static func text(_ observation: V1.Observation) -> String {
        observation.isAcknowledged ? "Read by your manager" : "Waiting for review"
    }
}

// MARK: Manager job filters

/// The manager's Jobs filters, each with its count. "Review" holds the jobs with an observation no one has read yet.
nonisolated enum ManagerJobFilter: String, CaseIterable, Hashable, Sendable {
    case active, upcoming, review, done, all

    var title: String {
        switch self {
        case .active: "In progress"
        case .upcoming: "Upcoming"
        case .review: "Needs review"
        case .done: "Done"
        case .all: "All"
        }
    }

    func jobs(_ jobs: [V1.Job], observations: [String: [V1.Observation]]) -> [V1.Job] {
        switch self {
        case .active: return jobs.filter { $0.status == .inProgress }
        case .upcoming: return jobs.filter { $0.status == .scheduled }
        case .review: return jobs.filter { (observations[$0.id] ?? []).contains { !$0.isAcknowledged } }
        case .done: return jobs.filter { $0.status != .inProgress && $0.status != .scheduled }
        case .all: return jobs
        }
    }

    /// The filter a manager lands on: in progress when something is, else upcoming, else all.
    static func landing(_ jobs: [V1.Job]) -> ManagerJobFilter {
        if jobs.contains(where: { $0.status == .inProgress }) { return .active }
        if jobs.contains(where: { $0.status == .scheduled }) { return .upcoming }
        return .all
    }
}

// MARK: Team

nonisolated enum TeamRoster {
    /// Owners, then managers, then technicians; by shown name within each; "you" first among equals.
    static func ordered(_ members: [V1.Member], me: String?) -> [V1.Member] {
        func rank(_ role: String) -> Int { role == "owner" ? 0 : (role == "admin" ? 1 : 2) }
        return members.sorted {
            let a = (rank($0.role), $0.userID == me ? 0 : 1, PersonName.display(name: $0.displayName, email: $0.email).lowercased())
            let b = (rank($1.role), $1.userID == me ? 0 : 1, PersonName.display(name: $1.displayName, email: $1.email).lowercased())
            return a < b
        }
    }

    /// How a member is named on screen: their name, else the tidy local part of the email; never invented.
    static func name(_ member: V1.Member) -> String {
        PersonName.display(name: member.displayName, email: member.email)
    }
}

/// When an invitation stops working, in words: "Expires in 6 days", "Expires today", "Expired".
nonisolated enum InvitationExpiry {
    static func text(_ expiresAt: String, now: Date = Date()) -> String? {
        guard let date = V1.date(expiresAt) else { return nil }
        let seconds = date.timeIntervalSince(now)
        if seconds <= 0 { return "Expired" }
        let days = Int((seconds / 86_400).rounded(.down))
        switch days {
        case 0: return "Expires today"
        case 1: return "Expires tomorrow"
        default: return "Expires in \(days) days"
        }
    }
}

// MARK: Greeting

/// "Good morning, Dana": the first word of the person's own name only; no name, no comma. Never invented.
nonisolated enum Greeting {
    static func text(hour: Int, name: String?) -> String {
        let part = hour < 5 ? "Good evening" : (hour < 12 ? "Good morning" : (hour < 18 ? "Good afternoon" : "Good evening"))
        guard let first = name?.split(separator: " ").first, !first.isEmpty else { return part }
        return "\(part), \(first)"
    }
}
