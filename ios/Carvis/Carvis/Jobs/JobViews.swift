import SwiftUI

// The technician's job journey (Figma 05 · T01, T05–T11), phase 4. One job screen with the next step on it, and the
// two writes that need the technician's read-back as their own pushed screens: a note (T08, T09) and finishing (T10,
// T11). Every write still goes draft → exact read-back → explicit confirmation → saved or failed, through
// `JobDetailMachine`; nothing here sends anything the machine did not return.

// MARK: Navigation out of a job

/// How a job screen leaves: back to the work list, or straight on to another job (after a completion).
struct JobFlowNavigation {
    var backToWork: () -> Void = {}
    var open: (V1.Job) -> Void = { _ in }
}

extension EnvironmentValues {
    @Entry var jobFlow = JobFlowNavigation()
}

// MARK: All jobs

/// Every job the server returns for the caller, filtered by one tap: open first.
struct JobsListView: View {
    let store: JobStore
    @State private var filter: Filter = .open

    enum Filter: Hashable { case open, closed }

    var body: some View {
        CarvisScreen(simulated: store.simulated) {
            CarvisScreenHeader(title: "Jobs")
            CarvisFilterPills(pills: [.init(value: Filter.open, title: "Open", count: store.openJobs.count),
                                      .init(value: Filter.closed, title: "Done", count: store.closedJobs.count)],
                              selection: $filter)
            if let problem = store.problem {
                CarvisNotice(kind: problem.message.contains("offline") ? .offline : .error, message: problem.message,
                             actionTitle: problem.isRetryable ? "Try again" : nil,
                             action: problem.isRetryable ? { Task { await store.reload() } } : nil)
            }
            let shown = filter == .open ? store.openJobs : store.closedJobs
            if !store.loaded && store.loading {
                CarvisSkeleton(rows: 4, label: "Loading jobs")
            } else if store.loaded && shown.isEmpty {
                CarvisStateView(kind: .empty, title: filter == .open ? "Nothing open" : "Nothing done yet",
                                icon: filter == .open ? "checkmark.circle" : CarvisIcon.empty)
            }
            VStack(spacing: 0) {
                ForEach(Array(shown.enumerated()), id: \.element.id) { index, job in
                    NavigationLink(value: JobRoute.job(job)) {
                        HomeJobRow(job: job, vehicle: store.garage.vehicles.first { $0.id == job.vehicleID }?.title,
                                   divider: index < shown.count - 1)
                    }
                    .buttonStyle(.carvisRow)
                    .carvisArrival(index)
                }
            }
            .id(filter)
            .transition(.opacity)
        }
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
        .task { await store.reload() }
        .refreshable { await store.reload() }
    }
}

// MARK: New job (T05 "Start a job")

/// A job for one of this shop's vehicles: the vehicle in your bay is chosen already; a title; an optional RO.
/// It is saved scheduled; starting it is the next step, on a confirmed vehicle.
struct NewJobView: View {
    let store: JobStore
    /// The created job and whether the current attempt accepted it; the caller decides whether to navigate.
    var opened: (V1.Job, Bool) -> Void
    @State private var vehicleID: String?
    @State private var title = ""
    @State private var reference = ""
    @State private var choosing = false
    @FocusState private var titleFocused: Bool

    var body: some View {
        CarvisScreen(simulated: store.simulated) {
            CarvisScreenHeader(title: "New job")
            if store.garage.vehicles.isEmpty, store.garage.loaded {
                CarvisStateView(kind: .empty, title: "Add the vehicle first", message: "A job is for a vehicle in this Garage.",
                                icon: CarvisIcon.vehicle)
            } else {
                vehiclePicker
                VStack(alignment: .leading, spacing: 8) {
                    FieldLabel(text: "What's the job?")
                    TextField("Front brake service", text: $title)
                        .font(CarvisFont.heading(22, relativeTo: .title2))
                        .focused($titleFocused)
                        .submitLabel(.next)
                        .carvisField(focused: titleFocused)
                    FieldLabel(text: "Repair order")
                        .padding(.top, 6)
                    TextField("Optional", text: $reference)
                        .font(CarvisType.numeral(17, relativeTo: .body))
                        .textInputAutocapitalization(.characters)
                        .autocorrectionDisabled()
                        .carvisField()
                }
                .carvisArrival(1)
                if let problem = store.create.problem {
                    CarvisNotice(kind: problem.message.contains("offline") ? .offline : .error, message: problem.message)
                }
                Button {
                    Task { if let result = await store.createJob(draftBody) { opened(result.job, result.accepted) } }
                } label: {
                    if store.create.isSending {
                        HStack(spacing: 10) { ProgressView().tint(CarvisColor.white); Text("Saving") }
                    } else {
                        Label(store.create.problem?.isRetryable == true ? "Try again" : "Save job",
                              systemImage: store.create.problem?.isRetryable == true ? CarvisIcon.retry : "checkmark")
                    }
                }
                .buttonStyle(.carvisPrimary)
                .disabled(draftBody == nil || store.create.isSending)
                .padding(.top, 4)
                if draftBody == nil, !title.isEmpty || !reference.isEmpty {
                    Text("Title up to 120 characters · RO up to 40")
                        .font(CarvisType.caption).foregroundStyle(CarvisColor.muted)
                }
            }
        }
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
        .onAppear {
            store.beginCreate()
            if vehicleID == nil { vehicleID = store.garage.active?.vehicleID ?? store.garage.vehicles.first?.id }
        }
        .task { if !store.garage.loaded { await store.garage.reload() } }
    }

