import SwiftUI

// MARK: T01 · Your work today

/// The Workspace home's jobs section: the open jobs the server returns for the caller, a new job, and the full list.
struct WorkspaceJobsSection: View {
    let store: JobStore

    var body: some View {
        VStack(alignment: .leading, spacing: CarvisMetrics.tightGap) {
            JobSectionTitle(text: store.viewer.sectionTitle)
            if !store.isShop {
                CarvisCard(title: "Jobs need a shop",
                           detail: "Jobs are kept in a shop workspace. Switch to your shop from Profile to see your work.",
                           status: "Not available in a personal workspace", tone: .neutral)
            } else {
                if let problem = store.problem {
                    JobProblemBanner(problem: problem, retry: problem.isRetryable ? { Task { await store.reload() } } : nil)
                }
                if !store.loaded && store.loading {
                    ProgressView("Loading your jobs").font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
                } else if store.loaded && store.openJobs.isEmpty {
                    CarvisCard(title: "No open jobs", detail: store.viewer.emptyText, tone: .neutral)
                }
                ForEach(store.openJobs.prefix(5)) { job in
                    NavigationLink(value: JobRoute.job(job)) { JobRow(job: job, vehicle: vehicle(job), viewer: store.viewer) }
                        .buttonStyle(.plain)
                }
                if let unavailable = store.viewer.createUnavailable {
                    CarvisCard(title: "Start a job", detail: unavailable, status: "Not available in this view", tone: .neutral)
                } else {
                    NavigationLink(value: JobRoute.new) { Label("Start a job", systemImage: "plus") }
                        .buttonStyle(.carvisPrimary)
                }
                if store.loaded && !store.jobs.isEmpty {
                    NavigationLink("All jobs", value: JobRoute.all)
                        .buttonStyle(.carvisSecondary)
                }
            }
        }
    }

    private func vehicle(_ job: V1.Job) -> V1.Vehicle? { store.garage.vehicles.first { $0.id == job.vehicleID } }
}

/// Every job the server returns for the caller, open first.
struct JobsListView: View {
    let store: JobStore

    var body: some View {
        CarvisScreen(simulated: store.simulated) {
            CarvisScreenHeader(title: "Jobs", subtitle: store.viewer.listSubtitle)
            if let problem = store.problem {
                JobProblemBanner(problem: problem, retry: problem.isRetryable ? { Task { await store.reload() } } : nil)
            }
            if store.loaded && store.jobs.isEmpty {
                CarvisCard(title: "No jobs yet", detail: store.viewer.emptyText, tone: .neutral)
            }
            if !store.openJobs.isEmpty { JobSectionTitle(text: "Open") }
            ForEach(store.openJobs) { row($0) }
            if !store.closedJobs.isEmpty { JobSectionTitle(text: "Completed and cancelled") }
            ForEach(store.closedJobs) { row($0) }
        }
        .navigationTitle("Jobs")
        .navigationBarTitleDisplayMode(.inline)
        .task { await store.reload() }
        .refreshable { await store.reload() }
    }

    private func row(_ job: V1.Job) -> some View {
        NavigationLink(value: JobRoute.job(job)) {
            JobRow(job: job, vehicle: store.garage.vehicles.first { $0.id == job.vehicleID }, viewer: store.viewer)
        }
        .buttonStyle(.plain)
    }
}

private struct JobRow: View {
    let job: V1.Job
    let vehicle: V1.Vehicle?
    let viewer: JobViewer

    var body: some View {
        CarvisCard(title: job.heading,
                   detail: [vehicle?.title ?? "Vehicle in this shop's Garage", job.status.title, viewer.assignment(job)]
                       .joined(separator: " · "),
                   status: job.simulated ? "Simulated data · Not for repair" : nil,
                   tone: job.simulated ? .warning : .neutral) {
            Image(systemName: "chevron.right").foregroundStyle(CarvisColor.muted).accessibilityHidden(true)
        }
        .accessibilityHint("Opens the job")
    }
}

// MARK: New job (T05 "Start a job")

