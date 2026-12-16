import SwiftUI
import TVHubGlass

extension Downloads {
  func availability(_ title: Title) -> String {
    if ready(title) { return "Available offline" }
    if missing.contains(title.id) { return HubError.unavailable.title }
    if let job = jobs[title.id] { return job.status }
    if damaged.contains(title.id) { return "Download damaged" }
    return title.availability
  }

  func subtitle(_ title: Title) -> String {
    if let file = files[title.id], ready(title) {
      return "Available offline · \(DownloadSize.text(file.size))"
    }
    if missing.contains(title.id) { return HubError.unavailable.title }
    if let job = jobs[title.id] {
      guard job.total > 0 else { return job.status }
      return "\(job.status) · \(DownloadSize.text(job.received)) of \(DownloadSize.text(job.total))"
    }
    if damaged.contains(title.id) { return "Download damaged" }
    if path == .offline { return "No connection" }
    if let size = sizes[title.id] ?? title.bytes { return "Mac mini · \(DownloadSize.text(size))" }
    return "Mac mini"
  }
}

struct DownloadSheet: View {
  @Environment(Screening.self) private var model
  @Environment(\.dynamicTypeSize) private var type
  private var downloads: Downloads { model.downloads }
  private var library: Bool { downloads.panel == .library }

  var body: some View {
    NavigationStack {
      ScrollView {
        VStack(alignment: .leading, spacing: 18) {
          if let issue = downloads.storageError {
            Label(issue.localizedDescription, systemImage: "externaldrive.badge.exclamationmark")
          }
          switch downloads.panel {
          case .library: list
          case .remove(let title): removal(title)
          case .manage(let title):
            if let job = downloads.jobs[title.id] {
              manage(job)
            } else if downloads.damaged.contains(title.id) {
              problem(.damaged, title)
            } else if downloads.ready(title) {
              removal(title)
            }
          case .streamIssue(let title, let issue): problem(issue, title)
          case nil: EmptyView()
          }
        }
        .frame(maxWidth: 560, alignment: .leading)
        .padding(.horizontal, 24).padding(.bottom, 30)
        .frame(maxWidth: .infinity)
      }
      .scrollBounceBehavior(.basedOnSize)
      .navigationTitle(library ? "Downloads" : "TV Hub")
    #if os(iOS)
      .navigationBarTitleDisplayMode(library ? .large : .inline)
    #endif
      .toolbar {
        ToolbarItem(placement: .cancellationAction) {
          Button("Close downloads", systemImage: "xmark") { downloads.panel = nil }
        }
      }
    }
    .presentationDetents(library || type.isAccessibilitySize ? [.large] : [.medium, .large])
    #if os(iOS)
    .presentationDragIndicator(.visible)
    #endif
  }

  @ViewBuilder private var list: some View {
    if downloads.titles.isEmpty {
      ContentUnavailableView(
        "No downloads yet", systemImage: "arrow.down.circle",
        description: Text("Choose Download on a movie or episode to watch it offline."))
    }
    ForEach(downloads.titles) { title in
      let info = VStack(alignment: .leading, spacing: 6) {
        Text(title.name).font(.headline)
        if let episode = title.episode { Text(episode).font(.subheadline) }
        Text(downloads.subtitle(title)).font(.footnote).foregroundStyle(.secondary)
      }
      let actions = HStack(spacing: 8) {
        if downloads.ready(title) {
          GlassPlayButton("Play") { model.start(title) }
          GlassIconButton("Manage \(title.name)", symbol: "ellipsis", size: 44) {
            downloads.panel = .remove(title)
          }
        } else {
          Button(downloads.jobs[title.id] == nil ? "Repair" : "Manage") {
            downloads.panel = .manage(title)
          }.buttonStyle(.glass).controlSize(.large).buttonBorderShape(.capsule)
        }
      }
      HStack(spacing: 14) {
        Artwork(title: title, kind: .thumbnail)
          .frame(width: 64, height: 94).clipShape(.rect(cornerRadius: 10))
        ViewThatFits(in: .horizontal) {
          HStack {
            info.fixedSize()
            Spacer(minLength: 12)
            actions.fixedSize()
          }
          VStack(alignment: .leading, spacing: 12) {
            info
            actions
          }
        }
      }
      Divider()
    }
  }

  private func heading(_ text: String, _ detail: String) -> some View {
    VStack(alignment: .leading, spacing: 10) {
      Text(text).font(.title2.bold()).accessibilityAddTraits(.isHeader)
      Text(detail).font(.body).foregroundStyle(.secondary)
    }.fixedSize(horizontal: false, vertical: true)
  }

