import Foundation
import FreefallCore
import Testing
@testable import FreefallClient

private final class FakeEarRecognizer: OnDeviceRecognizer, @unchecked Sendable {
    var answers: [Result<String, Error>] = []
    var calls = 0
    func supportsOnDevice(_ locale: Locale) -> Bool { true }
    func authorize() async -> Bool { true }
    func transcribe(_ pcm: Data, locale: Locale) async throws -> String {
        calls += 1
        return try answers.isEmpty ? "" : answers.removeFirst().get()
    }
}

private actor Asked {
    var said: [String] = []
    var last: [String?] = []
    func add(_ s: String, _ l: String?) { said.append(s); last.append(l) }
}

@MainActor
@Suite(.serialized) struct HandsFreeEarTests {
    func chunk(_ amp: Double) -> Data {
        var d = Data()
        for i in 0..<960 {
            withUnsafeBytes(of: Int16(amp * 32767 * sin(Double(i) * 0.1)).littleEndian) { d.append(contentsOf: $0) }
        }
        return d
    }

    /// Feeds `seconds` of sound, then lets the recognition answer.
    func hear(_ ear: HandsFreeEar, _ amp: Double, _ seconds: Double) async {
        for _ in 0..<Int((seconds / 0.04).rounded()) { ear.feed(chunk(amp)) }
        for _ in 0..<200 where ear.job != nil { try? await Task.sleep(nanoseconds: 5_000_000) }
    }

    func say(_ ear: HandsFreeEar) async {
        await hear(ear, 0.2, 1)
        await hear(ear, 0.001, 1)
    }

    @Test func onlyTheWakeWordStartsARequest() async {
        let r = FakeEarRecognizer()
        r.answers = [.success("open Notes"), .success("Skydive open Notes"), .success("Skydive"), .success("scroll down"),
                     .success("Skydive stop")]
        let ear = HandsFreeEar(recognizer: r)
        var got: [WakeGate.Action] = []
        ear.onAction = { got.append($0) }
        await hear(ear, 0.001, 1)
        #expect(r.calls == 0)  // silence is never read
        for _ in 0..<5 { await say(ear) }
        #expect(r.calls == 5)
        #expect(got == [.run("open Notes"), .waitForRequest, .run("scroll down"), .stop])
    }

    @Test func bareStopOnlyInterruptsAnActiveTask() async {
        let r = FakeEarRecognizer()
        r.answers = [.success("stop"), .success("stop the timer"), .success("open Notes"), .success("Stop now!")]
        let ear = HandsFreeEar(recognizer: r)
        var got: [WakeGate.Action] = []
        ear.onAction = { got.append($0) }
        await say(ear)
        #expect(got.isEmpty)
        ear.allowBareStop = { true }
        for _ in 0..<3 { await say(ear) }
        #expect(got == [.stop])
    }

    @Test func theWindowClosesWithoutARequest() async {
        let r = FakeEarRecognizer()
        r.answers = [.success("Skydive"), .success("open Notes")]
        let ear = HandsFreeEar(recognizer: r)
        var got: [WakeGate.Action] = []
        var expired = 0
        ear.onAction = { got.append($0) }
        ear.onExpired = { expired += 1 }
        await hear(ear, 0.001, 1)
        await say(ear)
        await hear(ear, 0.001, 9)
        #expect(expired == 1)
        await say(ear)
        #expect(got == [.waitForRequest])
    }

    @Test func noiseIsNotAFailureButABrokenRecognizerIs() async {
        let r = FakeEarRecognizer()
        r.answers = Array(repeating: .failure(OnDeviceSpeechError.nothingHeard), count: 6)
        let ear = HandsFreeEar(recognizer: r)
        var broken = 0
        ear.onBroken = { _ in broken += 1 }
        await hear(ear, 0.001, 1)
        for _ in 0..<6 { await say(ear) }
        #expect(broken == 0)
        r.answers = Array(repeating: .failure(OnDeviceSpeechError.notOnDevice), count: 4)
        for _ in 0..<4 { await say(ear) }
        #expect(broken == 1)
    }