/// A job draft for one of this shop's vehicles: the title, an optional repair-order number. It is created
/// `scheduled`; starting it is a separate step that needs the vehicle confirmed.
struct NewJobView: View {
    let store: JobStore
    /// The created job and whether the current attempt accepted it; the caller decides whether to navigate.
    var opened: (V1.Job, Bool) -> Void
    @State private var vehicleID: String?
    @State private var title = ""
    @State private var reference = ""

    var body: some View {
        CarvisScreen(simulated: store.simulated) {
            CarvisScreenHeader(title: "Start a job", subtitle: "The job is saved as scheduled. You start it on a confirmed vehicle.")
            if store.garage.vehicles.isEmpty {
                CarvisCard(title: "No vehicles in this Garage",
                           detail: "Add the vehicle in Garage first. A job is always for one of this shop's vehicles.",
                           status: "Vehicle needed", tone: .warning)
            } else {
                JobSectionTitle(text: "Vehicle")
                ForEach(store.garage.vehicles) { vehicle in
                    Button { vehicleID = vehicle.id } label: {
                        CarvisCard(title: vehicle.title, detail: vehicle.summary,
                                   status: store.garage.isActive(vehicle) ? "Confirmed" : "Not confirmed yet",
                                   tone: store.garage.isActive(vehicle) ? .positive : .neutral) {
                            Image(systemName: vehicleID == vehicle.id ? "checkmark.circle.fill" : "circle")
                                .foregroundStyle(vehicleID == vehicle.id ? CarvisColor.green : CarvisColor.muted)
                                .accessibilityHidden(true)
                        }
                    }
                    .buttonStyle(.plain)
                    .accessibilityAddTraits(vehicleID == vehicle.id ? [.isButton, .isSelected] : .isButton)
                }
            }
            JobSectionTitle(text: "Job")
            JobTextField(title: "Job title, for example Front brake service", text: $title)
            JobTextField(title: "Repair-order number (optional)", text: $reference)
            if let problem = store.create.problem {
                JobProblemBanner(problem: problem, retry: nil)
            }
            Button(store.create.isSending ? "Saving…" : (store.create.problem?.isRetryable == true ? "Try again" : "Save job")) {
                Task {
                    if let result = await store.createJob(draftBody) { opened(result.job, result.accepted) }
                }
            }
            .buttonStyle(.carvisPrimary)
            .disabled(draftBody == nil || store.create.isSending)
            if draftBody == nil {
                Text(hint).font(CarvisFont.caption).foregroundStyle(CarvisColor.muted)
            }
        }
        .navigationTitle("New job")
        .navigationBarTitleDisplayMode(.inline)
        .onAppear {
            store.beginCreate()
            if vehicleID == nil { vehicleID = store.garage.active?.vehicleID ?? store.garage.vehicles.first?.id }
        }
        .task { if !store.garage.loaded { await store.garage.reload() } }
    }

    private var draftBody: JobCreateBody? {
        guard let vehicleID else { return nil }
        return JobCreateBody(vehicleID: vehicleID, title: title, reference: reference)
    }

    private var hint: String {
        if vehicleID == nil { return "Choose the vehicle." }
        return "A title is 1 to 120 characters; a repair-order number at most 40."
    }
}

// MARK: T06–T11 · One job

struct JobDetailView: View {
    @State private var model: JobDetailModel
    var openGarage: () -> Void
    @Environment(\.dismiss) private var dismiss
    @Environment(DictationController.self) private var dictation
    @State private var observationDraft = JobDraft()
    @State private var summaryDraft = JobDraft()
    @State private var finishing = false
    /// This screen, for the dictation controller (only the screen on top may capture).
    @State private var screenID = UUID()
    /// What each field held when dictation started; dictated words are added after it.
    @State private var observationBase = ""
    @State private var summaryBase = ""

    init(store: JobStore, job: V1.Job, openGarage: @escaping () -> Void) {
        _model = State(initialValue: store.detail(for: job))
        self.openGarage = openGarage
    }

    private var job: V1.Job { model.job }
    private var machine: JobDetailMachine { model.machine }

