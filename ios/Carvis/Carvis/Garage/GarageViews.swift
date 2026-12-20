import SwiftUI

/// Figma P04 · Garage: the workspace's vehicles as rows with a car glyph, the active one first and unmistakable.
/// Adding (VIN or year, make and model), the editor, confirmation (one deliberate hold) and details are pushes in the
/// tab's stack. Every request is the store's, unchanged.
struct GarageView: View {
    let store: GarageStore
    let simulated: Bool
    @State private var search = ""
    @State private var path: [GarageRoute] = []

    var body: some View {
        NavigationStack(path: $path) {
            CarvisScreen(simulated: simulated) {
                HStack(alignment: .center) {
                    CarvisScreenHeader(title: "Garage")
                    Spacer()
                    Button { path.append(.add) } label: {
                        Image(systemName: CarvisIcon.add)
                            .font(.system(size: 18, weight: .semibold))
                            .foregroundStyle(CarvisColor.white)
                            .frame(width: 44, height: 44)
                            .background(CarvisColor.petrol, in: Circle())
                    }
                    .buttonStyle(.carvisObject)
                    .accessibilityLabel("Add vehicle")
                    .accessibilityIdentifier("garageAdd")
                }
                .padding(.top, 12)
                if let notice = store.notice, store.loaded {
                    GarageNotice(text: notice) { store.clearNotice() }
                }
                if store.vehicles.count > 5 {
                    GarageSearchField(text: $search)
                }
                content
            }
            .refreshable { await store.reload() }
            .toolbar(.hidden, for: .navigationBar)
            .navigationDestination(for: GarageRoute.self) { route in
                switch route {
                case .add: AddVehicleView(store: store, simulated: simulated, path: $path)
                case .edit(let start): VehicleEditorView(store: store, simulated: simulated, start: start, path: $path)
                case .confirm(let vehicle): ConfirmVehicleView(store: store, vehicle: vehicle, simulated: simulated, path: $path)
                case .details(let vehicle): VehicleDetailsView(store: store, vehicle: vehicle, simulated: simulated, path: $path)
                }
            }
        }
        .task { if !store.loaded { await store.reload() } }
        #if DEBUG
        .task { await LabScreens.openGarage(store, path: $path) }
        #endif
    }

