import SwiftUI

/// One continuous Dial between the Home hero and the call stage (critique bold idea 1, the hero-to-stage handoff).
///
/// The hero and the stage each report where their Dial is drawn. A tap on the hero launches a flight: the shell draws
/// one Dial over everything at the hero's frame, a petrol iris opens from it until it covers the paper, the Call tab is
/// selected under the iris (the stage is petrol too, so nothing cuts), and the same Dial flies on into the stage's
/// frame, changing from petrol ink to paper ink as it goes. Both real Dials are hidden while it flies, so there is only
/// ever one. Reduce Motion skips the flight: the tab changes with a fade.
@Observable
@MainActor
final class DialFlight {
    enum Phase: Equatable { case idle, opening, landing }

    private(set) var phase: Phase = .idle
    /// Where the flying Dial is drawn now (global coordinates); animated by the shell.
    private(set) var frame: CGRect = .zero
    /// The iris: centre and diameter (global).
    private(set) var irisCenter: CGPoint = .zero
    private(set) var irisDiameter: CGFloat = 0
    /// Paper ink once the iris has covered the screen.
    private(set) var onPetrol = false
    @ObservationIgnored var heroFrame: CGRect?
    @ObservationIgnored var stageFrame: CGRect?
    @ObservationIgnored var screen: CGRect = UIScreen.main.bounds

    static let irisDuration: Double = 0.42
    static let landDuration: Double = 0.5

    var isFlying: Bool { phase != .idle }

    /// Launches from the hero; `select` switches to the Call tab and starts the call once the iris covers the screen.
    func launch(select: @escaping () -> Void) {
        guard phase == .idle, let hero = heroFrame, hero.width > 0 else { select(); return }
        frame = hero
        irisCenter = CGPoint(x: hero.midX, y: hero.midY)
        irisDiameter = hero.width * 0.56
        onPetrol = false
        phase = .opening
        let reach = DialFlightMath.coverDiameter(from: irisCenter, in: screen)
        withAnimation(.timingCurve(0.5, 0, 0.25, 1, duration: Self.irisDuration)) {
            irisDiameter = reach
            frame = DialFlightMath.waypoint(from: hero, to: predictedStage, at: 0.55)
        }
        withAnimation(.easeInOut(duration: Self.irisDuration * 0.8).delay(Self.irisDuration * 0.25)) {
            onPetrol = true
        }
        Task { @MainActor in
            try? await Task.sleep(for: .seconds(Self.irisDuration))
            select()
            phase = .landing
            // One frame for the stage to report where its Dial now sits, then the landing.
            try? await Task.sleep(for: .milliseconds(40))
            withAnimation(.spring(duration: Self.landDuration, bounce: 0.12)) {
                frame = stageFrame ?? predictedStage
            }
            try? await Task.sleep(for: .seconds(Self.landDuration))
            phase = .idle
            irisDiameter = 0
        }
    }

    /// Where the stage's Dial is expected before it has reported: centred, at the connecting size.
    private var predictedStage: CGRect {
        if let stageFrame, stageFrame.width > 0 { return stageFrame }
        let size: CGFloat = 228
        return CGRect(x: screen.midX - size / 2, y: screen.height * 0.38 - size / 2, width: size, height: size)
    }
}

private struct DialFlightKey: EnvironmentKey {
    static let defaultValue: DialFlight? = nil
}

extension EnvironmentValues {
    /// The shell's Dial flight; nil outside the signed-in shell.
    var carvisDialFlight: DialFlight? {
        get { self[DialFlightKey.self] }
        set { self[DialFlightKey.self] = newValue }
    }
}

extension View {
    /// Reports this Dial's frame as the flight's hero or stage, and hides it while the flight's own Dial is drawn.
    func dialFlightSlot(_ slot: DialFlightSlot) -> some View {
        modifier(DialFlightSlotModifier(slot: slot))
    }
}

enum DialFlightSlot { case hero, stage }

private struct DialFlightSlotModifier: ViewModifier {
    let slot: DialFlightSlot
    @Environment(\.carvisDialFlight) private var flight

    func body(content: Content) -> some View {
        content
            .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { frame in
                switch slot {
                case .hero: flight?.heroFrame = frame
                case .stage: flight?.stageFrame = frame
                }
            }
            .opacity(flight?.isFlying == true ? 0 : 1)
    }
}

/// The shell's overlay: the iris and the one flying Dial.
struct DialFlightOverlay: View {
    let flight: DialFlight

    var body: some View {
        GeometryReader { proxy in
            let origin = proxy.frame(in: .global).origin
            if flight.isFlying {
                ZStack(alignment: .topLeading) {
                    Circle()
                        .fill(CarvisColor.petrol)
                        .frame(width: flight.irisDiameter, height: flight.irisDiameter)
                        .position(x: flight.irisCenter.x - origin.x, y: flight.irisCenter.y - origin.y)
                        .opacity(flight.phase == .opening ? 1 : 0)
                        .animation(.easeOut(duration: 0.18), value: flight.phase)
                    CarvisDial(state: .activating, tint: flight.onPetrol ? CarvisColor.onVoice : CarvisColor.petrol,
                               size: CarvisMetrics.dial, opensFrom: .ready)
                        .scaleEffect(flight.frame.width / CarvisMetrics.dial)
                        .frame(width: flight.frame.width, height: flight.frame.height)
                        .position(x: flight.frame.midX - origin.x, y: flight.frame.midY - origin.y)
                }
                .allowsHitTesting(false)
                .onAppear { flight.screen = proxy.frame(in: .global) }
            }
        }
        .ignoresSafeArea()
        .accessibilityHidden(true)
    }
}
