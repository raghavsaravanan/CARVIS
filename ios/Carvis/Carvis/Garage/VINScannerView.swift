import SwiftUI
import VisionKit

/// Scan the VIN with the iPhone camera (critique R1): VisionKit's live text recognition, on this iPhone only. Each frame's
/// lines go through `VINScanReader`; a VIN with a valid check digit locks at once, any other only after three identical
/// reads. On lock the frame turns green, the success tick plays, and the VIN drops into the field, where the technician
/// still decodes and reviews it before anything is saved. No image is kept or sent.
///
/// Where live text scanning is not available (the simulator, an older iPhone, the camera refused), the same screen says
/// so in one line and offers typing.
struct VINScannerView: View {
    /// The VIN read, handed to the field.
    let found: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var reader = VINScanReader()
    @State private var locked: String?
    @State private var locks = 0

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()
            if live {
                LiveTextScanner { lines in take(lines) }
                    .ignoresSafeArea()
            } else {
                labOrFallbackBackdrop
            }
            chrome
        }
        .carvisPetrolSurface()
        .sensoryFeedback(.success, trigger: locks)
        .onChange(of: locked) { _, vin in
            guard let vin else { return }
            MomentCues.play(.saved)
            Task { @MainActor in
                try? await Task.sleep(for: .seconds(reduceMotion ? 0.4 : 0.8))
                found(vin)
                dismiss()
            }
        }
        #if DEBUG
        .task { await labScan() }
        #endif
    }

    /// Live text scanning works on this iPhone (supported hardware, camera allowed).
    private var live: Bool {
        DataScannerViewController.isSupported && DataScannerViewController.isAvailable
    }

    private func take(_ lines: [String]) {
        guard locked == nil else { return }
        if let vin = reader.read(lines) {
            withAnimation(reduceMotion ? .carvisFade : .carvisStep) { locked = vin }
            locks += 1
        }
    }

    // MARK: Chrome

    private var chrome: some View {
        VStack(spacing: 0) {
            HStack {
                Text("Scan VIN")
                    .font(CarvisFont.heading(20, relativeTo: .title3))
                Spacer()
                Button { dismiss() } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 16, weight: .semibold))
                        .frame(width: 44, height: 44)
                        .background(Color.white.opacity(0.14), in: Circle())
                }
                .accessibilityLabel("Close")
                .accessibilityIdentifier("vinScanClose")
            }
            .padding(.horizontal, CarvisMetrics.inset)
            .padding(.top, 8)
            Spacer()
            reticle
            Spacer()
            VStack(spacing: 14) {
                if available {
                    Label(locked == nil ? "Windshield corner or door jamb" : "VIN read", systemImage: locked == nil ? "viewfinder" : "checkmark.circle.fill")
                        .font(CarvisFont.ui(15, weight: .medium, relativeTo: .subheadline))
                        .contentTransition(.opacity)
                } else {
                    Label(unavailableReason, systemImage: "camera.badge.ellipsis")
                        .font(CarvisFont.ui(15, weight: .medium, relativeTo: .subheadline))
                        .multilineTextAlignment(.center)
                }
                Button { dismiss() } label: {
                    Label("Type it instead", systemImage: CarvisIcon.keyboard)
                        .font(CarvisFont.ui(15, weight: .semibold, relativeTo: .subheadline))
                        .padding(.horizontal, 18)
                        .frame(minHeight: 48)
                        .background(Color.white.opacity(available ? 0.14 : 1), in: Capsule())
                        .foregroundStyle(available ? CarvisColor.onVoice : CarvisColor.petrol)
                }
                .accessibilityIdentifier("vinScanType")
            }
            .padding(.bottom, 24)
        }
        .foregroundStyle(CarvisColor.onVoice)
    }

    /// The window the VIN sits in: four corner marks, green once read, with the candidate under it in mono.
    private var reticle: some View {
        VStack(spacing: 16) {
            ZStack {
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .fill(Color.black.opacity(available ? 0.001 : 0.25))
                CornerMarks()
                    .stroke(locked == nil ? CarvisColor.onVoice : CarvisColor.green,
                            style: StrokeStyle(lineWidth: 4, lineCap: .round, lineJoin: .round))
                    .animation(.carvisStatus, value: locked)
                if !available {
                    Image(systemName: "camera")
                        .font(.system(size: 30, weight: .light))
                        .opacity(0.6)
                }
            }
            .frame(height: 96)
            .scaleEffect(locked != nil && !reduceMotion ? 1.03 : 1)
            .animation(.carvisRelease, value: locked)
            Text(locked ?? " ")
                .font(CarvisFont.value(20, relativeTo: .title3))
                .tracking(1.5)
                .lineLimit(1)
                .minimumScaleFactor(0.6)
                .foregroundStyle(locked == nil ? CarvisColor.onVoice.opacity(0.7) : CarvisColor.onVoice)
                .contentTransition(.opacity)
                .accessibilityLabel(locked.map { "VIN read, \($0)" } ?? "")
        }
        .padding(.horizontal, 28)
    }

    private var unavailableReason: String {
        if !DataScannerViewController.isSupported { return "Scanning needs an iPhone camera with Live Text" }
        return "Camera not allowed · Settings › CARVIS"
    }

    /// True when the live scanner (or, in the Design Lab, its stand-in) is running.
    private var available: Bool {
        #if DEBUG
        if LabScreens.scanSimulated { return true }
        #endif
        return live
    }

    @ViewBuilder
    private var labOrFallbackBackdrop: some View {
        #if DEBUG
        if LabScreens.scanSimulated {
            // The Design Lab's stand-in for the camera feed: a dim plate with the VIN printed on it.
            LinearGradient(colors: [Color(white: 0.16), Color(white: 0.08)], startPoint: .top, endPoint: .bottom)
                .overlay {
                    Text("SMLAB9Z807X6W5V4U")
                        .font(.system(size: 21, weight: .semibold, design: .monospaced))
                        .foregroundStyle(Color(white: 0.75))
                        .padding(.horizontal, 14).padding(.vertical, 10)
                        .background(Color(white: 0.22), in: RoundedRectangle(cornerRadius: 6))
                        .rotationEffect(.degrees(-2))
                        .offset(y: -22)
                }
                .ignoresSafeArea()
        } else {
            CarvisColor.petrol.ignoresSafeArea()
        }
        #else
        CarvisColor.petrol.ignoresSafeArea()
        #endif
    }

    #if DEBUG
    /// `-CARVISLabScan YES`: plays a scan on the stand-in plate through the real reader (two noisy reads, then a clean one).
    private func labScan() async {
        guard LabScreens.scanSimulated else { return }
        let frames = [["SMLAB9Z8O7X6W5V4"], ["VIN SMLAB9Z8D7X6W5V4U"], ["VIN: SMLAB9Z8O7X6W5V4U"]]
        try? await Task.sleep(for: .seconds(1.2))
        for frame in frames {
            take(frame)
            try? await Task.sleep(for: .seconds(0.7))
        }
    }
    #endif
}