    private var chosen: V1.Vehicle? { store.garage.vehicles.first { $0.id == vehicleID } }

    /// The vehicle in your bay, preselected; one tap opens the others.
    private var vehiclePicker: some View {
        VStack(alignment: .leading, spacing: 0) {
            FieldLabel(text: "Vehicle")
            Button {
                withAnimation(.carvisStatus) { choosing.toggle() }
            } label: {
                CarvisRow(icon: "car.side.fill", title: chosen?.title ?? "Choose a vehicle",
                          detail: chosen.map { store.garage.isActive($0) ? "In your bay · Confirmed" : "Not confirmed yet" },
                          accessory: .chevron, divider: choosing)
            }
            .buttonStyle(.carvisRow)
            .accessibilityHint("Choose another vehicle")
            if choosing {
                ForEach(store.garage.vehicles.filter { $0.id != vehicleID }) { vehicle in
                    Button {
                        vehicleID = vehicle.id
                        withAnimation(.carvisStatus) { choosing = false }
                    } label: {
                        CarvisRow(icon: "car.side", title: vehicle.title, detail: store.garage.isActive(vehicle) ? "In your bay" : nil,
                                  accessory: .selected(false))
                    }
                    .buttonStyle(.carvisRow)
                    .transition(.opacity.combined(with: .move(edge: .top)))
                }
            }
        }
        .carvisArrival(0)
    }

    private var draftBody: JobCreateBody? {
        guard let vehicleID else { return nil }
        return JobCreateBody(vehicleID: vehicleID, title: title, reference: reference)
    }
}

// MARK: T06–T07 · One job

struct JobDetailView: View {
    @State private var model: JobDetailModel
    let store: JobStore
    var openGarage: () -> Void
    @Environment(\.dismiss) private var dismiss
    @Environment(\.carvisTalk) private var talk
    @Environment(\.dynamicTypeSize) private var typeSize
    @Environment(DictationController.self) private var dictation
    @State private var screenID = UUID()
    @State private var noting = false
    @State private var finishing = false
    @State private var confirmingVehicle: V1.Vehicle?

    init(store: JobStore, job: V1.Job, openGarage: @escaping () -> Void) {
        _model = State(initialValue: store.detail(for: job))
        self.store = store
        self.openGarage = openGarage
    }

    private var job: V1.Job { model.job }
    private var machine: JobDetailMachine { model.machine }

    var body: some View {
        screen
            .navigationTitle("")
            .navigationBarTitleDisplayMode(.inline)
            .task { await model.load() }
            .refreshable { await model.load() }
            .onAppear { dictation.screenAppeared(screenID, readBack: nil) }
            .onDisappear { dictation.screenLeft(screenID) }
            .onChange(of: machine.done) { _, done in
                if done == .started { MomentCues.play(.saved) }
            }
            .navigationDestination(isPresented: $noting) { JobNoteScreen(model: model) }
            .navigationDestination(isPresented: $finishing) { JobFinishScreen(model: model, store: store) }
            .navigationDestination(item: $confirmingVehicle) { vehicle in confirmScreen(vehicle) }
    }

    private func confirmScreen(_ vehicle: V1.Vehicle) -> some View {
        ConfirmVehicleView(store: model.garage, vehicle: vehicle, simulated: job.simulated, path: .constant([]),
                           context: job.heading, onConfirmed: { confirmingVehicle = nil })
    }

    private var screen: some View {
        CarvisScreen(simulated: job.simulated) {
            if model.gone {
                CarvisStateView(kind: .unavailable, title: "Job not available",
                                message: "It may have been reassigned or removed.",
                                actionTitle: "Back to jobs", actionIcon: "chevron.left", action: { dismiss() })
            } else {
                header
                JobLifecycleTrack(status: job.status)
                    .padding(.vertical, 4)
                    .carvisArrival(1)
                problemNotice
                stateSection
                    .carvisArrival(2)
                notesSection
                activitySection
                shopSystemRow
            }
        }
    }

    @ViewBuilder
    private var problemNotice: some View {
        if let problem = machine.problem {
            let retry: (() -> Void)? = machine.canRetry ? { Task { await model.retry() } } : nil
            let reconfirm: (() -> Void)? = problem.next == .reconfirmVehicle ? { confirmVehicle() } : nil
            CarvisNotice(kind: problem.message.contains("offline") ? .offline : .error, message: problem.message,
                         actionTitle: retry == nil ? nil : "Try again", action: retry,
                         secondaryTitle: reconfirm == nil ? nil : "Confirm vehicle", secondary: reconfirm)
        }
    }

