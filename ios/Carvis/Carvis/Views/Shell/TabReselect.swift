import SwiftUI
import UIKit

/// Re-tapping the selected tab, as iOS does it: the first re-tap pops that tab's navigation stack to its root (animated,
/// with the same back transition as the system), and a re-tap at the root scrolls back to the top. The shell bumps the
/// tab's token; every `CarvisScreen` carries a `TabRootReach` that finds its navigation controller and acts once per
/// token, so no screen needs its own pop-to-root code and every path binding stays in step (SwiftUI updates a path on
/// a UIKit pop exactly as it does on a back swipe).
struct TabReselectKey: EnvironmentKey {
    static let defaultValue = 0
}

struct BarInsetKey: EnvironmentKey {
    static let defaultValue: CGFloat = 0
}

extension EnvironmentValues {
    /// The height of the shell's floating bar (tab bar plus mini call bar). A safe-area inset outside a
    /// NavigationStack doesn't reach the stack's screens, so `CarvisScreen` (and the Call tab) reserve it themselves.
    var carvisBarInset: CGFloat {
        get { self[BarInsetKey.self] }
        set { self[BarInsetKey.self] = newValue }
    }

    /// Incremented by the shell each time the user taps the tab that is already selected.
    var carvisTabReselect: Int {
        get { self[TabReselectKey.self] }
        set { self[TabReselectKey.self] = newValue }
    }
}

struct TabRootReach: UIViewControllerRepresentable {
    @Environment(\.carvisTabReselect) private var token

    func makeUIViewController(context: Context) -> ReachController { ReachController() }

    func updateUIViewController(_ controller: ReachController, context: Context) {
        controller.receive(token)
    }

    final class ReachController: UIViewController {
        private var seen: Int?
        /// The last token each navigation controller acted on, so the several screens of one stack act once.
        private static var acted: [ObjectIdentifier: Int] = [:]

        override func loadView() {
            view = UIView()
            view.isUserInteractionEnabled = false
            view.backgroundColor = .clear
        }

        func receive(_ token: Int) {
            defer { seen = token }
            guard let seen, token != seen else { return }
            // Laid out on the next turn, so the navigation controller is attached.
            DispatchQueue.main.async { [weak self] in self?.act(on: token) }
        }

        private func act(on token: Int) {
            guard let navigation = navigationController else { return }
            let key = ObjectIdentifier(navigation)
            guard Self.acted[key] != token else { return }
            Self.acted[key] = token
            if navigation.viewControllers.count > 1 {
                navigation.popToRootViewController(animated: !UIAccessibility.isReduceMotionEnabled)
            } else if let root = navigation.viewControllers.first, let scroll = Self.firstScrollView(in: root.view) {
                let top = CGPoint(x: 0, y: -scroll.adjustedContentInset.top)
                scroll.setContentOffset(top, animated: !UIAccessibility.isReduceMotionEnabled)
            }
        }

        private static func firstScrollView(in view: UIView) -> UIScrollView? {
            var queue = [view]
            while !queue.isEmpty {
                let next = queue.removeFirst()
                if let scroll = next as? UIScrollView, scroll.isScrollEnabled, !(scroll is UITextView) { return scroll }
                queue.append(contentsOf: next.subviews)
            }
            return nil
        }
    }
}
