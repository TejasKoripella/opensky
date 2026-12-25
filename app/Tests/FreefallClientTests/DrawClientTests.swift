import Combine
import CoreGraphics
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Drawing on screen, client side (docs/draw.md). Offline: no capture, no
/// shown windows, no real screen reads (the window and password-field lookup
/// is a fake), nothing posted.
@MainActor @Suite struct DrawClientTests {
    let m = Mapping(shotW: 1000, shotH: 500, display: DisplayGeometry(id: 1, x: 100, y: 50, widthPt: 500, heightPt: 250, scale: 2))

    /// Returns as soon as `cond` holds; the limit is long because CI Macs can stall for seconds.
    func waitUntil(_ cond: () -> Bool, timeout: Double = 30) async {
        let end = Date().addingTimeInterval(timeout)
        while !cond() && Date() < end { try? await Task.sleep(nanoseconds: 10_000_000) }
    }

    /// A Guide session with an overlay (never shown) and a fake screen.
    func session(fields: [CGRect] = [], mode: InputMode = .guide) -> (ClientSession, Box<[(String, ExecOutcome)]>, Box<[DrawEvent]>) {
        var cfg = SessionConfig()
        cfg.mode = mode
        cfg.inputTap = false
        let s = ClientSession(config: cfg, overlay: OverlayController())
        s.latest = m
        s.drawLookup = { _, _, window in (window ? (id: 9, origin: CGPoint(x: 100, y: 50), pid: 1) : nil, fields) }
        let done = Box<[(String, ExecOutcome)]>([])
        let events = Box<[DrawEvent]>([])
        s.events.commandDone = { c, out in done.value.append((c.line, out)) }
        s.overlay?.drawing.store.onEvent = { events.value.append($0) }
        return (s, done, events)
    }

    final class Box<T> { var value: T; init(_ v: T) { value = v } }

    func run(_ s: ClientSession, _ done: Box<[(String, ExecOutcome)]>, _ lines: [String], mode: String = "guide") async throws {
        let before = done.value.count
        s.queue += lines.enumerated().map { WireCommand(cmdID: "c\(before + $0.offset)", line: $0.element, mode: mode) }
        s.pump()
        await waitUntil { done.value.count == before + lines.count }
        try #require(done.value.count == before + lines.count)  // the tests index into it
    }

    @Test func drawLinesAreShownAndAcknowledged() async throws {
        let (s, done, _) = session()
        let store = try #require(s.overlay?.drawing.store)
        try await run(s, done, [#"box 100 100 200 100 "Save" @save keep"#, #"step 1 300 300 "First""#, "pen 100 400 100 0 0 -50",
                                "answer \"## Export\\n1. File > Export\\n2. Pick PDF\"", "arrow 50 50 300 150 color=blue"])
        #expect(done.value.allSatisfy { $0.1.ok && $0.1.via == "overlay" }, "\(done.value.map(\.1.error))")
        #expect(store.items.count == 5)
        let box = try #require(store.items.first { $0.name == "save" })
        #expect(box.keep && box.window == 9 && abs(box.place.rect.width - 100) < 0.01)  // 200 px = 100 pt
        #expect(store.items.first { $0.spec.shape == .answer }?.keep == true)
        #expect(store.items.first { $0.spec.shape == .arrow }?.spec.color == "blue")
        // erase @id, then clear.
        try await run(s, done, ["erase @save"])
        #expect(store.items.count == 4 && !store.items.contains { $0.name == "save" })
        try await run(s, done, ["clear"])
        #expect(store.items.isEmpty)
        #expect(s.executor.postedCount == 0)
    }

