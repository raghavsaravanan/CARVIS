import SwiftUI
import UIKit

/// The signature CARVIS dial: the organic radial artwork (Figma 52:249) with the wordmark at its
/// centre. Each state is a pose (`DialPose`) and the dial morphs continuously from whatever it is
/// showing into the next pose; it never cuts. Listening follows the technician's voice, speaking
/// follows playback, checking shows its thought process as segments that lock.
/// Drawing happens in one Canvas inside a TimelineView: no layout work per frame, every display
/// refresh on ProMotion. With Reduce Motion each state is a distinct still pose.
/// It is decorative: the state title next to it carries the meaning.
struct CarvisDial: View {
    let state: DialState
    /// The real input or output level, 0...1, when the voice transport reports one; nil otherwise.
    /// Without it the rays do not pretend to follow speech.
    var audioLevel: Double?
    var tint: Color = CarvisColor.text
    var size: CGFloat = CarvisMetrics.dial
    /// Evidence steps while checking; the ring splits into one segment per step.
    var thinking: DialThinking?
    /// A per-frame level, read at draw time without invalidating the view (the Design Lab's
    /// simulated voices). Takes precedence over `audioLevel`.
    var levelSource: ((Date) -> Double)?
    /// Begins as if it had been showing this state and morphs into `state` on appear
    /// (the Design Lab opens from the resting launch mark into the call).
    var opensFrom: DialState?
    /// A small glyph (the Call tab, the mini call bar): no wordmark, every fourth ray, strokes kept legible.
    var glyph = false
    /// A soft disc behind the wordmark, for depth on paper (the hero). Nil draws none.
    var disc: Color?
    /// A spoken question is final and CARVIS has not replied: a searching comet over the real state, with no
    /// segments (a call reports no evidence steps) and no change of title.
    var pondering = false

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    /// Per-frame state; a plain reference so drawing a frame never invalidates the view.
    @State private var animator = DialAnimator()
    @State private var drawing = true
    @State private var settleGeneration = 0

    var body: some View {
        TimelineView(.animation(paused: !drawing)) { timeline in
            let now = timeline.date
            Canvas { context, canvas in
                animator.draw(in: &context, size: canvas, at: now, level: rawLevel(at: now))
            }
        }
        // The canvas overscans the dial's box, so bars that reach out and the sonar ring are never clipped.
        .frame(width: size * DialAnimator.overscan, height: size * DialAnimator.overscan)
        .frame(width: size, height: size)
        .background {
            if let disc, !glyph {
                Circle().fill(disc).frame(width: size * 0.56, height: size * 0.56)
            }
        }
        .overlay {
            if !glyph {
            Image("CarvisWordmark")
                .resizable()
                .renderingMode(.template)
                .scaledToFit()
                .frame(width: size * 0.52)
                .foregroundStyle(tint)
                .opacity(state == .ending ? 0.55 : 1)
                .animation(.easeOut(duration: DialMotion.radialDuration), value: state == .ending)
            }
        }
        .onAppear {
            animator.still = reduceMotion
            if glyph {
                animator.rayStride = 4
                animator.minimumStroke = 1.5
            }
            let opening = opensFrom.map { DialTransition.between($0, state, reduceMotion: reduceMotion) }
            animator.begin(pose: target, tint: tint, thinking: thinking,
                           from: opensFrom.map { DialPose.pose(for: $0, reduceMotion: reduceMotion) }, transition: opening)
            settle(after: opening?.duration ?? 0)
        }
        .onChange(of: state) { old, new in
            let transition = DialTransition.between(old, new, reduceMotion: reduceMotion)
            animator.retarget(to: target, transition: transition)
            if case .error = new, !reduceMotion { animator.flinch() }
            settle(after: transition.duration)
        }
        .onChange(of: reduceMotion) { _, new in
            animator.still = new
            animator.retarget(to: target, transition: .morph)
            settle(after: DialTransition.morph.duration)
        }
        .onChange(of: tint) { _, new in
            animator.retint(new)
            settle(after: DialTransition.morph.duration)
        }
        .onChange(of: pondering) { _, _ in
            animator.retarget(to: target, transition: .morph)
            settle(after: DialTransition.morph.duration)
        }
        .onChange(of: thinking) { _, new in
            animator.think(new)
            settle(after: 1)
        }
        .accessibilityHidden(true)
    }

