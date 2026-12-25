import Foundation
import Network
import Observation

enum DownloadPath: Equatable, Sendable {
  case offline, wifi, cellular, limited

  static func classify(connected: Bool, wifi: Bool, cellular: Bool, limited: Bool) -> Self {
    guard connected else { return .offline }
    if limited { return cellular && !wifi ? .cellular : .limited }
    if wifi { return .wifi }
    return cellular ? .cellular : .limited
  }

  init(_ path: NWPath) {
    self = Self.classify(
      connected: path.status == .satisfied,
      wifi: path.usesInterfaceType(.wifi) || path.usesInterfaceType(.wiredEthernet),
      cellular: path.usesInterfaceType(.cellular),
      limited: path.isExpensive || path.isConstrained)
  }
}

struct Transfer {
  enum Phase: Equatable {
    case checking, receiving, verifying, paused, offline, waiting
    case failed(HubError)
  }
  let title: Title
  var phase: Phase = .checking
  var total: Int64 = 0
  var received: Int64 = 0
  var allowCellular = false
  var restarted = false
  var attempt = UUID()
  var requested = Date()
  var percent: Int { total > 0 ? min(99, Int(Double(received) / Double(total) * 100)) : 0 }
  var status: String {
    switch phase {
    case .checking: "Checking the Mini"
    case .receiving: restarted ? "Restarted" : "Downloading"
    case .verifying: "Verifying download"
    case .paused: "Paused"
    case .offline: "No connection"
    case .waiting: "Waiting for Wi-Fi"
    case .failed(let issue): issue.title
    }
  }
}

enum DownloadPanel: Equatable {
  case library
  case manage(Title)
  case remove(Title)
  case streamIssue(Title, HubError)
}

@MainActor @Observable
final class Downloads {
  private(set) var path: DownloadPath = .limited
  private(set) var files = [String: OfflineFile]()
  private(set) var jobs = [String: Transfer]()
  private(set) var damaged = Set<String>()
  private(set) var missing = Set<String>()
  private(set) var sizes = [String: Int64]()
  var panel: DownloadPanel?
  var storageError: HubError?

  @ObservationIgnored private let base: URL
  @ObservationIgnored private var client: Companion?
  @ObservationIgnored private var store: OfflineStore?
  @ObservationIgnored private var tasks = [String: Task<Void, Never>]()
  @ObservationIgnored private var monitor: NWPathMonitor?

  init(
    base: URL = URL.applicationSupportDirectory.appending(path: "TVHubDownloads"),
    watch: Bool = true
  ) {
    self.base = base
    guard watch else { return }
    #if DEBUG && targetEnvironment(simulator)
      if let network = ProcessInfo.processInfo.environment["TVHUB_TEST_PATH"] {
        switch network {
        case "off": path = .offline
        case "cellular": path = .cellular
        case "wifi", "both": path = .wifi
        default: path = .limited
        }
        return
      }
    #endif
    let listener = NWPathMonitor()
    listener.pathUpdateHandler = { [weak self] value in
      let path = DownloadPath(value)
      Task { @MainActor in self?.update(path) }
    }
    listener.start(queue: DispatchQueue(label: "TVHub.connectivity"))
    monitor = listener
  }

  isolated deinit {
    monitor?.cancel()
    for task in tasks.values { task.cancel() }
  }

  func attach(_ companion: Companion) {
    if client?.pairing == companion.pairing && client?.viewer == companion.viewer { return }
    let sameMini = client?.pairing.origin == companion.pairing.origin && client?.viewer == companion.viewer
    stopTasks()
    client = companion
    if sameMini {
      for key in jobs.keys {
        jobs[key]?.phase = .paused
        jobs[key]?.allowCellular = false
      }
      return
    }
    let origin = companion.pairing.origin
    let disk = OfflineStore(base: base, origin: companion.viewer == "jaack" ? origin : origin.appending(path: "alexa"))
    store = disk
    files = [:]
    jobs = [:]
    damaged = []
    missing = []
    sizes = [:]
    storageError = nil
    do {
      files = try disk.restore()
      for file in files.values where !OfflineFile.hasSize(disk.movie(file.title), file.size) {
        damaged.insert(file.title.id)
      }
      if let data = try? Data(contentsOf: disk.pending),
        let pending = try? JSONDecoder().decode([Title].self, from: data)
      {
        for title in pending where title.hasMediaID && files[title.id] == nil {
          jobs[title.id] = Transfer(title: title, phase: .paused, restarted: true)
        }
      }
    } catch { storageError = .storage }
  }

