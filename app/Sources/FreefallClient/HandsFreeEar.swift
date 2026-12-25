import Foundation
import FreefallCore

/// Hands-free mode's ear: takes the open microphone, cuts it into utterances,
/// turns each into text on this Mac and says what to do with it (`WakeGate`).
/// With a `judge` (call mode) no wake word is needed: what was meant for
/// Freefall runs. No audio leaves this Mac, and everything else that was said
/// is dropped as soon as it is read. Main thread only.
public final class HandsFreeEar {
    public var onAction: ((WakeGate.Action) -> Void)?
    /// A plain "stop" can interrupt a task. All other requests still
    /// require the wake word or its short follow-up window.
    public var allowBareStop: () -> Bool = { false }
    /// The wake word was said and no request followed.
    public var onExpired: (() -> Void)?
    /// Speech recognition keeps failing; the reason, for the user.
    public var onBroken: ((String) -> Void)?
    public var locale: Locale = .current
    /// Decides without the wake word; nil: only the wake word counts.
    public var judge: Addressee.Judge?
    /// Freefall is reading an answer aloud: it must not obey its own voice.
    public var ownVoice: () -> Bool = { false }

    /// A follow-up ("no, the other one") makes sense this long, in seconds.
    static let followUp = 20.0
    /// Failures in a row (not "no speech") before giving up.
    static let failureLimit = 4
    /// Seconds of audio one recognition may take.
    static let patience = 15.0
    /// Utterances kept while one is being read; older ones are dropped.
    static let backlog = 3

    let recognizer: OnDeviceRecognizer
    var cutter = UtteranceCutter()
    var gate = WakeGate()
    var waiting: [UtteranceCutter.Utterance] = []
    /// The recognition under way: a late answer to an older one is ignored.
    var job: UUID?
    var jobSince = 0.0
    var failures = 0
    var ownVoiceAt = -Double.infinity
    var lastRequest: (text: String, at: Double)?

    public init(recognizer: OnDeviceRecognizer) { self.recognizer = recognizer }

    /// Forget everything heard so far, before or after the microphone is ours.
    public func reset() {
        cutter = UtteranceCutter()
        gate = WakeGate()
        waiting = []
        job = nil
        failures = 0
        ownVoiceAt = -Double.infinity
        lastRequest = nil
    }

    public func feed(_ chunk: Data) {
        if ownVoice() { ownVoiceAt = cutter.time }
        if let said = cutter.feed(chunk) {
            waiting.append(said)
            if waiting.count > Self.backlog { waiting.removeFirst() }
        }
        if job != nil, cutter.time - jobSince > Self.patience {
            job = nil
            failed("Speech recognition did not answer.")
        }
        next()
        if job == nil, waiting.isEmpty, !cutter.speaking, let until = gate.openUntil, cutter.time > until {
            gate.close()
            onExpired?()
        }
    }

    func next() {
        guard job == nil, !waiting.isEmpty else { return }
        let said = waiting.removeFirst()
        let id = UUID()
        job = id
        jobSince = cutter.time
        let recognizer = recognizer
        let locale = locale
        Task { [weak self] in
            let result: Result<String, Error>
            do { result = .success(try await recognizer.transcribe(said.pcm, locale: locale)) } catch { result = .failure(error) }
            DispatchQueue.main.async { [weak self] in self?.finish(id, said, result) }
        }
    }

    func finish(_ id: UUID, _ said: UtteranceCutter.Utterance, _ result: Result<String, Error>) {
        guard job == id else { return }  // reset, or given up on
        job = nil
        switch result {
        case .success(let text):
            failures = 0
            let action = gate.heard(text, start: said.start, now: cutter.time)
            if action != .ignore {
                act(action)
            } else if WakeWord.isStop(text) {
                if allowBareStop() { act(.stop) }
            } else if let judge, said.start > ownVoiceAt + 0.3 {
                let last = lastRequest.flatMap { said.start - $0.at < Self.followUp ? $0.text : nil }
                if PlainCommand.matches(text, followUp: last != nil) {
                    act(.run(text))
                } else if text.split(whereSeparator: \.isWhitespace).count >= 2 {
                    job = id  // the next utterance waits its turn
                    jobSince = cutter.time
                    Task { [weak self] in
                        let mine = await judge(text, last)
                        DispatchQueue.main.async { [weak self] in
                            guard let self, self.job == id else { return }
                            self.job = nil
                            if mine { self.act(.run(text)) }
                            self.next()
                        }
                    }
                    return
                }
            }
        case .failure(let error):
            if !Self.isSilence(error) { failed(error.localizedDescription) }
        }
        next()
    }

    func act(_ action: WakeGate.Action) {
        if case .run(let request) = action { lastRequest = (request, cutter.time) }
        onAction?(action)
    }

    func failed(_ why: String) {
        failures += 1
        guard failures >= Self.failureLimit else { return }
        failures = 0
        onBroken?(why)
    }

    /// Noise that held no words: normal with an open microphone.
    static func isSilence(_ error: Error) -> Bool {
        if (error as? OnDeviceSpeechError) == .nothingHeard { return true }
        let e = error as NSError
        return e.domain == "kAFAssistantErrorDomain" && [203, 1110].contains(e.code)  // "Retry", "No speech detected"
    }
}
