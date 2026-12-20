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

/// The Workspace tab of a manager in "Manage shop" (phase 4): the shop at a glance as rolling numbers, the
/// technicians' words that wait for review (quoted), the work in progress with who is on it, then quiet rows.
struct ManagerHomeView: View {
    let store: ManagerStore
    var openJobs: () -> Void
    var switchView: () -> Void
    var profile: () -> Void
    /// Profile and the role switch are pushed in this tab's stack (Figma P12, M11), not sheets.
    var showProfile: Binding<Bool> = .constant(false)
    var showSwitch: Binding<Bool> = .constant(false)
    var profileScreen: () -> AnyView = { AnyView(EmptyView()) }
    var switchScreen: () -> AnyView = { AnyView(EmptyView()) }
    var avatarName: String?
    /// A job opened from a link, pushed here.
    var linkedJob: Binding<V1.Job?> = .constant(nil)
    @State private var path: [ManagerRoute] = []
    @Namespace private var zoom
    @Environment(CarvisConversationCoordinator.self) private var assistant
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        NavigationStack(path: $path) {
            CarvisScreen(simulated: store.simulated) {
                header
                if let problem = store.problem, !store.loaded {
                    // The Dial already says Offline or "can't be reached"; the one action sits under it.
                    if problem.isRetryable {
                        Button { Task { await store.reload() } } label: {
                            Label("Try again", systemImage: CarvisIcon.retry)
                                .font(CarvisFont.ui(14, weight: .semibold, relativeTo: .subheadline))
                                .foregroundStyle(CarvisColor.white)
                                .padding(.horizontal, 18)
                                .frame(minHeight: 44)
                                .background(CarvisColor.petrol, in: Capsule())
                        }
                        .buttonStyle(.carvisObject)
                        .frame(maxWidth: .infinity)
                        .accessibilityIdentifier("carvisManagerRetry")
                    } else {
                        Text(problem.message)
                            .font(CarvisType.detail)
                            .foregroundStyle(CarvisColor.muted)
                            .multilineTextAlignment(.center)
                            .frame(maxWidth: .infinity)
                    }
                } else {
                    if let problem = store.problem {
                        ManagerProblemBanner(problem: problem, retry: problem.isRetryable ? { Task { await store.reload() } } : nil)
                    }
                    glance
                    review
                    active
                    more
                }
            }
            .toolbar(.hidden, for: .navigationBar)
            .task {
                await store.reload()
                if store.access.canListMembers, store.members == nil { await store.loadMembers() }
            }
            .refreshable { await store.reload() }
            .navigationDestination(for: ManagerRoute.self) { route in
                ManagerDestination(route: route, store: store, path: $path)
                    .modifier(ZoomIn(route: route, zoom: zoom))
            }
            .navigationDestination(isPresented: showProfile) { profileScreen() }
            .navigationDestination(isPresented: showSwitch) { switchScreen() }
        }
        .onChange(of: linkedJob.wrappedValue, initial: true) { _, job in
            guard let job else { return }
            path = [.job(job)]
            linkedJob.wrappedValue = nil
        }
    }

    /// The manager's Home is voice-first too (H3): the same top bar as a technician's, the Dial at its compact size as
    /// the way to talk to CARVIS, then the shop at a glance. The greeting is the Dial's caption.
    private var header: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                WorkspaceSwitcher(store: store.session)
                Spacer(minLength: 8)
                Button(action: profile) { CarvisAvatar(name: avatarName, size: 40) }
                    .buttonStyle(.carvisObject)
                    .frame(minWidth: 44, minHeight: 44)
                    .accessibilityLabel("Profile")
            }
            .carvisArrival(0)
            VStack(spacing: 0) {
                TalkDial(state: dialState, size: DialSize.compact, canTalk: canTalk)
                VStack(spacing: 3) {
                    Text(dialTitle)
                        .font(CarvisFont.heading(26, relativeTo: .title2))
                        .multilineTextAlignment(.center)
                        .id(dialTitle)
                        .transition(.carvisText(reduceMotion: reduceMotion))
                        .accessibilityAddTraits(.isHeader)
                    Text("\(Greeting.text(hour: Calendar.current.component(.hour, from: Date()), name: store.greetingName)) · \(MemberRole.title(store.workspace?.role))")
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.muted)
                        .multilineTextAlignment(.center)
                }
                .animation(.carvisStatus, value: dialTitle)
                .accessibilityElement(children: .combine)
            }
            .frame(maxWidth: .infinity)
            .padding(.bottom, CarvisSpace.s)
            .carvisArrival(1)
        }
    }

    private var reach: HomeReach { HomeReach.from(problems: [store.problem?.message]) }

    private var dialState: DialState {
        if assistant.isPhoneCallVisible { return assistant.callDialState }
        return reach.dialState ?? .ready
    }

    private var canTalk: Bool { assistant.isPhoneCallVisible || reach == .reachable }

    private var dialTitle: String {
        if assistant.isPhoneCallVisible { return "In a call" }
        return reach.title ?? "Tap to talk"
    }

    private var glance: some View {
        let overview = store.overview
        return CarvisStatStrip(stats: [
            .init(id: "active", value: overview.inProgress, label: "In progress", icon: "wrench.adjustable", action: openJobs),
            .init(id: "review", value: overview.needsReview, label: "Needs review", icon: "text.bubble", emphasis: true,
                  action: openJobs),
            .init(id: "done", value: overview.completed, label: "Completed", icon: "checkmark", action: openJobs),
        ], loaded: store.loaded)
        .carvisArrival(1)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Shop at a glance")
    }

    @ViewBuilder
    private var review: some View {
        let attention = store.overview.attention
        CarvisRowGroup(title: "Needs review") {
            if !store.loaded && store.loading {
                CarvisSkeleton(rows: 2, label: "Loading observations")
            } else if attention.isEmpty {
                CarvisRow(icon: "checkmark.circle", title: "All read", detail: "No note is waiting for you.", divider: false)
            }
            ForEach(Array(attention.prefix(5).enumerated()), id: \.element.id) { index, item in
                NavigationLink(value: ManagerRoute.observation(item.job, item.observation)) {
                    ReviewRow(observation: item.observation, job: item.job, author: author(item.observation),
                              divider: index < min(attention.count, 5) - 1)
                }
                .buttonStyle(.carvisRow)
                .carvisArrival(2 + index)
            }
        }
        .animation(.carvisList, value: attention.map(\.id))
    }

    @ViewBuilder
    private var active: some View {
        let jobs = store.groups.inProgress
        CarvisRowGroup(title: "Active work") {
            if store.loaded && jobs.isEmpty {
                CarvisRow(icon: "pause.circle", title: "Nothing in progress", divider: false)
            }
            ForEach(Array(jobs.prefix(6).enumerated()), id: \.element.id) { index, job in
                NavigationLink(value: ManagerRoute.job(job)) {
                    ManagerJobRow(job: job, store: store, divider: index < min(jobs.count, 6) - 1)
                        .carvisZoomSource(id: job.id, in: zoom)
                }
                .buttonStyle(.carvisRow)
                .carvisArrival(4 + index)
            }
        }
    }

    private var more: some View {
        VStack(spacing: 0) {
            Button(action: openJobs) {
                CarvisRow(icon: CarvisIcon.jobs, title: "All jobs", accessory: store.loaded ? .value("\(store.jobs.count)") : .chevron)
            }
            .buttonStyle(.carvisRow)
            NavigationLink(value: ManagerRoute.integrations) {
                CarvisRow(icon: CarvisIcon.tools, title: "Connected tools", accessory: .chevron,
                          divider: store.access.canSwitchView)
            }
            .buttonStyle(.carvisRow)
            if store.access.canSwitchView {
                Button(action: switchView) {
                    CarvisRow(icon: CarvisIcon.switchView, title: RoleSwitchCopy.title, detail: "Manage shop · My work",
                              accessory: .chevron, divider: false)
                }
                .buttonStyle(.carvisRow)
                .accessibilityHint("Choose Manage shop or My work")
            }
        }
        .padding(.top, CarvisSpace.s)
    }

    private func author(_ observation: V1.Observation) -> String {
        AssigneeText.text(observation.authorUserID, me: store.userID, members: store.members)
    }
}

