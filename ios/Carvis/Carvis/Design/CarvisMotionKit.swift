import SwiftUI

// App-wide motion primitives (design system v2), built only from `Choreography` numbers, like the call's
// `CallMotion.swift`. Every primitive has a Reduce Motion variant: movement becomes a short cross-fade.

extension Animation {
    static var carvisList: Animation { .carvis(Choreography.list) }
    static var carvisPush: Animation { .carvis(Choreography.push) }
    static var carvisNumber: Animation { .carvis(Choreography.number) }
    static var carvisStatus: Animation { .carvis(Choreography.status) }
    static var carvisTab: Animation { .carvis(Choreography.tab) }
    static var carvisMiniBar: Animation { .carvis(Choreography.miniBar) }
    static var carvisPress: Animation { .carvis(Choreography.press) }
    static var carvisRelease: Animation { .carvis(Choreography.release) }
    /// Reduce Motion's replacement for every movement: a short fade.
    static var carvisFade: Animation { .easeOut(duration: 0.2) }
}

// MARK: List arrival

/// Fades and lifts a row into place the first time it appears; `index` staggers a list (capped, so long lists never
/// trickle). Reduce Motion: a fade only.
private struct ListArrival: ViewModifier {
    let index: Int
    @State private var shown = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func body(content: Content) -> some View {
        content
            .opacity(shown ? 1 : 0)
            .offset(y: shown || reduceMotion ? 0 : Choreography.listRise)
            .onAppear {
                guard !shown else { return }
                let animation = reduceMotion ? Animation.carvisFade : .carvisList
                withAnimation(animation.delay(Choreography.listDelay(index))) { shown = true }
            }
    }
}

extension View {
    /// A list item arriving: rise and fade, staggered by `index`.
    func carvisArrival(_ index: Int = 0) -> some View {
        modifier(ListArrival(index: index))
    }
}

// MARK: Push and pop inside a screen

private struct PushOffset: ViewModifier {
    let x: Double
    let opacity: Double

    func body(content: Content) -> some View {
        content.offset(x: x).opacity(opacity)
    }
}

extension AnyTransition {
    /// Content handing over like a navigation push: the new one slides in from the trailing edge, the old one leaves
    /// towards the leading edge. `forward: false` is the pop. Reduce Motion: opacity.
    static func carvisPush(forward: Bool = true, reduceMotion: Bool = false) -> AnyTransition {
        guard !reduceMotion else { return .opacity }
        let distance = Choreography.pushDistance
        return .asymmetric(
            insertion: .modifier(active: PushOffset(x: forward ? distance : -distance, opacity: 0),
                                 identity: PushOffset(x: 0, opacity: 1)),
            removal: .modifier(active: PushOffset(x: forward ? -distance : distance, opacity: 0),
                               identity: PushOffset(x: 0, opacity: 1)))
    }

    /// Rises from below and settles; for things that arrive (a banner, the mini call bar). Reduce Motion: opacity.
    static func carvisRise(reduceMotion: Bool = false) -> AnyTransition {
        reduceMotion ? .opacity : .move(edge: .bottom).combined(with: .opacity)
    }
}

// MARK: Rolling numbers

/// A number that rolls to each new value (counts, countdowns). The first value shows at once; Reduce Motion swaps
/// digits without the roll.
struct CarvisRollingNumber: View {
    let value: Int
    var font: Font = CarvisType.numeral(17, relativeTo: .body)
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Text(value.formatted())
            .font(font)
            .monospacedDigit()
            .contentTransition(reduceMotion ? .opacity : .numericText(value: Double(value)))
            .animation(reduceMotion ? .carvisFade : .carvisNumber, value: value)
    }
}

// MARK: Animated status change

extension View {
    /// Animates a status change in place: text and symbols swap with the status spring; Reduce Motion fades.
    func carvisStatusChange<V: Equatable>(_ value: V) -> some View {
        modifier(StatusChange(value: value))
    }
}

private struct StatusChange<V: Equatable>: ViewModifier {
    let value: V
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func body(content: Content) -> some View {
        content
            .contentTransition(reduceMotion ? .opacity : .interpolate)
            .animation(reduceMotion ? .carvisFade : .carvisStatus, value: value)
    }
}

// MARK: Skeleton shimmer

/// A soft highlight sweeping across placeholder shapes while something loads. Reduce Motion: the placeholders hold
/// still at a calm, mid tone.
private struct Shimmer: ViewModifier {
    let active: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func body(content: Content) -> some View {
        if active && !reduceMotion {
            content
                .overlay {
                    TimelineView(.animation) { timeline in
                        let phase = timeline.date.timeIntervalSinceReferenceDate
                            .truncatingRemainder(dividingBy: Choreography.shimmerPeriod) / Choreography.shimmerPeriod
                        GeometryReader { geometry in
                            let width = geometry.size.width
                            LinearGradient(colors: [.clear, .white.opacity(0.55), .clear],
                                           startPoint: .leading, endPoint: .trailing)
                                .frame(width: width * 0.6)
                                .offset(x: -width * 0.6 + (width * 1.6) * phase)
                        }
                    }
                    .mask(content)
                    .allowsHitTesting(false)
                }
        } else {
            content
        }
    }
}

extension View {
    /// The loading shimmer over skeleton shapes.
    func carvisShimmer(_ active: Bool = true) -> some View {
        modifier(Shimmer(active: active))
    }
}

// MARK: Matched geometry, row to detail

extension View {
    /// The row a detail screen grows out of (iOS 18 zoom navigation; older systems slide). The system's zoom already
    /// honours Reduce Motion by cross-fading.
    func carvisZoomSource(id: some Hashable, in namespace: Namespace.ID) -> some View {
        zoomSource(id: "\(id)", in: namespace)
    }

    /// The detail screen that grows out of `carvisZoomSource` with the same `id`.
    func carvisZoomDestination(id: some Hashable, in namespace: Namespace.ID) -> some View {
        zoomDestination(id: "\(id)", in: namespace)
    }
}
