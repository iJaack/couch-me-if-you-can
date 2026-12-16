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
  let space: DisplaySpace
  let close: () -> Void

  private var online: Bool { model.route != .disconnected && model.downloads.path != .offline }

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
              Text("On now").font(.title2.bold())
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