    @Test func drawLinesRunInEveryModeAndPostNothing() async throws {
        for mode in [InputMode.dryRun, .background] {
            let (s, done, _) = session(mode: mode)
            try await run(s, done, [#"box 10 10 50 50 "Next""#], mode: mode.rawValue)
            #expect(done.value.first?.1.ok == true, "\(mode)")
            #expect(s.overlay?.drawing.store.items.count == 1)
            #expect(s.executor.postedCount == 0)
        }
    }

    @Test func neverOverAPasswordField() async throws {
        // The fake app has a password field at 150,100 (global points): line 300 100 in frame px.
        let (s, done, _) = session(fields: [CGRect(x: 240, y: 90, width: 120, height: 24)])
        try await run(s, done, ["box 260 60 200 120", "box 0 0 40 40"])
        #expect(done.value[0].1.error?.hasPrefix("draw_secure_field") == true)
        #expect(done.value[1].1.ok)
        #expect(s.overlay?.drawing.store.items.count == 1)
    }

    @Test func limitsOnScreen() async throws {
        let (s, done, _) = session()
        try await run(s, done, (0...DrawLimits.maxKept).map { "box 10 10 20 20 @k\($0) keep" })
        let errors = done.value.compactMap(\.1.error)
        #expect(errors.count == 1 && errors[0].hasPrefix("draw_limit"))
        #expect(s.overlay?.drawing.store.board.kept == DrawLimits.maxKept)
        try await run(s, done, (0..<30).map { "circle 100 100 \($0 + 5)" })
        #expect(s.overlay?.drawing.store.items.count == DrawLimits.maxOnScreen)
    }

    @Test func pausedDrawingRefusesAndTellsTheBrain() async throws {
        let (s, done, events) = session()
        s.overlay?.drawing.store.setPaused(true)
        try await run(s, done, ["box 10 10 20 20"])
        #expect(done.value[0].1.error?.hasPrefix("draw_paused") == true)
        #expect(events.value.map(\.kind) == ["paused"])
        s.overlay?.drawing.store.setPaused(false)
        #expect(events.value.map(\.kind) == ["paused", "resumed"])
    }

    @Test func escOnceClearsDrawingsAndTheBrainHearsIt() async throws {
        let (s, done, events) = session()
        try await run(s, done, ["box 10 10 20 20 @a keep", #"answer "Hi""#])
        let store = try #require(s.overlay?.drawing.store)
        #expect(store.items.count == 2)
        s.escapePressed()
        #expect(store.items.isEmpty)
        #expect(events.value.last == DrawEvent(kind: .cleared, ids: ["a"], byUser: true))
        // Esc with nothing on screen says nothing.
        s.escapePressed()
        #expect(events.value.count == 1)
        #expect(!s.stopped)  // one Esc never stops the session; Esc twice does (InputArbiter)
    }

    @Test func aClickOnTheOutlineDismissesButTheInsideStaysClickThrough() throws {
        let store = DrawingStore()
        var events: [DrawEvent] = []
        store.onEvent = { events.append($0) }
        let box = DrawItem(spec: DrawSpec(shape: .box, text: "Save", id: "save"),
                           place: DrawPlacement(rect: CGRect(x: 100, y: 100, width: 200, height: 80)), start: 0)
        try store.add(box)
        let t = 1.0
        func hit(_ p: CGPoint, hover: String? = nil) -> DrawHit? {
            DrawHitTest.hit(p, items: store.items, cards: store.cardFrames, hover: hover, time: t, bounds: { _ in nil })
        }
        #expect(hit(CGPoint(x: 100, y: 140)) == .shape(box.id))  // on the left edge
        #expect(hit(CGPoint(x: 200, y: 140)) == nil)  // inside: the app under it gets the click
        #expect(hit(CGPoint(x: 320, y: 140)) == .shape(box.id))  // the label beside the box
        #expect(hit(CGPoint(x: 300, y: 100), hover: box.id) == .close(box.id))  // the close button
        store.cardFrames["x"] = CGRect(x: 500, y: 500, width: 100, height: 100)
        #expect(hit(CGPoint(x: 550, y: 550)) == nil)  // a frame without its card is ignored
        store.dismiss(id: box.id)
        #expect(store.items.isEmpty && events == [DrawEvent(kind: .dismissed, ids: ["save"], byUser: true)])
    }

    @Test func answerCardMarkdownHasNoLiveLinks() {
        let a = AnswerCard.attributed("**Open** [the docs](https://evil.example/x) or <https://evil.example/y>")
        #expect(!a.runs.contains { $0.link != nil })
        #expect(String(a.characters).contains("the docs"))
        #expect(a.runs.contains { $0.inlinePresentationIntent?.contains(.stronglyEmphasized) == true })  // bold stays
    }

    @Test func drawnWordsCarryTheFreefallMark() {
        // Every label pill makes room for the mark before its words.
        let plain = DrawMetrics.textSize("Save", font: DrawMetrics.labelFont, width: 280).width
        #expect(DrawMetrics.labelRect("Save", icon: nil, at: .zero).width == plain + 20 + DrawMetrics.markSpan)
        // Note cards have the "Freefall" header line.
        let text = "Sends to the whole team."
        let body = DrawMetrics.textSize(text, font: DrawMetrics.cardFont, width: DrawMetrics.cardWidth - 36).height
        #expect(DrawMetrics.cardSize(text, icon: nil).height == body + 22 + DrawMetrics.cardHeader)
    }

    @Test func movedIsSentOncePerDrawingAfterItSettles() throws {
        let store = DrawingStore()
        var events: [DrawEvent] = []
        store.onEvent = { events.append($0) }
        var named = DrawItem(spec: DrawSpec(shape: .box, id: "save"), place: DrawPlacement(rect: CGRect(x: 10, y: 10, width: 50, height: 20)), start: 0)
        named.window = 42
        var unnamed = DrawItem(spec: DrawSpec(shape: .box), place: DrawPlacement(rect: CGRect(x: 100, y: 10, width: 50, height: 20)), start: 0)
        unnamed.window = 42
        try store.add(named)
        try store.add(unnamed)
        // A window dragged for a second: 8 tracker ticks a second, 60 frames a second.
        var t = 1.0
        for _ in 0..<8 {
            store.move(window: 42, dx: 5, dy: 0, at: t)
            store.settleMoves(at: t + 0.05)
            t += 0.125
        }
        #expect(events.isEmpty)  // still moving: the brain hears nothing yet
        store.settleMoves(at: t + 0.6)
        #expect(events == [DrawEvent(kind: .moved, ids: ["save"], byUser: false), DrawEvent(kind: .moved, byUser: false)])
        store.settleMoves(at: t + 2)
        #expect(events.count == 2)  // once, not again
        #expect(store.items.first { $0.id == named.id }?.place.rect.minX == 50)
    }

    @Test func capabilitiesSayWhatTheClientDraws() {
        var cfg = SessionConfig()
        #expect(ClientSession(config: cfg).capabilities.contains("draw") == false)  // no overlay (freefall-client)
        let withOverlay = ClientSession(config: cfg, overlay: OverlayController()).capabilities
        #expect(withOverlay.contains("draw") && withOverlay.contains("draw.visible"))
        cfg.drawingsVisible = false
        #expect(!ClientSession(config: cfg, overlay: OverlayController()).capabilities.contains("draw.visible"))
        cfg.drawingsVisible = true
        cfg.captureMode = .app
        cfg.targetApp = "FixtureApp"
        // Private mode frames never hold the drawing layer.
        #expect(!ClientSession(config: cfg, overlay: OverlayController()).capabilities.contains("draw.visible"))
    }

    @Test func hidingDrawingsFromTheModelReachesTheCaptureFilter() {
        let c = DrawOverlayController()
        c.setVisibleToModel(false)
        #expect(OwnWindows.drawLayer().visible == false)
        let f = OwnWindowFilter.choose(includeOwn: false, drawVisible: OwnWindows.drawLayer().visible, drawWindows: [77])
        #expect(!f.shows(77, isOurs: true))  // frames sent to the model exclude the drawing layer
        c.setVisibleToModel(true)
        #expect(OwnWindows.drawLayer().visible)
    }

    @Test func theCompanionFollowsThePen() {
        let b = BuddyModel()
        let pts = [CGPoint(x: 100, y: 100), CGPoint(x: 300, y: 100)]
        let delay = b.trace(pts, duration: 1)
        guard !Theme.Motion.reduce else { #expect(delay == 0); return }
        #expect(delay > 0.5)
        let t0 = BuddyModel.now + delay
        b.advance(pointer: .zero, now: t0 + 0.5)
        #expect(abs(b.pose.tip.x - 200) < 2 && abs(b.pose.tip.y - 100) < 2)
        b.advance(pointer: .zero, now: t0 + 1.2)
        b.advance(pointer: .zero, now: t0 + 1.3)  // done: it stays where the pen stopped
        #expect(abs(b.pose.tip.x - 300) < 2)
    }

    @Test func drawLayerRendersOffscreen() throws {
        // The same view the panels use, rendered without a window (as the screenshots are).
        let items = [
            DrawItem(spec: DrawSpec(shape: .box, text: "Save"), place: DrawPlacement(rect: CGRect(x: 20, y: 20, width: 120, height: 40)), start: 0),
            DrawItem(spec: DrawSpec(shape: .answer, text: "## Hi\n1. One\n2. Two"),
                     place: DrawPlacement(rect: .zero, anchor: .zero), start: 0),
        ]
        let view = DrawLayerContent(items: items, time: 2, bounds: CGRect(x: 0, y: 0, width: 600, height: 400), reduceMotion: true)
        let image = DrawShots.render(view, size: CGSize(width: 600, height: 400), scale: 1)
        #expect(image != nil && image!.width == 600)
    }
}

/// A drawing can stay up for hours (an answer never fades), and every publish
/// of the store draws the whole layer again.
@MainActor @Suite struct RestingDrawingTests {
    let left = DisplayGeometry(id: 901, x: 0, y: 0, widthPt: 800, heightPt: 600, scale: 1)
    let right = DisplayGeometry(id: 902, x: 800, y: 0, widthPt: 800, heightPt: 600, scale: 1)
    let corner = CGPoint(x: 5, y: 595)

    func item(_ shape: DrawShape, start: Double, keep: Bool = false, drawTime: Double = 0.45) -> DrawItem {
        let points = [CGPoint(x: 100, y: 100), CGPoint(x: 200, y: 160), CGPoint(x: 300, y: 100)]
        return DrawItem(id: shape.rawValue, spec: DrawSpec(shape: shape, step: 1, text: "Save", keep: keep),
                        place: DrawPlacement(rect: CGRect(x: 100, y: 100, width: 200, height: 60), points: points),
                        start: start, drawTime: drawTime)
    }

    /// Publishes while `c` takes `seconds` of 60 Hz steps from `start`.
    func redraws(_ c: DrawOverlayController, at p: CGPoint, from start: Double, seconds: Double) -> Int {
        var n = 0
        let s = c.store.objectWillChange.sink { n += 1 }
        defer { s.cancel() }
        for i in 1...Int(seconds * 60) { c.step(pointer: p, now: start + Double(i) / 60) }
        return n
    }

    func controller() -> DrawOverlayController {
        let c = DrawOverlayController()
        c.displays = [left, right]
        c.tracking = true  // never looks at the real windows
        c.step(pointer: corner, now: 0)
        return c
    }

    @Test func aDrawingThatStandsStillIsNotDrawnAgain() throws {
        let c = controller(), t = BuddyModel.now
        for s: DrawShape in [.answer, .box, .step, .pen, .card] { try c.store.add(item(s, start: t, keep: true)) }
        #expect(redraws(c, at: corner, from: t, seconds: 0.3) >= 17)  // drawn on
        _ = redraws(c, at: corner, from: t + 0.3, seconds: 0.7)
        #expect(redraws(c, at: corner, from: t + 1, seconds: 10) == 0)
    }

    /// Added after a long rest, a drawing starts at its beginning.
    @Test func whatIsAddedAfterARestStartsAtItsBeginning() throws {
        let c = controller(), t = BuddyModel.now
        try c.store.add(item(.answer, start: t - 200))
        _ = redraws(c, at: corner, from: t - 100, seconds: 5)
        let new = item(.box, start: BuddyModel.now)
        try c.store.add(new)
        #expect(c.store.now >= new.start && c.store.now - new.start < 0.1)
    }

    @Test func hoverAndMovesAreDrawnAtOnce() throws {
        let c = controller(), t = BuddyModel.now
        var box = item(.box, start: t, keep: true)
        box.window = 7
        try c.store.add(box)
        _ = redraws(c, at: corner, from: t, seconds: 1)
        #expect(redraws(c, at: CGPoint(x: 100, y: 130), from: t + 1, seconds: 1) == 1)
        #expect(c.store.hover == box.id)
        #expect(redraws(c, at: corner, from: t + 2, seconds: 1) == 1)
        var n = 0
        let s = c.store.objectWillChange.sink { n += 1 }
        c.store.move(window: 7, dx: 10, dy: 0, at: t + 3)
        #expect(n == 1)
        s.cancel()
    }

    @Test func anAnswerWithoutATargetFollowsThePointerToAnotherDisplay() throws {
        let c = controller(), t = BuddyModel.now
        let answer = item(.answer, start: t)
        try c.store.add(answer)
        _ = redraws(c, at: corner, from: t, seconds: 1)
        let views = [left, right].map { DrawLayerView(store: c.store, bounds: OverlayGeometry.frame(of: $0), controller: c) }
        #expect(views.map { $0.touches(answer) } == [true, false])
        #expect(redraws(c, at: CGPoint(x: 1595, y: 595), from: t + 1, seconds: 1) == 1)
        #expect(views.map { $0.touches(answer) } == [false, true])
        #expect(redraws(c, at: corner, from: t + 2, seconds: 1) == 1)
        #expect(views.map { $0.touches(answer) } == [true, false])
    }
}

/// The layer is drawn again only when the store publishes. Whatever happens,
/// the picture from the last publish must be the one that drawing every frame
/// gives (as before): the same random events go to the store and to a plain
/// board that expires on every tick and reads the time and pointer live.
@MainActor @Suite struct StillLikeAlwaysRedrawnTests {
    struct Look: Equatable {
        var item: DrawItem, opacity: Double, progress: Double
    }
    struct Picture: Equatable {
        var displays: [[Look]], hover: String?
    }
    struct Random: RandomNumberGenerator {
        var state: UInt64
        mutating func next() -> UInt64 {  // SplitMix64: the same numbers for a seed on every Mac
            state &+= 0x9E37_79B9_7F4A_7C15
            var z = state
            z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
            z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
            return z ^ (z >> 31)
        }
    }

    // Far from where other tests click: `step` tells OwnWindows about hovered drawings.
    static let origin = CGPoint(x: 20000, y: 20000)
    static func display(_ id: UInt32, _ x: Double, _ y: Double, _ w: Double, _ h: Double) -> DisplayGeometry {
        DisplayGeometry(id: id, x: origin.x + x, y: origin.y + y, widthPt: w, heightPt: h, scale: 1)
    }
    static let arrangements = [[display(1, 0, 0, 800, 600), display(2, 800, 0, 800, 600)], [display(1, 0, 0, 800, 600)],
                               [display(2, 0, 0, 1000, 700), display(1, -800, 50, 800, 600), display(3, 0, 700, 1000, 500)]]
    static let shapes = DrawShape.allCases.filter { $0 != .erase } + [.answer, .answer, .answer]  // the ones that follow the pointer

    @Test(arguments: 1...10) func aStillPictureIsAlwaysTheCurrentOne(seed: UInt64) {
        let frames = 200  // few: other tests wait for the main thread meanwhile
        var r = Random(state: seed)
        let c = DrawOverlayController(), store = c.store
        c.tracking = true  // never looks at the real windows
        var board = DrawBoard(), hover: String?, paused = false  // drawn every frame
        var views: [DrawLayerView] = [], published = true, screen = Picture(displays: [], hover: nil)
        let sub = store.objectWillChange.sink { published = true }
        defer { sub.cancel(); store.clear(byUser: false); c.step(pointer: Self.origin, now: 0) }
        func rearrange() {  // as `rebuild`: new panels, drawn from the store as it is
            c.displays = Self.arrangements.randomElement(using: &r)!
            views = c.displays.map { DrawLayerView(store: store, bounds: OverlayGeometry.frame(of: $0), controller: c) }
            published = true
        }
        func look(_ i: DrawItem, _ t: Double) -> Look { Look(item: i, opacity: i.opacity(at: t), progress: i.progress(at: t)) }
        func somewhere() -> CGPoint {
            CGPoint(x: Self.origin.x + .random(in: -850...1700, using: &r), y: Self.origin.y + .random(in: -50...1250, using: &r))
        }
        rearrange()
        var t = BuddyModel.now, pointer = somewhere(), n = 0, redraws = 0
        for tick in 1...frames {
            if Double.random(in: 0...1, using: &r) < 0.2 {
                let any = board.items.randomElement(using: &r)
                switch Int.random(in: 0..<20, using: &r) {
                case 0..<9:
                    let shape = Self.shapes.randomElement(using: &r)!, p = somewhere()
                    let points = [p, CGPoint(x: p.x + 60, y: p.y + 40), CGPoint(x: p.x + 120, y: p.y)]
                    n += 1
                    let i = DrawItem(id: "\(n)", spec: DrawSpec(shape: shape, step: 1, text: "Save", id: Bool.random(using: &r) ? "@\(n % 5)" : nil,
                                                               keep: Int.random(in: 0..<4, using: &r) == 0),
                                     place: DrawPlacement(rect: CGRect(x: p.x, y: p.y, width: 120, height: 40), points: points, anchor: p),
                                     start: t + [0, 0, 0.4].randomElement(using: &r)!, drawTime: [0, 0.45, 2].randomElement(using: &r)!,
                                     window: [nil, 7, 8].randomElement(using: &r)!)
                    try? store.add(i)
                    if !paused { _ = try? board.add(i) }
                case 9: if let any { store.dismiss(id: any.id); board.dismiss(id: any.id) }
                case 10: if let name = any?.name { store.erase(name: name); board.erase(name: name) }
                case 11:
                    let area = CGRect(origin: somewhere(), size: CGSize(width: 300, height: 200))
                    store.erase(touching: area)
                    board.erase(touching: area)
                case 12: store.dismiss(window: 8, byUser: true); board.dismiss(window: 8)
                case 13, 14: store.move(window: 7, dx: 9, dy: -4, at: t); board.move(window: 7, dx: 9, dy: -4)
                case 15:
                    if let any {
                        let place = any.place.offsetBy(dx: 30, dy: 20)
                        store.setPlace(id: any.id, place, at: t)
                        board.setPlace(id: any.id, place)
                    }
                case 16: rearrange()
                case 17:
                    paused.toggle()
                    store.setPaused(paused)
                    if paused { board.clear() }
                case 18: if Bool.random(using: &r) { store.clear(byUser: true); board.clear() }
                default: t += [-0.5, 1, 5.95, 6.5, 3600].randomElement(using: &r)!  // a stall, a Mac asleep, a clock set back
                }
            }
            if Double.random(in: 0...1, using: &r) < 0.1 {
                let edge = board.items.randomElement(using: &r).map { CGPoint(x: $0.place.rect.minX, y: $0.place.rect.midY) }
                pointer = Bool.random(using: &r) ? edge ?? somewhere() : somewhere()
            }
            t += [1.0 / 60, 1.0 / 60, 0.15].randomElement(using: &r)!

            // Every frame, as before. `hover` of a drawing that left is dropped, as `forget` does.
            board.expire(at: t)
            if !board.items.contains(where: { $0.id == hover }) { hover = nil }
            let hit = DrawHitTest.hit(pointer, items: board.items, cards: [:], hover: hover, time: t, bounds: c.bounds(for:))
            switch hit {
            case .shape(let i)?, .close(let i)?: hover = i
            default: hover = nil
            }
            let current = Picture(displays: c.displays.map { d in
                board.items.filter { i in
                    let free = i.spec.shape == .answer
                    if i.isCard { return OverlayGeometry.display(for: free ? pointer : i.place.anchor, in: c.displays)?.id == d.id }
                    let f = OverlayGeometry.frame(of: d)
                    return f.intersects(i.place.rect.insetBy(dx: -40, dy: -40)) || f.contains(i.place.anchor)
                }.map { look($0, t) }
            }, hover: hover)

            c.step(pointer: pointer, now: t)
            if published {
                published = false
                redraws += 1
                screen = Picture(displays: views.map { v in store.items.filter(v.touches).map { look($0, store.now) } }, hover: store.hover)
            }
            guard screen == current else {
                Issue.record("seed \(seed), frame \(tick): on screen \(screen), should be \(current)")
                return
            }
            // A click between two frames is tested at the store's time.
func click(_ items: [DrawItem], _ hover: String?, _ time: Double) -> DrawHit? {
                DrawHitTest.hit(pointer, items: items, cards: [:], hover: hover, time: time, bounds: c.bounds(for:))
            }
            guard tick % 10 != 0 || click(store.items, store.hover, store.now) == click(board.items, hover, t) else {
                Issue.record("seed \(seed), frame \(tick): a click would hit something else")
                return
            }
        }
        #expect(n > 5 && redraws < frames)  // things came and stood still
    }
}
