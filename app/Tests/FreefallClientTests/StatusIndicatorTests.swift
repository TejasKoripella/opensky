import Combine
import CoreGraphics
import Foundation
import SwiftUI
import Testing
@testable import FreefallClient

/// The cloud, the cursor and the indicator at the top of the screen.
@MainActor
@Suite(.serialized) struct StatusIndicatorTests {
    let screen = CGRect(x: 0, y: 0, width: 1440, height: 900)
    let pill = CGRect(x: 660, y: 80, width: 120, height: 30)
    var underPill: CGPoint { CGPoint(x: pill.midX, y: pill.midY) }

    func working() -> BuddyModel {
        let m = BuddyModel()
        m.followPointer = false
        m.setLabel("Working")
        m.pillRect = pill
        return m
    }

    /// Clicks land where the painted tip is.
    @Test func theCursorsTipIsTheHotspot() {
        let box = CGRect(x: 0, y: 0, width: 28, height: 28)
        let p = CursorShape().path(in: box)
        #expect(p.contains(CGPoint(x: 3.2, y: 3.2)))
        #expect(!p.contains(CGPoint(x: 2.8, y: 2.8)))
        #expect(box.contains(p.boundingRect.insetBy(dx: -1.5, dy: -1.5)))  // with its white edge
    }

    @Test func theCloudFillsItsBox() {
        let box = CGRect(x: 0, y: 0, width: 100, height: 100)
        let r = CloudShape().path(in: box).boundingRect
        #expect(box.insetBy(dx: -0.01, dy: -0.01).contains(r) && r.width > 90 && r.height > 90)
    }

    @Test func itMovesOffAPointFreefallActsOn() {
        let m = working()
        m.makeWay(for: [CGPoint(x: 200, y: 500)], screen: screen)
        #expect(m.place == .middle && m.pillRect == pill)  // nothing in the way
        m.makeWay(for: [underPill], screen: screen)
        #expect(m.place == .right && m.pillRect == nil)  // measured again at the new place
        m.set(state: .idle)
        #expect(m.place == .middle)
    }

    @Test func itPicksAPlaceClearOfEveryPoint() {
        let m = working()
        let right = CGPoint(x: screen.width * 0.78, y: underPill.y)
        m.makeWay(for: [underPill, right], screen: screen)
        #expect(m.place == .left)
    }

    /// Cancel and Now never slide away from under the user's hand.
    @Test func aQuestionStaysPut() {
        let m = working()
        m.requestConfirm(id: "c", summary: "Press Send", countdown: 10)
        m.pillRect = pill
        m.makeWay(for: [underPill], screen: screen)
        #expect(m.place == .middle && m.pillRect == pill)
    }

    /// Always up with a status; at rest it has no Stop and takes no clicks.
    @Test func atRestItSaysSoAndLetsClicksThrough() {
        let m = working()
        #expect(m.indicatorText == "Working" && m.pillTakesClicks)
        m.set(state: .idle)
        #expect(m.indicatorText == "Ready" && !m.pillTakesClicks)
        m.restingText = "Not connected"
        #expect(m.indicatorText == "Not connected")
    }

    /// On a call Stop stays up; at rest it hangs up, but never by a press
    /// meant for the task that just ended.
    @Test func onACallStopEndsTheTaskThenTheCall() {
        let m = working()
        var stops = 0, hangUps = 0
        m.onStop = { stops += 1 }
        m.onHangUp = { hangUps += 1 }
        m.onCall = true
        m.pressStop()
        #expect(stops == 1 && hangUps == 0)
        m.set(state: .idle)
        #expect(m.showsStop && m.pillTakesClicks)
        m.pressStop()
        #expect(stops == 1 && hangUps == 0)
        m.lastStateChange -= 2
        m.pressStop()
        #expect(stops == 1 && hangUps == 1)
        m.onCall = false
        #expect(!m.showsStop && !m.pillTakesClicks)
    }

    /// The executor waits for the pill to move, and only for so long: a pill
    /// that stays keeps blocking the click.
    @Test func theExecutorAsksAndNeverBypasses() async {
        defer { OwnWindows.setTakingClicks([]) }
        let point = underPill
        OwnWindows.setTakingClicks([pill])
        await Task.detached { OwnWindows.makeWay(for: [point], timeout: 0.05) }.value
        #expect(OwnWindows.takeWanted() == [point])
        #expect(OwnWindows.snapshot().takingClicks.contains(pill))

        let waiting = Task.detached { () -> Double in
            let start = Date()
            OwnWindows.makeWay(for: [point], timeout: 5)
            return Date().timeIntervalSince(start)
        }
        while OwnWindows.takeWanted().isEmpty { await Task.yield() }
        OwnWindows.setTakingClicks([])
        #expect(await waiting.value < 4)
    }
}

/// The indicator is always up, so what the overlay does at rest it does all
/// day. A new pose redraws every screen's overlay.
@MainActor
@Suite struct RestingOverlayTests {
    /// Poses published while `m` takes `seconds` of 60 Hz steps from `start`.
    func redraws(_ m: BuddyModel, from start: Double, seconds: Double) -> Int {
        var n = 0
        let c = m.objectWillChange.sink { n += 1 }
        defer { c.cancel() }
        for i in 1...Int(seconds * 60) { m.advance(pointer: CGPoint(x: i, y: i), now: start + Double(i) / 60) }
        return n
    }

    func resting() -> (BuddyModel, Double) {
        let m = BuddyModel()
        m.followPointer = false
        let t = BuddyModel.now
        m.advance(pointer: .zero, now: t - 5)
        _ = redraws(m, from: t - 5, seconds: 5)  // let the cursor fade out
        return (m, t)
    }

    @Test func atRestNothingIsDrawnAgain() {
        let (m, t) = resting()
        #expect(redraws(m, from: t, seconds: 10) == 0)
    }

    @Test func aTaskAQuestionInkAndABubbleStillAnimate() {
        let starts: [(BuddyModel) -> Void] = [
            { $0.set(state: .working) },
            { $0.requestConfirm(id: "c", summary: "Press Send", countdown: 60) },
            { $0.draw(.init(shape: "circle", rect: .zero, color: .red, until: BuddyModel.now + 60)) },
            { $0.say("hello there") },
        ]
        for start in starts {
            let (m, t) = resting()
            start(m)
            #expect(redraws(m, from: t, seconds: 1) >= 60)
        }
    }

    /// Something that appears after a long rest is not drawn as if it were old.
    @Test func whatAppearsAfterARestStartsAtItsBeginning() throws {
        let m = BuddyModel()
        m.followPointer = false
        m.advance(pointer: .zero, now: BuddyModel.now - 100)
        m.requestConfirm(id: "c", summary: "Press Send", countdown: 10)
        #expect(try #require(m.confirm).remaining(at: m.pose.time) <= 10.05)
        m.set(state: .done)
        #expect(m.pose.time - (try #require(m.burstStart)) > -0.05)
    }
}
