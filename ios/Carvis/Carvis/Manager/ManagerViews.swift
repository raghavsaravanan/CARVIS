import SwiftUI

/// Navigation inside the manager's Workspace and Jobs tabs.
enum ManagerRoute: Hashable {
    case job(V1.Job)
    case new
    case observation(V1.Job, V1.Observation)
    case history(vehicleID: String, title: String)
    case integrations
}

// MARK: M03 · Workspace overview

/// The Workspace tab of a manager in "Manage shop": the shop at a glance, the observations that need review, the active
/// work, connected tools and the role switch.
struct ManagerHomeView: View {
    let store: ManagerStore
    var openJobs: () -> Void
    var switchView: () -> Void
    var profile: () -> Void
    @State private var path: [ManagerRoute] = []

    var body: some View {
        NavigationStack(path: $path) {
            CarvisScreen(simulated: store.simulated) {
                HStack(alignment: .top) {
                    CarvisScreenHeader(title: store.shopName, subtitle: subtitle)
                    Button(action: profile) {
                        Image(systemName: "person.crop.circle")
                            .font(.system(size: 28))
                            .foregroundStyle(CarvisColor.text)
                            .frame(width: 44, height: 44)
                    }
                    .accessibilityLabel("Profile")
                }
                if let label = store.kind.label {
                    SimulatedDataLabel(text: label)
                }
                if let problem = store.problem {
                    ManagerProblemBanner(problem: problem,
                                         retry: problem.isRetryable ? { Task { await store.reload() } } : nil)
                }
                glance
                ManagerSectionTitle(text: "Needs attention")
                let attention = store.overview.attention
                if store.loaded && attention.isEmpty {
                    CarvisCard(title: "Nothing to review", detail: "No observation is waiting for you in the open jobs.", tone: .neutral)
                }
                ForEach(attention.prefix(5)) { item in
                    NavigationLink(value: ManagerRoute.observation(item.job, item.observation)) {
                        CarvisCard(title: ObservationCopy.text(item.observation),
                                   detail: [item.job.heading, ManagerTime.text(item.observation.createdAt)].joined(separator: " · "),
                                   status: "Review observation", tone: .warning) { chevron }
                    }
                    .buttonStyle(.plain)
                }
                ManagerSectionTitle(text: "Active work")
                if store.loaded && store.groups.inProgress.isEmpty {
                    CarvisCard(title: "No job in progress", detail: "Started jobs show here.", tone: .neutral)
                }
                ForEach(store.groups.inProgress.prefix(5)) { job in
                    NavigationLink(value: ManagerRoute.job(job)) { ManagerJobRow(job: job, store: store) }
                        .buttonStyle(.plain)
                }
                Button("View all jobs", action: openJobs)
                    .buttonStyle(.carvisPrimary)
                NavigationLink(value: ManagerRoute.integrations) {
                    CarvisCard(title: "Connected tools", detail: "What CARVIS uses for this shop", status: "Fixed list · Nothing is synchronized",
                               tone: .neutral) { chevron }
                }
                .buttonStyle(.plain)
                if store.access.canSwitchView {
                    Button(RoleSwitchCopy.title, action: switchView)
                        .buttonStyle(.carvisSecondary)
                        .accessibilityHint("Choose Manage shop or My work")
                }
            }
            .toolbar(.hidden, for: .navigationBar)
            .task { await store.reload() }
            .refreshable { await store.reload() }
            .navigationDestination(for: ManagerRoute.self) { route in
                ManagerDestination(route: route, store: store, path: $path)
            }
        }
    }

    private var subtitle: String {
        let role = MemberRole.title(store.workspace?.role)
        if let name = store.greetingName, !name.isEmpty { return "\(name) · \(role)" }
        return role
    }

    private var glance: some View {
        let overview = store.overview
        return HStack(spacing: 8) {
            GlanceTile(value: overview.inProgress, label: "In progress")
            GlanceTile(value: overview.needsReview, label: "Needs review")
            GlanceTile(value: overview.completed, label: "Completed")
        }
        .opacity(store.loaded ? 1 : 0.4)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Today at a glance")
    }
}

