import Foundation
import FreefallCore
import Testing
@testable import FreefallApp

private func step(_ id: String, _ line: String) -> Step {
    Step(id: id, line: line, text: line, status: .done)
}

@Test func aRestartedBrainStartsANewRecordForTheSameTaskID() {
    var tasks: [TaskRecord] = []
    let first = Date(timeIntervalSince1970: 1000)
    TaskBook.update(TaskUpdated(taskID: "1", state: "active", title: "open Google Chrome"), session: "s_a", mode: "background", in: &tasks, now: first)
    TaskBook.record(step("c_000000000001", "press cmd+space"), session: "s_a", in: &tasks)
    TaskBook.update(TaskUpdated(taskID: "1", state: "done", title: "open Google Chrome"), session: "s_a", mode: "background", in: &tasks, now: first.addingTimeInterval(5))

    // The brain restarts: task "1" and command c_000000000001 again.
    let second = Date(timeIntervalSince1970: 2000)
    TaskBook.update(TaskUpdated(taskID: "1", state: "active", title: "search YouTube"), session: "s_b", mode: "drive", in: &tasks, now: second)
    TaskBook.record(step("c_000000000001", "click 10 10"), session: "s_b", in: &tasks)
    TaskBook.update(TaskUpdated(taskID: "1", state: "done", title: "search YouTube"), session: "s_b", mode: "drive", in: &tasks, now: second.addingTimeInterval(3))

    #expect(tasks.count == 2)
    let new = tasks[0], old = tasks[1]
    #expect(new.id != old.id)
    #expect(new.title == "search YouTube" && new.mode == "drive" && new.started == second)
    #expect(new.ended == second.addingTimeInterval(3))
    #expect(new.steps.map(\.line) == ["click 10 10"])
    #expect(old.title == "open Google Chrome" && old.mode == "background" && old.started == first)
    #expect(old.ended == first.addingTimeInterval(5))
    #expect(old.steps.map(\.line) == ["press cmd+space"])
}

@Test func stepsAndClocksIgnoreStaleRecordsFromHistory() {
    // An older record (raw task id, no run) left "active" when the app quit.
    var tasks = [TaskRecord(id: "1", title: "old", state: "active", started: Date(timeIntervalSince1970: 0), mode: "background",
                            steps: [step("c_000000000001", "press cmd+space")])]
    TaskBook.record(step("c_000000000001", "type x"), session: "s_b", in: &tasks)
    #expect(tasks[0].steps.map(\.line) == ["press cmd+space"])
    #expect(TaskBook.stepIndex(cmd: "c_000000000001", session: "s_b", in: tasks) == nil)

    TaskBook.update(TaskUpdated(taskID: "1", state: "active", title: "new"), session: "s_b", mode: "drive", in: &tasks)
    TaskBook.record(step("c_000000000001", "type x"), session: "s_b", in: &tasks)
    #expect(tasks.count == 2)
    #expect(tasks[0].steps.map(\.line) == ["type x"])
    #expect(tasks[1].steps.map(\.line) == ["press cmd+space"])
    #expect(TaskBook.stepIndex(cmd: "c_000000000001", session: "s_b", in: tasks)! == (0, 0))
}

@Test func olderHistoryFilesStillLoad() throws {
    let json = """
    [{"id":"2","title":"open Google Chrome","state":"done","started":700000000,"ended":700000010,"mode":"background","notes":[],
      "steps":[{"id":"c_000000000001","line":"press cmd+space","text":"Pressed cmd+space","status":"done","ok":true,"via":"pid-events"}]}]
    """
    let tasks = try JSONDecoder().decode([TaskRecord].self, from: Data(json.utf8))
    #expect(tasks.count == 1 && tasks[0].id == "2" && tasks[0].run == nil && tasks[0].steps.count == 1)
}

@Test func taskHistoryRetainsOnlyNewestFinishedRunsWithoutDroppingPendingRuns() {
    let start = Date(timeIntervalSince1970: 1000)
    var tasks = (1...200).map { number in
        TaskRecord(id: String(number), title: "Finished", state: "done", started: start, ended: start, mode: "guide")
    }
    tasks += [
        TaskRecord(id: "active", run: "test/active", title: "Active", state: "active", started: start, mode: "guide"),
        TaskRecord(id: "queued", run: "test/queued", title: "Queued", state: "queued", started: start, mode: "guide"),
    ]
    TaskBook.update(TaskUpdated(taskID: "new", state: "done", title: "New"), session: "test", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 202)
    #expect(tasks.first?.title == "New")
    #expect(!tasks.contains { $0.id == "200" })
    #expect(tasks.suffix(2).map(\.id) == ["active", "queued"])

    TaskBook.update(TaskUpdated(taskID: "active", state: "done", title: "Active"), session: "test", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 201)
    #expect(tasks.last?.id == "queued")
}

