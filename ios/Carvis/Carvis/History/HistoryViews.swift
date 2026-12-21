import SwiftUI

/// The History tab (contract J-07, P10, P11, P13, E06, E07, X04; Figma "04 · History, evidence and account"): the caller's
/// own conversations in the selected workspace, each answer or refusal exactly as recorded, its sources, and the
/// caller's report on it. A turn whose text is no longer held shows neutral copy, never an error.
struct HistoryView: View {
    let store: HistoryStore
    var openCall: () -> Void = {}
    @State private var search = ""

    var body: some View {
        NavigationStack {
            CarvisScreen(simulated: store.simulatedWorkspace) {
                CarvisScreenHeader(title: "History", subtitle: "Your private conversations in this workspace")
                content
            }
            .toolbar(.hidden, for: .navigationBar)
            // Read again each time History is shown, so a conversation from the last call appears; what is held stays.
            .task { await store.reload() }
            .refreshable { await store.reload() }
            .navigationDestination(for: V1.ConversationSummary.self) { summary in
                ConversationHistoryView(summary: summary, store: store)
            }
            .navigationDestination(for: SourceRoute.self) { route in
                SourceDetailView(evidence: route.evidence, simulated: route.simulated)
            }
        }
    }

    @ViewBuilder
    private var content: some View {
        let list = store.list
        if list.loaded && !list.items.isEmpty {
            TextField("Find a loaded conversation", text: $search)
                .font(CarvisFont.body)
                .textInputAutocapitalization(.never)
                .padding(.horizontal, 16)
                .frame(minHeight: CarvisMetrics.control)
                .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous)
                    .strokeBorder(CarvisColor.line, lineWidth: 1))
                .accessibilityHint("Filters the conversations loaded on this screen by vehicle or question")
        }
        if let problem = list.problem {
            HistoryProblemCard(problem: problem) { Task { await store.reload() } }
        }
        if !list.loaded {
            if list.loading {
                ProgressView("Loading your history")
                    .frame(maxWidth: .infinity)
            } else if list.problem == nil {
                ProgressView().frame(maxWidth: .infinity)
            }
        } else if list.items.isEmpty {
            CarvisUnavailableView(title: "No conversations yet",
                                  message: "Your private conversations will appear here after your first question.",
                                  actionTitle: "Go to Call", action: openCall)
        } else {
            let shown = list.filtered(search)
            if shown.isEmpty {
                CarvisCard(title: "No loaded conversation matches", detail: "Only the conversations loaded on this screen are searched.",
                           tone: .neutral)
            }
            ForEach(list.sections(shown), id: \.day) { section in
                Text(Self.dayTitle(section.day))
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
                    .accessibilityAddTraits(.isHeader)
                ForEach(section.items) { item in
                    NavigationLink(value: item) { HistoryRow(item: item) }
                        .buttonStyle(.plain)
                }
            }
            if list.nextCursor != nil {
                Button(list.loading ? "Loading…" : "Load earlier conversations") { Task { await store.loadMore() } }
                    .buttonStyle(.carvisSecondary)
                    .disabled(!list.canLoadMore)
            }
        }
    }

    static func dayTitle(_ day: Date?) -> String {
        guard let day else { return "Date not available" }
        if Calendar.current.isDateInToday(day) { return "Today" }
        if Calendar.current.isDateInYesterday(day) { return "Yesterday" }
        return day.formatted(date: .abbreviated, time: .omitted)
    }
}

/// A conversation in the list (P10): vehicle, first question (or neutral copy), time, status.
private struct HistoryRow: View {
    let item: V1.ConversationSummary