private struct GlanceTile: View {
    let value: Int
    let label: String

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("\(value)").font(CarvisFont.value(28)).foregroundStyle(CarvisColor.text)
            Text(label).font(CarvisFont.caption).foregroundStyle(CarvisColor.muted)
                .lineLimit(2).minimumScaleFactor(0.8)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
        .accessibilityElement(children: .combine)
    }
}

/// Every manager destination, shared by the Workspace and Jobs stacks.
struct ManagerDestination: View {
    let route: ManagerRoute
    let store: ManagerStore
    @Binding var path: [ManagerRoute]

    var body: some View {
        switch route {
        case .job(let job):
            ManagerJobDetailView(store: store, job: job)
        case .new:
            NewManagerJobView(store: store) { job, accepted in
                guard accepted, path.last == .new else { return }
                path = path.dropLast() + [.job(job)]
            }
        case .observation(let job, let observation):
            ObservationReviewView(store: store, job: job, observationID: observation.id, initial: observation) {
                path.removeAll()
            }
        case .history(let vehicleID, let title):
            ServiceHistoryView(store: store, vehicleID: vehicleID, title: title)
        case .integrations:
            IntegrationsView(client: store.client, workspaceID: store.workspace?.id, simulated: store.simulated) {
                path.removeAll()
            }
        }
    }
}

// MARK: M04 · Job list

/// The Jobs tab of a manager: every job of the shop, grouped, and "Assign work".
struct ManagerJobsTab: View {
    let store: ManagerStore
    @State private var path: [ManagerRoute] = []

    var body: some View {
        NavigationStack(path: $path) {
            CarvisScreen(simulated: store.simulated) {
                CarvisScreenHeader(title: "Jobs", subtitle: "Every job in \(store.shopName)")
                if !store.access.canManageJobs {
                    CarvisCard(title: "Jobs need a shop", detail: ManagerUnavailable.jobs(store.kind),
                               status: ManagerUnavailable.status(store.kind), tone: .neutral)
                }
                if let problem = store.problem {
                    ManagerProblemBanner(problem: problem,
                                         retry: problem.isRetryable ? { Task { await store.reload() } } : nil)
                }
                if !store.loaded && store.loading {
                    ProgressView("Loading jobs").font(CarvisFont.detail)
                }
                if store.access.canManageJobs {
                    NavigationLink(value: ManagerRoute.new) { Label("Assign work", systemImage: "plus") }
                        .buttonStyle(.carvisPrimary)
                }
                let groups = store.groups
                if store.loaded && store.jobs.isEmpty {
                    CarvisCard(title: "No jobs yet", detail: "Create a job and assign it to a technician.", tone: .neutral)
                }
                section("In progress", groups.inProgress)
                section("Upcoming", groups.upcoming)
                section("Completed", groups.completed)
                section("Cancelled", groups.cancelled)
            }
            .toolbar(.hidden, for: .navigationBar)
            .task { await store.reload() }
            .refreshable { await store.reload() }
            .navigationDestination(for: ManagerRoute.self) { route in
                ManagerDestination(route: route, store: store, path: $path)
            }
        }
    }

    @ViewBuilder
    private func section(_ title: String, _ jobs: [V1.Job]) -> some View {
        if !jobs.isEmpty {
            ManagerSectionTitle(text: title)
            ForEach(jobs) { job in
                NavigationLink(value: ManagerRoute.job(job)) { ManagerJobRow(job: job, store: store) }
                    .buttonStyle(.plain)
            }
        }
    }
}

struct ManagerJobRow: View {
    let job: V1.Job
    let store: ManagerStore

    var body: some View {
        let pending = (store.observations[job.id] ?? []).filter { !$0.isAcknowledged }.count
        CarvisCard(title: job.heading,
                   detail: [store.vehicle(job)?.title ?? "Vehicle in this shop's Garage", store.assignee(job)].joined(separator: " · "),
                   status: pending > 0 ? "\(job.status.title) · \(pending == 1 ? "Observation" : "\(pending) observations") to review"
                                       : (job.simulated ? "\(job.status.title) · Simulated" : job.status.title),
                   tone: pending > 0 ? .warning : .neutral) { chevron }
            .accessibilityHint("Opens the job")
    }
}

