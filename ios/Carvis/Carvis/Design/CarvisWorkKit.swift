import SwiftUI

// Design system v2, phase 4: the pieces the work screens share (jobs, manager, team, account). Open layouts, icons,
// purposeful motion; every movement has a Reduce Motion fade. Numbers come from `Choreography`.

// MARK: Notice

/// A calm, honest notice where something did not happen: an icon, the message, and at most two actions. Replaces the
/// amber banners: an error is red, everything else is the ink colour on a soft surface.
struct CarvisNotice: View {
    enum Kind: Equatable { case info, offline, error }
    var kind: Kind = .error
    let message: String
    var actionTitle: String?
    var actionIcon: String?
    var action: (() -> Void)?
    var secondaryTitle: String?
    var secondary: (() -> Void)?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Image(systemName: icon)
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(kind == .error ? CarvisColor.red : CarvisColor.petrol)
                    .accessibilityHidden(true)
                Text(message)
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.text)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if action != nil || secondary != nil {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 8) { buttons }
                    VStack(alignment: .leading, spacing: 8) { buttons }
                }
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisRadius.small, style: .continuous))
        .accessibilityElement(children: .contain)
        .transition(.carvisRise(reduceMotion: reduceMotion))
    }

    @ViewBuilder
    private var buttons: some View {
        if let actionTitle, let action {
            Button(action: action) { Label(actionTitle, systemImage: actionIcon ?? CarvisIcon.retry) }
                .buttonStyle(CarvisButtonStyle(kind: .secondary, expands: false))
        }
        if let secondaryTitle, let secondary {
            Button(secondaryTitle, action: secondary)
                .buttonStyle(.carvisQuiet)
        }
    }

    private var icon: String {
        switch kind {
        case .info: "info.circle"
        case .offline: CarvisIcon.offline
        case .error: CarvisIcon.error
        }
    }
}

// MARK: Stat strip

/// Numbers at a glance in one open strip (no box per number): each rolls up from zero when it first appears and rolls
/// to every new value. A tap on a stat is optional.
struct CarvisStatStrip: View {
    struct Stat: Identifiable {
        let id: String
        let value: Int
        let label: String
        var icon: String?
        var emphasis = false
        var action: (() -> Void)?
    }

    let stats: [Stat]
    var loaded = true
    @State private var shown = false
    /// The label glyph grows with the label (G11).
    @ScaledMetric(relativeTo: .caption) private var glyph: CGFloat = 11
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        let layout = typeSize.isAccessibilitySize
            ? AnyLayout(VStackLayout(alignment: .leading, spacing: 14))
            : AnyLayout(HStackLayout(alignment: .top, spacing: 0))
        layout {
            ForEach(Array(stats.enumerated()), id: \.element.id) { index, stat in
                cell(stat, first: index == 0 || typeSize.isAccessibilitySize)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .overlay(alignment: .leading) {
                        if index > 0 && !typeSize.isAccessibilitySize {
                            Rectangle().fill(CarvisColor.line.opacity(0.7)).frame(width: 0.5).padding(.vertical, 4)
                        }
                    }
            }
        }
        .padding(.vertical, 6)
        .opacity(loaded ? 1 : 0.45)
        .onChange(of: loaded, initial: true) { _, now in
            guard now, !shown else { return }
            Task { @MainActor in
                try? await Task.sleep(for: .seconds(0.12))
                shown = true
            }
        }
    }

    @ViewBuilder
    private func cell(_ stat: Stat, first: Bool) -> some View {
        let content = VStack(alignment: .leading, spacing: 2) {
            CarvisRollingNumber(value: shown ? stat.value : 0, font: CarvisFont.value(34, relativeTo: .largeTitle))
                .foregroundStyle(stat.emphasis && stat.value > 0 ? CarvisColor.petrol : CarvisColor.text)
            HStack(spacing: 5) {
                if let icon = stat.icon {
                    Image(systemName: icon).font(.system(size: min(glyph, 22), weight: .semibold)).accessibilityHidden(true)
                }
                Text(stat.label).font(CarvisType.label).lineLimit(2).fixedSize(horizontal: false, vertical: true)
            }
            .foregroundStyle(CarvisColor.muted)
        }
        // Equal columns, 12 pt clear of each divider (M3).
        .padding(.leading, first ? 0 : 12)
        .padding(.trailing, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(stat.value) \(stat.label)")
        if let action = stat.action {
            Button(action: action) { content.contentShape(Rectangle()) }
                .buttonStyle(.carvisRow)
                .accessibilityAddTraits(.isButton)
        } else {
            content
        }
    }
}