  func stopTasks() {
    for task in tasks.values { task.cancel() }
    tasks.removeAll()
  }

  func erase() throws {
    stopTasks()
    try store?.clear()
    if let client {
      let origin = client.pairing.origin
      let other = client.viewer == "jaack" ? origin.appending(path: "alexa") : origin
      try OfflineStore(base: base, origin: other).clear()
    }
    jobs = [:]
    files = [:]
    sizes = [:]
    missing = []
    damaged = []
    panel = nil
    storageError = nil
    client = nil
    store = nil
  }

  var available: [Title] {
    files.values.filter { !damaged.contains($0.title.id) }
      .sorted { $0.saved > $1.saved }.map(\.title)
  }

  var titles: [Title] {
    (available + jobs.values.map(\.title).sorted { $0.name < $1.name }
      + files.values.map(\.title).sorted { $0.name < $1.name }).unique
  }

  func ready(_ title: Title) -> Bool {
    files[title.id] != nil && !damaged.contains(title.id)
  }

  func localURL(_ title: Title) -> URL? {
    guard let store, let file = files[title.id], ready(title) else { return nil }
    let url = store.movie(title)
    guard OfflineFile.hasSize(url, file.size) else {
      markDamaged(title)
      return nil
    }
    return url
  }

  func markDamaged(_ title: Title) {
    if files[title.id] != nil { damaged.insert(title.id) }
  }

  func unavailable(_ title: Title) {
    missing.insert(title.id)
    sizes[title.id] = nil
  }

  func reconcile(_ titles: [Title], previous: [Title]) {
    let hadSource = Set(previous.filter(\.ready).map(\.id)).union(files.keys).union(jobs.keys)
    for title in titles {
      if title.ready {
        missing.remove(title.id)
      } else if hadSource.contains(title.id) {
        unavailable(title)
      }
    }
  }

  func update(_ new: DownloadPath) {
    guard path != new else { return }
    path = new
    for (id, job) in jobs {
      switch job.phase {
      case .paused, .failed, .verifying: continue
      case .waiting, .offline:
        if path == .offline {
          jobs[id]?.phase = .offline
        } else if path == .wifi || job.allowCellular {
          start(job.title, cellular: job.allowCellular)
        } else if job.phase == .offline {
          start(job.title)
        }
      case .checking, .receiving:
        if path == .offline {
          halt(id, as: .offline)
        } else if job.phase == .receiving && path != .wifi && !job.allowCellular {
          halt(id, as: .waiting)
          if panel == nil { panel = .manage(job.title) }
        }
      }
    }
  }

  private func halt(_ id: String, as phase: Transfer.Phase) {
    tasks.removeValue(forKey: id)?.cancel()
    jobs[id]?.attempt = UUID()
    jobs[id]?.phase = phase
  }

  func pause(_ title: Title) { halt(title.id, as: .paused) }

  func cancel(_ title: Title) {
    tasks.removeValue(forKey: title.id)?.cancel()
    jobs[title.id] = nil
    savePending()
  }

  private func savePending() {
    do { try store?.savePending(jobs.values.map(\.title)) } catch {
      storageError = HubError.connection(error)
    }
  }

  func remove(_ title: Title) {
    do {
      try store?.remove(title)
      cancel(title)
      damaged.remove(title.id)
      files[title.id] = nil
      panel = nil
    } catch { storageError = .storage }
  }

