import Foundation
import Testing
@testable import FreefallApp
@testable import FreefallCore

@MainActor
struct RecipientsConfigReadTests {
    private func makeState(provider: String, model: String, env: [String: String] = [:],
                           configText: String? = nil) -> (AppState, () -> Int) {
        let state = onboardingState()
        state.provider = provider
        state.model = model
        state.processEnvironment = { env }
        var reads = 0
        state.loadBrainConfigText = {
            reads += 1
            return configText
        }
        return (state, { reads })
    }

    @Test func cloudProviderWithReportedDeciderPerformsZeroConfigReads() {
        let (state, reads) = makeState(
            provider: "OpenRouter",
            model: "google/gemini-3.1-flash-lite",
            configText: "decider = \"gemini-decision:gemini-decision-2\"\n[base_urls]\nollama = \"http://gpu-box.lan:11434\"\n"
        )
        state.brainReportsDecider = "local"
        state.brainReportsSpecs = ["openrouter:google/gemini-3.1-flash-lite", "local", "off"]

        #expect(state.recipients(includeLive: false) == ["OpenRouter (Google model)"])
        #expect(reads() == 0)
    }

    @Test func cloudProviderWithEnvDeciderPerformsZeroConfigReads() {
        let (state, reads) = makeState(
            provider: "OpenAI",
            model: "gpt-6-luna",
            env: ["FREEFALL_DECIDER": "gemini-decision:gemini-decision-2"],
            configText: "decider = \"local\"\n"
        )
        state.brainReportsDecider = nil

        #expect(state.recipients(includeLive: false) == ["OpenAI", "Google"])
        #expect(reads() == 0)
    }

    @Test func cloudProviderWithCustomConfigDeciderReadsConfigOnce() {
        let (state, reads) = makeState(
            provider: "OpenAI",
            model: "gpt-6-luna",
            configText: "decider = \"gemini-decision:gemini-decision-2\"\n"
        )
        state.brainReportsDecider = nil

        #expect(state.recipients(includeLive: false) == ["OpenAI", "Google"])
        #expect(reads() == 1)
    }

