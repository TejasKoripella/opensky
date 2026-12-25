import Foundation

/// The wake word of hands-free mode, found in the text of one utterance.
/// It counts only at the start: talking about Skydive in the middle of a
/// sentence must not start anything.
public enum WakeWord {
    public static let word = "Skydive"

    public enum Match: Equatable, Sendable {
        case none
        /// The wake word alone: the next thing said is the request.
        case alone
        /// "Skydive, open Notes": the request in the same breath.
        case request(String)
    }

    /// Words people put in front of a name.
    static let lead: Set<String> = ["hey", "hi", "ok", "okay", "yo", "um", "uh"]
    /// How speech recognition writes the one word.
    static let oneWord: Set<String> = ["skydive", "sky-dive"]

    static func bare(_ w: Substring) -> String {
        w.lowercased().trimmingCharacters(in: CharacterSet.alphanumerics.inverted)
    }

    public static func match(_ text: String) -> Match {
        var words = text.split(whereSeparator: \.isWhitespace)
        var leads = 0
        while leads < 2, let first = words.first, lead.contains(bare(first)) {
            words.removeFirst()
            leads += 1
        }
        guard let first = words.first else { return .none }
        if oneWord.contains(bare(first)) {
            words.removeFirst()
        } else if words.count >= 2, bare(first) == "sky", bare(words[1]) == "dive" {
            words.removeFirst(2)
        } else {
            return .none
        }
        while let next = words.first, bare(next).isEmpty { words.removeFirst() }  // a dash or comma on its own
        return words.isEmpty ? .alone : .request(words.joined(separator: " "))
    }

    static let stops: Set<String> = ["stop", "stop it", "stop now", "cancel", "cancel that", "never mind", "nevermind"]

    /// "Skydive, stop" ends the running task instead of starting one.
    public static func isStop(_ request: String) -> Bool {
        let words = request.split(whereSeparator: \.isWhitespace).map(bare).filter { !$0.isEmpty }
        return stops.contains(words.joined(separator: " "))
    }
}

/// Short commands nobody says to a person ("scroll down", "go back"): call
/// mode takes them at once, without asking a model.
public enum PlainCommand {
    static let polite: Set<String> = ["okay", "ok", "now", "and", "then", "please", "so"]
    static let verbs: Set<String> = ["scroll", "click", "zoom", "mute", "unmute", "undo", "redo", "minimize", "maximize"]
    static let pairs: Set<String> = ["go back", "double click", "right click", "press enter", "press return", "press escape",
                                     "press tab", "press space", "press delete"]

    /// Corrections, right after a request ("no, the other one").
    static let corrections = ["not that one", "not this one", "the other one", "the first one", "the second one", "the third one",
                              "the next one", "the last one", "the previous one"]

    /// `followUp`: Freefall took a request a moment ago.
    public static func matches(_ text: String, followUp: Bool = false) -> Bool {
        var words = text.lowercased().split { !$0.isLetter && !$0.isNumber && $0 != "'" }.map(String.init)
        if followUp, words.count <= 6 {
            if words.first == "no" { words.removeFirst() }
            let said = words.joined(separator: " ") + " "
            if corrections.contains(where: { said.hasPrefix($0 + " ") }) { return true }
        }
        while let first = words.first, polite.contains(first) { words.removeFirst() }
        guard let first = words.first, words.count <= 8 else { return false }
        return verbs.contains(first) || (words.count <= 4 && pairs.contains(words.prefix(2).joined(separator: " ")))
    }
}

/// Cuts the open microphone into utterances by loudness, on this Mac. Audio
/// that is not speech is dropped as it comes; only the short run-up before
/// speech is kept. 24 kHz mono PCM16. Pure: time is counted in audio.
public struct UtteranceCutter: Sendable {
    public struct Utterance: Equatable, Sendable {
        public let pcm: Data
        /// When the speech began, in seconds of audio since the start.
        public let start: Double
    }

    public static let rate = 24_000.0
    /// Quiet this long ends an utterance.
    static let endSilence = 0.56
    /// Louder than the room for less than this is a click or a cough.
    static let minSpeech = 0.16
    static let runUp = 0.4
    static let maxLength = 20.0
    /// How far above the room's level speech starts, and stays, in dB.
    static let startAbove = 10.0
    static let stayAbove = 6.0
    /// Nothing quieter than this is ever speech.
    static let quietest = -56.0