@Test func anUnfinishedRecordOfAnEarlierSessionCountsTowardTheHistoryLimit() {
    let start = Date(timeIntervalSince1970: 1000)
    // The app quit mid-task last time: that record stays "active" for good.
    let stale = TaskRecord(id: "stale", run: "old/1", title: "Interrupted", state: "active", started: start, mode: "guide")
    var tasks = [stale] + (1...199).map { number in
        TaskRecord(id: String(number), title: "Finished", state: "done", started: start, ended: start, mode: "guide")
    }
    TaskBook.update(TaskUpdated(taskID: "a", state: "done", title: "A"), session: "new", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 200 && tasks.contains { $0.id == "stale" })
    TaskBook.update(TaskUpdated(taskID: "b", state: "active", title: "B"), session: "new", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 201)  // this session's active run is outside the limit
    TaskBook.update(TaskUpdated(taskID: "c", state: "done", title: "C"), session: "new", mode: "guide", in: &tasks, now: start)
    #expect(tasks.count == 201 && tasks.contains { $0.title == "B" })
    #expect(!tasks.contains { $0.id == "199" })
    for n in 0..<200 {
        TaskBook.update(TaskUpdated(taskID: "d\(n)", state: "done", title: "D"), session: "new", mode: "guide", in: &tasks, now: start)
    }
    #expect(!tasks.contains { $0.id == "stale" })
    #expect(tasks.contains { $0.title == "B" && $0.state == "active" })
}