// MARK: Filter pills

/// One-tap filters with counts ("In progress 2"). The petrol fill slides between pills; a light selection haptic.
struct CarvisFilterPills<Value: Hashable>: View {
    struct Pill: Identifiable {
        let value: Value
        let title: String
        let count: Int?
        var id: Value { value }
    }

    let pills: [Pill]
    @Binding var selection: Value
    @Namespace private var fill
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        Group {
            if typeSize.isAccessibilitySize {
                // At accessibility sizes the pills wrap onto rows instead of scrolling off the edge (M2).
                PillFlow(spacing: 8) { row }
            } else {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) { row }
                        .padding(.vertical, 2)
                        .padding(.trailing, 24)
                }
                .scrollClipDisabled()
                // A trailing fade says there is more to scroll, instead of a pill cut at the edge.
                .mask {
                    HStack(spacing: 0) {
                        Rectangle()
                        LinearGradient(colors: [.black, .black.opacity(0)], startPoint: .leading, endPoint: .trailing)
                            .frame(width: 28)
                    }
                    .padding(.horizontal, -CarvisMetrics.inset)
                }
            }
        }
        .animation(reduceMotion ? .carvisFade : .carvisTab, value: pills.map(\.id))
        .sensoryFeedback(.selection, trigger: selection)
    }

    @ViewBuilder
    private var row: some View {
        ForEach(pills) { pill in
            let on = pill.value == selection
            Button {
                withAnimation(reduceMotion ? .carvisFade : .carvisTab) { selection = pill.value }
            } label: {
                HStack(spacing: 6) {
                    Text(pill.title).font(CarvisFont.ui(14, weight: .semibold, relativeTo: .subheadline))
                    if let count = pill.count {
                        // Inter tabular figures: a count in a pill needs no mono face (G13).
                        Text("\(count)")
                            .font(CarvisFont.ui(14, weight: .medium, relativeTo: .subheadline))
                            .monospacedDigit()
                            .contentTransition(.numericText(value: Double(count)))
                            .opacity(0.75)
                    }
                }
                .foregroundStyle(on ? CarvisColor.white : CarvisColor.text)
                .padding(.horizontal, 16)
                .frame(minHeight: 44)
                .background {
                    if on {
                        Capsule().fill(CarvisColor.petrol).matchedGeometryEffect(id: "pill", in: fill)
                    } else {
                        Capsule().fill(CarvisColor.surface2)
                    }
                }
                .contentShape(Capsule())
            }
            .buttonStyle(.carvisObject)
            .transition(.opacity.combined(with: .scale(scale: 0.9)))
            .accessibilityLabel(pill.count.map { "\(pill.title), \($0)" } ?? pill.title)
            .accessibilityAddTraits(on ? [.isButton, .isSelected] : .isButton)
        }
    }
}

/// Pills that wrap onto as many rows as they need, leading-aligned (the filter pills at accessibility sizes).
struct PillFlow: Layout {
    var spacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? .infinity
        var x: CGFloat = 0, y: CGFloat = 0, line: CGFloat = 0, widest: CGFloat = 0
        for view in subviews {
            let size = view.sizeThatFits(ProposedViewSize(width: width, height: nil))
            if x > 0 && x + size.width > width { y += line + spacing; x = 0; line = 0 }
            x += size.width + spacing
            line = max(line, size.height)
            widest = max(widest, x - spacing)
        }
        return CGSize(width: min(widest, width), height: y + line)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX, y = bounds.minY, line: CGFloat = 0
        for view in subviews {
            let size = view.sizeThatFits(ProposedViewSize(width: bounds.width, height: nil))
            if x > bounds.minX && x + size.width > bounds.maxX { y += line + spacing; x = bounds.minX; line = 0 }
            view.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(width: min(size.width, bounds.width), height: size.height))
            x += size.width + spacing
            line = max(line, size.height)
        }
    }
}

