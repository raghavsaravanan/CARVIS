import SwiftUI

/// The Workspace home for technicians, personal users and a manager's "My work": centred on voice.
///
/// - **The dial is the hero**, with one way to talk: tap it, or say "Hey CARVIS" while Bay Mode is on. Bay Mode is a
///   state of the dial (standby breathes, activating blooms, paused lies still), not a card of its own.
/// - **One quiet line of context** under it: the confirmed vehicle and the current job. Tap it to change; choosing a
///   job on another vehicle goes through that vehicle's confirmation (the contract's), so the job sets the vehicle.
/// - **The next step**, then the day's work as open rows: icon, title, vehicle, status.
///
/// Reads only what the Garage and Jobs stores already load; no other request is made.
struct WorkHome: View {
    let store: SessionStore
    var garage: GarageStore?
    var jobs: JobStore?
    var history: HistoryStore?
    var openGarage: () -> Void = {}
    var openHistory: () -> Void = {}
    var openProfile: () -> Void = {}
    /// A manager's way back to Manage shop; nil for everyone else.
    var switchView: (() -> Void)?
    /// The stack's zoom namespace: a job row grows into its job.
    var zoom: Namespace.ID?
    @Environment(BayModeController.self) private var bay
    @Environment(CarvisConversationCoordinator.self) private var assistant
    @Environment(\.carvisTalk) private var talk
    @Environment(\.carvisDialFlight) private var flight
    @Environment(\.dynamicTypeSize) private var typeSize
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var showPicker = false
    @State private var showBaySetup = false
    @State private var picked: String?

    var body: some View {
        CarvisScreen(simulated: store.selectedWorkspace?.simulated == true) {
            topBar
                .carvisArrival(0)
            hero
                .padding(.top, typeSize.isAccessibilitySize ? 0 : 6)
            if let jobs, jobs.isShop {
                work(jobs)
            } else if store.selectedWorkspace?.kind == .personal {
                personal
            }
        }
        .toolbar(.hidden, for: .navigationBar)
        .navigationDestination(isPresented: $showPicker) {
            if let garage, let jobs {
                WorkContextPicker(store: store, garage: garage, jobs: jobs, current: currentJob?.id,
                                  openGarage: { showPicker = false; openGarage() }) { job in
                    setPicked(job.id)
                    showPicker = false
                }
            }
        }
        .navigationDestination(isPresented: $showBaySetup) {
            BayModeSetupSheet(simulated: store.selectedWorkspace?.simulated == true).environment(bay)
        }
        .onAppear { picked = UserDefaults.standard.string(forKey: pickKey) }
        .task {
            // The personal Home lists recent answers; History reads them once if it has not yet.
            if store.selectedWorkspace?.kind == .personal, let history, !history.list.loaded, !history.list.loading {
                await history.reload()
            }
        }
        .animation(.carvisStatus, value: bay.state)
        .modifier(RestoredMoment(restoredAt: store.restoredAt))
        #if DEBUG
        .onAppear { if LabScreens.wants("baysetup-home") { showBaySetup = true } }
        .task { await LabTour.tapDial(talk: { labDialTap() }) }
        #endif
    }

    // MARK: Top bar

    private var topBar: some View {
        HStack(spacing: 8) {
            WorkspaceSwitcher(store: store)
            Spacer(minLength: 8)
            if bay.state == .off && !assistant.isPhoneCallVisible {
                // Bay Mode is a mode, not the main action: a quiet button beside the avatar. Once on, the Dial shows it.
                TopBarIconButton(icon: CarvisIcon.bayMode, label: "Bay Mode") { showBaySetup = true }
                    .accessibilityHint("Hands-free for this shift: say Hey CARVIS to start a call.")
                    .accessibilityIdentifier("bayModeOpenSetup")
                    .transition(.scale(scale: 0.8).combined(with: .opacity))
            }
            Button(action: openProfile) { CarvisAvatar(name: personName, size: 40) }
                .buttonStyle(.carvisObject)
                .frame(minWidth: 44, minHeight: 44)
                .accessibilityLabel("Profile")
        }
    }

    private var personName: String? {
        store.me.map { PersonName.display(name: $0.displayName, email: $0.email) }
    }

    // MARK: The dial

    private var dialState: DialState {
        if assistant.isPhoneCallVisible { return assistant.callDialState }
        if bay.isOn { return bay.machine.dialState ?? .standby }
        return reach.dialState ?? .ready
    }