// MARK: New job with an assignee

struct NewManagerJobView: View {
    let store: ManagerStore
    var opened: (V1.Job, Bool) -> Void
    @State private var vehicleID: String?
    @State private var title = ""
    @State private var reference = ""
    @State private var assignee: AssigneeChoice = .nobody

    var body: some View {
        CarvisScreen(simulated: store.simulated) {
            CarvisScreenHeader(title: "Assign work", subtitle: "The job is saved as scheduled. The technician starts it on a confirmed vehicle.")
            if store.garage.vehicles.isEmpty {
                CarvisCard(title: "No vehicles in this Garage",
                           detail: "A job is always for one of this shop's vehicles. Switch to My work and add it in Garage first.",
                           status: "Vehicle needed", tone: .warning)
            } else {
                ManagerSectionTitle(text: "Vehicle")
                ForEach(store.garage.vehicles) { vehicle in
                    Button { vehicleID = vehicle.id } label: {
                        CarvisCard(title: vehicle.title, detail: vehicle.summary, tone: .neutral) {
                            Image(systemName: vehicleID == vehicle.id ? "checkmark.circle.fill" : "circle")
                                .foregroundStyle(vehicleID == vehicle.id ? CarvisColor.green : CarvisColor.muted)
                                .accessibilityHidden(true)
                        }
                    }
                    .buttonStyle(.plain)
                    .accessibilityAddTraits(vehicleID == vehicle.id ? [.isButton, .isSelected] : .isButton)
                }
            }
            ManagerSectionTitle(text: "Job")
            ManagerTextField(title: "Job title, for example Front brake service", text: $title)
            ManagerTextField(title: "Repair-order number (optional)", text: $reference)
            ManagerSectionTitle(text: "Assign to")
            AssigneePicker(choices: store.access.assigneeChoices(members: store.members), selection: $assignee)
            if let note = store.access.assigneeLimitNote {
                Text(note).font(CarvisFont.caption).foregroundStyle(CarvisColor.muted)
            }
            if let problem = store.create.problem {
                ManagerProblemBanner(problem: problem, retry: nil)
            }
            Button(store.create.isSending ? "Saving…" : (store.create.problem?.isRetryable == true ? "Try again" : "Save job")) {
                Task { if let result = await store.createJob(draft) { opened(result.job, result.accepted) } }
            }
            .buttonStyle(.carvisPrimary)
            .disabled(draft == nil || store.create.isSending)
            if draft == nil {
                Text(vehicleID == nil ? "Choose the vehicle." : "A title is 1 to 120 characters; a repair-order number at most 40.")
                    .font(CarvisFont.caption).foregroundStyle(CarvisColor.muted)
            }
        }
        .navigationTitle("New job")
        .navigationBarTitleDisplayMode(.inline)
        .onAppear {
            store.beginCreate()
            if vehicleID == nil { vehicleID = store.garage.vehicles.first?.id }
        }
        .task {
            if !store.garage.loaded { await store.garage.reload() }
            if store.members == nil { await store.loadMembers() }
        }
    }

    private var draft: ManagerJobCreateBody? {
        guard let vehicleID else { return nil }
        return ManagerJobCreateBody(vehicleID: vehicleID, title: title, reference: reference, assigneeUserID: assignee.userID)
    }
}

private struct AssigneePicker: View {
    let choices: [AssigneeChoice]
    @Binding var selection: AssigneeChoice

    var body: some View {
        VStack(spacing: 8) {
            ForEach(choices) { choice in
                Button { selection = choice } label: {
                    HStack {
                        Text(choice.title).font(CarvisFont.body).foregroundStyle(CarvisColor.text)
                        Spacer()
                        Image(systemName: selection == choice ? "checkmark.circle.fill" : "circle")
                            .foregroundStyle(selection == choice ? CarvisColor.green : CarvisColor.muted)
                            .accessibilityHidden(true)
                    }
                    .padding(.horizontal, 16)
                    .frame(minHeight: CarvisMetrics.control)
                    .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(selection == choice ? [.isButton, .isSelected] : .isButton)
            }
        }
    }
}

// MARK: M05 · Job detail

struct ManagerJobDetailView: View {
    @State private var model: ManagerJobModel
    @Environment(\.dismiss) private var dismiss
    @State private var reassigning = false
    @State private var pendingChoice: AssigneeChoice?
    @State private var confirmCancel = false

