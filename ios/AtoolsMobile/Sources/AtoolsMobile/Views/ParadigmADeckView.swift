import SwiftUI

struct ParadigmADeckView: View {
    static let artifactStageFraction: CGFloat = 0.75
    static let sheetChromeFraction: CGFloat = 0.25
    static let screenEdgeExclusion: CGFloat = 24

    @EnvironmentObject private var store: DeckSessionStore
    @Environment(\.isLuminanceReduced) private var isLuminanceReduced
    @State private var pinchScale: CGFloat = 1.0

    var body: some View {
        GeometryReader { geo in
            let homeIndicator = max(geo.safeAreaInsets.bottom, Self.screenEdgeExclusion)
            ZStack {
                Color.black.opacity(isLuminanceReduced ? 0.92 : 1.0)
                    .ignoresSafeArea()

                VStack(spacing: 0) {
                    artifactStage
                        .frame(height: geo.size.height * Self.artifactStageFraction)
                    sheetChrome
                        .frame(height: geo.size.height * Self.sheetChromeFraction)
                }
                .padding(.leading, Self.screenEdgeExclusion)
                .padding(.trailing, Self.screenEdgeExclusion)
                .padding(.bottom, homeIndicator)
                .scaleEffect(pinchScale)
                .gesture(pinchToGrid)

                if store.showBirdsEyeGrid {
                    BirdsEyeGridView()
                        .transition(.opacity)
                }
            }
        }
        .sheet(item: $store.pendingAsk) { prompt in
            TctlAskFormSheet(prompt: prompt)
        }
        .sheet(item: $store.pendingGate) { prompt in
            HumanGateApprovalSheet(prompt: prompt)
        }
        .sheet(item: $store.reportTarget) { card in
            ConsentAndReportSheet(kind: .reportHide(card))
        }
        .sheet(isPresented: $store.showTranscript) {
            transcriptSheet
        }
    }

    private var artifactStage: some View {
        ZStack(alignment: .top) {
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(Color(white: isLuminanceReduced ? 0.08 : 0.12))

            if let card = store.selectedArtifact {
                VStack(alignment: .leading, spacing: 12) {
                    HStack(alignment: .center, spacing: 8) {
                        Text(card.snapshotTitle)
                            .font(.headline)
                            .foregroundStyle(.white)
                        Spacer(minLength: 8)
                        starredBadge(for: card)
                    }

                    Text(card.role)
                        .font(.subheadline)
                        .foregroundStyle(.white.opacity(0.7))

                    ArtifactStageCanvas(card: card)

                    if card.lifecycle == .ephemeral {
                        ephemeralTTLIndicator(for: card)
                    }

                    Spacer(minLength: 0)
                }
                .padding(16)
            } else {
                Text("No active artifacts")
                    .foregroundStyle(.white.opacity(0.6))
            }
        }
        .padding(.top, 8)
    }

    private var sheetChrome: some View {
        VStack(spacing: 8) {
            HStack {
                Button("Ask") { store.presentSampleAsk() }
                    .disabled(!store.promptAccessEnabled)
                Button("Gate") { store.presentSampleGate() }
                    .disabled(!store.promptAccessEnabled)
                Spacer()
                if let card = store.selectedArtifact {
                    Button("Report / Hide") { store.reportTarget = card }
                }
            }
            .font(.footnote.weight(.semibold))
            .padding(.horizontal, 4)

            ModularBottomBar()
        }
        .padding(.top, 8)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color(white: isLuminanceReduced ? 0.10 : 0.16))
        )
    }

    private func starredBadge(for card: DeckCard) -> some View {
        Button {
            store.toggleStarred(for: card.id)
        } label: {
            HStack(spacing: 4) {
                Text(card.starred ? "★" : "☆")
                    .font(.title3)
                Text("starred")
                    .font(.caption.weight(.semibold))
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .background(
                Capsule().fill(card.starred ? Color.yellow.opacity(0.28) : Color.white.opacity(0.08))
            )
            .foregroundStyle(card.starred ? Color.yellow : Color.white.opacity(0.8))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("starred")
        .accessibilityValue(card.starred ? "on" : "off")
        .accessibilityHint("One tap toggles the starred badge")
    }

    private func ephemeralTTLIndicator(for card: DeckCard) -> some View {
        TimelineView(.periodic(from: .now, by: 1)) { context in
            let remaining = ttlRemaining(for: card, now: context.date)
            HStack(spacing: 6) {
                Image(systemName: "timer")
                Text("ephemeral TTL \(remaining)")
                    .font(.caption.monospacedDigit())
            }
            .foregroundStyle(.orange)
            .accessibilityLabel("ephemeral TTL indicator")
        }
    }

    private var pinchToGrid: some Gesture {
        MagnificationGesture()
            .onChanged { value in
                pinchScale = min(max(value, 0.72), 1.08)
            }
            .onEnded { value in
                if value < 0.88 {
                    store.showBirdsEyeGrid = true
                }
                pinchScale = 1.0
            }
    }

    private var transcriptSheet: some View {
        NavigationStack {
            List(store.transcriptLines, id: \.self) { line in
                Text(line)
            }
            .navigationTitle("MC transcript")
        }
        .presentationDetents([.medium, .large])
    }

    private func ttlRemaining(for card: DeckCard, now: Date) -> String {
        guard let expiresAt = card.expiresAt else { return "—" }
        let seconds = max(0, Int(expiresAt.timeIntervalSince(now)))
        let minutes = seconds / 60
        let remain = seconds % 60
        return String(format: "%02d:%02d", minutes, remain)
    }
}

private struct ArtifactStageCanvas: View {
    let card: DeckCard

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Artifact stage")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.white.opacity(0.55))
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(
                    LinearGradient(
                        colors: [Color.blue.opacity(0.45), Color.purple.opacity(0.35)],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    )
                )
                .overlay(alignment: .bottomLeading) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(card.id)
                            .font(.caption.monospaced())
                        Text(card.distHash)
                            .font(.caption2.monospaced())
                            .opacity(0.8)
                    }
                    .foregroundStyle(.white)
                    .padding(12)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}
