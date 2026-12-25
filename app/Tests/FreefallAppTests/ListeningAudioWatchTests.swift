import Foundation
@testable import FreefallClient
import FreefallCore
import Testing
@testable import FreefallApp

private struct MicFailure: Error {}

private final class FakeMic: MicrophoneStreaming {
    var onChunk: ((Data) -> Void)?
    var onLevel: ((Double) -> Void)?
    var deviceID: UInt32?
    var boostQuietSpeech = false
    var startError: Error?
    var initialChunk: Data?
    private(set) var starts = 0
    private(set) var stops = 0

    func start() throws {
        starts += 1
        if let startError { throw startError }
        if let initialChunk { emit(initialChunk) }
    }

    func stop() { stops += 1 }

    func emit(_ data: Data = Data([0, 0])) { onChunk?(data) }
}

@MainActor
private func watchState(_ mic: FakeMic) -> AppState {
    KeychainStore.service = "ai.freefall.listening-watch-tests"
    let suite = "ai.freefall.app.listening-watch-tests"
    let store = UserDefaults(suiteName: suite)!
    store.removePersistentDomain(forName: suite)
    let s = AppState(store: store, mic: mic)
    s.keyIsSaved = { _ in false }
    s.chatgptSignIn = .chatgpt
    s.agentAccounts = [.codex: .signedIn, .claude: .missing, .antigravity: .missing]
    s.speechModel = ""
    s.provider = "OpenAI"
    s.model = "gpt-6-luna"
    s.captureMode = .screen
    s.voiceOn = true
    s.consent = Disclosure.Consent(accepted: Set(s.recipients(includeLive: true)))
    s.startAudioWatch = { _ in { } }  // no timer in tests: tests call the check directly
    s.readPermissions = { .init(screenRecording: true, accessibility: true, microphone: .allowed) }
    s.recordReadiness = { _ in }
    s.session = ClientSession(config: SessionConfig())
    s.status = .connected
    return s
}

// MARK: - Pure watchdog

@Test func watchWarnsOnceAfterNoAudioAndRecoversWhenAudioReturns() {
    var watch = MicrophoneAudioWatch(timeout: 2)
    watch.start(now: 10)
    let beforeTimeout = watch.check(now: 11.9)
    #expect(!beforeTimeout)
    let first = watch.check(now: 12)
    #expect(first)
    let repeatTick = watch.check(now: 15)
    #expect(!repeatTick, "one warning per stall, not one per tick")
    let recovered = watch.pcm(now: 16)
    #expect(recovered, "audio ends the warned stall")
    let again = watch.pcm(now: 16.1)
    #expect(!again, "normal audio after recovery is not another recovery")
    let early = watch.check(now: 17.9)
    #expect(!early)
    let nextStall = watch.check(now: 18.1)
    #expect(nextStall, "a new stall warns again once")
}

@Test func watchIgnoresAudioAfterStopAndTracksQuietPCMAsAudio() {
    var watch = MicrophoneAudioWatch(timeout: 2)
    watch.start(now: 0)
    let quiet = watch.pcm(now: 1)
    #expect(!quiet, "silent PCM still counts: it is a callback")
    let quietTick = watch.check(now: 2.9)
    #expect(!quietTick)
    let stalled = watch.check(now: 3.0)
    #expect(stalled)
    watch.stop()
    let stopped = watch.check(now: 10)
    #expect(!stopped)
    let late = watch.pcm(now: 10.1)
    #expect(!late, "late PCM after stop is ignored")
    watch.start(now: 20)
    let freshTick = watch.check(now: 21.9)
    #expect(!freshTick)
    let stalledAgain = watch.check(now: 22)
    #expect(stalledAgain)
}

// MARK: - Push to talk

@MainActor @Test func pushToTalkWarnsWhenNoPCMArrivesAndClearsOnRecovery() {
    let mic = FakeMic()
    let state = watchState(mic)
    var now: TimeInterval = 100
    state.audioClock = { now }

    state.startListening()
    #expect(state.listening && mic.starts == 1)
    #expect(state.overlay.model.state == .listening)

    now += 2.1
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.state == .error)
    #expect(state.overlay.model.labelText == AppState.noAudioWarning)

    // Still stalled: no repeated warning.
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.labelText == AppState.noAudioWarning)

    // Silent PCM still counts and clears the warning back to Listening.
    mic.emit(Data(repeating: 0, count: 1920))
    #expect(state.overlay.model.state == .listening)
    now += 1
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.state == .listening)

    state.stopListening()
    #expect(!state.listening && mic.stops == 1)
    #expect(state.overlay.model.state == .thinking)
}

