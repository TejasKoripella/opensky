import Foundation
import FreefallClient
import FreefallCore
import Testing
@testable import FreefallApp

@MainActor
private func makeState(suite: String) -> (AppState, UserDefaults) {
    KeychainStore.service = "ai.freefall.model-switching-tests"
    AppState.keyPresence.clear()
    let store = UserDefaults(suiteName: suite)!
    store.removePersistentDomain(forName: suite)
    let state = AppState(store: store)
    state.keyIsSaved = { _ in false }
    state.checkCodexSignIn = { done in done() }
    state.listOllamaModels = { done in done([]) }
    return (state, store)
}

@Suite struct ModelSwitchingTests {
    @MainActor @Test func switchModelUpdatesStatePersistsAndRestartsBrainOnce() {
        let (state, store) = makeState(suite: "ai.freefall.tests.switch-basic")
        defer { store.removePersistentDomain(forName: "ai.freefall.tests.switch-basic") }
        var applied = 0
        state.applyBrainSettings = { applied += 1 }

        state.switchModel(provider: "OpenAI", model: "gpt-6.1-terra")
        #expect(state.provider == "OpenAI")
        #expect(state.model == "gpt-6.1-terra")
        #expect(!state.providerPickedForMe)
        #expect(store.string(forKey: "provider") == "OpenAI")
        #expect(store.string(forKey: "model") == "gpt-6.1-terra")
        #expect(applied == 1)

        // Switching to the same provider and model is a no-op.
        state.switchModel(provider: "OpenAI", model: "gpt-6.1-terra")
        #expect(applied == 1)
    }

    @MainActor @Test func switchingProvidersRemembersPreviouslyChosenModels() {
        let (state, store) = makeState(suite: "ai.freefall.tests.switch-remember")
        defer { store.removePersistentDomain(forName: "ai.freefall.tests.switch-remember") }
        state.applyBrainSettings = {}

        state.switchModel(provider: "OpenAI", model: "gpt-6.1-terra")
        state.switchModel(provider: "OpenRouter", model: "google/gemini-4-neon")
        #expect(state.provider == "OpenRouter")
        #expect(state.model == "google/gemini-4-neon")

        // Switching back to OpenAI without specifying a model restores gpt-6.1-terra.
        state.switchModel(provider: "OpenAI")
        #expect(state.provider == "OpenAI")
        #expect(state.model == "gpt-6.1-terra")

        // Switching back to OpenRouter restores google/gemini-4-neon.
        state.switchModel(provider: "OpenRouter")
        #expect(state.provider == "OpenRouter")
        #expect(state.model == "google/gemini-4-neon")
    }

    @MainActor @Test func switchingToLocalUsesDiscoveredOllamaVisionModel() {
        let (state, store) = makeState(suite: "ai.freefall.tests.switch-local")
        defer { store.removePersistentDomain(forName: "ai.freefall.tests.switch-local") }
        state.applyBrainSettings = {}
        state.ollamaModels = ["llama3:8b", "qwen2.5vl:7b"]

        state.switchModel(provider: "Local")
        #expect(state.provider == "Local")
        #expect(state.model == "qwen2.5vl:7b")
    }

    @MainActor @Test func switchingToChatGPTPlanKeepsPreviousProviderForToggleOff() {
        let (state, store) = makeState(suite: "ai.freefall.tests.switch-chatgpt")
        defer { store.removePersistentDomain(forName: "ai.freefall.tests.switch-chatgpt") }
        state.applyBrainSettings = {}

        state.switchModel(provider: "Anthropic", model: "claude-haiku-5-5")
        state.switchModel(provider: ChatGPTPlan.providerName)
        #expect(state.provider == ChatGPTPlan.providerName)
        #expect(state.useChatGPTPlan)

        state.setUseChatGPTPlan(false)
        #expect(state.provider == "Anthropic")
        #expect(state.model == "claude-haiku-5-5")
    }

    @MainActor @Test func switchLiveProviderUpdatesSpecAndTriggersSettingsChange() {
        let (state, store) = makeState(suite: "ai.freefall.tests.switch-live")
        defer { store.removePersistentDomain(forName: "ai.freefall.tests.switch-live") }
        var applied = 0
        state.applyBrainSettings = { applied += 1 }
        state.liveProvider = LiveProviders.appDefault

        state.switchLiveProvider(LiveProviders.openAIDefault)
        #expect(state.liveProvider == LiveProviders.openAIDefault)
        #expect(applied == 1)

        // Same spec again does nothing.
        state.switchLiveProvider(LiveProviders.openAIDefault)
        #expect(applied == 1)
    }

    @MainActor @Test func settingsPaneDefaultsToGeneralAndCanDeepLink() {
        let (state, store) = makeState(suite: "ai.freefall.tests.settings-pane")
        defer { store.removePersistentDomain(forName: "ai.freefall.tests.settings-pane") }
        #expect(state.settingsPane == .general)
        state.settingsPane = .models
        #expect(state.settingsPane == .models)
    }
}
