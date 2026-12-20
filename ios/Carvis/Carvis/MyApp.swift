import SwiftUI

@main struct MyApp: App {
    init() {
        CarvisAppearance.configure()
    }

    var body: some Scene {
        WindowGroup {
            root
        }
    }

    /// Debug builds open the Design Lab instead of the app with `-CARVISDesignLab YES`; every other
    /// launch, and every Release build, opens the app exactly as before.
    @ViewBuilder
    private var root: some View {
        #if DEBUG
        if DesignLab.isRequested {
            DesignLabView()
        } else {
            ContentView()
        }
        #else
        ContentView()
        #endif
    }
}