    @ViewBuilder
    private var content: some View {
        if !store.loaded && store.loading {
            CarvisSkeleton(rows: 3, label: "Loading vehicles")
        } else if !store.loaded, let notice = store.notice {
            CarvisStateView(kind: notice.lowercased().contains("offline") ? .offline : .error, title: "Garage not loaded",
                            message: notice, icon: nil, actionTitle: "Try again") { Task { await store.reload() } }
        } else if store.loaded && store.vehicles.isEmpty {
            CarvisStateView(kind: .empty, title: "No vehicles yet", message: "Add the vehicle in your bay.",
                            icon: CarvisIcon.vehicle, actionTitle: "Add vehicle", actionIcon: CarvisIcon.add) {
                path.append(.add)
            }
        } else {
            if let active = sorted.first(where: { store.isActive($0) }) {
                Button { path.append(.details(active)) } label: { ActiveVehicleCard(vehicle: active) }
                    .buttonStyle(.carvisObject)
                    .carvisArrival(0)
            } else if store.loaded {
                Label("Choose the vehicle in your bay to ask about it.", systemImage: "hand.point.down")
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
            }
            let others = sorted.filter { !store.isActive($0) }
            if !others.isEmpty {
                CarvisSectionHeader(title: store.activeVehicle == nil ? "Vehicles" : "Other vehicles")
                VStack(spacing: 0) {
                    ForEach(Array(others.enumerated()), id: \.element.id) { index, vehicle in
                        Button {
                            path.append(vehicle.isArchived ? .details(vehicle) : .confirm(vehicle))
                        } label: {
                            VehicleRow(vehicle: vehicle, divider: index < others.count - 1)
                        }
                        .buttonStyle(.carvisRow)
                        .carvisArrival(index + 1)
                        .accessibilityHint(vehicle.isArchived ? "Opens the vehicle" : "Confirm this vehicle for your bay")
                    }
                }
            }
            Toggle(isOn: Binding(get: { store.showArchived }, set: { value in
                store.showArchived = value
                Task { await store.reload() }
            })) {
                Label("Show archived", systemImage: "archivebox")
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
            }
            .tint(CarvisColor.petrol)
            .padding(.top, CarvisSpace.xs)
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

// MARK: Rows and the active card

/// The active vehicle: the one card on Garage, because it is the object every answer is about.
private struct ActiveVehicleCard: View {
    let vehicle: V1.Vehicle

    var body: some View {
        // Icon and title on one line, the state beneath (R3): no big disc, no chip floating in a corner.
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .center, spacing: 14) {
                CarGlyph(size: 44, active: true)
                VStack(alignment: .leading, spacing: 2) {
                    Text("In your bay")
                        .font(CarvisFont.ui(13, weight: .semibold, relativeTo: .footnote))
                        .foregroundStyle(CarvisColor.muted)
                    Text(vehicle.title)
                        .font(CarvisFont.heading(22, relativeTo: .title2))
                        .foregroundStyle(CarvisColor.text)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            HStack(spacing: 8) {
                CarvisStatusChip(text: "Confirmed", icon: CarvisIcon.confirmed, tone: .positive)
                if let summary = vehicle.summary {
                    Text(summary).font(CarvisType.detail).foregroundStyle(CarvisColor.muted).lineLimit(1)
                }
            }
            if let vin = vehicle.vin {
                Text(vin)
                    .font(CarvisFont.value(14, relativeTo: .footnote))
                    .foregroundStyle(CarvisColor.muted)
                    .accessibilityLabel("VIN \(vin)")
            }
        }
        .padding(18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisRadius.panel, style: .continuous))
        .accessibilityElement(children: .combine)
        .accessibilityHint("Shows the vehicle")
        .accessibilityIdentifier("garageActiveVehicle")
    }
}

private struct VehicleRow: View {
    let vehicle: V1.Vehicle
    var divider = true
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        // At accessibility sizes the title takes the full width and "Use" sits under it, large; no glyph.
        let large = typeSize.isAccessibilitySize
        let layout = large ? AnyLayout(VStackLayout(alignment: .leading, spacing: CarvisSpace.s))
            : AnyLayout(HStackLayout(spacing: CarvisSpace.m))
        layout {
            if !large {
                CarGlyph(size: 40, active: false)
                    .opacity(vehicle.isArchived ? 0.5 : 1)
            }
            VStack(alignment: .leading, spacing: 3) {
                Text(vehicle.title)
                    .font(CarvisType.headline)
                    .foregroundStyle(vehicle.isArchived ? CarvisColor.muted : CarvisColor.text)
                    .fixedSize(horizontal: false, vertical: true)
                if let line = [vehicle.summary, vehicle.isArchived ? "Archived" : nil].compactMap({ $0 }).first {
                    Text(line).font(CarvisType.detail).foregroundStyle(CarvisColor.muted)
                }
            }
            if !large { Spacer(minLength: CarvisSpace.xs) }
            if vehicle.isArchived {
                Image(systemName: "archivebox").foregroundStyle(CarvisColor.muted)
            } else {
                Text("Use")
                    .font(CarvisFont.ui(14, weight: .semibold, relativeTo: .subheadline))
                    .foregroundStyle(CarvisColor.petrol)
                    .padding(.horizontal, large ? 24 : 16)
                    .frame(minHeight: large ? CarvisMetrics.control : 44)
                    .background(CarvisColor.accentSoft, in: Capsule())
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 12)
        .frame(minHeight: 64)
        .contentShape(Rectangle())
        .overlay(alignment: .bottom) {
            if divider { Rectangle().fill(CarvisColor.line.opacity(0.7)).frame(height: 0.5).padding(.leading, large ? 0 : 56) }
        }
        .accessibilityElement(children: .combine)
    }
}

/// The car glyph in a soft disc; petrol when it is the vehicle in the bay.
struct CarGlyph: View {
    var size: CGFloat = 40
    var active = false

    var body: some View {
        Image(systemName: "car.side.fill")
            .font(.system(size: size * 0.42, weight: .medium))
            .foregroundStyle(active ? CarvisColor.white : CarvisColor.text.opacity(0.75))
            .frame(width: size, height: size)
            .background(active ? CarvisColor.petrol : CarvisColor.surface2, in: Circle())
            .accessibilityHidden(true)
    }
}

// MARK: P05 · Add vehicle

/// Add a vehicle: by VIN (decoded, then reviewed), or by year, make and model with sensible defaults (this year and
/// the last few as one-tap chips; the makes already in this Garage).
struct AddVehicleView: View {
    let store: GarageStore
    let simulated: Bool
    @Binding var path: [GarageRoute]
    enum Mode: String, CaseIterable { case vin = "VIN", manual = "Year, make, model" }
    @State private var mode: Mode = .vin
    @State private var vin = ""
    @State private var year = ""
    @State private var make = ""
    @State private var model = ""
    @State private var decoding = false
    @State private var scanning = false
    @FocusState private var focus: Field?
    enum Field { case vin, year, make, model }

    var body: some View {
        CarvisScreen(simulated: simulated) {
            CarvisScreenHeader(title: "Add vehicle")
            Picker("Add by", selection: $mode.animation(.carvisStatus)) {
                ForEach(Mode.allCases, id: \.self) { Text($0.rawValue).tag($0) }
            }
            .pickerStyle(.segmented)
            if let notice = store.notice {
                GarageNotice(text: notice) { store.clearNotice() }
            }
            if mode == .vin { vinEntry.transition(.carvisPush(forward: false)) } else { manualEntry.transition(.carvisPush()) }
        }
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
        .onDisappear { store.clearNotice() }
        .fullScreenCover(isPresented: $scanning) {
            VINScannerView { scanned in
                // Read with the camera: straight on to the decode, which the technician reviews before saving.
                vin = scanned
                Task { await decode() }
            }
        }
        #if DEBUG
        .task { await LabScreens.fillVIN(into: $vin) }
        .onAppear { if LabScreens.scanSimulated { scanning = true } }
        .onAppear { if LabScreens.screen == "garage-manual" { mode = .manual; focus = nil } }
        #endif
    }

    private var vinEntry: some View {
        VStack(alignment: .leading, spacing: CarvisSpace.m) {
            // The camera reads it; typing is the fallback (R1).
            Button { focus = nil; scanning = true } label: {
                Label("Scan VIN", systemImage: "viewfinder")
            }
            .buttonStyle(VehicleDraft.normalizedVIN(vin).isEmpty ? .carvisPrimary : .carvisSecondary)
            .accessibilityHint("Reads the VIN with the camera, on this iPhone")
            .accessibilityIdentifier("garageScanVIN")
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Label("VIN", systemImage: CarvisIcon.vin)
                        .font(CarvisType.label)
                        .foregroundStyle(CarvisColor.muted)
                    Spacer()
                        Text("\(VehicleDraft.normalizedVIN(vin).count)/17")
                        .font(CarvisFont.value(13, relativeTo: .footnote))
                        .foregroundStyle(VehicleDraft.isPlausibleVIN(vin) ? CarvisColor.green : CarvisColor.muted)
                        .contentTransition(.numericText())
                        .animation(.carvisNumber, value: vin)
                }
                TextField("Or type the 17 characters", text: Binding(get: { vin }, set: { vin = String($0.uppercased().prefix(20)) }))
                    .font(CarvisFont.value(20, relativeTo: .title3))
                    .textInputAutocapitalization(.characters)
                    .autocorrectionDisabled()
                    .focused($focus, equals: .vin)
                    .submitLabel(.go)
                    .onSubmit { Task { await decode() } }
                    .carvisField(focused: focus == .vin)
                    .accessibilityIdentifier("garageVIN")
                if checkDigitOff {
                    Label("Check digit doesn't match · Check each character", systemImage: "exclamationmark.circle")
                        .font(CarvisType.caption)
                        .foregroundStyle(CarvisColor.muted)
                        .transition(.opacity)
                }
            }
            .animation(.carvisStatus, value: checkDigitOff)
            Button { Task { await decode() } } label: {
                if decoding {
                    HStack(spacing: 10) { ProgressView().tint(CarvisColor.white); Text("Decoding") }
                } else {
                    Label("Decode VIN", systemImage: CarvisIcon.forward).labelStyle(TrailingIcon())
                }
            }
            .buttonStyle(VehicleDraft.isPlausibleVIN(vin) ? .carvisPrimary : .carvisSecondary)
            .disabled(!VehicleDraft.isPlausibleVIN(vin) || decoding)
        }
    }

