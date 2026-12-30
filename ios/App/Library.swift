import Nuke
import SwiftData
import SwiftUI
import TVHubGlass

enum SearchKind: String, Codable, Sendable {
  case all, movie, show
}

struct CatalogueQuery: Equatable, Sendable {
  let term: String
  let kind: SearchKind

  func matches(_ title: Title) -> Bool {
    (kind == .all || title.category == kind)
      && (term.isEmpty
        || title.name.localizedStandardContains(term) || title.year == term
        || title.imdb?.lowercased() == term.lowercased()
        || "\(title.name) \(title.year)".localizedStandardContains(term))
  }
}

struct IntroRange: Codable, Hashable, Sendable {
  let start: Double
  let end: Double

  func contains(_ seconds: Double, duration: Double) -> Bool {
    start.isFinite && end.isFinite && seconds.isFinite && duration.isFinite && duration > 0
      && start >= 0 && end - start >= 5 && end <= duration - 4
      && seconds >= start && seconds < end - 0.5
  }
}

struct Title: Codable, Hashable, Identifiable, Sendable {
  let id: String
  let name: String
  let status: String
  let synopsis: String
  var imdb: String?
  var poster: String?
  var jpeg: String?
  var season: Int?
  var episodeNumber: Int?
  var yearNumber: Int?
  var minutes: Int?
  var type: SearchKind?
  var miniseries: Bool?
  var bytes: Int64?
  var trakt: Int?
  var score: Double?
  var rating: Int?
  var historyId: String?
  var watchedAt: Double?
  var episodeTitle: String?
  var aired: Bool?
  var pinned: Bool?
  var prioritized: Bool?
  var stage: String?
  var detail: String?
  var originalLanguage: String?
  var captions: [String]?
  var intro: IntroRange?
  var offers: [String]?
  var rank: Int?
  var week: String?
  var added: String?

  enum CodingKeys: String, CodingKey {
    case id, name, status, synopsis, imdb, poster, jpeg, season, type, miniseries, bytes
    case trakt, score, rating, historyId, watchedAt, episodeTitle, aired, pinned, prioritized, stage, captions, offers
    case detail, intro, rank, week, added
    case originalLanguage = "original_language"
    case episodeNumber = "episode"
    case yearNumber = "year"
    case minutes = "runtime"
  }

  static func == (lhs: Title, rhs: Title) -> Bool { lhs.id == rhs.id }
  func hash(into hasher: inout Hasher) { hasher.combine(id) }
  var ready: Bool { status == "Ready" }
  var queued: Bool { ["Queued", "Caching", "Downloading", "Preparing"].contains(status) }
  var availability: String {
    if ready { return "Cached on the Mini" }
    if let stage, !stage.isEmpty { return "\(stage) on Mini" }
    if let detail, !detail.isEmpty { return detail }
    if prioritized == true { return "Prioritized" }
    return queued ? "Queued" : "Not cached"
  }
  var icon: String { ready ? "checkmark.icloud" : queued ? "clock" : "icloud.slash" }
  var year: String { yearNumber.map(String.init) ?? "" }
  var category: SearchKind { type ?? (episode != nil || id.hasPrefix("e-") ? .show : .movie) }
  var catalogueID: String { imdb ?? id }
  var format: String { miniseries == true ? "Miniseries" : category == .show ? "Series" : "Movie" }
  var metadata: String {
    [year, format, episode ?? runtime]
      .filter { !$0.isEmpty }.joined(separator: "  ·  ")
  }
  var episode: String? {
    guard let season, let episodeNumber else { return nil }
    return "S\(season) E\(episodeNumber)"
  }
  var runtime: String {
    guard let m = minutes else { return "" }
    return m < 60 ? "\(m)m" : "\(m / 60)h \(m % 60)m"
  }
}

extension Array where Element == Title {
  var unique: [Title] {
    var ids = Set<String>()
    return filter { ids.insert($0.id).inserted }
  }

