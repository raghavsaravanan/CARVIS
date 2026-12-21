import SwiftUI

/// A spoken turn's warning state on its card and in History (ADR-0013 §4; the owner's rules of 2026-12-20): partial
/// ("Not read to the end", unresolved), read aloud but not acknowledged, or acknowledged. Acknowledging is the explicit
/// tap here, once the warning was reached (partial or played); playback never acknowledges. The server records the
/// state on the turn (VC-4a), so History shows it after a restart. Plain interim UI; the redesigned call screen (VC-6)
/// replaces it with the Figma treatment.
struct WarningStatusView: View {
    let state: WarningState
    /// Also say "Not read to the end" for a partial warning (History, which has no other delivery line).
    var showsDelivery = false
    let acknowledge: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if state == .partial && showsDelivery {
                Text("Not read to the end")
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
            }
            if state == .acknowledged {
                Label("Warning acknowledged", systemImage: "checkmark.circle")
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
            } else {
                Label(title, systemImage: "exclamationmark.triangle.fill")
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.warning)
                if state.canAcknowledge {  // not before the readout reached it: the server refuses that (VC-4a)
                    Button("I've read the warning", action: acknowledge)
                        .buttonStyle(.carvisSecondary)
                        .accessibilityIdentifier("carvisAcknowledgeWarning")
                }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("carvisWarningStatus")
    }

    private var title: String {
        switch state {
        case .partial: "A warning was not heard in full. Read it below. Not acknowledged."
        case .played: "Warning read aloud. Not acknowledged."
        case .generated, .acknowledged: "This answer has a warning. Not acknowledged."
        }
    }
}
