import Foundation
import Testing
@testable import FreefallCore

@Suite struct WakeWordTests {
    @Test func findsTheWordOnlyAtTheStart() {
        #expect(WakeWord.match("Skydive") == .alone)
        #expect(WakeWord.match("Sky dive.") == .alone)
        #expect(WakeWord.match("Hey Skydive, open Notes") == .request("open Notes"))
        #expect(WakeWord.match("skydive — scroll down") == .request("scroll down"))
        #expect(WakeWord.match("Sky-dive open Safari.") == .request("open Safari."))
        #expect(WakeWord.match("I want to skydive tomorrow") == .none)
        #expect(WakeWord.match("Skydiving is fun") == .none)
        #expect(WakeWord.match("OpenAI Skydive is fast") == .none)
        #expect(WakeWord.match("sky is blue") == .none)
        #expect(WakeWord.match("hey") == .none)
        #expect(WakeWord.match("") == .none)
    }

    @Test func stopIsNotARequest() {
        #expect(WakeWord.isStop("Stop."))
        #expect(WakeWord.isStop("never mind"))
        #expect(!WakeWord.isStop("stop the music in Spotify"))
    }

    @Test func theGateNeedsTheWordOrAnOpenWindow() {
        var g = WakeGate()
        #expect(g.heard("open Notes", start: 1, now: 2) == .ignore)
        #expect(g.heard("Skydive, open Notes", start: 3, now: 5) == .run("open Notes"))
        #expect(g.heard("and close it", start: 6, now: 7) == .ignore)
        #expect(g.heard("Skydive", start: 10, now: 11) == .waitForRequest)
        #expect(g.heard("open Notes", start: 18, now: 20) == .run("open Notes"))
        #expect(g.heard("Skydive", start: 30, now: 31) == .waitForRequest)
        #expect(g.heard("open Notes", start: 40, now: 41) == .ignore)  // too late
        #expect(g.heard("Skydive, stop", start: 50, now: 51) == .stop)
    }
}

@Suite struct PlainCommandTests {
    @Test func onlyShortCommandsNobodySaysToAPerson() {
        for yes in ["Scroll down.", "okay, now go back", "please mute it", "Press enter", "click the blue button"] {
            #expect(PlainCommand.matches(yes), "\(yes)")
        }
        for no in ["", "okay", "go back to the shop and get milk", "press the lift button", "he said scroll down",
                   "click on everything you see there until the whole thing works again"] {
            #expect(!PlainCommand.matches(no), "\(no)")
        }
        for fix in ["No, the other one.", "not that one, the red one", "the second one"] {
            #expect(PlainCommand.matches(fix, followUp: true) && !PlainCommand.matches(fix), "\(fix)")
        }
        #expect(!PlainCommand.matches("no the other one was much better than this", followUp: true))
        #expect(!PlainCommand.matches("so how was school", followUp: true))
    }
}

@Suite struct UtteranceCutterTests {
    /// 40 ms of a tone at `amp` (0...1).
    func chunk(_ amp: Double) -> Data {
        var d = Data()
        for i in 0..<960 {
            let v = Int16(amp * 32767 * sin(Double(i) * 0.1))
            withUnsafeBytes(of: v.littleEndian) { d.append(contentsOf: $0) }
        }
        return d
    }

    func run(_ c: inout UtteranceCutter, _ amp: Double, seconds: Double) -> [UtteranceCutter.Utterance] {
        (0..<Int((seconds / 0.04).rounded())).compactMap { _ in c.feed(chunk(amp)) }
    }

    @Test func cutsSpeechWithItsRunUp() {
        var c = UtteranceCutter()
        #expect(run(&c, 0.001, seconds: 3).isEmpty)
        #expect(run(&c, 0.2, seconds: 1).isEmpty)
        let out = run(&c, 0.001, seconds: 1)
        #expect(out.count == 1)
        #expect(abs((out.first?.start ?? 0) - 3) < 0.05)
        let length = Double(out.first?.pcm.count ?? 0) / 48_000
        #expect(abs(length - 1.96) < 0.01)  // 0.4 run-up + 1 + 0.56 quiet
        #expect(!c.speaking)
    }

    @Test func aShortPauseDoesNotCut() {
        var c = UtteranceCutter()
        _ = run(&c, 0.001, seconds: 1)
        #expect(run(&c, 0.2, seconds: 0.5).isEmpty)
        #expect(run(&c, 0.001, seconds: 0.5).isEmpty)
        #expect(run(&c, 0.2, seconds: 0.5).isEmpty)
        #expect(run(&c, 0.001, seconds: 1).count == 1)
    }

    @Test func aClickIsNotSpeech() {
        var c = UtteranceCutter()
        _ = run(&c, 0.001, seconds: 1)
        _ = run(&c, 0.3, seconds: 0.08)
        #expect(run(&c, 0.001, seconds: 2).isEmpty)
    }

    @Test func aFanBecomesTheRoom() {
        var c = UtteranceCutter()
        _ = run(&c, 0.001, seconds: 1)
        #expect(run(&c, 0.03, seconds: 1.6).isEmpty)  // no transcription for a steady fan
        #expect(!c.speaking)
        #expect(run(&c, 0.3, seconds: 1).isEmpty)
        #expect(run(&c, 0.03, seconds: 1).count == 1)  // speech over the fan still ends
    }

    @Test func softShortWordsAndTheNextRequestAreKept() {
        var c = UtteranceCutter()
        _ = run(&c, 0, seconds: 0.5)
        for _ in 0..<2 {
            #expect(run(&c, 0.003, seconds: 0.2).isEmpty) // about -53.5 dBFS
            #expect(run(&c, 0, seconds: 0.52).isEmpty)
            #expect(run(&c, 0, seconds: 0.04).count == 1)
        }
    }

    @Test func aNewFanAfterSpeechDoesNotSwallowTheCommand() {
        var c = UtteranceCutter()
        _ = run(&c, 0.3, seconds: 0.6)
        #expect(run(&c, 0.03, seconds: 1.6).count == 1)
        #expect(!c.speaking)
    }

    @Test func silenceKeepsNoAudio() {
        var c = UtteranceCutter()
        _ = run(&c, 0, seconds: 60)
        #expect(c.before.count <= Int(0.4 * 48_000) + 1920)
        #expect(c.pcm.isEmpty)
    }
}
