import Foundation

public enum LifecycleState: String, Codable, Sendable, Equatable, CaseIterable {
    case ephemeral
    case active
    case archived
}

public enum JSONValue: Codable, Sendable, Equatable {
    case null
    case bool(Bool)
    case number(Double)
    case string(String)
    case array([JSONValue])
    case object([String: JSONValue])

    public init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            self = .null
        } else if let value = try? container.decode(Bool.self) {
            self = .bool(value)
        } else if let value = try? container.decode(Double.self) {
            self = .number(value)
        } else if let value = try? container.decode(String.self) {
            self = .string(value)
        } else if let value = try? container.decode([JSONValue].self) {
            self = .array(value)
        } else if let value = try? container.decode([String: JSONValue].self) {
            self = .object(value)
        } else {
            throw DecodingError.dataCorruptedError(
                in: container,
                debugDescription: "Unsupported JSON value"
            )
        }
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .null:
            try container.encodeNil()
        case .bool(let value):
            try container.encode(value)
        case .number(let value):
            try container.encode(value)
        case .string(let value):
            try container.encode(value)
        case .array(let value):
            try container.encode(value)
        case .object(let value):
            try container.encode(value)
        }
    }
}

public struct SessionSummary: Codable, Sendable, Equatable, Identifiable {
    public var sessionId: String
    public var title: String
    public var lifecycle: LifecycleState
    public var starred: Bool
    public var artifactIds: [String]
    public var updatedAtMs: Int64?

    public var id: String { sessionId }

    public init(
        sessionId: String,
        title: String,
        lifecycle: LifecycleState,
        starred: Bool,
        artifactIds: [String] = [],
        updatedAtMs: Int64? = nil
    ) {
        self.sessionId = sessionId
        self.title = title
        self.lifecycle = lifecycle
        self.starred = starred
        self.artifactIds = artifactIds
        self.updatedAtMs = updatedAtMs
    }

    enum CodingKeys: String, CodingKey {
        case sessionId = "session_id"
        case title
        case lifecycle
        case starred
        case artifactIds = "artifact_ids"
        case updatedAtMs = "updated_at_ms"
    }
}

public struct ArtifactMeta: Codable, Sendable, Equatable, Identifiable {
    public var artifactId: String
    public var role: String
    public var lifecycle: LifecycleState
    public var expiresAt: String?
    public var starred: Bool
    public var schemaVer: Int
    public var rev: Int
    public var distHash: String
    public var distUrl: String

    public var id: String { artifactId }

    public init(
        artifactId: String,
        role: String,
        lifecycle: LifecycleState,
        expiresAt: String?,
        starred: Bool,
        schemaVer: Int,
        rev: Int,
        distHash: String,
        distUrl: String
    ) {
        self.artifactId = artifactId
        self.role = role
        self.lifecycle = lifecycle
        self.expiresAt = expiresAt
        self.starred = starred
        self.schemaVer = schemaVer
        self.rev = rev
        self.distHash = distHash
        self.distUrl = distUrl
    }

    enum CodingKeys: String, CodingKey {
        case artifactId = "artifact_id"
        case role
        case lifecycle
        case expiresAt = "expires_at"
        case starred
        case schemaVer = "schema_ver"
        case rev
        case distHash = "dist_hash"
        case distUrl = "dist_url"
    }
}

public struct ArtifactStateEnvelope: Codable, Sendable, Equatable {
    public var rev: Int
    public var schemaVer: Int
    public var data: [String: JSONValue]

    public init(rev: Int, schemaVer: Int, data: [String: JSONValue]) {
        self.rev = rev
        self.schemaVer = schemaVer
        self.data = data
    }

    enum CodingKeys: String, CodingKey {
        case rev
        case schemaVer = "schema_ver"
        case data
    }
}

public struct RunEventFrame: Codable, Sendable, Equatable {
    public var seq: Int
    public var tsMs: Int64
    public var kind: String
    public var payload: JSONValue

    public init(seq: Int, tsMs: Int64, kind: String, payload: JSONValue) {
        self.seq = seq
        self.tsMs = tsMs
        self.kind = kind
        self.payload = payload
    }

