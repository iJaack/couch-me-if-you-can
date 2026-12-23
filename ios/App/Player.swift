import AVKit
import SwiftUI
import TVHubGlass

struct Player: View {
  @Environment(Screening.self) private var model
  @Environment(\.accessibilityReduceMotion) private var reduceMotion
  @Environment(\.scenePhase) private var phase
  @State private var stream = Playback()
  @State private var attempt = UUID()
  @State private var visible = true
  @State private var picture = PictureSession()
  @State private var showOptions = false
  @State private var dismissedIntro = false
  @State private var captionHeight: CGFloat = 0
  @State private var autoNextSeconds: Int?
  @State private var autoNextCancelled = false
  @State private var feedback = 0.0
  @State private var feedbackID = 0
  @Environment(\.dynamicTypeSize) private var type
  let title: Title

  private var controls: GlassPlaybackControls {
    GlassPlaybackControls(
      progress: Binding(get: { stream.fraction }, set: { stream.seek($0) }),
      isPlaying: Binding(get: { stream.playing }, set: { stream.setPlaying($0) }),
      duration: stream.duration, onScrubbing: { stream.scrub($0) })
  }

  private var next: Title? { model.nextEpisode(after: title) }
  private var autoNext: Title? { model.autoNextEpisode(after: title) }

  private var currentIntro: IntroRange? {
    model.shelves.all.first { $0.id == title.id }?.intro ?? title.intro
  }

  private var activeIntro: IntroRange? {
    guard !dismissedIntro, !stream.loading, !stream.ended, stream.error == nil,
      autoNextSeconds == nil, !showOptions, !picture.presenting,
      let intro = currentIntro, intro.contains(stream.seconds, duration: stream.duration)
    else { return nil }
    return intro
  }

  private func advance(_ other: Title) {
    autoNextSeconds = nil
    stream.setPlaying(false)
    stream.save(title, model: model)
    showOptions = false
    model.start(other)
  }

