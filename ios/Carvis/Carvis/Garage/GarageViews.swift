import SwiftUI

/// Figma P04 · Garage: the workspace's vehicles, the active one first.
struct GarageView: View {
    let store: GarageStore
    let simulated: Bool
    @State private var search = ""
    @State private var path: [GarageRoute] = []

    var body: some View {
        NavigationStack(path: $path) {
            CarvisScreen(simulated: simulated) {
                CarvisScreenHeader(title: "Garage")
                    .padding(.top, 12)
                Button {
                    path.append(.add)
                } label: {
                    Label("Add vehicle", systemImage: "plus")
                }
                .buttonStyle(.carvisPrimary)
                if let notice = store.notice {
                    GarageNotice(text: notice) { store.clearNotice() }
                }
                if store.vehicles.count > 3 {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("Search vehicles").font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
                        GarageTextField(title: "Enter make, model or year", text: $search)
                    }
                }
                content
                Toggle("Show archived", isOn: Binding(get: { store.showArchived }, set: { value in
                    store.showArchived = value
                    Task { await store.reload() }
                }))
                .font(CarvisFont.detail)
                .tint(CarvisColor.green)
            }
            .refreshable { await store.reload() }
            .toolbar(.hidden, for: .navigationBar)
            .navigationDestination(for: GarageRoute.self) { route in
                switch route {
                case .add: AddVehicleView(store: store, simulated: simulated, path: $path)
                case .edit(let draftBox): VehicleEditorView(store: store, simulated: simulated, start: draftBox, path: $path)
                case .confirm(let vehicle): ConfirmVehicleView(store: store, vehicle: vehicle, simulated: simulated, path: $path)
                case .details(let vehicle): VehicleDetailsView(store: store, vehicle: vehicle, simulated: simulated, path: $path)
                }
            }
        }
        .task { if !store.loaded { await store.reload() } }
    }

    @ViewBuilder
    private var content: some View {
        if !store.loaded && store.loading {
            ProgressView().frame(maxWidth: .infinity)
        } else if store.loaded && store.vehicles.isEmpty {
            CarvisCard(title: "No vehicles yet", detail: "Add the vehicle in your bay by VIN, or enter it manually.")
        } else {
            ForEach(sorted) { vehicle in
                VehicleCard(vehicle: vehicle, active: store.isActive(vehicle)) {
                    if vehicle.isArchived || store.isActive(vehicle) {
                        path.append(.details(vehicle))
                    } else {
                        path.append(.confirm(vehicle))
                    }
                }
            }
        }
    }

    private var sorted: [V1.Vehicle] {
        let query = search.trimmingCharacters(in: .whitespaces).lowercased()
        let matching = query.isEmpty ? store.vehicles : store.vehicles.filter {
            "\($0.title) \($0.vin ?? "")".lowercased().contains(query)
        }
        return matching.sorted { a, b in
            let rank = { (v: V1.Vehicle) in store.isActive(v) ? 0 : (v.isArchived ? 2 : 1) }
            return rank(a) < rank(b)
        }
    }
}

enum GarageRoute: Hashable {
    case add
    case edit(EditStart)
    case confirm(V1.Vehicle)
    case details(V1.Vehicle)
}

/// Where the editor starts: a decode proposal (new), blank (new) or a saved vehicle (edit).
struct EditStart: Hashable {
    let draft: DraftBox
    let editing: V1.Vehicle?
    let warnings: [String]
}

/// `VehicleDraft` is not Hashable by design (it is an editing form); routes need identity only.
struct DraftBox: Hashable {
    let id = UUID()
    let draft: VehicleDraft
    static func == (a: DraftBox, b: DraftBox) -> Bool { a.id == b.id }
    func hash(into hasher: inout Hasher) { hasher.combine(id) }
}

