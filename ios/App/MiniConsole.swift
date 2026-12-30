import CoreImage.CIFilterBuiltins
import SwiftUI
import TVHubGlass

// MARK: - Server models

struct MiniServerSnapshot: Decodable, Sendable {
  let bytes: Int64
  let pinnedBytes: Int64?
  let cacheBytes: Int64?
  let tvBytes: Int64?
  let freeBytes: Int64?
  let limit: Int64
  let workerReady: Bool
  let traktReady: Bool?
  let captionsEnabled: Bool?
  let tailscale: Bool?
  let devicesCount: Int?
  let picture: MiniPictureSettings?
  let items: [MiniQueueItem]

  var usageText: String {
    "\(DownloadSize.text(bytes)) of \(DownloadSize.text(limit))"
  }

  var freeText: String? {
    guard let freeBytes else { return nil }
    return "\(DownloadSize.text(freeBytes)) free"
  }

  var retryCount: Int { items.filter(\.canRetry).count }
  var activeCount: Int { items.filter { $0.isActive }.count }
  var primaryDownloading: MiniQueueItem? { items.first { $0.status == .downloading } }
}

struct MiniPictureSettings: Codable, Equatable, Sendable {
  var enabled: Bool
  var targetMbps: Int?
  var upscale: Bool
  var auto4k: Bool
}

struct MiniDownloadProgress: Decodable, Equatable, Sendable {
  let received: Int64
  let total: Int64?
  let percent: Int?
  let speed: Int64?
  let eta: Int?

  var formattedDetail: String {
    var parts: [String] = []
    if let total, total > 0 {
      parts.append("\(DownloadSize.text(received)) of \(DownloadSize.text(total))")
    } else if received > 0 {
      parts.append(DownloadSize.text(received))
    }
    if let speed, speed > 0 {
      parts.append("\(ByteCountFormatter.string(fromByteCount: speed, countStyle: .file))/s")
    }
    if let eta, eta > 0 {
      parts.append(Self.etaText(eta))
    }
    return parts.joined(separator: "  ·  ")
  }

  static func etaText(_ seconds: Int) -> String {
    if seconds < 60 { return "\(seconds)s left" }
    let minutes = seconds / 60
    if minutes < 60 { return "\(minutes)m left" }
    return "\(minutes / 60)h \(minutes % 60)m left"
  }
}

struct MiniQueueItem: Decodable, Identifiable, Equatable, Sendable {
  enum Status: String, Decodable, Sendable {
    case downloading = "Downloading"
    case converting = "Converting"
    case retry = "Retry scheduled"
    case ready = "Ready"
    case queued = "Queued"

    var shortLabel: String {
      self == .retry ? "Retry" : rawValue
    }

    var icon: String {
      switch self {
      case .downloading: "arrow.down.circle"
      case .converting: "arrow.trianglehead.clockwise"
      case .retry: "clock.arrow.circlepath"
      case .ready: "checkmark.circle.fill"
      case .queued: "clock"
      }
    }

    var color: Color {
      switch self {
      case .downloading, .converting: .blue
      case .retry: .orange
      case .ready: .mint
      case .queued: .secondary
      }
    }
  }

  struct Attempt: Decodable, Hashable, Sendable {
    let at: TimeInterval
    let message: String
    var date: Date { Date(timeIntervalSince1970: at) }
  }

  let id: String
  let name: String
  let season: Int?
  let episode: Int?
  let status: Status
  let canRetry: Bool
  let retryAt: TimeInterval?
  let language: String?
  let pinned: Bool?
  let bytes: Int64?
  let tvBytes: Int64?
  let progress: MiniDownloadProgress?
  let attempts: [Attempt]

  var isActive: Bool { status == .downloading || status == .converting }

  var label: String {
    guard let season, let episode else { return "Film" }
    return "S\(season) E\(episode)"
  }

  var languageName: String? {
    guard let language else { return nil }
    return Locale.current.localizedString(forLanguageCode: language) ?? language
  }

  var hasStoredCopy: Bool { (bytes ?? 0) > 0 }
}

struct PairedDevice: Decodable, Identifiable, Equatable, Sendable {
  let id: String
  let name: String
  let expires: TimeInterval
  let lastSeen: TimeInterval?
  let current: Bool

  var summary: String {
    let expiry = Date(timeIntervalSince1970: expires)
      .formatted(.dateTime.month(.abbreviated).year())
    if current { return "Active now  ·  \(expiry)" }
    if let lastSeen {
      let relative = RelativeDateTimeFormatter()
      relative.unitsStyle = .abbreviated
      let seen = relative.localizedString(for: Date(timeIntervalSince1970: lastSeen), relativeTo: .now)
      return "Seen \(seen)  ·  \(expiry)"
    }
    return "Paired  ·  \(expiry)"
  }
}

struct MiniPairInvite: Decodable, Sendable {
  let code: String
  let expires: TimeInterval
  let origin: String?

  var formattedCode: String {
    stride(from: 0, to: code.count, by: 4).map { idx -> String in
      let start = code.index(code.startIndex, offsetBy: idx)
      let end = code.index(start, offsetBy: min(4, code.count - idx))
      return String(code[start..<end])
    }.joined(separator: "  ")
  }