    // MARK: Header

    private var header: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 8) {
                JobTagLine(ro: job.roLabel) {
                    CarvisStatusChip(text: job.status.title, icon: statusIcon,
                                     tone: job.status == .completed ? .positive : .neutral)
                }
                Text(job.title)
                    .font(CarvisType.display)
                    .foregroundStyle(CarvisColor.text)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityAddTraits(.isHeader)
                    .preference(key: CarvisHeaderTitleKey.self, value: job.title)
            }
            VStack(spacing: 0) {
                vehicleLine
                CarvisRow(icon: "person", title: model.isAssignee ? "You" : model.assignment,
                          detail: model.isAssignee ? "Assigned to you" : nil, divider: false)
            }
        }
        .carvisArrival(0)
    }

    private var statusIcon: String? {
        switch job.status {
        case .inProgress: "wrench.adjustable.fill"
        case .scheduled: "calendar"
        case .completed: CarvisIcon.confirmed
        case .cancelled: "xmark.circle"
        case .other: nil
        }
    }

    @ViewBuilder
    private var vehicleLine: some View {
        let confirmed: Bool = {
            if job.status != .scheduled { return job.vehicleSnapshotID != nil }
            if case .ready = model.startGate { return true }
            return false
        }()
        CarvisRow(icon: confirmed ? "car.side.fill" : "car.side", title: model.vehicle?.title ?? "This job's vehicle",
                  status: confirmed ? (job.status == .scheduled ? "Confirmed" : "Confirmed for this job") : nil,
                  tone: .positive)
    }

    // MARK: State

    @ViewBuilder
    private var stateSection: some View {
        switch job.status {
        case .scheduled: startSection
        case .inProgress: workSection
        case .completed: completedSection
        case .cancelled:
            CarvisStateView(kind: .unavailable, title: "Cancelled", message: "It can't be started or changed.",
                            icon: "xmark.circle")
        case .other:
            CarvisStateView(kind: .unavailable, title: "Status not shown", message: "Update CARVIS to work on this job.")
        }
    }

    @ViewBuilder
    private var startSection: some View {
        switch model.startGate {
        case .ready:
            VStack(alignment: .leading, spacing: 10) {
                Button { Task { await model.start() } } label: {
                    if machine.isSending {
                        HStack(spacing: 10) { ProgressView().tint(CarvisColor.white); Text("Starting") }
                    } else {
                        Label("Start job", systemImage: "play.fill")
                    }
                }
                .buttonStyle(.carvisPrimary)
                .disabled(machine.isSending)
                .accessibilityIdentifier("jobStart")
                Text("The vehicle stays selected while you work.")
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
            }
        case .needsConfirmation(let reason):
            CarvisNotice(kind: .info, message: reason, actionTitle: "Confirm vehicle", actionIcon: "checkmark.seal",
                         action: confirmVehicle)
        case .notStartable(let reason):
            CarvisNotice(kind: .info, message: reason)
        }
    }

    private func confirmVehicle() {
        if let vehicle = model.vehicle, !vehicle.isArchived { confirmingVehicle = vehicle } else { openGarage() }
    }

    /// In progress: talk first, then the two things you do with your hands full: a note, and finishing.
    @ViewBuilder
    private var workSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            if machine.done == .started {
                CarvisStatusLine(text: "Started · CARVIS has this vehicle", tone: .positive)
                    .transition(.opacity)
            }
            Button(action: talk) {
                Label("Talk to CARVIS", systemImage: CarvisIcon.live)
            }
            .buttonStyle(.carvisPrimary)
            .accessibilityHint("Opens the call with this job's vehicle")
            let tiles = typeSize.isAccessibilitySize
                ? AnyLayout(VStackLayout(spacing: 10)) : AnyLayout(HStackLayout(spacing: 10))
            tiles {
                if model.isAssignee {
                    CarvisActionTile(title: "Add note", icon: "mic") { noting = true }
                        .accessibilityIdentifier("jobAddNote")
                        .accessibilityHint("Dictate or type what you found. You check it before it's sent.")
                }
                CarvisActionTile(title: "Finish job", icon: "flag.checkered") { finishing = true }
                    .accessibilityIdentifier("jobFinish")
            }
            if !model.isAssignee {
                Text("Only the assigned technician adds notes.")
                    .font(CarvisType.detail).foregroundStyle(CarvisColor.muted)
            }
        }
        .animation(.carvisStatus, value: machine.done)
    }

    @ViewBuilder
    private var completedSection: some View {
        if let summary = job.completionSummary {
            CarvisQuote(text: summary, byline: completedLine.map { "Summary · \($0)" } ?? "Summary")
        } else {
            CarvisStatusLine(text: ["Completed without a summary", completedLine].compactMap { $0 }.joined(separator: " · "),
                             tone: .positive)
        }
    }

    private var completedLine: String? { job.completedAt.flatMap(JobTime.text) }

    // MARK: Notes, activity, shop system

    @ViewBuilder
    private var notesSection: some View {
        if !model.observations.isEmpty {
            CarvisRowGroup(title: "Notes") {
                VStack(alignment: .leading, spacing: 16) {
                    ForEach(Array(model.observations.reversed().enumerated()), id: \.element.id) { index, observation in
                        CarvisQuote(text: ObservationCopy.text(observation),
                                    byline: [NoteStatus.text(observation), JobTime.text(observation.createdAt)]
                                        .compactMap { $0 }.joined(separator: " · "))
                            .carvisArrival(index)
                    }
                }
                .padding(.top, 6)
            }
        }
    }

    private var activitySection: some View {
        CarvisRowGroup(title: "Activity") {
            CarvisTimeline(items: model.activity.map(JobTimelineItem.make))
                .padding(.top, 8)
        }
    }

    private var shopSystemRow: some View {
        CarvisRow(icon: "arrow.triangle.2.circlepath", title: "Shop system",
                  detail: job.simulated ? "Simulated · Nothing is sent" : "None connected · Kept in CARVIS", divider: false)
            .padding(.top, 4)
    }
}