    var body: some View {
        HStack(alignment: .center, spacing: 10) {
            VStack(alignment: .leading, spacing: 4) {
                Text(item.vehicle.title)
                    .font(CarvisFont.cardTitle)
                    .foregroundStyle(CarvisColor.text)
                Text(verbatim: HistoryText.preview(item))
                    .font(CarvisFont.body)
                    .foregroundStyle(item.preview == nil ? CarvisColor.muted : CarvisColor.text)
                    .lineLimit(2)
                Text(statusLine)
                    .font(CarvisFont.caption)
                    .foregroundStyle(CarvisColor.muted)
                if item.simulated == true {
                    SimulatedTag()
                }
            }
            Spacer(minLength: 0)
            Image(systemName: "chevron.right")
                .foregroundStyle(CarvisColor.muted)
                .accessibilityHidden(true)
        }
        .padding(16)
        .frame(maxWidth: .infinity, minHeight: CarvisMetrics.control, alignment: .leading)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous)
            .strokeBorder(CarvisColor.line, lineWidth: 1))
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityHint("Opens the conversation")
        .accessibilityAddTraits(.isButton)
    }

    private var statusLine: String {
        var parts: [String] = []
        if let date = V1.date(item.lastActivityAt) { parts.append(date.formatted(date: .omitted, time: .shortened)) }
        parts.append(item.turnCount == 1 ? "1 question" : "\(item.turnCount) questions")
        parts.append(item.isOpen ? "Open" : "Ended")
        return parts.joined(separator: " · ")
    }
}

/// Holds one detail model for the pushed screen, so view updates never replace it.
private struct ConversationHistoryView: View {
    let summary: V1.ConversationSummary
    let store: HistoryStore
    @State private var model: HistoryDetailModel?

    var body: some View {
        Group {
            if let model {
                ConversationHistoryScreen(summary: summary, model: model)
            } else {
                CarvisScreen {
                    CarvisUnavailableView(title: "Not available",
                                          message: "This conversation cannot be opened now. Go back to History.")
                }
            }
        }
        .onAppear { if model == nil { model = store.detail(for: summary) } }
    }
}

/// One conversation (P11): the vehicle snapshot it was asked about, and each turn as recorded.
private struct ConversationHistoryScreen: View {
    let summary: V1.ConversationSummary
    let model: HistoryDetailModel
    @Environment(CarvisConversationCoordinator.self) private var assistant
    @State private var reporting: V1.HistoryTurn?
    @State private var removing: V1.HistoryTurn?

    var body: some View {
        let machine = model.machine
        CarvisScreen(simulated: model.simulatedWorkspace) {
            CarvisScreenHeader(title: machine.detail?.vehicle.title ?? summary.vehicle.title, subtitle: subtitle)
            if let problem = machine.problem {
                if problem.next == .gone {
                    CarvisUnavailableView(title: "Conversation not available", message: problem.message)
                } else {
                    HistoryProblemCard(problem: problem) { Task { await model.reload() } }
                }
            }
            if machine.detail == nil && machine.loading {
                ProgressView("Loading the conversation").frame(maxWidth: .infinity)
            }
            if machine.detail != nil && machine.turns.isEmpty {
                CarvisCard(title: HistoryText.noTurns, detail: "Nothing was asked in this conversation.", tone: .neutral)
            }
            ForEach(machine.turns) { turn in
                HistoryTurnCard(turn: turn, feedback: model.feedbackMachine(for: turn),
                                warning: assistant.warningState(turn.turn),
                                saveFailed: assistant.acknowledgeFailed.contains(turn.turn.id),
                                acknowledge: { assistant.acknowledgeWarning(turn.turn) },
                                report: { reporting = turn }, remove: { removing = turn },
                                retryRemove: { Task { await model.removeFeedback(turn: turn) } })
            }
            if machine.nextCursor != nil && machine.detail != nil {
                Button(machine.loading ? "Loading…" : "Load more questions") { Task { await model.loadMore() } }
                    .buttonStyle(.carvisSecondary)
                    .disabled(!machine.canLoadMore)
            }
            if !machine.turns.isEmpty {
                Text("This is a historical answer, not a current verification.")
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
            }
        }
        .navigationTitle("Conversation")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await model.reload() }
        .onAppear { Task { await model.appeared() } }
        .onDisappear { model.disappeared() }
        .sheet(item: $reporting) { turn in
            FeedbackSheet(model: model, turn: turn)
        }
        .confirmationDialog("Remove your report?", isPresented: Binding(get: { removing != nil }, set: { if !$0 { removing = nil } }),
                            titleVisibility: .visible, presenting: removing) { turn in
            Button("Remove feedback", role: .destructive) { Task { await model.removeFeedback(turn: turn) } }
        } message: { _ in
            Text("The report on this answer is deleted. You can send a new one afterwards.")
        }
    }

    private var subtitle: String {
        var parts: [String] = []
        if let date = V1.date(model.machine.detail?.createdAt ?? summary.createdAt) {
            parts.append(date.formatted(date: .abbreviated, time: .shortened))
        }
        parts.append("Original vehicle snapshot")
        if let ended = HistoryText.endReason(model.machine.detail?.endReason ?? summary.endReason) { parts.append(ended) }
        return parts.joined(separator: " · ")
    }
}