@MainActor @Test func shortPressStopsWithoutWarningAndLateCallbackIsIgnored() {
    let mic = FakeMic()
    let state = watchState(mic)
    var now: TimeInterval = 10
    state.audioClock = { now }

    state.startListening()
    let oldChunk = mic.onChunk
    now += 1
    state.stopListening()
    #expect(state.overlay.model.state == .thinking)

    now += 5
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.state == .thinking, "a stopped short press never warns")

    state.startListening()
    now += 0.5
    oldChunk?(Data([0, 0]))  // late callback from the earlier capture run
    now += 1.6  // 2.1 s since the new run started, with no new-run PCM
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.state == .error)
    #expect(state.overlay.model.labelText == AppState.noAudioWarning)
    state.stopListening()
}

@MainActor @Test func failedMicStartDoesNotLeaveTheWatchRunning() {
    let mic = FakeMic()
    mic.startError = MicFailure()
    let state = watchState(mic)
    var now: TimeInterval = 0
    state.audioClock = { now }

    state.startListening()
    #expect(!state.listening)
    #expect(state.overlay.model.state == .error)
    #expect(state.overlay.model.labelText == "Microphone unavailable")

    now += 5
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.labelText == "Microphone unavailable")
}

// MARK: - Hands-free

@MainActor @Test func handsFreeTakesOnlyItsOwnAudioAndPreservesTheDraft() async throws {
    let mic = FakeMic()
    let state = watchState(mic)
    let session = try #require(state.session)
    state.handsFree = true
    state.openEar()
    #expect(!state.earOpen, "the mic must wait for local speech authorization")
    state.earAuthorized = true
    state.companion.boostQuietSpeech = true
    state.openEar()
    #expect(state.earOpen && mic.boostQuietSpeech)
    let lateChunk = mic.onChunk
    state.closeEar()
    state.audioClock = { 1 }
    state.openEar()
    state.audioClock = { 2 }
    lateChunk?(Data([0, 0]))
    try await Task.sleep(for: .milliseconds(10))
    #expect(state.earHeardAt == 1)
    mic.emit()
    try await Task.sleep(for: .milliseconds(10))
    #expect(state.earHeardAt == 2)
    #expect(session.connection.sentFrames == 0)
    state.draft = "unfinished"
    let before = session.connection.sentEvents
    state.heard(.run("go to Downloads"))
    #expect(session.connection.sentEvents == before + 1)
    #expect(state.draft == "unfinished")
    state.overlay.model.requestConfirm(id: "c1", summary: "Send the message", countdown: 30)
    state.heard(.run("open Notes"))
    #expect(state.overlay.model.confirm != nil)
    #expect(session.connection.sentEvents == before + 1)
    state.overlay.model.answerConfirm(false)
    state.setHandsFree(false)
    #expect(!state.earOpen && !state.earAuthorized)
}

/// The pill says Listening only while the microphone is open; the call comes
/// back at the next launch unless the user ended it.
@MainActor @Test func aCallShowsListeningAndIsRememberedUntilTheUserEndsIt() async throws {
    let mic = FakeMic()
    let state = watchState(mic)
    let model = state.overlay.model
    state.makeJudge = { { _, _ in true } }
    state.resumeCall()
    #expect(!state.handsFree)  // never on by itself
    #expect(model.restingText == "Ready")

    state.handsFree = true
    state.earAuthorized = true
    state.setCallMode(true)
    state.defaults.set(true, forKey: AppState.callKey)
    state.openEar()
    #expect(model.restingText == "Listening" && model.onCall)
    #expect(state.earJudges && state.ear.judge != nil)
    state.callNeedsName = true
    #expect(!state.earJudges && state.ear.judge == nil)
    state.callNeedsName = false
    #expect(state.earJudges)
    state.status = .connecting
    #expect(model.restingText == "Connecting")
    state.status = .connected

    state.endHandsFree("the microphone is unavailable.")
    #expect(!model.onCall && model.restingText == "Ready")
    #expect(state.defaults.bool(forKey: AppState.callKey))  // a fault is not the user's choice
    state.setCallMode(false)
    #expect(!state.defaults.bool(forKey: AppState.callKey))
}

