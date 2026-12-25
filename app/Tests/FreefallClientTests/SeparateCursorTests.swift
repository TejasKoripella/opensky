import CoreGraphics
import Testing
@testable import FreefallClient

/// The companion as a cursor of its own: it never follows the user's pointer.
@MainActor
@Suite struct SeparateCursorTests {
    func separate() -> BuddyModel {
        let m = BuddyModel()
        m.followPointer = false
        return m
    }

    @Test func itIgnoresTheUsersPointer() {
        let m = separate()
        let start = BuddyModel.now
        m.set(state: .listening)
        m.advance(pointer: CGPoint(x: 10, y: 10), now: start)
        let tip = m.pose.tip
        for i in 1...60 { m.advance(pointer: CGPoint(x: 10 + i * 5, y: 400), now: start + Double(i) / 60) }
        #expect(m.pose.tip == tip)
        #expect(m.pose.presence == 1)
    }

    @Test func itFadesOutWhenIdle() {
        let m = separate()
        let start = BuddyModel.now
        m.set(state: .working)
        m.transcript("open Notes")  // has no time limit of its own
        m.advance(pointer: .zero, now: start)
        m.set(state: .idle)
        for i in 1...240 { m.advance(pointer: .zero, now: start + Double(i) / 60) }
        #expect(m.pose.presence == 0 && m.bubble == nil)
    }

    @Test func itComesBackWhereItLastActed() {
        let screen = CGRect(x: 0, y: 0, width: 1000, height: 800)
        let tip = CGPoint(x: 100, y: 100)
        #expect(BuddyModel.parking(tip: tip, hasActed: true, screen: screen) == tip)
        #expect(BuddyModel.parking(tip: tip, hasActed: false, screen: screen) == CGPoint(x: 500, y: 600))
        #expect(BuddyModel.parking(tip: CGPoint(x: 1500, y: 100), hasActed: true, screen: screen) == CGPoint(x: 500, y: 600))
    }
}