/// The job detail zooms out of the row it was opened from (iOS 18).
private struct ZoomIn: ViewModifier {
    let route: ManagerRoute
    let zoom: Namespace.ID

    func body(content: Content) -> some View {
        if case .job(let job) = route {
            content.carvisZoomDestination(id: job.id, in: zoom)
        } else {
            content
        }
    }
}

/// A technician's note waiting for review: who, their words quoted, and where.
private struct ReviewRow: View {
    let observation: V1.Observation
    let job: V1.Job
    let author: String
    var divider = true
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        HStack(alignment: .top, spacing: CarvisSpace.m) {
            if !typeSize.isAccessibilitySize {
                CarvisAvatar(name: author == "A technician" ? nil : author, size: 36)
                    .overlay(alignment: .bottomTrailing) {
                        Circle().fill(CarvisColor.petrol).frame(width: 10, height: 10)
                            .overlay(Circle().stroke(CarvisColor.background, lineWidth: 2))
                    }
            }
            VStack(alignment: .leading, spacing: 4) {
                Text(verbatim: "“\(ObservationCopy.text(observation))”")
                    .font(CarvisFont.ui(16, weight: .medium, relativeTo: .body))
                    .foregroundStyle(CarvisColor.text)
                    .lineLimit(typeSize.isAccessibilitySize ? nil : 3)
                    .fixedSize(horizontal: false, vertical: true)
                Text([author, job.roLabel ?? job.title, ManagerTime.short(observation.createdAt)].joined(separator: " · "))
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
                    .lineLimit(2)
            }
            Spacer(minLength: 4)
            Image(systemName: CarvisIcon.chevron)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(CarvisColor.muted.opacity(0.7))
                .padding(.top, 4)
        }
        .padding(.vertical, 13)
        .contentShape(Rectangle())
        .overlay(alignment: .bottom) {
            if divider { Rectangle().fill(CarvisColor.line.opacity(0.7)).frame(height: 0.5).padding(.leading, 52) }
        }
        .accessibilityElement(children: .combine)
        .accessibilityHint("Opens the note to review")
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
            IntegrationsView(client: store.client, workspaceID: store.workspace?.id, simulated: store.simulated)
        }
    }
}