    private var target: DialPose {
        var pose = DialPose.pose(for: state, reduceMotion: reduceMotion)
        if pondering { pose = pose.pondering(reduceMotion: reduceMotion) }
        return pose
    }

    private func rawLevel(at now: Date) -> Double {
        if let levelSource { return levelSource(now) }
        return audioLevel ?? 0
    }

    /// Keeps frames running while anything moves; stops them once a static pose has landed.
    private func settle(after seconds: Double) {
        drawing = true
        settleGeneration += 1
        let generation = settleGeneration
        guard target.isStatic else { return }
        Task { @MainActor in
            try? await Task.sleep(for: .seconds(seconds + 0.8))
            if generation == settleGeneration && target.isStatic { drawing = false }
        }
    }
}

/// Blends poses and tints over time and draws one frame. Lives in `@State` as a reference.
final class DialAnimator {
    private var from = DialPose()
    private var to = DialPose()
    private var transition = DialTransition.morph
    private var changedAt = Date.distantPast
    private var tintFrom = RGBA.white
    private var tintTo = RGBA.white
    private var tintChangedAt = Date.distantPast
    private var thinking: DialThinking?
    private var lockedAt: [Date?] = []
    private var completedAt: Date?
    private var voice = VoiceAnalyzer()
    private var bars = DialBars(count: 0)
    private var bursts: [DialBurst] = []
    private var lastFrame: Date?
    /// Reduce Motion: bars sit exactly on their targets, no springs.
    var still = false
    /// Glyph sizes draw every `rayStride`-th ray with strokes at least `minimumStroke` points wide.
    var rayStride = 1
    var minimumStroke: Double = 0
    private let epoch = Date()
    /// The canvas is this much larger than the dial's box (`CarvisDial` lets it overflow its frame).
    static let overscan: Double = 1.4

    /// Entering an error: the bars at the wedge's edges jolt and settle, once.
    func flinch() {
        let center = Int(((DialField.fractureCenter + 360).truncatingRemainder(dividingBy: 360)) / DialGeometry.stepDegrees)
        let edge = Int(DialField.fractureHalfWidth / DialGeometry.stepDegrees) + 1
        bars.kick(at: (center - edge + 100) % 100, width: 3, speed: 90)
        bars.kick(at: (center + edge) % 100, width: 3, speed: 90)
    }

    func begin(pose: DialPose, tint: Color, thinking: DialThinking?, from start: DialPose?, transition opening: DialTransition?) {
        let now = Date()
        to = pose
        from = start ?? pose
        transition = opening ?? .morph
        changedAt = start == nil ? .distantPast : now
        tintFrom = RGBA(tint)
        tintTo = tintFrom
        think(thinking)
    }

    func retarget(to pose: DialPose, transition: DialTransition) {
        let now = Date()
        from = currentPose(at: now)
        to = pose
        self.transition = transition
        changedAt = now
    }

    func retint(_ tint: Color) {
        let now = Date()
        tintFrom = currentTint(at: now)
        tintTo = RGBA(tint)
        tintChangedAt = now
    }

    func think(_ new: DialThinking?) {
        let now = Date()
        guard let new else {
            thinking = nil
            lockedAt = []
            completedAt = nil
            return
        }
        if thinking?.steps != new.steps || (thinking?.resolved ?? 0) > new.resolved {
            lockedAt = Array(repeating: nil, count: new.steps)
            completedAt = nil
        }
        for segment in 0..<min(new.resolved, lockedAt.count) where lockedAt[segment] == nil {
            lockedAt[segment] = now
        }
        if new.isComplete && completedAt == nil { completedAt = now }
        thinking = new
    }

    private func currentPose(at now: Date) -> DialPose {
        let progress = transition.progress(now.timeIntervalSince(changedAt))
        var pose = DialPose.mix(from, to, progress)
        pose.scale *= transition.scale(atProgress: progress)
        return pose
    }

    private func currentTint(at now: Date) -> RGBA {
        RGBA.mix(tintFrom, tintTo, DialTransition.morph.progress(now.timeIntervalSince(tintChangedAt)))
    }