    init(store: ManagerStore, job: V1.Job) {
        _model = State(initialValue: store.detail(for: job))
    }

    private var job: V1.Job { model.job }

    var body: some View {
        CarvisScreen(simulated: job.simulated) {
            if model.gone {
                CarvisUnavailableView(title: "Job not available", message: "This job is no longer available to you.",
                                      actionTitle: "Back to jobs") { dismiss() }
            } else {
                CarvisScreenHeader(title: job.reference.map { "RO \($0)" } ?? job.title,
                                   subtitle: [model.vehicle?.title, job.title].compactMap { $0 }.joined(separator: " · "))
                CarvisCard(title: model.assignee, detail: statusLine, status: job.simulated ? "Simulated data · Not for repair" : nil,
                           tone: .warning)
                if let problem = model.gate.problem {
                    ManagerProblemBanner(problem: problem, retry: model.canRetryPatch ? { Task { await model.retryPatch() } } : nil)
                }
                if let done = model.done {
                    CarvisCard(title: done, status: "Saved in CARVIS")
                }
                if model.canReassign { assignment }
                if job.status == .completed {
                    CarvisCard(title: "Completion summary", detail: job.completionSummary ?? "Completed without a summary.",
                               status: "Completed \(ManagerTime.text(job.completedAt))", tone: .positive)
                }
                observationsSection
                CarvisCard(title: "External sync", detail: model.sync.detail,
                           status: job.simulated ? "Simulated provider · No external write" : "No shop system connected", tone: .neutral)
                NavigationLink(value: ManagerRoute.history(vehicleID: job.vehicleID, title: model.vehicle?.title ?? "This vehicle")) {
                    CarvisCard(title: "Service history", detail: "Completed jobs on \(model.vehicle?.title ?? "this vehicle")",
                               tone: .neutral) { chevron }
                }
                .buttonStyle(.plain)
                if model.canCancel {
                    Button("Cancel job") { confirmCancel = true }
                        .buttonStyle(.carvisDestructive)
                        .disabled(model.gate.isSending)
                        .confirmationDialog("Cancel this job?", isPresented: $confirmCancel, titleVisibility: .visible) {
                            Button("Cancel job", role: .destructive) { Task { await model.cancel() } }
                            Button("Keep job", role: .cancel) {}
                        } message: {
                            Text("A cancelled job cannot be started or changed again.")
                        }
                }
            }
        }
        .navigationTitle(job.reference.map { "RO \($0)" } ?? "Job")
        .navigationBarTitleDisplayMode(.inline)
        .task { await model.load() }
        .refreshable { await model.load() }
        .confirmationDialog(pendingChoice.map { $0.userID == nil ? "Unassign this job?" : "Assign to \($0.title)?" } ?? "",
                            isPresented: Binding(get: { pendingChoice != nil }, set: { if !$0 { pendingChoice = nil } }),
                            titleVisibility: .visible) {
            Button(pendingChoice?.userID == nil ? "Unassign" : "Assign") {
                if let choice = pendingChoice { Task { await model.assign(choice) } }
                pendingChoice = nil
            }
            Button("Keep as it is", role: .cancel) { pendingChoice = nil }
        } message: {
            Text(job.status == .inProgress ? "The job is in progress. The new assignee continues it on the same confirmed vehicle." : "The job stays scheduled.")
        }
    }

    private var statusLine: String {
        var parts = [job.status.title]
        if let started = job.startedAt { parts.append("Started \(ManagerTime.text(started))") }
        return parts.joined(separator: " · ")
    }

