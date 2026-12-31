import SwiftUI

enum BirdsEyeFilter: String, CaseIterable, Identifiable {
    case active
    case starred
    case ephemeral

    var id: String { rawValue }
}

struct BirdsEyeGridView: View {
    @EnvironmentObject private var store: DeckSessionStore
    @Environment(\.isLuminanceReduced) private var isLuminanceReduced
    @State private var filter: BirdsEyeFilter = .active

    private let columns = [
        GridItem(.flexible(), spacing: 12),
        GridItem(.flexible(), spacing: 12)
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("Bird's-eye grid")
                    .font(.headline)
                    .foregroundStyle(.white)
                Spacer()
                Button("Close") { store.showBirdsEyeGrid = false }
                    .font(.subheadline.weight(.semibold))
            }

            filterBar

            ScrollView {
                LazyVGrid(columns: columns, spacing: 12) {
                    ForEach(filteredCards) { card in
                        BirdsEyeThumbnail(card: card)
                            .onTapGesture { store.selectArtifact(card.id) }
                    }
                }
                .padding(.bottom, 24)
            }
        }
        .padding(16)
        .background(Color.black.opacity(isLuminanceReduced ? 0.94 : 0.88).ignoresSafeArea())
    }

    private var filterBar: some View {
        HStack(spacing: 8) {
            ForEach(BirdsEyeFilter.allCases) { item in
                Button(item.rawValue) {
                    filter = item
                }
                .font(.caption.weight(.semibold))
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(
                    Capsule().fill(filter == item ? Color.white.opacity(0.22) : Color.white.opacity(0.08))
                )
                .foregroundStyle(.white)
                .accessibilityLabel("filter \(item.rawValue)")
            }
        }
    }

    private var filteredCards: [DeckCard] {
        store.visibleArtifacts.filter { card in
            switch filter {
            case .active:
                return card.lifecycle == .active
            case .starred:
                return card.starred
            case .ephemeral:
                return card.lifecycle == .ephemeral
            }
        }
    }
}

private struct BirdsEyeThumbnail: View {
    @EnvironmentObject private var store: DeckSessionStore
    let card: DeckCard
    @State private var dragOffset: CGFloat = 0

    var body: some View {
        ZStack(alignment: .trailing) {
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Color.red.opacity(0.75))
                .overlay(alignment: .trailing) {
                    Text("Archive")
                        .font(.caption.weight(.bold))
                        .foregroundStyle(.white)
                        .padding(.trailing, 12)
                }

            thumbnailBody
                .offset(x: dragOffset)
                .gesture(archiveSwipe)
        }
        .frame(minHeight: 132)
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private var thumbnailBody: some View {
        VStack(alignment: .leading, spacing: 8) {
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(
                    LinearGradient(
                        colors: [Color.indigo.opacity(0.7), Color.cyan.opacity(0.45)],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                )
                .frame(height: 72)
                .overlay(alignment: .topTrailing) {
                    if card.starred {
                        Text("★")
                            .padding(6)
                            .accessibilityLabel("starred")
                    }
                }

            Text(card.snapshotTitle)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.white)
                .lineLimit(1)
            Text(card.lifecycle.rawValue)
                .font(.caption2)
                .foregroundStyle(.white.opacity(0.7))
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(white: 0.14))
    }

    private var archiveSwipe: some Gesture {
        DragGesture(minimumDistance: 16)
            .onChanged { value in
                dragOffset = min(0, value.translation.width)
            }
            .onEnded { value in
                if value.translation.width < -72 {
                    store.archiveArtifact(card.id)
                }
                dragOffset = 0
            }
    }
}
