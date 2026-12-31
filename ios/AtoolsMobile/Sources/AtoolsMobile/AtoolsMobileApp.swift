import Combine
import Foundation
import SwiftUI

enum DeckLifecycle: String, CaseIterable, Identifiable {
    case ephemeral
    case active
    case archived

    var id: String { rawValue }
}

struct DeckCard: Identifiable, Equatable {
    let id: String
    var role: String
    var lifecycle: DeckLifecycle
    var expiresAt: Date?
    var starred: Bool
    var snapshotTitle: String
    var distHash: String
}

struct AskField: Identifiable, Equatable {
    let id: String
    var label: String
    var placeholder: String
    var value: String
}

struct AskPrompt: Identifiable, Equatable {
    let id: String
    var title: String
    var detail: String
    var fields: [AskField]
}

struct GatePrompt: Identifiable, Equatable {
    let id: String
    var title: String
    var detail: String
}

final class DeckSessionStore: ObservableObject {
    static let consentDefaultsKey = "atools.mobile.cloudLLMConsent.v1"

    @Published var cloudLLMConsentGranted: Bool
    @Published var networkAccessEnabled: Bool
    @Published var promptAccessEnabled: Bool
    @Published var artifacts: [DeckCard]
    @Published var selectedArtifactId: String?
    @Published var runSeq: Int
    @Published var transcriptLines: [String]
    @Published var pendingAsk: AskPrompt?
    @Published var pendingGate: GatePrompt?
    @Published var reportTarget: DeckCard?
    @Published var hiddenArtifactIds: Set<String>
    @Published var showBirdsEyeGrid: Bool
    @Published var showTranscript: Bool
    @Published var readyPromptDraft: String

    init(
        artifacts: [DeckCard] = DeckSessionStore.seedArtifacts(),
        consentGranted: Bool? = nil
    ) {
        let granted = consentGranted ?? UserDefaults.standard.bool(forKey: Self.consentDefaultsKey)
        cloudLLMConsentGranted = granted
        networkAccessEnabled = granted
        promptAccessEnabled = granted
        self.artifacts = artifacts
        selectedArtifactId = artifacts.first(where: { $0.lifecycle != .archived })?.id
        runSeq = 1
        transcriptLines = ["Mission Control ready."]
        pendingAsk = nil
        pendingGate = nil
        reportTarget = nil
        hiddenArtifactIds = []
        showBirdsEyeGrid = false
        showTranscript = false
        readyPromptDraft = ""
    }

    var visibleArtifacts: [DeckCard] {
        artifacts.filter { card in
            card.lifecycle != .archived && !hiddenArtifactIds.contains(card.id)
        }
    }

    var selectedArtifact: DeckCard? {
        guard let selectedArtifactId else { return visibleArtifacts.first }
        return visibleArtifacts.first(where: { $0.id == selectedArtifactId }) ?? visibleArtifacts.first
    }

    func grantCloudLLMConsent() {
        cloudLLMConsentGranted = true
        networkAccessEnabled = true
        promptAccessEnabled = true
        UserDefaults.standard.set(true, forKey: Self.consentDefaultsKey)
        transcriptLines.append("Cloud LLM data-sharing consent granted.")
    }

    func declineCloudLLMConsent() {
        cloudLLMConsentGranted = false
        networkAccessEnabled = false
        promptAccessEnabled = false
        UserDefaults.standard.set(false, forKey: Self.consentDefaultsKey)
    }

    func selectArtifact(_ id: String) {
        guard visibleArtifacts.contains(where: { $0.id == id }) else { return }
        selectedArtifactId = id
        showBirdsEyeGrid = false
    }

    func flipDeck(by offset: Int) {
        let cards = visibleArtifacts
        guard !cards.isEmpty else { return }
        let current = selectedArtifact?.id ?? cards[0].id
        let index = cards.firstIndex(where: { $0.id == current }) ?? 0
        let next = (index + offset + cards.count) % cards.count
        selectedArtifactId = cards[next].id
    }

    func toggleStarred(for id: String) {
        guard let index = artifacts.firstIndex(where: { $0.id == id }) else { return }
        artifacts[index].starred.toggle()
    }