  func qrImage(fallbackOrigin: URL) -> CGImage? {
    let address = origin ?? fallbackOrigin.absoluteString
    let payload = [
      "BEGIN:VCARD", "VERSION:3.0", "N:TV Hub;;;;", "FN:TV Hub",
      "URL;TYPE=HOME:" + address, "NOTE:" + code, "END:VCARD", "",
    ].joined(separator: "\r\n")
    let filter = CIFilter.qrCodeGenerator()
    filter.message = Data(payload.utf8)
    filter.correctionLevel = "M"
    guard let modules = filter.outputImage else { return nil }
    let margin = modules.extent.insetBy(dx: -4, dy: -4)
    let image = modules.composited(over: CIImage(color: .white).cropped(to: margin))
      .transformed(by: .init(scaleX: 6, y: 6))
    return CIContext().createCGImage(image, from: image.extent)
  }
}

// MARK: - Companion API

extension Companion {
  func serverSnapshot() async throws -> MiniServerSnapshot {
    try await request("server")
  }

  func retryServerItem(_ id: String) async throws -> Bool {
    let reply: Reply = try await request("server/retry", body: ["id": id])
    return reply.ok
  }

  func removeServerItem(_ id: String) async throws -> Int64 {
    struct RemoveReply: Decodable {
      let ok: Bool
      let freedBytes: Int64?
    }
    let reply: RemoveReply = try await request("server/remove", body: ["id": id])
    guard reply.ok else { throw HubError.session }
    return reply.freedBytes ?? 0
  }

  func refreshServerLibrary() async throws {
    let reply: Reply = try await request("server/refresh", body: ["confirm": true])
    guard reply.ok else { throw HubError.service }
  }

  func updatePictureSettings(_ settings: MiniPictureSettings) async throws -> MiniPictureSettings {
    struct PictureReply: Decodable {
      let ok: Bool
      let picture: MiniPictureSettings?
    }
    var payload: [String: Any] = [
      "enabled": settings.enabled,
      "upscale": settings.upscale,
      "auto4k": settings.auto4k,
    ]
    payload["targetMbps"] = settings.targetMbps as Any
    let reply: PictureReply = try await request("server/picture", body: payload)
    guard reply.ok, let updated = reply.picture else { throw HubError.invalid }
    return updated
  }

  func pairedDevices() async throws -> [PairedDevice] {
    struct ListReply: Decodable { let devices: [PairedDevice] }
    let reply: ListReply = try await request("devices")
    return reply.devices
  }

  func issuePairInvite() async throws -> MiniPairInvite {
    try await request("devices/pair", body: ["confirm": true])
  }

  func revokeDevice(_ id: String) async throws {
    let reply: Reply = try await request("devices/revoke", body: ["id": id])
    guard reply.ok else { throw HubError.invalid }
  }

  func revokeOtherDevices() async throws {
    let reply: Reply = try await request("devices/revoke", body: ["others": true])
    guard reply.ok else { throw HubError.invalid }
  }

  func setPinned(_ id: String, pinned: Bool) async throws {
    struct Confirmation: Decodable { let pinned: Bool }
    let result: Confirmation = try await request("keep", body: ["id": id, "pinned": pinned])
    guard result.pinned == pinned else { throw HubError.invalid }
  }
}

// MARK: - Mini Console View

struct MiniConsoleView: View {
  private enum SectionTab: String, CaseIterable {
    case activity = "Activity"
    case devices = "Devices"
    case settings = "Settings"
  }

  private enum QueueFilter: String, CaseIterable {
    case all = "All"
    case active = "Active"
    case ready = "Ready"
  }

  @Environment(Screening.self) private var model
  @Environment(\.dismiss) private var dismiss
  @State private var tab: SectionTab = .activity
  @State private var filter: QueueFilter = .all
  @State private var snapshot: MiniServerSnapshot?
  @State private var devices: [PairedDevice] = []
  @State private var unavailable = false
  @State private var loading = false
  @State private var busyID: String?
  @State private var feedback: String?
  @State private var selectedItem: MiniQueueItem?
  @State private var invite: MiniPairInvite?
  @State private var confirmRevoke: PairedDevice?
  @State private var confirmRevokeOthers = false
  @State private var confirmDisconnect = false
  @State private var confirmAuto4K = false
  @State private var draftPicture: MiniPictureSettings?

  var onFallbackConnection: () -> Void

  private var filteredItems: [MiniQueueItem] {
    let rows = snapshot?.items ?? []
    return switch filter {
    case .all: rows
    case .active: rows.filter { $0.status != .ready }
    case .ready: rows.filter { $0.status == .ready }
    }
  }

  private var retryItems: [MiniQueueItem] {
    (snapshot?.items ?? []).filter(\.canRetry)
  }