    var body: some View {
        CarvisScreen(simulated: job.simulated) {
            if model.gone {
                CarvisUnavailableView(title: "Job not available",
                                      message: "This job is no longer available to you. It may have been reassigned or removed.",
                                      actionTitle: "Back to jobs") { dismiss() }
            } else {
                CarvisScreenHeader(title: job.title, subtitle: subtitle)
                vehicleCard
                if let problem = machine.problem {
                    JobProblemBanner(problem: problem, retry: machine.canRetry ? { Task { await model.retry() } } : nil,
                                     openGarage: problem.next == .reconfirmVehicle ? openGarage : nil)
                }
                if let done = machine.done { doneCard(done) }
                switch job.status {
                case .scheduled: startSection
                case .inProgress: inProgressSection
                case .completed: completedSection
                case .cancelled:
                    CarvisCard(title: "Job cancelled", detail: "A cancelled job cannot be started or changed.", tone: .neutral)
                case .other:
                    CarvisCard(title: "Status not shown", detail: "Update CARVIS to work on this job.", tone: .neutral)
                }
                syncCard
                activitySection
            }
        }
        .navigationTitle(job.reference.map { "RO \($0)" } ?? "Job")
        .navigationBarTitleDisplayMode(.inline)
        .task { await model.load() }
        .refreshable { await model.load() }
        .onChange(of: machine.done) { _, done in
            if done == .observationSent { observationDraft = JobDraft() }
            if done == .completed { summaryDraft = JobDraft(); finishing = false }
        }
        .onAppear { dictation.screenAppeared(screenID, readBack: machine.readBack) }
        .onDisappear { dictation.screenLeft(screenID) }
        // Only the read-back waiting for confirmation may be confirmed by voice; sending or editing closes the window.
        .onChange(of: machine.readBack, initial: true) { _, readBack in
            if let readBack { dictation.readBackShown(readBack) } else { dictation.readBackHidden() }
        }
        .onChange(of: dictation.fill) { _, fill in
            guard let fill else { return }
            switch fill.target {
            case .observation:
                observationDraft = JobDraft(text: DictationText.merge(base: observationBase, heard: fill.text), source: .dictated)
            case .summary:
                summaryDraft = JobDraft(text: DictationText.merge(base: summaryBase, heard: fill.text), source: .dictated)
            }
        }
        .onChange(of: dictation.confirmation) { _, confirmation in
            // The same confirmation as the button, and only for the read-back still on screen.
            guard let confirmation, confirmation.readBack == machine.readBack else { return }
            switch confirmation.readBack.kind {
            case .observation: Task { await model.confirmObservation() }
            case .completion: Task { await model.confirmCompletion() }
            }
        }
    }

    private var subtitle: String {
        ([job.reference.map { "RO \($0)" }, job.status.title].compactMap { $0 }).joined(separator: " · ")
    }

    @ViewBuilder
    private var vehicleCard: some View {
        let confirmed: Bool = {
            if job.status != .scheduled { return job.vehicleSnapshotID != nil }
            if case .ready = model.startGate { return true }
            return false
        }()
        CarvisCard(title: model.vehicle?.title ?? "This job's vehicle",
                   detail: model.vehicle?.summary,
                   status: job.status == .scheduled ? (confirmed ? "Vehicle confirmed" : "Needs confirmation")
                                                     : (job.vehicleSnapshotID != nil ? "Confirmed for this job" : nil),
                   tone: confirmed ? .positive : .warning)
    }

    // T06 · Start job

    @ViewBuilder
    private var startSection: some View {
        switch model.startGate {
        case .ready:
            Text("CARVIS will keep this vehicle and job selected while you work.")
                .font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
            Button(machine.isSending ? "Starting…" : "Confirm and start") { Task { await model.start() } }
                .buttonStyle(.carvisPrimary)
                .disabled(machine.isSending)
        case .needsConfirmation(let reason):
            CarvisCard(title: "Confirm the vehicle first", detail: reason, status: "Start unavailable", tone: .warning)
            Button("Open Garage to confirm", action: openGarage)
                .buttonStyle(.carvisPrimary)
        case .notStartable(let reason):
            CarvisCard(title: "This job cannot be started", detail: reason, status: "Start unavailable", tone: .neutral)
        }
    }

    // T07–T10 · In progress, observation, finish

