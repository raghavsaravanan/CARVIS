import AVFoundation
import SwiftUI

/// T02 · Enable Bay Mode (Figma 50:62): what Bay Mode does with the microphone, the current audio route,
/// and the opt-in for this shift. "Not now" leaves it off.
struct BayModeSetupSheet: View {
    @Environment(BayModeController.self) private var bay
    @Environment(\.dismiss) private var dismiss
    var simulated = false
    @State private var enabling = false

    var body: some View {
        let supported = Self.supported
        CarvisScreen(simulated: simulated) {
            // The dial previews the state Bay Mode puts it in: standby, breathing, waiting for "Hey CARVIS".
            CarvisDial(state: enabling ? .activating : .standby, tint: CarvisColor.petrol, size: 150, opensFrom: enabling ? .standby : nil)
                .frame(maxWidth: .infinity)
                .padding(.vertical, CarvisSpace.s)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 6) {
                Text("Bay Mode")
                    .font(CarvisFont.heading(30, relativeTo: .largeTitle))
                    .foregroundStyle(CarvisColor.text)
                    .accessibilityAddTraits(.isHeader)
                Text("Say \u{201C}Hey CARVIS\u{201D} with your hands full, for this shift.")
                    .font(CarvisType.body)
                    .foregroundStyle(CarvisColor.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            VStack(spacing: 0) {
                CarvisRow(icon: "ear", title: "Listens on this iPhone",
                          detail: "The wake word is detected on the device. No ambient audio is stored.")
                CarvisRow(icon: "headphones", title: Self.routeDescription,
                          status: supported ? "Ready" : "On-device speech recognition isn't available on this iPhone",
                          tone: supported ? .positive : .negative)
                CarvisRow(icon: "hand.raised", title: "You stay in control", detail: "Pause or end the shift at any time.",
                          divider: false)
            }
            Button {
                enable()
            } label: {
                Label("Turn on for this shift", systemImage: "ear.fill")
            }
            .buttonStyle(.carvisPrimary)
            .disabled(!supported || enabling)
            .accessibilityIdentifier("bayModeEnable")
            Button("Not now") { dismiss() }
                .buttonStyle(.carvisQuiet)
                .frame(maxWidth: .infinity)
            #if DEBUG
            // Developer tooling stays out of sight unless asked for (`-CARVISDeveloper YES`).
            if UserDefaults.standard.bool(forKey: "CARVISDeveloper") {
                NavigationLink("Developer: wake feasibility harness") { WakeFeasibilityView() }
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
                    .frame(maxWidth: .infinity, minHeight: 44)
            }
            #endif
        }
        .navigationBarTitleDisplayMode(.inline)
        #if DEBUG
        .task {
            guard UserDefaults.standard.bool(forKey: "CARVISLabEnable") else { return }
            try? await Task.sleep(for: .seconds(2.4))
            enable()
        }
        #endif
    }

    /// The dial blooms once, with the activation cue, then the sheet closes onto standby.
    private func enable() {
        guard !enabling else { return }
        withAnimation(.carvisCard) { enabling = true }
        MomentCues.play(.activation)
        Task { @MainActor in
            try? await Task.sleep(for: .seconds(0.7))
            bay.enable()
            dismiss()
        }
    }

    private static var supported: Bool {
        #if DEBUG
        if LabBay.isActive { return true }
        #endif
        return BayWakeListener.onDeviceSupported
    }

    /// The output route iOS is using now; the microphone follows it once Bay Mode starts.
    private static var routeDescription: String {
        let outputs = AVAudioSession.sharedInstance().currentRoute.outputs.map(\.portType)
        if outputs.contains(where: { [.bluetoothHFP, .bluetoothA2DP, .bluetoothLE].contains($0) }) {
            return "Bluetooth headset connected"
        }
        if outputs.contains(.headphones) || outputs.contains(.usbAudio) { return "Wired headset connected" }
        return "iPhone microphone and speaker"
    }
}

/// Bay Mode on the Workspace home (Figma T01 50:48 and 50:51 when off, T03 50:122 in standby and
/// activating, T12 50:746 when paused). The state comes from `BayModeController` only.
struct BayModeWorkspaceSection: View {
    @Environment(BayModeController.self) private var bay
    var simulated = false
    @State private var showSetup = false

