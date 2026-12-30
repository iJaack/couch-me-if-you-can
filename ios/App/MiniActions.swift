import SwiftUI

struct MiniActionStatus: Decodable, Sendable {
  let ok: Bool
  var message: String?
  var sampledAt: Double?
  var title: MiniTitleStatus?
  var mini: CacheHealth?
  var upcoming: [MiniTitleStatus]?
  var prepare: [String]?
  var scheduleError: String?
}

struct MiniTitleStatus: Decodable, Identifiable, Sendable {
  struct Picture: Decodable, Sendable {
    let height: Int
    var sourceHeight: Int?
    var upscaled: Bool?

    var label: String {
      if upscaled == true {
        return "Upscaled to \(height == 2160 ? "4K" : "\(height)p")"
          + (sourceHeight.map { " from \($0)p" } ?? "")
      }
      return height == 2160 ? "Native 4K" : "\(height)p"
    }
  }

  struct Transfer: Decodable, Sendable {
    let bytes: Int64
    var totalBytes: Int64?
    var bytesPerSecond: Int64?
  }

  let id: String
  let name: String
  var episodeTitle: String?
  var season: Int?
  var episode: Int?
  let status: String
  var stage: String?
  var detail: String?
  var retryAt: Double?
  var quality: Picture?
  var miniQuality: Picture?
  var nativeUhd: Bool?
  var originalLanguage: String?
  var audio: [String]?
  var subtitles: [String]?
  var ready: Bool?
  var canRetry: Bool?
  var canLookFor4K: Bool?
  var transfer: Transfer?
  var requests: [MiniRequest]?

  var heading: String {
    guard let season, let episode else { return name }
    return "S\(season) E\(episode)" + (episodeTitle.map { " · \($0)" } ?? "")
  }
}

struct MiniRequest: Decodable, Identifiable, Sendable {
  let action: String
  var language: String?
  let status: String
  var message: String?
  var retryAt: Double?

  var id: String { action + (language ?? "") }
  var active: Bool { ["queued", "searching", "checking"].contains(status) }

  var label: String {
    let name = language.map(TrackLanguage.name) ?? ""
    switch action {
    case "audio": return "\(name) audio"
    case "audio-recheck": return "\(name) audio timing"
    case "subtitles": return "\(name) subtitles"
    case "recheck": return "\(name) subtitle timing"
    default: return "4K picture"
    }
  }
}

struct MiniActionReply: Decodable, Sendable {
  let ok: Bool
  let message: String?
}

extension Screening {
  func hasMiniActions(_ title: Title) -> Bool {
    client != nil && shelves.capabilities?.contains("mini-actions") == true
      && (title.id.hasPrefix("e-") || title.id.hasPrefix("m-"))
  }
}

struct MiniActionsSheet: View {
  @Environment(Screening.self) private var model
  @Environment(\.dismiss) private var dismiss
  let title: Title
  var tracks: MediaTracks? = nil

  @State private var response: MiniActionStatus?
  @State private var issue: String?
  @State private var feedback: String?
  @State private var refreshing = false
  @State private var acting = false
  @State private var next = false
  @State private var review: [String]?
  @State private var showingConnection = false
  @State private var alerts = MiniReadiness.shared

  var body: some View {
    NavigationStack {
      List {
        if let status = response?.title {
          titleSection(status)
          if let health = response?.mini { miniSection(health) }
          if status.ready == true {
            pictureSection(status)
            trackSection(status, kind: .audio)
            trackSection(status, kind: .subtitles)
          }
          if let requests = status.requests, !requests.isEmpty {
            Section("Requests") {
              ForEach(requests) { request in
                VStack(alignment: .leading, spacing: 4) {
                  LabeledContent(request.label, value: request.status.capitalized)
                  if let message = request.message { Text(message).foregroundStyle(.secondary) }
                  if let retry = request.retryAt {
                    Text("Next check \(Date(timeIntervalSince1970: retry), style: .relative)")
                      .foregroundStyle(.secondary)
                  }
                }
              }
            }
          }
          if status.season != nil { episodesSection }
          if let client = model.client { alertSection(status, client: client) }
        } else if issue == nil {
          ProgressView("Checking the Mini")
        }
        if let feedback { Text(feedback).accessibilityAddTraits(.updatesFrequently) }
        if let issue {
          Section {
            Text(issue)
            if let sampledAt = response?.sampledAt {
              LabeledContent("Last update") { Text(Date(timeIntervalSince1970: sampledAt), style: .relative) }
            }
            Button("Check connection") { showingConnection = true }
            Button("Refresh status") { Task { await refresh() } }.disabled(refreshing || acting)
          }
        }
      }
      .navigationTitle("On the Mini")
      .toolbar {
        ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
      }
    }
    #if os(macOS)
    .frame(minWidth: 480, idealWidth: 540, minHeight: 450, idealHeight: 610)
    #endif
    .sheet(isPresented: $showingConnection) { RouteSheet() }
    .task(id: title.id) {
      while !Task.isCancelled {
        await refresh()
        do { try await Task.sleep(for: .seconds(6)) } catch { break }
      }
    }
    .confirmationDialog("Prepare these episodes?", isPresented: Binding(
      get: { review != nil }, set: { if !$0 { review = nil } }
    ), titleVisibility: .visible, presenting: review) { ids in
      Button("Prepare \(ids.count) \(ids.count == 1 ? "episode" : "episodes")") {
        command("prepare", episodes: ids)
      }
    } message: { ids in
      Text((response?.upcoming ?? []).filter { ids.contains($0.id) }.map(\.heading).joined(separator: "\n"))
    }
  }