private struct VehicleCard: View {
    let vehicle: V1.Vehicle
    let active: Bool
    let open: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if active {
                Text("Active vehicle").font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
            }
            Text(vehicle.title).font(CarvisFont.ui(18, weight: .semibold, relativeTo: .title3))
            if let summary = vehicle.summary {
                Text(summary).font(CarvisFont.body).foregroundStyle(CarvisColor.muted)
            }
            Text(status.text).font(CarvisFont.detail).foregroundStyle(status.tone.color)
            Button(buttonTitle, action: open)
                .buttonStyle(.carvisSecondary)
                .padding(.top, 6)
                .accessibilityLabel("\(buttonTitle), \(vehicle.title)")
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous))
    }

    private var status: (text: String, tone: CarvisStatusTone) {
        if vehicle.isArchived { return ("Archived", .neutral) }
        if active { return ("Confirmed", .positive) }
        return ("Not confirmed for this job", .warning)
    }

    private var buttonTitle: String {
        if vehicle.isArchived { return "Vehicle details" }
        return active ? "Vehicle details" : "Select vehicle"
    }
}

// MARK: P05 · Add vehicle

struct AddVehicleView: View {
    let store: GarageStore
    let simulated: Bool
    @Binding var path: [GarageRoute]
    @State private var vin = ""
    @State private var decoding = false

    var body: some View {
        CarvisScreen(simulated: simulated) {
            CarvisScreenHeader(title: "Add vehicle", subtitle: "Enter the VIN to identify the vehicle.")
            VStack(alignment: .leading, spacing: 6) {
                Text("VIN (17 characters)").font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
                GarageTextField(title: "Enter VIN", text: $vin)
                    .font(CarvisFont.value(17, relativeTo: .body))
                    .textInputAutocapitalization(.characters)
                    .autocorrectionDisabled()
            }
            if let notice = store.notice {
                GarageNotice(text: notice) { store.clearNotice() }
            }
            Button(decoding ? "Decoding…" : "Decode VIN") { Task { await decode() } }
                .buttonStyle(.carvisPrimary)
                .disabled(!VehicleDraft.isPlausibleVIN(vin) || decoding)
            Text("or").font(CarvisFont.detail).foregroundStyle(CarvisColor.muted).frame(maxWidth: .infinity)
            Button("Enter vehicle manually") {
                var draft = VehicleDraft()
                if VehicleDraft.isPlausibleVIN(vin) { draft.vin = VehicleDraft.normalizedVIN(vin) }
                path.append(.edit(EditStart(draft: DraftBox(draft: draft), editing: nil, warnings: [])))
            }
            .buttonStyle(.carvisSecondary)
            CarvisCard(title: "You’ll confirm the result",
                       detail: "VIN decode identifies the vehicle. It does not guarantee repair-data coverage.")
        }
        .navigationTitle("")
        .onDisappear { store.clearNotice() }
    }

    private func decode() async {
        decoding = true
        defer { decoding = false }
        store.clearNotice()
        guard let result = await store.decode(vin: vin) else { return }
        path.append(.edit(EditStart(draft: DraftBox(draft: VehicleDraft(decode: result)), editing: nil,
                                    warnings: result.warnings.map(\.message))))
    }
}

// MARK: Editor (decode review, manual entry, edit)

struct VehicleEditorView: View {
    let store: GarageStore
    let simulated: Bool
    let start: EditStart
    @Binding var path: [GarageRoute]
    @State private var draft = VehicleDraft()
    /// Set when editing a saved vehicle: the form and the version it was built from.
    @State private var edit: VehicleEdit?
    @State private var saving = false
    @State private var began = false
    /// One key per draft: a retry of the same draft replays, a changed draft is a new request.
    @State private var attemptKey = UUID().uuidString

    var body: some View {
        CarvisScreen(simulated: simulated) {
            CarvisScreenHeader(title: start.editing == nil ? "Vehicle details" : "Edit vehicle",
                               subtitle: start.draft.draft.decodedVIN != nil && start.editing == nil
                                   ? "Decoded from the VIN. Check every value against the vehicle; correct anything wrong."
                                   : "Enter what you can see on the vehicle. Leave unknown values empty.")
            ForEach(start.warnings, id: \.self) { warning in
                Text(warning).font(CarvisFont.detail).foregroundStyle(CarvisColor.warning)
            }
            field("VIN (optional)", text: $draft.vin, mono: true)
            field("Year", text: $draft.year, keyboard: .numberPad)
            field("Make", text: $draft.make)
            field("Model", text: $draft.model)
            ForEach(VehicleAttribute.allCases) { attribute in
                attributeField(attribute)
            }
            if let notice = store.notice {
                GarageNotice(text: notice) { store.clearNotice() }
                if case .existing(let id?, _, _) = store.lastOutcome {
                    Button("Open that vehicle") { Task { await openExisting(id) } }
                        .buttonStyle(.carvisSecondary)
                }
            } else if let problem = draft.problem {
                Text(problem).font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
            }
            Button(saving ? "Saving…" : "Save and review") { Task { await save() } }
                .buttonStyle(.carvisPrimary)
                .disabled(draft.problem != nil || saving)
        }
        .onAppear {
            guard !began else { return }
            began = true
            if let editing = start.editing {
                edit = VehicleEdit(vehicle: editing)
                draft = edit!.draft
            } else {
                draft = start.draft.draft
            }
        }
        .onChange(of: draft) { _, _ in attemptKey = UUID().uuidString }
    }