    @ViewBuilder
    private var inProgressSection: some View {
        switch machine.phase {
        case .reviewingObservation(let text, _):
            observationReview(text)
        case .reviewingCompletion(let summary, _):
            completionReview(summary)
        case .sending(.observe(let body, _)):
            observationReview(body.text)
        case .sending(.complete(let body)):
            completionReview(body.summary)
        default:
            if finishing {
                finishDraft
            } else {
                if model.isAssignee {
                    observationDraftSection
                } else {
                    CarvisCard(title: "Observations", detail: "Only the technician assigned to this job can send observations.",
                               status: model.assignment, tone: .neutral)
                }
                Button("Finish job") { finishing = true }
                    .buttonStyle(.carvisSecondary)
                    .disabled(machine.isSending || dictating(.observation))
            }
        }
    }

    private var observationDraftSection: some View {
        VStack(alignment: .leading, spacing: CarvisMetrics.tightGap) {
            JobSectionTitle(text: "New observation")
            JobTextEditor(title: "What did you find? For example: rear pads show wear.", draft: $observationDraft)
                .disabled(dictating(.observation))
            DraftInputNote(source: observationDraft.source,
                           count: observationDraft.text.trimmingCharacters(in: .whitespacesAndNewlines).unicodeScalars.count,
                           limit: JobText.observationLimit)
            DictationControls(target: .observation) { observationBase = observationDraft.text }
            Button("Review observation") { _ = model.reviewObservation(observationDraft) }
                .buttonStyle(.carvisPrimary)
                .disabled(JobText.stored(observationDraft.text, limit: JobText.observationLimit) == nil || machine.isSending
                          || dictating(.observation))
        }
    }

    private func observationReview(_ text: String) -> some View {
        VStack(alignment: .leading, spacing: CarvisMetrics.tightGap) {
            JobSectionTitle(text: "Check before sending")
            CarvisCard(title: text, detail: "Exactly this text is saved to the job.",
                       status: "Technician observation · Not an AI diagnosis", tone: .neutral)
            Text("Send this observation to your manager for review. It authorizes no additional repair.")
                .font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
            Button(machine.isSending ? "Sending…" : "Send to manager") { Task { await model.confirmObservation() } }
                .buttonStyle(.carvisPrimary)
                .disabled(machine.isSending)
            if machine.readBack != nil { VoiceConfirmControl(action: "sends this observation") }
            Button("Edit observation") { model.cancelReview() }
                .buttonStyle(.carvisSecondary)
                .disabled(machine.isSending)
        }
    }

    private var finishDraft: some View {
        VStack(alignment: .leading, spacing: CarvisMetrics.tightGap) {
            JobSectionTitle(text: "Finish the job")
            JobTextEditor(title: "Completion summary (optional): what was done.", draft: $summaryDraft)
                .disabled(dictating(.summary))
            DraftInputNote(source: summaryDraft.source,
                           count: summaryDraft.text.trimmingCharacters(in: .whitespacesAndNewlines).unicodeScalars.count,
                           limit: JobText.summaryLimit)
            DictationControls(target: .summary) { summaryBase = summaryDraft.text }
            Button("Review completion") { _ = model.reviewCompletion(summaryDraft) }
                .buttonStyle(.carvisPrimary)
                .disabled(summaryDraft.text.trimmingCharacters(in: .whitespacesAndNewlines).unicodeScalars.count > JobText.summaryLimit
                          || machine.isSending || dictating(.summary))
            Button("Keep job open") { dictation.stop(); finishing = false }
                .buttonStyle(.carvisSecondary)
        }
    }

    private func completionReview(_ summary: String?) -> some View {
        VStack(alignment: .leading, spacing: CarvisMetrics.tightGap) {
            JobSectionTitle(text: "Confirm completion")
            CarvisCard(title: job.heading, detail: "The job is marked complete by you.")
            if let summary {
                CarvisCard(title: "Summary to store", detail: summary, status: "Saved exactly as shown", tone: .neutral)
            } else {
                CarvisCard(title: "No summary", detail: "The job is completed without a summary.", tone: .neutral)
            }
            let sent = observations.count
            CarvisCard(title: "Observations", detail: sent == 0 ? "None sent" : "\(sent) sent to your manager", tone: .neutral)
            Button(machine.isSending ? "Completing…" : "Confirm completion") { Task { await model.confirmCompletion() } }
                .buttonStyle(.carvisPrimary)
                .disabled(machine.isSending)
            if machine.readBack != nil { VoiceConfirmControl(action: "completes this job") }
            Button("Keep job open") { model.cancelReview(); finishing = false }
                .buttonStyle(.carvisSecondary)
                .disabled(machine.isSending)
        }
    }