    /// A full VIN whose position 9 does not match: said quietly, never blocking (VINs from outside North America need
    /// not carry the check digit; the server decides).
    private var checkDigitOff: Bool {
        let normalized = VehicleDraft.normalizedVIN(vin)
        return VehicleDraft.isPlausibleVIN(normalized) && !VINCheck.isValid(normalized)
    }

    private var manualEntry: some View {
        VStack(alignment: .leading, spacing: CarvisSpace.m) {
            VStack(alignment: .leading, spacing: 8) {
                Text("Year").font(CarvisType.label).foregroundStyle(CarvisColor.muted)
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(Self.recentYears, id: \.self) { value in
                            ChoiceChip(title: String(value), selected: year == String(value), mono: true) {
                                year = String(value)
                                if make.isEmpty { focus = .make }
                            }
                        }
                    }
                }
                TextField("Another year", text: $year)
                    .keyboardType(.numberPad)
                    // Mono for the digits only; the placeholder is Inter (G13).
                    .font(year.isEmpty ? CarvisType.body : CarvisFont.value(17, relativeTo: .body))
                    .focused($focus, equals: .year)
                    .carvisField(focused: focus == .year)
            }
            VStack(alignment: .leading, spacing: 8) {
                Text("Make").font(CarvisType.label).foregroundStyle(CarvisColor.muted)
                if !knownMakes.isEmpty {
                    HStack(spacing: 8) {
                        ForEach(knownMakes, id: \.self) { value in
                            ChoiceChip(title: value, selected: make == value) { make = value; focus = .model }
                        }
                    }
                }
                TextField("Make", text: $make)
                    .textInputAutocapitalization(.words)
                    .autocorrectionDisabled()
                    .focused($focus, equals: .make)
                    .submitLabel(.next)
                    .onSubmit { focus = .model }
                    .carvisField(focused: focus == .make)
            }
            VStack(alignment: .leading, spacing: 8) {
                Text("Model").font(CarvisType.label).foregroundStyle(CarvisColor.muted)
                TextField("Model", text: $model)
                    .textInputAutocapitalization(.words)
                    .autocorrectionDisabled()
                    .focused($focus, equals: .model)
                    .submitLabel(.done)
                    .carvisField(focused: focus == .model)
            }
            Button {
                var draft = VehicleDraft()
                draft.year = year
                draft.make = make.trimmingCharacters(in: .whitespaces)
                draft.model = model.trimmingCharacters(in: .whitespaces)
                if VehicleDraft.isPlausibleVIN(vin) { draft.vin = VehicleDraft.normalizedVIN(vin) }
                path.append(.edit(EditStart(draft: DraftBox(draft: draft), editing: nil, warnings: [])))
            } label: {
                Label("Continue", systemImage: CarvisIcon.forward).labelStyle(TrailingIcon())
            }
            .buttonStyle(.carvisPrimary)
            .disabled(Int(year).map { (1900...2100).contains($0) } != true || make.trimmingCharacters(in: .whitespaces).isEmpty
                      || model.trimmingCharacters(in: .whitespaces).isEmpty)
        }
    }

    /// This model year and the six before it: most vehicles in a bay are recent.
    private static var recentYears: [Int] {
        let now = Calendar.current.component(.year, from: Date()) + 1
        return Array((now - 7...now).reversed())
    }

    /// Makes already in this Garage, at most four, most common first.
    private var knownMakes: [String] {
        let counts = Dictionary(grouping: store.vehicles.map(\.make), by: { $0 }).mapValues(\.count)
        return counts.sorted { $0.value == $1.value ? $0.key < $1.key : $0.value > $1.value }.prefix(4).map(\.key)
    }

    private func decode() async {
        guard VehicleDraft.isPlausibleVIN(vin), !decoding else { return }
        decoding = true
        defer { decoding = false }
        store.clearNotice()
        guard let result = await store.decode(vin: vin) else { return }
        path.append(.edit(EditStart(draft: DraftBox(draft: VehicleDraft(decode: result)), editing: nil,
                                    warnings: result.warnings.map(\.message))))
    }
}