    private var assignment: some View {
        VStack(alignment: .leading, spacing: CarvisMetrics.tightGap) {
            Button(reassigning ? "Close" : (job.assigneeUserID == nil ? "Assign" : "Reassign")) { reassigning.toggle() }
                .buttonStyle(.carvisSecondary)
                .disabled(model.gate.isSending)
            if reassigning {
                ForEach(model.choices) { choice in
                    let current = choice.userID == job.assigneeUserID
                    Button { pendingChoice = choice; reassigning = false } label: {
                        CarvisCard(title: choice.title, status: current ? "Current" : nil, tone: .neutral)
                    }
                    .buttonStyle(.plain)
                    .disabled(current || model.gate.isSending)
                    .accessibilityAddTraits(current ? [.isButton, .isSelected] : .isButton)
                }
                if let note = model.access.assigneeLimitNote {
                    Text(note).font(CarvisFont.caption).foregroundStyle(CarvisColor.muted)
                }
            }
        }
    }

    private var observationsSection: some View {
        VStack(alignment: .leading, spacing: CarvisMetrics.tightGap) {
            ManagerSectionTitle(text: "Observations")
            if model.observations.isEmpty {
                CarvisCard(title: model.loading ? "Loading observations" : "No observations",
                           detail: model.loading ? nil : "The technician's observations show here once sent.", tone: .neutral)
            }
            ForEach(model.observations) { observation in
                NavigationLink(value: ManagerRoute.observation(job, observation)) {
                    CarvisCard(title: ObservationCopy.text(observation), detail: ManagerTime.text(observation.createdAt),
                               status: ObservationCopy.status(observation),
                               tone: observation.isAcknowledged ? .positive : .warning) { chevron }
                }
                .buttonStyle(.plain)
            }
        }
    }
}

// MARK: M06, M07 · Review and acknowledge an observation

struct ObservationReviewView: View {
    @State private var model: ManagerJobModel
    let observationID: String
    let initial: V1.Observation
    var backToWorkspace: () -> Void

    init(store: ManagerStore, job: V1.Job, observationID: String, initial: V1.Observation, backToWorkspace: @escaping () -> Void) {
        _model = State(initialValue: store.detail(for: job))
        self.observationID = observationID
        self.initial = initial
        self.backToWorkspace = backToWorkspace
    }

    private var observation: V1.Observation { model.observation(observationID) ?? initial }
    private var name: String { "ack-\(observationID)" }

    var body: some View {
        CarvisScreen(simulated: observation.simulated) {
            if observation.isAcknowledged {
                CarvisScreenHeader(title: "Acknowledged", subtitle: "\(model.job.heading) · Manager review")
                CarvisCard(title: "Observation reviewed",
                           detail: [ObservationCopy.text(observation), ManagerTime.text(observation.acknowledgedAt)].joined(separator: " · "),
                           status: "Saved to job")
                CarvisCard(title: "Work authorization", detail: "Unchanged · Additional work not approved",
                           status: "Acknowledging authorizes nothing", tone: .neutral)
                Button("Back to workspace", action: backToWorkspace)
                    .buttonStyle(.carvisSecondary)
            } else {
                CarvisScreenHeader(title: "Needs review", subtitle: "\(model.job.heading) · \(AssigneeText.text(observation.authorUserID, me: model.store.userID, members: model.store.members))")
                CarvisCard(title: ObservationCopy.text(observation),
                           detail: "Technician observation · \(ManagerTime.text(observation.createdAt))",
                           status: "Not an AI diagnosis", tone: .neutral)
                Text(ObservationCopy.reviewNote).font(CarvisFont.body).foregroundStyle(CarvisColor.text)
                if let problem = model.gate.problem {
                    ManagerProblemBanner(problem: problem,
                                         retry: model.gate.canRetry(name) ? { Task { await model.retryAcknowledge(observation) } } : nil)
                }
                if model.access.canAcknowledge {
                    Button(model.gate.isSending ? "Acknowledging…" : "Acknowledge observation") {
                        Task { await model.acknowledge(observation) }
                    }
                    .buttonStyle(.carvisPrimary)
                    .disabled(model.gate.isSending)
                }
                CarvisCard(title: "Ask for details", detail: ObservationCopy.noMessaging, status: "Not available in CARVIS", tone: .neutral)
            }
        }
        .navigationTitle("Observation")
        .navigationBarTitleDisplayMode(.inline)
        .task { await model.load() }
    }
}

// MARK: Service history

struct ServiceHistoryView: View {
    @State private var model: ServiceHistoryModel
    let title: String