    /// Offline or a fault, from what this screen's own reads reported (no request of its own).
    private var reach: HomeReach {
        HomeReach.from(problems: [jobs?.problem?.message, garage?.loaded == false ? garage?.notice : nil])
    }

    private func retry() {
        Task {
            async let reloadJobs: Void = jobs?.reload() ?? ()
            async let reloadGarage: Void = garage?.reload() ?? ()
            _ = await (reloadJobs, reloadGarage)
        }
    }

    private var dialSize: CGFloat { typeSize.isAccessibilitySize ? DialSize.compact : DialSize.hero }

    private var hero: some View {
        VStack(spacing: 0) {
            TalkDial(state: dialState, size: dialSize, canTalk: canTalk, bayOwnsMic: bay.isOn)
            VStack(spacing: 4) {
                Text(title)
                    .font(CarvisFont.heading(30, relativeTo: .title))
                    .multilineTextAlignment(.center)
                    .id(title)
                    .transition(.carvisHandoff(.carvisText(reduceMotion: reduceMotion)))
                if let detail {
                    Text(detail)
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.muted)
                        .multilineTextAlignment(.center)
                        .id(detail)
                        .transition(.carvisText(reduceMotion: reduceMotion))
                }
            }
            .frame(maxWidth: .infinity)
            .padding(.top, 10)
            .accessibilityElement(children: .combine)
            .animation(.carvisStatus, value: title)
            if reach != .reachable && !assistant.isPhoneCallVisible && !bay.isOn {
                // The one action, right under the title, above the fold.
                HomeChip(title: "Try again", icon: CarvisIcon.retry, tone: .on, action: retry)
                    .padding(.top, 14)
                    .accessibilityIdentifier("carvisHomeRetry")
            } else {
                bayChips
                    .padding(.top, 14)
            }
            if let current = currentJob, jobs?.isShop == true {
                nowCard(current)
                    .padding(.top, 22)
            } else {
                contextLine
                    .padding(.top, 18)
            }
        }
        .frame(maxWidth: .infinity)
        .carvisArrival(1)
    }

    private var canTalk: Bool {
        if assistant.isPhoneCallVisible { return true }
        if reach != .reachable && !bay.isOn { return false }
        if bay.isOn { return bay.state == .standby || bay.state == .inCall }
        return true
    }

    #if DEBUG
    /// The lab's scripted tap: the same path as a finger on the Dial (flight, then the call).
    private func labDialTap() {
        guard canTalk else { return }
        MomentCues.play(.activation)
        if let flight, !reduceMotion, !bay.isOn { flight.launch { talk() } } else { talk() }
    }
    #endif

    private var title: String {
        if assistant.isPhoneCallVisible { return "In a call" }
        switch bay.state {
        case .off: return reach.title ?? "Tap to talk"
        case .standby: return "Say \u{201C}Hey CARVIS\u{201D}"
        case .activating: return "Activating"
        case .inCall: return "In a call"
        case .waiting, .paused: return "Bay Mode paused"
        }
    }

    private var detail: String? {
        if assistant.isPhoneCallVisible || bay.state == .inCall { return "Tap to return" }
        switch bay.state {
        case .standby: return "or tap the dial"
        case .waiting, .paused: return bay.machine.dialState?.detail
        case .off, .activating, .inCall: return nil
        }
    }

    /// Bay Mode as a state of the dial: one small control for what you would do next.
    @ViewBuilder
    private var bayChips: some View {
        HStack(spacing: 8) {
            switch bay.state {
            case .off:
                EmptyView()
            case .standby:
                // The Dial shows it is listening (halo and sonar); one control is enough (H5).
                HomeChip(title: "Pause", icon: "pause.fill", action: bay.pause)
                    .accessibilityIdentifier("bayModePause")
            case .activating:
                HomeChip(title: "Cancel", icon: "xmark", action: bay.cancel)
            case .paused:
                HomeChip(title: "Resume", icon: "play.fill", tone: .on, action: bay.resume)
                    .accessibilityIdentifier("bayModeResume")
                HomeChip(title: "End shift", icon: "moon.fill", action: bay.disable)
                    .accessibilityIdentifier("bayModeEndShift")
            case .waiting:
                HomeChip(title: "End shift", icon: "moon.fill", action: bay.disable)
            case .inCall:
                EmptyView()
            }
        }
        .animation(.carvisStatus, value: bay.state)
    }

    // MARK: Context

    private var vehicle: V1.Vehicle? { garage?.activeVehicle }

    private var openJobs: [V1.Job] {
        guard let jobs else { return [] }
        if switchView != nil { return MyWork.jobs(jobs.jobs, me: jobs.userID).filter { $0.status == .inProgress || $0.status == .scheduled } }
        return jobs.openJobs
    }

    private var currentJob: V1.Job? {
        WorkContext.current(openJobs, me: jobs?.userID, activeVehicleID: vehicle?.id, picked: picked)
    }

    private var pickKey: String { "carvis.currentJob.\(store.me?.id ?? "-").\(store.selectedWorkspaceID ?? "-")" }

    private func setPicked(_ id: String?) {
        picked = id
        UserDefaults.standard.set(id, forKey: pickKey)
    }

    /// "2021 SimMotors Sim One · SIM-RO-1005", one line; tap to change the job or the vehicle.
    private var contextLine: some View {
        Button {
            if jobs?.isShop == true { showPicker = true } else { openGarage() }
        } label: {
            HStack(spacing: 8) {
                Image(systemName: vehicle == nil ? "car.side" : "car.side.fill")
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(vehicle == nil ? CarvisColor.petrol : CarvisColor.muted)
                Group {
                    if let vehicle, typeSize.isAccessibilitySize {
                        // Large text: the short name, the RO under it, never a four-line capsule (H6).
                        VStack(spacing: 1) {
                            Text(vehicle.shortTitle).foregroundStyle(CarvisColor.text).lineLimit(1)
                            if let reference = currentJob.flatMap(WorkContext.reference) {
                                Text(reference).foregroundStyle(CarvisColor.muted).lineLimit(1)
                            }
                        }
                        .padding(.vertical, 6)
                    } else if let vehicle {
                        let reference = currentJob.flatMap(WorkContext.reference)
                        // One line when it fits; otherwise the vehicle over its repair order, never a mid-word wrap.
                        ViewThatFits(in: .horizontal) {
                            (Text(vehicle.title).foregroundStyle(CarvisColor.text)
                             + Text(reference.map { "  ·  \($0)" } ?? "").foregroundStyle(CarvisColor.muted))
                                .lineLimit(1)
                            VStack(spacing: 1) {
                                Text(vehicle.title).foregroundStyle(CarvisColor.text)
                                    .lineLimit(3)
                                    .fixedSize(horizontal: false, vertical: true)
                                if let reference {
                                    Text(reference).foregroundStyle(CarvisColor.muted)
                                        .font(CarvisFont.ui(13, weight: .semibold, relativeTo: .footnote))
                                }
                            }
                            .padding(.vertical, 6)
                        }
                    } else if garage?.loaded == false {
                        Text(garage?.loading == true ? "Loading your vehicle" : "Vehicle not loaded")
                            .foregroundStyle(CarvisColor.muted)
                    } else {
                        Text("Choose a vehicle").foregroundStyle(CarvisColor.petrol)
                    }
                }
                .font(CarvisFont.ui(15, weight: .semibold, relativeTo: .subheadline))
                .lineLimit(2)
                .multilineTextAlignment(.center)
                Image(systemName: "chevron.up.chevron.down")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(CarvisColor.muted.opacity(0.8))
            }
            .padding(.horizontal, 16)
            .frame(minHeight: 44)
            .background(CarvisColor.surface, in: Capsule())
            .contentShape(Capsule())
        }
        .buttonStyle(.carvisObject)
        .carvisStatusChange(vehicle?.id)
        .accessibilityLabel(contextAccessibility)
        .accessibilityHint("Change the job or the vehicle")
        .accessibilityIdentifier("carvisWorkContext")
    }

    /// What you're on, as one object: the vehicle (tap to change), the job, and the one thing to do next. Replaces
    /// the context line and the "Resume" card, which used to say the same job twice.
    private func nowCard(_ job: V1.Job) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            Button { showPicker = true } label: {
                HStack(spacing: 8) {
                    Image(systemName: "car.side.fill")
                        .font(.system(size: 14, weight: .semibold))
                    Text((typeSize.isAccessibilitySize ? vehicle?.shortTitle : vehicle?.title) ?? "Vehicle")
                        .font(CarvisFont.ui(14, weight: .semibold, relativeTo: .subheadline))
                        .lineLimit(2)
                    if vehicle != nil {
                        Image(systemName: "checkmark.seal.fill")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(CarvisColor.green)
                            .accessibilityHidden(true)
                    }
                    Spacer(minLength: 6)
                    Image(systemName: "chevron.up.chevron.down")
                        .font(.system(size: 11, weight: .semibold))
                }
                .foregroundStyle(CarvisColor.muted)
                .padding(.horizontal, 16)
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(.carvisRow)
            .accessibilityLabel(vehicle.map { "\($0.title), confirmed" } ?? "Choose a vehicle")
            .accessibilityHint("Change the job or the vehicle")
            .accessibilityIdentifier("carvisWorkContext")
            Rectangle().fill(CarvisColor.line.opacity(0.6)).frame(height: 0.5).padding(.horizontal, 16)
            NavigationLink(value: JobRoute.job(job)) {
                HStack(spacing: 14) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(job.title)
                            .font(CarvisFont.heading(21, relativeTo: .title3))
                            .foregroundStyle(CarvisColor.text)
                            .multilineTextAlignment(.leading)
                            .fixedSize(horizontal: false, vertical: true)
                        HStack(spacing: 8) {
                            if let ro = job.roLabel {
                                Text(ro).font(CarvisType.numeral(13, relativeTo: .footnote)).foregroundStyle(CarvisColor.muted)
                            }
                            CarvisStatusChip(text: job.status.title, icon: job.status == .inProgress ? "wrench.adjustable.fill" : "calendar",
                                             tone: job.status == .inProgress ? .positive : .neutral)
                        }
                    }
                    Spacer(minLength: 6)
                    Image(systemName: job.status == .inProgress ? "play.fill" : "arrow.right")
                        .font(.system(size: 17, weight: .bold))
                        .foregroundStyle(CarvisColor.white)
                        .frame(width: 54, height: 54)
                        .background(CarvisColor.petrol, in: Circle())
                        .accessibilityHidden(true)
                }
                .padding(16)
                .contentShape(Rectangle())
                .zoomSourceIfAny(id: job.id, in: zoom)
            }
            .buttonStyle(.carvisObject)
            .accessibilityElement(children: .combine)
            .accessibilityLabel("\(job.status == .inProgress ? "Resume" : "Start") \(job.heading)")
            .accessibilityHint("Opens the job")
            .accessibilityIdentifier("carvisNextStep")
        }
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous))
        .carvisStatusChange(job.id)
    }

    private var contextAccessibility: String {
        guard let vehicle else { return "Choose a vehicle" }
        if let job = currentJob { return "\(vehicle.title), \(WorkContext.label(job))" }
        return "\(vehicle.title), confirmed"
    }

    // MARK: Work

    @ViewBuilder
    private func work(_ jobs: JobStore) -> some View {
        let next = WorkContext.next(current: currentJob, open: openJobs, me: jobs.userID)
        // The current job already sits in the card under the dial; only a different suggestion gets its own row.
        if let next, currentJob == nil {
            NavigationLink(value: JobRoute.job(next.job)) {
                NextStepRow(next: next, vehicle: vehicleTitle(next.job))
                    .zoomSourceIfAny(id: next.job.id, in: zoom)
            }
            .buttonStyle(.carvisObject)
            .padding(.top, CarvisSpace.s)
            .carvisArrival(2)
        }
        let rest = openJobs.filter { $0.id != next?.job.id }
        CarvisSectionHeader(title: switchView == nil ? "Your work today" : "Your assigned jobs")
            .carvisArrival(3)
        // A failed read is said once, under the Dial, with Try again above the fold (`HomeReach`).
        if !jobs.loaded && jobs.loading && jobs.problem == nil {
            CarvisSkeleton(rows: 3, label: "Loading your jobs")
        }
        VStack(spacing: 0) {
            ForEach(Array(rest.prefix(6).enumerated()), id: \.element.id) { index, job in
                NavigationLink(value: JobRoute.job(job)) {
                    HomeJobRow(job: job, vehicle: vehicleTitle(job), current: job.id == currentJob?.id)
                        .zoomSourceIfAny(id: job.id, in: zoom)
                }
                .buttonStyle(.carvisRow)
                .carvisArrival(4 + index)
            }
            if jobs.loaded && openJobs.isEmpty && jobs.problem == nil {
                CarvisRow(icon: "checkmark.circle", title: "Nothing open", detail: switchView == nil ? "Start a job for the vehicle in your bay." : "Assign yourself a job from Manage shop.",
                          divider: true)
            }
            if jobs.viewer.createUnavailable == nil && switchView == nil {
                NavigationLink(value: JobRoute.new) {
                    CarvisRow(icon: CarvisIcon.add, title: "Start a job", accessory: .chevron, titleColor: CarvisColor.petrol)
                }
                .buttonStyle(.carvisRow)
            }
            if jobs.loaded && !jobs.jobs.isEmpty {
                NavigationLink(value: JobRoute.all) {
                    CarvisRow(icon: "list.bullet", title: "All jobs", accessory: .value("\(jobs.jobs.count)"), divider: switchView != nil)
                }
                .buttonStyle(.carvisRow)
            }
            if let switchView {
                Button(action: switchView) {
                    CarvisRow(icon: CarvisIcon.switchView, title: RoleSwitchCopy.title, accessory: .chevron, divider: false)
                }
                .buttonStyle(.carvisRow)
            }
        }
        .animation(.carvisList, value: openJobs.map(\.id))
    }

    private func vehicleTitle(_ job: V1.Job) -> String? {
        garage?.vehicles.first { $0.id == job.vehicleID }?.title
    }

    /// A personal workspace: no jobs; the car is the context, and History holds the answers.
    @ViewBuilder
    private var personal: some View {
        if vehicle == nil, garage?.loaded == true {
            Button(action: openGarage) {
                CarvisRow(icon: CarvisIcon.add, title: "Add your car", detail: "By VIN, or year, make and model",
                          accessory: .chevron, divider: false, titleColor: CarvisColor.petrol)
            }
            .buttonStyle(.carvisRow)
            .padding(.top, CarvisSpace.m)
            .carvisArrival(2)
        }
        // The last questions asked about the car: the personal Home is never half empty (H4).
        if let history, vehicle != nil {
            let recent = Array(history.list.items.filter { $0.preview != nil }.prefix(3))
            if !recent.isEmpty {
                CarvisSectionHeader(title: "Recent")
                    .carvisArrival(3)
                VStack(spacing: 0) {
                    ForEach(Array(recent.enumerated()), id: \.element.id) { index, item in
                        Button(action: openHistory) {
                            CarvisRow(icon: "text.bubble", title: item.preview ?? "",
                                      detail: item.vehicle.title, accessory: .chevron,
                                      divider: index < recent.count - 1)
                        }
                        .buttonStyle(.carvisRow)
                        .carvisArrival(4 + index)
                    }
                }
            }
        }
    }
}