    private func field(_ title: String, text: Binding<String>, keyboard: UIKeyboardType = .default, mono: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
            GarageTextField(title: title, text: text)
                .keyboardType(keyboard)
                .font(mono ? CarvisFont.value(17, relativeTo: .body) : CarvisFont.body)
                .textInputAutocapitalization(mono ? .characters : .words)
                .autocorrectionDisabled()
        }
    }

    private func attributeField(_ attribute: VehicleAttribute) -> some View {
        let notApplicable = Binding(get: { draft.notApplicable.contains(attribute) }, set: { on in
            if on { draft.notApplicable.insert(attribute); draft.values[attribute] = nil } else { draft.notApplicable.remove(attribute) }
        })
        return VStack(alignment: .leading, spacing: 6) {
            Text(attribute.title).font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
            if !notApplicable.wrappedValue {
                GarageTextField(title: "Unknown", text: Binding(get: { draft.values[attribute] ?? "" },
                                                                set: { draft.values[attribute] = $0 }))
                    .autocorrectionDisabled()
            }
            Toggle("Does not apply to this vehicle", isOn: notApplicable)
                .font(CarvisFont.caption)
                .tint(CarvisColor.green)
        }
    }

    private func save() async {
        saving = true
        defer { saving = false }
        store.clearNotice()
        let saved: V1.Vehicle?
        if var current = edit {
            current.draft = draft
            saved = await store.update(current)
            if saved == nil, case .reload = store.lastOutcome {
                // Changed elsewhere: show what it is now; the technician reviews before saving again.
                current.rebase(on: store.latest(current.base))
                edit = current
                draft = current.draft
            }
        } else {
            saved = await store.create(draft, attemptKey: attemptKey)
        }
        guard let saved else { return }
        path.removeAll()
        path.append(.confirm(saved))
    }

    private func openExisting(_ id: String) async {
        guard let vehicle = await store.vehicle(id: id) else { return }
        store.clearNotice()
        path.removeAll()
        path.append(vehicle.isArchived ? .details(vehicle) : .confirm(vehicle))
    }
}

// MARK: P06 · Confirm vehicle

struct ConfirmVehicleView: View {
    let store: GarageStore
    let vehicle: V1.Vehicle
    let simulated: Bool
    @Binding var path: [GarageRoute]
    @State private var confirming = false
    @State private var attempt: (version: Int, key: String)?

    /// The version on screen is the version confirmed; a reload after a conflict replaces it visibly.
    private var shown: V1.Vehicle { store.latest(vehicle) }

    var body: some View {
        CarvisScreen(simulated: simulated) {
            CarvisScreenHeader(title: "Confirm vehicle", subtitle: "Check this matches the vehicle in your bay.")
            VehicleFacts(vehicle: shown)
            if let notice = store.notice {
                GarageNotice(text: notice) { store.clearNotice() }
            }
            Button(confirming ? "Confirming…" : "Use this vehicle") { Task { await confirm() } }
                .buttonStyle(.carvisPrimary)
                .disabled(confirming || shown.isArchived)
            Button("Edit details") {
                path.append(.edit(EditStart(draft: DraftBox(draft: VehicleDraft(vehicle: shown)), editing: shown, warnings: [])))
            }
            .buttonStyle(.carvisSecondary)
            .disabled(shown.isArchived)
        }
    }

