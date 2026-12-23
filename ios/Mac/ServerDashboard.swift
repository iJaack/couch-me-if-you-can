import SwiftUI

struct CacheHealthSnapshot: Decodable, Sendable {
  let status: String
  let code: String?
  let message: String?
  let freeBytes: Int64?
  let reserveBytes: Int64?

  var degraded: Bool { status == "degraded" }
}

struct CacheDashboardSnapshot: Decodable, Sendable {
  let bytes: Int64
  let limit: Int64
  let workerReady: Bool
  let health: CacheHealthSnapshot?
  let items: [CacheQueueItem]

  var usage: String {
    let used = ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
    let capacity = ByteCountFormatter.string(fromByteCount: limit, countStyle: .file)
    return "\(used) of \(capacity)"
  }

  var freeDisk: String {
    guard let freeBytes = health?.freeBytes else { return "—" }
    let free = ByteCountFormatter.string(fromByteCount: freeBytes, countStyle: .file)
    guard let reserveBytes = health?.reserveBytes else { return free }
    let reserve = ByteCountFormatter.string(fromByteCount: reserveBytes, countStyle: .file)
    return "\(free) (\(reserve) floor)"
  }
}

struct CacheQueueItem: Decodable, Identifiable, Sendable {
  enum Status: String, Decodable, Sendable {
    case downloading = "Downloading", converting = "Converting", retry = "Retry scheduled"
    case ready = "Ready", queued = "Queued"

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
  let detail: String?
  let prioritized: Bool?
  let canPrioritize: Bool?
  let attempts: [Attempt]

  var label: String {
    guard let season, let episode else { return "Film" }
    return "S\(season)E\(episode)"
  }

  var languageName: String? {
    guard let language else { return nil }
    if language == "original" { return "Original" }
    return Locale.current.localizedString(forLanguageCode: language) ?? language
  }
}

struct ServerDashboard: View {
  private enum Filter: String, CaseIterable {
    case all = "All", active = "In progress", ready = "Ready"

    func shows(_ item: CacheQueueItem) -> Bool {
      switch self {
      case .all: true
      case .active: item.status != .ready
      case .ready: item.status == .ready
      }
    }
  }

  @State private var snapshot: CacheDashboardSnapshot?
  @State private var route: MacHost.Status?
  @State private var filter = Filter.all
  @State private var selection: String?
  @State private var refreshFailed = false
  @State private var refreshing = false
  @State private var retrying = false
  @State private var retryFeedback: [String: String] = [:]

  private var items: [CacheQueueItem] { snapshot?.items.filter(filter.shows) ?? [] }

  var body: some View {
    VStack(alignment: .leading, spacing: 18) {
      HStack(spacing: 10) {
        Image(systemName: "macmini.fill")
          .font(.system(size: 24)).foregroundStyle(.secondary)
          .accessibilityHidden(true)
        VStack(alignment: .leading, spacing: 3) {
          Text("Mac mini").font(.title2.bold())
          Text("Shared media cache").font(.caption).foregroundStyle(.secondary)
        }
        Spacer()
        if refreshFailed {
          Label("Cache unavailable", systemImage: "exclamationmark.circle")
            .foregroundStyle(.orange)
        } else if snapshot != nil {
          Label("Running", systemImage: "checkmark.circle.fill")
            .foregroundStyle(.mint)
        }
        Button("Refresh", systemImage: "arrow.clockwise") {
          Task { await refresh(checkConnection: true) }
        }
        .labelStyle(.iconOnly)
        .help("Refresh cache status")
        .disabled(refreshing || retrying)
      }

      HStack(spacing: 12) {
        let worker = refreshFailed ? "Unavailable" : snapshot.map {
          $0.workerReady ? "Running" : "Waiting for Trakt"
        } ?? "Checking…"
        let lowDisk = snapshot?.health?.code == "low_disk"
        metric("Cache worker", worker, icon: "gearshape.2")
        metric("Media cache", snapshot?.usage ?? "—", icon: "internaldrive")
        metric("Free disk", snapshot?.freeDisk ?? "—", icon: "externaldrive", tint: lowDisk ? .orange : nil)
        metric("Private connection", route.map { $0.origin == nil ? "Unavailable" : "Tailscale" } ?? "Checking…",
               icon: "lock.shield")
      }

      if let health = snapshot?.health, health.degraded, let message = health.message {
        Label(message, systemImage: "exclamationmark.triangle.fill")
          .font(.callout)
          .foregroundStyle(.orange)
      }

      if refreshFailed {
        Text(snapshot == nil ? "The cache worker didn’t respond. Try Refresh."
             : "Showing the last update. Retry is available when the cache worker reconnects.")
          .font(.callout).foregroundStyle(.secondary)
      }

      queue
    }
    .padding(22)
    .frame(minWidth: 740, minHeight: 545)
    .onChange(of: filter) { reconcileSelection() }
    .task { route = await MacHost.status() }
    .task {
      while !Task.isCancelled {
        await refresh()
        do { try await Task.sleep(for: .seconds(5)) }
        catch { break }
      }
    }
  }