// MARK: Pieces

/// Suggested next step: "Resume SIM-RO-1005", the job's title and vehicle. The one card on the home: it moves you on.
private struct NextStepRow: View {
    let next: WorkContext.Next
    let vehicle: String?

    var body: some View {
        HStack(spacing: 14) {
            Image(systemName: next.verb == .resume ? "play.fill" : "arrow.right")
                .font(.system(size: 15, weight: .bold))
                .foregroundStyle(CarvisColor.white)
                .frame(width: 44, height: 44)
                .background(CarvisColor.petrol, in: Circle())
            VStack(alignment: .leading, spacing: 2) {
                Text(verb + (WorkContext.reference(next.job).map { " \($0)" } ?? ""))
                    .font(CarvisFont.ui(13, weight: .semibold, relativeTo: .footnote))
                    .foregroundStyle(CarvisColor.muted)
                Text(next.job.title)
                    .font(CarvisFont.heading(19, relativeTo: .title3))
                    .foregroundStyle(CarvisColor.text)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                if let vehicle {
                    Text(vehicle)
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.muted)
                }
            }
            Spacer(minLength: 6)
            Image(systemName: CarvisIcon.chevron)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(CarvisColor.muted.opacity(0.7))
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous))
        .accessibilityElement(children: .combine)
        .accessibilityHint("Opens the job")
        .accessibilityIdentifier("carvisNextStep")
    }

    private var verb: String { next.verb == .resume ? "Resume" : "Start" }
}

