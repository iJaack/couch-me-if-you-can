import AVKit
import SwiftUI
import TVHubGlass

struct StoragePanel: View {
  @Environment(Screening.self) private var model
  @Environment(\.dismiss) private var dismiss
  let title: Title
  let space: DisplaySpace
  let transfer: () -> Void
  @State private var downloading = false

  var body: some View {
    let owned = model.downloads.ready(title)
    let changing = model.pinChanges.contains(title.id)
    MediaPanel(space: space, title: "Storage", height: 332) {
    } content: {
      VStack(spacing: 0) {
        Button {
          downloading = true
          dismiss()
        } label: {
          HStack(spacing: 13) {
            Image(systemName: "iphone").frame(width: 23)
            VStack(alignment: .leading, spacing: 3) {
              Text("On this iPhone").font(.body.weight(.medium))
              Text(model.downloads.subtitle(title)).font(.footnote).foregroundStyle(.secondary)
            }
            Spacer()
            Image(systemName: owned ? "trash" : "arrow.down.circle")
          }.padding(17).contentShape(.rect)
        }.buttonStyle(.plain)
          .disabled(!owned && !title.ready)
          .accessibilityHint(
            owned ? "Review removal from this iPhone" : "Download for offline viewing")
        Divider().padding(.leading, 50)
        if let pinned = model.pin(title) {
          HStack {
            Toggle(
              isOn: Binding(
                get: { pinned },
                set: { desired in
                  Task { await model.keep(title, pinned: desired) }
                })
            ) {
              Label("Keep on Mini", systemImage: "macmini")
            }.tint(.green).disabled(changing || model.route == .disconnected)
            if changing { ProgressView() }
          }.padding(17)
        } else {
          Label("Keep on Mini is unavailable", systemImage: "macmini")
            .font(.subheadline).padding(17).frame(maxWidth: .infinity, alignment: .leading)
        }
      }.panelSurface()
      Text(
        model.pinErrors[title.id]
          ?? (model.route == .disconnected
            ? "Reconnect to change what the Mini keeps."
            : "Removing a download keeps your Mini copy and your Watchlist intact.")
      )
      .font(.footnote).foregroundStyle(.secondary).padding(.horizontal, 9)
    }.onDisappear { if downloading { transfer() } }
  }
}

struct ProviderPanel: View {
  @Environment(Screening.self) private var model
  @Environment(\.openURL) private var openURL
  let title: Title
  let space: DisplaySpace
  @State private var choices: [Provider] = []
  @State private var message: String?
  @State private var loading = false
  @State private var attempt = 0

  var body: some View {
    MediaPanel(space: space, title: "Where to watch", height: 395) {
    } content: {
      Label("Italy", systemImage: "globe.europe.africa").font(.subheadline.weight(.medium))
      if loading { ProgressView("Checking availability…") }
      if !choices.isEmpty {
        VStack(spacing: 0) {
          ForEach(choices) { option in
            if option.id != choices.first?.id { Divider().padding(.leading, 50) }
            Button {
              openURL(option.url) { ok in
                if !ok { message = "Couldn’t open \(option.name). Check the app or your browser." }
              }
            } label: {
              HStack(spacing: 13) {
                Image(systemName: option.exact ? "play.tv" : "tv").frame(width: 23)
                VStack(alignment: .leading, spacing: 3) {
                  Text(option.name).fontWeight(.medium)
                  Text(option.exact ? "Open title" : "Open service").font(.footnote)
                    .foregroundStyle(.secondary)
                }
                Spacer()
                Image(systemName: "arrow.up.right").font(.subheadline.weight(.semibold))
              }.padding(16).contentShape(.rect)
            }.buttonStyle(.plain).disabled(loading || model.downloads.path == .offline)
          }
        }.panelSurface()
      }
      if let message {
        Text(message).font(.footnote).foregroundStyle(.secondary)
        if !loading && model.route != .disconnected && title.trakt != nil {
          Button("Check again") { attempt += 1 }.buttonStyle(.glass)
        }
      } else if !loading {
        Text("Opens the provider’s app or website. A subscription may be required.").font(.footnote)
          .foregroundStyle(.secondary)
      }
    }.task(id: attempt) {
      let cached = Provider.options(title.offers ?? [], kind: title.category)
      choices = cached
      guard let client = model.client, model.route != .disconnected else {
        message =
          cached.isEmpty ? "Reconnect to check providers." : "Saved listings may be out of date."
        return
      }
      guard title.trakt != nil else {
        message =
          cached.isEmpty
          ? "No verified listing for this title."
          : "From your Mini’s last update. Availability may change."
        return
      }
      loading = true
      defer { loading = false }
      do {
        choices = try await client.providers(title)
        message = choices.isEmpty ? "No streaming listings in Italy." : nil
      } catch {
        message =
          choices.isEmpty
          ? "Couldn’t verify availability. Try again later." : "Saved listings may be out of date."
      }
    }
  }
}

