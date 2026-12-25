import Foundation

/// Curated models, display labels, provider readiness and quick-switch helpers
/// for the Mac app (Settings > Models and the menu-bar command box).
///
/// Pure logic so it is unit-tested in `FreefallCoreTests` without AppKit or
/// Keychain access.
public enum ModelCatalog {
    /// One selectable model belonging to a provider.
    public struct Option: Identifiable, Equatable, Sendable {
        public let id: String          // raw model id passed to the brain
        public let name: String        // readable display label
        public let detail: String      // short one-line description
        public let badge: String?      // e.g. "Recommended", "Local"

        public init(id: String, name: String, detail: String, badge: String? = nil) {
            self.id = id
            self.name = name
            self.detail = detail
            self.badge = badge
        }
    }

    /// One selectable Live mode backend (always-on voice + screen).
    public struct LiveOption: Identifiable, Equatable, Sendable {
        public let spec: String
        public let name: String
        public let detail: String
        public let keyAccount: String

        public var id: String { spec }

        public init(spec: String, name: String, detail: String, keyAccount: String) {
            self.spec = spec
            self.name = name
            self.detail = detail
            self.keyAccount = keyAccount
        }
    }

    /// Whether a provider is ready to run real tasks right now.
    public enum Availability: Equatable, Sendable {
        case ready(String)
        case needsSetup(String)
        case demo

        public var isReady: Bool {
            if case .ready = self { return true }
            return false
        }

        public var label: String {
            switch self {
            case .ready(let s), .needsSetup(let s): return s
            case .demo: return "Dry run only"
            }
        }
    }

    /// Live mode backends supported by the Mac app.
    public static let liveOptions: [LiveOption] = [
        LiveOption(spec: LiveProviders.appDefault, name: "Gemini Live",
                   detail: "Streams voice and screen to Google Gemini.",
                   keyAccount: "GEMINI_API_KEY"),
        LiveOption(spec: LiveProviders.openAIDefault, name: "OpenAI Realtime",
                   detail: "Streams voice and screen to OpenAI.",
                   keyAccount: "OPENAI_API_KEY"),
    ]

    /// Curated presets per provider name (`BrainLaunch.Provider.name`).
    /// Model IDs match the providers and benchmarks supported by the brain.
    static let curatedPresets: [String: [Option]] = [
        "OpenRouter": [
            Option(id: "anthropic/claude-haiku-5.5", name: "Claude Haiku 5.5",
                   detail: "Fast and accurate across macOS tasks.", badge: nil),
            Option(id: "openai/gpt-6-luna", name: "GPT-6 Luna",
                   detail: "Low latency and reliable safety checks.", badge: nil),
            Option(id: "google/gemini-3.8-flash", name: "Gemini 3.8 Flash",
                   detail: "Fast vision model with low reasoning.", badge: nil),
            Option(id: "google/gemini-4-neon", name: "Gemini 4 Neon",
                   detail: "High-capability vision and planning.", badge: nil),
        ],
        "OpenAI": [
            Option(id: "gpt-6-luna", name: "GPT-6 Luna",
                   detail: "Fast, low-cost planner.", badge: nil),
            Option(id: "gpt-6.1-terra", name: "GPT-6.1 Terra",
                   detail: "Stronger multi-step reasoning.", badge: nil),
        ],
        "Anthropic": [
            Option(id: "claude-haiku-5-5", name: "Claude Haiku 5.5",
                   detail: "Fast and accurate screen planning.", badge: nil),
        ],
        "Gemini": [
            Option(id: "gemini-3.8-flash", name: "Gemini 3.8 Flash",
                   detail: "Fast vision model for everyday tasks.", badge: nil),
            Option(id: "gemini-4-hydrogen", name: "Gemini 4 Hydrogen",
                   detail: "Balanced speed and capability.", badge: nil),
            Option(id: "gemini-4-neon", name: "Gemini 4 Neon",
                   detail: "Highest capability for complex tasks.", badge: nil),
            Option(id: "gemini-3.1-flash-lite", name: "Gemini 3.1 Flash Lite",
                   detail: "Lightweight fallback model.", badge: nil),
        ],
        "DeepSeek": [
            Option(id: "deepseek-flash", name: "DeepSeek Flash",
                   detail: "Vision-capable DeepSeek planner.", badge: nil),
        ],
        "Local": [
            Option(id: "qwen3-vl:4b-instruct", name: "Qwen3-VL 4B",
                   detail: "Default local vision model via Ollama.", badge: "Local"),
        ],
        ChatGPTPlan.providerName: [
            Option(id: "default", name: "Plan default",
                   detail: "Uses the model your Codex CLI picks for your plan.", badge: "Recommended"),
            Option(id: "gpt-6.1-terra", name: "GPT-6.1 Terra",
                   detail: "Explicitly request GPT-6.1 Terra through Codex.", badge: nil),
        ],
        "Antigravity": [
            Option(id: "default", name: "Plan default",
                   detail: "Uses the model configured in your Antigravity CLI.", badge: "Recommended"),
        ],
        "Demo": [
            Option(id: "demo", name: "Scripted Demo",
                   detail: "Shows a sample plan without clicking or typing.", badge: "Dry run"),
        ],
    ]

