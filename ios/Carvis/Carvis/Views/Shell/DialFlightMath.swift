#if canImport(CoreGraphics)
import CoreGraphics
#endif
import Foundation

/// The flight's geometry, pure so it is tested.
enum DialFlightMath {
    /// The iris diameter that covers the whole screen from `center`: twice the distance to the farthest corner.
    static func coverDiameter(from center: CGPoint, in screen: CGRect) -> CGFloat {
        let corners = [CGPoint(x: screen.minX, y: screen.minY), CGPoint(x: screen.maxX, y: screen.minY),
                       CGPoint(x: screen.minX, y: screen.maxY), CGPoint(x: screen.maxX, y: screen.maxY)]
        let farthest = corners.map { hypot($0.x - center.x, $0.y - center.y) }.max() ?? 0
        return farthest * 2
    }

    /// A frame part of the way between two frames (position and size together).
    static func waypoint(from a: CGRect, to b: CGRect, at t: CGFloat) -> CGRect {
        let t = min(max(t, 0), 1)
        return CGRect(x: a.minX + (b.minX - a.minX) * t, y: a.minY + (b.minY - a.minY) * t,
                      width: a.width + (b.width - a.width) * t, height: a.height + (b.height - a.height) * t)
    }

    /// Where the mini bar's 40 pt orb is expected before it has reported: on the left, just above the tab bar
    /// (about 84 pt of bar, the Call disc's rise and the home indicator) and the bar's own padding.
    static func predictedOrb(in screen: CGRect, size: CGFloat = 40) -> CGRect {
        CGRect(x: screen.minX + 30, y: screen.maxY - 150 - size / 2, width: size, height: size)
    }
}
