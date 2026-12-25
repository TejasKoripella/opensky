import CoreGraphics
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Password manager windows are black in every frame, unless Settings turns
/// it off. The window is a FixtureApp-sized rect named like 1Password.
@Suite struct PasswordManagerMaskTests {
    static let area = SecureFieldMaskTests.area  // 80x60 pt at (-240, 40), 160x120 px
    static let vault = CGRect(x: -220, y: 45, width: 20, height: 12)

    func frame(hide: Bool) throws -> [UInt8] {
        var frames = [CapturedFrame]()
        var options = CaptureOptions()
        options.hidePasswordManagers = hide
        let capture = ScreenCapturer(options: options, clock: SessionClock()) { frames.append($0) }
        capture.secureFields = { _ in .mask([]) }
        capture.passwordManagerWindows = { [Self.vault] }
        capture.emit(try SecureFieldMaskTests.white(), width: 160, height: 120, changed: [], area: Self.area)
        return MaskTests.luma(try #require(frames.first).jpeg).px
    }

    @Test func passwordManagerWindowsAreBlackByDefault() throws {
        #expect(CaptureOptions().hidePasswordManagers)
        let px = try frame(hide: true)
        #expect(px[20 * 160 + 60] < 10)  // (-220, 45) pt -> (40, 10) px, 40x24 px
        #expect(px[96 * 160 + 60] > 240)  // the rest of the screen is untouched
    }

    @Test func turnedOffTheWindowIsSentAsItIs() throws {
        #expect(try frame(hide: false)[20 * 160 + 60] > 240)
    }

    @Test func aVaultThatClosedSinceTheLastReadIsStillHiddenInThisFrame() throws {
        // The list read for the last frame named the vault; it is gone from
        // the list read now, after the frame arrived. The frame may still show
        // it, so both lists are blacked out.
        var frames = [CapturedFrame]()
        let capture = ScreenCapturer(options: CaptureOptions(), clock: SessionClock()) { frames.append($0) }
        capture.secureFields = { _ in .mask([]) }
        var lists: [[CGRect]] = [[Self.vault], []]
        capture.passwordManagerWindows = { lists.removeFirst() }
        #expect(capture.hiddenWindows() == [Self.vault])
        capture.emit(try SecureFieldMaskTests.white(), width: 160, height: 120, changed: [], area: Self.area)
        #expect(MaskTests.luma(try #require(frames.first).jpeg).px[20 * 160 + 60] < 10)
    }

    @Test func privateModeEmitSharesOneWindowListSnapshot() throws {
        var frames = [CapturedFrame]()
        var options = CaptureOptions()
        options.mode = .app
        options.targetApp = String(getpid())
        options.cropToTarget = false
        let capture = ScreenCapturer(options: options, clock: SessionClock()) { frames.append($0) }
        capture.bound = try #require(ProcessIdentity.of(getpid()))
        capture.display = Self.area
        capture.fullDisplay = Self.area
        capture.secureFields = { _ in .mask([]) }

        let target = CGRect(x: -230, y: 45, width: 60, height: 40)
        let vaultWindow: [String: Any] = [
            kCGWindowOwnerPID as String: NSNumber(value: Int32(999_999)),
            kCGWindowOwnerName as String: "1Password",
            kCGWindowName as String: "Vault",
            kCGWindowLayer as String: 0,
            kCGWindowIsOnscreen as String: true,
            kCGWindowBounds as String: Self.vault.dictionaryRepresentation as NSDictionary,
        ]
        let targetWindow: [String: Any] = [
            kCGWindowOwnerPID as String: getpid(),
            kCGWindowOwnerName as String: "FixtureApp",
            kCGWindowName as String: "FixtureApp",
            kCGWindowLayer as String: 0,
            kCGWindowIsOnscreen as String: true,
            kCGWindowBounds as String: ["X": target.minX, "Y": target.minY,
                                        "Width": target.width, "Height": target.height] as [String: CGFloat],
        ]
        var windowListCalls = 0
        capture.onScreenWindows = {
            windowListCalls += 1
            return [vaultWindow, targetWindow]
        }

        capture.emit(try SecureFieldMaskTests.white(), width: 160, height: 120, changed: [], area: Self.area)
        #expect(windowListCalls == 1)
        let frame = try #require(frames.first)
        #expect(frame.windows == 1)
        let px = MaskTests.luma(frame.jpeg).px
        #expect(px[20 * 160 + 60] < 10)   // 1Password vault inside the target window is blacked out
        #expect(px[60 * 160 + 100] > 240) // visible part of the target window is untouched
        #expect(px[110 * 160 + 10] < 10)  // outside the target window is masked black
    }
}