struct LiveGuide: View {
  @Environment(Screening.self) private var model
  @State private var rooms = [Room]()
  @State private var selected: Room?
  @State private var picking = false
  @State private var working = false
  @State private var confirmation: TVConfirmation?
  @State private var destination: String?
  @State private var message: String?
  @State private var loading = true
  @State private var retry = 0
  @State private var sport = false
  #if os(iOS)
    @State private var liveSelection: LiveChannel?
  #endif
  let space: DisplaySpace
  let close: () -> Void

  private var online: Bool { model.route != .disconnected && model.downloads.path != .offline }


  private func availableChannels(at date: Date) -> [LiveChannel] {
    var seen = Set<String>()
    return (model.shelves.liveChannels ?? []).filter {
      $0.available(at: date.timeIntervalSince1970) && seen.insert($0.id).inserted
    }
  }


  var body: some View {
    ScrollView {
      VStack(alignment: .leading, spacing: 19) {
        HStack {
          GlassIconButton("Back", symbol: "chevron.left", size: 46, action: close)
          Spacer()
          if !rooms.isEmpty {
            Button {
              picking = true
            } label: {
              HStack {
                Image(systemName: "tv")
                Text(selected?.name ?? "Choose a TV")
                Image(systemName: "chevron.down").font(.caption.bold())
              }.font(.headline).frame(minHeight: 34)
            }.buttonStyle(.glass).disabled(!online || working)
          }
        }
        Text("Live TV").font(.largeTitle.bold()).accessibilityAddTraits(.isHeader)
        if !online {
          Label("Mini is offline", systemImage: "wifi.slash")
          Text("Reconnect to see what’s on and control a TV. You can still watch your downloads.")
          Button("View Downloads") {
            close()
            model.downloads.panel = .library
          }.buttonStyle(.glass)
        } else {
          if loading || working { ProgressView() }
          if let message { Text(message).font(.subheadline).foregroundStyle(.secondary) }
          TimelineView(.periodic(from: .now, by: 30)) { tick in
            let live = (model.shelves.guide ?? []).filter {
              $0.live(at: tick.date.timeIntervalSince1970)
            }
            VStack(alignment: .leading, spacing: 12) {
              Text("On your TV").font(.title2.bold())
              if live.isEmpty { Text("No current listings.").foregroundStyle(.secondary) }
              ForEach(live) { channel in
                Button {
                  request(channel.id)
                } label: {
                  HStack(spacing: 13) {
                    Text("\(channel.number)").font(.headline).frame(minWidth: 42, minHeight: 46)
                      .background(.blue.opacity(0.35), in: .rect(cornerRadius: 13))
                    VStack(alignment: .leading, spacing: 5) {
                      Text(channel.name).font(.caption.weight(.medium)).foregroundStyle(.secondary)
                      Text(channel.program).font(.body.weight(.semibold))
                      ProgressView(
                        value: tick.date.timeIntervalSince1970 - channel.start,
                        total: channel.end - channel.start
                      )
                      .accessibilityLabel("Program progress")
                    }
                    if supports(channel.id) { Image(systemName: "play.fill") }
                  }.padding(14).contentShape(.rect).panelSurface()
                }.buttonStyle(.plain)
                  .disabled(!supports(channel.id) || working)
                  .useClearWidth(space)
              }
            }
          }
          if let room = selected {
            let shortcuts = room.actions.filter { !$0.id.hasPrefix("channel-") }
            if !shortcuts.isEmpty {
              Text("Apps and inputs").font(.headline)
              LazyVGrid(columns: [.init(.adaptive(minimum: 126))], spacing: 10) {
                ForEach(shortcuts) { item in
                  Button {
                    request(item.id)
                  } label: {
                    Label(
                      item.name, systemImage: item.id.hasPrefix("hdmi-") ? "cable.connector" : "tv"
                    )
                    .frame(maxWidth: .infinity, minHeight: 64).panelSurface()
                  }.buttonStyle(.plain).disabled(working)
                }
              }
            }
          }

          TimelineView(.periodic(from: .now, by: 30)) { tick in
            let channels = availableChannels(at: tick.date)
            if !channels.isEmpty {
              VStack(alignment: .leading, spacing: 12) {
                Text("Watch on this device").font(.title2.bold()).accessibilityAddTraits(.isHeader)
                Picker("Channels", selection: $sport) {
                  Text("Italia").tag(false)
                  Text("Sport").tag(true)
                }.pickerStyle(.segmented).controlSize(.large)
                let filtered = channels.filter {
                  sport ? $0.categories.contains("sports") : $0.country == "IT"
                }
                if filtered.isEmpty { Text("No channels available.").foregroundStyle(.secondary) }
                ForEach(filtered) { channel in
                  Button {
                    #if os(macOS)
                    model.livePlayback = (channel, availableChannels(at: .now))
                    #else
                    liveSelection = channel
                    #endif
                  } label: {
                    let guide = channel.programmes(at: tick.date.timeIntervalSince1970)
                    HStack(spacing: 13) {
                      LiveChannelLogo(channel: channel, height: 46)
                      VStack(alignment: .leading, spacing: 5) {
                        Text(channel.name).font(.body.weight(.semibold))
                        if let current = guide.current {
                          Text(current.title).font(.subheadline).foregroundStyle(.secondary)
                        }
                        if let next = guide.next {
                          Text("Next · \(next.title)").font(.caption).foregroundStyle(.secondary)
                        }
                      }
                      Spacer(minLength: 0)
                      Image(systemName: "play.fill")
                    }.padding(14).contentShape(.rect).panelSurface()
                  }.buttonStyle(.plain)
                    .accessibilityLabel("Watch \(channel.name)")
                    .useClearWidth(space)
                }
              }
            }
          }

          Button("Refresh", systemImage: "arrow.clockwise") {
            Task {
              await model.refresh()
              retry += 1
            }
          }.buttonStyle(.glass).disabled(working)
        }
      }.padding(.horizontal, 20).padding(.top, 16).padding(.bottom, 45)
    }
    .scrollClipDisabled()
    .background(
      LinearGradient(
        colors: [Color(red: 0.1, green: 0.19, blue: 0.27), .black], startPoint: .top,
        endPoint: .center
      ).ignoresSafeArea()
    )
    #if os(iOS)
      .accessibilityHidden(liveSelection != nil)
      .fullScreenCover(item: $liveSelection) { channel in
        LiveStreamPlayer(initial: channel, channels: availableChannels(at: .now))
          .accessibilityAddTraits(.isModal)
      }
    #endif
    .sheet(isPresented: $picking) {
      MediaPanel(space: space, title: "Choose a TV", height: 254) {
      } content: {
        ForEach(rooms) { room in
          Button {
            selected = room
            message = "Confirm each action before it interrupts viewing on \(room.name)."
            picking = false
          } label: {
            HStack {
              Label(room.name, systemImage: "tv")
              Spacer()
              if selected?.id == room.id { Image(systemName: "checkmark") }
            }.padding(17).contentShape(.rect).panelSurface()
          }.buttonStyle(.plain)
        }
      }
    }
    .alert(item: $confirmation) { prompt in
      Alert(
        title: Text("Open \(prompt.action) on \(prompt.room)?"),
        message: Text("This may interrupt what’s playing on \(prompt.room)."),
        primaryButton: .default(Text("Open on TV")) { confirm(prompt) }, secondaryButton: .cancel())
    }
    .task(id: online ? retry : -1) {
      selected = nil
      rooms = []
      loading = true
      defer { loading = false }
      guard online, let client = model.client else { return }
      do {
        rooms = try await client.rooms()
        message =
          rooms.isEmpty
          ? "No TVs are configured for control on this Mini."
          : "Choose a TV to open a channel, app or input."
      } catch { message = "TV controls are unavailable. Check your Mini connection." }
    }
  }

