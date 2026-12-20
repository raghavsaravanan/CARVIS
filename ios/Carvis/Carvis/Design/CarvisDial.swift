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
        .frame(width: size, height: size)
        .overlay {
            Image("CarvisWordmark")
                .resizable()
                .renderingMode(.template)
                .scaledToFit()
                .frame(width: size * 0.52)
                .foregroundStyle(tint)
                .opacity(state == .ending ? 0.55 : 1)
                .animation(.easeOut(duration: DialMotion.radialDuration), value: state == .ending)
        }
        .onAppear {
            let opening = opensFrom.map { DialTransition.between($0, state, reduceMotion: reduceMotion) }
            animator.begin(pose: target, tint: tint, thinking: thinking,
                           from: opensFrom.map { DialPose.pose(for: $0, reduceMotion: reduceMotion) }, transition: opening)
            settle(after: opening?.duration ?? 0)
        }
        .onChange(of: state) { old, new in
            let transition = DialTransition.between(old, new, reduceMotion: reduceMotion)
            animator.retarget(to: target, transition: transition)
            settle(after: transition.duration)
        }
        .onChange(of: reduceMotion) { _, _ in
            animator.retarget(to: target, transition: .morph)
            settle(after: DialTransition.morph.duration)
        }
        .onChange(of: tint) { _, new in
            animator.retint(new)
            settle(after: DialTransition.morph.duration)
        }
        .onChange(of: thinking) { _, new in
            animator.think(new)
            settle(after: 1)
        }
        .accessibilityHidden(true)
    }

    private var target: DialPose { DialPose.pose(for: state, reduceMotion: reduceMotion) }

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
            try? await Task.sleep(for: .seconds(seconds + 0.15))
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
    private var envelope = AudioEnvelope()
    private var lastFrame: Date?
    private let epoch = Date()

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
        let voiced = max(pose.listen, pose.speak)
        let level = envelope.update(target: voiced > 0.01 ? raw : 0, elapsed: elapsed)
        let t = now.timeIntervalSince(epoch)

        let scale = min(canvas.width, canvas.height) / DialGeometry.box
        let center = CGPoint(x: canvas.width / 2, y: canvas.height / 2)
        let squeeze = DialField.convergence(sinceComplete: completedAt.map { now.timeIntervalSince($0) })
        let rotation = DialField.rotation(pose: pose, time: t) * .pi / 180
        let thinking = self.thinking ?? (pose.scan > 0 || pose.segments > 0 ? DialThinking(steps: 1, resolved: 0) : nil)
        let ages = lockedAt.map { $0.map { now.timeIntervalSince($0) } }

        // A soft halo that swells with the voice.
        if pose.glow > 0.01 {
            let radius = 114 * scale * pose.scale
            let strength = pose.glow * (0.04 + 0.16 * level)
            let gradient = Gradient(stops: [
                .init(color: tint.color(opacity: strength), location: 0.5),
                .init(color: tint.color(opacity: 0), location: 1)
            ])
            context.fill(Path(ellipseIn: CGRect(x: center.x - radius, y: center.y - radius, width: radius * 2, height: radius * 2)),
                         with: .radialGradient(gradient, center: center, startRadius: 0, endRadius: radius))
        }

        // CARVIS's voice leaves echo rings travelling outwards.
        if pose.speak > 0.01 && level > 0.02 {
            for k in 0..<2 {
                let phase = (t / 1.1 + Double(k) * 0.5).truncatingRemainder(dividingBy: 1)
                let radius = (DialGeometry.inner + 8 + phase * 40) * scale * pose.scale
                let alpha = (1 - phase) * 0.22 * pose.speak * level
                context.stroke(Path(ellipseIn: CGRect(x: center.x - radius, y: center.y - radius,
                                                      width: radius * 2, height: radius * 2)),
                               with: .color(tint.color(opacity: alpha)), lineWidth: 1 * scale)
            }
        }

        // Rays, batched by opacity so a frame is a couple of dozen strokes, not a hundred.
        let buckets = 24
        var paths = [Path](repeating: Path(), count: buckets + 1)
        for index in DialGeometry.rays.indices {
            let ray = DialField.sample(index: index, pose: pose, time: t, level: level, thinking: thinking, lockAges: ages)
            guard ray.opacity > 0.004 else { continue }
            let angle = Double(index) * DialGeometry.stepDegrees * .pi / 180 + rotation
            let inner = ray.inner * scale * squeeze
            let outer = ray.outer * scale * squeeze
            let (c, s) = (cos(angle), sin(angle))
            let bucket = min(Int((ray.opacity * Double(buckets)).rounded()), buckets)
            paths[bucket].move(to: CGPoint(x: center.x + c * inner, y: center.y + s * inner))
            paths[bucket].addLine(to: CGPoint(x: center.x + c * outer, y: center.y + s * outer))
        }
        let style = StrokeStyle(lineWidth: DialGeometry.strokeWidth * scale, lineCap: .butt)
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