/// Four rounded corner brackets of a scanning window.
private struct CornerMarks: Shape {
    func path(in rect: CGRect) -> Path {
        let arm: CGFloat = 26
        var path = Path()
        for corner in [(rect.minX, rect.minY, 1.0, 1.0), (rect.maxX, rect.minY, -1.0, 1.0),
                       (rect.minX, rect.maxY, 1.0, -1.0), (rect.maxX, rect.maxY, -1.0, -1.0)] {
            let (x, y, dx, dy) = corner
            path.move(to: CGPoint(x: x, y: y + arm * dy))
            path.addLine(to: CGPoint(x: x, y: y))
            path.addLine(to: CGPoint(x: x + arm * dx, y: y))
        }
        return path
    }
}

/// VisionKit's live text scanner; reports every frame's recognised lines.
private struct LiveTextScanner: UIViewControllerRepresentable {
    let lines: ([String]) -> Void

    func makeUIViewController(context: Context) -> DataScannerViewController {
        let scanner = DataScannerViewController(recognizedDataTypes: [.text()], qualityLevel: .accurate,
                                                recognizesMultipleItems: true, isHighFrameRateTrackingEnabled: false,
                                                isPinchToZoomEnabled: true, isGuidanceEnabled: false,
                                                isHighlightingEnabled: false)
        scanner.delegate = context.coordinator
        try? scanner.startScanning()
        return scanner
    }

    func updateUIViewController(_ scanner: DataScannerViewController, context: Context) {
        context.coordinator.lines = lines
    }

    static func dismantleUIViewController(_ scanner: DataScannerViewController, coordinator: Coordinator) {
        scanner.stopScanning()
    }

    func makeCoordinator() -> Coordinator { Coordinator(lines: lines) }

    final class Coordinator: NSObject, DataScannerViewControllerDelegate {
        var lines: ([String]) -> Void

        init(lines: @escaping ([String]) -> Void) { self.lines = lines }

        func dataScanner(_ scanner: DataScannerViewController, didUpdate updatedItems: [RecognizedItem],
                         allItems: [RecognizedItem]) {
            report(allItems)
        }

        func dataScanner(_ scanner: DataScannerViewController, didAdd addedItems: [RecognizedItem],
                         allItems: [RecognizedItem]) {
            report(allItems)
        }

        private func report(_ items: [RecognizedItem]) {
            let text = items.compactMap { item -> String? in
                if case .text(let text) = item { return text.transcript }
                return nil
            }
            if !text.isEmpty { lines(text) }
        }
    }
}
