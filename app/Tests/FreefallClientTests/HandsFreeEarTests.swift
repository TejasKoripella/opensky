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
