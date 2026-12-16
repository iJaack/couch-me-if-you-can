import SwiftUI

/// Playback state is owned by the host. A book layout can place the transport and
/// timeline on separate leaves, without extending a slider across the hinge.
public struct GlassPlaybackControls: View {
    @Binding private var progress: Double
    @Binding private var isPlaying: Bool
    private let duration: TimeInterval
    private let onScrubbing: (Bool) -> Void

    public init(progress: Binding<Double>, isPlaying: Binding<Bool>, duration: TimeInterval,
                onScrubbing: @escaping (Bool) -> Void = { _ in }) {
        _progress = progress
        _isPlaying = isPlaying
        self.duration = max(1, duration)
        self.onScrubbing = onScrubbing
    }

    public var transport: some View {
        GlassEffectContainer(spacing: 10) {
            HStack(spacing: 18) {
                GlassIconButton("Go back 10 seconds", symbol: "gobackward.10", size: 54) {
                    seek(to: progress - 10 / duration)
                }
                GlassIconButton(isPlaying ? "Pause" : "Play",
                                symbol: isPlaying ? "pause.fill" : "play.fill", size: 74) {
                    if progress >= 1 { progress = 0 }
                    isPlaying.toggle()
                }
                GlassIconButton("Skip forward 10 seconds", symbol: "goforward.10", size: 54) {
                    seek(to: progress + 10 / duration)
                }
            }
        }
    }

    public var timeline: some View {
        VStack(spacing: 0) {
            Slider(value: $progress, in: 0...1, onEditingChanged: onScrubbing) {
                Text("Playback position")
            }
            .accessibilityValue(clock(duration * progress))
            .tint(.white)
            HStack {
                Text(clock(duration * progress))
                Spacer()
                Text("−" + clock(duration * (1 - progress)))
            }
            .font(.caption.weight(.semibold).monospacedDigit())
            .foregroundStyle(.white)
            .accessibilityHidden(true)
        }
        .padding(.horizontal, 22)
        .padding(.top, 5)
        .padding(.bottom, 12)
        .glassEffect(.regular, in: .rect(cornerRadius: 28))
    }

    public var body: some View {
        VStack(spacing: 26) {
            transport
            timeline
        }
    }

    private func seek(to fraction: Double) {
        progress = min(1, max(0, fraction))
        if progress >= 1 { isPlaying = false }
    }

    private func clock(_ interval: TimeInterval) -> String {
        let n = Int(max(0, interval.rounded()))
        if n >= 3600 { return String(format: "%d:%02d:%02d", n / 3600, n / 60 % 60, n % 60) }
        return String(format: "%d:%02d", n / 60, n % 60)
    }
}
