import AVFoundation
import Foundation
import Testing
@testable import FreefallClient

/// Spoken replies: the on-device voice renders real audio for a `say` line.
/// Rendered to buffers with AVSpeechSynthesizer.write, never played.
/// FREEFALL_REPLY_WAV=<path> also writes the audio to a WAV there, so a
/// speech-to-text check can compare it with the reply text (README: Voice that stays on your Mac).
@Suite struct SpokenReplyTests {
    static let reply = "I typed hello"

    /// Renders `u` and returns (frames, sample rate, peak 0...1), or nil when
    /// the voice has not finished after `limit` seconds.
    @MainActor
    static func render(_ u: AVSpeechUtterance, to path: String?, limit: Double = 20) async -> (frames: Int, rate: Double, peak: Float)? {
        let r = Renderer()
        r.synth.delegate = r
        r.synth.write(u) { buffer in r.take(buffer, path: path) }
        let deadline = Date().addingTimeInterval(limit)
        while !r.finished, Date() < deadline { try? await Task.sleep(for: .milliseconds(20)) }
        guard r.finished else {
            r.synth.stopSpeaking(at: .immediate)
            return nil
        }
        return (r.frames, r.rate, r.peak)
    }

    /// Collects one rendering, and keeps the synthesizer alive until it ends.
    /// An empty buffer used to mark the end. macOS 27 sends every buffer and
    /// then `didFinish`, but never the empty one, so either ends it.
    final class Renderer: NSObject, AVSpeechSynthesizerDelegate, @unchecked Sendable {
        let synth = AVSpeechSynthesizer()
        private let lock = NSLock()
        private var done = false
        private(set) var frames = 0, rate = 0.0
        private(set) var peak: Float = 0
        private var file: AVAudioFile?
        var finished: Bool { lock.withLock { done } }

        func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
            lock.withLock { done = true }
        }

        func take(_ buffer: AVAudioBuffer, path: String?) {
            lock.withLock {
                guard !done else { return }
                guard let pcm = buffer as? AVAudioPCMBuffer, pcm.frameLength > 0 else {
                    done = true
                    return
                }
                frames += Int(pcm.frameLength)
                rate = pcm.format.sampleRate
                if let ch = pcm.floatChannelData?[0] {
                    for i in 0..<Int(pcm.frameLength) { peak = max(peak, abs(ch[i])) }
                } else if let ch = pcm.int16ChannelData?[0] {
                    for i in 0..<Int(pcm.frameLength) { peak = max(peak, abs(Float(ch[i]) / 32768)) }
                }
                if let path {
                    if file == nil {
                        file = try? AVAudioFile(forWriting: URL(fileURLWithPath: path), settings: pcm.format.settings,
                                                commonFormat: pcm.format.commonFormat, interleaved: pcm.format.isInterleaved)
                    }
                    try? file?.write(from: pcm)
                }
            }
        }
    }

    @Test func onDeviceVoiceRendersTheReply() async throws {
        let speech = SystemSpeech()
        #expect(speech.utterance("   ") == nil)  // a blank line is never spoken
        let u = try #require(speech.utterance("  \(Self.reply)\n"))
        #expect(u.speechString == Self.reply)
        let out = ProcessInfo.processInfo.environment["FREEFALL_REPLY_WAV"]
        let r = try #require(await Self.render(u, to: out), "the voice did not finish")
        #expect(r.rate > 0)
        let seconds = Double(r.frames) / r.rate
        // Three words at normal speed: well under a second is silence or a
        // stub, several seconds a stuck voice.
        #expect(seconds > 0.4 && seconds < 5, "rendered \(seconds) s")
        #expect(r.peak > 0.05, "peak \(r.peak): the audio is not silent")
    }
}
