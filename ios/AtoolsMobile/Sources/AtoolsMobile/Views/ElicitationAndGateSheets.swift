import SwiftUI

struct TctlAskFormSheet: View {
    @EnvironmentObject private var store: DeckSessionStore
    @Environment(\.dismiss) private var dismiss
    @State var prompt: AskPrompt

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Text(prompt.detail)
                        .font(.subheadline)
                } header: {
                    Text("tctl ask")
                }

                Section("Answers") {
                    ForEach($prompt.fields) { $field in
                        VStack(alignment: .leading, spacing: 6) {
                            Text(field.label)
                                .font(.caption.weight(.semibold))
                            TextField(field.placeholder, text: $field.value)
                        }
                    }
                }
            }
            .navigationTitle(prompt.title)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") {
                        store.pendingAsk = nil
                        dismiss()
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Submit") {
                        store.submitAsk(prompt)
                        dismiss()
                    }
                    .disabled(!store.promptAccessEnabled)
                }
            }
        }
        .interactiveDismissDisabled(!store.promptAccessEnabled)
    }
}

struct HumanGateApprovalSheet: View {
    @EnvironmentObject private var store: DeckSessionStore
    @Environment(\.dismiss) private var dismiss
    let prompt: GatePrompt

    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 16) {
                Text(prompt.title)
                    .font(.title2.weight(.semibold))
                Text(prompt.detail)
                    .font(.body)
                    .foregroundStyle(.secondary)

                Spacer()

                Button("Approve Once") {
                    store.approveGateOnce(prompt)
                    dismiss()
                }
                .buttonStyle(.borderedProminent)
                .disabled(!store.promptAccessEnabled)

                Button("Reject & Steer") {
                    store.rejectAndSteer(prompt)
                    dismiss()
                }
                .buttonStyle(.bordered)
            }
            .padding(24)
            .navigationTitle("Human Gate")
            .navigationBarTitleDisplayMode(.inline)
        }
        .interactiveDismissDisabled(true)
    }
}
