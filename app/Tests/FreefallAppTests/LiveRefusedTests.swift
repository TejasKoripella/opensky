import FreefallCore
import Testing
@testable import FreefallApp

/// #1237: Live is refused while the voice stays on this Mac, and the refusal
/// names the setting that keeps it there. It used to name the "Voice stays on
/// this Mac" switch every time, also when that switch was off.
@MainActor
@Suite struct LiveRefusedTests {
    /// Live asked for and refused: nothing opened, no consent asked.
    func refused(model: String = "", voiceLocal: Bool = false, brain: Bool? = nil) -> (short: String, full: String) {
        let state = onboardingState()
        state.speechModel = model
        state.voiceLocal = voiceLocal
        state.brainReportsVoiceLocal = brain
        state.setLive(true)
        #expect(!state.live && !state.wantsLive && !state.needsDisclosure)
        #expect(state.overlay.model.state == .error && state.answerIsProblem)
        return (state.overlay.model.labelText, state.answer ?? "")
    }

    @Test func aSpeechModelIsNamedInsteadOfTheSwitch() {
        for brain in [nil, false, true] as [Bool?] {
            let said = refused(model: "whisper:small", brain: brain)
            #expect(said.short == "Whisper Small is picked: Live is off")
            #expect(said.full.contains("Settings > Voice > Speech recognition") && said.full.contains("Cloud"))
            #expect(!said.full.contains("Voice stays on this Mac"))  // that switch is off already
            // A brain someone else started ignores the picked model: no promise about where the voice goes.
            #expect(!said.full.contains("on this Mac"))
        }
    }

    @Test func theSwitchIsNamedWhenItIsOn() {
        let said = refused(voiceLocal: true, brain: true)
        #expect(said.short == "Voice stays on this Mac: Live is off")
        #expect(said.full.contains("turn off Voice stays on this Mac") && !said.full.contains("Speech recognition"))
    }

    /// Changing only one of them would leave Live refused.
    @Test func bothAreNamedWhenBothAreOn() {
        let said = refused(model: "parakeet:v3", voiceLocal: true)
        #expect(said.short == "Parakeet v3 is picked: Live is off")
        #expect(said.full.contains("Cloud") && said.full.contains("turn off Voice stays on this Mac"))
    }

    /// Both settings are off and the brain's own config turns speech into
    /// text here: Live asks before the voice goes anywhere, even when its
    /// company was accepted for something else.
    @Test func aBrainThatKeepsTheVoiceAsksFirst() {
        let state = onboardingState()
        state.keyIsSaved = { _ in true }
        state.brainReportsVoiceLocal = true
        state.consent = Disclosure.Consent(accepted: Set(state.recipients(includeLive: true)))
        state.setLive(true)
        #expect(!state.live && state.wantsLive && state.needsDisclosure && !state.disclosureAccepted)
        #expect(state.disclosureText.contains("your voice and") && !state.disclosureText.contains("voice stays"))
        state.liveVoiceAccepted = true
        #expect(state.disclosureAccepted)
    }

    @Test func liveWithoutAKeySaysWhichKeyItNeeds() {
        let state = onboardingState()  // no key saved
        state.brainReportsVoiceLocal = true
        state.setLive(true)
        #expect(!state.live && !state.wantsLive && !state.needsDisclosure)
        #expect(state.overlay.model.labelText == "Live needs an API key")
        #expect(state.answer?.contains("ChatGPT plan") == true)
    }

    @Test func liveUsesTheCompanyWhoseKeyIsSaved() {
        #expect(LiveProviders.usable(nil) { $0 == "OPENAI_API_KEY" } == LiveProviders.openAIDefault)
        #expect(LiveProviders.usable(nil) { _ in true } == LiveProviders.appDefault)
        #expect(LiveProviders.usable("gemini-live:gemini-4-live") { $0 == "OPENAI_API_KEY" } == "gemini-live:gemini-4-live")
        #expect(LiveProviders.keyAccount(LiveProviders.openAIDefault) == "OPENAI_API_KEY")
        #expect(LiveProviders.keyAccount(LiveProviders.appDefault) == "GEMINI_API_KEY")
    }

    @Test func onboardingSaysASpeechModelKeepsLiveOff() {
        let state = onboardingState()
        #expect(!OnboardingView(state: state, flow: .walked(to: .voice)).speechNote.contains("Live"))
        state.speechModel = "whisper:small"
        #expect(OnboardingView(state: state, flow: .walked(to: .voice)).speechNote.contains("Live mode stays off"))
    }
}
