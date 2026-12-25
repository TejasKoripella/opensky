import AppKit
import FreefallClient
import FreefallCore

/// Hands-free: the microphone stays open, and "Skydive" starts a request.
/// Everything until then happens on this Mac; the request itself goes to the
/// model as text, like a typed one. Push to talk and Live borrow the
/// microphone and give it back. Off at every launch.
extension AppState {
    /// No sound for this long means the microphone went away (unplugged, sleep).
    static let earStallSeconds = 5.0

    func setHandsFree(_ on: Bool) {
        guard on != handsFree else { return }
        guard on else {
            handsFree = false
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
        let speech = earSpeech
        Task { @MainActor [weak self] in
            let allowed = await speech.authorize()
            guard let self, self.handsFree else { return }
            guard allowed else {
                self.handsFree = false
                self.notify(.handsFreeNotAllowed, state: .error)
                return
            }
            self.openEar()
        }
    }

    /// Takes the microphone when nothing else uses it.
    func openEar() {
        guard handsFree, !earOpen, !listening, !live else { return }
        ear.reset()
        ear.onAction = { [weak self] in self?.heard($0) }
        ear.onExpired = { [weak self] in
            guard let m = self?.overlay.model, m.state == .listening else { return }
            m.set(state: .idle)
        }
        ear.onBroken = { [weak self] why in self?.endHandsFree(why) }
        mic.deviceID = chosenMicrophone
        mic.onLevel = nil
        mic.onChunk = { [weak self] chunk in
            DispatchQueue.main.async {
                guard let self, self.earOpen else { return }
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
        handsFree = false
        closeEar()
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
            stop()
            if overlay.model.state == .listening { overlay.model.set(state: .idle) }
        case .run(let request):
            let typed = draft  // `ask` clears what the user is typing
            if overlay.model.confirm == nil { overlay.model.set(state: .thinking) }
            ask(request)
            draft = typed
        }
    }
}