// MARK: Quote

/// A person's words, quoted as written (an observation, a summary): a petrol rule at the leading edge, never a box.
struct CarvisQuote: View {
    let text: String
    var large = false
    var byline: String?

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Capsule().fill(CarvisColor.petrol.opacity(0.8)).frame(width: 3)
            VStack(alignment: .leading, spacing: 6) {
                Text(verbatim: text)
                    .font(large ? CarvisFont.heading(22, relativeTo: .title2) : CarvisFont.ui(16, weight: .medium, relativeTo: .body))
                    .foregroundStyle(CarvisColor.text)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                if let byline {
                    Text(byline).font(CarvisType.detail).foregroundStyle(CarvisColor.muted)
                }
            }
        }
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .combine)
    }
}

// MARK: Timeline

/// A vertical timeline: an icon node per event on a thin rail, newest last. Nodes arrive with the list stagger.
struct CarvisTimeline: View {
    struct Item: Identifiable, Equatable {
        let id: String
        let icon: String
        let title: String
        var detail: String?
        var time: String?
        var tone: CarvisStatusTone = .neutral
        var quoted = false
    }

    let items: [Item]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(items.enumerated()), id: \.element.id) { index, item in
                HStack(alignment: .top, spacing: 14) {
                    VStack(spacing: 0) {
                        Image(systemName: item.icon)
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(item.tone == .neutral ? CarvisColor.muted : item.tone.color)
                            .frame(width: 30, height: 30)
                            .background(CarvisColor.surface2, in: Circle())
                        if index < items.count - 1 {
                            Rectangle().fill(CarvisColor.line.opacity(0.8)).frame(width: 1.5).frame(maxHeight: .infinity)
                        }
                    }
                    VStack(alignment: .leading, spacing: 3) {
                        if item.quoted {
                            Text(verbatim: "“\(item.title)”")
                                .font(CarvisFont.ui(15, weight: .medium, relativeTo: .subheadline))
                                .foregroundStyle(CarvisColor.text)
                                .fixedSize(horizontal: false, vertical: true)
                        } else {
                            Text(item.title)
                                .font(CarvisType.headline)
                                .foregroundStyle(CarvisColor.text)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        let line = [item.detail, item.time].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
                        if !line.isEmpty {
                            Text(line).font(CarvisType.detail).foregroundStyle(CarvisColor.muted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .padding(.top, 5)
                    .padding(.bottom, index < items.count - 1 ? 18 : 0)
                    Spacer(minLength: 0)
                }
                .accessibilityElement(children: .combine)
                .carvisArrival(index)
            }
        }
    }
}

// MARK: Moment

/// A write that landed: the ring draws itself, the symbol springs in, the saved cue and a success haptic play once.
/// The words underneath say exactly what was saved. Reduce Motion: it fades in, the cue still plays.
struct CarvisMoment: View {
    let title: String
    var detail: String?
    var symbol = "checkmark"
    var tint = CarvisColor.green
    var cue: CarvisCue = .saved
    @State private var ring: CGFloat = 0
    @State private var mark = false
    @State private var played = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(spacing: 18) {
            ZStack {
                Circle().fill(tint.opacity(0.1))
                Circle()
                    .trim(from: 0, to: ring)
                    .stroke(tint, style: StrokeStyle(lineWidth: 3, lineCap: .round))
                    .rotationEffect(.degrees(-90))
                Image(systemName: symbol)
                    .font(.system(size: 38, weight: .semibold))
                    .foregroundStyle(tint)
                    .scaleEffect(mark ? 1 : 0.4)
                    .opacity(mark ? 1 : 0)
            }
            .frame(width: 104, height: 104)
            .accessibilityHidden(true)
            VStack(spacing: 6) {
                Text(title)
                    .font(CarvisType.hero)
                    .foregroundStyle(CarvisColor.text)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityAddTraits(.isHeader)
                if let detail, !detail.isEmpty {
                    Text(detail)
                        .font(CarvisType.body)
                        .foregroundStyle(CarvisColor.muted)
                        .multilineTextAlignment(.center)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .opacity(mark ? 1 : 0)
            .offset(y: mark || reduceMotion ? 0 : 8)
        }
        .frame(maxWidth: .infinity)
        .onAppear {
            guard !played else { return }
            played = true
            MomentCues.play(cue)
            if reduceMotion {
                ring = 1
                withAnimation(.carvisFade) { mark = true }
                return
            }
            withAnimation(.easeOut(duration: 0.42)) { ring = 1 }
            withAnimation(.spring(duration: 0.5, bounce: 0.42).delay(0.22)) { mark = true }
        }
    }
}

// MARK: Action tile

/// A large, glove-sized action with an icon over its label: the job screen's "Add note" and "Finish job".
struct CarvisActionTile: View {
    let title: String
    let icon: String
    var prominent = false
    let action: () -> Void
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        Button(action: action) {
            let layout = typeSize.isAccessibilitySize
                ? AnyLayout(HStackLayout(spacing: 12))
                : AnyLayout(VStackLayout(alignment: .leading, spacing: 18))
            layout {
                Image(systemName: icon)
                    .font(.system(size: 20, weight: .semibold))
                    .frame(width: 30, height: 30, alignment: .leading)
                Text(title)
                    .font(CarvisType.button)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                if typeSize.isAccessibilitySize { Spacer(minLength: 0) }
            }
            .foregroundStyle(prominent ? CarvisColor.white : CarvisColor.text)
            .padding(16)
            .frame(maxWidth: .infinity, minHeight: typeSize.isAccessibilitySize ? 64 : 104, alignment: .topLeading)
            .background(prominent ? CarvisColor.petrol : CarvisColor.surface,
                        in: RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous))
            .contentShape(RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous))
        }
        .buttonStyle(.carvisObject)
    }
}