  private var queue: some View {
    HStack(alignment: .top, spacing: 0) {
      VStack(alignment: .leading, spacing: 12) {
        Text("Cache queue").font(.headline)
        Picker("Filter queue", selection: $filter) {
          ForEach(Filter.allCases, id: \.self) { Text($0.rawValue).tag($0) }
        }
        .labelsHidden()
        .pickerStyle(.segmented)

        if snapshot == nil && !refreshFailed {
          ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if items.isEmpty {
          ContentUnavailableView(refreshFailed ? "Cache unavailable" : "No matching items",
                                 systemImage: "list.bullet")
        } else {
          List(items, selection: $selection) { item in
            row(item)
              .tag(item.id)
              .listRowSeparator(.hidden)
          }
          .listStyle(.inset)
          .scrollContentBackground(.hidden)
        }
      }
      .padding(14)
      .frame(minWidth: 350, maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)

      Divider()

      ScrollView {
        if let item = items.first(where: { $0.id == selection }) {
          details(item)
        } else {
          ContentUnavailableView("Select an item", systemImage: "list.bullet")
            .frame(maxWidth: .infinity)
        }
      }
      .frame(minWidth: 300, idealWidth: 325, maxWidth: 340)
    }
    .background(.quaternary.opacity(0.35), in: .rect(cornerRadius: 12))
    .overlay {
      RoundedRectangle(cornerRadius: 12)
        .strokeBorder(.quaternary.opacity(0.5))
        .allowsHitTesting(false)
    }
  }

  @MainActor private func reconcileSelection() {
    if !items.contains(where: { $0.id == selection }) {
      selection = items.first?.id
    }
  }

  @MainActor private func refresh(checkConnection: Bool = false) async {
    guard !refreshing, !retrying else { return }
    refreshing = true
    defer { refreshing = false }
    if checkConnection { route = await MacHost.status() }
    do {
      snapshot = try await MacHost.cacheDashboard()
      refreshFailed = false
      reconcileSelection()
    } catch {
      refreshFailed = true
    }
  }

  @MainActor private func retry(_ item: CacheQueueItem) async {
    guard item.canRetry, !retrying, !refreshing, !refreshFailed else { return }
    retrying = true
    defer { retrying = false }
    do {
      let accepted = try await MacHost.retryCacheItem(item.id)
      retryFeedback[item.id] = accepted ? "Retry queued" : "This item is no longer waiting to retry."
    } catch {
      retryFeedback[item.id] = "Couldn’t confirm the retry. Check the attempt history."
    }
    retrying = false
    await refresh()
  }

  @MainActor private func prioritize(_ item: CacheQueueItem) async {
    guard item.canPrioritize == true, !retrying, !refreshing, !refreshFailed else { return }
    retrying = true
    defer { retrying = false }
    do {
      let accepted = try await MacHost.prioritizeCacheItem(item.id)
      retryFeedback[item.id] = accepted ? "Prioritized — moving to front" : "This item can’t be prioritized right now."
    } catch {
      retryFeedback[item.id] = "Couldn’t confirm prioritization. Check the queue."
    }
    retrying = false
    await refresh()
  }

  private func metric(_ name: String, _ value: String, icon: String, tint: Color? = nil) -> some View {
    HStack(spacing: 10) {
      Image(systemName: icon)
        .font(.system(size: 17)).foregroundStyle(tint ?? .secondary).frame(width: 24)
        .accessibilityHidden(true)
      VStack(alignment: .leading, spacing: 4) {
        Text(name).font(.caption).foregroundStyle(.secondary)
        Text(value).font(.callout.weight(.semibold)).foregroundStyle(tint ?? .primary)
      }
      Spacer(minLength: 0)
    }
    .padding(12)
    .frame(maxWidth: .infinity, alignment: .leading)
    .background(.quaternary.opacity(0.55), in: .rect(cornerRadius: 10))
    .accessibilityElement(children: .combine)
  }

  private func badge(_ status: CacheQueueItem.Status) -> some View {
    Label(status.rawValue, systemImage: status.icon)
      .font(.caption.weight(.medium))
      .foregroundStyle(status.color)
  }

  private func row(_ item: CacheQueueItem) -> some View {
    HStack(spacing: 8) {
      VStack(alignment: .leading, spacing: 4) {
        Text(item.name).font(.callout.weight(.medium))
        Text(item.label).font(.caption).foregroundStyle(.secondary)
      }
      .frame(maxWidth: .infinity, alignment: .leading)
      badge(item.status)
    }
    .padding(.vertical, 7)
    .contentShape(Rectangle())
    .accessibilityElement(children: .combine)
  }

  private func details(_ item: CacheQueueItem) -> some View {
    VStack(alignment: .leading, spacing: 13) {
      VStack(alignment: .leading, spacing: 5) {
        Text(item.label).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
        Text(item.name).font(.title3.bold())
        badge(item.status)
      }

      if let detail = item.detail, !detail.isEmpty {
        Text(detail).foregroundStyle(.secondary)
      } else if item.retryAt != nil, let latest = item.attempts.first {
        Text(latest.message).foregroundStyle(.secondary)
      }
      if let retryAt = item.retryAt {
        LabeledContent("Next attempt") {
          Text(Date(timeIntervalSince1970: retryAt), format: .dateTime.month(.abbreviated).day().hour().minute())
        }
      }
      if let language = item.languageName {
        LabeledContent("Required audio", value: language)
        if item.language != "original" { LabeledContent("Required captions", value: language) }
      }
      if item.prioritized == true {
        Label("Prioritized — moving to front", systemImage: "arrow.up.circle.fill")
          .foregroundStyle(.mint)
      }
      if let message = retryFeedback[item.id] {
        let ok = message == "Retry queued" || message == "Prioritized — moving to front"
        Label(message, systemImage: ok ? "checkmark.circle" : "info.circle")
          .foregroundStyle(ok ? Color.mint : Color.secondary)
      }
      if item.canPrioritize == true {
        Button("Prioritize now", systemImage: "arrow.up.circle") { Task { await prioritize(item) } }
          .buttonStyle(.borderedProminent)
          .tint(.blue)
          .disabled(retrying || refreshing || refreshFailed)
      }
      if item.canRetry {
        Button("Retry now", systemImage: "arrow.clockwise") { Task { await retry(item) } }
          .buttonStyle(.borderedProminent)
          .tint(.blue)
          .disabled(retrying || refreshing || refreshFailed)
      }

      Divider()
      Text("Attempt history").font(.headline)
      if item.attempts.isEmpty {
        Text("No attempts recorded.").foregroundStyle(.secondary)
      } else {
        ForEach(item.attempts, id: \.self) { attempt in
          VStack(alignment: .leading, spacing: 2) {
            Text(attempt.message)
            Text(attempt.date, format: .dateTime.month(.abbreviated).day().hour().minute())
              .font(.caption).foregroundStyle(.secondary)
          }
          .accessibilityElement(children: .combine)
        }
      }
    }
    .font(.callout)
    .padding(16)
    .frame(maxWidth: .infinity, alignment: .leading)
  }
}