    private var observations: [V1.Observation] { model.observations }

    /// Dictation is starting, listening or finishing for this field: the field and its review wait for it.
    private func dictating(_ target: DictationTarget) -> Bool { dictation.machine.purpose == .draft(target) }

    // T11 · Job complete

    @ViewBuilder
    private var completedSection: some View {
        CarvisCard(title: "Saved in CARVIS", detail: job.completionSummary ?? "Completed without a summary.",
                   status: "Completed", tone: .positive)
    }

    @ViewBuilder
    private func doneCard(_ done: JobDetailMachine.Done) -> some View {
        switch done {
        case .started:
            CarvisCard(title: "Job started", detail: "This vehicle stays confirmed for the job.", status: "Saved")
        case .observationSent:
            CarvisCard(title: "Observation sent", detail: "Sent to your manager for review.", status: "Saved to job")
        case .completed:
            CarvisCard(title: "Job completed", detail: job.completionSummary, status: "Saved in CARVIS")
        }
    }

    private var syncCard: some View {
        CarvisCard(title: model.sync.title,
                   detail: model.sync.detail,
                   status: job.simulated ? "Simulated data · Not for repair" : "Shop system: \(model.sync.label)",
                   tone: job.simulated ? .warning : .neutral)
    }

    private var activitySection: some View {
        VStack(alignment: .leading, spacing: CarvisMetrics.tightGap) {
            JobSectionTitle(text: "Job activity")
            ForEach(model.activity) { item in
                CarvisCard(title: item.title, detail: item.detail, status: JobTime.text(item.at), tone: .neutral)
            }
        }
    }
}

// MARK: Small pieces

/// How the draft was entered, and its length. An edited dictated draft is typed again.
private struct DraftInputNote: View {
    let source: DraftSource
    let count: Int
    let limit: Int

    var body: some View {
        HStack {
            Text(count == 0 ? "" : (source == .dictated ? "Dictated on this iPhone · Check it before you review" : "Typed"))
            Spacer()
            Text("\(count) / \(limit)").foregroundStyle(count > limit ? CarvisColor.red : CarvisColor.muted)
        }
        .font(CarvisFont.caption)
        .foregroundStyle(CarvisColor.muted)
    }
}

/// Dictate into one draft field (on-device only), or the reason it is typing only. The listening state is always
/// visible while the microphone is on.
private struct DictationControls: View {
    @Environment(DictationController.self) private var dictation
    let target: DictationTarget
    /// Called just before a start, so the screen can keep what the field already holds.
    var willStart: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            switch dictation.state {
            case .unavailable(let reason):
                CarvisCard(title: "Voice drafting unavailable", detail: reason.message, status: "Typing only", tone: .neutral)
                if reason.mayChange {
                    Button("Try dictation again") { start() }.buttonStyle(.carvisSecondary)
                }
            case .requestingPermission(.draft(target)):
                status("Starting the microphone…", systemImage: "mic")
                Button("Stop", action: dictation.stop).buttonStyle(.carvisSecondary)
            case .listening(.draft(target)):
                status("Listening on this iPhone · Stops after \(Int(DictationMachine.draftLimit)) s", systemImage: "mic.fill")
                Button("Done", action: dictation.stop).buttonStyle(.carvisPrimary)
            case .finishing(.draft(target)):
                status("Microphone off · Finishing the last words", systemImage: "mic.slash")
            case .idle:
                Button { start() } label: { Label("Dictate", systemImage: "mic") }
                    .buttonStyle(.carvisSecondary)
                    .accessibilityHint("Speak your note. It is recognized on this iPhone only and fills this field.")
                if let refusal = dictation.machine.refusal, refusal != .noReadBack {
                    note(refusal.message)
                }
                note("Recognized on this iPhone only. No audio or transcript leaves the phone; you review the text first.")
            default:
                EmptyView()
            }
        }
        // The field is going away: its dictation stops with it.
        .onDisappear { if dictation.machine.purpose == .draft(target) { dictation.stop() } }
    }

    private func start() {
        willStart()
        dictation.startDraft(target)
    }

    private func status(_ text: String, systemImage: String) -> some View {
        Label(text, systemImage: systemImage)
            .font(CarvisFont.detail)
            .foregroundStyle(CarvisColor.green)
            .accessibilityAddTraits(.updatesFrequently)
    }

    private func note(_ text: String) -> some View {
        Text(text).font(CarvisFont.caption).foregroundStyle(CarvisColor.muted).fixedSize(horizontal: false, vertical: true)
    }
}