    @Test func localProviderWithoutReportedDeciderReadsConfigAtMostOnce() {
        let config = """
        decider = "gemini-decision:gemini-decision-2"
        [base_urls]
        ollama = "http://gpu-box.lan:11434"
        vllm = "http://vllm-box.lan:8000"
        """
        let (state, reads) = makeState(provider: "Local", model: "qwen2.5vl:7b", configText: config)
        state.brainReportsDecider = nil
        state.brainReportsSpecs = ["ollama:qwen2.5vl:7b", "vllm:qwen"]

        #expect(state.recipients(includeLive: false) == [
            "the Ollama server at gpu-box.lan",
            "Google",
            "the vLLM server at vllm-box.lan",
        ])
        #expect(reads() == 1)
    }

    @Test func localProviderWithEnvBaseURLAndReportedDeciderPerformsZeroConfigReads() {
        let (state, reads) = makeState(
            provider: "Local",
            model: "qwen2.5vl:7b",
            env: ["FREEFALL_OLLAMA_BASE_URL": "http://env-box.lan:11434"],
            configText: "[base_urls]\nollama = \"http://gpu-box.lan:11434\"\n"
        )
        state.brainReportsDecider = "local"
        state.brainReportsSpecs = ["ollama:qwen2.5vl:7b"]

        #expect(state.recipients(includeLive: false) == ["the Ollama server at env-box.lan"])
        #expect(reads() == 0)
    }

    @Test func localProviderOnLoopbackReturnsEmptyRecipientsWithSingleRead() {
        let (state, reads) = makeState(
            provider: "Local",
            model: "qwen2.5vl:7b",
            configText: "[base_urls]\nollama = \"http://127.0.0.1:11434\"\n"
        )
        state.brainReportsDecider = nil

        #expect(state.recipients(includeLive: false).isEmpty)
        #expect(reads() == 1)
    }

    @Test func recipientsUsesKeyIsSavedCacheHookInsteadOfDirectKeychain() {
        let (state, _) = makeState(provider: "Local", model: "qwen2.5vl:7b")
        state.brainReportsDecider = "local"
        var queriedAccounts: [String] = []
        var openAISaved = false
        state.keyIsSaved = { account in
            queriedAccounts.append(account)
            return account == "OPENAI_API_KEY" && openAISaved
        }

        #expect(state.recipients(includeLive: false).isEmpty)
        #expect(queriedAccounts == ["OPENAI_API_KEY"])

        openAISaved = true
        #expect(state.recipients(includeLive: false) == ["OpenAI"])
        #expect(queriedAccounts == ["OPENAI_API_KEY", "OPENAI_API_KEY"])
    }

    @Test func disclosureAcceptedUsesFreshKeyPresenceEvenWhenNegativeCacheIsWarm() {
        let (state, _) = makeState(provider: "Local", model: "qwen2.5vl:7b")
        state.brainReportsDecider = "local"
        var now = Date(timeIntervalSince1970: 1_000)
        var openAISaved = false
        var keychainLookups = 0
        let cache = KeyPresence(ttl: 5, now: { now }, lookup: { account in
            keychainLookups += 1
            return account == "OPENAI_API_KEY" && openAISaved
        })
        state.keyIsSaved = { cache.has($0) }
        state.clearKeyPresence = { cache.clear() }

        // Prime negative cache entry and accept disclosure without OpenAI.
        state.consent = Disclosure.Consent(accepted: nil)
        #expect(state.recipients(includeLive: false).isEmpty)
        state.acceptDisclosure()
        #expect(state.disclosureAccepted)
        let lookupsAfterAccept = keychainLookups

        // Display path reuses cached false within the 5s TTL.
        now = now.addingTimeInterval(1)
        #expect(state.recipients(includeLive: false).isEmpty)
        #expect(keychainLookups == lookupsAfterAccept)

        // External tool adds OPENAI_API_KEY while negative cache entry is still valid (<5s).
        openAISaved = true
        now = now.addingTimeInterval(1)
        #expect(state.recipients(includeLive: false).isEmpty)
        #expect(keychainLookups == lookupsAfterAccept)

        // Consent evaluation must bypass stale false and require disclosure for OpenAI.
        #expect(state.shownRecipients == ["OpenAI"])
        #expect(!state.disclosureAccepted)
        #expect(keychainLookups > lookupsAfterAccept)
    }

    @Test func setLiveUsesFreshKeyPresenceEvenWhenNegativeCacheIsWarm() {
        let (state, _) = makeState(provider: "Gemini", model: "gemini-3.5-flash-lite")
        state.brainReportsDecider = "local"
        state.liveProvider = "gemini"
        var now = Date(timeIntervalSince1970: 2_000)
        var openAISaved = false
        var disclosed = false
        let cache = KeyPresence(ttl: 5, now: { now }, lookup: { account in
            if account == "GEMINI_API_KEY" { return true }
            return account == "OPENAI_API_KEY" && openAISaved
        })
        state.keyIsSaved = { cache.has($0) }
        state.clearKeyPresence = { cache.clear() }
        state.showDisclosure = { disclosed = true }

        // Prime negative cache for OPENAI_API_KEY and accept disclosure covering Google only.
        state.consent = Disclosure.Consent(accepted: nil)
        #expect(state.recipients(includeLive: false) == ["Google"])
        state.acceptDisclosure()
        #expect(state.disclosureAccepted)

        // External tool adds OPENAI_API_KEY while negative cache is still warm (<5s).
        // With cached lookup, Live recipients would still be ["Google"] (already covered by consent).
        openAISaved = true
        now = now.addingTimeInterval(1)
        state.status = .connected
        #expect(state.recipients(includeLive: true) == ["Google"])

        // setLive(true) must use freshKey: true, detect OpenAI, and require disclosure.
        state.setLive(true)
        #expect(!state.live)
        #expect(state.wantsLive)
        #expect(state.needsDisclosure)
        #expect(disclosed)
    }
}
