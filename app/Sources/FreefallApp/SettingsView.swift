import FreefallClient
import FreefallCore
import SwiftUI

private struct MicrophoneLevel: View {
    @ObservedObject var model: BuddyModel

    var body: some View {
        LabeledContent("Input level") {
            ProgressView(value: model.micLevel)
                .tint(P.canopy)
                .frame(width: 150)
                .accessibilityLabel("Microphone input level")
        }
    }
}

/// Settings: clean macOS sidebar + grouped forms with dedicated model switching.
struct SettingsView: View {
    enum Pane: String, CaseIterable, Identifiable {
        case general = "General"
        case models = "Models"
        case voice = "Voice"
        case safety = "Safety"
        case shortcuts = "Shortcuts"
        case privacy = "Privacy"
        case about = "About"

        var id: String { rawValue }

        static let primary: [Pane] = [.general, .models, .voice, .safety, .shortcuts, .privacy]

        var icon: (String, Color) {
            switch self {
            case .general: return ("gearshape.fill", .gray)
            case .models: return ("cpu.fill", P.sky)
            case .voice: return ("mic.fill", P.canopy)
            case .safety: return ("shield.fill", P.hold)
            case .shortcuts: return ("command", .indigo)
            case .privacy: return ("lock.fill", P.landed)
            case .about: return ("info.circle.fill", .gray)
            }
        }

        var subtitle: String {
            switch self {
            case .general: return "Behavior, on-screen drawing and startup"
            case .models: return "Switch providers, models, API keys and Live mode"
            case .voice: return "Microphone, call mode, speech recognition and spoken replies"
            case .safety: return "Confirmations, Drive mode and emergency stop"
            case .shortcuts: return "Global keyboard shortcuts"
            case .privacy: return "Screen sharing, permissions, memory and app notes"
            case .about: return "Version details and diagnostics"
            }
        }
    }

    @ObservedObject var state: AppState
    @StateObject var mic = MicrophonePermission()
    @StateObject var appNotes = AppNotesModel()
    @ViewState var reportNote: String?
    @ViewState var noteApp = ""
    @ViewState var noteText = ""
    /// The app whose notes Remove is about to delete (asks first).
    @ViewState var removeNotesApp: String?

    @ViewState var customModelDraft = ""
    @ViewState var keyDraft = KeychainDraft()
    @ViewState var keyAccount = "OPENAI_API_KEY"
    @ViewState var showAllKeys = false
    @ViewState var showBrainAdvanced = false
    @ViewState var showBenchmarks = false

    @ViewState var microphoneList: [AudioInputDevice] = []
    @ViewState var launchAtLogin = false
    @ViewState var launchNote: String?
    @ViewState var memoryContents = MemoryStore.Contents()

    private var selectedPane: Pane { state.settingsPane }

    private var paneSelection: Binding<Pane?> {
        Binding(get: { state.settingsPane }, set: { if let p = $0 { state.settingsPane = p } })
    }

    var body: some View {
        NavigationSplitView {
            sidebar
                .navigationSplitViewColumnWidth(min: 184, ideal: 196, max: 220)
        } detail: {
            detailContent
                .formStyle(.grouped)
                .toggleStyle(CanopySwitch())
                .safeAreaInset(edge: .top, spacing: 0) {
                    paneHeader(selectedPane)
                }
        }
        .tint(P.canopy)
        .frame(minWidth: 680, idealWidth: 760, minHeight: 480, idealHeight: 560)
        .onAppear {
            syncModelDrafts()
        }
        .onChange(of: state.provider) { _, _ in
            syncModelDrafts()
        }
        .onChange(of: state.model) { _, newValue in
            if customModelDraft != newValue { customModelDraft = newValue }
        }
    }

    // MARK: - Sidebar & Header