    private func confirm() async {
        confirming = true
        defer { confirming = false }
        store.clearNotice()
        let vehicle = shown
        if attempt?.version != vehicle.version { attempt = (vehicle.version, UUID().uuidString) }
        if await store.confirm(vehicle, attemptKey: attempt!.key) { path.removeAll() }
    }
}

struct VehicleDetailsView: View {
    let store: GarageStore
    let vehicle: V1.Vehicle
    let simulated: Bool
    @Binding var path: [GarageRoute]
    @State private var confirmArchive = false

    private var shown: V1.Vehicle { store.latest(vehicle) }

    var body: some View {
        CarvisScreen(simulated: simulated) {
            CarvisScreenHeader(title: shown.title, subtitle: shown.isArchived ? "Archived" :
                                (store.isActive(shown) ? "Active vehicle · Confirmed" : "Not confirmed for this job"))
            VehicleFacts(vehicle: shown)
            if let notice = store.notice {
                GarageNotice(text: notice) { store.clearNotice() }
            }
            if shown.isArchived {
                Button("Restore vehicle") {
                    Task {
                        if let restored = await store.restore(shown) {
                            path.removeAll()
                            path.append(.confirm(restored))
                        }
                    }
                }
                .buttonStyle(.carvisPrimary)
                Text("A restored vehicle must be confirmed again before use.")
                    .font(CarvisFont.detail).foregroundStyle(CarvisColor.muted)
            } else {
                if !store.isActive(shown) {
                    Button("Review and confirm") { path.append(.confirm(shown)) }
                        .buttonStyle(.carvisPrimary)
                }
                Button("Edit details") {
                    path.append(.edit(EditStart(draft: DraftBox(draft: VehicleDraft(vehicle: shown)), editing: shown, warnings: [])))
                }
                .buttonStyle(.carvisSecondary)
                Button("Archive vehicle") { confirmArchive = true }
                    .buttonStyle(.carvisSecondary)
                    .confirmationDialog("Archive \(shown.title)?", isPresented: $confirmArchive, titleVisibility: .visible) {
                        Button("Archive", role: .destructive) {
                            Task {
                                await store.archive(shown)
                                path.removeAll()
                            }
                        }
                    } message: {
                        Text("Its history is kept. You can restore it from Show archived.")
                    }
            }
        }
    }
}

/// The confirmed-facts card: year, make, model, VIN and every attribute's state, unknown said as unknown.
private struct VehicleFacts: View {
    let vehicle: V1.Vehicle

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(vehicle.title)
                .font(CarvisFont.ui(18, weight: .semibold, relativeTo: .title3))
                .padding(.bottom, 10)
            if let vin = vehicle.vin {
                row("VIN", vin, mono: true)
            }
            ForEach(VehicleAttribute.allCases) { attribute in
                if let value = text(for: attribute) {
                    row(attribute.title.replacingOccurrences(of: " (YYYY-MM)", with: ""), value)
                }
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous))
    }

    private func text(for attribute: VehicleAttribute) -> String? {
        guard let a = vehicle.attributes[attribute.rawValue] else { return "Unknown" }
        switch a.state {
        case .known: return a.value
        case .unknown: return "Unknown"
        case .notApplicable: return "Does not apply"
        }
    }

    private func row(_ title: String, _ value: String, mono: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Divider().overlay(CarvisColor.line)
            Text(title).font(CarvisFont.detail).foregroundStyle(CarvisColor.muted).padding(.top, 8)
            Text(value)
                .font(mono ? CarvisFont.value(16, relativeTo: .body) : CarvisFont.ui(17, relativeTo: .body))
                .foregroundStyle(value == "Unknown" ? CarvisColor.muted : CarvisColor.text)
                .padding(.bottom, 8)
        }
        .accessibilityElement(children: .combine)
    }
}

private struct GarageNotice: View {
    let text: String
    let dismiss: () -> Void

    var body: some View {
        HStack(alignment: .top) {
            Text(text).font(CarvisFont.detail).foregroundStyle(CarvisColor.warning)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 8)
            Button(action: dismiss) { Image(systemName: "xmark") }
                .accessibilityLabel("Dismiss")
                .frame(minWidth: 44, minHeight: 44)
        }
        .padding(.horizontal, 14)
        .background(CarvisColor.accentSoft, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
        .accessibilityElement(children: .combine)
    }
}

private struct GarageTextField: View {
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
