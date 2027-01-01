import Foundation
import SwiftUI

/// Closed native SwiftUI SDUI catalog. Envelope JSON refresh costs $0 tokens.
public enum DeclarativeWidgetKind: String, CaseIterable, Sendable {
    case metricCard = "MetricCard"
    case comparisonTable = "ComparisonTable"
    case boundSliderControl = "BoundSliderControl"
    case statusToggleRow = "StatusToggleRow"
    case alertBanner = "AlertBanner"
}

extension MobileActionRequest {
    /// Dispatch a CAS state patch using expect_rev / schema_ver from the current envelope.
    public static func statePatch(
        artifactId: String,
        expectRev: Int,
        schemaVer: Int,
        payload: [String: JSONValue]
    ) -> MobileActionRequest {
        MobileActionRequest(
            artifactId: artifactId,
            action: "statePatch",
            expectRev: expectRev,
            schemaVer: schemaVer,
            payload: payload
        )
    }
}

public struct MetricCard: View {
    public let title: String
    public let value: String
    public let subtitle: String

    public init(title: String, value: String, subtitle: String = "") {
        self.title = title
        self.value = value
        self.subtitle = subtitle
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.caption)
                .foregroundStyle(.secondary)
            Text(value)
                .font(.title2.weight(.semibold))
            if !subtitle.isEmpty {
                Text(subtitle)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(Color.secondary.opacity(0.12), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

public struct ComparisonTable: View {
    public let title: String
    public let rows: [(label: String, left: String, right: String)]

    public init(title: String, rows: [(label: String, left: String, right: String)]) {
        self.title = title
        self.rows = rows
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title)
                .font(.headline)
            ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                HStack {
                    Text(row.label)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    Text(row.left)
                        .frame(maxWidth: .infinity, alignment: .trailing)
                    Text(row.right)
                        .frame(maxWidth: .infinity, alignment: .trailing)
                }
                .font(.subheadline)
            }
        }
        .padding(12)
        .background(Color.secondary.opacity(0.12), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

public struct BoundSliderControl: View {
    public let title: String
    public let range: ClosedRange<Double>
    @Binding public var value: Double
    public var onCommit: (Double) -> Void

    public init(
        title: String,
        range: ClosedRange<Double> = 0...1,
        value: Binding<Double>,
        onCommit: @escaping (Double) -> Void
    ) {
        self.title = title
        self.range = range
        self._value = value
        self.onCommit = onCommit
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(title)
                Spacer()
                Text(String(format: "%.2f", value))
                    .foregroundStyle(.secondary)
            }
            Slider(value: $value, in: range, onEditingChanged: { editing in
                if !editing {
                    onCommit(value)
                }
            })
        }
        .padding(12)
        .background(Color.secondary.opacity(0.12), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

public struct StatusToggleRow: View {
    public let title: String
    @Binding public var isOn: Bool
    public var onChange: (Bool) -> Void

    public init(title: String, isOn: Binding<Bool>, onChange: @escaping (Bool) -> Void) {
        self.title = title
        self._isOn = isOn
        self.onChange = onChange
    }

    public var body: some View {
        Toggle(title, isOn: $isOn)
            .onChange(of: isOn) { _, newValue in
                onChange(newValue)
            }
            .padding(12)
            .background(Color.secondary.opacity(0.12), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

public struct AlertBanner: View {
    public let title: String
    public let detail: String
    public let severity: String

    public init(title: String, detail: String, severity: String = "info") {
        self.title = title
        self.detail = detail
        self.severity = severity
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.headline)
            Text(detail)
                .font(.subheadline)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(bannerColor.opacity(0.18), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private var bannerColor: Color {
        switch severity.lowercased() {
        case "error", "critical":
            return .red
        case "warn", "warning":
            return .orange
        default:
            return .blue
        }
    }
}

/// Renders ArtifactStateEnvelope.data JSON through the closed catalog at $0 token refresh cost.
public struct DeclarativeWidgetCatalog: View {
    public static let tokenRefreshCost = "$0"
    public static let expectRevWireKey = "expect_rev"
    public static let schemaVerWireKey = "schema_ver"

    public let artifactId: String
    public let envelope: ArtifactStateEnvelope
    public var onAction: (MobileActionRequest) -> Void

    @State private var sliderValues: [String: Double] = [:]
    @State private var toggleValues: [String: Bool] = [:]

    public init(
        artifactId: String,
        envelope: ArtifactStateEnvelope,
        onAction: @escaping (MobileActionRequest) -> Void
    ) {
        self.artifactId = artifactId
        self.envelope = envelope
        self.onAction = onAction
    }

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                ForEach(Array(widgetSpecs.enumerated()), id: \.offset) { _, spec in
                    widgetView(for: spec)
                }
            }
            .padding(12)
        }
        .onAppear(perform: hydrateLocalControls)
    }

    private var widgetSpecs: [[String: JSONValue]] {
        if case .array(let items) = envelope.data["widgets"] {
            return items.compactMap { item in
                if case .object(let object) = item {
                    return object
                }
                return nil
            }
        }
        if case .string(let kind) = envelope.data["component"],
           DeclarativeWidgetKind(rawValue: kind) != nil
        {
            return [envelope.data]
        }
        return []
    }

    @ViewBuilder
    private func widgetView(for spec: [String: JSONValue]) -> some View {
        let kindName = stringValue(spec["type"] ?? spec["component"])
        switch DeclarativeWidgetKind(rawValue: kindName) {
        case .metricCard:
            MetricCard(
                title: stringValue(spec["title"]),
                value: stringValue(spec["value"]),
                subtitle: stringValue(spec["subtitle"])
            )
        case .comparisonTable:
            ComparisonTable(
                title: stringValue(spec["title"]),
                rows: comparisonRows(spec["rows"])
            )
        case .boundSliderControl:
            let key = stringValue(spec["key"]).isEmpty ? "slider" : stringValue(spec["key"])
            let minValue = numberValue(spec["min"]) ?? 0
            let maxValue = numberValue(spec["max"]) ?? 1
            BoundSliderControl(
                title: stringValue(spec["title"]),
                range: minValue...max(maxValue, minValue),
                value: sliderBinding(for: key, fallback: numberValue(spec["value"]) ?? minValue),
                onCommit: { newValue in
                    dispatchStatePatch(key: key, value: .number(newValue))
                }
            )
        case .statusToggleRow:
            let key = stringValue(spec["key"]).isEmpty ? "toggle" : stringValue(spec["key"])
            StatusToggleRow(
                title: stringValue(spec["title"]),
                isOn: toggleBinding(for: key, fallback: boolValue(spec["value"]) ?? false),
                onChange: { newValue in
                    dispatchStatePatch(key: key, value: .bool(newValue))
                }
            )
        case .alertBanner:
            AlertBanner(
                title: stringValue(spec["title"]),
                detail: stringValue(spec["detail"] ?? spec["message"]),
                severity: stringValue(spec["severity"])
            )
        case .none:
            EmptyView()
        }
    }

    private func hydrateLocalControls() {
        for spec in widgetSpecs {
            let kindName = stringValue(spec["type"] ?? spec["component"])
            let key = stringValue(spec["key"])
            guard !key.isEmpty else { continue }
            if kindName == DeclarativeWidgetKind.boundSliderControl.rawValue {
                sliderValues[key] = numberValue(spec["value"]) ?? 0
            } else if kindName == DeclarativeWidgetKind.statusToggleRow.rawValue {
                toggleValues[key] = boolValue(spec["value"]) ?? false
            }
        }
    }

    private func dispatchStatePatch(key: String, value: JSONValue) {
        let request = MobileActionRequest.statePatch(
            artifactId: artifactId,
            expectRev: envelope.rev,
            schemaVer: envelope.schemaVer,
            payload: [
                key: value,
                Self.expectRevWireKey: .number(Double(envelope.rev)),
                Self.schemaVerWireKey: .number(Double(envelope.schemaVer)),
            ]
        )
        onAction(request)
    }

    private func sliderBinding(for key: String, fallback: Double) -> Binding<Double> {
        Binding(
            get: { sliderValues[key] ?? fallback },
            set: { sliderValues[key] = $0 }
        )
    }

    private func toggleBinding(for key: String, fallback: Bool) -> Binding<Bool> {
        Binding(
            get: { toggleValues[key] ?? fallback },
            set: { toggleValues[key] = $0 }
        )
    }

    private func comparisonRows(_ value: JSONValue?) -> [(label: String, left: String, right: String)] {
        guard case .array(let items) = value else { return [] }
        return items.compactMap { item in
            guard case .object(let object) = item else { return nil }
            return (
                label: stringValue(object["label"]),
                left: stringValue(object["left"]),
                right: stringValue(object["right"])
            )
        }
    }

    private func stringValue(_ value: JSONValue?) -> String {
        switch value {
        case .string(let text):
            return text
        case .number(let number):
            return String(number)
        case .bool(let flag):
            return flag ? "true" : "false"
        default:
            return ""
        }
    }

    private func numberValue(_ value: JSONValue?) -> Double? {
        switch value {
        case .number(let number):
            return number
        case .string(let text):
            return Double(text)
        default:
            return nil
        }
    }

    private func boolValue(_ value: JSONValue?) -> Bool? {
        switch value {
        case .bool(let flag):
            return flag
        case .number(let number):
            return number != 0
        case .string(let text):
            return ["true", "1", "yes", "on"].contains(text.lowercased())
        default:
            return nil
        }
    }
}
