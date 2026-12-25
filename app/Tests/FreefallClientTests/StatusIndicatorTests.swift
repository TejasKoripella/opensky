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
