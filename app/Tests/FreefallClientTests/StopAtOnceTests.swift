import CoreGraphics
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Stop does not wait for the action that runs, and that action posts nothing
/// more. Offline: input goes to a recording poster, app launches to a stand-in.
@Suite(.serialized) struct StopAtOnceTests {
    /// Something slow that ends when the test says so (or after 10 s, so that
    /// a stop that waits for it fails the test instead of hanging it).
    final class Slow: @unchecked Sendable {
        private let lock = NSLock(), gate = DispatchSemaphore(value: 0)
        private var _started = false, _ended = false
        var started: Bool { lock.withLock { _started } }
        var ended: Bool { lock.withLock { _ended } }
        func run() {
            lock.withLock { _started = true }
            _ = gate.wait(timeout: .now() + 10)
            lock.withLock { _ended = true }
        }
        func finish() { gate.signal() }
    }

    /// Records events; `onPost` runs after each is recorded.
    final class HookPoster: EventPoster {
        let recorder = RecordingPoster()
        var onPost: (OSEvent) -> Void = { _ in }
        var kinds: [OSEvent.Kind] { recorder.log.map(\.0.kind) }
        func post(_ e: OSEvent, to target: PostTarget) throws {
            try recorder.post(e, to: target)
            onPost(e)
        }
    }