/// One turn: what was asked, the reply as recorded (verbatim), its sources and the caller's report.
private struct HistoryTurnCard: View {
    let turn: V1.HistoryTurn
    let feedback: FeedbackMachine
    /// The turn's warning state (ADR-0013 §4): the server's record (VC-4a), or this app's when it is further on.
    let warning: WarningState?
    let saveFailed: Bool
    let acknowledge: () -> Void
    let report: () -> Void
    let remove: () -> Void
    let retryRemove: () -> Void

    var body: some View {
        let t = turn.turn
        let status = HistoryText.status(t)
        VStack(alignment: .leading, spacing: CarvisMetrics.tightGap) {
            VStack(alignment: .leading, spacing: 4) {
                Text("You asked")
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
                if let question = t.questionText {
                    Text(verbatim: question)
                        .font(CarvisFont.body)
                        .foregroundStyle(CarvisColor.text)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                } else {
                    Text(t.textAvailable ? HistoryText.questionUnavailable : HistoryText.textUnavailable)
                        .font(CarvisFont.body)
                        .foregroundStyle(CarvisColor.muted)
                }
            }
            .accessibilityElement(children: .combine)
            Rectangle().fill(CarvisColor.line).frame(height: 1).accessibilityHidden(true)
            if t.simulated { SimulatedTag() }
            Text(heading(status))
                .font(CarvisFont.cardTitle)
                .foregroundStyle(status == .answered ? CarvisColor.text : CarvisColor.warning)
            if let warning {
                WarningStatusView(state: warning, showsDelivery: true, saveFailed: saveFailed, acknowledge: acknowledge)
            }
            if let answer = t.answerText {
                Text(verbatim: answer)
                    .font(CarvisFont.body)
                    .foregroundStyle(CarvisColor.text)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
            if !t.textAvailable {
                CarvisCard(title: HistoryText.textUnavailable, detail: HistoryText.textUnavailableDetail, tone: .neutral)
            }
            if case .refused(let reason) = status {
                Text(reason.explanation)
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if !t.evidence.isEmpty {
                Text(t.evidence.count == 1 ? "Source" : "Sources")
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
                    .accessibilityAddTraits(.isHeader)
                ForEach(t.evidence) { evidence in
                    NavigationLink(value: SourceRoute(evidence: evidence, simulated: t.simulated)) {
                        EvidenceRow(evidence: evidence, simulated: t.simulated)
                    }
                    .buttonStyle(.plain)
                }
            }
            feedbackSection
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: CarvisMetrics.cardRadius, style: .continuous)
            .strokeBorder(CarvisColor.line, lineWidth: 1))
    }

    @ViewBuilder
    private var feedbackSection: some View {
        if let existing = feedback.existing {
            CarvisCard(title: "Your report: \(existing.kind.title)", detail: existing.comment, status: "Submitted", tone: .neutral)
            if case .removeFailed(let problem) = feedback.phase {
                CarvisCard(title: problem.title("Not removed"), detail: problem.message, tone: .negative)
                if problem.isRetryable {
                    Button("Try removing again", action: retryRemove).buttonStyle(.carvisSecondary)
                }
            }
            Button(feedback.phase == .removing ? "Removing…" : "Remove feedback", action: remove)
                .buttonStyle(.carvisSecondary)
                .disabled(feedback.isBusy)
        } else {
            Button(feedback.isBusy ? "Sending…" : "Report an issue", action: report)
                .buttonStyle(.carvisSecondary)
                .disabled(feedback.isBusy)
                .accessibilityHint("Report this answer as incorrect, not useful or missing information")
        }
    }

    private func heading(_ status: AnswerStatus) -> String {
        switch status {
        case .answered: "CARVIS answer"
        case .refused(let reason): reason.title
        }
    }
}

/// The report form (P13) and its outcome (X04). One send per tap; "Try again" only for a retryable failure.
private struct FeedbackSheet: View {
    let model: HistoryDetailModel
    let turn: V1.HistoryTurn
    @Environment(\.dismiss) private var dismiss
    @State private var kind: FeedbackKind?
    @State private var comment = ""