  var catalogueTitles: [Title] {
    var positions: [String: Int] = [:]
    var result: [Title] = []
    for title in self {
      if let position = positions[title.catalogueID] ?? positions[title.id] {
        if title.ready && !result[position].ready { result[position] = title }
        positions[title.catalogueID] = position
        positions[title.id] = position
      } else {
        positions[title.catalogueID] = result.count
        positions[title.id] = result.count
        result.append(title)
      }
    }
    return result
  }
}

struct RecommendationGroup: Codable, Sendable {
  let heading: String
  let ids: [String]
}

struct RecommendationRow: Identifiable {
  let heading: String
  let titles: [Title]
  var id: String { heading }
}

struct CacheHealth: Codable, Equatable, Sendable {
  let status: String
  let code: String?
  let message: String?
  let freeBytes: Int64?
  let reserveBytes: Int64?
  var cacheBytes: Int64? = nil
  var cacheLimit: Int64? = nil
  var activeDownloads: Int? = nil

  var degraded: Bool { status == "degraded" }
  var heading: String {
    switch code {
    case "low_disk": "Mini disk low"
    case "rebuilding": "Rebuilding cache"
    case "sync_paused", "trakt_offline": "Mini sync paused"
    default: "Cache notice"
    }
  }
}

struct SyncedTrackPreference: Codable, Equatable, Sendable {
  var audio: String?
  var subtitles: String?
}

struct Streaming: Codable, Sendable {
  let services: [String]
  let charts, suggestions, popular, additions: [Title]

  func available(_ titles: [Title], on service: String) -> [Title] {
    titles.filter { $0.offers?.contains(where: { $0.split(separator: ":").first == service[...] }) == true }
  }
}

struct Shelves: Codable, Sendable {
  var viewer: String?
  var movies: [Title]?
  var episodes: [Title]?
  var streaming: Streaming?
  var up: [Title] = []
  var library: [Title] = []
  var ready: [Title] = []
  var discover: [Title] = []
  var recommendations: [RecommendationGroup]?
  var releases: [Title]?
  var following: [String: Title]?
  var capabilities: [String]?
  var health: CacheHealth?
  var futureLanguageAfter: [String: [Int]]?
  var futureLanguages: [String: String]?
  var trackPreferences: [String: SyncedTrackPreference]?
  var guide: [Channel]?
  var liveChannels: [LiveChannel]?
  var personalized: [String: [Title]]?
  var recommendedRows: [RecommendationRow] {
    let cards = Dictionary(uniqueKeysWithValues: discover.unique.map { ($0.id, $0) })
    var groups = (recommendations ?? []).map { group in
      (group.heading, group.ids.compactMap { cards[$0] })
    }
    for (key, heading) in [("movie", "Movies for you"), ("show", "Series for you")] {
      if let titles = personalized?[key] { groups.append((heading, titles)) }
    }
    var rows: [RecommendationRow] = []
    var seen = Set<String>()
    for (heading, titles) in groups {
      guard !heading.isEmpty, !rows.contains(where: { $0.heading == heading }) else { continue }
      let fresh = titles.filter { seen.insert($0.catalogueID).inserted }
      if !fresh.isEmpty { rows.append(.init(heading: heading, titles: fresh)) }
      if rows.count == 10 { break }
    }
    return rows
  }
  var all: [Title] {
    let inventory = (movies ?? []) + (episodes ?? [])
    return (up + library + ready + inventory + discover + (releases ?? [])
      + (following?.sorted { $0.key < $1.key }.map(\.value) ?? [])).unique
  }
  var featured: Title? { all.first(where: \.ready) ?? all.first }
}

struct ProgressMark: Codable {
  let seconds: Double
  let duration: Double
  let date: Date
  var fraction: Double { duration > 0 ? min(max(seconds / duration, 0), 1) : 0 }
}