  private func supports(_ action: String) -> Bool {
    if selected == nil { return rooms.contains { $0.actions.contains { $0.id == action } } }
    return selected?.actions.contains { $0.id == action } == true
  }

  private func request(_ action: String) {
    guard !working, online, let client = model.client else { return }
    guard let room = selected else {
      picking = true
      return
    }
    working = true
    Task {
      defer { working = false }
      do {
        let prompt = try await client.prepare(action, on: room)
        guard prompt.room == room.name,
          prompt.action == room.actions.first(where: { $0.id == action })?.name,
          client.pairing == model.client?.pairing
        else { throw HubError.invalid }
        destination = action
        confirmation = prompt
      } catch { message = "\(room.name) is unavailable. Check that the TV is on and try again." }
    }
  }

  private func confirm(_ prompt: TVConfirmation) {
    guard !working, online, let client = model.client, let room = selected,
      room.name == prompt.room, let destination
    else { return }
    working = true
    Task {
      defer { working = false }
      do {
        try await client.launch(destination, on: room, confirmation: prompt.confirmation)
        message = "\(room.name) accepted the request for \(prompt.action)."
      } catch {
        message = "Couldn’t confirm the change on \(room.name). Check the TV before trying again."
      }
    }
  }
}


private struct LiveChannelLogo: View {
  let channel: LiveChannel
  let height: CGFloat