    var body: some View {
        let machine = model.feedbackMachine(for: turn)
        NavigationStack {
            CarvisScreen(simulated: model.simulatedWorkspace) {
                if let existing = machine.existing {
                    CarvisScreenHeader(title: "Feedback sent", subtitle: "Thanks. Your report is linked to this answer.")
                    CarvisCard(title: existing.kind.title, detail: existing.comment, status: "Submitted", tone: .neutral)
                    Button("Back to conversation") { dismiss() }
                        .buttonStyle(.carvisPrimary)
                } else {
                    form(machine)
                }
            }
            .navigationTitle("Report an issue")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(machine.existing == nil ? "Cancel" : "Done") { dismiss() }
                        .disabled(machine.isBusy)
                }
            }
        }
        .interactiveDismissDisabled(machine.isBusy)
    }

    @ViewBuilder
    private func form(_ machine: FeedbackMachine) -> some View {
        CarvisScreenHeader(title: "What was wrong with this answer?")
        ForEach(FeedbackKind.choices, id: \.rawValue) { choice in
            Button {
                kind = choice
            } label: {
                HStack {
                    Text(choice.title)
                    Spacer()
                    if kind == choice { Image(systemName: "checkmark").accessibilityHidden(true) }
                }
            }
            .buttonStyle(.carvisSecondary)
            .accessibilityAddTraits(kind == choice ? [.isButton, .isSelected] : .isButton)
            .disabled(machine.isBusy)
        }
        if model.commentsAllowed {
            TextField("Add a short comment (optional)", text: $comment, axis: .vertical)
                .font(CarvisFont.body)
                .lineLimit(2...5)
                .padding(12)
                .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: CarvisMetrics.buttonRadius, style: .continuous)
                    .strokeBorder(CarvisColor.line, lineWidth: 1))
                .disabled(machine.isBusy)
            Text("\(comment.trimmingCharacters(in: .whitespacesAndNewlines).unicodeScalars.count) of \(FeedbackBody.maxComment) characters")
                .font(CarvisFont.caption)
                .foregroundStyle(CarvisColor.muted)
        } else {
            CarvisCard(title: "Comments are turned off", detail: "You can still send the category.", tone: .neutral)
        }
        Text("Feedback is linked to this answer. It does not change repair evidence.")
            .font(CarvisFont.detail)
            .foregroundStyle(CarvisColor.muted)
        if let problem = machine.problem {
            CarvisCard(title: problem.title("Not sent"), detail: problem.message, tone: .negative)
            if problem.next == .dropComment {
                Button("Remove the comment") {
                    comment = ""
                    model.dismissFeedbackProblem(turnID: turn.id)
                }
                .buttonStyle(.carvisSecondary)
            }
        }
        if machine.canRetry {
            Button("Try again") { Task { await model.retryFeedback(turnID: turn.id) } }
                .buttonStyle(.carvisPrimary)
                .accessibilityHint("Sends the same report again. It is stored once.")
        } else {
            Button(machine.isBusy ? "Sending…" : "Send feedback") {
                guard let kind else { return }
                Task { await model.submitFeedback(turn: turn, kind: kind, comment: model.commentsAllowed ? comment : nil) }
            }
            .buttonStyle(.carvisPrimary)
            .disabled(!canSend(machine))
        }
    }

    private func canSend(_ machine: FeedbackMachine) -> Bool {
        guard let kind, !machine.isBusy else { return false }
        return FeedbackBody(kind: kind, comment: model.commentsAllowed ? comment : nil, commentsAllowed: model.commentsAllowed) != nil
    }
}

/// A failed read: what happened, and "Try again" only when that is safe.
private struct HistoryProblemCard: View {
    let problem: HistoryProblem
    let retry: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: CarvisMetrics.tightGap) {
            CarvisCard(title: "Not loaded", detail: problem.message, tone: .negative)
            if problem.isRetryable {
                Button("Try again", action: retry).buttonStyle(.carvisPrimary)
            }
        }
    }
}