    enum CodingKeys: String, CodingKey {
        case seq
        case tsMs = "ts_ms"
        case kind
        case payload
    }
}

public struct ElicitationField: Codable, Sendable, Equatable, Identifiable {
    public var fieldId: String
    public var label: String
    public var kind: String
    public var required: Bool
    public var options: [String]

    public var id: String { fieldId }

    public init(
        fieldId: String,
        label: String,
        kind: String,
        required: Bool = false,
        options: [String] = []
    ) {
        self.fieldId = fieldId
        self.label = label
        self.kind = kind
        self.required = required
        self.options = options
    }

    enum CodingKeys: String, CodingKey {
        case fieldId = "field_id"
        case label
        case kind
        case required
        case options
    }
}

public struct ElicitationSchema: Codable, Sendable, Equatable, Identifiable {
    public var askId: String
    public var prompt: String
    public var fields: [ElicitationField]
    public var schemaVer: Int

    public var id: String { askId }

    public init(askId: String, prompt: String, fields: [ElicitationField], schemaVer: Int) {
        self.askId = askId
        self.prompt = prompt
        self.fields = fields
        self.schemaVer = schemaVer
    }

    enum CodingKeys: String, CodingKey {
        case askId = "ask_id"
        case prompt
        case fields
        case schemaVer = "schema_ver"
    }
}

public struct HumanGatePrompt: Codable, Sendable, Equatable, Identifiable {
    public var gateId: String
    public var title: String
    public var detail: String
    public var approveOnceLabel: String
    public var rejectAndSteerLabel: String

    public var id: String { gateId }

    public init(
        gateId: String,
        title: String,
        detail: String,
        approveOnceLabel: String = "Approve Once",
        rejectAndSteerLabel: String = "Reject & Steer"
    ) {
        self.gateId = gateId
        self.title = title
        self.detail = detail
        self.approveOnceLabel = approveOnceLabel
        self.rejectAndSteerLabel = rejectAndSteerLabel
    }

    enum CodingKeys: String, CodingKey {
        case gateId = "gate_id"
        case title
        case detail
        case approveOnceLabel = "approve_once_label"
        case rejectAndSteerLabel = "reject_and_steer_label"
    }
}

public struct MobileActionRequest: Codable, Sendable, Equatable {
    public var artifactId: String
    public var action: String
    public var expectRev: Int
    public var schemaVer: Int
    public var payload: [String: JSONValue]

    public init(
        artifactId: String,
        action: String,
        expectRev: Int,
        schemaVer: Int,
        payload: [String: JSONValue] = [:]
    ) {
        self.artifactId = artifactId
        self.action = action
        self.expectRev = expectRev
        self.schemaVer = schemaVer
        self.payload = Self.strippingAllowAlways(payload)
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        artifactId = try container.decode(String.self, forKey: .artifactId)
        action = try container.decode(String.self, forKey: .action)
        expectRev = try container.decode(Int.self, forKey: .expectRev)
        schemaVer = try container.decode(Int.self, forKey: .schemaVer)
        let rawPayload = try container.decodeIfPresent([String: JSONValue].self, forKey: .payload) ?? [:]
        payload = Self.strippingAllowAlways(rawPayload)
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(artifactId, forKey: .artifactId)
        try container.encode(action, forKey: .action)
        try container.encode(expectRev, forKey: .expectRev)
        try container.encode(schemaVer, forKey: .schemaVer)
        try container.encode(Self.strippingAllowAlways(payload), forKey: .payload)
    }

    public static func strippingAllowAlways(_ payload: [String: JSONValue]) -> [String: JSONValue] {
        var cleaned = payload
        cleaned.removeValue(forKey: "allow_always")
        cleaned.removeValue(forKey: "allowAlways")
        return cleaned
    }

    enum CodingKeys: String, CodingKey {
        case artifactId = "artifact_id"
        case action
        case expectRev = "expect_rev"
        case schemaVer = "schema_ver"
        case payload
    }
}