/// A job activity line as a timeline node.
enum JobTimelineItem {
    static func make(_ item: JobActivity) -> CarvisTimeline.Item {
        switch item.kind {
        case .created:
            CarvisTimeline.Item(id: item.id, icon: "calendar", title: "Created", time: JobTime.text(item.at))
        case .started:
            CarvisTimeline.Item(id: item.id, icon: "play.fill", title: "Started", detail: "Vehicle confirmed",
                                time: JobTime.text(item.at), tone: .positive)
        case .observation:
            // The words are under Notes; the timeline says only that a note went, so nothing is said twice.
            CarvisTimeline.Item(id: item.id, icon: "text.bubble",
                                title: item.detail == "Read by a manager" ? "Note read by your manager" : "Note sent for review",
                                time: JobTime.text(item.at))
        case .completed:
            CarvisTimeline.Item(id: item.id, icon: "flag.checkered", title: "Completed", detail: nil,
                                time: JobTime.text(item.at), tone: .positive)
        }
    }
}

// MARK: Lifecycle track

/// Scheduled → In progress → Completed, drawn as three nodes on a rail. The rail fills to the stage reached; the
/// reached node carries a halo. Reduce Motion: it fades.
struct JobLifecycleTrack: View {
    let status: V1.Job.Status
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        if let reached = JobLifecycle.reached(status) {
            let ink = reached == 2 ? CarvisColor.green : CarvisColor.petrol
            VStack(alignment: .leading, spacing: 8) {
                GeometryReader { geometry in
                    let step = (geometry.size.width - 14) / 2
                    ZStack(alignment: .leading) {
                        Capsule().fill(CarvisColor.surface2).frame(height: 4).padding(.horizontal, 7)
                        Capsule().fill(ink)
                            .frame(width: step * CGFloat(reached) + 4, height: 4)
                            .padding(.leading, 7)
                        ForEach(0..<3, id: \.self) { index in
                            Circle()
                                .fill(index <= reached ? ink : CarvisColor.surface2)
                                .frame(width: 14, height: 14)
                                .background {
                                    if index == reached { Circle().fill(ink.opacity(0.18)).frame(width: 28, height: 28) }
                                }
                                .offset(x: step * CGFloat(index))
                        }
                    }
                    .frame(height: 28)
                }
                .frame(height: 28)
                if !typeSize.isAccessibilitySize {
                    HStack {
                        ForEach(Array(JobLifecycle.stages.enumerated()), id: \.offset) { index, name in
                            Text(name)
                                .font(CarvisFont.ui(12, weight: index == reached ? .semibold : .medium, relativeTo: .caption))
                                .foregroundStyle(index == reached ? CarvisColor.text : CarvisColor.muted)
                                .frame(maxWidth: .infinity, alignment: index == 0 ? .leading : (index == 1 ? .center : .trailing))
                        }
                    }
                }
            }
            .animation(reduceMotion ? .carvisFade : .carvisStep, value: reached)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Job \(JobLifecycle.stages[reached].lowercased()), step \(reached + 1) of 3")
        }
    }
}

// MARK: T08–T09 · A note: dictate, check, send for review

struct JobNoteScreen: View {
    let model: JobDetailModel
    @Environment(\.dismiss) private var dismiss
    @Environment(DictationController.self) private var dictation
    @State private var draft = JobDraft()
    @State private var base = ""
    @State private var screenID = UUID()
    @State private var sent = false
    @State private var pulse = WordPulse()
    @FocusState private var typing: Bool
    #if DEBUG
    @State private var lab = LabDictation(key: "CARVISLabDictate")
    #endif

    private var machine: JobDetailMachine { model.machine }

