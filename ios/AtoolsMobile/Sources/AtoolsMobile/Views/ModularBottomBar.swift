import SwiftUI

struct ModularBottomBar: View {
    @EnvironmentObject private var store: DeckSessionStore
    @Environment(\.isLuminanceReduced) private var isLuminanceReduced
    @State private var pullOffset: CGFloat = 0
    @State private var voiceArmed = false

    var body: some View {
        VStack(spacing: 8) {
            Capsule()
                .fill(Color.white.opacity(0.35))
                .frame(width: 42, height: 5)
                .padding(.top, 4)
                .accessibilityLabel("pull-up MC transcript")

            HStack(spacing: 8) {
                deckFlipper
                readyPromptPill
                pushToTalkSlot
                runSeqPulse
                quickActionWildcard
            }
            .padding(.horizontal, 8)
            .padding(.bottom, 8)
        }
        .background(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(Color(white: isLuminanceReduced ? 0.12 : 0.18))
                .shadow(color: Color.black.opacity(0.35), radius: 10, y: -2)
        )
        .offset(y: pullOffset)
        .gesture(barGesture)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("modular bottom bar")
    }

    private var deckFlipper: some View {
        HStack(spacing: 4) {
            Image(systemName: "rectangle.stack")
            Text("Deck")
                .font(.caption2.weight(.semibold))
        }
        .foregroundStyle(.white)
        .padding(.horizontal, 8)
        .padding(.vertical, 8)
        .background(Capsule().fill(Color.white.opacity(0.08)))
        .accessibilityLabel("horizontal-swipe deck flipper")
    }

    private var readyPromptPill: some View {
        HStack(spacing: 6) {
            TextField("ready-prompt", text: $store.readyPromptDraft)
                .textFieldStyle(.plain)
                .foregroundStyle(.white)
                .disabled(!store.promptAccessEnabled)
            Button("Send") { store.submitReadyPrompt() }
                .font(.caption.weight(.bold))
                .disabled(!store.promptAccessEnabled)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(Capsule().fill(Color.white.opacity(0.10)))
        .accessibilityLabel("ready-prompt pill")
    }

    private var pushToTalkSlot: some View {
        Button {
            voiceArmed.toggle()
            if voiceArmed {
                store.transcriptLines.append("Voice steer armed.")
            }
        } label: {
            Image(systemName: voiceArmed ? "mic.fill" : "mic")
                .foregroundStyle(voiceArmed ? Color.red : Color.white)
                .padding(8)
                .background(Circle().fill(Color.white.opacity(0.10)))
        }
        .disabled(!store.promptAccessEnabled)
        .accessibilityLabel("push-to-talk voice steer slot")
    }

    private var runSeqPulse: some View {
        TimelineView(.animation(minimumInterval: 0.8, paused: isLuminanceReduced)) { context in
            let pulse = 0.55 + 0.45 * abs(sin(context.date.timeIntervalSinceReferenceDate * 2.2))
            Text("seq \(store.runSeq)")
                .font(.caption.monospacedDigit().weight(.semibold))
                .foregroundStyle(.white.opacity(pulse))
                .padding(.horizontal, 8)
                .padding(.vertical, 8)
                .background(Capsule().fill(Color.green.opacity(0.22)))
                .accessibilityLabel("live Run seq pulse")
        }
    }

    private var quickActionWildcard: some View {
        Button {
            store.showBirdsEyeGrid = true
        } label: {
            Image(systemName: "sparkles")
                .foregroundStyle(.white)
                .padding(8)
                .background(Circle().fill(Color.white.opacity(0.10)))
        }
        .accessibilityLabel("quick-action wildcard")
    }

    private var barGesture: some Gesture {
        DragGesture(minimumDistance: 12)
            .onChanged { value in
                if abs(value.translation.height) > abs(value.translation.width) {
                    pullOffset = min(0, value.translation.height / 4)
                }
            }
            .onEnded { value in
                let horizontal = value.translation.width
                let vertical = value.translation.height
                if abs(horizontal) > abs(vertical), abs(horizontal) > 48 {
                    store.flipDeck(by: horizontal < 0 ? 1 : -1)
                } else if vertical < -56 {
                    store.showTranscript = true
                }
                pullOffset = 0
            }
    }
}