  private func toggle() {
    guard stream.error == nil else { return }
    feedback = 0
    withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.2)) { visible.toggle() }
  }

  private func jump(_ fraction: CGFloat) {
    let amount = stream.jump(at: fraction)
    guard amount != 0 else { return }
    feedback = amount
    feedbackID += 1
  }

  private var caption: String? { stream.tracks.caption(at: stream.seconds) }

  private func captionInset(folded: Bool) -> CGFloat { visible && !folded ? 176 : 34 }

  private func video(_ geo: GeometryProxy, fold: CGRect?) -> some View {
    VideoSurface(player: stream.player, picture: picture)
      .frame(height: fold.map { max(1, $0.minY) })
      .overlay {
        if visible {
          LinearGradient(
            colors: [.black.opacity(0.55), .clear, .black.opacity(0.12), .black.opacity(0.82)],
            startPoint: .top, endPoint: .bottom)
        }
      }
      .overlay(alignment: .bottom) {
        if let text = caption {
          Text(text).font(.headline.weight(.semibold))
            .multilineTextAlignment(.center).foregroundStyle(.white)
            .padding(6).background(.black.opacity(0.75), in: .rect(cornerRadius: 5))
            .padding(.horizontal, 22)
            .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { captionHeight = $0 }
            .padding(.bottom, captionInset(folded: fold != nil))
            .allowsHitTesting(false)
        }
      }
      .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
      .contentShape(.rect)
      .gesture(
        SpatialTapGesture(count: 2).exclusively(before: SpatialTapGesture()).onEnded { hit in
          switch hit {
          case .first(let point):
            if let fold, point.location.y >= fold.minY { return }
            let width =
              geo.size.width
              + (fold == nil ? geo.safeAreaInsets.leading + geo.safeAreaInsets.trailing : 0)
            jump(point.location.x / max(1, width))
          case .second: toggle()
          }
        }
      )
      .ignoresSafeArea(edges: fold == nil ? .all : [])
      .accessibilityElement(children: .ignore)
      .accessibilityLabel(visible ? "Hide controls" : "Show controls")
      .accessibilityAddTraits(.isButton)
      .accessibilityAction { toggle() }
      .accessibilityAction(named: "Back 10 seconds") { jump(0.25) }
      .accessibilityAction(named: "Forward 10 seconds") { jump(0.75) }
  }

  var body: some View {
    GeometryReader { geo in
      let panels = Panels(geo)
      let extend = canExtendPlayer(geo, divided: panels.vertical != nil || panels.horizontal != nil)
      ZStack {
        video(geo, fold: panels.horizontal)
        if visible {
          if let split = panels.vertical {
            HStack(spacing: split.width) {
              VStack(alignment: .leading) {
                exitButton
                Spacer()
                playOrReconnect.frame(maxWidth: .infinity)
                Spacer()
              }.padding(20).frame(width: split.minX)
              VStack(alignment: .trailing) {
                actions
                Spacer()
                scrubber(short: false)
              }.padding(20)
            }
          } else {
            let short =
              (panels.height - (panels.horizontal?.maxY ?? 0)) < 420 || type.isAccessibilitySize
            VStack(spacing: 0) {
              HStack {
                exitButton
                Spacer()
                actions
              }
              if let gap = panels.horizontal { Spacer().frame(height: max(0, gap.maxY - 49)) }
              Spacer(minLength: 4)
              VStack(spacing: 0) {
                playOrReconnect
                if stream.error == nil {
                  Spacer().frame(height: short ? 10 : min(74, panels.height * 0.09))
                  scrubber(short: short)
                }
              }
              .frame(maxWidth: .infinity)
              .padding(.leading, extend ? -geo.safeAreaInsets.leading : 0)
              .padding(.trailing, extend ? -geo.safeAreaInsets.trailing : 0)
            }.padding(.horizontal, 20).padding(.vertical, 18)
          }
        }
        playbackPrompt(panels)
        if feedback != 0 {
          let width = geo.size.width + geo.safeAreaInsets.leading + geo.safeAreaInsets.trailing
          Image(systemName: feedback < 0 ? "gobackward.10" : "goforward.10")
            .font(.system(size: 36, weight: .semibold)).frame(width: 82, height: 82)
            .glassEffect(.regular, in: .circle)
            .position(
              x: width * (feedback < 0 ? 0.22 : 0.78) - geo.safeAreaInsets.leading,
              y: (panels.horizontal?.minY ?? geo.size.height) * 0.48
            )
            .allowsHitTesting(false).accessibilityHidden(true)
            .task(id: feedbackID) {
              do { try await Task.sleep(for: .milliseconds(850)) } catch { return }
              withAnimation(reduceMotion ? nil : .easeOut(duration: 0.16)) { feedback = 0 }
            }
        }
      }
      .frame(width: geo.size.width, height: geo.size.height)
      .sheet(isPresented: $showOptions) {
        #if os(macOS)
        PlaybackSheet(
          space: DisplaySpace(geo), title: title, tracks: stream.tracks,
          player: stream.player, next: next, advance: advance)
        #else
        PlaybackSheet(
          space: DisplaySpace(geo), title: title, tracks: stream.tracks, next: next,
          advance: advance)
        #endif
      }
    }
    .onAppear { picture.model = model }
    .task(id: attempt) { await stream.run(title, model: model) }
    .task(id: title.id) {
      guard title.id.hasPrefix("e-") else { return }
      var delay = 15
      while !Task.isCancelled && (next == nil || currentIntro == nil) {
        do { try await Task.sleep(for: .seconds(delay)) } catch { return }
        guard next == nil || currentIntro == nil else { return }
        await model.refreshFollowingQuietly()
        delay = 60
      }
    }
    .onChange(of: stream.seconds) {
      if let intro = currentIntro, stream.seconds < intro.start || stream.seconds >= intro.end {
        dismissedIntro = false
      }
    }
    .onChange(of: stream.ended) {
      if stream.ended {
        guard title.id.hasPrefix("e-"), !autoNextCancelled, !picture.presenting, !showOptions,
          stream.error == nil, autoNext != nil else { return }
        autoNextSeconds = 5
        AccessibilityNotification.Announcement("Next episode in 5 seconds").post()
      } else {
        autoNextSeconds = nil
        autoNextCancelled = false
      }
    }
    .onChange(of: showOptions) {
      if showOptions { autoNextSeconds = nil }
    }
    .onChange(of: autoNext?.id) {
      if autoNext == nil { autoNextSeconds = nil }
    }
    .task(id: autoNextSeconds != nil) {
      while let remaining = autoNextSeconds {
        do { try await Task.sleep(for: .seconds(1)) } catch { return }
        guard !Task.isCancelled, autoNextSeconds != nil, stream.ended, !autoNextCancelled,
          !picture.presenting, !showOptions, stream.error == nil, let next = autoNext
        else { autoNextSeconds = nil; return }
        if remaining <= 1 {
          advance(next)
          return
        }
        autoNextSeconds = remaining - 1
      }
    }
    .onChange(of: model.restartOnReturn) {
      guard let restart = model.restartOnReturn else { return }
      model.restartOnReturn = nil
      picture.returnToPlayer()
      if restart { stream.seek(0) }
      stream.setPlaying(true)
    }
    .onChange(of: stream.error) {
      if stream.error != nil {
        visible = true
        picture.allowAutomatic(false)
        picture.returnToPlayer()
      }
    }
    .onChange(of: stream.playing) {
      if !stream.playing {
        visible = true
        stream.save(title, model: model)
      }
    }
    .onChange(of: stream.playing && !showOptions && !stream.loading, initial: true) { _, allow in
      picture.allowAutomatic(allow)
    }
    .onChange(of: phase) { _, value in
      picture.scene(value) {
        stream.setPlaying(false)
        stream.save(title, model: model)
      }
    }
    .onChange(of: picture.presenting) {
      if picture.presenting { autoNextSeconds = nil }
      if !picture.presenting && phase == .background { stream.setPlaying(false) }
    }
    #if os(iOS)
    .onReceive(NotificationCenter.default.publisher(for: AVAudioSession.interruptionNotification)) {
      event in
      if event.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt
        == AVAudioSession.InterruptionType.began.rawValue
      {
        stream.setPlaying(false)
      }
    }
    #endif
    .alert(
      "Picture in Picture",
      isPresented: Binding(
        get: { picture.message != nil },
        set: { if !$0 { picture.message = nil } })
    ) {
      Button("OK") {}
    } message: {
      Text(picture.message ?? "")
    }
    .onDisappear {
      picture.detach()
      stream.setPlaying(false)
      stream.save(title, model: model)
    }
  }

  @ViewBuilder private func playbackPrompt(_ panels: Panels) -> some View {
    let paneHeight = panels.horizontal?.minY ?? panels.height
    let paneWidth = panels.width - (panels.vertical?.maxX ?? 0)
    let short = paneHeight < 420 || type.isAccessibilitySize
    let aboveControls: CGFloat = visible && panels.horizontal == nil ? (short ? 92 : 150) : 18
    if let remaining = autoNextSeconds, let next = autoNext {
      VStack(alignment: .leading, spacing: short ? 6 : 12) {
        Text("Next episode in \(remaining)s")
          .font(.subheadline.monospacedDigit())
        Text([next.episode, next.episodeTitle].compactMap { $0 }.filter { !$0.isEmpty }
          .joined(separator: " · "))
          .font(.headline).lineLimit(2)
        ViewThatFits(in: .horizontal) {
          HStack { autoNextActions(next) }
          VStack(alignment: .leading, spacing: 6) { autoNextActions(next) }
        }
      }
      .padding(short ? 12 : 20)
      .glassEffect(.regular, in: .rect(cornerRadius: 24))
      .padding(.horizontal, 18)
      .padding(.bottom, aboveControls)
      .frame(width: paneWidth, height: paneHeight, alignment: .bottomTrailing)
      .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topTrailing)
    } else if let intro = activeIntro {
      let aboveCaption = caption == nil ? 0
        : captionInset(folded: panels.horizontal != nil) + captionHeight + 8
      Button("Skip Intro") {
        dismissedIntro = true
        stream.skip(to: intro.end)
      }
      .buttonStyle(.glass)
      .buttonBorderShape(.capsule)
      .controlSize(.large)
      .padding(.horizontal, 18)
      .padding(.bottom, max(aboveControls, aboveCaption))
      .frame(width: paneWidth, height: paneHeight, alignment: .bottomTrailing)
      .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topTrailing)
    }
  }

  @ViewBuilder private func autoNextActions(_ next: Title) -> some View {
    GlassPlayButton("Play now") { advance(next) }
    Button("Cancel") {
      autoNextCancelled = true
      autoNextSeconds = nil
    }
    .buttonStyle(.glass)
    .buttonBorderShape(.capsule)
  }

  private var exitButton: some View {
    GlassIconButton("Close player", symbol: "xmark", size: 46) { model.playing = nil }
  }

  private var actions: some View {
    HStack(spacing: 12) {
      #if os(macOS)
      if let next {
        Button {
          advance(next)
        } label: {
          Label("Next episode", systemImage: "forward.end.fill")
        }
        .buttonStyle(.glass)
        .buttonBorderShape(.capsule)
        .controlSize(.large)
      }
      #endif
      GlassIconButton("Picture in Picture", symbol: "pip.enter", size: 46) { picture.enter() }
        .opacity(picture.possible ? 1 : 0.6)
        .accessibilityHint(
          picture.possible ? "Continue watching in a floating window" : "Check availability")
      GlassIconButton("Playback options", symbol: "ellipsis", size: 46) { showOptions = true }
    }
  }

  private func scrubber(short: Bool) -> some View {
    #if os(iOS)
    let endShortcut = stream.fraction >= 0.96 ? next : nil
    #else
    let endShortcut: Title? = nil
    #endif
    return VStack(alignment: .leading, spacing: short ? 6 : 15) {
      HStack(alignment: .bottom, spacing: 8) {
        VStack(alignment: .leading, spacing: 5) {
          HStack(spacing: 8) {
            Text(title.name).font(short ? .headline : .title.bold()).lineLimit(short ? 1 : 2)
            if short, let episode = title.episode {
              Text(episode).font(.subheadline.weight(.medium))
                .foregroundStyle(.white.opacity(0.86)).fixedSize()
            }
          }
          if short {
            if let episodeTitle = title.episodeTitle, !episodeTitle.isEmpty {
              Text(episodeTitle).font(.subheadline.weight(.medium))
                .foregroundStyle(.white.opacity(0.86)).lineLimit(1)
            }
          } else {
            HStack(spacing: 7) {
              if model.playbackFile != nil {
                Image(systemName: "arrow.down.circle.fill").accessibilityLabel("On this iPhone")
              }
              Text(
                [title.episode ?? title.year, title.episodeTitle ?? title.runtime].filter {
                  !$0.isEmpty
                }.joined(separator: "  ·  ")
              )
              .font(.subheadline.weight(.medium)).lineLimit(1)
            }.foregroundStyle(.white.opacity(0.86))
          }
        }.shadow(color: .black.opacity(0.75), radius: 5).padding(.horizontal, 6)
          .allowsHitTesting(false)
        if let next = endShortcut {
          Spacer(minLength: 0)
          GlassIconButton("Next episode", symbol: "forward.end.fill", size: 46) { advance(next) }
        }
      }
      controls.timeline.disabled(stream.loading || stream.error != nil)
    }.frame(maxWidth: .infinity)
  }

  func canExtendPlayer(_ g: GeometryProxy, divided: Bool) -> Bool {
    #if os(iOS)
    guard #available(iOS 27.1, *), !divided,
      g.size.height >= 480
    else { return false }
    // Keep the platform insets when a cutout runs into the lower controls.
    return g.reservedRegions(kind: .occlusion).allSatisfy {
      $0.frame.maxY + $0.margins.bottom < g.size.height * 0.4
    }
    #else
    return false
    #endif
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
