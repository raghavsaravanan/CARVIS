import AVFoundation

/// The development voice of the Apple loop (ADR-0013, VC-1): Apple's on-device synthesizer, rendered into buffers and
/// played on the shared engine's speech node (`VoiceAudioEngine.speechNode`), so the echo canceller hears it and
/// barge-in can duck it. It speaks only `ApprovedSpeech` (the choke point; VC-3 adds ticket verification there).
/// Cancel stops it at once; duck lowers it while an onset is judged. No audio leaves the device.
@MainActor
final class AppleSpeechPlayer: SpeechPlayer {
    /// Ducked level (ADR-0013 §4: playback ducks at once on speech onset, it does not stop on noise alone).
    static let duckedVolume: Float = 0.25

    private let engine: VoiceAudioEngine
    private let synthesizer = AVSpeechSynthesizer()
    private var utterance = 0
    private var completion: (@MainActor () -> Void)?
    private var scheduled = 0
    private var synthesisDone = false

    init(engine: VoiceAudioEngine) { self.engine = engine }

    func speak(_ speech: ApprovedSpeech, completion: @escaping @MainActor () -> Void) {
        cancel()
        guard engine.isRunning else {
            completion()
            return
        }
        utterance += 1
        let id = utterance
        self.completion = completion
        scheduled = 0
        synthesisDone = false
        engine.speechNode.volume = 1
        engine.speechNode.play()
        let line = AVSpeechUtterance(string: speech.text)
        line.voice = AVSpeechSynthesisVoice(language: "en-US")
        let format = engine.playbackFormat
        synthesizer.write(line) { [weak self] buffer in
            guard let pcm = buffer as? AVAudioPCMBuffer else { return }
            let converted = pcm.frameLength == 0 ? nil : Self.convert(pcm, to: format)
            Task { @MainActor [weak self] in self?.received(converted, last: pcm.frameLength == 0, id: id) }
        }
    }

    func cancel() {
        utterance += 1
        synthesizer.stopSpeaking(at: .immediate)
        engine.speechNode.stop()
        finish()
    }

    func duck(_ on: Bool) {
        engine.speechNode.volume = on ? Self.duckedVolume : 1
    }

    // MARK: Private

    private func received(_ buffer: AVAudioPCMBuffer?, last: Bool, id: Int) {
        guard id == utterance else { return }
        if let buffer {
            scheduled += 1
            engine.speechNode.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { [weak self] _ in
                Task { @MainActor [weak self] in self?.played(id) }
            }
        }
        if last {
            synthesisDone = true
            if scheduled == 0 { finish() }
        }
    }

    private func played(_ id: Int) {
        guard id == utterance else { return }
        scheduled -= 1
        if synthesisDone, scheduled <= 0 { finish() }
    }

    private func finish() {
        let done = completion
        completion = nil
        done?()
    }

    private nonisolated static func convert(_ buffer: AVAudioPCMBuffer, to format: AVAudioFormat) -> AVAudioPCMBuffer? {
        if buffer.format == format { return buffer }
        guard let converter = AVAudioConverter(from: buffer.format, to: format) else { return nil }
        let ratio = format.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 1024
        guard let output = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: capacity) else { return nil }
        var fed = false
        var error: NSError?
        converter.convert(to: output, error: &error) { _, status in
            if fed {
                status.pointee = .endOfStream
                return nil
            }
            fed = true
            status.pointee = .haveData
            return buffer
        }
        return error == nil ? output : nil
    }
}