  var body: some View {
    ScrollView {
      VStack(alignment: .leading, spacing: 18) {
        if let snapshot {
          summaryCard(snapshot)

          Picker("Section", selection: $tab) {
            ForEach(SectionTab.allCases, id: \.self) { Text($0.rawValue).tag($0) }
          }
          .pickerStyle(.segmented)
          .controlSize(.large)

          if let feedback {
            Label(feedback, systemImage: "checkmark.circle.fill")
              .font(.footnote.weight(.semibold))
              .foregroundStyle(.mint)
              .padding(.horizontal, 4)
          }

          switch tab {
          case .activity: activitySection(snapshot)
          case .devices: devicesSection
          case .settings: settingsSection(snapshot)
          }
        } else if unavailable {
          VStack(alignment: .leading, spacing: 14) {
            Label("Server controls unavailable", systemImage: "macmini")
              .font(.headline)
            Text("Update the Mini companion service to manage queue, progress, devices, and picture quality from this app.")
              .font(.subheadline)
              .foregroundStyle(.secondary)
            Button("Connection details") { onFallbackConnection() }
              .buttonStyle(.glass)
          }
          .padding(18)
          .frame(maxWidth: .infinity, alignment: .leading)
          .panelSurface()
        } else {
          VStack(spacing: 12) {
            ProgressView()
            Text("Checking Mac mini…")
              .font(.subheadline)
              .foregroundStyle(.secondary)
          }
          .frame(maxWidth: .infinity, minHeight: 220)
        }
      }
      .padding(.horizontal, 20)
      .padding(.top, 8)
      .padding(.bottom, 30)
    }
    .scrollBounceBehavior(.basedOnSize)
    .task { await pollLoop() }
    .task(id: tab) {
      if tab == .devices { await loadDevices() }
    }
    .sheet(item: $selectedItem) { item in
      MiniItemDetailSheet(
        item: item,
        onTogglePin: { desired in await togglePin(item, pinned: desired) },
        onRetry: { await retry(item.id, name: item.name) },
        onRemove: { await remove(item) }
      )
    }
    .sheet(item: Binding(
      get: { invite.map { IdentifiedInvite(value: $0) } },
      set: { if $0 == nil { invite = nil } }
    )) { entry in
      if let origin = model.client?.pairing.origin {
        MiniPairInviteSheet(invite: entry.value, fallbackOrigin: origin)
      }
    }
    .confirmationDialog(
      "Revoke \(confirmRevoke?.name ?? "this device")?",
      isPresented: Binding(get: { confirmRevoke != nil }, set: { if !$0 { confirmRevoke = nil } }),
      titleVisibility: .visible,
      presenting: confirmRevoke
    ) { device in
      Button("Revoke", role: .destructive) { Task { await revoke(device) } }
      Button("Cancel", role: .cancel) {}
    } message: { device in
      Text("Blocks future requests from \(device.name). Downloaded videos already on that device stay until removed locally.")
    }
    .confirmationDialog(
      "Revoke all other devices?",
      isPresented: $confirmRevokeOthers,
      titleVisibility: .visible
    ) {
      Button("Revoke others", role: .destructive) { Task { await revokeOthers() } }
      Button("Cancel", role: .cancel) {}
    } message: {
      Text("Every other paired device must pair again. This device stays connected.")
    }
    .confirmationDialog(
      "Disconnect and delete downloads, saves and progress from this device?",
      isPresented: $confirmDisconnect,
      titleVisibility: .visible
    ) {
      Button("Disconnect", role: .destructive) { Task { await model.disconnect() } }
      Button("Cancel", role: .cancel) {}
    }
    .alert("Enable Auto 4K upgrades?", isPresented: $confirmAuto4K) {
      Button("Enable") {
        Task { await applyPicture { $0.auto4k = true } }
      }
      Button("Cancel", role: .cancel) {}
    } message: {
      Text("New downloads are upgraded to 3840×2160 HEVC when idle. Every device — including phones — must support HEVC.")
    }
  }

  private struct IdentifiedInvite: Identifiable {
    let value: MiniPairInvite
    var id: String { value.code }
  }

  // MARK: - Summary header card

