import SwiftUI

/// Typed questions from the Call screen (contract P07–P09; roadmap 15, M4-6a): the fallback when voice is not
/// available, and Stage S end to end. Each reply shows the server's text verbatim, its refusal reason in plain words,
/// its sources, and "Simulated data · Not for repair" whenever the server marks it simulated.
struct TypedQuestionsView: View {
    let store: AnswerStore
    let openGarage: () -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var draft = ""
    @FocusState private var fieldFocused: Bool
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        NavigationStack {
            CarvisScreen(simulated: store.simulatedWorkspace) {
                CarvisScreenHeader(title: "Type a question", subtitle: store.vehicle.map { "About the \($0.title)" })
                if store.vehicle == nil {
                    if store.garage.loading && !store.garage.loaded {
                        ProgressView("Loading your vehicle")
                            .frame(maxWidth: .infinity)
                    } else {
                        CarvisUnavailableView(
                            title: "No vehicle confirmed",
                            message: "CARVIS answers about the confirmed vehicle in your bay. Choose and confirm it in Garage.",
                            actionTitle: "Open Garage", action: goToGarage)
                    }
                }
                ForEach(store.machine.exchanges) { exchange in
                    QuestionBubble(text: exchange.question)
                    ReplyCard(reply: exchange.reply)
                }
                phaseContent
            }
            .defaultScrollAnchor(.bottom)
            .safeAreaInset(edge: .bottom) { composer }
            .navigationTitle("Type a question")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") { dismiss() }
                        .frame(minWidth: 54, minHeight: 54)
                }
            }
            .navigationDestination(for: SourceRoute.self) { route in
                SourceDetailView(evidence: route.evidence, simulated: route.simulated)
            }
        }
        .task { await store.loadVehicle() }
        .onChange(of: store.machine.failedQuestion) { _, text in
            // A question that cannot be retried as is goes back into the field, to edit or send again.
            if let text, draft.isEmpty { draft = text }
        }
    }

    @ViewBuilder
    private var phaseContent: some View {
        switch store.machine.phase {
        case .sending(let pending):
            QuestionBubble(text: pending.body.text)
            HStack(spacing: 10) {
                ProgressView()
                Text("Waiting for CARVIS")
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
            }
            .accessibilityElement(children: .combine)
            .accessibilityLabel("Waiting for CARVIS to answer")
        case .failed(let pending, let problem):
            QuestionBubble(text: pending.body.text)
            ProblemCard(problem: problem, retry: { Task { await store.retry() } }, openGarage: goToGarage)
        case .idle, .replied:
            EmptyView()
        }
    }

    private var composer: some View {
        let canSend = store.vehicle != nil && !store.machine.isSending && QuestionBody(draft) != nil
        let layout = typeSize.isAccessibilitySize ? AnyLayout(VStackLayout(spacing: 10))
            : AnyLayout(HStackLayout(alignment: .bottom, spacing: 10))
        return layout {
            TextField("Ask about this vehicle", text: $draft, axis: .vertical)
                .font(CarvisFont.body)
                .lineLimit(1...5)
                .focused($fieldFocused)
                .padding(.horizontal, 14)
                .padding(.vertical, 14)
                .frame(minHeight: CarvisMetrics.control)
                .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous)
                    .strokeBorder(CarvisColor.line, lineWidth: 1))
                .disabled(store.vehicle == nil)
                .accessibilityLabel("Question")
                .accessibilityHint("Up to 2,000 characters. CARVIS answers about the confirmed vehicle.")
            Button {
                let text = draft
                draft = ""
                Task {
                    if !(await store.ask(text)) { draft = text }
                }
            } label: {
                Text(store.machine.isSending ? "Sending" : "Send")
            }
            .buttonStyle(CarvisButtonStyle(kind: .primary))
            .fixedSize(horizontal: !typeSize.isAccessibilitySize, vertical: false)
            .disabled(!canSend)
            .accessibilityHint(store.machine.isSending ? "A question is being answered." : "Sends your question to CARVIS.")
        }
        .padding(.horizontal, CarvisMetrics.inset)
        .padding(.vertical, 10)
        .background(CarvisColor.background)
    }

    private func goToGarage() {
        dismiss()
        openGarage()
    }
}