// MARK: M04 · Job list

/// The Jobs tab of a manager: every job of the shop behind one-tap filters with counts, and a new job.
struct ManagerJobsTab: View {
    let store: ManagerStore
    @State private var path: [ManagerRoute] = []
    @State private var filter: ManagerJobFilter?
    @Namespace private var zoom

    var body: some View {
        NavigationStack(path: $path) {
            CarvisScreen(simulated: store.simulated) {
                HStack(alignment: .center) {
                    CarvisScreenHeader(title: "Jobs")
                    if store.access.canManageJobs {
                        NavigationLink(value: ManagerRoute.new) {
                            Image(systemName: CarvisIcon.add)
                                .font(.system(size: 20, weight: .semibold))
                                .foregroundStyle(CarvisColor.white)
                                .frame(width: 52, height: 52)
                                .background(CarvisColor.petrol, in: Circle())
                        }
                        .buttonStyle(.carvisObject)
                        .accessibilityLabel("New job")
                        .accessibilityIdentifier("managerNewJob")
                    }
                }
                if !store.access.canManageJobs {
                    CarvisStateView(kind: .unavailable, title: "Jobs need a shop", message: ManagerUnavailable.jobs(store.kind),
                                    icon: CarvisIcon.shop)
                } else if let problem = store.problem, !store.loaded {
                    CarvisStateView(kind: problem.message.contains("offline") ? .offline : .error,
                                    title: problem.message.contains("offline") ? "Offline" : "Jobs not loaded",
                                    message: problem.message, actionTitle: problem.isRetryable ? "Try again" : nil,
                                    action: problem.isRetryable ? { Task { await store.reload() } } : nil)
                } else {
                    if let problem = store.problem {
                        ManagerProblemBanner(problem: problem, retry: problem.isRetryable ? { Task { await store.reload() } } : nil)
                    }
                    list
                }
            }
            .toolbar(.hidden, for: .navigationBar)
            .task { await store.reload() }
            .refreshable { await store.reload() }
            .navigationDestination(for: ManagerRoute.self) { route in
                ManagerDestination(route: route, store: store, path: $path)
                    .modifier(ZoomIn(route: route, zoom: zoom))
            }
        }
    }

    @ViewBuilder
    private var list: some View {
        let current = filter ?? ManagerJobFilter.landing(store.jobs)
        let count: (ManagerJobFilter) -> Int? = { option in
            store.loaded ? option.jobs(store.jobs, observations: store.observations).count : nil
        }
        // Empty filters hide (M2), except the selected one and All.
        let pills = FilterVisibility.shown(ManagerJobFilter.allCases, count: count, selected: current, always: .all).map { option in
            CarvisFilterPills<ManagerJobFilter>.Pill(value: option, title: option.title, count: count(option))
        }
        CarvisFilterPills(pills: pills, selection: Binding(get: { current }, set: { filter = $0 }))
            .carvisArrival(0)
        let jobs = current.jobs(store.jobs, observations: store.observations)
        VStack(spacing: 0) {
            if !store.loaded && store.loading {
                CarvisSkeleton(rows: 4, label: "Loading jobs")
            } else if store.loaded && jobs.isEmpty {
                CarvisStateView(kind: .empty, title: emptyTitle(current), message: current == .all ? "Add the first one with +." : nil, icon: current == .review ? "checkmark.circle" : CarvisIcon.empty)
            }
            ForEach(Array(jobs.enumerated()), id: \.element.id) { index, job in
                NavigationLink(value: ManagerRoute.job(job)) {
                    ManagerJobRow(job: job, store: store, showStatus: current == .all || current == .review || current == .done,
                                  divider: index < jobs.count - 1)
                        .carvisZoomSource(id: job.id, in: zoom)
                }
                .buttonStyle(.carvisRow)
                .carvisArrival(1 + index)
            }
        }
        .id(current)
        .transition(.opacity)
        .animation(.carvisList, value: current)
    }