  private func summaryCard(_ snap: MiniServerSnapshot) -> some View {
    let statusInfo: (text: String, icon: String, color: Color) = {
      if model.route == .disconnected {
        return ("Offline  ·  Check Tailscale", "wifi.slash", .orange)
      }
      if !snap.workerReady {
        return ("Waiting for Trakt", "exclamationmark.circle.fill", .orange)
      }
      if let dl = snap.primaryDownloading {
        if let pct = dl.progress?.percent {
          return ("Downloading \(dl.name) · \(pct)%", "arrow.down.circle.fill", .blue)
        }
        return ("Downloading \(dl.name)", "arrow.down.circle.fill", .blue)
      }
      if snap.retryCount > 0 {
        let label = snap.retryCount == 1 ? "1 item waiting to retry" : "\(snap.retryCount) items waiting to retry"
        return (label, "exclamationmark.circle.fill", .orange)
      }
      return ("Running  ·  Trakt & Tailscale OK", "checkmark.circle.fill", .mint)
    }()

    let limit = max(snap.limit, 1)
    let pinnedRatio = Double(snap.pinnedBytes ?? 0) / Double(limit)
    let cacheRatio = Double(snap.cacheBytes ?? snap.bytes) / Double(limit)
    let tvRatio = Double(snap.tvBytes ?? 0) / Double(limit)

    return VStack(alignment: .leading, spacing: 12) {
      HStack(spacing: 12) {
        Image(systemName: "macmini.fill")
          .font(.system(size: 26))
          .foregroundStyle(statusInfo.color)
          .frame(width: 34)
          .accessibilityHidden(true)
        VStack(alignment: .leading, spacing: 2) {
          Text("Mac mini").font(.title3.bold())
          Label(statusInfo.text, systemImage: statusInfo.icon)
            .font(.footnote.weight(.medium))
            .foregroundStyle(statusInfo.color)
            .lineLimit(1)
        }
        Spacer(minLength: 4)
        GlassIconButton("Refresh", symbol: "arrow.clockwise", size: 44) {
          Task { await refresh(showToast: true) }
        }
        .disabled(loading)
      }

      Divider().opacity(0.6)

      VStack(alignment: .leading, spacing: 7) {
        HStack(alignment: .firstTextBaseline, spacing: 4) {
          Text(DownloadSize.text(snap.bytes))
            .font(.subheadline.weight(.semibold)).monospacedDigit()
          Text("of \(DownloadSize.text(snap.limit))")
            .font(.subheadline).foregroundStyle(.secondary).monospacedDigit()
          Spacer()
          if let freeText = snap.freeText {
            Text(freeText).font(.caption).foregroundStyle(.secondary).monospacedDigit()
          }
        }
        GeometryReader { bar in
          ZStack(alignment: .leading) {
            Capsule().fill(.white.opacity(0.12))
            HStack(spacing: 2) {
              if pinnedRatio > 0 {
                Capsule().fill(Color.mint).frame(width: max(4, bar.size.width * min(1, pinnedRatio)))
              }
              if cacheRatio > 0 {
                Capsule().fill(Color.blue).frame(width: max(4, bar.size.width * min(1, cacheRatio)))
              }
              if tvRatio > 0 {
                Capsule().fill(Color.indigo.opacity(0.9)).frame(width: max(4, bar.size.width * min(1, tvRatio)))
              }
            }
          }
        }
        .frame(height: 6)
        if snap.pinnedBytes != nil || snap.tvBytes != nil {
          HStack(spacing: 12) {
            if let pinned = snap.pinnedBytes {
              legendDot(.mint, "Pinned \(DownloadSize.text(pinned))")
            }
            if let cache = snap.cacheBytes {
              legendDot(.blue, "Cache \(DownloadSize.text(cache))")
            }
            if let tv = snap.tvBytes, tv > 0 {
              legendDot(.indigo.opacity(0.9), "TV \(DownloadSize.text(tv))")
            }
          }
        }
      }

      Divider().opacity(0.6)

      HStack(spacing: 0) {
        statCell("Worker", model.route == .disconnected ? "Offline" : (snap.workerReady ? "Running" : "Paused"),
                 color: model.route == .disconnected || !snap.workerReady ? .orange : .mint)
        Divider().frame(height: 28).opacity(0.5)
        let queueLabel: String = {
          if snap.retryCount > 0 && snap.activeCount > 0 { return "\(snap.activeCount) dl · \(snap.retryCount) retry" }
          if snap.retryCount > 0 { return "\(snap.retryCount) retry" }
          if snap.activeCount > 0 { return "\(snap.activeCount) active" }
          return "Idle"
        }()
        statCell("Queue", queueLabel, color: snap.retryCount > 0 ? .orange : (snap.activeCount > 0 ? .blue : .primary))
        Divider().frame(height: 28).opacity(0.5)
        let count = snap.devicesCount ?? (devices.isEmpty ? nil : devices.count)
        statCell("Devices", count.map { "\($0) paired" } ?? "—", color: .primary)
      }
    }
    .padding(16)
    .panelSurface()
  }

  // MARK: - Activity tab (with live download progresses)

  private func activitySection(_ snap: MiniServerSnapshot) -> some View {
    VStack(alignment: .leading, spacing: 14) {
      if let firstRetry = retryItems.first {
        VStack(alignment: .leading, spacing: 11) {
          HStack(alignment: .top, spacing: 10) {
            Image(systemName: "clock.arrow.circlepath")
              .font(.title3).foregroundStyle(.orange)
            VStack(alignment: .leading, spacing: 3) {
              Text("\(firstRetry.name) · \(firstRetry.label) needs attention")
                .font(.subheadline.weight(.semibold))
              let reason = firstRetry.attempts.first?.message ?? "Waiting to retry automatically."
              if let retryAt = firstRetry.retryAt {
                let time = Date(timeIntervalSince1970: retryAt).formatted(date: .omitted, time: .shortened)
                Text("\(reason) Next try at \(time).")
                  .font(.footnote).foregroundStyle(.secondary)
              } else {
                Text(reason).font(.footnote).foregroundStyle(.secondary)
              }
            }
          }
          HStack(spacing: 10) {
            Button("Retry now", systemImage: "arrow.clockwise") {
              Task { await retry(firstRetry.id, name: firstRetry.name) }
            }
            .buttonStyle(.glassProminent)
            .tint(.white)
            .foregroundStyle(.black)
            .controlSize(.regular)
            .disabled(busyID == firstRetry.id)

            Button("Details") { selectedItem = firstRetry }
              .buttonStyle(.glass)
              .controlSize(.regular)
          }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.orange.opacity(0.12), in: .rect(cornerRadius: 22))
        .overlay {
          RoundedRectangle(cornerRadius: 22).strokeBorder(.orange.opacity(0.28), lineWidth: 1)
        }
      }

      HStack {
        Text("Cache queue").font(.headline)
        Spacer()
        Picker("Filter", selection: $filter) {
          ForEach(QueueFilter.allCases, id: \.self) { Text($0.rawValue).tag($0) }
        }
        .pickerStyle(.segmented)
        .frame(width: 196)
      }

      if filteredItems.isEmpty {
        ContentUnavailableView("No matching items", systemImage: "list.bullet")
          .frame(minHeight: 140)
          .panelSurface()
      } else {
        VStack(spacing: 0) {
          ForEach(Array(filteredItems.enumerated()), id: \.element.id) { idx, item in
            if idx > 0 { Divider().padding(.leading, 14) }
            queueRow(item)
          }
        }
        .panelSurface()
      }
    }
  }