    var body: some View {
        CarvisScreen(simulated: model.job.simulated) {
            Group {
                if sent {
                    sentView
                } else if let text = reviewText {
                    review(text)
                } else {
                    compose
                }
            }
            .transition(.carvisPush())
        }
        .animation(.carvisPush, value: stage)
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
        .navigationBarBackButtonHidden(sent)
        .onAppear { dictation.screenAppeared(screenID, readBack: machine.readBack) }
        .onDisappear {
            dictation.screenLeft(screenID)
            if !sent, machine.readBack != nil { model.cancelReview() }
        }
        .onChange(of: machine.readBack) { _, readBack in
            if let readBack { dictation.readBackShown(readBack) } else { dictation.readBackHidden() }
        }
        .onChange(of: dictation.fill) { _, fill in
            guard let fill, fill.target == .observation else { return }
            draft = JobDraft(text: DictationText.merge(base: base, heard: fill.text), source: .dictated)
            pulse.bump()
        }
        .onChange(of: dictation.confirmation) { _, confirmation in
            guard let confirmation, confirmation.readBack == machine.readBack, confirmation.readBack.kind == .observation else { return }
            Task { await model.confirmObservation() }
        }
        .onChange(of: machine.done) { _, done in
            if done == .observationSent { withAnimation(.carvisCard) { sent = true } }
        }
    }

    /// The text being checked: the read-back, or the write in flight or failed (so a failure keeps the same words).
    private var reviewText: String? {
        switch machine.phase {
        case .reviewingObservation(let text, _): text
        case .sending(.observe(let body, _)), .failed(.observe(let body, _), _): body.text
        default: nil
        }
    }

    private var stage: Int { sent ? 2 : (reviewText == nil ? 0 : 1) }

    private var face: DictationFace {
        #if DEBUG
        if lab.active { return lab.face ?? .ready }
        #endif
        return DictationFace.of(dictation.state, target: .observation)
    }

    private var stored: String? { JobText.stored(draft.text, limit: JobText.observationLimit) }

    private var compose: some View {
        VStack(alignment: .leading, spacing: CarvisSpace.l) {
            FlowHeading(title: "Add a note", context: model.job.heading)
            DictationDial(face: face, pulse: pulse, hasText: !draft.text.isEmpty) { toggleDictation() }
                .frame(maxWidth: .infinity)
            CarvisTextArea(placeholder: "Or type what you found", text: Binding(get: { draft.text }, set: {
                draft = JobDraft(text: $0, source: .typed)
            }), limit: JobText.observationLimit, focus: $typing)
            .disabled(face.isLive)
            if let refusal = dictation.machine.refusal, refusal != .noReadBack {
                CarvisNotice(kind: .info, message: refusal.message)
            }
            Button(action: startReview) { Label("Check note", systemImage: "text.magnifyingglass") }
                .buttonStyle(.carvisPrimary)
                .disabled(stored == nil || machine.isSending || face.isLive)
                .accessibilityIdentifier("noteReview")
        }
    }

    private func toggleDictation() {
        #if DEBUG
        if lab.active { lab.tap(into: $draft, pulse: pulse); return }
        #endif
        switch face {
        case .listening, .starting: dictation.stop()
        case .ready, .unavailable:
            base = draft.text
            typing = false
            MomentCues.play(.activation)
            dictation.startDraft(.observation)
        case .finishing, .elsewhere: break
        }
    }

    private func startReview() {
        typing = false
        dictation.stop()
        _ = model.reviewObservation(draft)
    }

    private func review(_ text: String) -> some View {
        VStack(alignment: .leading, spacing: CarvisSpace.l) {
            FlowHeading(title: "Check your note", context: model.job.heading)
            CarvisQuote(text: text, large: true,
                        byline: draft.source == .dictated ? "Dictated · Saved exactly as shown" : "Saved exactly as shown")
            Label("Your observation, not an AI diagnosis. It goes to your manager for review and approves no extra work.",
                  systemImage: "person.badge.shield.checkmark")
                .font(CarvisType.detail)
                .foregroundStyle(CarvisColor.muted)
                .fixedSize(horizontal: false, vertical: true)
            if let problem = machine.problem {
                CarvisNotice(kind: problem.message.contains("offline") ? .offline : .error, message: problem.message,
                             actionTitle: machine.canRetry ? "Try again" : nil,
                             action: machine.canRetry ? { Task { await model.retry() } } : nil)
            }
            VStack(spacing: 10) {
                Button { Task { await model.confirmObservation() } } label: {
                    if machine.isSending {
                        HStack(spacing: 10) { ProgressView().tint(CarvisColor.white); Text("Sending") }
                    } else {
                        Label("Send for review", systemImage: "paperplane.fill")
                    }
                }
                .buttonStyle(.carvisPrimary)
                .disabled(machine.readBack == nil)
                .accessibilityIdentifier("noteSend")
                if machine.readBack != nil { VoiceConfirmChip(action: "sends this note") }
                Button { model.cancelReview() } label: { Label("Edit", systemImage: "pencil") }
                    .buttonStyle(.carvisSecondary)
                    .disabled(machine.isSending)
            }
        }
    }