    // MARK: Call mode

    @Test func onACallOnlyWhatIsMeantForFreefallRuns() async {
        let r = FakeEarRecognizer()
        r.answers = ["did you feed the cat", "open Notes", "scroll down", "um", "stop", "Skydive what is this"].map { .success($0) }
        let ear = HandsFreeEar(recognizer: r)
        let asked = Asked()
        ear.judge = { said, last in await asked.add(said, last); return said == "open Notes" }
        var got: [WakeGate.Action] = []
        ear.onAction = { got.append($0) }
        await hear(ear, 0.001, 1)
        for _ in 0..<6 { await say(ear) }
        #expect(got == [.run("open Notes"), .run("scroll down"), .run("what is this")])
        // Plain commands, single words, stop and the wake word need no model.
        #expect(await asked.said == ["did you feed the cat", "open Notes"])
    }

    @Test func aFollowUpIsJudgedWithTheLastRequestForAShortWhile() async {
        let r = FakeEarRecognizer()
        r.answers = ["Skydive open the first mail", "make it bold", "no, the other one", "and that was that"].map { .success($0) }
        let ear = HandsFreeEar(recognizer: r)
        let asked = Asked()
        ear.judge = { said, last in await asked.add(said, last); return false }
        await hear(ear, 0.001, 1)
        var got: [WakeGate.Action] = []
        ear.onAction = { got.append($0) }
        for _ in 0..<3 { await say(ear) }
        #expect(got == [.run("open the first mail"), .run("no, the other one")])
        await hear(ear, 0.001, HandsFreeEar.followUp + 2)
        await say(ear)
        #expect(await asked.last == ["open the first mail", nil])
    }

    @Test func freefallDoesNotObeyItsOwnVoice() async {
        let r = FakeEarRecognizer()
        r.answers = ["scroll down", "Skydive open Notes", "scroll down"].map { .success($0) }
        let ear = HandsFreeEar(recognizer: r)
        ear.judge = { _, _ in true }
        var speaking = true
        ear.ownVoice = { speaking }
        var got: [WakeGate.Action] = []
        ear.onAction = { got.append($0) }
        await hear(ear, 0.001, 1)
        await say(ear)
        await say(ear)
        #expect(got == [.run("open Notes")])  // the wake word still gets through
        speaking = false
        await hear(ear, 0.001, 1)
        await say(ear)
        #expect(got.last == .run("scroll down"))
    }

    @Test func aVerdictAfterAResetIsForgotten() async {
        let r = FakeEarRecognizer()
        r.answers = [.success("open Notes")]
        let ear = HandsFreeEar(recognizer: r)
        let asked = Asked()
        ear.judge = { said, last in
            await asked.add(said, last)
            try? await Task.sleep(nanoseconds: 100_000_000)
            return true
        }
        var got: [WakeGate.Action] = []
        ear.onAction = { got.append($0) }
        await hear(ear, 0.001, 1)
        for amp in [0.2, 0.001] { for _ in 0..<25 { ear.feed(chunk(amp)) } }
        for _ in 0..<400 where await asked.said.isEmpty { try? await Task.sleep(nanoseconds: 5_000_000) }
        #expect(await asked.said == ["open Notes"])
        ear.reset()
        try? await Task.sleep(nanoseconds: 200_000_000)
        #expect(got.isEmpty)
    }

    @Test func aResetForgetsTheAnswerOnItsWay() async {
        let r = FakeEarRecognizer()
        r.answers = [.success("Skydive open Notes")]
        let ear = HandsFreeEar(recognizer: r)
        var got: [WakeGate.Action] = []
        ear.onAction = { got.append($0) }
        for _ in 0..<25 { ear.feed(chunk(0.001)) }
        for _ in 0..<25 { ear.feed(chunk(0.2)) }
        for _ in 0..<25 { ear.feed(chunk(0.001)) }
        ear.reset()
        try? await Task.sleep(nanoseconds: 50_000_000)
        #expect(got.isEmpty)
    }
}