    public private(set) var time = 0.0
    public private(set) var speaking = false
    var floor = -68.0
    var before = Data()
    var pcm = Data()
    var start = 0.0
    var loud = 0.0
    var quiet = 0.0
    var peak = 0.0
    var steadyLow = 0.0
    var steadyHigh = 0.0
    var steady = 0.0

    public init() {}

    static func level(_ chunk: Data) -> Double {
        let n = chunk.count / 2
        guard n > 0 else { return -100 }
        var sum = 0.0
        chunk.withUnsafeBytes { raw in
            for i in 0..<n {
                let v = Double(Int16(littleEndian: raw.loadUnaligned(fromByteOffset: i * 2, as: Int16.self))) / 32768
                sum += v * v
            }
        }
        return sum > 0 ? max(-100, 10 * log10(sum / Double(n))) : -100
    }

    /// Adds one chunk (20-40 ms); returns the utterance it completes.
    public mutating func feed(_ chunk: Data) -> Utterance? {
        let seconds = Double(chunk.count / 2) / Self.rate
        guard seconds > 0 else { return nil }
        let db = Self.level(chunk)
        defer { time += seconds }
        guard speaking else {
            if db > max(floor + Self.startAbove, Self.quietest) {
                speaking = true
                start = time
                pcm = before + chunk
                before = Data()
                loud = seconds
                quiet = 0
                peak = db
                steadyLow = db
                steadyHigh = db
                steady = seconds
            } else {
                // The room's level: follows down at once, up slowly.
                floor += (db - floor) * (db < floor ? 0.5 : 0.05)
                floor = max(floor, -75)
                before.append(chunk)
                let keep = Int(Self.runUp * Self.rate) * 2
                if before.count > keep { before = Data(before.suffix(keep)) }
            }
            return nil
        }
        pcm.append(chunk)
        if db > max(floor + Self.stayAbove, Self.quietest) {
            loud += seconds
            quiet = 0
            peak = max(peak, db)
            // A fan can hold the mic open for the entire 20 s limit. Learn
            // a steady room level, either on its own or after a louder word.
            if steady == 0 || max(steadyHigh, db) - min(steadyLow, db) > 2 {
                steadyLow = db
                steadyHigh = db
                steady = 0
            }
            steadyLow = min(steadyLow, db)
            steadyHigh = max(steadyHigh, db)
            steady += seconds
        } else {
            quiet += seconds
            steady = 0
        }
        let full = time + seconds - start >= Self.maxLength
        let constant = steady >= 1.2 && steadyHigh < -25 && (steady >= loud - 0.001 || peak - steadyHigh >= 10)
        guard quiet + 1e-9 >= Self.endSilence || full || constant else { return nil }
        if constant { floor = steadyHigh }
        let done = Utterance(pcm: pcm, start: start)
        let enough = loud - (constant ? steady : 0) + 1e-9 >= Self.minSpeech
        speaking = false
        pcm = Data()
        return enough ? done : nil
    }
}

/// What to do with each utterance: nothing, wait for the request, run it, or
/// stop the task. Pure.
public struct WakeGate: Equatable, Sendable {
    public enum Action: Equatable, Sendable {
        case ignore, waitForRequest, stop
        case run(String)
    }

    /// After the wake word alone, how long the request may take to begin.
    public static let window = 8.0
    /// Seconds of audio until which a request counts without the wake word.
    public private(set) var openUntil: Double?

    public init() {}

    public mutating func close() { openUntil = nil }

    /// `text`: what was said. `start`: when it began. `now`: the audio's time.
    public mutating func heard(_ text: String, start: Double, now: Double) -> Action {
        let open = openUntil.map { start <= $0 } ?? false
        openUntil = nil
        let request: String
        switch WakeWord.match(text) {
        case .alone:
            openUntil = now + Self.window
            return .waitForRequest
        case .request(let r): request = r
        case .none:
            let said = text.trimmingCharacters(in: .whitespacesAndNewlines)
            guard open, !said.isEmpty else { return .ignore }
            request = said
        }
        return WakeWord.isStop(request) ? .stop : .run(request)
    }
}