  private func queueRow(_ item: MiniQueueItem) -> some View {
    Button {
      selectedItem = item
    } label: {
      VStack(alignment: .leading, spacing: 8) {
        HStack(spacing: 12) {
          VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 5) {
              Text(item.name).font(.body.weight(.semibold))
              if item.pinned == true {
                Image(systemName: "pin.fill")
                  .font(.caption2).foregroundStyle(.mint)
                  .accessibilityLabel("Pinned")
              }
            }
            let parts: [String] = [
              item.label,
              item.languageName,
              item.retryAt.map {
                "Retry \(Date(timeIntervalSince1970: $0).formatted(date: .omitted, time: .shortened))"
              },
              item.status == .ready ? item.bytes.map(DownloadSize.text) : nil,
            ].compactMap { $0 }
            Text(parts.joined(separator: "  ·  "))
              .font(.caption).foregroundStyle(.secondary).lineLimit(1)
          }
          Spacer(minLength: 6)
          Label(
            item.status == .downloading && item.progress?.percent != nil
              ? "\(item.progress!.percent!)%"
              : item.status.shortLabel,
            systemImage: item.status.icon
          )
          .font(.caption.weight(.semibold))
          .foregroundStyle(item.status.color)
          .monospacedDigit()
        }

        if item.status == .downloading {
          if let progress = item.progress {
            if let percent = progress.percent {
              ProgressView(value: Double(percent), total: 100)
                .tint(.blue)
            } else {
              ProgressView()
                .controlSize(.small)
                .tint(.blue)
            }
            if !progress.formattedDetail.isEmpty {
              Text(progress.formattedDetail)
                .font(.caption2.weight(.medium))
                .foregroundStyle(.secondary)
                .monospacedDigit()
            }
          } else {
            ProgressView()
              .controlSize(.small)
              .tint(.blue)
          }
        } else if item.status == .converting {
          HStack(spacing: 8) {
            ProgressView().controlSize(.small).tint(.blue)
            Text("Preparing playable copy…")
              .font(.caption2).foregroundStyle(.secondary)
          }
        }
      }
      .padding(.horizontal, 15)
      .padding(.vertical, 12)
      .contentShape(.rect)
    }
    .buttonStyle(.plain)
  }

  // MARK: - Devices tab

  private var devicesSection: some View {
    VStack(alignment: .leading, spacing: 14) {
      VStack(spacing: 0) {
        if devices.isEmpty {
          ProgressView().padding(20)
        } else {
          ForEach(Array(devices.enumerated()), id: \.element.id) { idx, device in
            if idx > 0 { Divider().padding(.leading, 50) }
            HStack(spacing: 12) {
              Image(systemName: device.current ? "iphone" : "iphone.gen3")
                .font(.title3)
                .foregroundStyle(device.current ? .mint : .secondary)
                .frame(width: 24)
              VStack(alignment: .leading, spacing: 2) {
                Text(device.name).font(.body.weight(.medium))
                Text(device.summary).font(.caption).foregroundStyle(.secondary).lineLimit(1)
              }
              Spacer(minLength: 8)
              if device.current {
                Text("This device").font(.caption.weight(.medium)).foregroundStyle(.mint)
              } else {
                Button("Revoke", role: .destructive) { confirmRevoke = device }
                  .font(.caption.weight(.semibold))
                  .buttonStyle(.glass)
              }
            }
            .padding(15)
          }
        }
      }
      .panelSurface()

      Button {
        Task { await createInvite() }
      } label: {
        Label("Pair a new device", systemImage: "qrcode")
          .font(.headline)
          .foregroundStyle(.black)
          .frame(maxWidth: .infinity, minHeight: 28)
      }
      .buttonStyle(.glassProminent)
      .tint(.white)
      .controlSize(.large)
      .buttonBorderShape(.capsule)

      Text("Shows a 10-minute QR code and pairing code right here — no Terminal or pair.command required.")
        .font(.footnote)
        .foregroundStyle(.secondary)
        .padding(.horizontal, 6)

      VStack(spacing: 0) {
        Button {
          Task {
            await model.refresh()
            await refresh(showToast: true)
          }
        } label: {
          HStack {
            Label("Check connection", systemImage: "lock.shield")
            Spacer()
            Image(systemName: "chevron.right").font(.caption.bold()).foregroundStyle(.secondary)
          }
          .padding(15).contentShape(.rect)
        }
        .buttonStyle(.plain)
        if devices.contains(where: { !$0.current }) {
          Divider().padding(.leading, 50)
          Button(role: .destructive) { confirmRevokeOthers = true } label: {
            HStack {
              Label("Revoke all other devices", systemImage: "person.2.slash")
              Spacer()
            }
            .padding(15).contentShape(.rect)
          }
          .buttonStyle(.plain)
        }
        Divider().padding(.leading, 50)
        Button(role: .destructive) { confirmDisconnect = true } label: {
          HStack {
            Label("Disconnect this device", systemImage: "iphone.slash")
            Spacer()
          }
          .padding(15).contentShape(.rect)
        }
        .buttonStyle(.plain)
      }
      .panelSurface()
    }
  }

  // MARK: - Settings tab

  private func settingsSection(_ snap: MiniServerSnapshot) -> some View {
    let picture = draftPicture ?? snap.picture
    return VStack(alignment: .leading, spacing: 14) {
      Text("Library & sync").font(.footnote.weight(.semibold)).foregroundStyle(.secondary).padding(.horizontal, 6)
      VStack(spacing: 0) {
        Button {
          Task { await triggerRefresh() }
        } label: {
          HStack {
            Label("Refresh library & cache plan", systemImage: "arrow.triangle.2.circlepath")
            Spacer()
            Text("Run").font(.subheadline.weight(.semibold)).foregroundStyle(.mint)
          }
          .padding(15).contentShape(.rect)
        }
        .buttonStyle(.plain)
        Divider().padding(.leading, 50)
        Button {
          dismiss()
          model.showSync = true
        } label: {
          HStack {
            Label("Trakt sync", systemImage: "checkmark.circle")
            Spacer()
            Text(model.syncStatus ?? "Up to date")
              .font(.subheadline)
              .foregroundStyle(model.syncStatus == nil ? Color.secondary : Color.orange)
            Image(systemName: "chevron.right").font(.caption.bold()).foregroundStyle(.secondary)
          }
          .padding(15).contentShape(.rect)
        }
        .buttonStyle(.plain)
        if model.shelves.capabilities?.contains("guide") == true {
          Divider().padding(.leading, 50)
          Button {
            dismiss()
            model.showGuide = true
          } label: {
            HStack {
              Label("TV & live guide", systemImage: "tv")
              Spacer()
              Image(systemName: "chevron.right").font(.caption.bold()).foregroundStyle(.secondary)
            }
            .padding(15).contentShape(.rect)
          }
          .buttonStyle(.plain)
        }
      }
      .panelSurface()

      if let picture {
        Text("Picture quality (new downloads)")
          .font(.footnote.weight(.semibold)).foregroundStyle(.secondary).padding(.horizontal, 6)
        VStack(spacing: 0) {
          Toggle(isOn: Binding(
            get: { picture.enabled },
            set: { value in Task { await applyPicture { $0.enabled = value } } }
          )) {
            VStack(alignment: .leading, spacing: 2) {
              Text("Prepare TV HEVC copy")
              Text("Better picture on LG TVs").font(.caption).foregroundStyle(.secondary)
            }
          }
          .tint(.green)
          .padding(15)
          Divider().padding(.leading, 15)
          Menu {
            ForEach([12, 20, 30, 40], id: \.self) { mbps in
              Button("\(mbps) Mbps") {
                Task { await applyPicture { $0.targetMbps = mbps } }
              }
            }
            Button("Remux only") {
              Task { await applyPicture { $0.targetMbps = nil } }
            }
          } label: {
            HStack {
              Text("Target bitrate").foregroundStyle(.primary)
              Spacer()
              Text(picture.targetMbps.map { "\($0) Mbps" } ?? "Remux only")
                .foregroundStyle(.secondary)
              Image(systemName: "chevron.up.chevron.down").font(.caption).foregroundStyle(.secondary)
            }
            .padding(15).contentShape(.rect)
          }
          Divider().padding(.leading, 15)
          Toggle(isOn: Binding(
            get: { picture.auto4k },
            set: { desired in
              if desired {
                confirmAuto4K = true
              } else {
                Task { await applyPicture { $0.auto4k = false } }
              }
            }
          )) {
            VStack(alignment: .leading, spacing: 2) {
              Text("Auto 4K upgrades")
              Text("Replaces SDR primaries with HEVC").font(.caption).foregroundStyle(.secondary)
            }
          }
          .tint(.green)
          .padding(15)
        }
        .panelSurface()
        Text("Applies to new downloads safely when playback is idle.")
          .font(.footnote).foregroundStyle(.secondary).padding(.horizontal, 6)
      }

      Text("Services").font(.footnote.weight(.semibold)).foregroundStyle(.secondary).padding(.horizontal, 6)
      VStack(spacing: 0) {
        serviceRow("Cache worker & Caddy", ok: model.route != .disconnected)
        Divider().padding(.leading, 15)
        serviceRow("Trakt", ok: snap.traktReady ?? snap.workerReady,
                   label: (snap.traktReady ?? snap.workerReady) ? "Connected" : "Waiting")
        Divider().padding(.leading, 15)
        serviceRow("Auto captions", ok: snap.captionsEnabled ?? false,
                   label: (snap.captionsEnabled ?? false) ? "Ready" : "Off")
        Divider().padding(.leading, 15)
        serviceRow("Tailscale Serve", ok: snap.tailscale ?? true, label: "Private")
      }
      .panelSurface()
    }
  }

  private func serviceRow(_ name: String, ok: Bool, label: String? = nil) -> some View {
    HStack {
      Text(name)
      Spacer()
      Label(label ?? (ok ? "Healthy" : "Unavailable"),
            systemImage: ok ? "checkmark.circle.fill" : "exclamationmark.circle")
        .font(.subheadline.weight(.medium))
        .foregroundStyle(ok ? Color.mint : Color.orange)
    }
    .padding(15)
  }

  private func legendDot(_ color: Color, _ text: String) -> some View {
    HStack(spacing: 5) {
      Circle().fill(color).frame(width: 7, height: 7)
      Text(text).font(.caption2).foregroundStyle(.secondary).monospacedDigit()
    }
  }

  private func statCell(_ label: String, _ value: String, color: Color) -> some View {
    VStack(alignment: .leading, spacing: 2) {
      Text(label).font(.caption2).foregroundStyle(.secondary)
      Text(value).font(.subheadline.weight(.semibold)).foregroundStyle(color).monospacedDigit()
        .lineLimit(1)
    }
    .frame(maxWidth: .infinity, alignment: .leading)
    .padding(.horizontal, 10)
  }

  // MARK: - Actions

  @MainActor private func pollLoop() async {
    while !Task.isCancelled {
      await refresh()
      let delay = (snapshot?.activeCount ?? 0) > 0 ? 2 : 10
      do { try await Task.sleep(for: .seconds(delay)) } catch { break }
    }
  }

  @MainActor private func refresh(showToast: Bool = false) async {
    guard let client = model.client, !loading else { return }
    loading = true
    defer { loading = false }
    do {
      let fresh = try await client.serverSnapshot()
      snapshot = fresh
      draftPicture = fresh.picture
      unavailable = false
      if showToast { setFeedback("Status updated") }
    } catch HubError.unavailable {
      unavailable = true
    } catch {
      if snapshot == nil { unavailable = true }
    }
  }

  @MainActor private func loadDevices() async {
    guard let client = model.client else { return }
    if let list = try? await client.pairedDevices() {
      devices = list
    }
  }

  @MainActor private func retry(_ id: String, name: String) async {
    guard let client = model.client else { return }
    busyID = id
    defer { busyID = nil }
    let ok = (try? await client.retryServerItem(id)) ?? false
    setFeedback(ok ? "Retry queued for \(name)" : "Item is no longer waiting to retry")
    await refresh()
  }

  @MainActor private func remove(_ item: MiniQueueItem) async {
    guard let client = model.client else { return }
    busyID = item.id
    defer { busyID = nil }
    do {
      let freed = try await client.removeServerItem(item.id)
      selectedItem = nil
      setFeedback("Removed \(item.name) · freed \(DownloadSize.text(freed))")
      await refresh()
      await model.refresh()
    } catch {
      setFeedback("Couldn’t remove \(item.name) right now")
    }
  }

  @MainActor private func togglePin(_ item: MiniQueueItem, pinned: Bool) async {
    guard let client = model.client else { return }
    do {
      try await client.setPinned(item.id, pinned: pinned)
      setFeedback(pinned ? "Pinned \(item.name)" : "Unpinned \(item.name)")
      await refresh()
    } catch {
      setFeedback("Couldn’t update pin for \(item.name)")
    }
  }

  @MainActor private func triggerRefresh() async {
    guard let client = model.client else { return }
    do {
      try await client.refreshServerLibrary()
      setFeedback("Library refresh started on Mini")
      await model.refresh()
      await refresh()
    } catch {
      setFeedback("Couldn’t start refresh")
    }
  }

  @MainActor private func applyPicture(_ mutate: (inout MiniPictureSettings) -> Void) async {
    guard let client = model.client, var current = draftPicture ?? snapshot?.picture else { return }
    mutate(&current)
    do {
      let saved = try await client.updatePictureSettings(current)
      draftPicture = saved
      setFeedback("Picture settings saved")
      await refresh()
    } catch {
      setFeedback("Couldn’t save picture settings")
    }
  }

  @MainActor private func createInvite() async {
    guard let client = model.client else { return }
    do {
      invite = try await client.issuePairInvite()
    } catch {
      setFeedback("Couldn’t create a pairing code")
    }
  }

  @MainActor private func revoke(_ device: PairedDevice) async {
    guard let client = model.client else { return }
    do {
      try await client.revokeDevice(device.id)
      setFeedback("\(device.name) revoked")
      await loadDevices()
      await refresh()
    } catch {
      setFeedback("Couldn’t revoke \(device.name)")
    }
  }

  @MainActor private func revokeOthers() async {
    guard let client = model.client else { return }
    do {
      try await client.revokeOtherDevices()
      setFeedback("Other devices revoked")
      await loadDevices()
      await refresh()
    } catch {
      setFeedback("Couldn’t revoke other devices")
    }
  }

  @MainActor private func setFeedback(_ text: String) {
    withAnimation { feedback = text }
  }
}