    /// Selectable models for `provider`:
    /// - Benchmark `bestOverall` (when safe) is placed first and badged "Recommended".
    /// - For Local (Ollama), pulled vision models are listed first, followed by other pulled models and the default.
    /// - Any custom `currentModel` not in the list is preserved so the picker always reflects it.
    public static func options(for providerName: String,
                               picks: ModelPicks = .shared,
                               ollamaModels: [String] = [],
                               currentModel: String? = nil) -> [Option] {
        let provider = BrainLaunch.provider(named: providerName)
        var out: [Option] = []
        var seen = Set<String>()

        func append(_ option: Option) {
            let key = option.id.lowercased()
            guard !option.id.isEmpty, seen.insert(key).inserted else { return }
            out.append(option)
        }

        let best = picks.safeBestOverall(vendor: provider.vendor)

        if provider.name == "Local" {
            let trimmed = ollamaModels
                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                .filter { !$0.isEmpty }
            let vision = trimmed.filter { isVisionOllamaModel($0) }
            let others = trimmed.filter { !isVisionOllamaModel($0) }
            for id in vision {
                let badge = id == provider.defaultModel ? "Recommended" : "Installed"
                append(Option(id: id, name: displayName(model: id, provider: provider.name),
                              detail: "Pulled in Ollama on this Mac.", badge: badge))
            }
            for id in others {
                append(Option(id: id, name: displayName(model: id, provider: provider.name),
                              detail: "Installed in Ollama (check vision support).", badge: "Installed"))
            }
            for preset in curatedPresets[provider.name] ?? [] {
                append(preset)
            }
        } else {
            // Put a safe benchmark best overall first with a "Recommended" badge.
            if let best {
                let existing = (curatedPresets[provider.name] ?? []).first { $0.id.lowercased() == best.model.lowercased() }
                let detail = existing?.detail ?? compactStats(best) ?? "Top benchmark pick for \(provider.name)."
                append(Option(id: best.model,
                              name: existing?.name ?? displayName(model: best.model, provider: provider.name),
                              detail: detail,
                              badge: "Recommended"))
            }
            for preset in curatedPresets[provider.name] ?? [] {
                let isBest = best.map { $0.model.lowercased() == preset.id.lowercased() } ?? false
                var item = preset
                if !isBest, item.badge == nil, preset.id.lowercased() == provider.defaultModel.lowercased(), best == nil,
                   !picks.unsafe(preset.id) {
                    item = Option(id: item.id, name: item.name, detail: item.detail, badge: "Default")
                }
                append(item)
            }
            // Include any other safe benchmarked models for this vendor.
            for row in picks.models where row.provider.lowercased() == provider.vendor.lowercased() && row.safe {
                append(Option(id: row.model,
                              name: displayName(model: row.model, provider: provider.name),
                              detail: compactStats(row) ?? "Benchmarked for \(provider.name).",
                              badge: nil))
            }
        }

        // Preserve any custom model ID currently in use so switching UI never loses it.
        if let current = currentModel?.trimmingCharacters(in: .whitespacesAndNewlines), !current.isEmpty,
           !seen.contains(current.lowercased()) {
            append(Option(id: current, name: displayName(model: current, provider: provider.name),
                          detail: "Custom model ID.", badge: "Custom"))
        }

        // Fallback if a provider ever has no presets at all.
        if out.isEmpty {
            append(Option(id: provider.defaultModel,
                          name: displayName(model: provider.defaultModel, provider: provider.name),
                          detail: provider.keyHint, badge: "Default"))
        }
        return out
    }

    static func isVisionOllamaModel(_ name: String) -> Bool {
        let lower = name.lowercased()
        let localDefault = BrainLaunch.provider(named: "Local").defaultModel.lowercased()
        return lower == localDefault || ModelChoice.visionHints.contains { lower.contains($0) }
    }