    func archiveArtifact(_ id: String) {
        guard let index = artifacts.firstIndex(where: { $0.id == id }) else { return }
        artifacts[index].lifecycle = .archived
        if selectedArtifactId == id {
            selectedArtifactId = visibleArtifacts.first?.id
        }
    }

    func hideArtifact(_ id: String) {
        hiddenArtifactIds.insert(id)
        if selectedArtifactId == id {
            selectedArtifactId = visibleArtifacts.first?.id
        }
        reportTarget = nil
    }

    func reportArtifact(_ id: String, reason: String) {
        transcriptLines.append("Reported artifact \(id): \(reason)")
        reportTarget = nil
    }

    func submitReadyPrompt() {
        guard promptAccessEnabled else { return }
        let trimmed = readyPromptDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        transcriptLines.append("You: \(trimmed)")
        readyPromptDraft = ""
        bumpRunSeq()
    }

    func submitAsk(_ prompt: AskPrompt) {
        guard promptAccessEnabled else { return }
        let summary = prompt.fields.map { "\($0.label)=\($0.value)" }.joined(separator: ", ")
        transcriptLines.append("tctl ask \(prompt.id): \(summary)")
        pendingAsk = nil
        bumpRunSeq()
    }

    func approveGateOnce(_ prompt: GatePrompt) {
        guard promptAccessEnabled else { return }
        transcriptLines.append("Human Gate \(prompt.id): Approve Once")
        pendingGate = nil
        bumpRunSeq()
    }

    func rejectAndSteer(_ prompt: GatePrompt) {
        transcriptLines.append("Human Gate \(prompt.id): Reject & Steer")
        pendingGate = nil
        showTranscript = true
    }

    func bumpRunSeq() {
        runSeq += 1
    }

    func presentSampleAsk() {
        guard promptAccessEnabled else { return }
        pendingAsk = AskPrompt(
            id: "ask-1",
            title: "tctl ask",
            detail: "The run needs a short operator answer before continuing.",
            fields: [
                AskField(id: "goal", label: "Goal", placeholder: "What should the run do next?", value: ""),
                AskField(id: "constraint", label: "Constraint", placeholder: "Any limit to respect?", value: "")
            ]
        )
    }

    func presentSampleGate() {
        guard promptAccessEnabled else { return }
        pendingGate = GatePrompt(
            id: "gate-1",
            title: "Human Gate",
            detail: "Approve this side-effecting step once, or reject and steer the run."
        )
    }

    static func seedArtifacts() -> [DeckCard] {
        let now = Date()
        return [
            DeckCard(
                id: "art-active-1",
                role: "planner",
                lifecycle: .active,
                expiresAt: nil,
                starred: true,
                snapshotTitle: "Plan board",
                distHash: "a1b2c3d4"
            ),
            DeckCard(
                id: "art-eph-1",
                role: "scratch",
                lifecycle: .ephemeral,
                expiresAt: now.addingTimeInterval(15 * 60),
                starred: false,
                snapshotTitle: "Scratch pad",
                distHash: "e5f6a7b8"
            ),
            DeckCard(
                id: "art-active-2",
                role: "reviewer",
                lifecycle: .active,
                expiresAt: nil,
                starred: false,
                snapshotTitle: "Review notes",
                distHash: "c9d0e1f2"
            ),
            DeckCard(
                id: "art-eph-2",
                role: "timer",
                lifecycle: .ephemeral,
                expiresAt: now.addingTimeInterval(45 * 60),
                starred: true,
                snapshotTitle: "TTL card",
                distHash: "33445566"
            )
        ]
    }
}

struct AtoolsRootView: View {
    @EnvironmentObject private var store: DeckSessionStore
    @Environment(\.isLuminanceReduced) private var isLuminanceReduced

    var body: some View {
        Group {
            if store.cloudLLMConsentGranted && store.networkAccessEnabled && store.promptAccessEnabled {
                ParadigmADeckView()
            } else {
                ConsentAndReportSheet(kind: .cloudConsent)
            }
        }
        .preferredColorScheme(isLuminanceReduced ? .dark : nil)
    }
}

@main
struct AtoolsMobileApp: App {
    @StateObject private var store = DeckSessionStore()

    var body: some Scene {
        WindowGroup {
            AtoolsRootView()
                .environmentObject(store)
        }
    }
}