extension View {
    /// `carvisZoomSource` when the stack has a zoom namespace.
    @ViewBuilder
    func zoomSourceIfAny(id: String, in namespace: Namespace.ID?) -> some View {
        if let namespace { carvisZoomSource(id: id, in: namespace) } else { self }
    }
}

/// One open job: a status glyph, the title, the vehicle, and a status chip.
struct HomeJobRow: View {
    let job: V1.Job
    let vehicle: String?
    var current = false
    var divider = true

    var body: some View {
        HStack(spacing: CarvisSpace.m) {
            Image(systemName: job.status == .inProgress ? "wrench.adjustable.fill" : "calendar")
                .font(.system(size: 18, weight: .regular))
                .foregroundStyle(job.status == .inProgress ? CarvisColor.petrol : CarvisColor.muted)
                .frame(width: 26)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 3) {
                Text(job.title)
                    .font(CarvisType.headline)
                    .foregroundStyle(CarvisColor.text)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                Text([WorkContext.reference(job), vehicle].compactMap { $0 }.joined(separator: " · "))
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
                    .lineLimit(1)
            }
            Spacer(minLength: CarvisSpace.xs)
            CarvisStatusChip(text: current ? "Current" : job.status.title,
                             icon: current ? "scope" : nil,
                             tone: job.status == .inProgress ? .positive : .neutral)
        }
        .padding(.vertical, 13)
        .frame(minHeight: 60)
        .contentShape(Rectangle())
        .overlay(alignment: .bottom) {
            if divider {
                Rectangle().fill(CarvisColor.line.opacity(0.7)).frame(height: 0.5).padding(.leading, 42)
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityHint("Opens the job")
    }
}

/// A small capsule control under the dial (Bay Mode, Pause, Resume, End shift). 44 points tall.
private struct HomeChip: View {
    enum Tone { case plain, on }
    let title: String
    let icon: String
    var tone: Tone = .plain
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Label(title, systemImage: icon)
                .font(CarvisFont.ui(14, weight: .semibold, relativeTo: .subheadline))
                .labelStyle(.titleAndIcon)
                .foregroundStyle(tone == .on ? CarvisColor.white : CarvisColor.text)
                .padding(.horizontal, 16)
                .frame(minHeight: 44)
                .background(tone == .on ? CarvisColor.petrol : CarvisColor.surface2, in: Capsule())
                .contentShape(Capsule())
        }
        .buttonStyle(.carvisObject)
        .transition(.scale(scale: 0.85).combined(with: .opacity))
    }
}

