import AVFoundation
import SwiftUI
import TVHubGlass

struct Player: View {
  @Environment(Screening.self) private var model
  @Environment(\.accessibilityReduceMotion) private var reduceMotion
  @Environment(\.scenePhase) private var phase
  @State private var stream = Playback()
  @State private var attempt = UUID()
  @State private var visible = true
  @State private var connection = false
  let title: Title

  private var controls: GlassPlaybackControls {
    GlassPlaybackControls(
      progress: Binding(get: { stream.fraction }, set: { stream.seek($0) }),
      isPlaying: Binding(get: { stream.playing }, set: { stream.setPlaying($0) }),
      duration: stream.duration, onScrubbing: { stream.scrub($0) })
  }

  var body: some View {
    GeometryReader { geo in
      let panels = Panels(geo)
      ZStack {
        Color.black.ignoresSafeArea()
        VideoSurface(player: stream.player)
          // In tabletop posture keep the whole picture above the physical fold.
          // Resize the same AVPlayerLayer so rotating preserves the lease and time.
          .ignoresSafeArea(edges: panels.horizontal == nil ? .all : [])
          .frame(height: panels.horizontal.map { max(1, $0.minY) })
          .overlay {
            if visible {
              LinearGradient(
                colors: [.black.opacity(0.58), .clear, .black.opacity(0.62)],
                startPoint: .top, endPoint: .bottom
              ).ignoresSafeArea()
            }
          }
          .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
          .contentShape(.rect)
          .onTapGesture {
            guard stream.error == nil else { return }
            withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.22)) { visible.toggle() }
          }
          .accessibilityHidden(true)
        if visible {
          if let split = panels.vertical {
            HStack(spacing: split.width) {
              VStack(alignment: .leading) {
                header
                Spacer()
                playOrReconnect.frame(maxWidth: .infinity)
                Spacer()
              }
              .padding(22).frame(width: split.minX)
              VStack(alignment: .trailing) {
                connectionButton
                Spacer()
                controls.timeline.disabled(stream.loading || stream.error != nil)
              }
              .padding(22)
            }
          } else {
            VStack(spacing: 0) {
              HStack {
                header
                Spacer()
                connectionButton
              }
              if let fold = panels.horizontal {
                Spacer().frame(height: max(0, fold.maxY - 38))
              }
              Spacer(minLength: 8)
              playOrReconnect
                .offset(x: (geo.safeAreaInsets.trailing - geo.safeAreaInsets.leading) / 2)
              Spacer().frame(height: min(60, panels.height * 0.075))
              controls.timeline
                .disabled(stream.loading || stream.error != nil)
                .frame(maxWidth: 640)
                .offset(x: (geo.safeAreaInsets.trailing - geo.safeAreaInsets.leading) / 2)
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 17)
          }
        } else {
          Button("Show controls") { visible = true }
            .buttonStyle(.plain).opacity(0.01)
        }
      }
    }
    .sheet(isPresented: $connection) {
      RouteSheet()
    }
    .task(id: attempt) { await stream.run(title, model: model) }
    .onChange(of: stream.error) { if stream.error != nil { visible = true } }
    .onChange(of: stream.playing) {
      if !stream.playing {
        visible = true
        stream.save(title, model: model)
      }
    }
    .onChange(of: phase) {
      if phase != .active {
        stream.setPlaying(false)
        stream.save(title, model: model)
      }
    }
    .onChange(of: connection) {
      if connection { stream.setPlaying(false) }
    }
    .onDisappear {
      stream.setPlaying(false)
      stream.save(title, model: model)
    }
  }

  private var header: some View {
    HStack(spacing: 13) {
      GlassIconButton("Close player", symbol: "xmark", size: 44) { model.playing = nil }
      VStack(alignment: .leading, spacing: 1) {
        Text(title.name).font(.headline).lineLimit(2)
        Text(model.playbackFile == nil ? title.episode ?? title.year : "On this iPhone").font(
          .caption.weight(.medium)
        ).foregroundStyle(.secondary)
      }
    }
  }

  @ViewBuilder private var connectionButton: some View {
    if model.playbackFile == nil {
      GlassIconButton(
        "Player connection", symbol: model.route == .disconnected ? "wifi.slash" : "network",
        size: 44
      ) { connection = true }
    }
  }

  @ViewBuilder private var playOrReconnect: some View {
    if let message = stream.error {
      VStack(spacing: 12) {
        Text(stream.failure?.title ?? "Playback paused").font(.headline)
        Text(message).font(.footnote).multilineTextAlignment(.center)
        if let issue = stream.failure, [.damaged, .expired, .unavailable].contains(issue) {
          GlassPlayButton(
            issue == .damaged ? "Repair" : issue == .expired ? "Pair again" : "View Downloads",
            symbol: issue == .expired ? "link" : "arrow.down.circle"
          ) {
            model.playing = nil
            model.showDetail = false
            if issue == .expired {
              model.repairing = true
            } else {
              model.downloads.panel = issue == .damaged ? .manage(title) : .library
            }
          }
        } else {
          GlassPlayButton("Retry", symbol: "arrow.clockwise") {
            stream.playing = true
            attempt = UUID()
          }
          Button("View Downloads") {
            model.playing = nil
            model.showDetail = false
            model.downloads.panel = .library
          }.buttonStyle(.glass).controlSize(.large).buttonBorderShape(.capsule)
        }
      }
    } else if stream.loading {
      ProgressView("Opening video…")
    } else {
      controls.transport.overlay(alignment: .top) {
        if stream.stalled { ProgressView().offset(y: -24) }
      }
    }
  }
}