    func draw(in context: inout GraphicsContext, size canvas: CGSize, at now: Date, level raw: Double) {
        let pose = currentPose(at: now)
        let tint = currentTint(at: now)
        let elapsed = lastFrame.map { now.timeIntervalSince($0) } ?? 0
        lastFrame = now
        let t = now.timeIntervalSince(epoch)
        let gain = pose.listen + pose.speak
        let onset = voice.update(level: gain > 0.01 ? raw : 0, elapsed: elapsed, time: t)
        let bands = voice.bands
        if let onset, gain > 0.05, !still {
            let n = voice.onsets
            bursts.append(DialBurst(start: t, center: Int(DialNoise.hash(n &* 977) * Double(DialGeometry.rays.count)),
                                    strength: onset * min(gain, 1), direction: pose.speak >= pose.listen ? 1 : -1))
        }
        bursts.removeAll { t - $0.start > DialBurst.lifetime }

        let scale = min(canvas.width, canvas.height) / (DialGeometry.box * Self.overscan)
        let center = CGPoint(x: canvas.width / 2, y: canvas.height / 2)
        let completeAge = completedAt.map { now.timeIntervalSince($0) }
        let rotation = DialField.rotation(pose: pose, time: t) * .pi / 180
        let thinking = self.thinking ?? (pose.scan > 0 || pose.segments > 0 ? DialThinking(steps: 1, resolved: 0) : nil)
        let ages = lockedAt.map { $0.map { now.timeIntervalSince($0) } }

        // Where every bar wants to be, then the springs: each bar follows with its own lag.
        let count = DialGeometry.rays.count
        var rests = [Double](repeating: 0, count: count)
        var targets = [Double](repeating: 0, count: count)
        var opacities = [Double](repeating: 0, count: count)
        for index in 0..<count {
            let target = DialField.target(index: index, pose: pose, time: t, voice: bands, thinking: thinking,
                                          lockAges: ages, bursts: bursts)
            rests[index] = target.rest
            targets[index] = target.length
            opacities[index] = target.opacity
        }
        if still || bars.count != count {
            if bars.count != count { bars = DialBars(lengths: targets) }
            bars.settle(on: targets)
        } else {
            if let onset, gain > 0.05 {
                // A syllable onset bursts a region of bars; coupling ripples it outwards and it settles.
                // The burst's centre gets a velocity punch; the wavefront carries the rest.
                let middle = bursts.last?.center ?? 0
                bars.kick(at: middle, width: 3, speed: 120 * onset * min(gain, 1))
            }
            bars.step(towards: targets, elapsed: elapsed)
        }

        // A soft halo that swells with the voice; standby's aura breathes with the dial.
        if pose.glow > 0.01 || pose.aura > 0.01 {
            let radius = 114 * scale * pose.scale
            let breathing = pose.breath > 0 && pose.breathPeriod > 0 ? 0.72 + 0.28 * sin(2 * .pi * t / pose.breathPeriod) : 1
            let strength = pose.glow * (0.04 + 0.16 * bands.sustain) + pose.aura * breathing
            let gradient = Gradient(stops: [
                .init(color: tint.color(opacity: strength), location: 0.5),
                .init(color: tint.color(opacity: 0), location: 1)
            ])
            context.fill(Path(ellipseIn: CGRect(x: center.x - radius, y: center.y - radius, width: radius * 2, height: radius * 2)),
                         with: .radialGradient(gradient, center: center, startRadius: 0, endRadius: radius))
        }

        // Standby: a thin ring leaves the dial on every breath ("listening for Hey CARVIS").
        if pose.sonar > 0.01 && pose.breathPeriod > 0 {
            for k in 0..<2 {
                let phase = (t / pose.breathPeriod + Double(k) * 0.5).truncatingRemainder(dividingBy: 1)
                let radius = (104 + phase * 46) * scale * pose.scale
                let alpha = pow(1 - phase, 1.6) * 0.42 * pose.sonar * min(phase * 8, 1)
                context.stroke(Path(ellipseIn: CGRect(x: center.x - radius, y: center.y - radius,
                                                      width: radius * 2, height: radius * 2)),
                               with: .color(tint.color(opacity: alpha)), lineWidth: max(1.4 * scale, 0.8))
            }
        }

        // CARVIS's voice leaves echo rings travelling outwards.
        if pose.speak > 0.01 && bands.sustain > 0.02 {
            for k in 0..<2 {
                let phase = (t / 1.1 + Double(k) * 0.5).truncatingRemainder(dividingBy: 1)
                let radius = (DialGeometry.inner + 8 + phase * 40) * scale * pose.scale
                let alpha = (1 - phase) * 0.22 * pose.speak * bands.sustain
                context.stroke(Path(ellipseIn: CGRect(x: center.x - radius, y: center.y - radius,
                                                      width: radius * 2, height: radius * 2)),
                               with: .color(tint.color(opacity: alpha)), lineWidth: 1 * scale)
            }
        }

        // Bars, batched by opacity so a frame is a couple of dozen strokes, not a hundred.
        let buckets = 24
        var paths = [Path](repeating: Path(), count: buckets + 1)
        for index in 0..<count {
            guard index % rayStride == 0 else { continue }
            let length = bars.length[index]
            // A bar brightens as it stretches beyond its rest, so motion reads from a distance.
            let stretch = max(length - rests[index], 0) / max(rests[index], 4)
            let ray = DialField.shape(index: index, pose: pose, length: length, rest: rests[index],
                                      opacity: opacities[index] * (1 + 0.3 * min(stretch, 1.5)), time: t)
            guard ray.opacity > 0.004 else { continue }
            let drawn = rayStride > 1 ? min(0.5 + 0.6 * ray.opacity, 1) : ray.opacity
            let squeeze = DialField.convergence(sinceComplete: completeAge, delay: Double(index) * 0.003)
            let angle = Double(index) * DialGeometry.stepDegrees * .pi / 180 + rotation
            var inner = ray.inner * scale * squeeze
            var outer = ray.outer * scale * squeeze
            if rayStride > 1 {
                // A glyph exaggerates the artwork so it reads at icon size: the ring sits further in, bars are longer.
                let (a, b) = DialMarkShape.glyphBar(inner: ray.inner, outer: ray.outer)
                inner = a * scale * squeeze
                outer = b * scale * squeeze
            }
            let (c, s) = (cos(angle), sin(angle))
            let bucket = min(Int((drawn * Double(buckets)).rounded()), buckets)
            paths[bucket].move(to: CGPoint(x: center.x + c * inner, y: center.y + s * inner))
            paths[bucket].addLine(to: CGPoint(x: center.x + c * outer, y: center.y + s * outer))
        }
        let style = StrokeStyle(lineWidth: max(DialGeometry.strokeWidth * scale, minimumStroke),
                                lineCap: minimumStroke > 0 ? .round : .butt)
        for bucket in 1...buckets where !paths[bucket].isEmpty {
            context.stroke(paths[bucket], with: .color(tint.color(opacity: Double(bucket) / Double(buckets))), style: style)
        }
    }
}