  var body: some View {
    AsyncImage(url: channel.logoURL) { phase in
      if let image = phase.image {
        image.resizable().scaledToFit().padding(6).frame(width: height * 2, height: height)
      } else {
        Text(channel.name).font(.caption2.weight(.semibold)).lineLimit(2)
          .multilineTextAlignment(.center).minimumScaleFactor(0.7).padding(3)
          .frame(width: height * 2, height: height)
          .foregroundStyle(.black)
      }
    }
    .background(.white, in: .rect(cornerRadius: 9))
    .accessibilityHidden(true)
  }
}

struct LiveStreamPlayer: View {
  #if os(macOS)
  @Environment(Screening.self) private var model
  @State private var expandedWindow: NSWindow?
  private func dismiss() { model.livePlayback = nil }
  #else
  @Environment(\.dismiss) private var dismiss
  #endif
  @Environment(\.scenePhase) private var phase
  @State private var player = AVPlayer()
  @State private var picture = PictureSession()
  @State private var selected: LiveChannel?
  @State private var retry = 0
  @State private var waiting = true
  @State private var sceneIsActive = true
  @State private var failed = false
  @State private var audioLease = UUID()
  let initial: LiveChannel
  let channels: [LiveChannel]

  private var channel: LiveChannel { selected ?? initial }

  @Environment(\.accessibilityVoiceOverEnabled) private var voiceOver
  @Environment(\.accessibilityReduceMotion) private var reduceMotion
  @State private var visible = true
  @State private var interaction = 0
  @GestureState private var touching = false

  private func reveal() {
    visible = true
    interaction += 1
  }

