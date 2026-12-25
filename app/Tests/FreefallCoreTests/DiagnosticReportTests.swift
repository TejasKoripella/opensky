import Foundation
import Testing
@testable import FreefallCore

/// `safeLines` scrubs only the lines it returns. These compare it with the
/// plain version, which scrubbed every line first and cut afterwards.
@Suite struct DiagnosticReportTests {
    static let secret = "saved-key-0123456789"
    static let home = "/Users/someone"

    /// The algorithm before it was made fast, kept word for word.
    static func plain(_ text: String, secrets: [String], limit: Int) -> (lines: [String], left: Int) {
        var kept: [String] = []
        var left = 0
        var inTraceback = false
        for raw in text.split(separator: "\n", omittingEmptySubsequences: true).map(String.init) {
            let line = raw.trimmingCharacters(in: CharacterSet(charactersIn: "\r"))
            if line.hasPrefix("Traceback (most recent call last)") {
                inTraceback = true
                kept.append(line)
                continue
            }
            if inTraceback {
                if line.hasPrefix(" ") || line.hasPrefix("\t") {
                    kept.append(DiagnosticReport.scrub(line, secrets: secrets, home: home))
                    continue
                }
                inTraceback = false
                kept.append(DiagnosticReport.scrub(line, secrets: secrets, home: home))
                continue
            }
            if let safe = plainAllowed(line) {
                kept.append(DiagnosticReport.scrub(safe, secrets: secrets, home: home))
            } else {
                left += 1
            }
        }
        if kept.count > limit {
            left += kept.count - limit
            kept = Array(kept.suffix(limit))
        }
        return (kept, left)
    }

    static func plainAllowed(_ line: String) -> String? {
        if let m = line.firstMatch(of: #/^task (\S+) (\w+)(?:: (.*))?$/#) {
            let head = "task \(m.1) \(m.2)"
            guard m.2 != "done", let message = m.3.map(String.init) else { return head }
            let first = message.range(of: ": ").map { String(message[..<$0.lowerBound]) } ?? message
            let kept = first.trimmingCharacters(in: .whitespaces)
            return kept.isEmpty ? head : "\(head): \(kept)"
        }
        let prefixes = ["brain listening", "freefall ", "provider ", "push to talk:", "refused ", "Could not ",
                        "WARNING", "ERROR", "error:", "warning:"]
        if prefixes.contains(where: { line.hasPrefix($0) }) { return line }
        if line.firstMatch(of: #/^[A-Za-z_][\w.]*(Error|Exception|Warning|Exit|Interrupt)\b/#) != nil { return line }
        return nil
    }

    /// Both versions agree; returns the lines for further checks.
    @discardableResult
    static func same(_ text: String, limit: Int = DiagnosticReport.logLines, _ name: String = "") -> [String] {
        let secrets = [secret, "saved-key-0123", "two\nlines-secret"]
        let new = DiagnosticReport.safeLines(text, secrets: secrets, home: home, limit: limit)
        let old = plain(text, secrets: secrets, limit: limit)
        // Bytes, not ==: Swift calls differently encoded strings equal.
        #expect(new.lines.map { Array($0.utf8) } == old.lines.map { Array($0.utf8) }, "\(name)")
        #expect(new.left == old.left, "\(name)")
        return new.lines
    }

    static let pool = [
        "brain listening on ws://127.0.0.1:8765", "freefall 1.2 in \(home)/app", "provider openai:gpt key \(secret)",
        "push to talk: no speech", "refused run: \"a \\\"typed\\\" line\"", "Could not open 'my title", "WARNING “quoted”",
        "ERROR Authorization: Bearer abcdefghijkl", "error: https://u:pw@host/x?api_key=abcdefgh", "warning: sk-abcdefghijkl",
        "task 1 done: the invoice \(secret)", "task 2 stopped: Task stopped: \(secret)", "task 3 failed: openai:gpt \(secret)",
        "task 4 running", "task 5 failed: ", "task  6 done", "task", "task ", "task 7", " task 8 done", "Task 9 done",
        "task 10 done\r", "task \u{301}1 done", "task é été: ça: va", "task 1 a\u{2028}b", "tasks 1 done", "task\t1 done",
        "Traceback (most recent call last):", "Traceback (most recent call last): \(secret)",
        "  File \"\(home)/x.py\", line 3, in run", "\traise X('\(secret)')", "httpx.ConnectError: 'title' \(secret)",
        "KeyboardInterrupt", "SystemExit: 1", "_a.b.MyWarning: x", "MyErrors: x", "Error", "1Error: x", "é.Error: x",
        "two", "lines-secret", "ERROR two", "INFO: open \(secret)", "someone's words", "\r", "\r\r", "   ", "\u{0}", "",
        "ERROR " + String(repeating: "x", count: 290) + " \(secret)", "ERROR " + String(repeating: "é", count: 400),
    ]

    @Test func everyLineShapeMatchesOnItsOwnAndInATraceback() {
        for line in Self.pool {
            Self.same(line, line)
            Self.same("Traceback (most recent call last):\n  x\n\(line)\n\(line)", line)
        }
    }

    @Test func mixedLogsMatchAroundTheCut() {
        var seed: UInt64 = 7
        func next(_ n: Int) -> Int {
            seed = seed &* 6_364_136_223_846_793_005 &+ 1_442_695_040_888_963_407
            return Int((seed >> 33) % UInt64(n))
        }
        for round in 0..<40 {
            let lines = (0..<next(40)).map { _ in Self.pool[next(Self.pool.count)] }
            let text = lines.joined(separator: round % 5 == 0 ? "\r\n" : "\n")
            for limit in [0, 1, 5] { Self.same(text, limit: limit, "round \(round), limit \(limit)") }
        }
    }

    @Test func secretsNextToTheCutAreRemoved() {
        // 199, 200 and 201 lines after the first secret: kept, just cut, long gone.
        for after in 198...201 {
            let filler = (0..<after).map { "task \($0) running" }
            let kept = Self.same((["ERROR a \(Self.secret)", "ERROR b \(Self.secret)"] + filler).joined(separator: "\n"))
            #expect(kept.count == 200)
            #expect(!kept.joined().contains("saved-key"))
            #expect(kept.contains("ERROR b [redacted]") == (after < 200))
        }
        // A secret with a line break in it across the cut, and a traceback the cut goes through.
        let tail = (0..<199).map { "task \($0) running" }
        Self.same((["ERROR two", "lines-secret", "ERROR x"] + tail).joined(separator: "\n"))
        let frames = ["Traceback (most recent call last):", "  frame \(Self.secret)", "FooError: \(Self.secret)"]
        for drop in 0...3 { Self.same((frames + tail.dropFirst(drop)).joined(separator: "\n")) }
    }

    @Test func emptyAndHugeLogsMatch() {
        for text in ["", "\n", "\n\n\n", "\r\n\r\n"] { #expect(Self.same(text).isEmpty) }
        // One very long line, and a full 64 KB log whose lines are nearly all left out.
        Self.same("ERROR " + String(repeating: "word \(Self.secret) ", count: 400))
        let many = String(repeating: "INFO ok\n", count: 700) + "ERROR \(Self.secret)\n"
        #expect(Self.same(many) == ["ERROR [redacted]"])
        #expect(Self.same(String(repeating: "x", count: 64 * 1024)).isEmpty)
    }
}