    private var sentView: some View {
        VStack(spacing: CarvisSpace.l) {
            CarvisMoment(title: "Sent for review", detail: "Saved to the job. Your manager sees it under Needs review.")
                .padding(.top, CarvisSpace.xl)
            if let last = model.observations.last {
                CarvisQuote(text: ObservationCopy.text(last))
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            VStack(spacing: 10) {
                Button { dismiss() } label: { Label("Back to job", systemImage: "chevron.left") }
                    .buttonStyle(.carvisPrimary)
                    .accessibilityIdentifier("noteBack")
                Button {
                    draft = JobDraft()
                    withAnimation(.carvisCard) { sent = false }
                } label: { Label("Add another", systemImage: "plus") }
                    .buttonStyle(.carvisSecondary)
            }
        }
    }
}

// MARK: T10–T11 · Finish: summary, the completion confirmation, done

struct JobFinishScreen: View {
    let model: JobDetailModel
    let store: JobStore
    @Environment(\.dismiss) private var dismiss
    @Environment(\.jobFlow) private var flow
    @Environment(DictationController.self) private var dictation
    @State private var draft = JobDraft()
    @State private var base = ""
    @State private var screenID = UUID()
    @State private var completed = false
    @State private var pulse = WordPulse()
    @FocusState private var typing: Bool
    #if DEBUG
    @State private var lab = LabDictation(key: "CARVISLabDictateSummary")
    #endif

    private var machine: JobDetailMachine { model.machine }

    var body: some View {
        CarvisScreen(simulated: model.job.simulated) {
            Group {
                if completed {
                    doneView
                } else if let summary = confirmSummary {
                    confirm(summary)
                } else {
                    compose
                }
            }
            .transition(.carvisPush())
        }
        .animation(.carvisPush, value: stage)
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
        .navigationBarBackButtonHidden(completed)
        .onAppear { dictation.screenAppeared(screenID, readBack: machine.readBack) }
        .onDisappear {
            dictation.screenLeft(screenID)
            if !completed, machine.readBack != nil { model.cancelReview() }
        }
        .onChange(of: machine.readBack) { _, readBack in
            if let readBack { dictation.readBackShown(readBack) } else { dictation.readBackHidden() }
        }
        .onChange(of: dictation.fill) { _, fill in
            guard let fill, fill.target == .summary else { return }
            draft = JobDraft(text: DictationText.merge(base: base, heard: fill.text), source: .dictated)
            pulse.bump()
        }
        .onChange(of: dictation.confirmation) { _, confirmation in
            guard let confirmation, confirmation.readBack == machine.readBack, confirmation.readBack.kind == .completion else { return }
            Task { await model.confirmCompletion() }
        }
        .onChange(of: machine.done) { _, done in
            if done == .completed { withAnimation(.carvisCard) { completed = true } }
        }
    }

    /// The completion being confirmed (its summary, which may be none), while reviewing, sending or failed.
    private var confirmSummary: String?? {
        switch machine.phase {
        case .reviewingCompletion(let summary, _): .some(summary)
        case .sending(.complete(let body)), .failed(.complete(let body), _): .some(body.summary)
        default: nil
        }
    }

    private var stage: Int { completed ? 2 : (confirmSummary == nil ? 0 : 1) }

    private var face: DictationFace {
        #if DEBUG
        if lab.active { return lab.face ?? .ready }
        #endif
        return DictationFace.of(dictation.state, target: .summary)
    }

    private var summaryTooLong: Bool {
        draft.text.trimmingCharacters(in: .whitespacesAndNewlines).unicodeScalars.count > JobText.summaryLimit
    }

    private var compose: some View {
        VStack(alignment: .leading, spacing: CarvisSpace.l) {
            FlowHeading(title: "Finish the job", context: model.job.heading)
            DictationDial(face: face, pulse: pulse, readyTitle: "Say what was done", hasText: !draft.text.isEmpty) { toggleDictation() }
                .frame(maxWidth: .infinity)
            CarvisTextArea(placeholder: "Summary (optional)", text: Binding(get: { draft.text }, set: {
                draft = JobDraft(text: $0, source: .typed)
            }), limit: JobText.summaryLimit, focus: $typing)
            .disabled(face.isLive)
            Button(action: startReview) { Label("Review completion", systemImage: "checklist") }
                .buttonStyle(.carvisPrimary)
                .disabled(summaryTooLong || machine.isSending || face.isLive)
                .accessibilityIdentifier("finishReview")
            Button { dictation.stop(); dismiss() } label: { Label("Keep job open", systemImage: "chevron.left") }
                .buttonStyle(.carvisSecondary)
        }
    }

    private func toggleDictation() {
        #if DEBUG
        if lab.active { lab.tap(into: $draft, pulse: pulse); return }
        #endif
        switch face {
        case .listening, .starting: dictation.stop()
        case .ready, .unavailable:
            base = draft.text
            typing = false
            MomentCues.play(.activation)
            dictation.startDraft(.summary)
        case .finishing, .elsewhere: break
        }
    }

    private func startReview() {
        typing = false
        dictation.stop()
        _ = model.reviewCompletion(draft)
    }