/// The voice confirmation window on a read-back: opened only by the technician, short, on-device, listening only for
/// "confirm". The tap button above always works.
private struct VoiceConfirmControl: View {
    @Environment(DictationController.self) private var dictation
    /// "sends this observation", "completes this job".
    let action: String

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            switch dictation.state {
            case .unavailable(let reason):
                Text("Voice confirmation unavailable: \(reason.message) Tap to confirm.")
                    .font(CarvisFont.caption).foregroundStyle(CarvisColor.muted)
                    .fixedSize(horizontal: false, vertical: true)
            case .requestingPermission(.confirm):
                Label("Starting the microphone…", systemImage: "mic").font(CarvisFont.detail)
            case .listening(.confirm):
                Label("Listening for “confirm” · \(Int(DictationMachine.confirmWindow)) s", systemImage: "mic.fill")
                    .font(CarvisFont.detail).foregroundStyle(CarvisColor.green)
                    .accessibilityAddTraits(.updatesFrequently)
                Text("Saying “confirm” \(action). Anything else does nothing.")
                    .font(CarvisFont.caption).foregroundStyle(CarvisColor.muted)
                Button("Stop listening", action: dictation.stop).buttonStyle(.carvisSecondary)
            case .idle:
                Button { dictation.openConfirmWindow() } label: { Label("Confirm by voice", systemImage: "mic") }
                    .buttonStyle(.carvisSecondary)
                    .accessibilityHint("Listens for a few seconds, on this iPhone only, for the word confirm.")
                if let refusal = dictation.machine.refusal {
                    Text(refusal.message).font(CarvisFont.caption).foregroundStyle(CarvisColor.muted)
                }
            default:
                EmptyView()
            }
        }
    }
}

private struct JobSectionTitle: View {
    let text: String
    var body: some View {
        Text(text).font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
            .accessibilityAddTraits(.isHeader)
            .padding(.top, 4)
    }
}

private struct JobProblemBanner: View {
    let problem: JobProblem
    var retry: (() -> Void)?
    var openGarage: (() -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(problem.message)
                .font(CarvisFont.detail)
                .foregroundStyle(CarvisColor.warning)
                .fixedSize(horizontal: false, vertical: true)
            if let retry {
                Button("Try again", action: retry).buttonStyle(.carvisSecondary)
            }
            if let openGarage {
                Button("Open Garage", action: openGarage).buttonStyle(.carvisSecondary)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.accentSoft, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
        .accessibilityElement(children: .contain)
    }
}

private struct JobTextField: View {
    let title: String
    @Binding var text: String

    var body: some View {
        TextField(title, text: $text)
            .font(CarvisFont.body)
            .padding(.horizontal, 16)
            .frame(minHeight: CarvisMetrics.control)
            .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous)
                .strokeBorder(CarvisColor.line, lineWidth: 1))
    }
}

/// A multi-line typed draft. Typing always marks the draft as typed.
private struct JobTextEditor: View {
    let title: String
    @Binding var draft: JobDraft

    var body: some View {
        TextField(title, text: Binding(get: { draft.text }, set: { draft = JobDraft(text: $0, source: .typed) }),
                  axis: .vertical)
            .lineLimit(3...8)
            .font(CarvisFont.body)
            .padding(14)
            .frame(minHeight: CarvisMetrics.control)
            .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous)
                .strokeBorder(CarvisColor.line, lineWidth: 1))
    }
}

/// "Dec 19, 10:04 AM" in the device's time zone; the server's text when it cannot be read.
private enum JobTime {
    static func text(_ stamp: String) -> String {
        guard let date = V1.date(stamp) else { return stamp }
        return date.formatted(date: .abbreviated, time: .shortened)
    }
}