  var body: some View {
    GeometryReader { geo in
      let panels = Panels(geo)
      ZStack {
        video
          .frame(maxWidth: .infinity, maxHeight: .infinity)
          .ignoresSafeArea()
        if visible || voiceOver || failed {
          VStack(spacing: 0) {
            HStack {
              GlassIconButton("Close", symbol: "xmark", size: 46) { dismiss() }
              Spacer()
              GlassIconButton("Picture in Picture", symbol: "pip.enter", size: 46) { picture.enter() }
                .opacity(picture.possible ? 1 : 0.6)
              routePicker.frame(width: 46, height: 46)
                .background(.black.opacity(0.65), in: .circle).accessibilityLabel("AirPlay")
            }.padding(.horizontal, 18).padding(.top, 8)
            Spacer(minLength: 0)
            if !failed {
              ViewThatFits(in: .vertical) {
                guide.fixedSize(horizontal: false, vertical: true)
                ScrollView { guide }
              }
                .frame(width: panels.vertical.map { max(1, geo.size.width - $0.maxX) })
                .frame(maxHeight: max(1, min(geo.size.height * 0.58,
                                             geo.size.height - (panels.horizontal?.maxY ?? 0))),
                       alignment: .bottom)
                .frame(maxWidth: .infinity, alignment: .trailing)
                .padding(.bottom, 8)
                .ignoresSafeArea(.container, edges: .horizontal)
            }
          }
          .transition(.opacity)
        }
      }
      .animation(reduceMotion ? nil : .easeInOut(duration: 0.2), value: visible)
      .simultaneousGesture(DragGesture(minimumDistance: 0).updating($touching) { _, down, _ in
        down = true
      })
      .task(id: interaction) {
        guard visible, !touching, !voiceOver, !failed, !waiting else { return }
        do { try await Task.sleep(for: .seconds(4)) } catch { return }
        if !touching && !voiceOver && !failed { visible = false }
      }
      .onChange(of: touching) { _, down in if !down { interaction += 1 } }
      .onChange(of: waiting) { _, _ in reveal() }
      .onChange(of: voiceOver) { _, _ in reveal() }
      .onChange(of: channel.id) { _, _ in reveal() }
    }
    #if os(iOS)
    .statusBarHidden(!visible && !voiceOver && !failed)
    #else
    .onAppear {
      if let window = NSApp.keyWindow, !window.styleMask.contains(.fullScreen) {
        expandedWindow = window
        window.toggleFullScreen(nil)
      }
    }
    .onExitCommand { dismiss() }
    .onDisappear {
      if let window = expandedWindow, window.styleMask.contains(.fullScreen) {
        window.toggleFullScreen(nil)
      }
      expandedWindow = nil
    }
    #endif
    .background(Color.black.ignoresSafeArea())
    .preferredColorScheme(.dark)
    .task {
      picture.restoreStandalone = { true }
      picture.allowAutomatic(true)
    }
    .task(id: "\(channel.id):\(retry)") { await tune() }
    .onChange(of: phase, initial: true) { _, value in
      sceneIsActive = value == .active
      picture.scene(value) { player.pause() }
      if value == .active && !failed { player.play() }
    }
    .onChange(of: picture.presenting) { _, presenting in
      if !presenting && phase == .background { player.pause() }
    }
    .onDisappear {
      player.pause()
      player.replaceCurrentItem(with: nil)
      picture.detach()
      let lease = audioLease
      Task { await MovieAudio.shared.release(lease) }
    }
    .alert(
      "Picture in Picture",
      isPresented: Binding(get: { picture.message != nil }, set: { if !$0 { picture.message = nil } })
    ) {
      Button("OK") { picture.message = nil }
    } message: { Text(picture.message ?? "") }
  }

  private var routePicker: some View {
    #if os(macOS)
    RoutePicker(player: player)
    #else
    RoutePicker()
    #endif
  }

  private var video: some View {
    ZStack {
      VideoSurface(player: player, picture: picture)
        .contentShape(.rect)
        .onTapGesture { if !failed { visible.toggle(); interaction += 1 } }
        .accessibilityHidden(failed)
        .accessibilityLabel(visible ? "Hide controls" : "Show controls")
        .accessibilityAddTraits(.isButton)
      if failed {
        VStack(spacing: 8) {
          LiveChannelLogo(channel: channel, height: 44)
          Text("Channel unavailable").font(.headline)
          Button("Retry") { reveal(); retry += 1 }.buttonStyle(.glass)
        }.padding(20).background(.black.opacity(0.85), in: .rect(cornerRadius: 22))
      } else if waiting {
        ProgressView().accessibilityLabel("Opening channel")
      }
    }
    .contentShape(.rect)
    .gesture(DragGesture(minimumDistance: 40).onEnded { value in
      if abs(value.translation.height) > abs(value.translation.width) {
        step(value.translation.height < 0 ? 1 : -1)
      }
    })
    .accessibilityAction(named: "Previous channel") { step(-1) }
    .accessibilityAction(named: "Next channel") { step(1) }
  }

