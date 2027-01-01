import Foundation

public struct VoiceNoteReceipt: Codable, Sendable, Equatable {
    public var merchant: String
    public var total: String
    public var currency: String
    public var rawText: String
    public var fields: [String: String]

    public init(
        merchant: String,
        total: String,
        currency: String,
        rawText: String,
        fields: [String: String] = [:]
    ) {
        self.merchant = merchant
        self.total = total
        self.currency = currency
        self.rawText = rawText
        self.fields = fields
    }
}

/// Protocol-isolated structured extraction so Linux xtool iOS 17/18 SDKs compile without FoundationModels.
public protocol LocalExtractorProtocol: Sendable {
    func extractStructured(from text: String) throws -> [String: String]
    func normalizeVoiceNoteReceipt(_ transcript: String) throws -> VoiceNoteReceipt
}

/// Structured extraction surface used by on-device intelligence.
public protocol LocalStructuredExtractor: LocalExtractorProtocol {}

public enum LocalExtractorError: Error, Equatable {
    case emptyInput
}

/// Deterministic mock used until FoundationModels is available on device.
public struct FallbackRuleExtractor: LocalStructuredExtractor {
    public init() {}

    public func extractStructured(from text: String) throws -> [String: String] {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { throw LocalExtractorError.emptyInput }
        var fields: [String: String] = ["raw": trimmed]
        for line in trimmed.split(whereSeparator: \.isNewline) {
            let parts = line.split(separator: ":", maxSplits: 1).map {
                $0.trimmingCharacters(in: .whitespacesAndNewlines)
            }
            if parts.count == 2, !parts[0].isEmpty {
                fields[parts[0].lowercased()] = parts[1]
            }
        }
        return fields
    }

    public func normalizeVoiceNoteReceipt(_ transcript: String) throws -> VoiceNoteReceipt {
        let fields = try extractStructured(from: transcript)
        let merchant = fields["merchant"] ?? fields["store"] ?? firstCapitalizedToken(transcript)
        let total = fields["total"] ?? fields["amount"] ?? firstCurrencyAmount(transcript) ?? ""
        let currency = fields["currency"] ?? inferredCurrency(transcript)
        return VoiceNoteReceipt(
            merchant: merchant,
            total: total,
            currency: currency,
            rawText: transcript,
            fields: fields
        )
    }

    private func firstCapitalizedToken(_ text: String) -> String {
        let token = text.split(whereSeparator: { $0.isWhitespace || $0.isNewline }).first
        return token.map(String.init) ?? "unknown"
    }

    private func firstCurrencyAmount(_ text: String) -> String? {
        let pattern = #"([$€£])?\s*([0-9]+(?:\.[0-9]{2})?)"#
        guard let regex = try? NSRegularExpression(pattern: pattern) else { return nil }
        let range = NSRange(text.startIndex..<text.endIndex, in: text)
        guard let match = regex.firstMatch(in: text, range: range),
              let amountRange = Range(match.range(at: 2), in: text)
        else {
            return nil
        }
        return String(text[amountRange])
    }

    private func inferredCurrency(_ text: String) -> String {
        if text.contains("€") { return "EUR" }
        if text.contains("£") { return "GBP" }
        if text.contains("$") { return "USD" }
        return "USD"
    }
}

public enum LocalExtractorFactory {
    public static func makeDefault() -> any LocalExtractorProtocol {
        #if canImport(FoundationModels)
        if #available(iOS 26.0, *) {
            return FoundationModelsLocalExtractor()
        }
        #endif
        return FallbackRuleExtractor()
    }
}

#if canImport(FoundationModels)
import FoundationModels

@available(iOS 26.0, *)
public struct FoundationModelsLocalExtractor: LocalStructuredExtractor {
    public init() {}

    public func extractStructured(from text: String) throws -> [String: String] {
        try FallbackRuleExtractor().extractStructured(from: text)
    }

    public func normalizeVoiceNoteReceipt(_ transcript: String) throws -> VoiceNoteReceipt {
        try FallbackRuleExtractor().normalizeVoiceNoteReceipt(transcript)
    }
}
#endif