    /// The completion confirmation the contract requires: what will be stored, then one deliberate hold.
    private func confirm(_ summary: String?) -> some View {
        VStack(alignment: .leading, spacing: CarvisSpace.l) {
            FlowHeading(title: "Complete this job?", context: model.job.heading)
            if let summary {
                CarvisQuote(text: summary, large: true, byline: "Summary · Saved exactly as shown")
            } else {
                Label("No summary", systemImage: "text.badge.minus")
                    .font(CarvisType.headline).foregroundStyle(CarvisColor.muted)
            }
            VStack(spacing: 0) {
                CarvisRow(icon: "person", title: "Marked complete by you", divider: true)
                CarvisRow(icon: "text.bubble", title: notesLine, divider: true)
                CarvisRow(icon: "arrow.triangle.2.circlepath", title: "Shop system",
                          detail: model.job.simulated ? "Simulated · Nothing is sent" : "None connected", divider: false)
            }
            if let problem = machine.problem {
                CarvisNotice(kind: problem.message.contains("offline") ? .offline : .error, message: problem.message,
                             actionTitle: machine.canRetry ? "Try again" : nil,
                             action: machine.canRetry ? { Task { await model.retry() } } : nil)
            }
            VStack(spacing: 10) {
                HoldToConfirm(title: "Hold to complete", busyTitle: "Completing", doneTitle: "Completed",
                              busy: machine.isSending, done: machine.done == .completed) {
                    Task { await model.confirmCompletion() }
                }
                .disabled(machine.readBack == nil && !machine.isSending)
                .accessibilityIdentifier("finishHold")
                if machine.readBack != nil { VoiceConfirmChip(action: "completes this job") }
                Button { model.cancelReview() } label: { Label("Edit", systemImage: "pencil") }
                    .buttonStyle(.carvisSecondary)
                    .disabled(machine.isSending)
            }
        }
    }

    private var notesLine: String {
        let count = model.observations.count
        return count == 0 ? "No notes sent" : (count == 1 ? "1 note sent for review" : "\(count) notes sent for review")
    }

    private var next: V1.Job? { JobFlowNext.after(model.job, open: store.openJobs, me: store.userID) }

    private var doneView: some View {
        VStack(spacing: CarvisSpace.l) {
            CarvisMoment(title: "Job completed",
                         detail: [model.job.roLabel, model.job.completedAt.flatMap(JobTime.text)].compactMap { $0 }
                            .joined(separator: " · "),
                         symbol: "flag.checkered", cue: .end)
                .padding(.top, CarvisSpace.xl)
            if let summary = model.job.completionSummary {
                CarvisQuote(text: summary).frame(maxWidth: .infinity, alignment: .leading)
            }
            VStack(spacing: 10) {
                if let next {
                    Button { flow.open(next) } label: {
                        VStack(spacing: 2) {
                            Label("Next job", systemImage: "arrow.right")
                            Text(next.heading)
                                .font(CarvisType.caption)
                                .opacity(0.8)
                                .lineLimit(1)
                        }
                        .padding(.vertical, 6)
                    }
                    .buttonStyle(.carvisPrimary)
                    .accessibilityIdentifier("finishNext")
                }
                Button { flow.backToWork() } label: { Label("Back to work", systemImage: CarvisIcon.workspace) }
                    .buttonStyle(next == nil ? .carvisPrimary : .carvisSecondary)
                    .accessibilityIdentifier("finishBackToWork")
                Button("View job") { dismiss() }
                    .buttonStyle(.carvisQuiet)
            }
        }
    }
}

// MARK: Dictation on the dial

/// The CARVIS dial as the dictation control: tap to talk, tap again when done. While listening the rays move as
/// recognized words arrive (each new word gives a short pulse); nothing pretends to be an audio meter.
struct DictationDial: View {
    let face: DictationFace
    let pulse: WordPulse
    var readyTitle = "Tap to dictate"
    /// The field already holds words: a tap adds to them.
    var hasText = false
    let tap: () -> Void
    @Environment(\.dynamicTypeSize) private var typeSize
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(spacing: 10) {
            Button(action: tap) {
                CarvisDial(state: dialState, tint: CarvisColor.text, size: CarvisMetrics.dial,
                           levelSource: face == .listening ? { pulse.level(at: $0) } : nil)
                    .scaleEffect(size / CarvisMetrics.dial)
                    .frame(width: size, height: size)
                    .contentShape(Circle())
            }
            .buttonStyle(DialPressStyle())
            .disabled(!face.tappable)
            .accessibilityLabel(face == .listening ? "Stop dictating" : (face == .ready ? "Dictate" : face.title))
            .accessibilityIdentifier("dictationDial")
            VStack(spacing: 3) {
                Text(face == .ready ? (hasText ? "Tap to add more" : readyTitle) : face.title)
                    .font(CarvisFont.heading(24, relativeTo: .title2))
                    .foregroundStyle(CarvisColor.text)
                    .multilineTextAlignment(.center)
                    .id(face.title)
                    .transition(.carvisHandoff(.carvisText(reduceMotion: reduceMotion)))
                if let detail = face.detail {
                    Text(detail)
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.muted)
                        .multilineTextAlignment(.center)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .animation(.carvisStatus, value: face)
            .accessibilityElement(children: .combine)
            .accessibilityAddTraits(face == .listening ? .updatesFrequently : [])
        }
    }