  /// Clears a copy or transfer that was asked for before the title was watched.
  /// A later download is a deliberate rewatch and stays.
  func removeWatched(_ title: Title, at watched: Double) {
    guard let asked = files[title.id].map({ $0.requested ?? $0.saved }) ?? jobs[title.id]?.requested,
      // Trakt drops the seconds from a play's time.
      watched >= (asked.timeIntervalSince1970 / 60).rounded(.down) * 60
    else { return }
    // A failure leaves the copy in place for the next sync.
    do { try store?.remove(title) } catch { return }
    cancel(title)
    damaged.remove(title.id)
    files[title.id] = nil
    switch panel {
    case .manage(title), .remove(title), .streamIssue(title, _): panel = nil
    default: break
    }
  }

  func start(_ title: Title, cellular: Bool = false) {
    let id = title.id
    guard let client, let store, !ready(title), title.ready, title.hasMediaID else { return }
    if missing.contains(id) {
      panel = .streamIssue(title, .unavailable)
      return
    }
    let old = jobs[id]
    tasks[id]?.cancel()
    let job = Transfer(
      title: title, phase: path == .offline ? .offline : .checking,
      total: sizes[id] ?? 0, allowCellular: cellular,
      restarted: old?.restarted == true || (old?.received ?? 0) > 0,
      requested: old?.requested ?? Date())
    jobs[id] = job
    savePending()
    if path == .offline {
      panel = .manage(title)
      return
    }
    let attempt = job.attempt
    tasks[id] = Task {
      defer { if jobs[id]?.attempt == attempt { tasks[id] = nil } }
      do {
        try Task.checkCancellation()
        let stage = try store.stage()
        defer { try? FileManager.default.removeItem(at: stage) }
        let movie = stage.appending(path: "video.mp4")
        try await client.fetchMovie(title, cellular: cellular, destination: movie) {
          [self] size in
          try await self.prepare(id, attempt: attempt, size: size, store: store)
        } progress: { [self] count in
          Task { @MainActor in
            guard self.jobs[id]?.attempt == attempt, self.jobs[id]?.phase == .receiving
            else { return }
            self.jobs[id]?.received = count
          }
        }
        try Task.checkCancellation()
        guard let current = jobs[id], current.attempt == attempt else { return }
        jobs[id]?.phase = .verifying
        let hash: Data
        do { hash = try await OfflineFile.inspect(movie, size: current.total) } catch {
          throw HubError.changed
        }
        try Task.checkCancellation()
        guard jobs[id]?.attempt == attempt else { return }
        // Caption availability never changes the validity of the movie itself.
        for code in Set(title.captions ?? []).intersection(Caption.languages.map(\.code)) {
          if let file = try? await client.captions(title, language: code) {
            try? Data(file.utf8).write(
              to: stage.appending(path: "video." + code + ".vtt"), options: .atomic)
          }
          try Task.checkCancellation()
          guard jobs[id]?.attempt == attempt else { return }
        }
        let record = OfflineFile(
          title: title, size: current.total, hash: hash, saved: Date(),
          requested: current.requested)
        try store.publish(record, from: stage)
        damaged.remove(id)
        files[id] = record
        jobs[id] = nil
        tasks[id] = nil
        savePending()
        if panel == .manage(title) { panel = nil }
      } catch {
        guard jobs[id]?.attempt == attempt, !Task.isCancelled, !(error is CancellationError)
        else { return }
        let problem = HubError.connection(error)
        if problem == .unavailable { unavailable(title) }
        if problem == .offline {
          jobs[id]?.phase = .offline
        } else {
          jobs[id]?.phase = .failed(problem)
        }
        if panel == nil { panel = .manage(title) }
      }
    }
  }

  private func prepare(_ id: String, attempt: UUID, size: Int64, store: OfflineStore) throws {
    try Task.checkCancellation()
    guard let job = jobs[id], job.attempt == attempt else { throw CancellationError() }
    jobs[id]?.total = size
    sizes[id] = size
    try DownloadSize.check(size, available: store.available())
    if !job.allowCellular && path != .wifi {
      jobs[id]?.phase = path == .offline ? .offline : .waiting
      if panel == nil { panel = .manage(job.title) }
      throw CancellationError()
    }
    jobs[id]?.phase = .receiving
  }
}