// MARK: - Item Detail Sheet

private struct MiniItemDetailSheet: View {
  @Environment(\.dismiss) private var dismiss
  let item: MiniQueueItem
  let onTogglePin: (Bool) async -> Void
  let onRetry: () async -> Void
  let onRemove: () async -> Void
  @State private var pinned: Bool
  @State private var confirmDelete = false

  init(
    item: MiniQueueItem,
    onTogglePin: @escaping (Bool) async -> Void,
    onRetry: @escaping () async -> Void,
    onRemove: @escaping () async -> Void
  ) {
    self.item = item
    self.onTogglePin = onTogglePin
    self.onRetry = onRetry
    self.onRemove = onRemove
    _pinned = State(initialValue: item.pinned ?? false)
  }

  var body: some View {
    VStack(spacing: 0) {
      HStack(spacing: 10) {
        VStack(alignment: .leading, spacing: 2) {
          Text(item.name).font(.title2.bold())
          Text("\(item.label)  ·  \(item.status.rawValue)")
            .font(.footnote).foregroundStyle(.secondary)
        }
        Spacer()
        GlassIconButton("Done", symbol: "checkmark", size: 44) { dismiss() }
      }
      .padding(.horizontal, 22)
      .padding(.top, 24)
      .padding(.bottom, 16)

      ScrollView {
        VStack(alignment: .leading, spacing: 16) {
          if item.status == .downloading, let progress = item.progress {
            VStack(alignment: .leading, spacing: 8) {
              HStack {
                Text("Downloading").font(.subheadline.weight(.semibold))
                Spacer()
                if let percent = progress.percent {
                  Text("\(percent)%").font(.subheadline.weight(.semibold)).foregroundStyle(.blue)
                    .monospacedDigit()
                }
              }
              if let percent = progress.percent {
                ProgressView(value: Double(percent), total: 100).tint(.blue)
              } else {
                ProgressView().tint(.blue)
              }
              if !progress.formattedDetail.isEmpty {
                Text(progress.formattedDetail).font(.caption).foregroundStyle(.secondary)
                  .monospacedDigit()
              }
            }
            .padding(16)
            .panelSurface()
          }

          VStack(spacing: 0) {
            Toggle(isOn: Binding(
              get: { pinned },
              set: { desired in
                pinned = desired
                Task { await onTogglePin(desired) }
              }
            )) {
              Label("Keep on Mini", systemImage: "macmini")
            }
            .tint(.green)
            .padding(16)
            if let language = item.languageName {
              Divider().padding(.leading, 50)
              HStack {
                Label("Required audio & captions", systemImage: "captions.bubble")
                Spacer()
                Text(language).foregroundStyle(.secondary)
              }
              .padding(16)
            }
          }
          .panelSurface()

          HStack(spacing: 10) {
            if item.canRetry {
              Button("Retry now", systemImage: "arrow.clockwise") {
                Task {
                  await onRetry()
                  dismiss()
                }
              }
              .buttonStyle(.glassProminent)
              .tint(.white)
              .foregroundStyle(.black)
              .controlSize(.large)
              .buttonBorderShape(.capsule)
              .frame(maxWidth: .infinity)
            }
            if item.hasStoredCopy && !item.isActive {
              Button("Remove (\(DownloadSize.text(item.bytes ?? 0)))", role: .destructive) {
                confirmDelete = true
              }
              .buttonStyle(.glass)
              .controlSize(.large)
              .buttonBorderShape(.capsule)
              .frame(maxWidth: .infinity)
            }
          }

          if item.hasStoredCopy && !item.isActive {
            Text("Removing frees \(DownloadSize.text(item.bytes ?? 0)) on the Mini. Your Trakt Watchlist, play history, and iPhone downloads stay intact.")
              .font(.footnote).foregroundStyle(.secondary).padding(.horizontal, 4)
          }

          Text("Attempt history").font(.headline).padding(.horizontal, 4)
          VStack(alignment: .leading, spacing: 0) {
            if item.attempts.isEmpty {
              Text("No attempts recorded.").font(.subheadline).foregroundStyle(.secondary).padding(15)
            } else {
              ForEach(Array(item.attempts.enumerated()), id: \.offset) { idx, attempt in
                if idx > 0 { Divider().padding(.leading, 38) }
                HStack(alignment: .top, spacing: 12) {
                  Circle().fill(idx == 0 && item.canRetry ? Color.orange : Color.secondary)
                    .frame(width: 8, height: 8).padding(.top, 6)
                  VStack(alignment: .leading, spacing: 2) {
                    Text(attempt.message).font(.subheadline)
                    Text(attempt.date, format: .dateTime.month(.abbreviated).day().hour().minute())
                      .font(.caption).foregroundStyle(.secondary)
                  }
                  Spacer()
                }
                .padding(15)
              }
            }
          }
          .panelSurface()
        }
        .padding(.horizontal, 22)
        .padding(.bottom, 26)
      }
    }
    #if os(macOS)
    .frame(minWidth: 440, minHeight: 480)
    #else
    .presentationDetents([.height(580), .large])
    .presentationDragIndicator(.visible)
    #endif
    .confirmationDialog(
      "Remove \(item.name) from Mini? Frees \(DownloadSize.text(item.bytes ?? 0)). Your Trakt history and iPhone copy stay safe.",
      isPresented: $confirmDelete,
      titleVisibility: .visible
    ) {
      Button("Remove from Mini", role: .destructive) { Task { await onRemove() } }
      Button("Cancel", role: .cancel) {}
    }
  }
}

