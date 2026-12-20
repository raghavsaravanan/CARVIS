import SwiftUI

/// The one symbol for "talk to CARVIS", everywhere: the Dial's ring, small. It replaces the waveform, phone and mic
/// glyphs that used to start a conversation (the mic stays for mute and dictation only).
///
/// Static by default (a list of rows never runs a clock per row). `live` makes it breathe with the real Dial engine,
/// for the one primary "Talk" control on a screen; Reduce Motion keeps it still.
struct CarvisDialMark: View {
    var size: CGFloat = 20
    var live = false
    /// The dial state when live (a call's state, or ready).
    var state: DialState = .ready
    /// The live mark's ink (a Canvas clock cannot read the foreground style); the static mark uses the foreground.
    var tint: Color = CarvisColor.text

    var body: some View {
        Group {
            if live {
                CarvisDial(state: state, tint: tint, size: size, glyph: true)
            } else {
                Canvas { context, canvas in
                    DialMarkShape.draw(in: &context, size: canvas)
                }
            }
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

/// The resting ring drawn once: every fourth bar of the Figma artwork, round caps, strokes kept legible at icon sizes.
enum DialMarkShape {
    /// One bar of the small mark, in dial points: the ring pulled in to 62% and each bar's length nearly doubled, so
    /// the Dial still reads as the Dial (not a spinner) at 20 to 40 points.
    static func glyphBar(inner: Double, outer: Double) -> (Double, Double) {
        let ringScale = 0.62
        let start = inner * ringScale
        let length = max(outer - inner, 0) * 1.9 + 6
        return (start, min(start + length, DialGeometry.box / 2))
    }

    static func draw(in context: inout GraphicsContext, size canvas: CGSize) {
        let scale = min(canvas.width, canvas.height) / DialGeometry.box
        let center = CGPoint(x: canvas.width / 2, y: canvas.height / 2)
        var path = Path()
        for (index, ray) in DialGeometry.rays.enumerated() where index % 4 == 0 {
            let angle = Double(index) * DialGeometry.stepDegrees * .pi / 180
            let (c, s) = (cos(angle), sin(angle))
            let (a, b) = glyphBar(inner: DialGeometry.inner, outer: ray.outer)
            let inner = a * scale
            let outer = b * scale
            path.move(to: CGPoint(x: center.x + c * inner, y: center.y + s * inner))
            path.addLine(to: CGPoint(x: center.x + c * outer, y: center.y + s * outer))
        }
        let width = max(DialGeometry.strokeWidth * scale * 2.6, 1.6)
        context.stroke(path, with: .foreground, style: StrokeStyle(lineWidth: width, lineCap: .round))
    }
}

/// A Label whose icon is the Dial mark: "Talk to CARVIS", "Ask CARVIS", "Start another call".
struct DialMarkLabel: View {
    let title: String
    var live = false
    var tint: Color = CarvisColor.white

    var body: some View {
        Label {
            Text(title)
        } icon: {
            CarvisDialMark(size: 20, live: live, tint: tint)
        }
    }
}
