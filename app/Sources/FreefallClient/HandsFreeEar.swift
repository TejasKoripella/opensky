import Foundation
import FreefallCore

/// Hands-free mode's ear: takes the open microphone, cuts it into utterances,
/// turns each into text on this Mac and says what to do with it (`WakeGate`).
/// No audio leaves this Mac, and what was said without the wake word is
/// dropped as soon as it is read. Main thread only.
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

    public init(recognizer: OnDeviceRecognizer) { self.recognizer = recognizer }

    /// Forget everything heard so far, before or after the microphone is ours.
    public func reset() {
        cutter = UtteranceCutter()
        gate = WakeGate()
        waiting = []
        job = nil
        failures = 0
    }

    public func feed(_ chunk: Data) {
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
            if action != .ignore { onAction?(action) }
            else if WakeWord.isStop(text), allowBareStop() { onAction?(.stop) }
        case .failure(let error):
            if !Self.isSilence(error) { failed(error.localizedDescription) }
        }
        next()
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