// MARK: - Pair New Device Sheet (single Done checkmark, no truncated text)

private struct MiniPairInviteSheet: View {
  @Environment(\.dismiss) private var dismiss
  let invite: MiniPairInvite
  let fallbackOrigin: URL

  var body: some View {
    VStack(spacing: 16) {
      HStack {
        Text("Pair a new device").font(.title2.bold())
        Spacer()
        GlassIconButton("Done", symbol: "checkmark", size: 44) { dismiss() }
      }
      .padding(.top, 22)

      Text("Scan with TV Hub on another iPhone or iPad, or enter these details manually.")
        .font(.subheadline)
        .foregroundStyle(.secondary)
        .multilineTextAlignment(.center)
        .fixedSize(horizontal: false, vertical: true)

      if let qr = invite.qrImage(fallbackOrigin: fallbackOrigin) {
        Image(decorative: qr, scale: 1)
          .resizable()
          .interpolation(.none)
          .frame(width: 210, height: 210)
          .clipShape(.rect(cornerRadius: 16))
      }

      VStack(spacing: 6) {
        Text(invite.formattedCode)
          .font(.title3.monospaced().bold())
          .textSelection(.enabled)
        Text(verbatim: invite.origin ?? fallbackOrigin.absoluteString)
          .font(.footnote)
          .foregroundStyle(.secondary)
          .textSelection(.enabled)
        Text("Expires at \(Date(timeIntervalSince1970: invite.expires).formatted(date: .omitted, time: .shortened))  ·  Single use")
          .font(.caption)
          .foregroundStyle(.mint)
      }
      .padding(16)
      .frame(maxWidth: .infinity)
      .panelSurface()

      Spacer(minLength: 0)
    }
    .padding(.horizontal, 22)
    .padding(.bottom, 22)
    #if os(macOS)
    .frame(minWidth: 380, minHeight: 460)
    #else
    .presentationDetents([.height(490), .large])
    .presentationDragIndicator(.visible)
    #endif
  }
}
