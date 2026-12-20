import SwiftUI

/// The status bar follows the surface under it: light time and signal on petrol, dark on paper.
///
/// A screen on the petrol voice surface says so with `.carvisPetrolSurface()`; only a surface that is on screen counts
/// (it reports from appear to disappear, so a Call tab kept alive behind another tab, or a call stage under a pushed
/// paper screen, does not). The app root reads the result once with `.carvisStatusBarFollowsSurface()` and sets the
/// window's colour scheme from it. Every CARVIS colour is a fixed token, so only system chrome (the status bar, the
/// keyboard, alerts) follows.
struct CarvisPetrolSurfaceKey: PreferenceKey {
    static let defaultValue = false
    static func reduce(value: inout Bool, nextValue: () -> Bool) { value = value || nextValue() }
}

extension View {
    /// This screen draws on petrol while `active` (default: always).
    func carvisPetrolSurface(_ active: Bool = true) -> some View {
        modifier(PetrolSurfaceReporter(active: active))
    }

    /// At the app root: the status bar and system chrome follow whichever surface is showing.
    func carvisStatusBarFollowsSurface() -> some View {
        modifier(StatusBarFollower())
    }
}

private struct PetrolSurfaceReporter: ViewModifier {
    let active: Bool
    @State private var onScreen = false

    func body(content: Content) -> some View {
        content
            .onAppear { onScreen = true }
            .onDisappear { onScreen = false }
            .preference(key: CarvisPetrolSurfaceKey.self, value: active && onScreen)
    }
}

private struct StatusBarFollower: ViewModifier {
    @State private var petrol = false

    func body(content: Content) -> some View {
        content
            .onPreferenceChange(CarvisPetrolSurfaceKey.self) { value in
                Task { @MainActor in petrol = value }
            }
            .preferredColorScheme(petrol ? .dark : .light)
    }
}