/// What the technician typed, right-aligned like a sent message.
private struct QuestionBubble: View {
    let text: String

    var body: some View {
        HStack {
            Spacer(minLength: 40)
            Text(verbatim: text)
                .font(CarvisFont.body)
                .foregroundStyle(CarvisColor.text)
                .padding(12)
                .background(CarvisColor.accentSoft, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("You asked: \(text)")
    }
}

/// One reply: the server's text verbatim, the reason in plain words for a refusal, the simulated label, the sources.
struct ReplyCard: View {
    let reply: V1.QuestionReply

    var body: some View {
        VStack(alignment: .leading, spacing: CarvisMetrics.tightGap) {
            VStack(alignment: .leading, spacing: 8) {
                if reply.isSimulated {
                    SimulatedTag()
                }
                Text(heading)
                    .font(CarvisFont.cardTitle)
                    .foregroundStyle(headingColor)
                Text(verbatim: reply.text)
                    .font(CarvisFont.body)
                    .foregroundStyle(CarvisColor.text)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                if case .refused(let reason) = reply.status {
                    Text(reason.explanation)
                        .font(CarvisFont.detail)
                        .foregroundStyle(CarvisColor.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(spokenSummary)
            if !reply.evidence.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    Text(reply.evidence.count == 1 ? "Source" : "Sources")
                        .font(CarvisFont.detail)
                        .foregroundStyle(CarvisColor.muted)
                        .accessibilityAddTraits(.isHeader)
                    ForEach(reply.evidence) { evidence in
                        NavigationLink(value: SourceRoute(evidence: evidence, simulated: reply.isSimulated)) {
                            EvidenceRow(evidence: evidence, simulated: reply.isSimulated)
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous)
            .strokeBorder(CarvisColor.line, lineWidth: 1))
    }

    private var heading: String {
        switch reply.status {
        case .answered: "CARVIS answer"
        case .refused(let reason): reason.title
        }
    }

    private var headingColor: Color {
        if case .refused = reply.status { CarvisColor.warning } else { CarvisColor.text }
    }

    private var spokenSummary: String {
        var parts: [String] = []
        if reply.isSimulated { parts.append("Simulated data, not for repair.") }
        parts.append(heading + ".")
        parts.append(reply.text)
        if case .refused(let reason) = reply.status { parts.append(reason.explanation) }
        return parts.joined(separator: " ")
    }
}

/// "Simulated data · Not for repair" on a synthetic answer, refusal or source (also History, M4-7).
struct SimulatedTag: View {
    var text = "Simulated data · Not for repair"

    var body: some View {
        Text(text)
            .font(CarvisFont.caption)
            .foregroundStyle(CarvisColor.warning)
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(CarvisColor.board.opacity(0.6), in: Capsule())
    }
}

/// A cited source in the reply: its title (or its number when the server has none), and where in it (also History).
struct EvidenceRow: View {
    let evidence: V1.Evidence
    let simulated: Bool

    var body: some View {
        HStack(alignment: .center, spacing: 10) {
            VStack(alignment: .leading, spacing: 3) {
                Text(evidence.title.map { "\(evidence.ordinal). \($0)" } ?? "Source \(evidence.ordinal)")
                    .font(CarvisFont.ui(14, weight: .semibold, relativeTo: .subheadline))
                    .foregroundStyle(CarvisColor.text)
                if let locator = SourceLocator.line(evidence) {
                    Text(locator)
                        .font(CarvisFont.detail)
                        .foregroundStyle(CarvisColor.muted)
                }
                Text(EvidenceStatusText.text(evidence.status, simulated: simulated))
                    .font(CarvisFont.caption)
                    .foregroundStyle(evidence.status == .simulated || simulated ? CarvisColor.warning : CarvisColor.muted)
            }
            Spacer(minLength: 0)
            Image(systemName: "chevron.right")
                .foregroundStyle(CarvisColor.muted)
                .accessibilityHidden(true)
        }
        .padding(12)
        .frame(maxWidth: .infinity, minHeight: CarvisMetrics.control, alignment: .leading)
        .background(CarvisColor.background, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
        .contentShape(Rectangle())
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(accessibilityText)
        .accessibilityHint("Shows the source details")
        .accessibilityAddTraits(.isButton)
    }

    private var accessibilityText: String {
        var parts = ["Source \(evidence.ordinal)"]
        if let title = evidence.title { parts.append(title) }
        if let locator = SourceLocator.line(evidence) { parts.append(locator) }
        parts.append(EvidenceStatusText.text(evidence.status, simulated: simulated))
        return parts.joined(separator: ", ")
    }
}

struct SourceRoute: Hashable {
    let evidence: V1.Evidence
    let simulated: Bool
}

/// Source details (P08, X03): each field only when the server sent it. No excerpt text exists to show.
struct SourceDetailView: View {
    let evidence: V1.Evidence
    let simulated: Bool

    var body: some View {
        CarvisScreen(simulated: simulated) {
            CarvisScreenHeader(title: evidence.title ?? "Source \(evidence.ordinal)")
            if evidence.status == .simulated || simulated {
                SimulatedTag(text: "Simulated source · Not for repair")
            }
            VStack(alignment: .leading, spacing: 0) {
                if let title = evidence.title { DetailRow(label: "Title", value: title) }
                if let publisher = evidence.publisher { DetailRow(label: "Publisher", value: publisher) }
                if let revision = evidence.revision { DetailRow(label: "Revision", value: revision) }
                if let page = evidence.page { DetailRow(label: "Page", value: String(page)) }
                if let section = evidence.section { DetailRow(label: "Section", value: section) }
                if let table = evidence.table { DetailRow(label: "Table", value: table) }
                if let conditions = evidence.conditions, !conditions.isEmpty {
                    DetailRow(label: conditions.count == 1 ? "Condition" : "Conditions",
                              value: conditions.joined(separator: "\n"))
                }
                DetailRow(label: "Review status", value: EvidenceStatusText.text(evidence.status, simulated: simulated))
                DetailRow(label: "Cited record version", value: String(evidence.version), last: true)
            }
            .padding(.horizontal, 16)
            .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous)
                .strokeBorder(CarvisColor.line, lineWidth: 1))
            if evidence.title == nil && evidence.publisher == nil && evidence.page == nil {
                CarvisCard(title: "Source details not available",
                           detail: "The server did not send details for this source version.", tone: .neutral)
            }
        }
        .navigationTitle("Source")
        .navigationBarTitleDisplayMode(.inline)
    }
}

private struct DetailRow: View {
    let label: String
    let value: String
    var last = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label)
                .font(CarvisFont.detail)
                .foregroundStyle(CarvisColor.muted)
            Text(verbatim: value)
                .font(CarvisFont.body)
                .foregroundStyle(CarvisColor.text)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 12)
        .overlay(alignment: .bottom) {
            if !last { Rectangle().fill(CarvisColor.line).frame(height: 1) }
        }
        .accessibilityElement(children: .combine)
    }
}

/// A failed question: what happened, and the one next step (Try again with the same key, or Garage).
private struct ProblemCard: View {
    let problem: QuestionProblem
    let retry: () -> Void
    let openGarage: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: CarvisMetrics.tightGap) {
            CarvisCard(title: "Not answered", detail: problem.message, tone: .negative)
            switch problem.next {
            case .retry:
                Button("Try again", action: retry)
                    .buttonStyle(.carvisPrimary)
                    .accessibilityHint("Sends the same question again. It is answered once.")
            case .reconfirmVehicle:
                Button("Confirm vehicle in Garage", action: openGarage)
                    .buttonStyle(.carvisPrimary)
            case .newConversation, .signedOut, .none:
                EmptyView()
            }
        }
    }
}
