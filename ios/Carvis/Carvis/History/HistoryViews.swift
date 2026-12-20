import SwiftUI

/// The History tab (contract J-07, P10, P11, P13, E06, E07, X04; Figma "04 · History, evidence and account"): the caller's
/// own conversations in the selected workspace, grouped by day, each row the question that opened it. A conversation
/// replays as the same cards the Call stage showed: the value, the reply verbatim, its sources and the caller's report.
/// A turn whose text is no longer held shows neutral copy, never an error.
struct HistoryView: View {
    let store: HistoryStore
    var openCall: () -> Void = {}
    @State private var search = ""
    @State private var path = NavigationPath()

    var body: some View {
        NavigationStack(path: $path) {
            CarvisScreen(simulated: store.simulatedWorkspace) {
                CarvisScreenHeader(title: "History")
                    .padding(.top, 12)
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
        #if DEBUG
        .task {
            guard ["history-detail", "history-source"].contains(LabScreens.screen ?? "") else { return }
            for _ in 0..<50 where store.list.items.isEmpty { try? await Task.sleep(for: .milliseconds(100)) }
            try? await Task.sleep(for: .seconds(UserDefaults.standard.object(forKey: "CARVISLabOpenDelay") == nil ? 0.6
                                                : UserDefaults.standard.double(forKey: "CARVISLabOpenDelay")))
            if let first = store.list.items.first { path.append(first) }
        }
        #endif
    }

    @ViewBuilder
    private var content: some View {
        let list = store.list
        if let problem = list.problem, list.items.isEmpty {
            // One state, never "Not loaded" over "No conversations yet".
            HistoryProblemState(problem: problem) { Task { await store.reload() } }
        } else if !list.loaded {
            CarvisSkeleton(rows: 4, label: "Loading your history")
        } else if list.items.isEmpty {
            CarvisStateView(kind: .empty, title: "No conversations yet",
                            message: "Ask CARVIS something. Every answer and its sources are kept here, for you only.",
                            icon: CarvisIcon.talk, actionTitle: "Ask CARVIS", actionIcon: CarvisIcon.talk, action: openCall)
        } else {
            if let problem = list.problem {
                HistoryNotice(text: problem.message, retry: problem.isRetryable ? { Task { await store.reload() } } : nil)
            }
            if list.items.count > 6 {
                HStack(spacing: 10) {
                    Image(systemName: "magnifyingglass").foregroundStyle(CarvisColor.muted)
                    TextField("Find a question or vehicle", text: $search)
                        .font(CarvisType.body)
                        .textInputAutocapitalization(.never)
                }
                .carvisField(focused: false)
                .accessibilityHint("Filters the conversations loaded on this screen by vehicle or question")
            }
            let shown = list.filtered(search)
            if shown.isEmpty {
                Text("No loaded conversation matches.")
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
            }
            ForEach(Array(list.sections(shown).enumerated()), id: \.element.day) { index, section in
                CarvisSectionHeader(title: Self.dayTitle(section.day))
                    .padding(.top, index == 0 ? 0 : CarvisSpace.xs)
                VStack(spacing: 0) {
                    ForEach(Array(section.items.enumerated()), id: \.element.id) { row, item in
                        NavigationLink(value: item) {
                            HistoryRow(item: item, recall: store.recalled[item.id], divider: row < section.items.count - 1)
                        }
                        .buttonStyle(.carvisRow)
                        .carvisArrival(row)
                    }
                }
            }
            if list.nextCursor != nil {
                Button(list.loading ? "Loading…" : "Earlier conversations") { Task { await store.loadMore() } }
                    .buttonStyle(.carvisQuiet)
                    .disabled(!list.canLoadMore)
            }
        }
    }

    static func dayTitle(_ day: Date?) -> String {
        guard let day else { return "Date not available" }
        if Calendar.current.isDateInToday(day) { return "Today" }
        if Calendar.current.isDateInYesterday(day) { return "Yesterday" }
        return day.formatted(.dateTime.weekday(.wide).day().month(.abbreviated))
    }
}

/// A conversation in the list (P10): the question that opened it, the vehicle and time under it; once opened, the
/// first answer's value in mono and its source count.
private struct HistoryRow: View {
    let item: V1.ConversationSummary
    var recall: HistoryRecall?
    var divider = true
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        HStack(alignment: .center, spacing: CarvisSpace.m) {
            // The outcome, once known; a conversation otherwise (the Dial mark means "talk", not "a past talk").
            Image(systemName: recall?.refused == true ? "questionmark.bubble"
                  : recall?.value != nil ? "checkmark.seal" : CarvisIcon.conversation)
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(CarvisColor.petrol)
                .frame(width: 36, height: 36)
                .background(CarvisColor.accentSoft, in: Circle())
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 4) {
                Text(verbatim: HistoryText.preview(item))
                    .font(CarvisType.headline)
                    .foregroundStyle(item.preview == nil ? CarvisColor.muted : CarvisColor.text)
                    .lineLimit(typeSize.isAccessibilitySize ? 4 : 2)
                    .fixedSize(horizontal: false, vertical: true)
                Text(detailLine)
                    .font(CarvisType.caption)
                    .foregroundStyle(CarvisColor.muted)
                    .lineLimit(2)
                if let recall, recall.value != nil || recall.sources > 0 {
                    HStack(spacing: 8) {
                        if let value = recall.value {
                            Text(value)
                                .font(CarvisFont.value(15, relativeTo: .subheadline))
                                .foregroundStyle(CarvisColor.text)
                        }
                        if recall.sources > 0 {
                            Label(recall.sources == 1 ? "1 source" : "\(recall.sources) sources", systemImage: "book.closed")
                                .font(CarvisFont.ui(12, weight: .semibold, relativeTo: .caption))
                                .foregroundStyle(CarvisColor.muted)
                                .padding(.horizontal, 8)
                                .frame(minHeight: 22)
                                .background(CarvisColor.surface2, in: Capsule())
                        }
                    }
                    .padding(.top, 2)
                    .transition(.carvisText)
                }
            }
            Spacer(minLength: 0)
            Image(systemName: "chevron.right")
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(CarvisColor.muted.opacity(0.7))
                .accessibilityHidden(true)
        }
        .padding(.vertical, 12)
        .frame(maxWidth: .infinity, minHeight: 64, alignment: .leading)
        .contentShape(Rectangle())
        .overlay(alignment: .bottom) {
            if divider { Rectangle().fill(CarvisColor.line.opacity(0.7)).frame(height: 0.5).padding(.leading, 52) }
        }
        .animation(.carvisStatus, value: recall)
        .accessibilityElement(children: .combine)
        .accessibilityHint("Opens the conversation")
    }

