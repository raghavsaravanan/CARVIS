import SwiftUI

@main struct MyApp: App {
    init() {
        CarvisAppearance.configure()
    }

    var body: some Scene {
        WindowGroup {
            ContentView()
        }
    }
}
