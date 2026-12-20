import SwiftUI

// Answer pieces shared by the Call stage and History (contract P07–P09, P11, X03): the simulated tag, a cited
// source's row and the source screen. The typed questions themselves live on the Call stage (`CallView`), drawn as
// the same card objects as a spoken question (`CallCards.swift`).

/// "Simulated data · Not for repair" on a synthetic answer, refusal or source: a small neutral tag, the object's own
/// marking where the contract asks for one (roadmap 15: every synthetic answer, refusal and job record).
struct SimulatedTag: View {
    var text = "Simulated data · Not for repair"
    /// "Simulated · Not for repair", for a card's corner.
    var compact = false
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        // One line at standard sizes; at accessibility sizes it wraps inside the margins instead of widening its card.
        let wraps = typeSize.isAccessibilitySize
        Label(compact ? "Simulated · Not for repair" : text, systemImage: "flask")
            .labelStyle(TagLabel())
            .font(CarvisFont.ui(11, weight: .semibold, relativeTo: .caption2))
            .foregroundStyle(CarvisColor.muted)
            .lineLimit(wraps ? 3 : 1)
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(CarvisColor.surface2, in: RoundedRectangle(cornerRadius: wraps ? 10 : 20, style: .continuous))
            .fixedSize(horizontal: !wraps, vertical: true)
            .accessibilityLabel("Simulated data, not for repair")
    }

    private struct TagLabel: LabelStyle {
        func makeBody(configuration: Configuration) -> some View {
            HStack(spacing: 4) {
                configuration.icon.font(.system(size: 9, weight: .bold))
                configuration.title
            }
        }
    }
}

/// A cited source: a book glyph, its title (or number when the server sent none), where in it, and a chevron. An
/// open row; put it in a NavigationLink with `.buttonStyle(.carvisRow)`.
struct EvidenceRow: View {
    let evidence: V1.Evidence
    let simulated: Bool
    var divider = true

    var body: some View {
        HStack(alignment: .center, spacing: 12) {
            Image(systemName: "book.closed.fill")
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(CarvisColor.petrol)
                .frame(width: 34, height: 34)
                .background(CarvisColor.surface2, in: Circle())
            VStack(alignment: .leading, spacing: 2) {
                Text(EvidenceLocator.headline(evidence))
                    .font(CarvisFont.ui(15, weight: .semibold, relativeTo: .subheadline))
                    .foregroundStyle(CarvisColor.text)
                    .lineLimit(2)
                if let detail = EvidenceLocator.detail(evidence) {
                    Text(detail)
                        .font(CarvisFont.ui(13, weight: .medium, relativeTo: .footnote))
                        .foregroundStyle(CarvisColor.muted)
                        .lineLimit(1)
                }
            }
            Spacer(minLength: 6)
            Image(systemName: CarvisIcon.chevron)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(CarvisColor.muted.opacity(0.7))
                .accessibilityHidden(true)
        }
        .padding(.vertical, 11)
        .frame(maxWidth: .infinity, minHeight: 56, alignment: .leading)
        .contentShape(Rectangle())
        .overlay(alignment: .bottom) {
            if divider { Rectangle().fill(CarvisColor.line.opacity(0.6)).frame(height: 0.5).padding(.leading, 46) }
        }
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

/// A source row's two lines: the section when there is one ("Wheels"), then the page and the book; otherwise the
/// book's title, then where in it. Only what the server sent. Two rows from the same book then read apart at a glance.
enum EvidenceLocator {
    static func headline(_ evidence: V1.Evidence) -> String {
        evidence.section ?? evidence.title ?? "Source \(evidence.ordinal)"
    }

    static func detail(_ evidence: V1.Evidence) -> String? {
        let parts: [String]
        if evidence.section != nil {
            parts = [evidence.page.map { "Page \($0)" }, evidence.title].compactMap { $0 }
        } else {
            parts = [evidence.page.map { "Page \($0)" }, evidence.publisher].compactMap { $0 }
        }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }
}

struct SourceRoute: Hashable {
    let evidence: V1.Evidence
    let simulated: Bool
}

/// Source details (P08, X03), pushed from an answer: the book, where in it, and its review status, each field only when
/// the server sent it. No excerpt text exists to show.
struct SourceDetailView: View {
    let evidence: V1.Evidence
    let simulated: Bool
    @State private var shown = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        CarvisScreen(simulated: simulated) {
            VStack(alignment: .leading, spacing: CarvisSpace.m) {
                ZStack {
                    Circle().fill(CarvisColor.surface2)
                    Image(systemName: "book.closed.fill")
                        .font(.system(size: 26, weight: .semibold))
                        .foregroundStyle(CarvisColor.petrol)
                        .symbolEffect(.bounce, options: .nonRepeating, value: shown)
                }
                .frame(width: 64, height: 64)
                .scaleEffect(shown || reduceMotion ? 1 : 0.7)
                .opacity(shown ? 1 : 0)
                .accessibilityHidden(true)
                CarvisScreenHeader(title: evidence.title ?? "Source \(evidence.ordinal)", subtitle: byline)
                CarvisStatusChip(text: statusText, icon: isSimulated ? "flask" : "eye.slash", tone: .neutral)
            }
            .carvisArrival(0)
            if let page = evidence.page {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text("Page")
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.muted)
                    Text(String(page))
                        .font(CarvisFont.value(44, relativeTo: .largeTitle))
                }
                .padding(.top, CarvisSpace.xs)
                .accessibilityElement(children: .combine)
                .carvisArrival(1)
            }
            VStack(spacing: 0) {
                let rows = rows
                ForEach(Array(rows.enumerated()), id: \.offset) { index, row in
                    CarvisRow(icon: row.icon, title: row.value, detail: row.label, divider: index < rows.count - 1)
                        .carvisArrival(index + 2)
                }
            }
            if evidence.title == nil && evidence.publisher == nil && evidence.page == nil {
                CarvisStateView(kind: .unavailable, title: "No details for this source",
                                message: "The server sent none for this version.", icon: CarvisIcon.source)
            }
        }
        .navigationTitle("Source")
        .navigationBarTitleDisplayMode(.inline)
        .onAppear {
            withAnimation(reduceMotion ? .carvisFade : .carvisStep.delay(0.08)) { shown = true }
        }
    }

    private var isSimulated: Bool { simulated || evidence.status == .simulated }

    /// "Simulated source · Not for repair" or "Review status not shown": never "verified".
    private var statusText: String { EvidenceStatusText.text(evidence.status, simulated: simulated) }

    private var byline: String? {
        let parts = [evidence.publisher, evidence.revision.map { "Revision \($0)" }].compactMap { $0 }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    private struct Row { let icon: String; let label: String; let value: String }

    private var rows: [Row] {
        var rows: [Row] = []
        if let section = evidence.section { rows.append(Row(icon: "list.bullet.indent", label: "Section", value: section)) }
        if let table = evidence.table { rows.append(Row(icon: "tablecells", label: "Table", value: table)) }
        if let conditions = evidence.conditions, !conditions.isEmpty {
            rows.append(Row(icon: "info.circle", label: conditions.count == 1 ? "Condition" : "Conditions",
                            value: conditions.joined(separator: "\n")))
        }
        rows.append(Row(icon: "number", label: "Cited record version", value: "Version \(evidence.version)"))
        return rows
    }
}