private struct ChoiceChip: View {
    let title: String
    let selected: Bool
    var mono = false
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(mono ? CarvisFont.value(15, relativeTo: .subheadline) : CarvisFont.ui(15, weight: .semibold, relativeTo: .subheadline))
                .foregroundStyle(selected ? CarvisColor.white : CarvisColor.text)
                .padding(.horizontal, 14)
                .frame(minHeight: 44)
                .background(selected ? CarvisColor.petrol : CarvisColor.surface, in: Capsule())
        }
        .buttonStyle(.carvisObject)
        .sensoryFeedback(.selection, trigger: selected)
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
    }
}

private struct TrailingIcon: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 8) {
            configuration.title
            configuration.icon.font(.system(size: 15, weight: .semibold))
        }
    }
}

// MARK: Editor (decode review, manual entry, edit)

/// The vehicle's profile: identity first (VIN, year, make, model), then what you can see on it. Unknown stays empty;
/// "N/A" marks a detail that does not apply. Save is pinned at the bottom.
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
            CarvisScreenHeader(title: start.editing == nil ? "Check the details" : "Edit vehicle", subtitle: subtitle)
            ForEach(start.warnings, id: \.self) { warning in
                Label(warning, systemImage: CarvisIcon.attention)
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
            }
            CarvisSectionHeader(title: "Vehicle")
            VStack(spacing: 0) {
                EditorField(label: "VIN", text: $draft.vin, mono: true, capitals: true, placeholder: "Optional")
                EditorField(label: "Year", text: $draft.year, mono: true, keyboard: .numberPad, placeholder: "Required")
                EditorField(label: "Make", text: $draft.make, placeholder: "Required")
                EditorField(label: "Model", text: $draft.model, placeholder: "Required", divider: false)
            }
            .padding(.horizontal, 16)
            .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous))
            CarvisSectionHeader(title: "Details")
            VStack(spacing: 0) {
                ForEach(Array(VehicleAttribute.allCases.enumerated()), id: \.element.id) { index, attribute in
                    attributeField(attribute, last: index == VehicleAttribute.allCases.count - 1)
                }
            }
            .padding(.horizontal, 16)
            .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous))
            if let notice = store.notice {
                GarageNotice(text: notice) { store.clearNotice() }
                if case .existing(let id?, _, _) = store.lastOutcome {
                    Button("Open that vehicle") { Task { await openExisting(id) } }
                        .buttonStyle(.carvisSecondary)
                }
            }
            VStack(spacing: 6) {
                if let problem = draft.problem, store.notice == nil {
                    Text(problem)
                        .font(CarvisType.caption)
                        .foregroundStyle(CarvisColor.muted)
                        .contentTransition(.opacity)
                        .animation(.carvisStatus, value: problem)
                }
                Button { Task { await save() } } label: {
                    if saving {
                        HStack(spacing: 10) { ProgressView().tint(CarvisColor.white); Text("Saving") }
                    } else {
                        Label(start.editing == nil ? "Save vehicle" : "Save changes", systemImage: "checkmark")
                    }
                }
                .buttonStyle(.carvisPrimary)
                .disabled(draft.problem != nil || saving)
            }
        }
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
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

    private var subtitle: String {
        if start.editing != nil { return "Changes need a new confirmation." }
        return start.draft.draft.decodedVIN != nil ? "Decoded from the VIN. Correct anything that is wrong." : "Leave what you can't see empty."
    }

    private func attributeField(_ attribute: VehicleAttribute, last: Bool) -> some View {
        let notApplicable = Binding(get: { draft.notApplicable.contains(attribute) }, set: { on in
            if on { draft.notApplicable.insert(attribute); draft.values[attribute] = nil } else { draft.notApplicable.remove(attribute) }
        })
        return HStack(spacing: 10) {
            EditorField(label: attribute.title.replacingOccurrences(of: " (YYYY-MM)", with: ""),
                        text: Binding(get: { draft.values[attribute] ?? "" }, set: { draft.values[attribute] = $0 }),
                        mono: attribute == .productionDate,
                        placeholder: notApplicable.wrappedValue ? "Does not apply" : (attribute == .productionDate ? "YYYY-MM" : "Unknown"),
                        divider: false)
                .disabled(notApplicable.wrappedValue)
            Button { notApplicable.wrappedValue.toggle() } label: {
                Text("N/A")
                    .font(CarvisFont.ui(12, weight: .semibold, relativeTo: .caption))
                    .foregroundStyle(notApplicable.wrappedValue ? CarvisColor.white : CarvisColor.muted)
                    .padding(.horizontal, 10)
                    .frame(minWidth: 44, minHeight: 32)
                    .background(notApplicable.wrappedValue ? CarvisColor.petrol : CarvisColor.surface2, in: Capsule())
            }
            .buttonStyle(.carvisObject)
            .frame(minHeight: 44)
            .sensoryFeedback(.selection, trigger: notApplicable.wrappedValue)
            .accessibilityLabel("\(attribute.title) does not apply")
            .accessibilityAddTraits(notApplicable.wrappedValue ? [.isButton, .isSelected] : .isButton)
        }
        .overlay(alignment: .bottom) {
            if !last { Rectangle().fill(CarvisColor.line.opacity(0.6)).frame(height: 0.5) }
        }
        .animation(.carvisStatus, value: notApplicable.wrappedValue)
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

/// One labelled field in the editor's grouped list: the label above, the value below, no box of its own.
private struct EditorField: View {
    let label: String
    @Binding var text: String
    var mono = false
    var capitals = false
    var keyboard: UIKeyboardType = .default
    var placeholder = ""
    var divider = true
    @FocusState private var focused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(label)
                .font(CarvisType.caption)
                .foregroundStyle(focused ? CarvisColor.petrol : CarvisColor.muted)
                .animation(.carvisStatus, value: focused)
            TextField(placeholder, text: $text)
                .font(mono ? CarvisFont.value(17, relativeTo: .body) : CarvisType.body)
                .keyboardType(keyboard)
                .textInputAutocapitalization(capitals ? .characters : .words)
                .autocorrectionDisabled()
                .focused($focused)
        }
        .padding(.vertical, 10)
        .frame(maxWidth: .infinity, minHeight: 58, alignment: .leading)
        .contentShape(Rectangle())
        .onTapGesture { focused = true }
        .overlay(alignment: .bottom) {
            if divider { Rectangle().fill(CarvisColor.line.opacity(0.6)).frame(height: 0.5) }
        }
        .accessibilityElement(children: .combine)
    }
}

