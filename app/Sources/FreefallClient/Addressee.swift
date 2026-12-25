import Foundation
#if canImport(FoundationModels)
import FoundationModels
#endif

/// Decides whether something said in the room was meant for Freefall, so call
/// mode needs no wake word. Runs on Apple's on-device model: what was said
/// never leaves this Mac for it. In doubt the answer is no.
public enum Addressee {
    /// What was said, and the request Freefall took a moment ago, if any.
    public typealias Judge = @Sendable (_ said: String, _ lastRequest: String?) async -> Bool

    /// nil when this Mac has no such model (macOS before 26, or Apple
    /// Intelligence off): then only the wake word starts a request.
    public static func onDevice() -> Judge? {
        #if canImport(FoundationModels)
        guard #available(macOS 26, *) else { return nil }
        let model = SystemLanguageModel(guardrails: .permissiveContentTransformations)
        // Built by hand: the @Generable macro needs Xcode, and a described
        // Bool is judged far better than a bare yes or no.
        let verdict = DynamicGenerationSchema(name: "Verdict", properties: [
            .init(name: "forAssistant", description: "true only if this was said to the computer assistant",
                  schema: DynamicGenerationSchema(type: Bool.self)),
        ])
        guard model.isAvailable, let schema = try? GenerationSchema(root: verdict, dependencies: []) else { return nil }
        return { said, last in
            let session = LanguageModelSession(model: model, instructions: rules)
            let answer = try? await session.respond(to: prompt(said, last), schema: schema, options: GenerationOptions(sampling: .greedy))
            return (try? answer?.content.value(Bool.self, forProperty: "forAssistant")) == true
        }
        #else
        return nil
        #endif
    }

    static let rules = """
    A computer assistant hears everything said in a room through an open microphone. It can open apps, click, type, press keys, search, play and pause media, change the volume and settings, write and send messages, and answer questions about the screen. It has no body: it cannot fetch, hold or find things in the room. For each thing heard, decide if the person was talking TO the assistant.
    Yes: a command or question the computer can handle, such as "open Notes", "scroll down", "mute it", "what does this error mean", "check this for mistakes", "reply saying I'll be late".
    No: talk between people, phone calls, television, podcasts, thinking aloud, stories, statements, greetings, fillers and broken-off phrases. No for favours that need a person, such as passing the salt, getting a drink or finding a wallet.
    If unsure, answer no.
    """

    static func prompt(_ said: String, _ last: String?) -> String {
        guard let last else { return "Heard: \"\(said)\"" }
        return "The assistant just did this for the person: \"\(last)\". Short follow-ups such as \"no, the other one\", \"the third one\", "
            + "\"now save it\" or \"a bit more\" are for the assistant too: answer yes to those, and no to talk about anything else.\n"
            + "Heard: \"\(said)\""
    }
}