    static func compactStats(_ pick: ModelPicks.Pick) -> String? {
        var parts: [String] = []
        if let s = pick.successPct { parts.append("\(s)% tasks") }
        if let ms = pick.medianTaskMs { parts.append(String(format: "%.1fs median", ms / 1000)) }
        if let c = pick.costUSDPerTask { parts.append(String(format: "$%.4f/task", c)) }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    /// Human-readable short label for a model ID (e.g. `anthropic/claude-haiku-5.5` -> `Claude Haiku 5.5`).
    public static func displayName(model: String, provider providerName: String) -> String {
        let trimmed = model.trimmingCharacters(in: .whitespacesAndNewlines)
        let p = BrainLaunch.provider(named: providerName)
        let effective = trimmed.isEmpty ? p.defaultModel : trimmed
        if let preset = (curatedPresets[p.name] ?? []).first(where: { $0.id.lowercased() == effective.lowercased() }) {
            return preset.name
        }
        if effective.lowercased() == "default" {
            return p.name == ChatGPTPlan.providerName ? "Plan default"
                : p.name == "Antigravity" ? "Plan default" : "Default"
        }
        // Strip vendor prefix on routed IDs like "anthropic/claude-haiku-5.5".
        let short = effective.split(separator: "/").last.map(String.init) ?? effective
        return short
    }

    /// Compact label for buttons/pills showing both provider and model when helpful.
    public static func compactLabel(provider providerName: String, model: String) -> String {
        let p = BrainLaunch.provider(named: providerName)
        let trimmed = model.trimmingCharacters(in: .whitespacesAndNewlines)
        let effective = trimmed.isEmpty ? p.defaultModel : trimmed
        if p.scripted { return "Demo" }
        if (p.name == ChatGPTPlan.providerName || p.name == "Antigravity"), effective.lowercased() == "default" {
            return p.name
        }
        return displayName(model: effective, provider: p.name)
    }

    /// Availability badge for a provider given saved keys, CLI sign-ins and Ollama models.
    public static func availability(for providerName: String,
                                    keySaved: (String) -> Bool,
                                    chatgpt: ChatGPTPlan.SignIn,
                                    agentAccounts: [AgentCLI: AgentAccount] = [:],
                                    ollamaModels: [String] = []) -> Availability {
        let p = BrainLaunch.provider(named: providerName)
        if p.scripted { return .demo }
        if let account = p.keyAccount {
            return keySaved(account) ? .ready("Key saved") : .needsSetup("Needs key")
        }
        if p.name == ChatGPTPlan.providerName {
            if chatgpt.usable || agentAccounts[.codex]?.signedIn == true {
                return .ready("Signed in")
            }
            return .needsSetup(chatgpt == .missing ? "Codex not found" : "Sign in needed")
        }
        if p.name == "Antigravity" {
            if agentAccounts[.antigravity]?.signedIn == true {
                return .ready("Signed in")
            }
            return .needsSetup("Antigravity CLI")
        }
        if p.name == "Local" {
            if let vision = ModelChoice.visionModel(ollamaModels), !vision.isEmpty {
                return .ready("\(ollamaModels.count) pulled")
            }
            return ollamaModels.isEmpty ? .needsSetup("Ollama") : .ready("\(ollamaModels.count) pulled")
        }
        return .ready("Ready")
    }

    /// Providers that can be switched to immediately (in priority order, excluding Demo).
    public static func readyProviders(keySaved: (String) -> Bool,
                                      chatgpt: ChatGPTPlan.SignIn,
                                      agentAccounts: [AgentCLI: AgentAccount] = [:],
                                      ollamaModels: [String] = []) -> [BrainLaunch.Provider] {
        BrainLaunch.providers.filter { p in
            !p.scripted && availability(for: p.name, keySaved: keySaved, chatgpt: chatgpt,
                                        agentAccounts: agentAccounts, ollamaModels: ollamaModels).isReady
        }
    }

    /// Whether `model` is a custom ID not present in the curated/discovered options (excluding the synthetic "Custom" row).
    public static func isCustomModel(_ model: String, for providerName: String,
                                     picks: ModelPicks = .shared, ollamaModels: [String] = []) -> Bool {
        let trimmed = model.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        let base = options(for: providerName, picks: picks, ollamaModels: ollamaModels, currentModel: nil)
        return !base.contains { $0.id.lowercased() == trimmed.lowercased() }
    }

    /// Display name for a Live mode provider spec.
    public static func liveDisplayName(spec: String) -> String {
        if let match = liveOptions.first(where: { $0.spec.lowercased() == spec.lowercased() }) {
            return match.name
        }
        let vendor = spec.split(separator: ":").first.map { $0.lowercased() } ?? ""
        if ["openai-realtime", "realtime", "openai"].contains(vendor) { return "OpenAI Realtime" }
        return "Gemini Live"
    }
}
