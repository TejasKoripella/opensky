import CoreGraphics
import Foundation

/// Freefall's own windows as the drive-mode click check sees them. AppKit
/// state lives on the main thread, but commands run on the input queue, and
/// `ClientSession.halt` waits on that queue from main, so the check cannot
/// ask main. The overlay publishes here instead and the check reads a copy.
public enum OwnWindows {
    private static let lock = NSLock()
    private static var clickThrough: Set<Int> = []
    private static var takingClicks: [String: [CGRect]] = [:]

    /// Record whether window `number` ignores mouse events right now.
    public static func set(_ number: Int, ignoresMouseEvents: Bool) {
        guard number > 0 else { return }
        lock.lock()
        defer { lock.unlock() }
        if ignoresMouseEvents { clickThrough.insert(number) } else { clickThrough.remove(number) }
    }

    /// Parts of click-through windows that still take clicks (Quartz global
    /// points), e.g. the overlay's pill, which turns mouse events on as soon
    /// as the pointer reaches it. Each `source` (the pill, the drawings)
    /// keeps its own list.
    public static func setTakingClicks(_ rects: [CGRect], source: String = "pill") {
        lock.lock()
        defer { lock.unlock() }
        takingClicks[source] = rects
    }

    private static func pillCovers(_ points: [CGPoint]) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return (takingClicks["pill"] ?? []).contains { r in points.contains(where: r.contains) }
    }

    /// Points a click is waiting for, until the overlay picks them up.
    private static var wanted: [CGPoint] = []

    /// The pill sits at the top of the screen, over tabs and address bars.
    /// When it covers a point about to be clicked, ask the overlay to move it
    /// and wait briefly. This never lets a click through: the caller still
    /// checks what is on top, and refuses if the pill did not move in time
    /// (the main thread may be waiting for this queue).
    static func makeWay(for points: [CGPoint], timeout: Double = 0.2) {
        guard !Thread.isMainThread, pillCovers(points) else { return }
        lock.lock()
        wanted = points
        lock.unlock()
        let deadline = Date().addingTimeInterval(timeout)
        while pillCovers(points), Date() < deadline { usleep(4000) }
    }

    static func takeWanted() -> [CGPoint] {
        lock.lock()
        defer { lock.unlock() }
        defer { wanted = [] }
        return wanted
    }

    public static func snapshot() -> (clickThrough: Set<Int>, takingClicks: [CGRect]) {
        lock.lock()
        defer { lock.unlock() }
        return (clickThrough, takingClicks.keys.sorted().flatMap { takingClicks[$0] ?? [] })
    }

    /// The drawing layer's windows and whether frames may show them
    /// (Settings > Drawings: "Let the model see its drawings"). Read by the
    /// capture filter.
    private static var drawWindows: [UInt32] = []
    private static var drawVisible = true

    public static func setDrawWindows(_ ids: [UInt32], visible: Bool) {
        lock.lock()
        defer { lock.unlock() }
        drawWindows = ids
        drawVisible = visible
    }

    public static func drawLayer() -> (ids: [UInt32], visible: Bool) {
        lock.lock()
        defer { lock.unlock() }
        return (drawWindows, drawVisible)
    }
}
