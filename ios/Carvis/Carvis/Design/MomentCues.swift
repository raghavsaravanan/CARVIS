import SwiftUI
import UIKit

/// The cue for a meaningful moment outside a call ("You're in", saved, an error): always its haptic, and its tone
/// only where tones are approved to play. Phase 1 kept tones to the Design Lab until they are heard on a device, and
/// the real call path's audio session must never be touched from here, so production plays the haptic alone; Debug
/// builds running the Design Lab or the fixture backend play the synthesized tone too.
@MainActor
enum MomentCues {
    private static let notification = UINotificationFeedbackGenerator()
    private static let selection = UISelectionFeedbackGenerator()

    #if DEBUG
    private static var player: CuePlayer?
    private static var tonesAllowed: Bool {
        (DesignLab.isRequested || LabBackend.isActive)
            && (UserDefaults.standard.object(forKey: "CARVISDesignLabSound") as? Bool ?? true)
    }
    #endif

    /// Prepares the haptic engines (and, in the lab, the tones) so the first cue is on time.
    static func prepare() {
        notification.prepare()
        selection.prepare()
        #if DEBUG
        if tonesAllowed, player == nil {
            let made = CuePlayer()
            made.prepare()
            player = made
        }
        #endif
    }

    static func play(_ cue: CarvisCue) {
        #if DEBUG
        if tonesAllowed {
            prepare()
            // The lab's player plays the tone and its paired haptic.
            player?.play(cue)
            return
        }
        #endif
        switch cue.haptic {
        case .selection: selection.selectionChanged()
        case .success: notification.notificationOccurred(.success)
        case .error: notification.notificationOccurred(.error)
        }
    }
}
