import SwiftUI

enum ConsentAndReportKind: Equatable {
    case cloudConsent
    case reportHide(DeckCard)
}

struct ConsentAndReportSheet: View {
    @EnvironmentObject private var store: DeckSessionStore
    @Environment(\.isLuminanceReduced) private var isLuminanceReduced
    let kind: ConsentAndReportKind
    @State private var reportReason = ""

    var body: some View {
        switch kind {
        case .cloudConsent:
            cloudConsentModal
        case .reportHide(let card):
            reportHideSheet(for: card)
        }
    }

    private var cloudConsentModal: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Third-party cloud LLM data sharing")
                .font(.title2.weight(.bold))
            Text("Guideline 5.1.2(i)")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            Text("Atools sends prompts, transcripts, and artifact context to a third-party cloud LLM. Network and prompt access stay blocked until you consent to that sharing.")
                .font(.body)

            Spacer()

            Button("Agree and continue") {
                store.grantCloudLLMConsent()
            }
            .buttonStyle(.borderedProminent)

            Button("Don't share") {
                store.declineCloudLLMConsent()
            }
            .buttonStyle(.bordered)
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(white: isLuminanceReduced ? 0.06 : 0.10).ignoresSafeArea())
        .interactiveDismissDisabled(true)
        .accessibilityAddTraits(.isModal)
        .accessibilityLabel("Guideline 5.1.2(i) consent")
    }

    private func reportHideSheet(for card: DeckCard) -> some View {
        NavigationStack {
            Form {
                Section("Guideline 1.2") {
                    Text("Report or hide this artifact if it is objectionable.")
                    Text(card.snapshotTitle)
                        .font(.headline)
                    TextField("Reason", text: $reportReason)
                }

                Section {
                    Button("Report Artifact") {
                        let reason = reportReason.trimmingCharacters(in: .whitespacesAndNewlines)
                        store.reportArtifact(card.id, reason: reason.isEmpty ? "unspecified" : reason)
                    }
                    Button("Hide Artifact", role: .destructive) {
                        store.hideArtifact(card.id)
                    }
                }
            }
            .navigationTitle("Report / Hide")
        }
        .accessibilityLabel("Guideline 1.2 Report Hide Artifact")
    }
}
