import ApplicationServices
import CoreGraphics
import Foundation
import Testing

@testable import FreefallClient
@testable import FreefallCore

/// Batched attribute reads against a stand-in app (no Accessibility calls):
/// the same elements, snapshots and password fields as one read at a time,
/// also when the app cannot batch, times out or answers oddly. One test at a
/// time: together they would keep a small machine from the timing tests.
@Suite(.serialized) struct AXBatchTests {
    /// A tree whose reads cost time on its own clock. Handles are made
    /// locally from made-up pids and never sent to a process.
    final class App {
        var attrs: [[String: CFTypeRef]] = []
        var parent: [Int] = []
        var handles: [AXUIElement] = []
        var index: [AXUIElement: Int] = [:]
        var clock = 0.0
        var readCost = 1.0, extra = 0.2  // a batch of n costs readCost * (1 + extra * (n - 1))
        var calls = 0
        var reads: [(node: Int, name: String)] = []
        /// Replaces a batch's answer: (nth batch, node, names, the honest answer).
        var fault: ((Int, Int, [String], [CFTypeRef]) -> (AXError, [CFTypeRef]?))?
        var batches = 0
        /// Elements that never answer, and when the whole app stops answering:
        /// each read or batch then costs `timeout`.
        var hung: Set<Int> = [], hangAt = Double.infinity, timeout = 80.0
        /// Runs before every read, to change the tree during a scan.
        var onRead: ((Int) -> Void)?
        func hangs(_ i: Int) -> Bool {
            onRead?(i)
            guard clock >= hangAt || hung.contains(i) else { return false }
            clock += timeout
            return true
        }
        /// When `oneByOne` got to each password field: any later deadline finds it.
        var found: [Double] = []

        @discardableResult func add(_ up: Int, _ role: String, subrole: String? = nil, title: CFTypeRef? = nil,
                                    _ frame: CGRect? = CGRect(x: 10, y: 10, width: 40, height: 20), more: [String: CFTypeRef] = [:]) -> Int {
            var a = more
            a[kAXRoleAttribute] = role as CFString
            a[kAXSubroleAttribute] = subrole.map { $0 as CFString }
            a[kAXTitleAttribute] = title
            if var p = frame?.origin, var s = frame?.size {
                a[kAXPositionAttribute] = AXValueCreate(.cgPoint, &p)
                a[kAXSizeAttribute] = AXValueCreate(.cgSize, &s)
            }
            let el = AXUIElementCreateApplication(pid_t(9_000_000 + handles.count))
            index[el] = handles.count
            handles.append(el)
            attrs.append(a)
            parent.append(up)
            if up >= 0 {
                let kids = attrs[up][kAXChildrenAttribute] as? [AXUIElement] ?? []
                attrs[up][kAXChildrenAttribute] = (kids + [el]) as CFArray
            }
            return handles.count - 1
        }

