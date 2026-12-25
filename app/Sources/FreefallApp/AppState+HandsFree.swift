import AppKit
import FreefallClient
import FreefallCore

/// Call mode (hands-free): the microphone stays open, like a call. What is
/// meant for Freefall is told apart on this Mac (`Addressee`, or the wake word
/// "Skydive"); only that goes to the model, as text, like a typed request.
/// Push to talk and Live borrow the microphone and give it back. Stays on
/// across launches until the user ends it.
extension AppState {
    static let callKey = "callMode"

    /// The user's own switch: the panel's toggle, or Stop on the pill at rest.
    func setCallMode(_ on: Bool) {
        setHandsFree(on)
        defaults.set(handsFree, forKey: Self.callKey)
    }

    /// At launch: pick the call up again.
    func resumeCall() {
        guard defaults.bool(forKey: Self.callKey), disclosureAccepted else { return }
        setHandsFree(true)
    }

    func chooseJudge() {
        ear.judge = callNeedsName ? nil : makeJudge()
        earJudges = ear.judge != nil
    }

    /// No sound for this long means the microphone went away (unplugged, sleep).
    static let earStallSeconds = 5.0

    func setHandsFree(_ on: Bool) {
        guard on != handsFree else { return }
        guard on else {
            handsFree = false
            earAuthorized = false
            earAuthorization = UUID()
            closeEar()
            if overlay.model.state == .listening { overlay.model.set(state: .idle) }
            return
        }
        guard disclosureAccepted else { needsDisclosure = true; showDisclosure(); return }
        if let problem = checkReadiness(for: .spoken) {
            notify(CompanionNotice(short: problem.short, full: problem.full), state: .error)
            return
        }
        ear.locale = SpeechFallback.locale(voiceLanguage: voiceLanguage)
        guard earSpeech.supportsOnDevice(ear.locale) else { notify(.handsFreeNoLanguage, state: .error); return }
        handsFree = true
        earAuthorization = UUID()
        let authorization = earAuthorization
        let speech = earSpeech
        Task { @MainActor [weak self] in
            let allowed = await speech.authorize()
            guard let self, self.handsFree, self.earAuthorization == authorization else { return }
            guard allowed else {
                self.handsFree = false
                self.defaults.set(false, forKey: Self.callKey)
                self.notify(.handsFreeNotAllowed, state: .error)
                return
            }
            self.earAuthorized = true
            self.openEar()
        }
    }

    /// Takes the microphone when nothing else uses it.
    func openEar() {
        guard handsFree, earAuthorized, !earOpen, !listening, !live else { return }
        let generation = UUID()
        earGeneration = generation
        ear.reset()
        chooseJudge()
        ear.ownVoice = { [weak self] in self?.session?.isSpeaking == true }
        ear.allowBareStop = { [weak self] in
            guard let self else { return false }
            return self.session?.busy == true || self.label == .thinking || self.label == .working
                || self.overlay.model.confirm != nil || !self.pendingText.isEmpty
        }
        ear.onAction = { [weak self] in self?.heard($0) }
        ear.onExpired = { [weak self] in
            guard let m = self?.overlay.model, m.state == .listening else { return }
            m.set(state: .idle)
        }
        ear.onBroken = { [weak self] why in self?.endHandsFree(why) }
        mic.deviceID = chosenMicrophone
        mic.boostQuietSpeech = companion.boostQuietSpeech
        mic.onLevel = { [weak self] level in
            DispatchQueue.main.async {
                guard let self, self.earOpen, self.earGeneration == generation else { return }
                self.overlay.model.setMicLevel(level)
            }
        }
        mic.onChunk = { [weak self] chunk in
            DispatchQueue.main.async {
                guard let self, self.earOpen, self.earGeneration == generation else { return }
                self.earHeardAt = self.audioClock()
                self.ear.feed(chunk)
            }
        }
        do { try mic.start() } catch {
            endHandsFree("the microphone is unavailable.")
            return
        }
        earOpen = true
        earHeardAt = audioClock()
        earWatch?.invalidate()
        earWatch = Timer.scheduledTimer(withTimeInterval: Self.earStallSeconds, repeats: true) { [weak self] _ in
            self?.checkEar()
        }
    }

    func closeEar() {
        earWatch?.invalidate()
        earWatch = nil
        guard earOpen else { return }
        earOpen = false
        mic.stop()
        overlay.model.setMicLevel(0)
        ear.reset()
    }

    /// Push to talk or Live is about to take the microphone. When it does not
    /// get it after all, the ear opens again.
    func lendMicrophone() {
        guard handsFree else { return }
        closeEar()
        DispatchQueue.main.async { [weak self] in self?.openEar() }
    }

    /// The microphone went quiet for good: open it again.
    func checkEar() {
        guard earOpen, audioClock() - earHeardAt >= Self.earStallSeconds else { return }
        closeEar()
        openEar()
    }

    func endHandsFree(_ why: String) {
        setHandsFree(false)
        notify(.handsFreeStopped(why), state: .error)
    }

    func heard(_ action: WakeGate.Action) {
        switch action {
        case .ignore: break
        case .waitForRequest:
            NSSound(named: "Tink")?.play()
            // Leaving Waiting would answer a pending confirmation with no.
            if overlay.model.confirm == nil { overlay.model.set(state: .listening) }
        case .stop:
            ear.reset()
            stop()
            if overlay.model.state == .listening { overlay.model.set(state: .idle) }
        case .run(let request):
            guard overlay.model.confirm == nil else { return }
            let typed = draft  // `ask` clears what the user is typing
            overlay.model.transcript(request)
            overlay.model.set(state: .thinking)
            ask(request)
            draft = typed
        }
    }
}