    static let mapping = Mapping(shotW: 1000, shotH: 1000,
                                 display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1000, heightPt: 1000, scale: 1))

    @MainActor func waitUntil(_ cond: () -> Bool) async {
        let end = Date().addingTimeInterval(30)
        while !cond() && Date() < end { try? await Task.sleep(nanoseconds: 2_000_000) }
    }

    final class Rig {
        let poster = HookPoster(), slow = Slow()
        let s: ClientSession
        var log = [String](), done = [String]()
        init() {
            var cfg = SessionConfig()
            cfg.mode = .drive
            cfg.driveConsent = true
            cfg.captureEnabled = false
            s = ClientSession(config: cfg, poster: poster)
            s.latest = StopAtOnceTests.mapping
            s.executor.typesIntoSecureField = { false }
            s.executor.resolveOpen = { _ in .app(path: "/nowhere/Slow.app") }
            s.executor.runningPID = { _ in nil }
            s.executor.performOpen = { [slow] _, _ in slow.run(); return nil }
            s.events.log = { [unowned self] in log.append($0) }
            s.events.commandDone = { [unowned self] c, _ in done.append(c.cmd_id) }
        }
        func send(_ lines: [(String, String)]) {
            s.queue += lines.map { WireCommand(cmdID: $0.0, line: $0.1, frameSeq: nil, mode: "drive") }
            s.pump()
        }
        var nacks: [String] { log.filter { $0.hasPrefix("nack") } }
    }

    /// Every way to stop, while an app launch runs with a key and a button
    /// held and more lines waiting.
    @MainActor @Test func everyStopReturnsReleasesAndReportsWhileTheActionStillRuns() async throws {
        let stops: [(String, (ClientSession) -> Void, String?)] = [
            ("Stop", { $0.userStop() }, "escape"),
            ("Esc twice", { $0.userInput(.killAll) }, "escape"),
            ("takeover", { $0.userInput(.interrupt) }, "user-input"),
            ("close", { $0.close() }, nil),
        ]
        for (name, stop, scope) in stops {
            let r = Rig()
            r.send([("c1", "hold shift"), ("c2", "hold mouse"), ("c3", "open \"Slow\""), ("c4", "press a"), ("c5", "click 5 5")])
            await waitUntil { r.slow.started }
            #expect(r.s.executor.held.names == ["shift", "mouse_left"], "\(name)")
            stop(r.s)
            #expect(!r.slow.ended, "\(name) waited for the action")
            let after: [OSEvent.Kind] = [.keyDown, .mouseDown, .mouseUp, .keyUp]
            #expect(r.poster.kinds == after && r.s.executor.held.isEmpty, "\(name)")
            #expect(r.nacks == (scope.map { ["nack \($0) cmds=[\"c3\", \"c4\", \"c5\"] released=[\"shift\", \"mouse_left\"]"] } ?? []), "\(name)")
            if scope == "escape" {  // a second Stop is as quick and has nothing left to release
                stop(r.s)
                #expect(!r.slow.ended && r.nacks.last == "nack escape cmds=[] released=[]", "\(name)")
            }
            r.slow.finish()
            await waitUntil { !r.s.executing }
            #expect(r.poster.kinds == after && r.done == ["c1", "c2"], "\(name): something ran after it")
        }
    }

    /// Held input alone still makes a takeover a takeover.
    @MainActor @Test func aTakeoverWithOnlyAHeldKeyIsReported() {
        let r = Rig()
        r.s.userInput(.interrupt)
        #expect(r.nacks.isEmpty)
        #expect(r.s.executor.execute(.hold(key: "shift"), mapping: nil).ok)
        r.s.userInput(.interrupt)
        #expect(r.nacks == ["nack user-input cmds=[] released=[\"shift\"]"])
    }

    /// The next task's first line waits for the stopped action, then runs;
    /// the stopped action's result is never reported.
    @MainActor @Test func aTaskRightAfterStopRunsOnceTheOldActionLeft() async {
        let r = Rig()
        r.send([("old", "open \"Slow\"")])
        await waitUntil { r.slow.started }
        r.s.userStop()
        r.s.resumeInput()
        r.send([("new", "press a"), ("next", "wait 1")])
        try? await Task.sleep(nanoseconds: 50_000_000)
        #expect(r.poster.kinds.isEmpty && r.s.busy && r.s.inFlight == nil && r.done.isEmpty)
        r.slow.finish()
        await waitUntil { r.done.count == 2 }
        #expect(r.done == ["new", "next"] && r.poster.kinds == [.keyDown, .keyUp])
    }

    /// Stopped mid-drag: the button goes back to where it went down and up,
    /// and the drag moves on no more.
    @MainActor @Test func aRunningDragEndsWithTheButtonUp() async {
        let r = Rig()
        r.poster.onPost = { [slow = r.slow] e in if e.kind == .sleep, !slow.started { slow.run() } }
        r.send([("c1", "drag 100 100 900 900")])
        await waitUntil { r.slow.started }
        r.s.userStop()
        #expect(!r.slow.ended && r.s.executor.held.isEmpty)
        r.slow.finish()
        await waitUntil { !r.s.executing }
        #expect(r.poster.kinds == [.mouseMove, .mouseDown, .sleep, .mouseDrag, .mouseUp])
        let down = r.poster.recorder.log[1].0, up = r.poster.recorder.log.last!.0
        #expect(up.x == down.x && up.y == down.y)
    }

    @Test func longTextStopsBetweenChunks() {
        let poster = HookPoster(), ex = Executor(mode: .drive, poster: poster)
        ex.typesIntoSecureField = { false }
        let out = ex.run(until: { poster.kinds.count >= 3 }) { ex.execute(.type(text: String(repeating: "word ", count: 200)), mapping: nil) }
        #expect(!out.ok && poster.kinds.count == 3)
        // The next action is not affected.
        #expect(ex.execute(.type(text: "hi"), mapping: nil).ok && poster.kinds.count == 4)
    }

    /// Text put in through Accessibility, stopped while its field settles: no second write.
    @Test func aStoppedAccessibilityInsertWritesOnce() {
        let ex = Executor(mode: .background, poster: RecordingPoster())
        var writes = [String]()
        let field = Executor.AXTextField(readValue: { "" }, isSettable: { _ in true }, set: { _, text in writes.append(text); return true })
        ex.axTypeSleep = { _ in }
        #expect(ex.run(until: { !writes.isEmpty }) { ex.axType("hello", field: field, planned: []) ?? ExecOutcome(ok: false, via: "none") }.ok == false)
        #expect(writes == ["hello"])
    }

    /// Select-all stopped halfway: the next task's text must not replace the field.
    @Test func aStoppedSelectAllIsForgotten() {
        let ex = Executor(mode: .background, poster: RecordingPoster())
        var stopped = false, range: NSRange?
        var field = Executor.AXTextField(readValue: { "draft" }, isSettable: { _ in true }, set: { _, _ in true })
        field.readRange = { range }
        field.setRange = { range = $0; stopped = true; ex.releaseAll(); return true }
        _ = ex.run(until: { stopped }) { ex.selectAll(field: field, pid: 1, planned: []) { _ in true } }
        #expect(range != nil && ex.selectedAll == nil)
    }

    /// A launch asked for but not started yet does not start.
    @Test func aStopWhileTheAppNameIsLookedUpOpensNothing() {
        let ex = Executor(mode: .drive, poster: RecordingPoster())
        var stopped = false, opened = false
        ex.resolveOpen = { _ in stopped = true; return .app(path: "/nowhere/Slow.app") }
        ex.performOpen = { _, _ in opened = true; return nil }
        #expect(!ex.run(until: { stopped }) { ex.execute(.open(target: "Slow"), mapping: nil) }.ok && !opened)
    }

    @Test func atExitNothingIsPressedAgain() {
        let poster = RecordingPoster(), ex = Executor(mode: .drive, poster: poster)
        #expect(ex.execute(.hold(key: "shift"), mapping: nil).ok)
        ex.releaseAtExit()
        #expect(!ex.execute(.press(keys: ["a"]), mapping: nil).ok)
        #expect(poster.log.map(\.0.kind) == [.keyDown, .keyUp])
    }

    /// Stops from another thread at any moment of a chord: whatever went down
    /// came up, and nothing goes down after the stop.
    @Test func aStopAtAnyMomentLeavesNothingDown() async {
        final class Flag: @unchecked Sendable {
            let lock = NSLock()
            var on = false
            var isOn: Bool { lock.withLock { on } }
            func set() { lock.withLock { on = true } }
        }
        let queue = DispatchQueue(label: "test.exec")
        for i in 0..<300 {
            let poster = RecordingPoster(), ex = Executor(mode: .drive, poster: poster), flag = Flag()
            queue.async {
                _ = ex.run(until: { flag.isOn }) {
                    var out = ExecOutcome(ok: true, via: "noop")
                    for _ in 0..<500 where out.ok { out = ex.execute(.press(keys: ["shift", "option", "a"]), mapping: nil) }
                    return out
                }
            }
            usleep(useconds_t(i))
            flag.set()
            ex.releaseAll()
            let atStop = poster.log.count
            queue.sync {}
            var down = [String]()
            for (e, _) in poster.log { if e.kind == .keyDown { down.append(e.key!) } else { down.removeAll { $0 == e.key } } }
            #expect(poster.log.count == atStop && down.isEmpty && ex.held.isEmpty)
        }
    }
}