struct Snapshot: Codable {
  var shelves = Shelves()
  var saved = [Title]()
  var progress = [String: ProgressMark]()
  var updated: Date?
  var activity: TraktActivity?
  var outbox: [TraktEvent]?
  var importedAccount: String?
  var imports: [TraktEvent]?
  var conflicts: [TraktEvent]?
  var tracks: [String: TrackPreferences]?
}

@Model
final class LocalLibrary {
  var payload: Data
  init(_ data: Data) { payload = data }
}

@MainActor @Observable
final class Screening {
  #if os(iOS)
  static let viewerKey = "household.viewer"
  let viewer = UserDefaults.standard.string(forKey: viewerKey) == "alexa" ? "alexa" : "jaack"
  var choosingProfile = false

  func chooseProfile() {
    persist()
    requestID = UUID()
    downloads.stopTasks()
    client = nil
    choosingProfile = true
    UserDefaults.standard.removeObject(forKey: Self.viewerKey)
  }
  #else
  let viewer = "jaack"
  var choosingProfile: Bool { false }
  #endif
  private let alexaLibrary = URL.applicationSupportDirectory.appending(path: "alexa-library.json")
  var tab = GlassDestination.home
  var librarySection = LibrarySection.watchlist
  var syncingActivity = false
  var syncAgain = false
  var activityOffline = false
  var showImports = false
  var showSync = false
  var playbackBaseline = 0.0
  var selection: [GlassDestination: Title] = [:]
  var route = GlassConnectionButton.Status.disconnected
  var showConnection = false
  private var detailTab: GlassDestination?
  var showDetail: Bool {
    get { detailTab == tab }
    set { detailTab = newValue ? tab : nil }
  }
  var inPicture = false
  var restartOnReturn: Bool?
  var showGuide = false {
    didSet {
      if !showGuide {
        guideSport = false
        guideRoomID = nil
      }
    }
  }
  var guideSport = false
  var guideRoomID: Room.ID?
  var livePlayback: (initial: LiveChannel, channels: [LiveChannel])?
  var pinChanges = Set<String>()
  var pinErrors = [String: String]()
  var confirmedPins = [String: Bool]()
  var prioritizing = Set<String>()
  var prioritizeErrors = [String: String]()
  var prioritizedIDs = Set<String>()
  var playing: Title? {
    didSet {
      if oldValue != playing {
        inPicture = false
        restartOnReturn = nil
      }
    }
  }
  private(set) var playbackFile: URL?
  let downloads: Downloads
  var repairing = false
  var connectionError: HubError?

  init(downloads: Downloads = Downloads()) {
    self.downloads = downloads
  }
  var query = ""
  var filter: SearchKind = .all
  var criteria: CatalogueQuery {
    CatalogueQuery(term: query.trimmingCharacters(in: .whitespacesAndNewlines), kind: filter)
  }
  var hits = [Title]()
  var results: [Title] {
    let current = criteria
    let matches = (downloads.available + shelves.all + saved).filter(current.matches)
    let remote = current == activeQuery ? hits : []
    return (matches.filter(\.ready) + remote + matches).catalogueTitles
  }
  var libraryTitles: [Title] {
    guard linked else { return (saved + shelves.library).catalogueTitles }
    switch librarySection {
    case .watchlist: return watchlist
    case .history: return plays
    case .ratings: return ratedTitles
    case .downloads: return downloads.titles
    }
  }
  private var activeQuery: CatalogueQuery?
  private(set) var nextPage = 1
  private var nextSource: String?
  var hasMore: Bool { nextSource != nil && nextPage > 1 && searchError == nil }
  private(set) var searchWarning: String?
  private(set) var loadingRecommendations = false
  private(set) var recommendationError: String?
  private var lastRecommendations: Date?
  var searching = false
  var searchError: String?
  var notice: String?
  var busy = false
  var loaded = false
  private var restoring = false
  #if os(iOS)
  let youtube = YouTubeLibrary()
  #endif
  var client: Companion? {
    didSet {
      if let client { downloads.attach(client) }
      #if os(iOS)
      youtube.attach(client)
      #endif
    }
  }
  var snapshot = Snapshot()
  private var context: ModelContext?
  private var record: LocalLibrary?
  private var requestID = UUID()