    private var size: CGFloat { typeSize.isAccessibilitySize ? 120 : 168 }

    private var dialState: DialState {
        switch face {
        case .ready: .ready
        case .starting: .activating
        case .listening: .listening
        case .finishing: .waiting
        case .elsewhere: .paused(nil)
        case .unavailable: .unavailable(nil)
        }
    }
}

private struct DialPressStyle: ButtonStyle {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed && !reduceMotion ? 0.94 : 1)
            .animation(configuration.isPressed ? .carvisPress : .carvisRelease, value: configuration.isPressed)
            .sensoryFeedback(.impact(weight: .medium, intensity: 0.8), trigger: configuration.isPressed) { _, new in new }
    }
}

/// The dictation dial's motion source: each recognized word bumps it; it decays in about a quarter second, with a
/// faint resting sway while the microphone is open. Read at draw time, so no view state changes per frame.
final class WordPulse {
    private var last: Date = .distantPast
    private var energy: Double = 0

    func bump() {
        let now = Date()
        energy = min(1, energy * decay(now) + 0.75)
        last = now
    }

    func level(at date: Date) -> Double {
        let sway = 0.16 + 0.05 * sin(date.timeIntervalSinceReferenceDate * 5.3)
        return min(1, sway + energy * decay(date))
    }

    private func decay(_ date: Date) -> Double { exp(-max(0, date.timeIntervalSince(last)) / 0.26) }
}

/// The voice confirmation window on a read-back, as one quiet chip: opened only by the technician, a few seconds,
/// on this iPhone, listening only for "confirm". The button above always works.
private struct VoiceConfirmChip: View {
    @Environment(DictationController.self) private var dictation
    /// "sends this note", "completes this job".
    let action: String

    var body: some View {
        Group {
            switch dictation.state {
            case .listening(.confirm), .requestingPermission(.confirm):
                HStack(spacing: 10) {
                    CarvisDial(state: .listening, tint: CarvisColor.petrol, size: 28, glyph: true)
                        .frame(width: 28, height: 28)
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Say “confirm”").font(CarvisType.headline)
                        Text("Saying it \(action)").font(CarvisType.caption).foregroundStyle(CarvisColor.muted)
                    }
                    Spacer(minLength: 4)
                    Button("Stop", action: dictation.stop).buttonStyle(.carvisQuiet)
                }
                .padding(.horizontal, 14)
                .frame(minHeight: 54)
                .background(CarvisColor.surface, in: Capsule())
                .accessibilityElement(children: .contain)
                .accessibilityAddTraits(.updatesFrequently)
            case .idle:
                Button { dictation.openConfirmWindow() } label: { Label("Confirm by voice", systemImage: "mic") }
                    .buttonStyle(.carvisQuiet)
                    .accessibilityHint("Listens for a few seconds, on this iPhone only, for the word confirm.")
            default:
                EmptyView()
            }
        }
        .animation(.carvisStatus, value: dictation.state)
    }
}

// MARK: Small pieces

/// A flow screen's title with the job it belongs to above it.
/// The RO in figures beside the job's status; stacked when both no longer fit (accessibility sizes).
struct JobTagLine<Chip: View>: View {
    let ro: String?
    @ViewBuilder var chip: () -> Chip

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 8) { roText; chip() }
            VStack(alignment: .leading, spacing: 6) { roText; chip() }
        }
    }

    @ViewBuilder
    private var roText: some View {
        if let ro {
            Text(ro)
                .font(CarvisType.numeral(13, relativeTo: .footnote))
                .foregroundStyle(CarvisColor.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

struct FlowHeading: View {
    let title: String
    var context: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            if let context {
                Text(context)
                    .font(CarvisType.label)
                    .foregroundStyle(CarvisColor.muted)
                    .lineLimit(2)
            }
            Text(title)
                .font(CarvisType.display)
                .foregroundStyle(CarvisColor.text)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityAddTraits(.isHeader)
                .preference(key: CarvisHeaderTitleKey.self, value: title)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct FieldLabel: View {
    let text: String
    var body: some View {
        Text(text).font(CarvisType.label).foregroundStyle(CarvisColor.muted).accessibilityAddTraits(.isHeader)
    }
}

/// "10:04 AM" today, else "Dec 19, 10:04 AM", in the device's time zone; the server's text when it can't be read.
enum JobTime {
    static func text(_ stamp: String) -> String? {
        guard let date = V1.date(stamp) else { return stamp }
        if Calendar.current.isDateInToday(date) { return date.formatted(date: .omitted, time: .shortened) }
        return date.formatted(.dateTime.month(.abbreviated).day().hour().minute())
    }
}