    var body: some View {
        Group {
            switch bay.state {
            case .off:
                CarvisCard(title: "Bay Mode is off", detail: "Enable hands-free activation for this shift.")
                Button("Enable Bay Mode") { showSetup = true }
                    .buttonStyle(.carvisPrimary)
                    .accessibilityIdentifier("bayModeOpenSetup")
            case .standby, .activating:
                standby
            case .inCall:
                CarvisCard(title: "Bay Mode on", detail: "In a call. Bay Mode listens again when the call ends.",
                           status: "Microphone with the call", tone: .neutral)
            case .waiting, .paused:
                paused
            }
        }
        .navigationDestination(isPresented: $showSetup) {
            BayModeSetupSheet(simulated: simulated).environment(bay)
        }
    }

    /// T03 · Standby.
    private var standby: some View {
        let state = bay.machine.dialState ?? .standby
        return VStack(spacing: CarvisMetrics.gap) {
            Text(statusLine)
                .font(CarvisFont.detail)
                .foregroundStyle(CarvisColor.muted)
                .frame(maxWidth: .infinity, alignment: .leading)
            CarvisDial(state: state, tint: CarvisColor.petrol, size: 190)
                .frame(height: 210)
                .accessibilityHidden(true)
            Text(state == .activating ? "Activating" : "Say \u{201C}Hey CARVIS\u{201D}")
                .font(CarvisFont.sectionTitle)
                .foregroundStyle(CarvisColor.text)
                .multilineTextAlignment(.center)
            Text(state == .activating ? "Connecting to CARVIS" : "Listening locally for the wake word")
                .font(CarvisFont.ui(14, relativeTo: .subheadline))
                .foregroundStyle(CarvisColor.muted)
                .multilineTextAlignment(.center)
            if state == .activating {
                Button("Cancel", action: bay.cancel)
                    .buttonStyle(.carvisSecondary)
            } else {
                Button("Start call", action: bay.startCall)
                    .buttonStyle(.carvisPrimary)
                    .accessibilityIdentifier("bayModeStartCall")
                Button("Pause Bay Mode", action: bay.pause)
                    .buttonStyle(.carvisSecondary)
                    .accessibilityIdentifier("bayModePause")
            }
        }
        .accessibilityElement(children: .contain)
    }

    /// T12 · Off duty (paused), and waiting for a call to release the audio.
    private var paused: some View {
        let detail = bay.machine.dialState?.detail ?? "Microphone off"
        return VStack(alignment: .leading, spacing: CarvisMetrics.gap) {
            VStack(alignment: .leading, spacing: 6) {
                Text(bay.state == .waiting ? "Bay Mode waiting" : "Bay Mode paused")
                    .font(CarvisFont.sectionTitle)
                    .foregroundStyle(CarvisColor.text)
                    .accessibilityAddTraits(.isHeader)
                Text(detail)
                    .font(CarvisFont.detail)
                    .foregroundStyle(CarvisColor.muted)
            }
            CarvisDial(state: .paused(detail), tint: CarvisColor.petrol, size: 170)
                .frame(maxWidth: .infinity)
                .frame(height: 190)
                .accessibilityHidden(true)
            CarvisCard(title: "Your job context is saved",
                       detail: "Resume when you\u{2019}re ready. No audio captured while paused.")
            if bay.state != .waiting {
                Button("Resume Bay Mode", action: bay.resume)
                    .buttonStyle(.carvisPrimary)
                    .accessibilityIdentifier("bayModeResume")
            }
            Button("End shift", action: bay.disable)
                .buttonStyle(.carvisSecondary)
                .accessibilityIdentifier("bayModeEndShift")
        }
    }

    private var statusLine: String {
        "Bay Mode on · " + (bay.inputDescription ?? "Starting the microphone")
    }
}