    init(store: ManagerStore, vehicleID: String, title: String) {
        _model = State(initialValue: ServiceHistoryModel(vehicleID: vehicleID, store: store))
        self.title = title
    }

    var body: some View {
        CarvisScreen(simulated: model.jobs.contains(where: \.simulated)) {
            CarvisScreenHeader(title: "Service history", subtitle: title)
            if let problem = model.problem {
                ManagerProblemBanner(problem: problem, retry: problem.isRetryable ? { Task { await model.load() } } : nil)
            }
            if model.loaded && model.jobs.isEmpty {
                CarvisCard(title: "No completed jobs", detail: "Completed jobs on this vehicle show here.", tone: .neutral)
            }
            ForEach(model.jobs) { job in
                CarvisCard(title: job.heading, detail: job.completionSummary ?? "Completed without a summary.",
                           status: "Completed \(ManagerTime.text(job.completedAt))\(job.simulated ? " · Simulated" : "")",
                           tone: job.simulated ? .warning : .positive)
            }
        }
        .navigationTitle("History")
        .navigationBarTitleDisplayMode(.inline)
        .task { await model.load() }
        .refreshable { await model.load() }
    }
}

// MARK: M02, M10 · Connected tools

/// The fixed integrations list of a shop (`GET /v1/workspaces/{id}/integrations`). Nothing here connects or syncs.
struct IntegrationsView: View {
    let client: V1Client
    let workspaceID: String?
    let simulated: Bool
    var back: (() -> Void)?
    @State private var items: V1.Integrations?
    @State private var problem: ManagerProblem?

    var body: some View {
        CarvisScreen(simulated: simulated) {
            CarvisScreenHeader(title: "Connected tools", subtitle: "Sources and shop integrations for this workspace")
            IntegrationsList(items: items, problem: problem) { Task { await load() } }
            if let back {
                Button("Back to workspace", action: back).buttonStyle(.carvisSecondary)
            }
        }
        .navigationTitle("Connected tools")
        .navigationBarTitleDisplayMode(.inline)
        .task { await load() }
    }

    private func load() async {
        guard let workspaceID else { return }
        do {
            items = try await client.integrations(workspaceID: workspaceID)
            problem = nil
        } catch is CancellationError {
            return
        } catch {
            problem = ManagerProblem.from(error as? V1.Failure ?? .transport, during: .integrations)
        }
    }
}

struct IntegrationsList: View {
    let items: V1.Integrations?
    let problem: ManagerProblem?
    var retry: () -> Void

    var body: some View {
        if let problem {
            ManagerProblemBanner(problem: problem, retry: problem.isRetryable ? retry : nil)
        }
        if let items {
            ForEach(items.items) { item in
                CarvisCard(title: IntegrationCopy.category(item), detail: IntegrationCopy.name(item),
                           status: IntegrationCopy.status(item), tone: IntegrationCopy.tone(item).tone)
            }
            Text(IntegrationCopy.footer).font(CarvisFont.caption).foregroundStyle(CarvisColor.muted)
        } else if problem == nil {
            ProgressView().frame(maxWidth: .infinity)
        }
    }
}

// MARK: M11 · Role switch

struct RoleSwitchSheet: View {
    let shopName: String
    let person: String?
    var simulated = false
    @Binding var view: ShellView
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            CarvisScreen(simulated: simulated) {
                CarvisScreenHeader(title: RoleSwitchCopy.title, subtitle: [shopName, person].compactMap { $0 }.joined(separator: " · "))
                option(.manageShop, RoleSwitchCopy.manageTitle, RoleSwitchCopy.manageDetail)
                option(.myWork, RoleSwitchCopy.myWorkTitle, RoleSwitchCopy.myWorkDetail)
                Text(RoleSwitchCopy.footer).font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
            }
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Close") { dismiss() } } }
        }
    }

    private func option(_ value: ShellView, _ title: String, _ detail: String) -> some View {
        Button {
            view = value
            dismiss()
        } label: {
            CarvisCard(title: title, detail: detail, status: view == value ? "Current view" : nil) {
                Image(systemName: view == value ? "checkmark.circle.fill" : "circle")
                    .foregroundStyle(view == value ? CarvisColor.green : CarvisColor.muted)
                    .accessibilityHidden(true)
            }
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(view == value ? [.isButton, .isSelected] : .isButton)
    }
}

