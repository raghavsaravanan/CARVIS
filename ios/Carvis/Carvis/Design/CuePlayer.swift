import AVFoundation
import UIKit

/// Plays the synthesized CARVIS cues (`CueSynthesis`) with their paired haptics.
/// Used by the Design Lab only: it sets an ambient, mixable audio session, which must never run
/// while the real call owns the session. The real call path still plays haptics alone.
@MainActor
final class CuePlayer {
    private let engine = AVAudioEngine()
    private let node = AVAudioPlayerNode()
    private var buffers: [CarvisCue: AVAudioPCMBuffer] = [:]
    private var started = false
    var soundOn = true

    private let selection = UISelectionFeedbackGenerator()
    private let notification = UINotificationFeedbackGenerator()
    private let impact = UIImpactFeedbackGenerator(style: .light)

    func prepare() {
        guard !started else { return }
        let session = AVAudioSession.sharedInstance()
        try? session.setCategory(.ambient, mode: .default, options: [.mixWithOthers])
        try? session.setActive(true)
        guard let format = AVAudioFormat(standardFormatWithSampleRate: CueSynthesis.sampleRate, channels: 1) else { return }
        engine.attach(node)
        engine.connect(node, to: engine.mainMixerNode, format: format)
        for cue in CarvisCue.allCases {
            let samples = CueSynthesis.render(CueSynthesis.spec(for: cue))
            guard let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(samples.count)),
                  let channel = buffer.floatChannelData?[0] else { continue }
            buffer.frameLength = AVAudioFrameCount(samples.count)
            samples.withUnsafeBufferPointer { channel.update(from: $0.baseAddress!, count: samples.count) }
            buffers[cue] = buffer
        }
        do {
            try engine.start()
            started = true
        } catch {
            started = false
        }
        selection.prepare()
        notification.prepare()
    }

    /// The cue's tone (when sound is on) and its haptic. A new cue interrupts the previous one,
    /// so cues never pile up into a continuous beep.
    func play(_ cue: CarvisCue) {
        if soundOn, started, let buffer = buffers[cue] {
            node.scheduleBuffer(buffer, at: nil, options: .interrupts)
            if !node.isPlaying { node.play() }
        }
        switch cue.haptic {
        case .selection: selection.selectionChanged()
        case .success: notification.notificationOccurred(.success)
        case .error: notification.notificationOccurred(.error)
        }
    }

    /// The touch-down tick of a control.
    func press() { impact.impactOccurred(intensity: 0.7) }

    func stop() {
        node.stop()
        engine.stop()
        started = false
        try? AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation])
    }
}