// MARK: P06 · Confirm vehicle

/// Check the vehicle, then hold to confirm it: one deliberate action, a fill under the finger, a success haptic and the
/// saved cue. Confirmation is what makes a vehicle answerable (the contract's), so it is never a stray tap.
struct ConfirmVehicleView: View {
    let store: GarageStore
    let vehicle: V1.Vehicle
    let simulated: Bool
    @Binding var path: [GarageRoute]
    /// The job the vehicle is confirmed for, when it comes from the home's context picker.
    var context: String?
    var onConfirmed: (() -> Void)?
    @State private var confirming = false
    @State private var confirmed = false
    @State private var attempt: (version: Int, key: String)?

    /// The version on screen is the version confirmed; a reload after a conflict replaces it visibly.
    private var shown: V1.Vehicle { store.latest(vehicle) }

    var body: some View {
        CarvisScreen(simulated: simulated) {
            VStack(alignment: .leading, spacing: CarvisSpace.m) {
                CarGlyph(size: 64, active: confirmed)
                    .animation(.carvisStatus, value: confirmed)
                CarvisScreenHeader(title: shown.title, subtitle: context.map { "For \($0)" } ?? "Is this the vehicle in your bay?")
            }
            .carvisArrival(0)
            if let notice = store.notice {
                GarageNotice(text: notice) { store.clearNotice() }
            }
            // The facts, then Edit on the same row grid, then the hold where the thumb is (R2).
            VStack(spacing: 0) {
                VehicleFacts(vehicle: shown)
                if onConfirmed == nil {
                    Button {
                        path.append(.edit(EditStart(draft: DraftBox(draft: VehicleDraft(vehicle: shown)), editing: shown, warnings: [])))
                    } label: {
                        CarvisRow(icon: "pencil", title: "Edit details", accessory: .chevron, divider: false)
                    }
                    .buttonStyle(.carvisRow)
                    .disabled(shown.isArchived || confirming)
                }
            }
            .carvisArrival(1)
            HoldToConfirm(title: "Hold to confirm", busyTitle: "Confirming", doneTitle: "Confirmed",
                          busy: confirming, done: confirmed, action: { Task { await confirm() } })
                .disabled(shown.isArchived)
                .accessibilityIdentifier("garageConfirm")
                .padding(.top, CarvisSpace.l)
                .carvisArrival(2)
        }
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
    }