/// Stop also ends what was said just before it and is still being judged.
@MainActor @Test func stopForgetsWhatWasJustSaid() throws {
    let state = watchState(FakeMic())
    let session = try #require(state.session)
    state.wire(session)
    state.makeJudge = { { _, _ in true } }
    state.handsFree = true
    state.earAuthorized = true
    state.openEar()
    state.ear.job = UUID()
    session.userStop()
    #expect(state.ear.job == nil && state.earOpen)
    state.setHandsFree(false)
}

@MainActor @Test func withoutTheOnDeviceModelACallNeedsTheWakeWord() {
    let state = watchState(FakeMic())
    state.makeJudge = { nil }
    state.handsFree = true
    state.earAuthorized = true
    state.openEar()
    #expect(state.earOpen && !state.earJudges && state.ear.judge == nil)
    state.setHandsFree(false)
}

// MARK: - Live

private func liveReady(_ session: ClientSession) throws {
    session.events.liveState(try JSONDecoder().decode(LiveState.self, from: Data(#"{"on":true,"provider":"fake:x"}"#.utf8)))
}

@MainActor @Test func liveHoldsFirstSyllablesUntilReadyAndAppliesBoostWhileRunning() throws {
    let mic = FakeMic()
    mic.initialChunk = Data([12, 0])
    let state = watchState(mic)
    let session = try #require(state.session)
    state.wire(session)
    state.setLive(true)
    #expect(!mic.boostQuietSpeech)
    state.companion.boostQuietSpeech = true
    #expect(mic.boostQuietSpeech)
    mic.emit()
    #expect(session.connection.sentFrames == 0)
    try liveReady(session)
    #expect(session.connection.sentFrames == 2)
    try liveReady(session)
    mic.emit()
    #expect(session.connection.sentFrames == 3)
    state.setLive(false)
    mic.emit()
    #expect(session.connection.sentFrames == 3)
}

@MainActor @Test func stoppingDuringLiveStartupDropsAudioEvenIfReadyArrivesLate() throws {
    let mic = FakeMic()
    let state = watchState(mic)
    let session = try #require(state.session)
    state.wire(session)
    state.setLive(true)
    mic.emit()
    session.userStop()
    #expect(!state.live && mic.stops == 1)
    try liveReady(session)
    #expect(session.connection.sentFrames == 0)
}

@MainActor @Test func slowLiveStartDoesNotReplayATruncatedRequest() throws {
    let mic = FakeMic()
    let state = watchState(mic)
    let session = try #require(state.session)
    state.wire(session)
    state.setLive(true)
    for _ in 0..<77 { mic.emit(Data(repeating: 1, count: 1920)) }
    try liveReady(session)
    #expect(session.connection.sentFrames == 0)
    #expect(state.overlay.model.bubble?.text.contains("repeat") == true)
    mic.emit()
    #expect(session.connection.sentFrames == 1)
    state.setLive(false)
}

@MainActor @Test func liveWarnsRecoversAndWarnsAgainOnANewStall() {
    let mic = FakeMic()
    let state = watchState(mic)
    var now: TimeInterval = 50
    state.audioClock = { now }

    state.setLive(true)
    #expect(state.live && mic.starts == 1)

    now += 2.1
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.state == .error)
    #expect(state.overlay.model.labelText == AppState.noAudioWarning)

    mic.emit(Data(repeating: 0, count: 1920))
    #expect(state.overlay.model.state == .listening)

    // The stream stalls again after recovering: warn once more.
    now += 2.1
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.state == .error)
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.state == .error)

    state.endLive(notify: false)
    #expect(!state.live && mic.stops == 1)
    #expect(state.overlay.model.state == .idle)
    now += 5
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.state == .idle, "ended Live never warns")
}

@MainActor @Test func modeChangeThatEndsLiveStopsTheWatch() {
    let mic = FakeMic()
    let state = watchState(mic)
    var now: TimeInterval = 100
    state.audioClock = { now }
    state.autoStartBrain = true
    state.brainURL = "ws://127.0.0.1:8765/v1/session"
    state.ensureBrain = { _, done in done(.failed("The brain could not start.")) }

    state.setLive(true)
    #expect(state.live && mic.starts == 1)

    state.mode = .guide  // closes the session and reconnects; the brain fails
    #expect(!state.live && mic.stops == 1)

    now += 5
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.labelText != AppState.noAudioWarning)
}

// MARK: - A stall that goes on (review round 2)

/// The overlay's own 4 s error reset, run through its real code path.
@MainActor
private func runOverlayErrorReset(_ state: AppState) {
    state.overlay.model.advance(pointer: .zero, now: BuddyModel.now + 5)
}

