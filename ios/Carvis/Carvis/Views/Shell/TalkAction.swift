import SwiftUI

extension EnvironmentValues {
    /// Starts talking to CARVIS from anywhere (the home dial, the Call tab): opens the Call tab and starts the call the
    /// existing way (Bay Mode's hand-off when it is listening, else the phone call). Set by `ContentView`.
    @Entry var carvisTalk: () -> Void = {}
    /// Opens the Call tab's composer for a typed question.
    @Entry var carvisType: () -> Void = {}
}