    private func confirm() async {
        guard !confirming, !confirmed else { return }
        confirming = true
        store.clearNotice()
        let vehicle = shown
        if attempt?.version != vehicle.version { attempt = (vehicle.version, UUID().uuidString) }
        let ok = await store.confirm(vehicle, attemptKey: attempt!.key)
        confirming = false
        guard ok else { return }
        withAnimation(.carvisStatus) { confirmed = true }
        MomentCues.play(.saved)
        try? await Task.sleep(for: .seconds(0.75))
        if let onConfirmed { onConfirmed() } else { path.removeAll() }
    }
}

/// The primary action of a consequential confirmation (J3): a petrol capsule you hold for 0.55 s. A light sweeps across
/// it from the leading edge, a light tick on touch-down, the action at the end; it turns green when done. Let go early
/// and it drains back. VoiceOver's activation confirms at once (a double tap is already deliberate).
struct HoldToConfirm: View {
    let title: String
    let busyTitle: String
    let doneTitle: String
    let busy: Bool
    let done: Bool
    let action: () -> Void
    @State private var progress: Double = 0
    @State private var holding = false
    @Environment(\.isEnabled) private var isEnabled
    static let duration = 0.55

    private func press(_ pressing: Bool) {
        if !pressing { holding = false }
        guard !busy, !done, isEnabled else { return }
        holding = pressing
        withAnimation(pressing ? .linear(duration: Self.duration) : .carvisRelease) { progress = pressing ? 1 : 0 }
    }

