// Line-oriented on-device planner. Each question gets a fresh session.
import Foundation
import FoundationModels

struct Input: Decodable {
    let instructions: String
    let prompt: String
    let tools: [String]
    let quotes: [String]

    func schema() throws -> GenerationSchema {
        let root = DynamicGenerationSchema(name: "Investigation", properties: [
            .init(name: "focus", description: "Copy the clause requesting the most distinctive additional analysis, beyond routine allocation and the event definition.",
                  schema: .init(name: "Clause", anyOf: quotes)),
            .init(name: "analysis", description: "Select the best matching tool for that follow-up.",
                  schema: .init(name: "Tool", anyOf: tools)),
            .init(name: "check", description: "One short question for the analyst to investigate. Use only details in the request. No conclusions.",
                  schema: .init(type: String.self))
        ])
        return try GenerationSchema(root: root, dependencies: [])
    }
}

func writeLine(_ info: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: info, options: [.sortedKeys]) {
        print(String(decoding: data, as: UTF8.self))
        fflush(stdout)
    }
}

@main
struct Planner {
    static func main() async {
        let model = SystemLanguageModel.default
        guard case .available = model.availability else {
            writeLine(["error": "On-device model unavailable: \(model.availability)"])
            return
        }
        writeLine(["ready": true])
        while let line = readLine() {
            var session: LanguageModelSession?
            do {
                let input = try JSONDecoder().decode(Input.self, from: Data(line.utf8))
                let current = LanguageModelSession(model: model, instructions: input.instructions)
                session = current
                let response = try await current.respond(to: input.prompt, schema: input.schema(),
                    options: GenerationOptions(samplingMode: .greedy, maximumResponseTokens: 384))
                let interpretation = try JSONSerialization.jsonObject(with: Data(response.content.jsonString.utf8))
                writeLine(["interpretation": interpretation,
                           "input_tokens": response.usage.input.totalTokenCount,
                           "output_tokens": response.usage.output.totalTokenCount])
            } catch {
                var report: [String: Any] = ["error": String(describing: error)]
                if let usage = session?.usage, usage.input.totalTokenCount > 0 {
                    report["input_tokens"] = usage.input.totalTokenCount
                    report["output_tokens"] = usage.output.totalTokenCount
                }
                writeLine(report)
            }
        }
    }
}