/// "My work" for a manager: the Workspace home's own jobs (only those assigned to them), with the way back.
struct MyWorkJobsSection: View {
    let jobs: JobStore
    var switchView: () -> Void

    var body: some View {
        let mine = MyWork.jobs(jobs.jobs, me: jobs.userID)
        VStack(alignment: .leading, spacing: CarvisMetrics.tightGap) {
            ManagerSectionTitle(text: "Your assigned jobs")
            if !jobs.isShop {
                CarvisCard(title: "Jobs need a shop",
                           detail: "Jobs are kept in a shop workspace. Switch to your shop from Profile to see your work.",
                           status: "Not available in a personal workspace", tone: .neutral)
            }
            if let problem = jobs.problem {
                Text(problem.message).font(CarvisFont.detail).foregroundStyle(CarvisColor.warning)
            }
            if jobs.loaded && mine.isEmpty {
                CarvisCard(title: "No jobs assigned to you", detail: "Assign a job to yourself from Manage shop.", tone: .neutral)
            }
            ForEach(mine.prefix(8)) { job in
                NavigationLink(value: JobRoute.job(job)) {
                    CarvisCard(title: job.heading, detail: job.status.title,
                               status: job.simulated ? "Simulated data · Not for repair" : nil,
                               tone: job.simulated ? .warning : .neutral) { chevron }
                }
                .buttonStyle(.plain)
            }
            if jobs.isShop {
                Button(RoleSwitchCopy.title, action: switchView)
                    .buttonStyle(.carvisSecondary)
            }
        }
        .task { await jobs.reload() }
    }
}

// MARK: Small pieces

struct ManagerProblemBanner: View {
    let problem: ManagerProblem
    var retry: (() -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(problem.message)
                .font(CarvisFont.detail)
                .foregroundStyle(CarvisColor.warning)
                .fixedSize(horizontal: false, vertical: true)
            if let retry {
                Button("Try again", action: retry).buttonStyle(.carvisSecondary)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.accentSoft, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
        .accessibilityElement(children: .contain)
    }
}

struct ManagerSectionTitle: View {
    let text: String
    var body: some View {
        Text(text).font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
            .accessibilityAddTraits(.isHeader)
            .padding(.top, 4)
    }
}

struct ManagerTextField: View {
    let title: String
    @Binding var text: String
    var autocapitalize = true

    var body: some View {
        TextField(title, text: $text)
            .font(CarvisFont.body)
            .textInputAutocapitalization(autocapitalize ? .sentences : .never)
            .autocorrectionDisabled(!autocapitalize)
            .padding(.horizontal, 16)
            .frame(minHeight: CarvisMetrics.control)
            .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous)
                .strokeBorder(CarvisColor.line, lineWidth: 1))
    }
}

private var chevron: some View {
    Image(systemName: "chevron.right").foregroundStyle(CarvisColor.muted).accessibilityHidden(true)
}

extension CarvisStatusToneName {
    var tone: CarvisStatusTone {
        switch self {
        case .positive: .positive
        case .neutral: .neutral
        case .warning: .warning
        case .negative: .negative
        }
    }
}

/// "Dec 19, 10:04 AM" in the device's time zone; the server's text when it cannot be read.
enum ManagerTime {
    static func text(_ stamp: String?) -> String {
        guard let stamp else { return "" }
        guard let date = V1.date(stamp) else { return stamp }
        return date.formatted(date: .abbreviated, time: .shortened)
    }
}