  var saved: [Title] { snapshot.saved }
  var shelves: Shelves { snapshot.shelves }
  // Keep the side-by-side selection visible when the feature becomes a shelf header.
  var homeFeature: Title? {
    selection[.home] ?? shelves.up.first ?? shelves.featured ?? downloads.titles.first
  }
  var continuing: [Title] {
    (downloads.available + shelves.all).unique.filter {
      $0.ready && position($0) > 0 && position($0) < 1
    }.sorted {
      (snapshot.progress[$0.id]?.date ?? .distantPast)
        > (snapshot.progress[$1.id]?.date ?? .distantPast)
    }
  }

  func position(_ title: Title) -> Double { snapshot.progress[title.id]?.fraction ?? 0 }
  func remaining(_ title: Title) -> Int {
    guard let mark = snapshot.progress[title.id] else { return 0 }
    return max(0, Int(ceil((mark.duration - mark.seconds) / 60)))
  }

  func persist() {
    guard let context, client != nil else { return }
    do {
      let bytes = try JSONEncoder().encode(snapshot)
      if viewer == "alexa" {
        try bytes.write(to: alexaLibrary, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        return
      }
      if let record {
        record.payload = bytes
      } else {
        let row = LocalLibrary(bytes)
        context.insert(row)
        record = row
      }
      try context.save()
    } catch { notice = HubError.library.localizedDescription }
  }

  func restore(using context: ModelContext) async {
    guard !loaded, !restoring else { return }
    restoring = true
    defer { restoring = false }
    self.context = context
    do {
      if let pair = try Pairing.current() {
        #if os(iOS)
        guard UserDefaults.standard.string(forKey: Self.viewerKey) == viewer else {
          choosingProfile = true
          loaded = true
          return
        }
        #endif
        client = Companion(pairing: pair, viewer: viewer)
        let bytes: Data?
        if viewer == "alexa" {
          bytes = try? Data(contentsOf: alexaLibrary)
        } else {
          record = try context.fetch(FetchDescriptor<LocalLibrary>()).first
          bytes = record?.payload
        }
        if let bytes {
          snapshot = (try? JSONDecoder().decode(Snapshot.self, from: bytes)) ?? Snapshot()
        }
      }
      #if os(macOS)
      if client == nil, let invite = try await MacHost.automaticInvitation(), !Task.isCancelled {
        if let error = await self.pair(invite) { notice = error.localizedDescription }
        loaded = true
        return
      }
      #endif
    } catch { notice = error.localizedDescription }
    loaded = true
    await refresh()
  }

  func pair(_ invite: PairInvite) async -> HubError? {
    guard !busy, client == nil || repairing else { return nil }
    if let client, client.pairing.origin.host != invite.origin.host { return .address }
    busy = true
    notice = nil
    do {
      #if os(iOS)
      let deviceName = UIDevice.current.name
      #else
      let deviceName = Host.current().localizedName
      #endif
      let pairing = try await Companion.pair(
        address: invite.origin.absoluteString, code: invite.code, deviceName: deviceName)
      let live = Companion(pairing: pairing)
      do { try pairing.store(replacing: repairing) } catch {
        try? await live.disconnect()
        throw error
      }
      #if os(iOS)
      chooseProfile()
      #else
      client = live
      #endif
      repairing = false
    } catch {
      busy = false
      return HubError.connection(error)
    }
    busy = false
    await refresh()
    return nil
  }

  func refresh() async {
    guard let client, !busy, !repairing else { return }
    guard downloads.path != .offline else {
      route = .disconnected
      connectionError = .offline
      notice = HubError.offline.localizedDescription
      return
    }
    busy = true
    do {
      defer { busy = false }
      var fresh = try await client.library()
      guard client.pairing == self.client?.pairing else { return }
      fresh.personalized = shelves.personalized
      notice = nil
      connectionError = nil
      downloads.reconcile(fresh.all, previous: shelves.all)
      snapshot.shelves = fresh
      let knownIDs = Set(fresh.all.map(\.id))
      let readyIDs = Set(fresh.all.filter(\.ready).map(\.id))
      prioritizedIDs = prioritizedIDs.intersection(knownIDs).subtracting(readyIDs)
      if pinChanges.isEmpty { confirmedPins.removeAll() }
      snapshot.updated = Date()
      let cards = fresh.all
      snapshot.saved = saved.map { old in
        cards.first { $0.id == old.id } ?? cards.first {
          $0.catalogueID == old.catalogueID && $0.ready
        } ?? old
      }
      reconcileSelection(with: cards)
      route = .privateNetwork
      persist()
    } catch {
      if !Task.isCancelled {
        route = .disconnected
        connectionError = HubError.connection(error)
        notice = message(error)
      }
      return
    }
    await syncActivity()
  }

  func refreshFollowingQuietly() async {
    guard let client, !busy, !repairing, downloads.path != .offline else { return }
    guard var fresh = try? await client.library(), !Task.isCancelled,
      !busy, !repairing, downloads.path != .offline, client.pairing == self.client?.pairing
    else { return }
    fresh.personalized = shelves.personalized
    snapshot.shelves = fresh
    snapshot.updated = Date()
    persist()
  }

  func reconcileSelection(with cards: [Title]) {
    selection = selection.reduce(into: [:]) { result, entry in
      let (destination, old) = entry
      if let updated = cards.first(where: { $0.id == old.id }) {
        result[destination] = updated
      } else if destination != .home
        || downloads.available.contains(where: { $0.id == old.id })
        || playing == old
        || showDetail
      {
        result[destination] = old
      }
    }
  }

  func maintainConnection() async {
    guard loaded, playing == nil, !busy else { return }
    if route == .disconnected {
      guard connectionError?.isTransientConnectionFailure == true else { return }
      await refresh()
    } else {
      await syncActivity()
    }
  }

  func loadRecommendations(force: Bool = false) async {
    guard let client, !loadingRecommendations, (shelves.recommendations?.count ?? 0) < 10,
      force || (lastRecommendations?.timeIntervalSinceNow ?? -601) < -600
    else { return }
    loadingRecommendations = true
    defer { loadingRecommendations = false }
    recommendationError = nil
    var rows = shelves.personalized ?? [:]
    for kind in [SearchKind.movie, .show] {
      do {
        let titles = try await client.recommendations(kind)
        guard !Task.isCancelled, self.client?.pairing == client.pairing else { return }
        rows[kind.rawValue] = titles
        snapshot.shelves.personalized = rows
      } catch {
        guard !Task.isCancelled, self.client?.pairing == client.pairing else { return }
        recommendationError = "Some recommendations couldn’t be updated."
      }
    }
    if recommendationError == nil { lastRecommendations = Date() }
    persist()
  }

  func search(reuse: Bool = false) async {
    if reuse, criteria == activeQuery, nextPage > 1 { return }
    requestID = UUID()
    activeQuery = criteria
    selection[.search] = nil
    if detailTab == .search { detailTab = nil }
    hits = []
    searchError = nil
    searchWarning = nil
    searching = false
    nextPage = 1
    nextSource = "all"
    guard !criteria.term.isEmpty else { return }
    await loadPage()
  }

  func loadPage() async {
    guard !searching, let source = nextSource, let client, let current = activeQuery,
      current == criteria, !current.term.isEmpty
    else { return }
    let id = requestID
    let page = nextPage
    searchError = nil
    searching = true
    defer { if id == requestID { searching = false } }
    do {
      if page == 1 { try await Task.sleep(for: .milliseconds(300)) }
      let response = try await client.search(current, page: page, source: source)
      guard !Task.isCancelled, id == requestID, criteria == current else { return }
      hits =
        (hits + response.titles.filter { current.kind == .all || $0.category == current.kind })
        .catalogueTitles
      nextPage += 1
      nextSource = response.next
      if let missing = response.missing {
        if !missing.isEmpty {
          searchWarning =
            missing.contains("imdb") ? "IMDb is unavailable." : "Trakt is unavailable."
        }
      } else {
        searchWarning = "Update the Mini companion to search the full index."
      }
    } catch {
      if id == requestID && !Task.isCancelled { searchError = message(error) }
    }
  }

  func isSaved(_ title: Title) -> Bool {
    if linked, let key = watchKey(title) { return savedKeys.contains(key) }
    return saved.contains { $0.catalogueID == title.catalogueID }
  }

  func toggle(_ title: Title) {
    if linked, let key = watchKey(title) {
      enqueue(isSaved(title) ? "unsave" : "save", key: key, title: title)
      return
    }
    if isSaved(title) {
      snapshot.saved.removeAll { $0.catalogueID == title.catalogueID }
    } else {
      snapshot.saved.insert(title, at: 0)
    }
    persist()
  }

  func start(_ title: Title, restart: Bool = false, streamOnly: Bool = false) {
    guard client != nil else { return }
    if inPicture && playing == title {
      // Return the active layer and player without opening a second session.
      restartOnReturn = restart
      return
    }
    if !streamOnly && downloads.files[title.id] != nil {
      guard let url = downloads.localURL(title) else {
        downloads.panel = .manage(title)
        return
      }
      playbackFile = url
    } else {
      guard title.ready, !downloads.missing.contains(title.id) else {
        downloads.panel = .streamIssue(title, .unavailable)
        return
      }
      if downloads.path == .offline {
        downloads.panel = .streamIssue(title, .offline)
        return
      }
      playbackFile = nil
    }
    downloads.panel = nil
    if restart || position(title) >= 1 { snapshot.progress[title.id] = nil }
    playbackBaseline = snapshot.activity?.progress[title.id]?.at ?? 0
    playing = title
  }

  func disconnect() async {
    guard !busy, let client else { return }
    busy = true
    defer { busy = false }
    requestID = UUID()
    playing = nil
    confirmedPins.removeAll()
    pinErrors.removeAll()
    pinChanges.removeAll()
    prioritizedIDs.removeAll()
    prioritizing.removeAll()
    prioritizeErrors.removeAll()
    showGuide = false
    livePlayback = nil
    var localOnly = false
    do { try await client.disconnect() } catch HubError.expired {} catch { localOnly = true }
    do {
      try downloads.erase()
      #if os(iOS)
      if FileManager.default.fileExists(atPath: alexaLibrary.path) {
        try FileManager.default.removeItem(at: alexaLibrary)
      }
      UserDefaults.standard.removeObject(forKey: Self.viewerKey)
      #endif
      try context?.delete(model: LocalLibrary.self)
      try context?.save()
      try Pairing.clear()
      MiniReadiness.shared.clear()
      #if os(macOS)
      if MacHost.detected { MacHost.suppressAutomaticPairing() }
      #endif
    } catch {
      notice = error.localizedDescription
      return
    }
    record = nil
    playbackFile = nil
    connectionError = nil
    snapshot = Snapshot()
    librarySection = .watchlist
    selection = [:]
    hits = []
    query = ""
    filter = .all
    activeQuery = nil
    searching = false
    searchWarning = nil
    nextSource = nil
    recommendationError = nil
    lastRecommendations = nil
    tab = .home
    showConnection = false
    showDetail = false
    searchError = nil
    ImagePipeline.shared.cache.removeAll()
    route = .disconnected
    self.client = nil
    notice =
      localOnly
      ? "Removed from this phone. The Mini couldn’t be reached. Revoke the old pairing on your Mac."
      : nil
  }

  private func message(_ error: Error) -> String {
    HubError.connection(error).localizedDescription
  }
}