  private var guide: some View {
    TimelineView(.periodic(from: .now, by: 30)) { tick in
      let now = tick.date.timeIntervalSince1970
      let listings = channel.programmes(at: now)
      VStack(alignment: .leading, spacing: 10) {
        HStack(spacing: 10) {
          LiveChannelLogo(channel: channel, height: 34)
          Text("Live").font(.caption.bold()).textCase(.uppercase)
            .padding(.horizontal, 7).padding(.vertical, 4)
            .background(.mint, in: .rect(cornerRadius: 5)).foregroundStyle(.black)
          Text(channel.name).font(.subheadline.weight(.semibold))
          if let quality = channel.quality { Text(quality).font(.caption).foregroundStyle(.secondary) }
        }
        if let current = listings.current {
          Text(current.title).font(.title2.bold())
          HStack(spacing: 10) {
            Text(Date(timeIntervalSince1970: current.start), style: .time)
            ProgressView(value: now - current.start, total: current.end - current.start)
              .tint(.mint).accessibilityLabel("Program progress")
            Text(Date(timeIntervalSince1970: current.end), style: .time)
          }.font(.caption.monospacedDigit())
        }
        if let next = listings.next {
          Text("Next · \(next.title)").font(.footnote).foregroundStyle(.secondary)
        }
        ScrollViewReader { proxy in
          ScrollView(.horizontal) {
            HStack(spacing: 10) {
              ForEach(channels.filter { $0.available(at: now) }) { item in
                Button {
                  if channel.id == item.id && failed { retry += 1 }
                  selected = item
                } label: {
                  LiveChannelLogo(channel: item, height: 40)
                    .overlay {
                      RoundedRectangle(cornerRadius: 9).strokeBorder(
                        item.id == channel.id ? .teal : .clear, lineWidth: 3)
                    }
                    .overlay(alignment: .topTrailing) {
                      if item.id == channel.id {
                        Image(systemName: "checkmark.circle.fill").foregroundStyle(.black, .mint)
                          .offset(x: 4, y: -4).accessibilityHidden(true)
                      }
                    }
                }.buttonStyle(.plain).id(item.id).accessibilityLabel(item.name)
                  .accessibilityAddTraits(item.id == channel.id ? .isSelected : [])
              }
            }.padding(5)
          }.scrollIndicators(.hidden)
            .onAppear { proxy.scrollTo(channel.id, anchor: .center) }
            .onChange(of: channel.id) { _, id in proxy.scrollTo(id, anchor: .center) }
        }
        Text("Swipe up or down to change channel").font(.caption2).foregroundStyle(.secondary)
      }.padding(18).background(.black.opacity(0.82), in: .rect(cornerRadius: 22))
        .padding(.horizontal, 12)
    }
  }

  private func step(_ delta: Int) {
    let active = channels.filter { $0.available(at: Date.now.timeIntervalSince1970) }
    guard !active.isEmpty else { return }
    let index = active.firstIndex { $0.id == channel.id } ?? (delta > 0 ? -1 : 0)
    selected = active[(index + delta + active.count) % active.count]
  }

  private func tune() async {
    failed = false
    waiting = true
    player.pause()
    player.replaceCurrentItem(with: nil)
    guard channel.available(at: Date.now.timeIntervalSince1970), let url = channel.streamURL else {
      failed = true
      return
    }
    try? await MovieAudio.shared.acquire(audioLease)
    guard !Task.isCancelled else { return }
    var playbackURL = url
    #if DEBUG && targetEnvironment(simulator)
      if ProcessInfo.processInfo.arguments.contains("--live-video-fixture"),
         url.absoluteString == "https://127.0.0.1:1/fixture.m3u8" {
        playbackURL = URL(string: "http://127.0.0.1:19190/live-fixture.mp4")!
      }
    #endif
    let item = AVPlayerItem(url: playbackURL)
    player.replaceCurrentItem(with: item)
    player.play()
    let clock = ContinuousClock()
    var deadline = clock.now + .seconds(9)
    while !Task.isCancelled, player.currentItem === item {
      if player.timeControlStatus == .playing {
        waiting = false
        deadline = clock.now + .seconds(9)
      } else if item.status == .failed || (sceneIsActive && clock.now >= deadline) {
        player.pause()
        waiting = false
        failed = true
        return
      } else if !sceneIsActive {
        deadline = clock.now + .seconds(9)
      }
      do { try await Task.sleep(for: .milliseconds(200)) } catch { return }
    }
  }
}