@Test func historyFileKeepsTypedTextOnlyAsItsLength() throws {
    // A password, a card number and plain text, typed by line and by element:
    // the saved bytes hold none of them, only their lengths.
    let values = ["hunter2-Secret", "4111 1111 1111 1111", "lunch at noon"]
    var steps = [Step(id: "c_1", line: "type \"\(values[0])\"", text: Step.words(for: "type \"\(values[0])\""), status: .done)]
    steps.append(Step(id: "c_2", line: "type #4 \"\(values[1])\"", text: Step.words(for: "type #4 \"\(values[1])\""), status: .done))
    steps.append(Step(id: "c_3", line: "type \"\(values[2])\"", text: Step.words(for: "type \"\(values[2])\""), status: .done))
    steps.append(step("c_4", "click 10 10"))
    #expect(steps[0].text.contains(values[0]))  // on screen while the app runs
    // The brain's notes arrive as written (a done summary quoting the password).
    let record = TaskRecord(id: "r", run: "s/1", title: "sign in", state: "done", started: Date(timeIntervalSince1970: 0),
                            mode: "background", notes: ["signed in with \(values[0])"], steps: steps)
    // The instant `type hello world`: the request is itself the typed value.
    let instant = TaskRecord(id: "i", run: "s/2", title: "type hello world", state: "done", started: Date(timeIntervalSince1970: 0),
                             mode: "background", notes: ["instant: type \"hello world\""],
                             steps: [Step(id: "c_5", line: "type \"hello world\"", text: "Typed \"hello world\"", status: .done)])
    let data = try #require(HistoryStore.encoded([record, instant], session: "s"))
    let saved = String(decoding: data, as: UTF8.self)
    for v in values + ["hello world"] { #expect(!saved.contains(v)) }
    let back = try JSONDecoder().decode([TaskRecord].self, from: data)
    #expect(back[0].steps.map(\.line) == ["type [typed 14 chars]", "type #4 [typed 19 chars]", "type [typed 13 chars]", "click 10 10"])
    #expect(back[0].steps.map(\.text).prefix(3) == ["Typed 14 chars", "Typed 19 chars", "Typed 13 chars"])
    #expect(back[0].notes == ["signed in with [typed 14 chars]"])
    #expect(back[0].title == "sign in" && !back[0].titleIsRedacted)
    #expect(back[1].title == "type [typed 11 chars]" && back[1].titleIsRedacted)  // Replay is off for it
}

@Test func aTitleThatOnlyMentionsATypedValueStaysAsAsked() throws {
    // The request is not itself typing: kept whole, so Replay runs it again.
    let title = "email Priya: lunch with Priya at noon is confirmed"
    let record = TaskRecord(id: "r", run: "s/1", title: title, state: "done", started: Date(timeIntervalSince1970: 0),
                            mode: "background", steps: [Step(id: "c_1", line: "type \"lunch with Priya at noon\"", text: "", status: .done)])
    let back = try JSONDecoder().decode([TaskRecord].self, from: try #require(HistoryStore.encoded([record], session: "s")))
    #expect(back[0].title == title && !back[0].titleIsRedacted)
}

/// What `HistoryStore.encoded` wrote before it kept unchanged records' bytes.
private func encodedWhole(_ t: [TaskRecord], session: String?) throws -> [TaskRecord] {
    let d = try JSONEncoder().encode(TaskBook.retainingHistory(t, session: session).map(\.persisted))
    return try JSONDecoder().decode([TaskRecord].self, from: d)
}

@Test func savingOnlyChangedRecordsKeepsTheSameHistory() throws {
    var last: HistoryStore.Encoded = []
    func check(_ t: [TaskRecord], _ what: String) throws {
        let d = try #require(HistoryStore.encoded(t, session: "s", reusing: &last))
        #expect(try JSONDecoder().decode([TaskRecord].self, from: d) == encodedWhole(t, session: "s"), "\(what)")
        // One entry per kept record: nothing of a dropped or cleared task stays.
        #expect(last.map(\.record) == TaskBook.retainingHistory(t, session: "s"), "\(what)")
    }
    let start = Date(timeIntervalSince1970: 0)
    let typed = Step(id: "c_1", line: "type \"hunter2-Secret\"", text: "Typed \"hunter2-Secret\"", status: .done)
    // Every record has the same id: older files kept the brain's task ids, which repeat.
    var tasks = (0..<230).map { (n: Int) -> TaskRecord in
        let run: String? = n % 3 == 0 ? nil : "old/\(n)"
        let state = n % 50 == 0 ? "active" : "done"
        return TaskRecord(id: "1", run: run, title: "Task \(n)", state: state, started: start.addingTimeInterval(Double(-n)),
                          mode: "background", notes: ["note \(n)"], steps: [step("c_0", "click 1 \(n)"), typed])
    }
    try check([], "empty")
    try check(tasks, "first")
    try check(tasks, "nothing changed")
    TaskBook.update(TaskUpdated(taskID: "7", state: "active", title: "type hunter2-Secret"), session: "s", mode: "drive", in: &tasks)
    try check(tasks, "a new task, the oldest one dropped")
    TaskBook.record(typed, session: "s", in: &tasks)
    try check(tasks, "a step that makes the title a typed value")
    tasks[0].steps[0].see = 12.5
    try check(tasks, "a clock")
    tasks[0].steps[0].line = "type \"abc\""
    try check(tasks, "a step's line")
    TaskBook.update(TaskUpdated(taskID: "7", state: "done", title: "sign in", notes: ["used abc"]), session: "s", mode: "drive", in: &tasks)
    try check(tasks, "finished")
    // One field at a time, on a record in the middle.
    let edits: [(String, (inout TaskRecord) -> Void)] = [
        ("id", { $0.id = "2" }), ("run", { $0.run = "x" }), ("no run", { $0.run = nil }), ("title", { $0.title = "new" }),
        ("state", { $0.state = "stopped" }), ("started", { $0.started += 1 }), ("ended", { $0.ended = $0.started }),
        ("mode", { $0.mode = "guide" }), ("notes", { $0.notes[0] = "the hunter2-Secret one" }), ("no notes", { $0.notes = [] }),
        ("step", { $0.steps[1].waitedMs = 3 }), ("no steps", { $0.steps = [] }),
    ]
    for (what, edit) in edits {
        edit(&tasks[100])
        try check(tasks, what)
    }
    tasks.swapAt(3, 90)
    try check(tasks, "order")
    tasks.removeSubrange(20..<60)
    try check(tasks, "removed")
    try check([], "cleared")
    try check(tasks, "back")
}

@Test func aRecordThatOnlyLooksEqualIsSavedAgain() throws {
    // Swift calls both spellings of é equal; the file must hold the new one.
    var record = TaskRecord(id: "r", run: "s/1", title: "caf\u{e9}", state: "done", started: Date(timeIntervalSince1970: 0),
                            mode: "background", notes: ["caf\u{e9}"], steps: [step("c_1", "type \"caf\u{e9}\"")])
    var last: HistoryStore.Encoded = []
    _ = try #require(HistoryStore.encoded([record], session: "s", reusing: &last))
    func saved() throws -> TaskRecord {
        try JSONDecoder().decode([TaskRecord].self, from: try #require(HistoryStore.encoded([record], session: "s", reusing: &last)))[0]
    }
    record.title = "cafe\u{301}"
    #expect(Array(try saved().title.unicodeScalars) == Array("cafe\u{301}".unicodeScalars))
    record.steps[0].line = "type \"cafe\u{301}\""
    #expect(try saved().steps[0].line == "type [typed 5 chars]")
    record.notes[0] = "say cafe\u{301}"
    #expect(try saved().notes == ["say [typed 5 chars]"])
}

@Test func aRecordThatCannotBeEncodedSavesNothing() throws {
    var record = TaskRecord(id: "r", run: "s/1", title: "t", state: "done", started: Date(timeIntervalSince1970: 0),
                            mode: "background", steps: [step("c_1", "click 1 1")])
    var last: HistoryStore.Encoded = []
    record.steps[0].see = .infinity
    #expect(HistoryStore.encoded([record], session: "s", reusing: &last) == nil)
    record.steps[0].see = 1
    #expect(HistoryStore.encoded([record], session: "s", reusing: &last) != nil)
}

@Test func onlyTheChangedRecordIsEncodedAgain() throws {
    var tasks = (0..<3).map { n in
        TaskRecord(id: "\(n)", title: "Task \(n)", state: "done", started: Date(timeIntervalSince1970: 0), mode: "background",
                   steps: [step("c_1", "click 1 1")])
    }
    var last: HistoryStore.Encoded = []
    _ = HistoryStore.encoded(tasks, session: "s", reusing: &last)
    for i in last.indices { last[i].json = Data("\"kept\"".utf8) }  // shows whose bytes are used again
    tasks[1].steps[0].see = 5
    _ = HistoryStore.encoded(tasks, session: "s", reusing: &last)
    #expect(last.map { $0.json == Data("\"kept\"".utf8) } == [true, false, true])
}