// MARK: Text area

/// A multi-line field: filled, a petrol ring while focused, the count only once it matters (the last fifth).
struct CarvisTextArea: View {
    let placeholder: String
    @Binding var text: String
    var limit: Int?
    var minLines = 3
    var focus: FocusState<Bool>.Binding

    var body: some View {
        VStack(alignment: .trailing, spacing: 6) {
            TextField(placeholder, text: $text, axis: .vertical)
                .lineLimit(minLines...10)
                .font(CarvisFont.ui(18, relativeTo: .body))
                .focused(focus)
                .padding(16)
                .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous))
                .overlay {
                    RoundedRectangle(cornerRadius: CarvisRadius.card, style: .continuous)
                        .strokeBorder(focus.wrappedValue ? CarvisColor.petrol : .clear, lineWidth: 1.5)
                }
                .animation(.carvisStatus, value: focus.wrappedValue)
            if let limit {
                let count = text.trimmingCharacters(in: .whitespacesAndNewlines).unicodeScalars.count
                if count > limit * 4 / 5 {
                    Text("\(count) / \(limit)")
                        .font(CarvisType.numeral(12, relativeTo: .caption))
                        .foregroundStyle(count > limit ? CarvisColor.red : CarvisColor.muted)
                        .transition(.opacity)
                }
            }
        }
    }
}

// MARK: Person

/// A person as the work screens show them: initials, the name (never invented), and an optional line.
struct CarvisPersonLabel: View {
    let name: String
    var detail: String?
    var size: CGFloat = 36

    var body: some View {
        HStack(spacing: 10) {
            CarvisAvatar(name: name, size: size)
            VStack(alignment: .leading, spacing: 1) {
                Text(name).font(CarvisType.headline).foregroundStyle(CarvisColor.text)
                if let detail, !detail.isEmpty {
                    Text(detail).font(CarvisType.detail).foregroundStyle(CarvisColor.muted)
                }
            }
        }
        .accessibilityElement(children: .combine)
    }
}

// MARK: Section with rows

/// An open group of rows under a quiet header, with hairlines between rows and nothing around them.
struct CarvisRowGroup<Content: View>: View {
    var title: String?
    @ViewBuilder var content: () -> Content

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let title {
                CarvisSectionHeader(title: title)
                    .padding(.bottom, 2)
            }
            content()
        }
    }
}