// MARK: Context picker

/// Change what you are working on: your open jobs (each with its vehicle) and the vehicle alone. A job on another
/// vehicle opens that vehicle's confirmation first; once confirmed, the job is current.
struct WorkContextPicker: View {
    let store: SessionStore
    let garage: GarageStore
    let jobs: JobStore
    let current: String?
    let openGarage: () -> Void
    let choose: (V1.Job) -> Void
    @State private var confirming: V1.Job?

    var body: some View {
        CarvisScreen(simulated: store.selectedWorkspace?.simulated == true) {
            CarvisScreenHeader(title: "What are you on?")
            VStack(spacing: 0) {
                ForEach(Array(mine.enumerated()), id: \.element.id) { index, job in
                    Button {
                        if WorkContext.needsConfirmation(job, activeVehicleID: garage.activeVehicle?.id),
                           garage.vehicles.contains(where: { $0.id == job.vehicleID }) {
                            confirming = job
                        } else {
                            choose(job)
                        }
                    } label: {
                        HomeJobRow(job: job, vehicle: garage.vehicles.first { $0.id == job.vehicleID }?.title,
                                   current: job.id == current)
                    }
                    .buttonStyle(.carvisRow)
                    .carvisArrival(index)
                }
                Button(action: openGarage) {
                    CarvisRow(icon: "car.side", title: "Change vehicle only", detail: garage.activeVehicle?.title,
                              accessory: .chevron, divider: false)
                }
                .buttonStyle(.carvisRow)
                .carvisArrival(mine.count)
            }
        }
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
        .navigationDestination(item: $confirming) { job in
            if let vehicle = garage.vehicles.first(where: { $0.id == job.vehicleID }) {
                ConfirmVehicleView(store: garage, vehicle: vehicle, simulated: store.selectedWorkspace?.simulated == true,
                                   path: .constant([]), context: WorkContext.label(job)) {
                    choose(job)
                }
            }
        }
    }

    private var mine: [V1.Job] {
        jobs.openJobs.filter { $0.assigneeUserID == jobs.userID }
    }
}