    var body: some View {
        ZStack(alignment: .leading) {
            Capsule().fill(done ? CarvisColor.green : CarvisColor.petrol)
                .animation(.carvisStatus, value: done)
            GeometryReader { geometry in
                Capsule()
                    .fill(CarvisColor.white.opacity(0.2))
                    .frame(width: max(geometry.size.height, geometry.size.width * progress))
                    .opacity(progress > 0 && !busy && !done ? 1 : 0)
            }
            HStack(spacing: 10) {
                Spacer()
                if busy {
                    ProgressView().tint(CarvisColor.white)
                } else {
                    Image(systemName: done ? "checkmark" : "hand.tap")
                        .font(.system(size: 16, weight: .bold))
                        .contentTransition(.symbolEffect(.replace))
                }
                Text(done ? doneTitle : (busy ? busyTitle : title))
                    .font(CarvisType.button)
                    .contentTransition(.opacity)
                Spacer()
            }
            .foregroundStyle(CarvisColor.white)
        }
        .frame(height: CarvisMetrics.control)
        .opacity(isEnabled ? 1 : 0.45)
        .scaleEffect(holding ? 0.98 : 1)
        .animation(.carvisPress, value: holding)
        .contentShape(Capsule())
        .onLongPressGesture(minimumDuration: Self.duration, maximumDistance: 40) {
            guard !busy, !done else { return }
            action()
        } onPressingChanged: { pressing in
            press(pressing)
        }
        #if DEBUG
        .task { await LabScreens.hold(press: press, complete: { if !busy && !done { action() } }, duration: Self.duration) }
        #endif
        .sensoryFeedback(.impact(weight: .light), trigger: holding) { _, new in new }
        .sensoryFeedback(.success, trigger: done) { _, new in new }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(done ? doneTitle : (busy ? busyTitle : title))
        .accessibilityAddTraits(.isButton)
        .accessibilityAction { if !busy && !done { action() } }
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
            VStack(alignment: .leading, spacing: CarvisSpace.m) {
                CarGlyph(size: 64, active: store.isActive(shown))
                CarvisScreenHeader(title: shown.title)
                if shown.isArchived {
                    CarvisStatusChip(text: "Archived", icon: "archivebox", tone: .neutral)
                } else if store.isActive(shown) {
                    CarvisStatusChip(text: "In your bay · Confirmed", icon: CarvisIcon.confirmed, tone: .positive)
                }
            }
            .carvisArrival(0)
            VehicleFacts(vehicle: shown)
                .carvisArrival(1)
            if let notice = store.notice {
                GarageNotice(text: notice) { store.clearNotice() }
            }
            VStack(spacing: 0) {
                if shown.isArchived {
                    Button {
                        Task {
                            if let restored = await store.restore(shown) {
                                path.removeAll()
                                path.append(.confirm(restored))
                            }
                        }
                    } label: {
                        CarvisRow(icon: "arrow.uturn.backward", title: "Restore vehicle", detail: "Confirm it again before use",
                                  accessory: .chevron, divider: false, titleColor: CarvisColor.petrol)
                    }
                    .buttonStyle(.carvisRow)
                } else {
                    if !store.isActive(shown) {
                        Button { path.append(.confirm(shown)) } label: {
                            CarvisRow(icon: CarvisIcon.confirmed, title: "Confirm for your bay", accessory: .chevron,
                                      titleColor: CarvisColor.petrol)
                        }
                        .buttonStyle(.carvisRow)
                    }
                    Button {
                        path.append(.edit(EditStart(draft: DraftBox(draft: VehicleDraft(vehicle: shown)), editing: shown, warnings: [])))
                    } label: {
                        CarvisRow(icon: "pencil", title: "Edit details", accessory: .chevron)
                    }
                    .buttonStyle(.carvisRow)
                    Button { confirmArchive = true } label: {
                        CarvisRow(icon: "archivebox", title: "Archive vehicle", divider: false, titleColor: CarvisColor.red)
                    }
                    .buttonStyle(.carvisRow)
                    .alert("Archive \(shown.title)?", isPresented: $confirmArchive) {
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
            .carvisArrival(2)
        }
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
    }
}

/// The confirmed facts: VIN and every attribute's state, unknown said as unknown. Open rows, one hairline each.
private struct VehicleFacts: View {
    let vehicle: V1.Vehicle

    var body: some View {
        VStack(spacing: 0) {
            if let vin = vehicle.vin {
                row("VIN", vin, mono: true)
            }
            ForEach(VehicleAttribute.allCases.filter { text(for: $0) != "Unknown" }) { attribute in
                row(attribute.title.replacingOccurrences(of: " (YYYY-MM)", with: ""), text(for: attribute))
            }
            let unknown = VehicleAttribute.allCases.filter { text(for: $0) == "Unknown" }
            if !unknown.isEmpty {
                Text(unknown.count == VehicleAttribute.allCases.count ? "No other details recorded."
                     : "\(unknown.count) other details not recorded.")
                    .font(CarvisType.caption)
                    .foregroundStyle(CarvisColor.muted)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.top, 10)
            }
        }
    }

    private func text(for attribute: VehicleAttribute) -> String {
        guard let a = vehicle.attributes[attribute.rawValue] else { return "Unknown" }
        switch a.state {
        case .known: return a.value ?? "Unknown"
        case .unknown: return "Unknown"
        case .notApplicable: return "Does not apply"
        }
    }

    private func row(_ title: String, _ value: String, mono: Bool = false) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(title)
                .font(CarvisType.detail)
                .foregroundStyle(CarvisColor.muted)
            Spacer(minLength: 8)
            Text(value)
                .font(mono ? CarvisFont.value(15, relativeTo: .subheadline) : CarvisFont.ui(16, weight: .medium, relativeTo: .body))
                .foregroundStyle(value == "Unknown" || value == "Does not apply" ? CarvisColor.muted : CarvisColor.text)
                .multilineTextAlignment(.trailing)
        }
        .padding(.vertical, 12)
        .frame(minHeight: 46)
        .overlay(alignment: .bottom) { Rectangle().fill(CarvisColor.line.opacity(0.6)).frame(height: 0.5) }
        .accessibilityElement(children: .combine)
    }
}

private struct GarageNotice: View {
    let text: String
    let dismiss: () -> Void

    var body: some View {
        HStack(alignment: .center, spacing: 10) {
            Image(systemName: CarvisIcon.attention)
                .foregroundStyle(CarvisColor.muted)
                .accessibilityHidden(true)
            Text(text).font(CarvisType.detail).foregroundStyle(CarvisColor.text)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 8)
            Button(action: dismiss) { Image(systemName: "xmark").font(.system(size: 13, weight: .semibold)) }
                .foregroundStyle(CarvisColor.muted)
                .accessibilityLabel("Dismiss")
                .frame(minWidth: 44, minHeight: 44)
        }
        .padding(.leading, 14)
        .background(CarvisColor.surface2, in: RoundedRectangle(cornerRadius: CarvisRadius.small, style: .continuous))
        .accessibilityElement(children: .combine)
        .transition(.carvisText)
    }
}

private struct GarageSearchField: View {
    @Binding var text: String

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "magnifyingglass").foregroundStyle(CarvisColor.muted)
            TextField("Make, model, year or VIN", text: $text)
                .font(CarvisType.body)
                .autocorrectionDisabled()
        }
        .carvisField(focused: false)
    }
}