@MainActor @Test func liveStaysWarnedThroughTheOverlayResetAndThenStops() {
    let mic = FakeMic()
    let state = watchState(mic)
    var now: TimeInterval = 100
    state.audioClock = { now }
    state.setLive(true)

    now += 2.1
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.labelText == AppState.noAudioWarning)

    runOverlayErrorReset(state)
    #expect(state.overlay.model.state == .idle)  // the reset ran
    now += 0.25
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.state == .error, "the warning stays while the stall goes on")
    #expect(state.overlay.model.labelText == AppState.noAudioWarning)
    #expect(state.live && mic.stops == 0)

    now = 100 + AppState.micStopAfter - 0.1
    state.checkMicrophoneAudio()
    #expect(state.live, "not stopped before micStopAfter")

    now = 100 + AppState.micStopAfter
    state.checkMicrophoneAudio()
    #expect(!state.live && mic.stops == 1, "Live ends")
    #expect(state.overlay.model.state == .error)
    #expect(state.overlay.model.labelText == AppState.liveMicStopped)

    now += 30
    state.checkMicrophoneAudio()  // stopped: nothing more
    #expect(mic.stops == 1)
}

@MainActor @Test func pushToTalkStaysWarnedThroughTheOverlayResetAndThenStops() {
    let mic = FakeMic()
    let state = watchState(mic)
    var now: TimeInterval = 10
    state.audioClock = { now }
    state.startListening()

    now += 2.1
    state.checkMicrophoneAudio()
    runOverlayErrorReset(state)
    now += 0.25
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.labelText == AppState.noAudioWarning)

    now = 10 + AppState.micStopAfter
    state.checkMicrophoneAudio()
    #expect(!state.listening && mic.stops == 1, "push to talk stops listening")
    #expect(state.overlay.model.labelText == AppState.talkMicStopped)
}

@MainActor @Test func soundAfterTheOverlayResetShowsListeningAgain() {
    let mic = FakeMic()
    let state = watchState(mic)
    var now: TimeInterval = 50
    state.audioClock = { now }
    state.setLive(true)

    now += 2.1
    state.checkMicrophoneAudio()
    runOverlayErrorReset(state)
    #expect(state.overlay.model.state == .idle)

    mic.emit(Data(repeating: 0, count: 1920))
    #expect(state.overlay.model.state == .listening, "the mic is hearing again")
    now = 50 + AppState.micStopAfter + 1
    state.checkMicrophoneAudio()
    #expect(state.live, "sound came back: no stop")
    state.endLive(notify: false)
}

@MainActor @Test func theFirstWarningNeverAnswersAPendingConfirmation() {
    let mic = FakeMic()
    let state = watchState(mic)
    var now: TimeInterval = 0
    state.audioClock = { now }
    state.setLive(true)
    var answers: [(String, Bool)] = []
    state.overlay.model.onConfirm = { answers.append(($0, $1)) }

    // The question is already up when the stall is first noticed.
    state.overlay.model.requestConfirm(id: "c1", summary: "Send the email", countdown: 30)
    now += 2.1
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.state == .waiting && state.overlay.model.confirm != nil)
    #expect(answers.isEmpty, "the warning did not answer it")

    // Once the user answers (here: no) and the pill is free, the warning shows.
    state.overlay.model.answerConfirm(false)
    #expect(state.overlay.model.confirm == nil)
    state.overlay.model.set(state: .idle)
    now += 0.25
    state.checkMicrophoneAudio()
    #expect(state.overlay.model.labelText == AppState.noAudioWarning)
    state.endLive(notify: false)
}

@MainActor @Test func aPendingConfirmationIsNeverOverriddenByTheMicState() {
    let mic = FakeMic()
    let state = watchState(mic)
    var now: TimeInterval = 0
    state.audioClock = { now }
    state.setLive(true)

    now += 2.1
    state.checkMicrophoneAudio()
    state.overlay.model.requestConfirm(id: "c1", summary: "Send the email", countdown: 30)
    #expect(state.overlay.model.state == .waiting)

    now += 0.25
    state.checkMicrophoneAudio()  // the warning does not cover the question
    #expect(state.overlay.model.state == .waiting && state.overlay.model.confirm != nil)
    mic.emit(Data(repeating: 0, count: 1920))  // nor does the recovery
    #expect(state.overlay.model.state == .waiting && state.overlay.model.confirm != nil)
    state.endLive(notify: false)
}
