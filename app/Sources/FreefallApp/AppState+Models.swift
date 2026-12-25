import Foundation
import FreefallCore

/// Model switching and per-provider model memory for the popover and Settings > Models.
extension AppState {
    private static let modelsByProviderKey = "modelsByProvider"

    /// Last explicitly chosen model per provider, stored in `defaults`.
    var savedModelsByProvider: [String: String] {
        get { defaults.dictionary(forKey: Self.modelsByProviderKey) as? [String: String] ?? [:] }
        set { defaults.set(newValue, forKey: Self.modelsByProviderKey) }
    }

    /// The model to prefill when switching to `providerName`: the user's last
    /// choice for that provider, else a pulled vision model (for Local), else
    /// the provider's benchmark/default model.
    func rememberedModel(for providerName: String) -> String {
        let canonical = BrainLaunch.provider(named: providerName).name
        if let saved = savedModelsByProvider[canonical]?.trimmingCharacters(in: .whitespacesAndNewlines), !saved.isEmpty {
            return saved
        }
        if canonical == "Local", let pulled = ModelChoice.visionModel(ollamaModels) {
            return pulled
        }
        return ModelChoice.preselectedModel(provider: canonical)
    }

    /// Switch provider and/or model, remembering the model per provider and
    /// restarting/reconnecting the brain when anything changed.
    func switchModel(provider providerName: String, model newModel: String? = nil) {
        let canonical = BrainLaunch.provider(named: providerName).name
        let trimmed = newModel?.trimmingCharacters(in: .whitespacesAndNewlines)
        let targetModel = (trimmed?.isEmpty == false ? trimmed! : rememberedModel(for: canonical))

        providerPickedForMe = false

        var map = savedModelsByProvider
        if !model.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            map[provider] = model.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        map[canonical] = targetModel
        savedModelsByProvider = map

        if canonical == ChatGPTPlan.providerName && provider != ChatGPTPlan.providerName {
            defaults.set(provider, forKey: "providerBeforeChatGPT")
            defaults.set(model, forKey: "modelBeforeChatGPT")
        }

        guard provider != canonical || model != targetModel else { return }
        provider = canonical
        model = targetModel
        applyBrainSettings()
    }

    /// Switch the Live mode backend (e.g. Gemini Live <-> OpenAI Realtime).
    func switchLiveProvider(_ spec: String) {
        let normalized = LiveProviders.forApp(spec)
        guard normalized != liveProvider else { return }
        let wasLive = live
        liveProvider = normalized
        if wasLive {
            endLive(notify: true)
        }
        applyBrainSettings()
        if wasLive {
            setLive(true)
        }
    }

    /// Refresh pulled Ollama models in the background for the Local model switcher.
    func refreshOllamaModels(then done: (() -> Void)? = nil) {
        listOllamaModels { [weak self] models in
            self?.ollamaModels = models
            done?()
        }
    }

    /// Curated + benchmark + discovered models for a provider.
    func modelOptions(for providerName: String) -> [ModelCatalog.Option] {
        let current = BrainLaunch.provider(named: providerName).name == provider ? model : nil
        return ModelCatalog.options(for: providerName, ollamaModels: ollamaModels, currentModel: current)
    }

    /// Availability status for a provider (Keychain, Codex/Antigravity sign-in, Ollama).
    func providerAvailability(_ providerName: String) -> ModelCatalog.Availability {
        ModelCatalog.availability(for: providerName,
                                  keySaved: keyIsSaved,
                                  chatgpt: chatgptSignIn,
                                  agentAccounts: agentAccounts,
                                  ollamaModels: ollamaModels)
    }

    /// Ready providers (excluding Demo) for quick switching.
    var readyProviders: [BrainLaunch.Provider] {
        ModelCatalog.readyProviders(keySaved: keyIsSaved,
                                    chatgpt: chatgptSignIn,
                                    agentAccounts: agentAccounts,
                                    ollamaModels: ollamaModels)
    }

    /// Compact label for the currently active model (used in popover & sidebar).
    var activeModelLabel: String {
        ModelCatalog.compactLabel(provider: provider, model: model)
    }

    /// Plain-language data destination line for a provider + model pair.
    func modelDataSummary(provider providerName: String, model modelID: String) -> String {
        let r = Disclosure.recipients(provider: providerName, model: modelID, liveProvider: nil,
                                      openAIKey: keyIsSaved("OPENAI_API_KEY"),
                                      localBaseURL: localBaseURL, voiceLocal: voiceStaysLocal)
        return r.isEmpty ? "Stays on this Mac" : "Sends to \(Disclosure.list(r))"
    }
}