    private var detailLine: String {
        var parts = [item.vehicle.title]
        if let date = V1.date(item.lastActivityAt) { parts.append(date.formatted(date: .omitted, time: .shortened)) }
        if item.turnCount > 1 { parts.append("\(item.turnCount) questions") }
        if item.isOpen { parts.append("Open") }
        return parts.joined(separator: " · ")
    }
}

/// Holds one detail model for the pushed screen, so view updates never replace it.
private struct ConversationHistoryView: View {
    let summary: V1.ConversationSummary
    let store: HistoryStore
    @State private var model: HistoryDetailModel?
    @State private var source: SourceRoute?

    var body: some View {
        Group {
            if let model {
                ConversationHistoryScreen(summary: summary, model: model)
                    .onChange(of: model.machine.turns.map(\.id), initial: true) { _, _ in
                        store.remember(summary.id, turns: model.machine.turns.map(\.turn))
                        #if DEBUG
                        // `-CARVISLabScreen history-source` opens the first source, for the source detail screenshot.
                        if let turn = model.machine.turns.first(where: { !$0.turn.evidence.isEmpty })?.turn,
                           LabScreens.wants("history-source") {
                            source = SourceRoute(evidence: turn.evidence[0], simulated: turn.simulated)
                        }
                        #endif
                    }
                    .navigationDestination(item: $source) { route in
                        SourceDetailView(evidence: route.evidence, simulated: route.simulated)
                    }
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

/// One conversation (P11), replayed: the vehicle snapshot it was asked about, then each turn as the Call stage showed
/// it, the value revealed again, the reply verbatim, its sources, and the caller's report under it.
private struct ConversationHistoryScreen: View {
    let summary: V1.ConversationSummary
    let model: HistoryDetailModel
    @State private var reporting: V1.HistoryTurn?
    @State private var removing: V1.HistoryTurn?

    var body: some View {
        let machine = model.machine
        CarvisScreen(simulated: model.simulatedWorkspace) {
            VStack(alignment: .leading, spacing: 6) {
                Label(machine.detail?.vehicle.title ?? summary.vehicle.title, systemImage: "car.side.fill")
                    .font(CarvisFont.ui(15, weight: .semibold, relativeTo: .subheadline))
                    .foregroundStyle(CarvisColor.text)
                Text(subtitle)
                    .font(CarvisType.caption)
                    .foregroundStyle(CarvisColor.muted)
            }
            .accessibilityElement(children: .combine)
            .carvisArrival(0)
            if let problem = machine.problem {
                if problem.next == .gone {
                    CarvisUnavailableView(title: "Conversation not available", message: problem.message)
                } else if machine.detail == nil {
                    HistoryProblemState(problem: problem) { Task { await model.reload() } }
                } else {
                    HistoryNotice(text: problem.message, retry: problem.isRetryable ? { Task { await model.reload() } } : nil)
                }
            }
            if machine.detail == nil && machine.loading {
                CarvisSkeleton(rows: 2, label: "Loading the conversation")
            }
            if machine.detail != nil && machine.turns.isEmpty {
                Text("Nothing was asked in this conversation.")
                    .font(CarvisType.detail)
                    .foregroundStyle(CarvisColor.muted)
            }
            ForEach(Array(machine.turns.enumerated()), id: \.element.id) { index, turn in
                HistoryTurnReplay(turn: turn, feedback: model.feedbackMachine(for: turn),
                                  report: { reporting = turn }, remove: { removing = turn },
                                  retryRemove: { Task { await model.removeFeedback(turn: turn) } })
                    .carvisArrival(index + 1)
            }
            if machine.nextCursor != nil && machine.detail != nil {
                Button(machine.loading ? "Loading…" : "More questions") { Task { await model.loadMore() } }
                    .buttonStyle(.carvisQuiet)
                    .disabled(!machine.canLoadMore)
            }
            if !machine.turns.isEmpty {
                Label("A record of what was said then, not a current check.", systemImage: "clock.arrow.circlepath")
                    .font(CarvisType.caption)
                    .foregroundStyle(CarvisColor.muted)
            }
        }
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await model.reload() }
        .onAppear { Task { await model.appeared() } }
        .onDisappear { model.disappeared() }
        .navigationDestination(isPresented: Binding(get: { reporting != nil }, set: { if !$0 { reporting = nil } })) {
            if let turn = reporting { FeedbackSheet(model: model, turn: turn) }
        }
        .alert("Remove your report?", isPresented: Binding(get: { removing != nil }, set: { if !$0 { removing = nil } }), presenting: removing) { turn in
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
        parts.append("Vehicle as it was then")
        if let ended = HistoryText.endReason(model.machine.detail?.endReason ?? summary.endReason) { parts.append(ended) }
        return parts.joined(separator: " · ")
    }
}

/// One turn, replayed as its Call card (answer or refusal), then the caller's report as one quiet line.
private struct HistoryTurnReplay: View {
    let turn: V1.HistoryTurn
    let feedback: FeedbackMachine
    let report: () -> Void
    let remove: () -> Void
    let retryRemove: () -> Void

    var body: some View {
        let t = turn.turn
        let stage = CallFeed.recorded(t, status: HistoryText.status(t))
        VStack(alignment: .leading, spacing: 10) {
            if !t.textAvailable || (stage.isAnswer && t.answerText == nil) {
                unavailable(stage)
            } else if case .refused(let reason) = stage.status {
                StageRefusalCard(turn: stage, reason: reason, fill: CarvisColor.surface)
            } else {
                StageAnswerCard(turn: stage, fill: CarvisColor.surface)
            }
            feedbackLine
        }
    }

    private func unavailable(_ stage: StageTurn) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(verbatim: stage.question.isEmpty
                 ? (stage.textAvailable ? HistoryText.questionUnavailable : HistoryText.textUnavailable) : stage.question)
                .font(CarvisType.headline)
                .foregroundStyle(stage.question.isEmpty ? CarvisColor.muted : CarvisColor.text)
            Label(HistoryText.textUnavailableDetail, systemImage: "text.badge.xmark")
                .font(CarvisType.detail)
                .foregroundStyle(CarvisColor.muted)
            ForEach(Array(stage.evidence.enumerated()), id: \.element.id) { index, evidence in
                NavigationLink(value: SourceRoute(evidence: evidence, simulated: stage.simulated)) {
                    EvidenceRow(evidence: evidence, simulated: stage.simulated, divider: index < stage.evidence.count - 1)
                }
                .buttonStyle(.carvisRow)
            }
        }
        .padding(18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(CarvisColor.surface, in: RoundedRectangle(cornerRadius: CarvisRadius.panel, style: .continuous))
    }

    @ViewBuilder
    private var feedbackLine: some View {
        if let existing = feedback.existing {
            HStack(spacing: 8) {
                Label("You reported: \(existing.kind.title)", systemImage: "flag.fill")
                    .font(CarvisType.caption)
                    .foregroundStyle(CarvisColor.muted)
                Spacer(minLength: 4)
                Button(feedback.phase == .removing ? "Removing…" : "Remove", action: remove)
                    .font(CarvisFont.ui(13, weight: .semibold, relativeTo: .footnote))
                    .foregroundStyle(CarvisColor.petrol)
                    .frame(minHeight: 44)
                    .disabled(feedback.isBusy)
            }
            .padding(.horizontal, 4)
            if case .removeFailed(let problem) = feedback.phase {
                HistoryNotice(text: "\(problem.title("Not removed")). \(problem.message)",
                              retry: problem.isRetryable ? retryRemove : nil)
            }
        } else {
            Button(action: report) {
                Label(feedback.isBusy ? "Sending…" : "Report an issue", systemImage: "flag")
                    .font(CarvisFont.ui(13, weight: .semibold, relativeTo: .footnote))
                    .foregroundStyle(CarvisColor.muted)
                    .frame(minHeight: 44)
                    .padding(.horizontal, 4)
            }
            .buttonStyle(.carvisObject)
            .disabled(feedback.isBusy)
            .accessibilityHint("Report this answer as incorrect, not useful or missing information")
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
    @FocusState private var commentFocused: Bool

    var body: some View {
        let machine = model.feedbackMachine(for: turn)
        CarvisScreen(simulated: model.simulatedWorkspace) {
            if let existing = machine.existing {
                CarvisMoment(title: "Feedback sent", detail: "Linked to this answer", symbol: "flag")
                    .padding(.top, CarvisSpace.l)
                CarvisRowGroup {
                    CarvisRow(icon: icon(existing.kind), title: existing.kind.title, detail: existing.comment, divider: false)
                }
                Button { dismiss() } label: { Label("Done", systemImage: "checkmark") }
                    .buttonStyle(.carvisPrimary)
            } else {
                form(machine)
            }
        }
        .animation(.carvisCard, value: machine.existing != nil)
        .navigationBarTitleDisplayMode(.inline)
        // Leaving while a report is being sent would hide its result.
        .navigationBarBackButtonHidden(machine.isBusy)
    }

    private func icon(_ kind: FeedbackKind) -> String {
        switch kind {
        case .incorrect: "xmark.circle"
        case .unhelpful: "hand.thumbsdown"
        case .missing: "questionmark.circle"
        case .other: "flag"
        }
    }

    @ViewBuilder
    private func form(_ machine: FeedbackMachine) -> some View {
        FlowHeading(title: "What was wrong?", context: "Report an issue")
        CarvisRowGroup {
            ForEach(Array(FeedbackKind.choices.enumerated()), id: \.element.rawValue) { index, choice in
                Button { withAnimation(.carvisStatus) { kind = choice } } label: {
                    CarvisRow(icon: icon(choice), title: choice.title, accessory: .selected(kind == choice),
                              divider: index < FeedbackKind.choices.count - 1)
                }
                .buttonStyle(.carvisRow)
                .disabled(machine.isBusy)
            }
        }
        .sensoryFeedback(.selection, trigger: kind)
        if model.commentsAllowed {
            CarvisTextArea(placeholder: "Add a short comment (optional)", text: $comment, limit: FeedbackBody.maxComment,
                           minLines: 2, focus: $commentFocused)
                .disabled(machine.isBusy)
        } else {
            CarvisRow(icon: "text.bubble", title: "Comments are off", detail: "You can still send the category.", divider: false)
        }
        Label("Linked to this answer. It changes no repair evidence.", systemImage: "link")
            .font(CarvisType.detail)
            .foregroundStyle(CarvisColor.muted)
        if let problem = machine.problem {
            CarvisNotice(kind: .error, message: "\(problem.title("Not sent")). \(problem.message)",
                         actionTitle: problem.next == .dropComment ? "Remove the comment" : nil,
                         action: problem.next == .dropComment ? {
                             comment = ""
                             model.dismissFeedbackProblem(turnID: turn.id)
                         } : nil)
        }
        if machine.canRetry {
            Button { Task { await model.retryFeedback(turnID: turn.id) } } label: {
                Label("Try again", systemImage: CarvisIcon.retry)
            }
            .buttonStyle(.carvisPrimary)
            .accessibilityHint("Sends the same report again. It is stored once.")
        } else {
            Button {
                guard let kind else { return }
                commentFocused = false
                Task { await model.submitFeedback(turn: turn, kind: kind, comment: model.commentsAllowed ? comment : nil) }
            } label: {
                Label(machine.isBusy ? "Sending…" : "Send feedback", systemImage: "paperplane")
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

/// A failed first read: offline or an error, as one state with "Try again" only when that is safe.
private struct HistoryProblemState: View {
    let problem: HistoryProblem
    let retry: () -> Void

    var body: some View {
        let offline = problem.message.contains("offline")
        CarvisStateView(kind: offline ? .offline : .error,
                        // One title, and the message without it again (Y4).
                        title: offline ? "Offline" : "History not loaded",
                        message: offline ? "Your conversations will show when you're connected." : HistoryProblemText.detail(problem.message),
                        actionTitle: problem.isRetryable ? "Try again" : nil,
                        action: problem.isRetryable ? retry : nil)
    }
}

/// The problem's message without a lead that only repeats the title ("History could not be loaded: …").
enum HistoryProblemText {
    static func detail(_ message: String) -> String? {
        let lead = "History could not be loaded"
        guard message.hasPrefix(lead) else { return message }
        let rest = message.dropFirst(lead.count).drop { ":.· ".contains($0) }
        guard let first = rest.first else { return nil }
        return first.uppercased() + rest.dropFirst()
    }
}

/// A failed read over content already shown: one quiet line with a retry.
private struct HistoryNotice: View {
    let text: String
    var retry: (() -> Void)?

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "wifi.exclamationmark").foregroundStyle(CarvisColor.muted).accessibilityHidden(true)
            Text(text).font(CarvisType.detail).foregroundStyle(CarvisColor.text).fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 4)
            if let retry {
                Button("Retry", action: retry)
                    .font(CarvisFont.ui(14, weight: .semibold, relativeTo: .subheadline))
                    .foregroundStyle(CarvisColor.petrol)
                    .frame(minHeight: 44)
            }
        }
        .padding(.horizontal, 14)
        .background(CarvisColor.surface2, in: RoundedRectangle(cornerRadius: CarvisRadius.small, style: .continuous))
        .accessibilityElement(children: .combine)
    }
}