  private var unavailable: Bool { issue != nil || acting || refreshing }

  private func titleSection(_ status: MiniTitleStatus) -> some View {
    Section {
      LabeledContent(status.name, value: status.stage ?? status.status)
      if status.season != nil { Text(status.heading).foregroundStyle(.secondary) }
      if let detail = status.detail, detail != status.stage { Text(detail).foregroundStyle(.secondary) }
      if let retry = status.retryAt {
        LabeledContent("Next retry") { Text(Date(timeIntervalSince1970: retry), style: .relative) }
      }
      if let transfer = status.transfer {
        if let total = transfer.totalBytes, total > 0 {
          ProgressView(value: Double(transfer.bytes), total: Double(total)) {
            Text("\(bytes(transfer.bytes)) of \(bytes(total))")
          }
        } else {
          Text("\(bytes(transfer.bytes)) received")
        }
        if let speed = transfer.bytesPerSecond {
          LabeledContent("Transfer speed", value: bytes(speed) + "/s")
        }
      }
      if status.canRetry == true {
        Button("Try another source") { command("retry") }.disabled(unavailable)
      }
    }
  }

  private func miniSection(_ health: CacheHealth) -> some View {
    Section("Mini status") {
      LabeledContent("Connection", value: issue == nil ? "Connected" : "Last known")
      if let message = health.message { Text(message) }
      if let free = health.freeBytes { LabeledContent("Disk free", value: bytes(free)) }
      if let used = health.cacheBytes, let limit = health.cacheLimit {
        LabeledContent("Media cache", value: "\(bytes(used)) of \(bytes(limit))")
      }
      if let active = health.activeDownloads { LabeledContent("Active downloads", value: "\(active)") }
    }
  }

  private func pictureSection(_ status: MiniTitleStatus) -> some View {
    let searching = status.requests?.contains { $0.action == "4k" && $0.active } == true
    return Section("Picture") {
      LabeledContent("Compatible copy", value: status.quality?.label ?? "Checking")
      LabeledContent("Available on the Mini", value: status.miniQuality?.label ?? "Checking")
      if searching {
        Button("Stop looking for this episode") { command("stop-4k") }.disabled(unavailable)
      } else if status.canLookFor4K == true {
        Button("Look for 4K") { command("4k") }.disabled(unavailable)
      }
    }
  }

  private func trackSection(_ status: MiniTitleStatus, kind: TrackKind) -> some View {
    let isAudio = kind == .audio
    let label = isAudio ? "Audio" : "Subtitles"
    let available = (isAudio ? status.audio : status.subtitles) ?? []
    return Section(label) {
      if let tracks, let choices = tracks.options[kind] {
        Menu(tracks.name(kind)) {
          ForEach(choices) { choice in
            Button(choice.name) { tracks.select(choice, kind: kind, title: title, model: model) }
          }
        }.accessibilityLabel(label)
      }
      ForEach(["ita", "eng", "original"], id: \.self) { selection in
        let code = selection == "original" ? status.originalLanguage : selection
        let name = selection == "original"
          ? "Original language" + (code.map { " (\(TrackLanguage.name($0)))" } ?? "")
          : TrackLanguage.name(selection)
        if let code {
          let find = isAudio ? "audio" : "subtitles"
          let recheck = isAudio ? "audio-recheck" : "recheck"
          let searching = status.requests?.contains {
            $0.language == code && ($0.action == find || $0.action == recheck) && $0.active
          } == true
          if searching {
            LabeledContent(name, value: "Checking")
          } else if available.contains(code) {
            Menu {
              if !isAudio, let tracks {
                Button("Select \(name)") {
                  Task {
                    if !(await tracks.selectMiniCaption(code, title: title, model: model)) {
                      feedback = "This subtitle is unavailable on the current copy."
                    }
                  }
                }
                if let choice = tracks.options[kind]?.first(where: { $0.languageCode == code && $0.sidecar == nil }) {
                  Button("Select embedded track") { tracks.select(choice, kind: kind, title: title, model: model) }
                }
              } else if let tracks, let choice = tracks.options[kind]?.first(where: { $0.languageCode == code }) {
                Button("Select \(name)") { tracks.select(choice, kind: kind, title: title, model: model) }
              }
              Button("Report out of sync") { command(recheck, language: selection) }.disabled(unavailable)
            } label: { LabeledContent(name, value: "Available") }
          } else {
            Button("Find \(name) \(label.lowercased())") { command(find, language: selection) }
              .disabled(unavailable)
          }
        } else {
          LabeledContent(name, value: "Unknown")
        }
      }
    }
  }