    private func emptyTitle(_ filter: ManagerJobFilter) -> String {
        switch filter {
        case .active: "Nothing in progress"
        case .upcoming: "Nothing scheduled"
        case .review: "Nothing to review"
        case .done: "Nothing done yet"
        case .all: "No jobs yet"
        }
    }
}

/// One job, open row: who is on it (initials), the title, RO and vehicle, and what needs you.
struct ManagerJobRow: View {
    let job: V1.Job
    let store: ManagerStore
    var showStatus = false
    var divider = true

    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        let pending = (store.observations[job.id] ?? []).filter { !$0.isAcknowledged }.count
        let assignee = store.assignee(job)
        // At accessibility sizes: no avatar, the title full width, the chip under it.
        let large = typeSize.isAccessibilitySize
        let layout = large ? AnyLayout(VStackLayout(alignment: .leading, spacing: CarvisSpace.xs))
            : AnyLayout(HStackLayout(spacing: CarvisSpace.m))
        layout {
            if large {
                EmptyView()
            } else if job.assigneeUserID == nil || assignee == "A technician" {
                Image(systemName: job.assigneeUserID == nil ? "person.crop.circle.badge.questionmark" : "person.crop.circle")
                    .font(.system(size: 22, weight: .light))
                    .foregroundStyle(CarvisColor.muted)
                    .frame(width: 36, height: 36)
            } else {
                CarvisAvatar(name: assignee == "You" ? store.greetingName ?? "You" : assignee, size: 36)
            }
            VStack(alignment: .leading, spacing: 3) {
                Text(job.title)
                    .font(CarvisType.headline)
                    .foregroundStyle(CarvisColor.text)
                    .lineLimit(large ? nil : 2)
                    .fixedSize(horizontal: false, vertical: true)
                Text([job.roLabel, assignee].compactMap { $0 }.joined(separator: " · "))
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
                    .lineLimit(large ? nil : 2)
                if let vehicle = store.vehicle(job)?.title {
                    Label(vehicle, systemImage: CarvisIcon.vehicle)
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.muted)
                        .lineLimit(large ? nil : 1)
                }
            }
            if !large { Spacer(minLength: CarvisSpace.xs) }
            if pending > 0 {
                CarvisStatusChip(text: pending == 1 ? "1 note" : "\(pending) notes", icon: "text.bubble.fill", tone: .neutral)
            } else if showStatus {
                CarvisStatusChip(text: job.status.title, tone: job.status == .completed ? .positive : .neutral)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 12)
        .frame(minHeight: 60)
        .contentShape(Rectangle())
        .overlay(alignment: .bottom) {
            if divider { Rectangle().fill(CarvisColor.line.opacity(0.7)).frame(height: 0.5).padding(.leading, 52) }
        }
        .accessibilityElement(children: .combine)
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
    @FocusState private var titleFocused: Bool