  private func action(
    _ label: String, primary: Bool = false, destructive: Bool = false,
    perform: @escaping () -> Void
  ) -> some View {
    let button = Button(action: perform) {
      Text(label).font(.headline).multilineTextAlignment(.center)
        .foregroundStyle(primary ? Color.black : destructive ? Color.red : Color.white)
        .frame(maxWidth: .infinity, minHeight: 28)
    }.controlSize(.large).buttonBorderShape(.capsule)
    return Group {
      if primary {
        button.buttonStyle(.glassProminent).tint(.white)
      } else {
        button.buttonStyle(.glass)
      }
    }
  }

  @ViewBuilder private func removal(_ title: Title) -> some View {
    let size = downloads.files[title.id].map { DownloadSize.text($0.size) } ?? "space"
    heading(
      "Remove this download?",
      "Removing \(title.name) frees \(size) on this iPhone. The Mini copy and your watch position stay as they are."
    )
    action("Remove from iPhone", destructive: true) { downloads.remove(title) }
    action("Keep download") { downloads.panel = nil }
  }

  @ViewBuilder private func manage(_ job: Transfer) -> some View {
    let title = job.title
    let size = job.total > 0 ? DownloadSize.text(job.total) : "the full video"
    let stopped = job.phase == .paused
    switch job.phase {
    case .waiting:
      heading(
        downloads.path == .limited ? "Use this connection?" : "Use cellular data?",
        "\(title.name) will download \(size) from the start. Wait for Wi-Fi or allow cellular data for this download only."
      )
      action("Wait for Wi-Fi", primary: true) { downloads.panel = nil }
      action("Use cellular this time") {
        downloads.panel = nil
        downloads.start(title, cellular: true)
      }
    case .offline: problem(.offline, title)
    case .failed(let issue): problem(issue, title)
    case .verifying:
      heading("Verifying download", "Checking the file before it becomes available offline.")
      ProgressView()
    default:
      let policy = job.allowCellular ? "Cellular allowed for this download." : "Wi-Fi only."
      heading(
        stopped ? "Download paused" : "Downloading to iPhone",
        "\(title.name) · \(job.percent)% of \(size). \(policy) If interrupted, the download restarts from the beginning."
      )
      ProgressView(value: Double(job.percent), total: 100).tint(.mint)
      action(stopped ? "Resume download" : "Pause download", primary: true) {
        if stopped {
          downloads.panel = nil
          downloads.start(title, cellular: job.allowCellular)
        } else {
          downloads.pause(title)
        }
      }
    }
    action("Cancel download", destructive: true) {
      downloads.cancel(title)
      downloads.panel = nil
    }
  }

  @ViewBuilder private func problem(_ issue: HubError, _ title: Title) -> some View {
    let transferring = downloads.jobs[title.id] != nil
    let offlineMessage =
      transferring
      ? "Your download is paused. Reconnect to Wi-Fi to restart it, or watch a finished download."
      : "Turn on Wi-Fi or cellular in Settings and connect Tailscale to reach the Mini. Downloads still work offline."
    heading(issue.title, issue == .offline ? offlineMessage : issue.localizedDescription)
    if issue == .damaged {
      if downloads.path != .offline && !downloads.missing.contains(title.id) {
        action("Download again", primary: true) {
          downloads.panel = nil
          downloads.start(title)
        }
        action("Stream instead") { model.start(title, streamOnly: true) }
      } else {
        action("View Downloads", primary: true) { downloads.panel = .library }
      }
      action("Remove from iPhone", destructive: true) { downloads.panel = .remove(title) }
    } else {
      if issue == .expired {
        action("Pair again", primary: true) {
          model.repairing = true
          model.showDetail = false
          downloads.panel = nil
        }
      } else if issue != .unavailable {
        action("Try again", primary: issue != .offline) {
          downloads.panel = nil
          if transferring { downloads.start(title) } else { model.start(title, streamOnly: true) }
        }
      }
      if case .space = issue {
        action("Manage downloads") { downloads.panel = .library }
        action("Stream instead") { model.start(title, streamOnly: true) }
      } else {
        action("View Downloads", primary: issue == .offline || issue == .unavailable) {
          downloads.panel = .library
        }
      }
      if issue == .unavailable {
        action("Refresh library") {
          downloads.panel = nil
          Task { await model.refresh() }
        }
      }
    }
  }
}