  private var episodesSection: some View {
    Section("Next four") {
      if !next {
        Button("Show upcoming episodes") { next = true; Task { await refresh() } }.disabled(acting)
      } else if let rows = response?.upcoming {
        if let error = response?.scheduleError {
          Text(error)
        } else if rows.isEmpty {
          Text("No more aired episodes")
        }
        ForEach(rows) { episode in
          VStack(alignment: .leading, spacing: 4) {
            LabeledContent(episode.heading, value: episode.stage ?? episode.status)
            let detail = [
              episode.audio.flatMap { $0.isEmpty ? nil : "Audio " + $0.map(TrackLanguage.name).joined(separator: ", ") },
              episode.subtitles.flatMap { $0.isEmpty ? nil : "Subtitles " + $0.map(TrackLanguage.name).joined(separator: ", ") },
              episode.miniQuality?.label
            ].compactMap { $0 }.joined(separator: " · ")
            if !detail.isEmpty { Text(detail).foregroundStyle(.secondary) }
            if let transfer = episode.transfer, let total = transfer.totalBytes, total > 0 {
              ProgressView(value: Double(transfer.bytes), total: Double(total))
                .accessibilityLabel("Download progress")
            }
          }
        }
        if let ids = response?.prepare, !ids.isEmpty {
          Button("Prepare missing…") { review = ids }.disabled(unavailable)
        } else if !rows.isEmpty {
          Text("No missing episodes are eligible in the automatic queue.").foregroundStyle(.secondary)
        }
      } else if issue == nil {
        ProgressView("Checking next episodes")
      }
    }
  }

  private func alertSection(_ status: MiniTitleStatus, client: Companion) -> some View {
    let existing = alerts.entries(for: title.id, client: client)
    return Section {
      Menu("Notify me when ready") {
        if status.ready != true { alertButton("Playable", trigger: .playable, client: client) }
        if status.nativeUhd != true && status.quality?.height != 2160 {
          alertButton("Verified 4K", trigger: .picture, client: client)
        }
        ForEach(Array(Set(["ita", "eng"] + [status.originalLanguage].compactMap { $0 })).sorted(), id: \.self) { code in
          if status.audio?.contains(code) != true {
            alertButton("\(TrackLanguage.name(code)) audio", trigger: .audio(code), client: client)
          }
          if status.subtitles?.contains(code) != true {
            alertButton("\(TrackLanguage.name(code)) subtitles", trigger: .subtitles(code), client: client)
          }
        }
      }.disabled(unavailable)
      ForEach(existing) { entry in
        Button("Cancel \(entry.trigger.label) alert") { alerts.cancel(entry) }
      }
    } footer: {
      #if os(iOS)
      Text("Checks while TV Hub is open and when iOS allows a background refresh. Alerts omit titles and languages.")
      #else
      Text("Checks while the TV Hub window is active. Alerts omit titles and languages.")
      #endif
    }
  }

  private func alertButton(_ name: String, trigger: MiniReadiness.Trigger, client: Companion) -> some View {
    Button(name) {
      Task { feedback = await alerts.add(title.id, trigger: trigger, client: client) }
    }
  }

  private func bytes(_ value: Int64) -> String {
    ByteCountFormatter.string(fromByteCount: value, countStyle: .file)
  }

  private func refresh(afterCommand: Bool = false) async {
    guard !refreshing, (afterCommand || !acting), let client = model.client else { return }
    refreshing = true
    defer { refreshing = false }
    do {
      let result = try await client.miniActions(title.id, next: next)
      guard !Task.isCancelled else { return }
      if result.ok, result.title != nil {
        response = result
        issue = nil
      } else {
        issue = result.message ?? "This title is unavailable on the Mini."
      }
    } catch {
      guard !Task.isCancelled else { return }
      issue = (error as? HubError)?.localizedDescription ?? "The Mini did not respond."
    }
  }

  private func command(_ action: String, language: String? = nil, episodes: [String]? = nil) {
    guard !unavailable, let client = model.client else { return }
    acting = true
    Task {
      defer { acting = false }
      do {
        let reply = try await client.miniAction(title.id, action: action, language: language, episodes: episodes)
        feedback = reply.message
      } catch {
        feedback = "The Mini did not acknowledge the request. Checking its status."
      }
      await refresh(afterCommand: true)
    }
  }
}