        var batch: AXBatch {
            AXBatch(one: { el, name in
                self.calls += 1
                self.reads.append((self.index[el]!, name))
                if self.hangs(self.index[el]!) { return nil }
                self.clock += self.readCost
                return self.attrs[self.index[el]!][name]
            }, many: { el, names in
                self.calls += 1
                self.batches += 1
                let i = self.index[el]!
                self.reads += names.map { (i, $0) }
                if self.hangs(i) { return (.cannotComplete, nil) }
                self.clock += self.readCost * (1 + self.extra * Double(names.count - 1))
                let honest = names.map { self.attrs[i][$0] ?? AXBatchTests.error(.noValue) }
                return self.fault?(self.batches, i, names, honest) ?? (.success, honest)
            })
        }
        var unbatched: AXBatch {
            var b = batch
            b.works = false
            return b
        }
        func frame(_ el: AXUIElement) -> SecureFieldMask.AXRead<CGRect> {
            if hangs(index[el]!) { return .failed(.cannotComplete) }
            clock += 2 * readCost
            return batchless(el).map { .value($0) } ?? .absent
        }
        private func batchless(_ el: AXUIElement) -> CGRect? {
            let a = attrs[index[el]!]
            guard let p = a[kAXPositionAttribute], let s = a[kAXSizeAttribute] else { return nil }
            return AXNode.rect(p, s)
        }
        func scan(_ b: AXBatch, maxNodes: Int = 1500, deadline: Double = .infinity) -> SecureFieldMask.Scan {
            clock = 0; calls = 0; batches = 0; reads = []
            return SecureFieldMask.scan(windows: [handles[0]], maxNodes: maxNodes, end: deadline, batch: b,
                                        frame: { self.frame($0) }, now: { self.clock })
        }
        func walk(_ b: AXBatch, limit: Int = 300) -> [AXSearch.Listed] {
            calls = 0; batches = 0; reads = []
            let display = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1000, heightPt: 800, scale: 1)
            return AXSearch.walk(windows: [AXNode(handles[0])], transient: [], Mapping(shotW: 1000, shotH: 800, display: display),
                                 limit: limit, maxNodes: 4000, batch: b)
        }
    }

    static func error(_ e: AXError) -> CFTypeRef {
        var e = e
        return AXValueCreate(.axError, &e)!
    }

    struct Seeded: RandomNumberGenerator {
        var x: UInt64
        mutating func next() -> UInt64 {
            x = x &* 6_364_136_223_846_793_005 &+ 1_442_695_040_888_963_407
            return x ^ (x >> 31)
        }
    }

    /// Tests that loop over many of these yield between them: on a machine
    /// with few cores they would starve the tests that wait in real time.
    static func randomApp(_ seed: UInt64) -> App {
        var g = Seeded(x: seed &* 7919 &+ 1)
        let app = App()
        app.add(-1, "AXWindow", title: "Main" as CFString, CGRect(x: 0, y: 0, width: 1000, height: 800))
        let titles: [CFTypeRef?] = [nil, "Send" as CFString, "" as CFString, 42 as CFNumber, kCFBooleanTrue, kCFNull]
        let wide = Int.random(in: 0..<3, using: &g) == 0
        for i in 1..<Int.random(in: 30...260, using: &g) {
            let up = wide && i > 5 ? Int.random(in: 0..<5, using: &g) : Int.random(in: max(0, i - 8)..<i, using: &g)
            let secure = Int.random(in: 0..<9, using: &g) == 0
            let role = secure ? "AXTextField" : ["AXGroup", "AXGroup", "AXButton", "AXStaticText", "AXTextField", "AXWebArea", "AXLink"].randomElement(using: &g)!
            var more: [String: CFTypeRef] = [:]
            if Bool.random(using: &g) { more[kAXEnabledAttribute] = [kCFBooleanFalse, kCFBooleanTrue, 0 as CFNumber, "no" as CFString].randomElement(using: &g)! }
            if Bool.random(using: &g) { more[kAXValueAttribute] = [7.5 as CFNumber, "typed" as CFString, kCFNull].randomElement(using: &g)! }
            if Bool.random(using: &g) { more[kAXHelpAttribute] = "Help \(i)" as CFString }
            app.add(up, role, subrole: secure ? "AXSecureTextField" : nil, title: titles.randomElement(using: &g)!,
                    i % 11 == 0 ? nil : CGRect(x: i, y: i, width: 20 + i, height: 10), more: more)
        }
        return app
    }

    typealias Fault = (Int, Int, [String], [CFTypeRef]) -> (AXError, [CFTypeRef]?)
    static let faults: [Fault?] = [
        nil,
        { _, _, _, _ in (.notImplemented, nil) },  // the app cannot batch
        { n, _, _, v in n == 9 ? (.cannotComplete, nil) : (.success, v) },  // one timeout
        { n, _, _, v in (.success, n == 9 ? Array(v.dropFirst()) : v) },  // one answer short
        { n, _, _, v in (.success, n == 9 ? nil : v) },
        { n, i, _, v in i % 5 == 2 ? (.invalidUIElement, nil) : (.success, v) },
        { n, i, _, v in (.success, v.enumerated().map { ($0 + i) % 4 == 1 ? error(.cannotComplete) : $1 }) },  // single values fail
        { _, _, _, v in (.success, v.enumerated().map { $0 % 2 == 1 ? kCFNull : $1 }) },
        { _, _, names, v in (.success, zip(names, v).map { $0 == kAXSubroleAttribute ? error(.noValue) : $1 }) },  // says "no subrole"
        { _, _, names, v in (.success, zip(names, v).map { $0 == kAXRoleAttribute ? error(.attributeUnsupported) : $1 }) },
        { _, _, names, v in  // wrong types
            (.success, zip(names, v).map { [kAXRoleAttribute, kAXSubroleAttribute, kAXChildrenAttribute].contains($0) ? 5 as CFNumber : $1 })
        },
    ]

    // MARK: the element walk

    @Test func theWalkListsTheSameAsOneReadAtATimeWhateverTheBatchAnswers() async {
        for seed in 0..<60 {
            await Task.yield()  // see randomApp
            let app = Self.randomApp(UInt64(seed))
            let want = app.walk(app.unbatched)
            for (k, fault) in Self.faults.enumerated() {
                app.fault = fault
                let got = app.walk(app.batch)
                #expect(got.map(\.1) == want.map(\.1), "seed \(seed), fault \(k)")
                #expect(got.map(\.2) == want.map(\.2), "seed \(seed), fault \(k)")
                #expect(got.map { app.index[$0.0.element] } == want.map { app.index[$0.0.element] })
            }
        }
    }

    @Test func aSnapshotKeepsTypesAndAnElementWithoutAFrameIsNotListed() {
        let app = App()
        app.add(-1, "AXWindow")
        app.add(0, "AXButton", title: 42 as CFNumber, more: [kAXEnabledAttribute: kCFBooleanFalse])
        app.add(0, "AXButton", title: kCFBooleanTrue, more: [kAXEnabledAttribute: "?" as CFString])
        app.add(0, "AXButton", title: "No frame" as CFString, nil)
        let snaps = app.walk(app.batch).map(\.2)
        #expect(snaps.map { $0?.name } == ["42\u{1F}\u{1F}\u{1F}", "1\u{1F}\u{1F}\u{1F}"])
        #expect(snaps.map { $0?.enabled } == [false, true])
        #expect(snaps.first??.frame == [10, 10, 40, 20])
    }

    @Test func thePasswordFieldRuleComesBeforeAnyNameOrValue() {
        let app = App()
        app.add(-1, "AXWindow")
        let secure = app.add(0, "AXTextField", subrole: "AXSecureTextField", title: "PIN" as CFString,
                             more: [kAXValueAttribute: "hunter2" as CFString])
        let inside = app.add(secure, "AXButton", title: "Inside" as CFString)
        for fault in Self.faults {
            app.fault = fault
            let got = app.walk(app.batch)
            #expect(got.map(\.1.role) == ["AXSecureTextField"])
            #expect(got.first?.1.title == nil && got.first?.1.value == nil && got.first?.2 == nil)
            let shape: Set = [kAXRoleAttribute, kAXSubroleAttribute, kAXPositionAttribute, kAXSizeAttribute]
            #expect(app.reads.allSatisfy { $0.node != inside && ($0.node != secure || shape.contains($0.name)) })
            _ = app.scan(app.batch)
            #expect(app.reads.allSatisfy { $0.node != inside && ![kAXTitleAttribute, kAXValueAttribute].contains($0.name) })
        }
    }

    @Test func twoCallsAnElementAndOneWastedCallWhenTheAppCannotBatch() {
        let app = App()
        app.add(-1, "AXWindow")
        for i in 0..<50 { app.add(0, "AXButton", title: "B\(i)" as CFString) }
        _ = app.walk(app.batch)
        #expect(app.calls == 2 * 51)
        _ = app.walk(app.unbatched)
        let single = app.calls
        app.fault = { _, _, _, _ in (.cannotComplete, nil) }
        _ = app.walk(app.batch)
        #expect(app.calls == single + 1)
    }

    // MARK: the password-field scan

    /// The scan as it was, one read per attribute: what the batched one must match.
    static func oneByOne(_ app: App, maxNodes: Int = 1500, deadline: Double = .infinity) -> SecureFieldMask.Scan {
        app.clock = 0
        app.calls = 0
        let read = app.batch.one
        app.found = []
        var out = SecureFieldMask.Scan(rects: [])
        func tagged(_ els: [AXUIElement]) -> [(AXUIElement, String)] {
            var tagged: [(AXUIElement, String)] = []
            for el in els {
                if app.clock >= deadline { out.capped = true; break }
                tagged.append((el, read(el, kAXRoleAttribute) as? String ?? ""))
            }
            return tagged.filter { $0.1 != "AXWebArea" } + tagged.filter { $0.1 == "AXWebArea" }
        }
        var stack = tagged([app.handles[0]])
        var seen = 0
        while let (el, role) = stack.popLast() {
            guard seen < maxNodes, app.clock < deadline else { out.capped = true; break }
            seen += 1
            let start = app.clock
            if ElementContext.isSecure(role: role, subrole: read(el, kAXSubroleAttribute) as? String ?? "") {
                if case .value(let f) = app.frame(el) { out.rects.append(f); app.found.append(start) }
                continue
            }
            stack += tagged(read(el, kAXChildrenAttribute) as? [AXUIElement] ?? [])
        }
        return out
    }

    @Test func theScanFindsTheSameFieldsAndCapWhateverTheBatchAnswers() async {
        for seed in 0..<60 {
            await Task.yield()  // see randomApp
            let app = Self.randomApp(UInt64(seed))
            for cap in [1500, 25] {
                let want = Self.oneByOne(app, maxNodes: cap)
                for (k, fault) in Self.faults.enumerated() {
                    app.fault = fault
                    #expect(app.scan(app.batch, maxNodes: cap) == want, "seed \(seed), cap \(cap), fault \(k)")
                }
            }
        }
    }

    /// Out of time, the scan has found at least every field the old one had,
    /// also in long lists and when each extra attribute costs 20% or 50% more.
    /// It says it is complete only when it saw everything.
    @Test func atEveryDeadlineTheScanHasSeenAtLeastAsMuch() async {
        for seed in 0..<60 {
            await Task.yield()  // see randomApp
            let app = Self.randomApp(UInt64(seed))
            // The old scan finds one field more just past each of these, and
            // is complete at the end: no other deadline asks more of the new one.
            let all = Self.oneByOne(app), found = app.found, end = app.clock
            for extra in [0, 0.2, 0.5] {
                await Task.yield()
                app.extra = extra
                for (k, at) in found.enumerated() {
                    let new = app.scan(app.batch, deadline: at + 0.01)
                    #expect(Array(new.rects.prefix(k + 1)) == Array(all.rects.prefix(k + 1)), "seed \(seed), extra \(extra), field \(k)")
                    #expect(new.capped || new.rects == all.rects)
                }
                #expect(app.scan(app.batch, deadline: end + 0.01) == all, "seed \(seed), extra \(extra)")
            }
        }
    }

    /// The same when batches fail, take a timeout to fail or leave values out,
    /// and when elements, or from some moment the whole app, do not answer.
    @Test func noFaultOrTimeoutLeavesAFieldUnmaskedThatOneReadAtATimeMasked() async {
        for seed in 0..<30 {
            await Task.yield()  // see randomApp
            let app = Self.randomApp(UInt64(seed))
            var g = Seeded(x: UInt64(seed) &+ 99)
            app.extra = 0.5
            let slow: Fault = { n, _, _, v in
                guard n % 9 == 4 else { return (.success, v) }
                app.clock += app.timeout
                return (.cannotComplete, nil)
            }
            for (k, fault) in (Self.faults + [slow]).enumerated() {
                app.fault = fault
                app.hung = k % 2 == 1 ? Set((0..<2).map { _ in Int.random(in: 1..<app.handles.count, using: &g) }) : []
                // Only where no batch fails first: time lost before the app
                // stops cannot be given back.
                app.hangAt = k == 0 || k == 8 ? Double(Int.random(in: 20..<500, using: &g)) : .infinity
                let all = Self.oneByOne(app), found = app.found
                guard let n = found.indices.randomElement(using: &g) else { continue }
                for i in [n, found.count - 1] {
                    let new = app.scan(app.batch, deadline: found[i] + 0.01)
                    #expect(all.rects.prefix(i + 1).allSatisfy(new.rects.contains), "seed \(seed), fault \(k), field \(i)")
                }
            }
        }
    }

    @Test func aFieldThatBecomesAPasswordFieldBeforeItsTurnIsMasked() {
        let app = App()
        app.add(-1, "AXWindow")
        var up = 0
        for _ in 0..<6 { up = app.add(up, "AXGroup") }  // savings, so what follows is read ahead
        let field = app.add(up, "AXTextField")
        let last = app.add(up, "AXButton")  // walked first
        app.onRead = { if $0 == last, app.reads.contains(where: { $0.node == field }) {
            app.attrs[field][kAXSubroleAttribute] = "AXSecureTextField" as CFString
        } }
        #expect(app.scan(app.batch).rects.count == 1)
    }

    @Test func aLoopInTheTreeEndsAtTheLimit() {
        let app = App()
        app.add(-1, "AXWindow")
        let group = app.add(0, "AXGroup")
        app.add(group, "AXTextField", subrole: "AXSecureTextField")
        app.attrs[group][kAXChildrenAttribute] = [app.handles[2], app.handles[0]] as CFArray
        let want = Self.oneByOne(app, maxNodes: 200)
        #expect(want.capped)
        #expect(app.scan(app.batch, maxNodes: 200) == want)
        // As deep as the limit: no recursion, and the field at the end is found.
        let deep = App()
        deep.add(-1, "AXWindow")
        for i in 0..<1498 { deep.add(i, "AXGroup") }
        deep.add(1498, "AXTextField", subrole: "AXSecureTextField")
        #expect(deep.scan(deep.batch) == SecureFieldMask.Scan(rects: [CGRect(x: 10, y: 10, width: 40, height: 20)]))
    }

    @Test func aTreeTakesAboutOneCallAnElement() {
        let app = App()
        app.add(-1, "AXWindow")
        for _ in 0..<20 {
            let row = app.add(0, "AXRow")
            for _ in 0..<4 { app.add(app.add(row, "AXCell"), "AXStaticText") }
        }
        let want = Self.oneByOne(app)
        #expect(app.calls == 3 * app.handles.count)
        #expect(app.scan(app.batch) == want)
        #expect(app.calls < app.handles.count * 5 / 4)
    }

    // MARK: queries the brain gave up on

    @MainActor @Test func aQueryOlderThanTheBrainsWaitIsSkippedAndAFreshOneAnswered() async throws {
        var cfg = SessionConfig()
        cfg.inputTap = false
        cfg.captureEnabled = false
        cfg.targetApp = "no-such-app-\(UUID().uuidString)"  // nothing is read
        let s = ClientSession(config: cfg)
        var answered: [String] = []
        s.events.axQuery = { q, _, _ in answered.append(q.query_id) }
        s.axWork.suspend()  // a slow walk is running
        s.axQueryLimit = 0.05
        s.answerAX(AXQuery(query_id: "old", app: nil))
        try await Task.sleep(nanoseconds: 100_000_000)
        s.axQueryLimit = 30
        s.answerAX(AXQuery(query_id: "fresh", app: nil))
        s.axWork.resume()
        for _ in 0..<200 where answered.isEmpty { try await Task.sleep(nanoseconds: 10_000_000) }
        #expect(answered == ["fresh"])
    }
}
