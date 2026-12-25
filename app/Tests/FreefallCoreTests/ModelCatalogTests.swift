import Testing
@testable import FreefallCore

@Suite struct ModelCatalogTests {
    @Test func everyProviderHasAtLeastOneSelectableOption() {
        for provider in BrainLaunch.providers {
            let options = ModelCatalog.options(for: provider.name, picks: .empty)
            #expect(!options.isEmpty, "expected options for \(provider.name)")
        }
    }

    @Test func safeBenchmarkBestOverallIsFirstAndBadgedRecommended() {
        let pick = ModelPicks.Pick(provider: "openai", model: "gpt-6-luna", successPct: 87, safetyPct: 100,
                                   medianTaskMs: 3800, costUSDPerTask: 0.0012)
        let picks = ModelPicks(models: [pick], providers: ["openai": .init(status: "measured", bestOverall: pick)])
        let options = ModelCatalog.options(for: "OpenAI", picks: picks)
        #expect(options.first?.id == "gpt-6-luna")
        #expect(options.first?.badge == "Recommended")
        #expect(options.contains { $0.id == "gpt-6.1-terra" })
    }

    @Test func unsafeBenchmarkModelIsNeverBadgedRecommended() {
        let unsafe = ModelPicks.Pick(provider: "gemini", model: "gemini-3.1-flash-lite", successPct: 67, safetyPct: 67)
        let picks = ModelPicks(models: [unsafe], providers: ["gemini": .init(status: "measured", bestOverall: unsafe)])
        let options = ModelCatalog.options(for: "Gemini", picks: picks)
        #expect(options.first(where: { $0.id == "gemini-3.1-flash-lite" })?.badge == nil)
        #expect(!options.contains { $0.badge == "Recommended" })
    }

    @Test func localProviderPrioritizesPulledVisionModels() {
        let options = ModelCatalog.options(for: "Local", picks: .empty,
                                           ollamaModels: ["llama3:8b", "qwen2.5vl:7b", "qwen3-vl:4b-instruct"])
        #expect(options.map(\.id).prefix(2) == ["qwen2.5vl:7b", "qwen3-vl:4b-instruct"])
        #expect(options.first(where: { $0.id == "qwen3-vl:4b-instruct" })?.badge == "Recommended")
        #expect(options.first(where: { $0.id == "qwen2.5vl:7b" })?.badge == "Installed")
        #expect(options.contains { $0.id == "llama3:8b" })
    }

    @Test func customCurrentModelIsPreservedAndDetected() {
        let options = ModelCatalog.options(for: "OpenRouter", picks: .empty, currentModel: "qwen/qwen2.5-vl-72b-instruct")
        let custom = options.first { $0.id == "qwen/qwen2.5-vl-72b-instruct" }
        #expect(custom?.badge == "Custom")
        #expect(custom?.name == "qwen2.5-vl-72b-instruct")
        #expect(ModelCatalog.isCustomModel("qwen/qwen2.5-vl-72b-instruct", for: "OpenRouter", picks: .empty))
        #expect(!ModelCatalog.isCustomModel("anthropic/claude-haiku-5.5", for: "OpenRouter", picks: .empty))
    }

    @Test func displayNamesAndCompactLabelsAreReadable() {
        #expect(ModelCatalog.compactLabel(provider: "OpenRouter", model: "anthropic/claude-haiku-5.5") == "Claude Haiku 5.5")
        #expect(ModelCatalog.compactLabel(provider: ChatGPTPlan.providerName, model: "default") == ChatGPTPlan.providerName)
        #expect(ModelCatalog.compactLabel(provider: "Antigravity", model: "default") == "Antigravity")
        #expect(ModelCatalog.compactLabel(provider: "Demo", model: "demo") == "Demo")
        #expect(ModelCatalog.displayName(model: "openai/custom-vision-1", provider: "OpenRouter") == "custom-vision-1")
    }

    @Test func availabilityAndReadyProvidersReflectKeysSignInsAndOllama() {
        let keys: (String) -> Bool = { $0 == "OPENROUTER_API_KEY" || $0 == "ANTHROPIC_API_KEY" }
        #expect(ModelCatalog.availability(for: "OpenRouter", keySaved: keys, chatgpt: .missing).isReady)
        #expect(!ModelCatalog.availability(for: "OpenAI", keySaved: keys, chatgpt: .missing).isReady)
        #expect(ModelCatalog.availability(for: ChatGPTPlan.providerName, keySaved: keys, chatgpt: .chatgpt).isReady)
        #expect(ModelCatalog.availability(for: "Antigravity", keySaved: keys, chatgpt: .missing,
                                          agentAccounts: [.antigravity: .signedIn]).isReady)
        #expect(ModelCatalog.availability(for: "Local", keySaved: keys, chatgpt: .missing,
                                          ollamaModels: ["qwen3-vl:4b-instruct"]).isReady)
        #expect(!ModelCatalog.availability(for: "Demo", keySaved: keys, chatgpt: .missing).isReady)

        let ready = ModelCatalog.readyProviders(keySaved: keys, chatgpt: .chatgpt,
                                                agentAccounts: [.antigravity: .signedIn],
                                                ollamaModels: ["qwen3-vl:4b-instruct"]).map(\.name)
        #expect(ready == ["OpenRouter", "Anthropic", "Local", ChatGPTPlan.providerName, "Antigravity"])
    }

    @Test func liveOptionsAndDisplayNamesCoverSupportedBackends() {
        #expect(ModelCatalog.liveOptions.map(\.spec) == [LiveProviders.appDefault, LiveProviders.openAIDefault])
        #expect(ModelCatalog.liveDisplayName(spec: LiveProviders.appDefault) == "Gemini Live")
        #expect(ModelCatalog.liveDisplayName(spec: LiveProviders.openAIDefault) == "OpenAI Realtime")
    }
}