/// A tint resolved to components so it can be blended per frame.
struct RGBA: Equatable {
    var r: Double, g: Double, b: Double, a: Double

    static let white = RGBA(r: 1, g: 1, b: 1, a: 1)

    init(r: Double, g: Double, b: Double, a: Double) {
        self.r = r; self.g = g; self.b = b; self.a = a
    }

    init(_ color: Color) {
        var r: CGFloat = 1, g: CGFloat = 1, b: CGFloat = 1, a: CGFloat = 1
        UIColor(color).getRed(&r, green: &g, blue: &b, alpha: &a)
        self.init(r: r, g: g, b: b, a: a)
    }

    static func mix(_ x: RGBA, _ y: RGBA, _ t: Double) -> RGBA {
        RGBA(r: x.r + (y.r - x.r) * t, g: x.g + (y.g - x.g) * t, b: x.b + (y.b - x.b) * t, a: x.a + (y.a - x.a) * t)
    }

    func color(opacity: Double) -> Color {
        Color(.sRGB, red: r, green: g, blue: b, opacity: a * min(max(opacity, 0), 1))
    }
}

#Preview("Dial states") {
    ScrollView {
        VStack(spacing: 24) {
            ForEach([DialState.ready, .standby, .paused(nil), .unavailable(nil)], id: \.title) { state in
                CarvisDial(state: state, size: 180)
            }
            CarvisDial(state: .checking, tint: CarvisColor.onVoice, size: 180, thinking: DialThinking(steps: 3, resolved: 1))
                .padding()
                .background(CarvisColor.petrol)
            CarvisDial(state: .listening, audioLevel: 0.6, tint: CarvisColor.onVoice, size: 180)
                .padding()
                .background(CarvisColor.petrol)
        }
    }
    .background(CarvisColor.background)
}
