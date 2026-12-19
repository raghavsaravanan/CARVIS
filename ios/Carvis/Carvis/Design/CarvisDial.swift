import SwiftUI

/// The signature CARVIS dial: the organic radial artwork with the wordmark at its centre.
/// Its motion comes from `DialState` alone (and the real audio level while listening or speaking);
/// with Reduce Motion it is drawn still. It is decorative: the state title next to it carries the meaning.
struct CarvisDial: View {
    let state: DialState
    /// The real input or output level, 0...1, when the voice transport reports one; nil otherwise.
    /// Without it the rays do not pretend to follow speech.
    var audioLevel: Double?
    var tint: Color = CarvisColor.text
    var size: CGFloat = CarvisMetrics.dial

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var changedAt = Date()
    /// Per-frame smoothing state; a plain reference so drawing a frame never invalidates the view.
    @State private var smoother = LevelSmoother()

    private var motion: DialMotion { state.motion.resolved(reduceMotion: reduceMotion) }

    var body: some View {
        TimelineView(.animation(minimumInterval: 1 / 60, paused: motion == .still)) { timeline in
            let now = timeline.date
            Canvas { context, canvas in
                draw(in: &context, size: canvas, at: now)
            }
        }
        .frame(width: size, height: size)
        .overlay {
            Image("CarvisWordmark")
                .resizable()
                .renderingMode(.template)
                .scaledToFit()
                .frame(width: size * 0.52)
                .foregroundStyle(tint)
        }
        .onChange(of: state) { _, _ in
            changedAt = Date()
            if state.motion != .audio { smoother.reset() }
        }
        .accessibilityHidden(true)
    }

    private func draw(in context: inout GraphicsContext, size canvas: CGSize, at now: Date) {
        let scale = min(canvas.width, canvas.height) / DialGeometry.box
        let center = CGPoint(x: canvas.width / 2, y: canvas.height / 2)
        let since = now.timeIntervalSince(changedAt)
        let t = now.timeIntervalSinceReferenceDate
        let level = currentLevel(at: now)

        var radial = 1.0   // whole-dial scale
        switch motion {
        case .breathing:
            radial = 1 + 0.025 * sin(2 * .pi * t / DialMotion.breathPeriod)
        case .expanding:
            radial = 0.9 + 0.1 * eased(since / DialMotion.radialDuration)
        case .contracting:
            radial = 1 - 0.1 * eased(since / DialMotion.radialDuration)
        default:
            break
        }

        let sweep = (t / DialMotion.sweepPeriod).truncatingRemainder(dividingBy: 1) * 360
        for (index, ray) in DialGeometry.rays.enumerated() {
            let degrees = Double(index) * DialGeometry.stepDegrees
            var length = ray.outer - DialGeometry.inner
            var opacity = ray.opacity
            switch motion {
            case .audio:
                // Each ray moves on its own phase so the ring reads as organic, scaled by the real level.
                let wobble = 0.5 + 0.5 * sin(t * 6 + Double(index) * 1.7)
                length *= 0.8 + 0.45 * level * wobble
            case .sequential:
                let distance = abs(((degrees - sweep + 540).truncatingRemainder(dividingBy: 360)) - 180)
                let near = max(0, 1 - distance / 40)
                opacity = min(1, ray.opacity * (0.55 + 0.6 * near))
            default:
                break
            }
            let inner = DialGeometry.inner * radial * scale
            let outer = (DialGeometry.inner + length) * radial * scale
            let angle = degrees * .pi / 180
            var path = Path()
            path.move(to: CGPoint(x: center.x + cos(angle) * inner, y: center.y + sin(angle) * inner))
            path.addLine(to: CGPoint(x: center.x + cos(angle) * outer, y: center.y + sin(angle) * outer))
            context.stroke(path, with: .color(tint.opacity(opacity)),
                           style: StrokeStyle(lineWidth: DialGeometry.strokeWidth * scale, lineCap: .butt))
        }
    }

    private func currentLevel(at now: Date) -> Double {
        guard motion == .audio else { return 0 }
        return smoother.level(towards: audioLevel ?? 0, at: now)
    }

    private func eased(_ progress: Double) -> Double {
        let p = min(max(progress, 0), 1)
        return 1 - pow(1 - p, 3)
    }
}

/// Advances the attack/release envelope towards the reported level, one frame at a time.
private final class LevelSmoother {
    private var envelope = AudioEnvelope()
    private var lastFrame: Date?

    func level(towards target: Double, at now: Date) -> Double {
        let elapsed = lastFrame.map { now.timeIntervalSince($0) } ?? 0
        lastFrame = now
        return envelope.update(target: target, elapsed: elapsed)
    }

    func reset() {
        envelope.reset()
        lastFrame = nil
    }
}

#Preview("Dial states") {
    ScrollView {
        VStack(spacing: 24) {
            ForEach([DialState.ready, .standby, .checking], id: \.title) { state in
                CarvisDial(state: state, size: 180)
            }
            CarvisDial(state: .listening, audioLevel: 0.6, tint: CarvisColor.onVoice, size: 180)
                .padding()
                .background(CarvisColor.petrol)
        }
    }
    .background(CarvisColor.background)
}
