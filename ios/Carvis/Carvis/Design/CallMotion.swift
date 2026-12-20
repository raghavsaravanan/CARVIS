import SwiftUI

// SwiftUI animations for the live call, built only from the numbers in `Choreography`.

extension Animation {
    static func carvis(_ spring: Choreography.Spring) -> Animation {
        .spring(duration: spring.duration, bounce: spring.bounce)
    }

    static var carvisStage: Animation { .carvis(Choreography.stage) }
    static var carvisCard: Animation { .carvis(Choreography.card) }
    static var carvisStep: Animation { .carvis(Choreography.step) }
    static var carvisWord: Animation { .carvis(Choreography.word) }
    static var carvisSurface: Animation { .easeInOut(duration: Choreography.surface) }
}

/// Text that fades, rises and sharpens into place: the transition for status titles and labels.
private struct BlurFade: ViewModifier {
    let active: Bool
    let rise: Double

    func body(content: Content) -> some View {
        content
            .blur(radius: active ? Choreography.wordBlur : 0)
            .opacity(active ? 0 : 1)
            .offset(y: active ? rise : 0)
    }
}

extension AnyTransition {
    /// Enters from below and leaves upwards, both blurred; with Reduce Motion use `.opacity`.
    static var carvisText: AnyTransition {
        .asymmetric(insertion: .modifier(active: BlurFade(active: true, rise: Choreography.wordRise),
                                         identity: BlurFade(active: false, rise: 0)),
                    removal: .modifier(active: BlurFade(active: true, rise: -Choreography.wordRise),
                                       identity: BlurFade(active: false, rise: 0)))
    }

    static func carvisText(reduceMotion: Bool) -> AnyTransition {
        reduceMotion ? .opacity : .carvisText
    }

    /// The old form leaves fast, the new one arrives a beat later (titles, matched shapes).
    static func carvisHandoff(_ base: AnyTransition = .opacity) -> AnyTransition {
        .asymmetric(insertion: base.animation(.easeOut(duration: Choreography.handoffIn).delay(Choreography.handoffDelay)),
                    removal: base.animation(.easeIn(duration: Choreography.handoffOut)))
    }
}

/// Words (or characters) that appear one at a time. The whole text is laid out from the start,
/// so nothing reflows as it streams in: each token fades, rises and sharpens into its own place.
struct RevealText: View {
    let tokens: [String]
    let revealed: Int
    var separator = " "
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        if #available(iOS 18, *) {
            composed(revealedSoFar: nil)
                .textRenderer(RevealRenderer(revealed: Double(revealed), still: reduceMotion))
                .animation(reduceMotion ? .easeOut(duration: 0.15) : .carvisWord, value: revealed)
        } else {
            composed(revealedSoFar: revealed)
        }
    }

    /// One Text with every token tagged by index. Before iOS 18, unrevealed tokens are clear.
    private func composed(revealedSoFar: Int?) -> Text {
        var text = Text("")
        for (index, token) in tokens.enumerated() {
            let piece = index < tokens.count - 1 ? token + separator : token
            var run = Text(piece)
            if #available(iOS 18, *) {
                run = run.customAttribute(RevealIndex(index: index))
            } else if let revealedSoFar, index >= revealedSoFar {
                run = run.foregroundColor(.clear)
            }
            text = text + run
        }
        return text
    }
}

@available(iOS 18, *)
private struct RevealIndex: TextAttribute {
    let index: Int
}

@available(iOS 18, *)
private struct RevealRenderer: TextRenderer, Animatable {
    var revealed: Double
    var still: Bool

    var animatableData: Double {
        get { revealed }
        set { revealed = newValue }
    }

    func draw(layout: Text.Layout, in context: inout GraphicsContext) {
        for line in layout {
            for run in line {
                guard let index = run[RevealIndex.self]?.index else {
                    context.draw(run)
                    continue
                }
                let progress = min(max(revealed - Double(index), 0), 1)
                guard progress > 0.001 else { continue }
                var copy = context
                copy.opacity = progress
                if !still && progress < 1 {
                    copy.translateBy(x: 0, y: (1 - progress) * Choreography.wordRise)
                    copy.addFilter(.blur(radius: (1 - progress) * Choreography.wordBlur))
                }
                copy.draw(run)
            }
        }
    }
}
