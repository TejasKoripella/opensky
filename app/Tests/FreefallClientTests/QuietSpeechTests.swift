import Foundation
import Testing
@testable import FreefallClient

@Test func quietSpeechBoostKeepsSilenceAndDoesNotClipPeaks() {
    var samples: [Int16] = [.min, -24000, -100, 0, 100, 24000, .max]
    AudioLevel.boost(&samples)
    #expect(samples.first == Int16.min && samples.last == Int16.max)
    #expect(samples[1] == -samples[5] && 24000 < samples[5] && samples[5] < Int16.max)
    #expect(samples[2] == -samples[4] && samples[3] == 0)
    #expect((390...400).contains(samples[4]))
    #expect(AudioLevel.level([100, -100]) == 0)
    #expect(AudioLevel.level([samples[2], samples[4]]) > 0)
}

@Test func pcmPacketsKeepSignedLittleEndianSamples() {
    #expect(PCMChunker.littleEndian([0, 1, -1, .min, .max]) == Data([0, 0, 1, 0, 255, 255, 0, 128, 255, 127]))
}