    private var sidebar: some View {
        List(selection: paneSelection) {
            Section {
                ForEach(Pane.primary) { p in
                    sidebarRow(p).tag(p)
                }
            }
            Section {
                sidebarRow(.about).tag(Pane.about)
            }
        }
        .listStyle(.sidebar)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            sidebarFooter
        }
    }

    private func sidebarRow(_ p: Pane) -> some View {
        HStack(spacing: 9) {
            Image(systemName: p.icon.0)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(.white)
                .frame(width: 22, height: 22)
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(p.icon.1.opacity(0.88))
                )
            Text(p.rawValue)
                .font(T.body)
        }
        .padding(.vertical, 2)
    }

    private var sidebarFooter: some View {
        Button {
            state.settingsPane = .models
        } label: {
            VStack(alignment: .leading, spacing: 4) {
                Divider().overlay(P.hairline)
                HStack(spacing: 7) {
                    Circle().fill(connectionInfo.color).frame(width: 7, height: 7)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(state.activeModelLabel)
                            .font(T.caption.weight(.semibold))
                            .foregroundStyle(P.ink)
                            .lineLimit(1)
                            .truncationMode(.tail)
                        Text("\(state.provider) · \(connectionInfo.text)")
                            .font(.system(size: 10.5))
                            .foregroundStyle(P.ink3)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 0)
                    Image(systemName: "chevron.right")
                        .font(.system(size: 9, weight: .semibold))
                        .foregroundStyle(P.ink3)
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 9)
                .contentShape(Rectangle())
            }
        }
        .buttonStyle(.plain)
        .help("Active model: \(state.provider) (\(state.model)). Click to switch models.")
    }

    private func paneHeader(_ p: Pane) -> some View {
        VStack(spacing: 0) {
            HStack(spacing: 11) {
                Image(systemName: p.icon.0)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(.white)
                    .frame(width: 28, height: 28)
                    .background(
                        RoundedRectangle(cornerRadius: 7, style: .continuous)
                            .fill(p.icon.1.opacity(0.9))
                    )
                VStack(alignment: .leading, spacing: 1) {
                    Text(p.rawValue)
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(P.ink)
                    Text(p.subtitle)
                        .font(T.callout)
                        .foregroundStyle(P.ink2)
                        .lineLimit(1)
                }
                Spacer(minLength: 8)
                if p == .models {
                    StatusPill(text: connectionInfo.text, color: connectionInfo.color)
                }
            }
            .padding(.horizontal, 20)
            .padding(.top, 14)
            .padding(.bottom, 12)
            .background(.bar)
            Divider().overlay(P.hairline)
        }
    }

    @ViewBuilder
    private var detailContent: some View {
        switch selectedPane {
        case .general: general
        case .models: models
        case .voice: voice
        case .safety: safety
        case .shortcuts: shortcuts
        case .privacy: privacy
        case .about: about
        }
    }

    private var connectionInfo: (text: String, color: Color) {
        switch state.status {
        case .connected: return ("Connected", P.landed)
        case .connecting: return ("Connecting", P.hold)
        case .unreachable: return ("Not reachable", P.cutaway)
        case .off: return ("Not connected", P.ink3)
        }
    }

    private func syncModelDrafts() {
        customModelDraft = state.model
        if let account = BrainLaunch.provider(named: state.provider).keyAccount, keyAccount != account {
            keyAccount = account
            keyDraft = KeychainDraft()
        }
    }

    // MARK: - General

    var general: some View {
        Form {
            Section(header: FormHeader("Behavior")) {
                VStack(alignment: .leading, spacing: 6) {
                    LabeledContent("Input mode") {
                        ModeSegments(mode: $state.mode, driveAllowed: state.driveConsent)
                            .frame(width: 310)
                    }
                    Text(state.mode.note)
                        .font(T.callout)
                        .foregroundStyle(P.ink2)
                }
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Text("Speed").font(T.body).foregroundStyle(P.ink)
                        Spacer()
                        Text("Careful").font(T.caption).foregroundStyle(P.ink3)
                        Slider(value: $state.speed, in: 0...1, step: 0.5)
                            .frame(width: 150)
                            .accessibilityLabel("Speed")
                        Text("Fast").font(T.caption).foregroundStyle(P.ink3)
                    }
                    Text("Careful waits for the screen to settle after every step.")
                        .font(T.callout)
                        .foregroundStyle(P.ink2)
                }
                SettingToggle(title: "Show the buddy", isOn: $state.showBuddy)
                SettingToggle(title: "Follow my cursor when idle", isOn: $state.followCursor)
            }

            Section(header: FormHeader("On-screen drawing")) {
                SettingToggle(
                    title: "Let Freefall draw on my screen",
                    subtitle: "Boxes, arrows, numbered steps and written answers. Press Esc or click to clear.",
                    isOn: $state.drawingOn
                )
                SettingToggle(
                    title: "Let the model see its drawings",
                    subtitle: "Includes drawings in screenshots so the model can verify them. Off in Private mode.",
                    isOn: $state.drawingsVisible
                )
                .disabled(!state.drawingOn)
                Picker("Pointer speed", selection: $state.cursorSpeed) {
                    Text("Slow").tag(Theme.Buddy.Speed.slow)
                    Text("Normal").tag(Theme.Buddy.Speed.normal)
                    Text("Fast").tag(Theme.Buddy.Speed.fast)
                }
                .pickerStyle(.segmented)
            }

            startupSection

            Section(header: FormHeader("Setup")) {
                LabeledContent {
                    Button("Run onboarding again") { state.runOnboarding() }
                        .accessibilityHint("Opens the first-run setup from the start. Your settings and consent stay.")
                } label: {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Onboarding").font(T.body).foregroundStyle(P.ink)
                        Text("Revisit model setup, permissions and voice without losing your settings.")
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
            }
        }
    }

    var startupSection: some View {
        Section(header: FormHeader("Startup & updates")) {
            SettingToggle(
                title: "Open Freefall at login",
                subtitle: launchNote,
                isOn: Binding(get: { launchAtLogin }, set: { on in
                    state.loginItem.set(on)
                    launchAtLogin = state.loginItem.isOn
                    launchNote = state.loginItem.note
                })
            )
            SettingToggle(
                title: "Check for updates once a day",
                subtitle: "Checks GitHub for newer signed releases and notifies you; never downloads automatically.",
                isOn: $state.updateDaily
            )
        }
        .onAppear {
            launchAtLogin = state.loginItem.isOn
            launchNote = state.loginItem.note
        }
    }

    // MARK: - Models (Switching + Credentials + Live + Brain)

    var models: some View {
        let currentProvider = BrainLaunch.provider(named: state.provider)
        let availability = state.providerAvailability(state.provider)
        let options = state.modelOptions(for: state.provider)
        let benchmarkLines = ModelPicksNote(provider: state.provider, model: state.model).lines

        return Form {
            // Active model hero summary
            Section {
                activeModelCard(provider: currentProvider, availability: availability)
            }

            // Provider & model switcher
            Section(header: FormHeader("Switch model")) {
                Picker("Provider", selection: Binding(
                    get: { state.provider },
                    set: { name in state.switchModel(provider: name) }
                )) {
                    ForEach(BrainLaunch.providers, id: \.name) { p in
                        let status = state.providerAvailability(p.name)
                        HStack {
                            Text(p.name)
                            if status.isReady && !p.scripted {
                                Text(" · \(status.label)")
                            }
                        }
                        .tag(p.name)
                    }
                }

                // Model presets / discovered Ollama models
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(options.enumerated()), id: \.element.id) { idx, option in
                        if idx > 0 {
                            Divider().overlay(P.hairline).padding(.leading, 26)
                        }
                        modelOptionRow(option, selected: option.id.lowercased() == state.model.lowercased()) {
                            state.switchModel(provider: state.provider, model: option.id)
                        }
                    }
                }

                // Local (Ollama) discovery row
                if currentProvider.name == "Local" {
                    HStack {
                        Text(BrainLaunch.localPullHint(model: state.model))
                            .font(T.callout)
                            .foregroundStyle(P.ink2)
                            .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 8)
                        Button("Refresh") { state.refreshOllamaModels() }
                            .controlSize(.small)
                    }
                }

                // Custom model ID entry (for any non-scripted provider)
                if !currentProvider.scripted {
                    HStack(spacing: 8) {
                        Text("Custom model ID")
                            .font(T.callout)
                            .foregroundStyle(P.ink2)
                        Spacer(minLength: 6)
                        TextField("e.g. \(currentProvider.defaultModel)", text: $customModelDraft)
                            .font(T.mono)
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 215)
                            .onSubmit { applyCustomModel() }
                        Button("Apply") { applyCustomModel() }
                            .disabled(customModelDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                                      || customModelDraft.trimmingCharacters(in: .whitespacesAndNewlines) == state.model)
                    }
                }

                if !benchmarkLines.isEmpty {
                    DisclosureGroup("Benchmark notes", isExpanded: $showBenchmarks) {
                        VStack(alignment: .leading, spacing: 4) {
                            ForEach(benchmarkLines, id: \.self) { line in
                                Text(line)
                                    .font(T.callout)
                                    .foregroundStyle(P.ink2)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                        .padding(.top, 4)
                    }
                    .font(T.callout)
                    .foregroundStyle(P.ink2)
                }
            }

            // Contextual credential / sign-in section for the chosen provider + all keys
            Section(header: FormHeader("Credentials & accounts")) {
                if let account = currentProvider.keyAccount {
                    selectedProviderKeyRow(provider: currentProvider, account: account)
                }
                if currentProvider.name == ChatGPTPlan.providerName {
                    ChatGPTPlanRow(state: state)
                }

                DisclosureGroup("All API keys & signed-in plans", isExpanded: $showAllKeys) {
                    VStack(alignment: .leading, spacing: 10) {
                        // Overview of every keyed provider
                        ForEach(BrainLaunch.providers.filter { $0.keyAccount != nil }, id: \.name) { p in
                            if let account = p.keyAccount {
                                let saved = state.keyIsSaved(account)
                                HStack(spacing: 8) {
                                    Circle().fill(saved ? P.landed : P.ink3.opacity(0.4)).frame(width: 6, height: 6)
                                    Text(p.name).font(T.body).foregroundStyle(P.ink)
                                    Text(account).font(T.mono).foregroundStyle(P.ink3)
                                    Spacer()
                                    if saved {
                                        Text("Saved").font(T.caption).foregroundStyle(P.landed)
                                    }
                                    Button(saved ? "Replace" : "Add") {
                                        keyAccount = account
                                        keyDraft = KeychainDraft()
                                        keyDraft.beginReplacement()
                                    }
                                    .controlSize(.small)
                                }
                            }
                        }

                        if keyDraft.replacing || !state.keyIsSaved(keyAccount) {
                            Divider().overlay(P.hairline)
                            VStack(alignment: .leading, spacing: 6) {
                                HStack {
                                    Text("Edit key:").font(T.callout).foregroundStyle(P.ink2)
                                    Picker("", selection: $keyAccount) {
                                        ForEach(BrainLaunch.keyAccounts, id: \.self) { Text($0).font(T.mono) }
                                    }
                                    .labelsHidden()
                                    .frame(width: 190)
                                    .onChange(of: keyAccount) { _, _ in
                                        keyDraft = KeychainDraft()
                                    }
                                }
                                HStack(spacing: 8) {
                                    SecureField("Paste API key for \(keyAccount)", text: $keyDraft.value)
                                        .textFieldStyle(.roundedBorder)
                                    Button("Save") {
                                        if keyDraft.save(using: { KeychainStore.save($0, account: keyAccount) }) {
                                            state.keySaved(account: keyAccount)
                                        }
                                    }
                                    .disabled(!keyDraft.canSave)
                                }
                                if keyDraft.saveFailed {
                                    Text("Could not save to Keychain. Try again.")
                                        .font(T.callout).foregroundStyle(P.cutaway)
                                }
                            }
                        }

                        if currentProvider.name != ChatGPTPlan.providerName {
                            Divider().overlay(P.hairline)
                            ChatGPTPlanRow(state: state)
                        }
                    }
                    .padding(.top, 6)
                }
                .font(T.callout)

                Text("Keys stay in your login Keychain and are passed only to the local brain process—never to files, logs or remote servers.")
                    .font(T.callout)
                    .foregroundStyle(P.ink2)
            }

            // Live mode model switcher
            Section(header: FormHeader("Live mode model")) {
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(ModelCatalog.liveOptions.enumerated()), id: \.element.id) { idx, opt in
                        if idx > 0 {
                            Divider().overlay(P.hairline).padding(.leading, 26)
                        }
                        let selected = state.liveSpec.lowercased() == opt.spec.lowercased()
                        let hasKey = state.keyIsSaved(opt.keyAccount)
                        Button {
                            state.switchLiveProvider(opt.spec)
                        } label: {
                            HStack(spacing: 10) {
                                Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                                    .font(.system(size: 14, weight: .semibold))
                                    .foregroundStyle(selected ? P.canopy : P.ink3)
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(opt.name).font(T.body.weight(selected ? .semibold : .regular)).foregroundStyle(P.ink)
                                    Text(opt.detail).font(T.callout).foregroundStyle(P.ink2)
                                }
                                Spacer(minLength: 8)
                                BadgeTag(text: hasKey ? "Key saved" : "Needs key", color: hasKey ? P.landed : P.hold)
                            }
                            .padding(.vertical, 6)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            // Brain connection (collapsible unless there's an error/note)
            Section(header: FormHeader("Brain server")) {
                DisclosureGroup(
                    isExpanded: Binding(
                        get: { showBrainAdvanced || state.brainNote != nil || isUnreachable },
                        set: { showBrainAdvanced = $0 }
                    )
                ) {
                    VStack(alignment: .leading, spacing: 10) {
                        LabeledContent("Server URL") {
                            HStack(spacing: 8) {
                                TextField("", text: $state.brainURL)
                                    .font(T.mono)
                                    .textFieldStyle(.roundedBorder)
                                    .frame(width: 230)
                                    .onSubmit { state.connect() }
                                if isUnreachable {
                                    Button("Retry") { state.connect() }
                                }
                            }
                        }
                        if let note = state.brainNote {
                            Text(note)
                                .font(T.callout)
                                .foregroundStyle(isUnreachable ? P.cutaway : P.ink2)
                                .textSelection(.enabled)
                        }
                        SettingToggle(
                            title: "Start the brain automatically",
                            subtitle: "Launches a local brain with your selected model and keys when nothing answers at a local URL.",
                            isOn: $state.autoStartBrain
                        )
                    }
                    .padding(.top, 6)
                } label: {
                    HStack {
                        Text("Connection & local brain").font(T.body).foregroundStyle(P.ink)
                        Spacer()
                        Text(state.brainURL).font(T.mono).foregroundStyle(P.ink3).lineLimit(1)
                    }
                }
            }
        }
        .onAppear {
            syncModelDrafts()
            if state.chatgptSignIn == .unchecked { state.checkChatGPTPlan() }
            if state.ollamaModels.isEmpty { state.refreshOllamaModels() }
        }
    }

    private var isUnreachable: Bool {
        if case .unreachable = state.status { return true }
        return false
    }

    private func applyCustomModel() {
        let trimmed = customModelDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        state.switchModel(provider: state.provider, model: trimmed)
    }

    private func activeModelCard(provider: BrainLaunch.Provider, availability: ModelCatalog.Availability) -> some View {
        let pillColor: Color = {
            switch availability {
            case .ready: return P.landed
            case .needsSetup: return P.hold
            case .demo: return P.ink3
            }
        }()
        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .center, spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(state.activeModelLabel)
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(P.ink)
                        BadgeTag(text: provider.name, color: P.canopy)
                    }
                    Text("\(state.providerSpec) · \(state.modelDataSummary(provider: state.provider, model: state.model))")
                        .font(T.callout)
                        .foregroundStyle(P.ink2)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                Spacer(minLength: 8)
                StatusPill(text: availability.label, color: pillColor)
            }
            if provider.scripted {
                Text(ModelChoice.demoNotice)
                    .font(T.callout)
                    .foregroundStyle(P.holdDeep)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.vertical, 2)
    }

    private func modelOptionRow(_ option: ModelCatalog.Option, selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 10) {
                Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(selected ? P.canopy : P.ink3)
                VStack(alignment: .leading, spacing: 1) {
                    HStack(spacing: 6) {
                        Text(option.name)
                            .font(T.body.weight(selected ? .semibold : .regular))
                            .foregroundStyle(P.ink)
                        if option.id.lowercased() != option.name.lowercased() && option.id != "default" && option.id != "demo" {
                            Text(option.id)
                                .font(T.mono)
                                .foregroundStyle(P.ink3)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        }
                    }
                    Text(option.detail)
                        .font(T.callout)
                        .foregroundStyle(P.ink2)
                        .lineLimit(1)
                }
                Spacer(minLength: 8)
                if let badge = option.badge {
                    BadgeTag(
                        text: badge,
                        color: badge == "Recommended" ? P.canopy : badge == "Installed" || badge == "Local" ? P.landed : P.ink2
                    )
                }
            }
            .padding(.vertical, 6)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
    }

    @ViewBuilder
    private func selectedProviderKeyRow(provider: BrainLaunch.Provider, account: String) -> some View {
        let isSaved = state.keyIsSaved(account)
        let editingThis = keyAccount == account && keyDraft.replacing
        VStack(alignment: .leading, spacing: 6) {
            if isSaved && !editingThis {
                LabeledContent {
                    HStack(spacing: 8) {
                        StatusPill(text: "Saved in Keychain", color: P.landed)
                        Button("Replace") {
                            keyAccount = account
                            keyDraft = KeychainDraft()
                            keyDraft.beginReplacement()
                        }
                    }
                } label: {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("\(provider.name) API key").font(T.body).foregroundStyle(P.ink)
                        Text(account).font(T.mono).foregroundStyle(P.ink3)
                    }
                }
            } else {
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Text("\(provider.name) API key").font(T.body).foregroundStyle(P.ink)
                        Spacer()
                        Text(account).font(T.mono).foregroundStyle(P.ink3)
                    }
                    HStack(spacing: 8) {
                        SecureField("Paste your \(provider.name) key", text: Binding(
                            get: { keyAccount == account ? keyDraft.value : "" },
                            set: { val in
                                if keyAccount != account {
                                    keyAccount = account
                                    keyDraft = KeychainDraft()
                                }
                                keyDraft.value = val
                            }
                        ))
                        .textFieldStyle(.roundedBorder)
                        Button("Save") {
                            if keyAccount != account { keyAccount = account }
                            if keyDraft.save(using: { KeychainStore.save($0, account: account) }) {
                                state.keySaved(account: account)
                            }
                        }
                        .disabled(keyAccount != account || !keyDraft.canSave)
                        if editingThis {
                            Button("Cancel") { keyDraft = KeychainDraft() }
                        }
                    }
                    if keyAccount == account && keyDraft.saveFailed {
                        Text("Could not save to Keychain. Try again.")
                            .font(T.callout).foregroundStyle(P.cutaway)
                    }
                    Text(provider.keyHint)
                        .font(T.callout)
                        .foregroundStyle(P.ink2)
                }
            }
        }
    }

    // MARK: - Safety

    var safety: some View {
        Form {
            Section(header: FormHeader("Confirmations")) {
                SettingToggle(
                    title: "Ask before sending, deleting, paying or entering a password",
                    subtitle: "When off, Freefall still asks before quitting an app or closing a window or tab.",
                    isOn: $state.confirmRisky
                )
                Stepper(value: $state.countdown, in: 1...10) {
                    VStack(alignment: .leading, spacing: 2) {
                        HStack {
                            Text("Countdown").font(T.body).foregroundStyle(P.ink)
                            Spacer()
                            Text("\(state.countdown) s")
                                .font(T.monoStrong.monospacedDigit())
                                .foregroundStyle(P.ink2)
                        }
                        Text("How long a confirmation waits. If you don't confirm, Freefall cancels the action.")
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
            }

            Section(header: FormHeader("Control")) {
                SettingToggle(
                    title: "Allow Drive mode",
                    subtitle: "Drive uses your real mouse and keyboard. Move your pointer or press Esc twice to take over.",
                    isOn: $state.driveConsent
                )
                VStack(alignment: .leading, spacing: 6) {
                    Picker("Pointer tolerance", selection: $state.pointerTolerance) {
                        ForEach(PointerTolerance.allCases, id: \.self) { Text($0.title).tag($0) }
                    }
                    .pickerStyle(.segmented)
                    Text(state.pointerTolerance.note + " Applies to Drive and Dry-run.")
                        .font(T.callout).foregroundStyle(P.ink2)
                }
            }

            Section(header: FormHeader("Emergency stop")) {
                LabeledContent {
                    Keycap(text: "Esc Esc")
                } label: {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Stop everything").font(T.body).foregroundStyle(P.ink)
                        Text("Always enabled and cannot be turned off.").font(T.callout).foregroundStyle(P.ink2)
                    }
                }
            }
        }
    }

    // MARK: - Privacy

    var privacy: some View {
        Form {
            Section(header: FormHeader("What leaves your Mac")) {
                Picker("Share", selection: $state.captureMode) {
                    Text("Whole screen").tag(CaptureMode.screen)
                    Text("Private mode: one app").tag(CaptureMode.app)
                }
                if state.captureMode == .app {
                    Picker("App to share", selection: $state.privateApp) {
                        Text("Pick an app").tag("")
                        ForEach(Self.appChoices(state.privateApp), id: \.self) { Text($0).tag($0) }
                    }
                }
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        Circle().fill(P.canopy).frame(width: 6, height: 6)
                        Text(state.sendingText + ".")
                            .font(T.callout.weight(.medium))
                            .foregroundStyle(P.ink)
                    }
                    Text(state.captureMode == .screen
                         ? "Streams the active display, your voice and the active app's text while Freefall runs."
                         : "Only that app's windows are sent; everything else is masked black, and Freefall acts only there.")
                        .font(T.callout).foregroundStyle(P.ink2)
                    if state.companion.memoryEnabled {
                        Text(state.shownRecipients.isEmpty ? Disclosure.memoryLocal : Disclosure.memorySent)
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                    if appNotes.answer.enabled, !appNotes.answer.apps.isEmpty {
                        Text(Disclosure.appNotesLine(recipient: state.notesRecipient))
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
            }

            Section(header: FormHeader("Capture protection")) {
                SettingToggle(
                    title: "Let the model see Freefall",
                    subtitle: "When off, the buddy, pills and command box are hidden from screen capture.",
                    isOn: $state.letModelSeeFreefall
                )
                SettingToggle(
                    title: "Hide password managers",
                    subtitle: "Masks 1Password, Bitwarden, KeePassXC, Dashlane, LastPass, Proton Pass, Keychain Access, Passwords and password prompts. Browser extension popups are not covered.",
                    isOn: $state.hidePasswordManagers
                )
            }

            Section(header: FormHeader("Permissions")) {
                let granted = state.currentPermissions()
                permissionRow("Screen Recording", granted.screenRecordingWorks) {
                    PermissionsModel.open("Privacy_ScreenCapture")
                }
                permissionRow(ControlPermission.name(), granted.accessibility) {
                    PermissionsModel.open("Privacy_Accessibility")
                }
                if let note = ControlPermission.note() {
                    Text(note).font(T.callout).foregroundStyle(P.ink2)
                }
                if let stale = InputReadiness.staleGrantNote(granted) {
                    Text(stale).font(T.callout).foregroundStyle(P.ink2)
                }
                permissionRow("Microphone", mic.status == .authorized,
                              button: mic.status == .notDetermined ? "Allow" : "Open") {
                    Task { await mic.resolve { PermissionsModel.open("Privacy_Microphone") } }
                }
                .disabled(mic.requesting)
                .onAppear { mic.refresh() }
                .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
                    mic.refresh()
                }
            }

            memorySection
            appNotesSection
        }
    }

    /// Running apps for the Private mode picker, keeping the saved one listed.
    static func appChoices(_ saved: String) -> [String] {
        var apps = AppState.shareableApps()
        if !saved.isEmpty, !apps.contains(saved) { apps.insert(saved, at: 0) }
        return apps
    }

    func permissionRow(_ name: String, _ ok: Bool, button: String = "Open", action: @escaping () -> Void) -> some View {
        LabeledContent(name) {
            HStack(spacing: 8) {
                StatusPill(text: ok ? "Allowed" : "Not allowed", color: ok ? P.landed : P.ink3)
                Button(button, action: action)
            }
        }
    }

    // MARK: - Shortcuts

    var shortcuts: some View {
        Form {
            Section(header: FormHeader("Global shortcuts")) {
                LabeledContent("Push to talk (hold)") {
                    ShortcutRecorder(current: state.companion.talk, others: [state.companion.stop, state.companion.open],
                                     clearable: false) { s in
                        if let s { state.companion.talk = s }
                    }
                }
                LabeledContent("Open the command box") {
                    ShortcutRecorder(current: state.companion.open, others: [state.companion.talk, state.companion.stop],
                                     clearable: true) { s in
                        state.companion.open = s
                    }
                }
                if let note = state.openShortcutNote {
                    Text(note).font(T.callout).foregroundStyle(P.cutaway)
                }
                LabeledContent("Also stop with") {
                    ShortcutRecorder(current: state.companion.stop, others: [state.companion.talk, state.companion.open],
                                     clearable: true) { s in
                        state.companion.stop = s
                    }
                }
                if let note = state.shortcutNote {
                    Text(note).font(T.callout).foregroundStyle(P.cutaway)
                }
                if state.companion.talk != .defaultTalk {
                    Button("Restore default (⌃Space)") { state.companion.talk = .defaultTalk }
                        .buttonStyle(LinkButton(color: P.canopy))
                }
            }

            Section(header: FormHeader("Built-in controls")) {
                LabeledContent("Stop everything") { Keycap(text: "Esc Esc") }
                LabeledContent("Confirm / cancel") {
                    HStack(spacing: 6) { Keycap(text: "Return"); Keycap(text: "Esc") }
                }
                Text("Esc twice always stops everything. Shortcuts reserved by macOS (Spotlight, screenshots, app switching) are automatically refused.")
                    .font(T.callout)
                    .foregroundStyle(P.ink2)
            }
        }
    }

    // MARK: - Voice

    var voice: some View {
        Form {
            Section(header: FormHeader("Microphone & call mode")) {
                Picker("Microphone", selection: Binding(
                    get: { state.companion.microphoneUID ?? "" },
                    set: { state.companion.microphoneUID = $0.isEmpty ? nil : $0 }
                )) {
                    Text("System default").tag("")
                    ForEach(microphoneList) { Text($0.name).tag($0.uid) }
                    if let uid = state.companion.microphoneUID, MicrophoneChoice.resolve(uid: uid, in: microphoneList) == nil {
                        Text("Not connected (system default)").tag(uid)
                    }
                }
                if state.listening || state.live || state.earOpen {
                    MicrophoneLevel(model: state.overlay.model)
                }
                SettingToggle(
                    title: "Boost quiet speech",
                    subtitle: "Raises soft voices across microphone modes. Turn off if it picks up room noise.",
                    isOn: $state.companion.boostQuietSpeech
                )
                SettingToggle(
                    title: "Call mode: only when I say \u{201C}Skydive\u{201D}",
                    subtitle: "When off, macOS 26 with Apple Intelligence filters out speech not meant for Freefall. Turn on in a busy room.",
                    isOn: $state.callNeedsName
                )
                LabeledContent("Audio format") {
                    Text("24 kHz mono · 40 ms chunks").font(T.mono).foregroundStyle(P.ink2)
                }
            }

            Section(header: FormHeader("Speech to text")) {
                SettingToggle(
                    title: "Voice stays on this Mac",
                    subtitle: localVoiceSubtitle,
                    isOn: Binding(get: { state.voiceLocal }, set: { on in state.setVoiceLocal(on) })
                )
                Picker("Language", selection: Binding(
                    get: { state.voiceLanguage },
                    set: { code in
                        state.voiceLanguage = code
                        state.brainSettingsChanged()
                    }
                )) {
                    ForEach(BrainLaunch.Voice.languages, id: \.code) { Text($0.name).tag($0.code) }
                }
            }

            SpeechRecognitionSection(state: state)

            Section(header: FormHeader("Spoken replies")) {
                SettingToggle(
                    title: "Speak replies",
                    subtitle: "Reads answers out loud in addition to showing them on screen.",
                    isOn: $state.voiceOn
                )
                Group {
                    Picker("Voice engine", selection: $state.voiceEngine) {
                        Text("On this Mac").tag(SpeechSettings.Engine.system)
                        Text("OpenAI (cloud)").tag(SpeechSettings.Engine.openai)
                    }
                    .onChange(of: state.voiceEngine) { _, _ in state.voiceName = "" }
                    Picker("Voice", selection: $state.voiceName) {
                        Text("Default").tag("")
                        if state.voiceEngine == .system {
                            ForEach(SystemSpeech.voices, id: \.id) { v in Text(v.name).tag(v.id) }
                        } else {
                            ForEach(SpeechSettings.cloudVoices, id: \.self) { Text($0.capitalized).tag($0) }
                        }
                    }
                    HStack {
                        Text("Rate").font(T.body).foregroundStyle(P.ink)
                        Spacer()
                        Text("Slow").font(T.caption).foregroundStyle(P.ink3)
                        Slider(value: $state.voiceRate, in: 0...1)
                            .frame(width: 150)
                            .accessibilityLabel("Speech rate")
                        Text("Fast").font(T.caption).foregroundStyle(P.ink3)
                    }
                    LabeledContent("Test") {
                        Button("Play a test reply") { state.playTestReply() }
                            .accessibilityHint("Speaks one sample line in the chosen voice. No microphone needed.")
                    }
                }
                .disabled(!state.voiceOn)
                .opacity(state.voiceOn ? 1 : 0.55)

                Text(state.voiceEngine == .system
                     ? "Spoken on this Mac with no key. The talk keys or Esc stop playback immediately."
                     : (state.keyIsSaved("OPENAI_API_KEY")
                        ? "Streams reply text to OpenAI using your OpenAI key. Talk keys or Esc stop it."
                        : "Needs an OpenAI key in Settings > Models. Falls back to on-device speech until then."))
                    .font(T.callout)
                    .foregroundStyle(P.ink2)
            }
        }
        .onAppear { microphoneList = state.microphones.inputDevices() }
    }

    private var localVoiceSubtitle: String {
        var base = "Uses a local Whisper server at \(BrainLaunch.Voice.localURL). Live mode stays off while this is on."
        if let m = LocalSpeechModel.named(state.speechModel) {
            base += " \(m.name) is active below, so Live stays off even with this switch off."
        }
        return base
    }

    // MARK: - Memory & App Notes

    var memorySection: some View {
        Section(header: FormHeader("Memory")) {
            SettingToggle(
                title: "Remember recent tasks and preferences",
                subtitle: "Stored locally in ~/.freefall/memory.json. A brief summary is included with requests to your chosen model.",
                isOn: $state.companion.memoryEnabled
            )
            if memoryContents.isEmpty {
                Text("Nothing remembered yet.").font(T.callout).foregroundStyle(P.ink3)
            } else {
                ForEach(memoryContents.preferences) { e in
                    LabeledContent("Preference") { Text(e.text).font(T.callout).lineLimit(2).textSelection(.enabled) }
                }
                ForEach(memoryContents.tasks) { e in
                    LabeledContent("Task") { Text(e.text).font(T.callout).lineLimit(1).truncationMode(.middle).textSelection(.enabled) }
                }
            }
            HStack {
                Spacer()
                Button("Clear memory") {
                    state.clearMemory()
                    memoryContents = state.memory.load()
                }
                .disabled(memoryContents.isEmpty)
            }
        }
        .onAppear { memoryContents = state.memory.load() }
    }

    /// Per-app notes (#143): the brain keeps them and sends an app's notes
    /// only while that app is the one Freefall works in or the one in front.
    var appNotesSection: some View {
        Section(header: FormHeader("Notes for one app")) {
            Text("Per-app instructions (such as email sign-offs) sent only while Freefall works in that app. Never disables confirmations.")
                .font(T.callout).foregroundStyle(P.ink2)
            if !appNotes.answer.enabled {
                Text("Notes are disabled in the brain's config (app_notes = false).")
                    .font(T.callout).foregroundStyle(P.ink3)
            }
            ForEach(appNotes.answer.appNames, id: \.self) { app in
                LabeledContent(app) {
                    HStack(alignment: .top, spacing: 8) {
                        VStack(alignment: .leading, spacing: 2) {
                            // Keyed by position, never by the text: two equal notes
                            // would make SwiftUI log a fault that quotes them.
                            ForEach(Array((appNotes.answer.apps[app] ?? []).enumerated()), id: \.offset) { _, line in
                                Text(line).font(T.callout).lineLimit(2).textSelection(.enabled)
                            }
                        }
                        Button("Remove") { removeNotesApp = app }
                            .controlSize(.small)
                            .disabled(appNotes.working)
                    }
                }
            }
            Picker("App", selection: $noteApp) {
                Text("Choose a running app").tag("")
                ForEach(appNotes.choices, id: \.self) { Text($0).tag($0) }
            }
            HStack(spacing: 8) {
                TextField("One-line instruction (up to 200 chars)", text: $noteText)
                    .textFieldStyle(.roundedBorder)
                Button("Add") {
                    appNotes.add(app: noteApp, note: noteText) { ok in if ok { noteText = "" } }
                }
                .disabled(appNotes.working || noteApp.isEmpty || noteText.trimmingCharacters(in: .whitespaces).isEmpty)
            }
            if let why = appNotes.error { Text(why).font(T.callout).foregroundStyle(P.cutaway) }
        }
        .confirmationDialog(
            "Remove all notes for \(removeNotesApp ?? "this app")?",
            isPresented: Binding(get: { removeNotesApp != nil }, set: { if !$0 { removeNotesApp = nil } }),
            titleVisibility: .visible
        ) {
            Button("Remove all notes", role: .destructive) {
                if let app = removeNotesApp { appNotes.remove(app: app) }
                removeNotesApp = nil
            }
            Button("Cancel", role: .cancel) { removeNotesApp = nil }
        } message: {
            Text("Every note for this app is deleted. This cannot be undone.")
        }
        .onAppear {
            appNotes.refreshChoices()
            appNotes.refresh()
        }
    }

    // MARK: - About

    var about: some View {
        Form {
            Section {
                HStack(spacing: 14) {
                    CloudMark(size: 44)
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 8) {
                            Text("Freefall").font(.system(size: 18, weight: .semibold)).foregroundStyle(P.ink)
                            BadgeTag(text: "v\(Freefall.version)", color: P.canopy)
                        }
                        Text("Open source, model-agnostic computer control for macOS.")
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
                .padding(.vertical, 4)
            }

            Section(header: FormHeader("Diagnostics")) {
                LabeledContent {
                    HStack(spacing: 8) {
                        if let reportNote { Text(reportNote).font(T.caption).foregroundStyle(P.landed) }
                        Button("Copy report") {
                            reportNote = state.pasteboard.write(state.diagnosticReport()) ? "Copied" : "Could not copy"
                        }
                    }
                } label: {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Something not working?").font(T.body).foregroundStyle(P.ink)
                        Text(DiagnosticReport.contents).font(T.callout).foregroundStyle(P.ink2)
                    }
                }
            }
        }
    }
}
