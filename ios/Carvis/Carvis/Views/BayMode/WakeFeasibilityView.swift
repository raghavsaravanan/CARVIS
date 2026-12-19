import SwiftUI
import UIKit

/// Developer screen for the wake-word feasibility run (docs/ios/bay-mode-run-sheet.md). Reached only from
/// a DEBUG-build link on the Bay Mode setup sheet. Results stay on the phone; "Copy summary" copies the
/// measurements and the event log, which contain no audio and no transcript.
struct WakeFeasibilityView: View {
    @Environment(BayModeController.self) private var bay
    @State private var harness = WakeFeasibilityHarness()
    @State private var copied = false

    var body: some View {
        let results = harness.results
        CarvisScreen {
            CarvisScreenHeader(title: "Wake feasibility",
                               subtitle: "Developer harness · On-device recognition only · Nothing leaves this iPhone")
            if bay.isOn {
                CarvisCard(title: "Bay Mode is on",
                           detail: "Turn it off first, so only the harness uses the microphone.",
                           status: "Required", tone: .warning)
                Button("Turn off Bay Mode", action: bay.disable)
                    .buttonStyle(.carvisSecondary)
            } else {
                runControls
            }
            if let error = harness.lastError {
                CarvisCard(title: "Microphone", detail: error, status: "Not listening", tone: .negative)
            }
            if harness.mode == .guided {
                guidedPrompt
            }
            metric("False wakes per hour",
                   value: "\(results.falseWakes) in \(minutes(results.soakSeconds))",
                   threshold: "at most 1 per hour", verdict: results.falseWakeVerdict)
            metric("Missed wakes",
                   value: "\(results.trials.filter { !$0 }.count) of \(results.trials.count)",
                   threshold: "at most 10 %", verdict: results.missedVerdict)
            metric("Wake to listening (p90)",
                   value: seconds(WakeFeasibilityResults.p90(bay.wakeToListeningSamples))
                       + " · local detection " + seconds(WakeFeasibilityResults.p90(results.detectionSeconds)),
                   threshold: "at most 1.5 s", verdict: latencyVerdict)
            metric("Battery drain",
                   value: results.batteryPercentPerHour.map { String(format: "%.1f %% per hour", $0) } ?? "not measured",
                   threshold: "at most 8 % per hour in standby", verdict: results.batteryVerdict)
            metric("Route-change recovery",
                   value: "\(results.routeRecoveries.count) of \(results.routeChanges) recovered",
                   threshold: "every change recovers", verdict: results.routeVerdict)
            marks
            Button(copied ? "Copied" : "Copy summary") {
                UIPasteboard.general.string = harness.summary(wakeToListening: bay.wakeToListeningSamples)
                copied = true
            }
            .buttonStyle(.carvisSecondary)
            .accessibilityHint("Copies measurements and timestamped events. No audio or transcript exists to copy.")
            events
        }
        .navigationTitle("Wake feasibility")
        .onDisappear { harness.stop() }   // never leaves a microphone running behind the screen
    }

    // MARK: Parts

    @ViewBuilder
    private var runControls: some View {
        if let mode = harness.mode {
            CarvisCard(title: mode == .soak ? "Soak running" : "Guided run",
                       detail: mode == .soak
                           ? "Work normally and do not say the phrase. Every wake counts as false."
                           : "Say \u{201C}Hey CARVIS\u{201D} when prompted.",
                       status: harness.listening ? "Listening on \(harness.input)" : "Not listening",
                       tone: harness.listening ? .positive : .negative)
            Button("Stop", action: harness.stop)
                .buttonStyle(.carvisPrimary)
        } else {
            Button("Start false-wake soak") { Task { await harness.start(.soak) } }
                .buttonStyle(.carvisPrimary)
            Button("Start guided run (\(WakeThresholds.minTrials) wakes)") { Task { await harness.start(.guided) } }
                .buttonStyle(.carvisSecondary)
            if harness.startedAt != nil {
                Button("Clear results", role: .destructive, action: harness.reset)
                    .buttonStyle(.carvisSecondary)
            }
        }
    }

    private var guidedPrompt: some View {
        let prompting = harness.guided.promptedAt != nil
        return Text(prompting ? "Say \u{201C}Hey CARVIS\u{201D} now (\(harness.guided.currentTrial) of \(harness.guided.trialCount))"
                              : "Wait…")
            .font(CarvisFont.sectionTitle)
            .foregroundStyle(prompting ? CarvisColor.green : CarvisColor.muted)
            .frame(maxWidth: .infinity, alignment: .center)
            .accessibilityAddTraits(.updatesFrequently)
    }

    private func metric(_ title: String, value: String, threshold: String, verdict: FeasibilityVerdict) -> some View {
        CarvisCard(title: title,
                   detail: "\(value)\n\(WakeThresholds.label): \(threshold)",
                   status: verdict.label,
                   tone: verdict == .pass ? .positive : verdict == .fail ? .negative : .neutral)
    }

    private var latencyVerdict: FeasibilityVerdict {
        var results = harness.results
        results.wakeToListeningSeconds = bay.wakeToListeningSamples
        return results.latencyVerdict
    }

    /// Conditions and events the phone cannot see by itself (run sheet rows).
    private var marks: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Mark a condition")
                .font(CarvisFont.cardTitle)
                .foregroundStyle(CarvisColor.text)
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 150), spacing: 8)], spacing: 8) {
                ForEach(FeasibilityMark.allCases) { mark in
                    Button(mark.title) { harness.mark(mark) }
                        .font(CarvisFont.detail)
                        .foregroundStyle(CarvisColor.text)
                        .frame(maxWidth: .infinity, minHeight: 44)
                        .background(CarvisColor.surface2, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .disabled(!harness.isRunning)
                }
            }
        }
    }

    private var events: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Events")
                .font(CarvisFont.cardTitle)
                .foregroundStyle(CarvisColor.text)
            ForEach(Array(harness.results.events.suffix(40).reversed().enumerated()), id: \.offset) { _, event in
                Text("\(FeasibilityEventKind.format(event.at)) s  \(event.kind.text)")
                    .font(CarvisFont.value(12, relativeTo: .caption))
                    .foregroundStyle(CarvisColor.muted)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func minutes(_ value: Double) -> String { String(format: "%.0f min", value / 60) }
    private func seconds(_ value: Double?) -> String { value.map { String(format: "%.2f s", $0) } ?? "not measured" }
}
