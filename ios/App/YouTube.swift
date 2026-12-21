import SwiftUI
import TVHubGlass

struct YouTubeVideo: Decodable, Identifiable, Sendable {
  let id: String
  let title: String
  let channel: String

  private var validID: Bool {
    id.utf8.count == 11
      && id.utf8.allSatisfy {
        (65...90).contains($0) || (97...122).contains($0) || (48...57).contains($0)
          || $0 == 45 || $0 == 95
      }
  }

  var watchURL: URL? { validID ? URL(string: "https://www.youtube.com/watch?v=\(id)") : nil }
  var artwork: URL? { validID ? URL(string: "https://i.ytimg.com/vi/\(id)/mqdefault.jpg") : nil }
}

struct YouTubeResponse: Decodable, Sendable {
  enum Status: String, Decodable, Sendable {
    case unconfigured, disconnected, loading, connected, unavailable
    case authorizing, expired, denied, busy
  }

  let status: Status
  var videos: [YouTubeVideo]? = nil
  var userCode: String? = nil
  var verificationURL: URL? = nil
  var retryAfter: Int? = nil
  var revoked: Bool? = nil
  var linked: Bool? = nil
}

#if os(iOS)
  @Observable @MainActor
  final class YouTubeLibrary {
    private(set) var shelf = YouTubeResponse(status: .unconfigured)
    private var pairing: Pairing?
    private var generation = 0

    func attach(_ companion: Companion?) {
      guard pairing != companion?.pairing else { return }
      pairing = companion?.pairing
      generation += 1
      shelf = YouTubeResponse(status: .unconfigured)
    }

    func refresh(_ companion: Companion) async {
      guard pairing == companion.pairing else { return }
      let stamp = generation
      do {
        let result = try await companion.youtube()
        if stamp == generation && !Task.isCancelled { shelf = result }
      } catch {
        guard stamp == generation && !Task.isCancelled else { return }
        shelf = YouTubeResponse(
          status: error as? HubError == .unavailable ? .unconfigured : .unavailable)
      }
    }

    func command(_ action: String, via companion: Companion) async throws -> YouTubeResponse {
      guard companion.pairing == pairing else { throw HubError.expired }
      generation += 1
      let stamp = generation
      let result = try await companion.youtube(action)
      guard companion.pairing == pairing else { throw HubError.expired }
      if stamp == generation {
        // Discard any shelf refresh that overlapped this command.
        generation += 1
        switch result.status {
        case .authorizing, .expired, .denied, .busy: break
        default: shelf = result
        }
      }
      return result
    }
  }

  struct YouTubeShelf: View {
    @Environment(Screening.self) private var model
    @Environment(\.scenePhase) private var phase
    @State private var setup = false
    @State private var selected: YouTubeVideo?

    var body: some View {
      if let client = model.client {
        VStack(alignment: .leading, spacing: 11) {
          HStack {
            Label("From Your Subscriptions", systemImage: "play.rectangle.fill")
              .font(.title3.bold())
              .accessibilityAddTraits(.isHeader)
            Spacer()
            Button("YouTube settings", systemImage: "gearshape") { setup = true }
              .labelStyle(.iconOnly)
              .buttonStyle(.glass)
          }.padding(.horizontal, 18)
          if let videos = model.youtube.shelf.videos, !videos.isEmpty {
            ScrollView(.horizontal) {
              LazyHStack(alignment: .top, spacing: 12) {
                ForEach(videos) { video in
                  Button {
                    selected = video
                  } label: {
                    VStack(alignment: .leading, spacing: 4) {
                      YouTubeArtwork(video: video)
                      Text(video.title).font(.subheadline.weight(.semibold)).lineLimit(2)
                      Text(video.channel).font(.footnote).foregroundStyle(.secondary).lineLimit(1)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                  }
                  .buttonStyle(.plain)
                  .accessibilityElement(children: .combine)
                  .containerRelativeFrame(.horizontal) { width, _ in
                    min(218, max(152, width * 0.53))
                  }
                }
              }.scrollTargetLayout()
            }
            .contentMargins(.horizontal, 18, for: .scrollContent)
            .scrollTargetBehavior(.viewAligned)
            .scrollIndicators(.hidden)
          } else {
            status.padding(.horizontal, 18)
          }
        }
        .id("From Your Subscriptions")
        .sheet(isPresented: $setup) {
          NavigationStack { YouTubeSettings() }
            .presentationDetents([.medium, .large])
        }
        .sheet(item: $selected) { video in
          YouTubePlayback(video: video)
            .presentationDetents([.medium, .large])
        }
        .task(id: WatchKey(pairing: client.pairing, phase: phase)) {
          guard phase == .active else { return }
          while !Task.isCancelled {
            await model.youtube.refresh(client)
            try? await Task.sleep(
              for: .seconds(
                model.youtube.shelf.status == .loading ? 3 : 30))
          }
        }
      }
    }

    private struct WatchKey: Equatable {
      let pairing: Pairing
      let phase: ScenePhase
    }

    @ViewBuilder private var status: some View {
      switch model.youtube.shelf.status {
      case .disconnected, .unconfigured:
        Button("Connect YouTube") { setup = true }.buttonStyle(.glass)
      case .loading:
        ProgressView("Loading your subscriptions…").font(.subheadline)
      case .unavailable:
        Text("YouTube subscriptions are temporarily unavailable.").font(.subheadline)
      default:
        Text("New uploads from your subscriptions will appear here.").font(.subheadline)
      }
    }
  }

  struct YouTubeSettings: View {
    @Environment(Screening.self) private var model
    @Environment(\.scenePhase) private var phase
    @Environment(\.openURL) private var openURL
    @State private var authorization: YouTubeResponse?
    @State private var working = false
    @State private var message: String?
    @State private var confirmDisconnect = false

    var body: some View {
      List {
        Section {
          if let authorization, let code = authorization.userCode,
            let url = authorization.verificationURL
          {
            Text("Enter this code on Google to connect YouTube.")
            Text(code).font(.title2.monospaced().bold()).textSelection(.enabled)
            Text(url.absoluteString).font(.footnote).foregroundStyle(.secondary)
              .textSelection(.enabled)
            Button("Continue with Google") { openURL(url) }
            Button("Cancel", role: .cancel) { perform("cancel") }
            ProgressView("Waiting for Google…")
          } else if model.youtube.shelf.linked == true {
            Label("YouTube connected", systemImage: "checkmark.circle.fill").foregroundStyle(.mint)
            Text("New videos from channels you follow appear on your paired devices.")
            Button("Disconnect", role: .destructive) { confirmDisconnect = true }
          } else {
            Text("Show new videos from channels you already follow on iPhone, Divano, and Letto.")
            Button("Continue with Google") { perform("start") }
            if model.youtube.shelf.status == .unconfigured {
              Text("YouTube setup is required on the Mini.").foregroundStyle(.secondary)
            }
          }
          if let message { Text(message).font(.subheadline).foregroundStyle(.secondary) }
        } footer: {
          Text("Read-only access to your YouTube subscriptions. Google handles sign-in.")
        }.disabled(working || model.client == nil)
        Section {
          Link("YouTube Home", destination: URL(string: "https://www.youtube.com/")!)
          Link(
            "YouTube Terms of Service", destination: URL(string: "https://www.youtube.com/t/terms")!
          )
          Link(
            "Google Privacy Policy",
            destination: URL(string: "https://policies.google.com/privacy")!)
        }
      }
      .navigationTitle("YouTube")
      .navigationBarTitleDisplayMode(.inline)
      .confirmationDialog(
        "Disconnect YouTube on your paired devices?", isPresented: $confirmDisconnect
      ) {
        Button("Disconnect", role: .destructive) { perform("disconnect") }
        Button("Cancel", role: .cancel) {}
      }
      .task(id: model.client?.pairing) {
        if let client = model.client { await model.youtube.refresh(client) }
      }
      .task(id: PollKey(code: authorization?.userCode, phase: phase)) {
        guard phase == .active, let client = model.client else { return }
        while let pending = authorization, !Task.isCancelled {
          do {
            try await Task.sleep(for: .seconds(max(1, pending.retryAfter ?? 5)))
            guard !working else { continue }
            let result = try await model.youtube.command("poll", via: client)
            guard !Task.isCancelled, !working else { return }
            update(result)
          } catch is CancellationError {
            return
          } catch {
            message = "Couldn’t check with Google. Retrying…"
          }
        }
      }
    }

    private struct PollKey: Equatable {
      let code: String?
      let phase: ScenePhase
    }

    private func perform(_ action: String) {
      guard !working, let client = model.client else { return }
      working = true
      message = nil
      Task {
        defer { working = false }
        do {
          let response = try await model.youtube.command(action, via: client)
          update(response)
        } catch {
          message = "Couldn’t reach YouTube through the Mini. Try again."
        }
      }
    }

    private func update(_ result: YouTubeResponse) {
      authorization = result.status == .authorizing ? result : nil
      message =
        switch result.status {
        case .denied: "Google access was declined. You can try again."
        case .expired: "The Google code expired. Start again for a new code."
        case .busy: "YouTube setup is already in progress on another paired device."
        default:
          result.revoked == false
            ? "Removed from your paired devices. Remove the remaining grant in your Google Account."
            : nil
        }
    }
  }

  private struct YouTubeArtwork: View {
    let video: YouTubeVideo

    var body: some View {
      Color(red: 0.25, green: 0.12, blue: 0.16)
        .aspectRatio(16 / 9, contentMode: .fit)
        .overlay {
          AsyncImage(url: video.artwork) { image in
            image.resizable().scaledToFill()
          } placeholder: {
            Image(systemName: "play.rectangle").font(.title2).foregroundStyle(.white.opacity(0.7))
          }
        }
        .clipShape(.rect(cornerRadius: 13))
        .accessibilityHidden(true)
    }
  }

  private struct YouTubePlayback: View {
    @Environment(Screening.self) private var model
    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL
    let video: YouTubeVideo
    @State private var rooms: [Room] = []
    @State private var requestedRoom: Room?
    @State private var confirmation: TVConfirmation?
    @State private var working = false
    @State private var message: String?

    var body: some View {
      NavigationStack {
        ScrollView {
          VStack(alignment: .leading, spacing: 14) {
            YouTubeArtwork(video: video).frame(maxWidth: 350)
            Text(video.title).font(.title2.bold()).accessibilityAddTraits(.isHeader)
            Text(video.channel).foregroundStyle(.secondary)
            if let url = video.watchURL {
              Button("Open in YouTube", systemImage: "arrow.up.right.square") {
                openURL(url) { accepted in
                  if !accepted { message = "Couldn’t open YouTube on this iPhone." }
                }
              }.buttonStyle(.glassProminent).tint(.red)
            }
            ForEach(rooms) { room in
              Button("Play on \(room.name)", systemImage: "tv") { prepare(room) }
                .buttonStyle(.glass)
                .disabled(working)
            }
            if working { ProgressView() }
            if let message { Text(message).font(.subheadline).foregroundStyle(.secondary) }
          }
          .frame(maxWidth: .infinity, alignment: .leading)
          .padding(20)
        }
        .navigationTitle("YouTube").navigationBarTitleDisplayMode(.inline)
        .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        .alert(
          "Open YouTube on \(requestedRoom?.name ?? "the TV")?",
          isPresented: Binding(
            get: { confirmation != nil }, set: { if !$0 { confirmation = nil } }),
          presenting: confirmation
        ) { prompt in
          Button("Open YouTube") { launch(prompt) }
          Button("Cancel", role: .cancel) {}
        } message: { _ in
          Text(video.title)
        }
      }
      .task(id: model.client?.pairing) {
        rooms = []
        guard let client = model.client else { return }
        do {
          let targets = try await client.rooms()
          if !Task.isCancelled {
            rooms = targets.filter { $0.actions.contains { $0.id == "youtube" } }
          }
        } catch {
          if !Task.isCancelled {
            message = "TV controls are unavailable. Check your Mini connection."
          }
        }
      }
    }

    private func prepare(_ room: Room) {
      guard !working, video.watchURL != nil, let client = model.client else { return }
      working = true
      message = nil
      Task {
        defer { working = false }
        do {
          let prompt = try await client.prepare("youtube-\(video.id)", on: room)
          guard prompt.room == room.name, prompt.action == "YouTube",
            client.pairing == model.client?.pairing
          else { throw HubError.invalid }
          requestedRoom = room
          confirmation = prompt
        } catch {
          message = "Couldn’t reach \(room.name). Check the TV is on and try again."
        }
      }
    }

    private func launch(_ prompt: TVConfirmation) {
      guard !working, let room = requestedRoom, let client = model.client else { return }
      working = true
      Task {
        defer { working = false }
        do {
          try await client.launch(
            "youtube-\(video.id)", on: room, confirmation: prompt.confirmation)
          message = "\(room.name) accepted the request to open YouTube."
        } catch {
          message = "Couldn’t confirm the request on \(room.name). Check the TV and try again."
        }
      }
    }
  }
#endif