    var body: some View {
        CarvisScreen(simulated: store.simulated) {
            CarvisScreenHeader(title: "New job")
            if store.garage.vehicles.isEmpty, store.garage.loaded {
                CarvisStateView(kind: .empty, title: "Add the vehicle first",
                                message: "A job is for a vehicle in this Garage. Switch to My work to add it.", icon: CarvisIcon.vehicle)
            } else {
                VStack(alignment: .leading, spacing: 8) {
                    FieldLabel(text: "What's the job?")
                    TextField("Front brake service", text: $title)
                        .font(CarvisFont.heading(22, relativeTo: .title2))
                        .focused($titleFocused)
                        .carvisField(focused: titleFocused)
                    FieldLabel(text: "Repair order").padding(.top, 6)
                    TextField("Optional", text: $reference)
                        // Mono for the reference itself only; the placeholder is words, in Inter (G13).
                        .font(reference.isEmpty ? CarvisType.body : CarvisType.numeral(17, relativeTo: .body))
                        .textInputAutocapitalization(.characters)
                        .autocorrectionDisabled()
                        .carvisField()
                }
                .carvisArrival(0)
                CarvisRowGroup(title: "Vehicle") {
                    ForEach(Array(store.garage.vehicles.enumerated()), id: \.element.id) { index, vehicle in
                        Button { vehicleID = vehicle.id } label: {
                            CarvisRow(icon: "car.side", title: vehicle.title, accessory: .selected(vehicleID == vehicle.id),
                                      divider: index < store.garage.vehicles.count - 1)
                        }
                        .buttonStyle(.carvisRow)
                    }
                }
                .carvisArrival(1)
                CarvisRowGroup(title: "Assign to") {
                    let choices = store.access.assigneeChoices(members: store.members)
                    ForEach(Array(choices.enumerated()), id: \.element.id) { index, choice in
                        Button { assignee = choice } label: {
                            HStack(spacing: CarvisSpace.m) {
                                if choice.userID == nil {
                                    Image(systemName: "person.crop.circle.badge.questionmark")
                                        .font(.system(size: 22, weight: .light)).foregroundStyle(CarvisColor.muted)
                                        .frame(width: 32, height: 32)
                                } else {
                                    CarvisAvatar(name: choice.userID == store.userID ? store.greetingName : choice.title, size: 32)
                                }
                                Text(choice.title).font(CarvisType.headline).foregroundStyle(CarvisColor.text)
                                Spacer()
                                CarvisRowCheck(on: assignee == choice)
                            }
                            .padding(.vertical, 10)
                            .frame(minHeight: 54)
                            .contentShape(Rectangle())
                            .overlay(alignment: .bottom) {
                                if index < choices.count - 1 {
                                    Rectangle().fill(CarvisColor.line.opacity(0.7)).frame(height: 0.5).padding(.leading, 48)
                                }
                            }
                        }
                        .buttonStyle(.carvisRow)
                        .accessibilityAddTraits(assignee == choice ? [.isButton, .isSelected] : .isButton)
                    }
                    if let note = store.access.assigneeLimitNote {
                        Text(note).font(CarvisType.caption).foregroundStyle(CarvisColor.muted).padding(.top, 6)
                    }
                }
                .carvisArrival(2)
                if let problem = store.create.problem {
                    ManagerProblemBanner(problem: problem, retry: nil)
                }
                Button {
                    Task { if let result = await store.createJob(draft) { opened(result.job, result.accepted) } }
                } label: {
                    if store.create.isSending {
                        HStack(spacing: 10) { ProgressView().tint(CarvisColor.white); Text("Saving") }
                    } else {
                        Label(store.create.problem?.isRetryable == true ? "Try again" : "Save job", systemImage: "checkmark")
                    }
                }
                .buttonStyle(.carvisPrimary)
                .disabled(draft == nil || store.create.isSending)
            }
        }
        .navigationTitle("")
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

/// A row's selected mark.
struct CarvisRowCheck: View {
    let on: Bool
    var body: some View {
        Image(systemName: on ? "checkmark.circle.fill" : "circle")
            .font(.system(size: 22, weight: .regular))
            .foregroundStyle(on ? CarvisColor.petrol : CarvisColor.line)
            .contentTransition(.symbolEffect(.replace))
            .accessibilityHidden(true)
    }
}

// MARK: M05 · Job detail

struct ManagerJobDetailView: View {
    @State private var model: ManagerJobModel
    @Environment(\.dismiss) private var dismiss
    @State private var pendingChoice: AssigneeChoice?
    @State private var confirmCancel = false

    init(store: ManagerStore, job: V1.Job) {
        _model = State(initialValue: store.detail(for: job))
    }

    private var job: V1.Job { model.job }

    var body: some View {
        CarvisScreen(simulated: job.simulated) {
            if model.gone {
                CarvisStateView(kind: .unavailable, title: "Job not available", message: "It may have been removed.",
                                actionTitle: "Back to jobs", actionIcon: "chevron.left", action: { dismiss() })
            } else {
                content
            }
        }
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
        .task { await model.load() }
        .refreshable { await model.load() }
        .alert(pendingChoice.map { $0.userID == nil ? "Unassign this job?" : "Assign to \($0.title)?" } ?? "",
                            isPresented: Binding(get: { pendingChoice != nil }, set: { if !$0 { pendingChoice = nil } })) {
            Button(pendingChoice?.userID == nil ? "Unassign" : "Assign") {
                if let choice = pendingChoice { Task { await model.assign(choice) } }
                pendingChoice = nil
            }
            Button("Keep as it is", role: .cancel) { pendingChoice = nil }
        } message: {
            Text(job.status == .inProgress ? "They continue it on the same confirmed vehicle." : "The job stays scheduled.")
        }
        .alert("Cancel this job?", isPresented: $confirmCancel) {
            Button("Cancel job", role: .destructive) { Task { await model.cancel() } }
            Button("Keep job", role: .cancel) {}
        } message: {
            Text("A cancelled job can't be started or changed again.")
        }
    }

    @ViewBuilder
    private var content: some View {
        VStack(alignment: .leading, spacing: 8) {
            JobTagLine(ro: job.roLabel) {
                CarvisStatusChip(text: job.status.title, tone: job.status == .completed ? .positive : .neutral)
            }
            Text(job.title)
                .font(CarvisType.display)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityAddTraits(.isHeader)
                .preference(key: CarvisHeaderTitleKey.self, value: job.title)
        }
        .carvisArrival(0)
        VStack(spacing: 0) {
            CarvisRow(icon: "car.side", title: model.vehicle?.title ?? "This shop's vehicle",
                      status: job.vehicleSnapshotID != nil ? "Confirmed for this job" : nil, tone: .positive)
            assigneeRow
        }
        .carvisArrival(1)
        JobLifecycleTrack(status: job.status).carvisArrival(2)
        if let problem = model.gate.problem {
            ManagerProblemBanner(problem: problem, retry: model.canRetryPatch ? { Task { await model.retryPatch() } } : nil)
        }
        if let done = model.done {
            CarvisStatusLine(text: done, tone: .positive).transition(.opacity)
        }
        if job.status == .completed {
            if let summary = job.completionSummary {
                CarvisQuote(text: summary, byline: "Summary · \(ManagerTime.short(job.completedAt))")
            } else {
                CarvisStatusLine(text: "Completed without a summary · \(ManagerTime.short(job.completedAt))", tone: .positive)
            }
        }
        notes
        CarvisRowGroup(title: "Activity") {
            CarvisTimeline(items: JobActivity.timeline(job: job, observations: model.observations).map(JobTimelineItem.make))
                .padding(.top, 8)
        }
        VStack(spacing: 0) {
            NavigationLink(value: ManagerRoute.history(vehicleID: job.vehicleID, title: model.vehicle?.title ?? "This vehicle")) {
                CarvisRow(icon: "clock.arrow.circlepath", title: "Service history", detail: model.vehicle?.title, accessory: .chevron)
            }
            .buttonStyle(.carvisRow)
            CarvisRow(icon: "arrow.triangle.2.circlepath", title: "Shop system",
                      detail: job.simulated ? "Simulated · Nothing is sent" : "None connected", divider: false)
        }
        .padding(.top, CarvisSpace.s)
        if model.canCancel {
            Button(role: .destructive) { confirmCancel = true } label: {
                Label("Cancel job", systemImage: "xmark.circle")
            }
            .buttonStyle(.carvisQuietDestructive)
            .disabled(model.gate.isSending)
            .frame(maxWidth: .infinity)
            .padding(.top, CarvisSpace.l)
        }
    }

    @ViewBuilder
    private var assigneeRow: some View {
        let name = model.assignee
        let row = HStack(spacing: CarvisSpace.m) {
            if job.assigneeUserID == nil {
                Image(systemName: "person.crop.circle.badge.questionmark")
                    .font(.system(size: 19)).foregroundStyle(CarvisColor.muted).frame(width: 26)
            } else {
                CarvisAvatar(name: name == "A technician" ? nil : (name == "You" ? model.store.greetingName : name), size: 28)
                    .frame(width: 26)
            }
            VStack(alignment: .leading, spacing: 2) {
                Text(name).font(CarvisType.headline).foregroundStyle(CarvisColor.text)
                if let started = job.startedAt {
                    Text("Started \(ManagerTime.short(started))").font(CarvisType.detail).foregroundStyle(CarvisColor.muted)
                }
            }
            Spacer()
            if model.canReassign {
                Text(job.assigneeUserID == nil ? "Assign" : "Change")
                    .font(CarvisType.label).foregroundStyle(CarvisColor.petrol)
                Image(systemName: "chevron.up.chevron.down").font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(CarvisColor.muted)
            }
        }
        .padding(.vertical, 12)
        .frame(minHeight: 56)
        .contentShape(Rectangle())
        if model.canReassign {
            Menu {
                ForEach(model.choices) { choice in
                    Button {
                        pendingChoice = choice
                    } label: {
                        if choice.userID == job.assigneeUserID {
                            Label(choice.title, systemImage: "checkmark")
                        } else {
                            Text(choice.title)
                        }
                    }
                    .disabled(choice.userID == job.assigneeUserID)
                }
            } label: { row }
            .disabled(model.gate.isSending)
            .accessibilityLabel("Assigned to \(name)")
            .accessibilityHint("Choose who does this job")
        } else {
            row.accessibilityElement(children: .combine)
        }
    }

    @ViewBuilder
    private var notes: some View {
        if !model.observations.isEmpty {
            CarvisRowGroup(title: "Notes") {
                ForEach(Array(model.observations.enumerated()), id: \.element.id) { index, observation in
                    NavigationLink(value: ManagerRoute.observation(job, observation)) {
                        HStack(alignment: .top, spacing: CarvisSpace.m) {
                            CarvisQuote(text: ObservationCopy.text(observation),
                                        byline: "\(observation.isAcknowledged ? "Acknowledged" : "Needs review") · \(ManagerTime.short(observation.createdAt))")
                            Spacer(minLength: 4)
                            Image(systemName: observation.isAcknowledged ? CarvisIcon.confirmed : CarvisIcon.chevron)
                                .font(.system(size: observation.isAcknowledged ? 17 : 13, weight: .semibold))
                                .foregroundStyle(observation.isAcknowledged ? CarvisColor.green : CarvisColor.muted.opacity(0.7))
                        }
                        .padding(.vertical, 10)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.carvisRow)
                    .carvisArrival(index)
                }
            }
        } else if model.loading {
            CarvisSkeleton(rows: 1, label: "Loading notes")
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
    private var author: String { AssigneeText.text(observation.authorUserID, me: model.store.userID, members: model.store.members) }

    var body: some View {
        CarvisScreen(simulated: observation.simulated) {
            Group {
                if observation.isAcknowledged {
                    acknowledged
                } else {
                    review
                }
            }
            .transition(.carvisPush())
        }
        .animation(.carvisCard, value: observation.isAcknowledged)
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
        .task { await model.load() }
    }

    private var review: some View {
        VStack(alignment: .leading, spacing: CarvisSpace.l) {
            FlowHeading(title: "Needs review", context: model.job.heading)
            HStack(alignment: .top, spacing: 12) {
                CarvisAvatar(name: author == "A technician" ? nil : author, size: 40)
                CarvisQuote(text: ObservationCopy.text(observation), large: true,
                            byline: "\(author) · \(ManagerTime.short(observation.createdAt))")
            }
            Label("A technician's observation, not an AI diagnosis.", systemImage: "person.badge.shield.checkmark")
                .font(CarvisType.detail).foregroundStyle(CarvisColor.muted)
            Text("Acknowledging records that you read it. It approves no extra work. Talk it through in the shop.")
                .font(CarvisType.body).foregroundStyle(CarvisColor.text)
                .fixedSize(horizontal: false, vertical: true)
            if let problem = model.gate.problem {
                ManagerProblemBanner(problem: problem,
                                     retry: model.gate.canRetry(name) ? { Task { await model.retryAcknowledge(observation) } } : nil)
            }
            if model.access.canAcknowledge {
                Button { Task { await model.acknowledge(observation) } } label: {
                    if model.gate.isSending {
                        HStack(spacing: 10) { ProgressView().tint(CarvisColor.white); Text("Acknowledging") }
                    } else {
                        Label("Acknowledge", systemImage: "checkmark")
                    }
                }
                .buttonStyle(.carvisPrimary)
                .disabled(model.gate.isSending)
                .accessibilityIdentifier("acknowledge")
            }
        }
    }

    private var acknowledged: some View {
        VStack(spacing: CarvisSpace.l) {
            CarvisMoment(title: "Acknowledged", detail: [model.job.roLabel, ManagerTime.short(observation.acknowledgedAt)]
                .compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · "))
                .padding(.top, CarvisSpace.xl)
            CarvisQuote(text: ObservationCopy.text(observation), byline: author)
                .frame(maxWidth: .infinity, alignment: .leading)
            CarvisRow(icon: "checkmark.shield", title: "Work authorization", detail: "Unchanged · No extra work approved",
                      divider: false)
            Button(action: backToWorkspace) { Label("Done", systemImage: "checkmark") }
                .buttonStyle(.carvisPrimary)
                .accessibilityIdentifier("backToOverview")
        }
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
            FlowHeading(title: "Service history", context: title)
            if let problem = model.problem {
                ManagerProblemBanner(problem: problem, retry: problem.isRetryable ? { Task { await model.load() } } : nil)
            }
            if !model.loaded {
                CarvisSkeleton(rows: 3, label: "Loading history")
            } else if model.jobs.isEmpty {
                CarvisStateView(kind: .empty, title: "No completed jobs", icon: "clock.arrow.circlepath")
            } else {
                CarvisTimeline(items: model.jobs.map { job in
                    CarvisTimeline.Item(id: job.id, icon: "flag.checkered", title: job.heading,
                                        detail: job.completionSummary ?? "No summary",
                                        time: ManagerTime.short(job.completedAt), tone: .positive)
                })
            }
        }
        .navigationTitle("")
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
            CarvisScreenHeader(title: "Connected tools")
            IntegrationsList(items: items, problem: problem) { Task { await load() } }
            if let back {
                Button(action: back) { Label("Done", systemImage: "checkmark") }
                    .buttonStyle(.carvisSecondary)
            }
        }
        .navigationTitle("")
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
            VStack(spacing: 0) {
                ForEach(Array(items.items.enumerated()), id: \.element.id) { index, item in
                    // The status reads in full on its own line under the name: a trailing chip truncated it.
                    HStack(alignment: .top, spacing: CarvisSpace.m) {
                        Image(systemName: icon(IntegrationCopy.category(item)))
                            .font(.system(size: 19)).foregroundStyle(CarvisColor.muted).frame(width: 26)
                            .padding(.top, 2)
                        VStack(alignment: .leading, spacing: 3) {
                            Text(IntegrationCopy.category(item)).font(CarvisType.headline)
                                .fixedSize(horizontal: false, vertical: true)
                            Text(IntegrationCopy.name(item)).font(CarvisType.detail).foregroundStyle(CarvisColor.muted)
                            CarvisStatusLine(text: IntegrationCopy.status(item), tone: IntegrationCopy.tone(item).tone)
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 13)
                    .overlay(alignment: .bottom) {
                        if index < items.items.count - 1 {
                            Rectangle().fill(CarvisColor.line.opacity(0.7)).frame(height: 0.5).padding(.leading, 42)
                        }
                    }
                    .accessibilityElement(children: .combine)
                    .carvisArrival(index)
                }
            }
            Text(IntegrationCopy.footer).font(CarvisType.caption).foregroundStyle(CarvisColor.muted)
        } else if problem == nil {
            CarvisSkeleton(rows: 3, label: "Loading tools")
        }
    }

    private func icon(_ category: String) -> String {
        let lower = category.lowercased()
        if lower.contains("manual") || lower.contains("source") || lower.contains("repair") { return CarvisIcon.source }
        if lower.contains("shop") || lower.contains("management") { return "building.2" }
        if lower.contains("vin") || lower.contains("decod") { return CarvisIcon.vin }
        if lower.contains("voice") || lower.contains("call") { return CarvisIcon.live }
        return CarvisIcon.tools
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
        CarvisScreen(simulated: simulated) {
            CarvisScreenHeader(title: RoleSwitchCopy.title, subtitle: shopName)
            VStack(spacing: 10) {
                option(.manageShop, RoleSwitchCopy.manageTitle, RoleSwitchCopy.manageDetail, CarvisIcon.shop)
                option(.myWork, RoleSwitchCopy.myWorkTitle, RoleSwitchCopy.myWorkDetail, CarvisIcon.jobs)
            }
            Text("Same sign-in and role. Only this iPhone's view changes.")
                .font(CarvisType.caption).foregroundStyle(CarvisColor.muted)
        }
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
    }

    private func option(_ value: ShellView, _ title: String, _ detail: String, _ icon: String) -> some View {
        let on = view == value
        return Button {
            view = value
            dismiss()
        } label: {
            HStack(spacing: CarvisSpace.m) {
                Image(systemName: icon)
                    .font(.system(size: 20, weight: .medium))
                    .foregroundStyle(on ? CarvisColor.white : CarvisColor.text)
                    .frame(width: 48, height: 48)
                    .background(on ? CarvisColor.petrol : CarvisColor.surface2, in: Circle())
                VStack(alignment: .leading, spacing: 3) {
                    Text(title).font(CarvisType.title3).foregroundStyle(CarvisColor.text)
                    Text(detail).font(CarvisType.detail).foregroundStyle(CarvisColor.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 6)
                CarvisRowCheck(on: on)
            }
            .padding(CarvisSpace.m)
            .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous))
            .contentShape(RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous))
        }
        .buttonStyle(.carvisObject)
        .accessibilityAddTraits(on ? [.isButton, .isSelected] : .isButton)
    }
}

// MARK: Small pieces

/// A manager request that did not go through, as a calm notice (no amber).
struct ManagerProblemBanner: View {
    let problem: ManagerProblem
    var retry: (() -> Void)?

    var body: some View {
        CarvisNotice(kind: problem.message.contains("offline") ? .offline : .error, message: problem.message,
                     actionTitle: retry == nil ? nil : "Try again", action: retry)
    }
}

struct ManagerSectionTitle: View {
    let text: String
    var body: some View { CarvisSectionHeader(title: text) }
}

struct ManagerTextField: View {
    let title: String
    @Binding var text: String
    var autocapitalize = true
    @FocusState private var focused: Bool

    var body: some View {
        TextField(title, text: $text)
            .font(CarvisType.body)
            .textInputAutocapitalization(autocapitalize ? .sentences : .never)
            .autocorrectionDisabled(!autocapitalize)
            .focused($focused)
            .carvisField(focused: focused)
    }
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

    /// "10:36 AM" today, "Dec 19, 10:36 AM" otherwise.
    static func short(_ stamp: String?) -> String {
        guard let stamp else { return "" }
        return JobTime.text(stamp) ?? stamp
    }
}
