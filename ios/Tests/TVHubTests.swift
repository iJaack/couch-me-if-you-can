import AVFoundation
import SwiftData
import Network
import XCTest

@testable import TVHub

final class TVHubTests: XCTestCase {
  func testHomeFallbackKeepsOriginAndDoesNotRetryDenials() async throws {
    let origin = URL(string: "https://fixture.example.ts.net:10443")!
    let request = URLRequest(url: origin.appending(path: "v1/library"))
    let client = Companion(pairing: Pairing(origin: origin, token: "fixture"))
    func local(_ session: URLSession) -> Bool { !session.configuration.proxyConfigurations.isEmpty }
    let unpaired = Companion(pairing: Pairing(origin: origin, token: ""))
    let usedHome = try await unpaired.routed(request, traffic: .regular) { local($0) }
    XCTAssertFalse(usedHome)
    do {
      _ = try await client.routed(request, traffic: .regular) { session -> Bool in
        XCTAssertTrue(local(session))
        throw HubError.identity
      }
      XCTFail("A denial must be terminal")
    } catch HubError.identity {}
    var attempts = [Bool]()
    try await client.routed(request, traffic: .regular) { session in
      attempts.append(local(session))
      if local(session) { throw URLError(.serverCertificateUntrusted) }
    }
    XCTAssertEqual(attempts, [true, false])
    let retry = try await client.routed(request, traffic: .regular) { local($0) }
    XCTAssertFalse(retry)
    XCTAssertEqual(client.pairing.origin, origin)
  }

  func testViewerMediaRoutes() throws {
    let pairing = Pairing(origin: URL(string: "https://mini.example")!, token: "test")
    let title = Title(id: "m-42", name: "Film", status: "Ready", synopsis: "")
    for (viewer, path) in [("jaack", "/v1/media/m-42"), ("alexa", "/v1/profiles/alexa/media/m-42")] {
      let request = try Companion(pairing: pairing, viewer: viewer).mediaRequest(
        title, session: "test", cellular: false)
      XCTAssertEqual(request.url?.path, path)
    }
  }

  func testLetteringOnPoster() {
    let small = CGRect(x: 0.1, y: 0.1, width: 0.2, height: 0.03)
    let wordmark = CGRect(x: 0.12, y: 0.14, width: 0.76, height: 0.12)
    XCTAssertFalse(PosterLettering.containsTitle("Silo", in: []))
    XCTAssertFalse(
      PosterLettering.containsTitle("Silo", in: [.init(text: "Coming soon", bounds: small)]))
    XCTAssertTrue(
      PosterLettering.containsTitle("Pokémon", in: [.init(text: "POKEMON", bounds: small)]))
    XCTAssertTrue(
      PosterLettering.containsTitle("Dune", in: [.init(text: "→UnC", bounds: wordmark)]))
  }

  func testOnlyPersonalRecommendationsAndAtMostTenRows() throws {
    var shelves = Shelves()
    shelves.discover = (1...14).map {
      Title(id: "pick-\($0)", name: "Suggestion \($0)", status: "Unavailable", synopsis: "")
    }
    XCTAssertTrue(shelves.recommendedRows.isEmpty)
    shelves.recommendations = [.init(heading: "Empty", ids: ["missing"])]
    for i in 1...12 {
      shelves.recommendations?.append(.init(heading: "Seed \(i)", ids: ["pick-\(i)", "pick-1"]))
    }
    let rows = shelves.recommendedRows
    XCTAssertEqual(rows.count, 10)
    XCTAssertEqual(rows.flatMap(\.titles), Array(shelves.discover.prefix(10)))
    shelves.recommendations = []
    shelves.personalized = ["movie": [shelves.discover[0]]]
    XCTAssertEqual(shelves.recommendedRows.first?.heading, "Movies for you")
  }

  @MainActor
  func testSearchPreservesRemakesAndReadyState() {
    let model = Screening()
    let available = Title(
      id: "m-1", name: "Dune", status: "Ready", synopsis: "", imdb: "tt1160419", yearNumber: 2021)
    let duplicate = Title(
      id: "search-1", name: "Dune", status: "Unavailable", synopsis: "", imdb: "tt1160419")
    let original = Title(
      id: "imdb-tt0087182", name: "Dune", status: "Unavailable", synopsis: "", imdb: "tt0087182",
      yearNumber: 1984)
    XCTAssertEqual([duplicate, original, available].catalogueTitles, [available, original])
    model.snapshot.shelves.ready = [available]
    model.toggle(duplicate)
    model.toggle(original)
    XCTAssertTrue(model.isSaved(available))
    model.query = "Dune"
    XCTAssertEqual(model.results, [available, original])
    model.toggle(available)
    XCTAssertEqual(model.saved, [original])
    model.query = "tt0087182"
    XCTAssertEqual(model.results, [original])
    model.query = "1984"
    XCTAssertEqual(model.results, [original])
    model.filter = .show
    XCTAssertTrue(model.results.isEmpty)
    model.start(original)
    XCTAssertNil(model.playing)
  }
  func testPrivateAddress() throws {
    let origin = "https://mini.example.ts.net:10443"
    XCTAssertEqual(try Pairing.address(" \(origin)\n").absoluteString, origin)
    for invalid in [
      "http://mini.example.ts.net:10443", "https://mini.example.ts.net",
      "https://example.com:10443", "https://mini.example.ts.net.evil.com:10443",
      "https://me@mini.example.ts.net:10443", "https://100.64.0.10:10443",
      origin + "/x", origin + "?code=1", origin + "#fragment",
    ] {
      XCTAssertThrowsError(try Pairing.address(invalid))
    }
  }

  func testDirectRouteAppliesOnlyToTheConfiguredMiniOrigin() throws {
    let host = "mini.example.ts.net", address = IPv4Address("100.64.0.1")
    let origin = "https://\(host):10443"
    func applies(_ url: URL) -> Bool { DirectMiniRoute.applies(to: url, hostname: host, address: address) }
    XCTAssertTrue(applies(try Pairing.address(origin)))
    XCTAssertTrue(applies(try Pairing.address(origin + "/")))
    for other in [
      "https://other.example.ts.net:10443", "http://127.0.0.1:19190",
      "https://\(host):443", "https://100.64.0.1:10443",
    ] {
      XCTAssertFalse(applies(try XCTUnwrap(URL(string: other))))
    }
    // Without the local build setting every pairing keeps using ordinary DNS.
    XCTAssertFalse(DirectMiniRoute.applies(to: try Pairing.address(origin), hostname: nil, address: address))
    XCTAssertFalse(DirectMiniRoute.applies(to: try Pairing.address(origin), hostname: host, address: nil))
  }


  func testIdentityAndOrdering() throws {
    let raw =
      #"{"up":[{"id":"e-1-2-9","name":"First","season":2,"episode":9,"status":"Queued","synopsis":""}],"library":[{"id":"m-2","name":"Second","status":"Ready","synopsis":""}],"ready":[],"discover":[]}"#
    let feed = try JSONDecoder().decode(Shelves.self, from: Data(raw.utf8))
    XCTAssertEqual(feed.all.map(\.name), ["First", "Second"])
    XCTAssertTrue(feed.up[0].queued)
    XCTAssertEqual(feed.up[0].episode, "S2 E9")
    XCTAssertEqual(feed.featured, feed.library[0])
    XCTAssertEqual((feed.up + feed.up).unique.count, 1)
  }

  @MainActor
  func testHomeFeaturesFirstUpNextTitleBeforeReadyTitles() {
    let queued = Title(id: "e-1-2-9", name: "First", status: "Queued", synopsis: "")
    let ready = Title(id: "e-2-1-1", name: "Second", status: "Ready", synopsis: "")
    let other = Title(id: "e-3-1-1", name: "Outside Up Next", status: "Ready", synopsis: "")
    let model = Screening()
    model.snapshot.shelves.up = [queued]
    model.snapshot.shelves.ready = [other]

    XCTAssertEqual(model.homeFeature, queued)
    model.snapshot.shelves.up.append(ready)
    XCTAssertEqual(model.homeFeature, queued)

    model.selection[.home] = other
    XCTAssertEqual(model.homeFeature, other)

    model.selection[.home] = nil
    model.snapshot.shelves.up = []
    XCTAssertEqual(model.homeFeature, other)
  }

  @MainActor
  func testReconcileHomeSelection() {
    let next = Title(id: "e-1-2-9", name: "Next", status: "Queued", synopsis: "")
    let old = Title(id: "e-2-1-1", name: "Selected", status: "Queued", synopsis: "")
    let updated = Title(id: old.id, name: old.name, status: "Ready", synopsis: "")
    let model = Screening()
    model.snapshot.shelves.up = [next]
    model.selection = [.home: old, .discover: old]

    model.reconcileSelection(with: [next, updated])
    XCTAssertEqual(model.selection[.home]?.status, updated.status)

    model.reconcileSelection(with: [next])
    XCTAssertNil(model.selection[.home])
    XCTAssertEqual(model.homeFeature, next)
    XCTAssertEqual(model.selection[.discover]?.status, updated.status)

    model.selection[.home] = old
    model.playing = old
    model.reconcileSelection(with: [next])
    XCTAssertEqual(model.selection[.home], old)

    model.playing = nil
    model.showDetail = true
    model.reconcileSelection(with: [next])
    XCTAssertEqual(model.selection[.home], old)
  }

  @MainActor
  func testLocalLibrary() async throws {
    let store = try ModelContainer(
      for: LocalLibrary.self, configurations: ModelConfiguration(isStoredInMemoryOnly: true))
    let title = Title(id: "m-1", name: "Fixture", status: "Ready", synopsis: "")
    let model = Screening()
    model.client = Companion(
      pairing: Pairing(
        origin: try Pairing.address("https://mini.example.ts.net:10443"), token: "fixture"))
    let first = Title(id: "m-2", name: "First", status: "Ready", synopsis: "")
    model.snapshot.shelves.up = [first, title]
    XCTAssertEqual(model.homeFeature, first)
    model.toggle(title)
    model.snapshot.progress[title.id] = ProgressMark(seconds: 10, duration: 40, date: Date())
    model.selection[.home] = title
    model.showDetail = true
    model.tab = .search
    XCTAssertEqual(model.selection[.home], title)
    XCTAssertFalse(model.showDetail)
    model.tab = .home
    XCTAssertTrue(model.showDetail)
    XCTAssertEqual(model.homeFeature, title)
    XCTAssertEqual(model.continuing, [title])
    XCTAssertEqual(model.position(title), 0.25)
    let row = LocalLibrary(try JSONEncoder().encode(model.snapshot))
    store.mainContext.insert(row)
    try store.mainContext.save()
    let rows = try ModelContext(store).fetch(FetchDescriptor<LocalLibrary>())
    let saved = try JSONDecoder().decode(Snapshot.self, from: try XCTUnwrap(rows.first).payload)
    XCTAssertEqual(saved.saved, [title])
    XCTAssertEqual(saved.progress[title.id]?.seconds, 10)
    model.start(title, restart: true)
    XCTAssertEqual(model.position(title), 0)
    model.toggle(title)
    XCTAssertTrue(model.saved.isEmpty)
  }

  #if DEBUG && targetEnvironment(simulator)
    @MainActor
    func testForegroundMaintenanceRecoversLibraryAfterTimeout() async throws {
      let pairing = try await Companion.pair(
        address: "http://127.0.0.1:19190", code: "012345ABCDEF")
      let model = Screening(downloads: Downloads(watch: false))
      model.client = Companion(pairing: pairing)
      model.loaded = true

      model.connectionError = .expired
      await model.maintainConnection()
      XCTAssertEqual(model.route, .disconnected)
      XCTAssertEqual(model.connectionError, .expired)
      XCTAssertNil(model.snapshot.updated)

      model.connectionError = .timeout
      await model.maintainConnection()
      XCTAssertEqual(model.route, .privateNetwork)
      XCTAssertNil(model.connectionError)
      XCTAssertFalse(model.busy)
      XCTAssertNotNil(model.snapshot.updated)
      XCTAssertEqual(model.client?.pairing, pairing)
      try await model.client?.disconnect()
    }

    @MainActor
    func testCataloguePagesAndFilters() async throws {
      let pairing = try await Companion.pair(
        address: "http://127.0.0.1:19190", code: "012345ABCDEF")
      let model = Screening()
      model.client = Companion(pairing: pairing)
      await model.refresh()
      await model.loadRecommendations()
      XCTAssertEqual(model.shelves.recommendedRows.count, 4)
      model.query = "dune"
      await model.search()
      XCTAssertTrue(model.hasMore)
      XCTAssertEqual(model.hits.count, 4)
      await model.loadPage()
      XCTAssertFalse(model.hasMore)
      XCTAssertEqual(model.results.count, 7)
      XCTAssertEqual(model.results.filter(\.ready).map(\.name), ["Dune: Part Two"])
      XCTAssertEqual(model.results.filter { $0.name == "Dune" }.map(\.year), ["2021", "1984"])
      model.filter = .show
      await model.search()
      XCTAssertEqual(model.results.map(\.format), ["Series", "Miniseries", "Miniseries"])
      model.filter = .movie
      await model.search()
      XCTAssertEqual(model.results.count, 4)
      model.query = "error"
      await model.search()
      XCTAssertNotNil(model.searchError)
      model.query = ""
      await model.search()
      XCTAssertNil(model.searchError)
      XCTAssertTrue(model.hits.isEmpty)
      try await model.client?.disconnect()
    }

    @MainActor
    func testRetryAfterPairingLoss() async throws {
      let address = "http://127.0.0.1:19190"
      func connect() async throws -> Companion {
        Companion(pairing: try await Companion.pair(address: address, code: "012345ABCDEF"))
      }
      let model = Screening()
      let first = try await connect()
      model.client = first
      await model.refresh()
      let title = try XCTUnwrap(model.shelves.up.first { $0.id == "e-2-2-1" })
      let saved = ProgressMark(seconds: 12, duration: 42, date: Date())
      model.snapshot.progress[title.id] = saved
      try await first.disconnect()
      await model.refresh()
      XCTAssertNotNil(model.notice)
      XCTAssertTrue(model.shelves.up.contains(title))
      let playback = Playback()
      await playback.run(title, model: model)
      XCTAssertNotNil(playback.error)
      XCTAssertEqual(model.snapshot.progress[title.id]?.seconds, 12)

      let renewed = try await connect()
      model.client = renewed
      await model.refresh()
      XCTAssertNil(model.notice)
      playback.playing = true
      let runner = Task { await playback.run(title, model: model) }
      defer { runner.cancel() }
      for _ in 0..<90 {
        if playback.player.currentTime().seconds >= 12 { break }
        try await Task.sleep(for: .milliseconds(120))
      }
      XCTAssertNil(playback.error)
      XCTAssertGreaterThanOrEqual(playback.player.currentTime().seconds, 12)
      runner.cancel()
      await runner.value
      try await renewed.disconnect()
    }

    @MainActor
    func testPrivatePlaybackFixture() async throws {
      let address = "http://127.0.0.1:19190"
      do {
        _ = try await Companion.pair(address: address, code: "000000000000")
        XCTFail("Invalid code succeeded")
      } catch HubError.pairing {}
      let pairing = try await Companion.pair(address: address, code: "012345ABCDEF")
      let client = Companion(pairing: pairing)
      let model = Screening()
      model.client = client
      await model.refresh()
      XCTAssertEqual(model.shelves.up.count, 4)
      // The short fixture movie is already inside the watched window at launch.
      let video = try XCTUnwrap(model.shelves.up.first { $0.id == "e-2-2-1" })
      model.query = "slow"
      let oldSearch = Task { await model.search() }
      try await Task.sleep(for: .milliseconds(450))
      model.query = "silo"
      await model.search()
      await oldSearch.value
      XCTAssertEqual(model.hits.map(\.name), ["Silo"])
      model.query = "error"
      await model.search()
      XCTAssertNotNil(model.searchError)
      model.query = "blank"
      await model.search()
      XCTAssertNil(model.searchError)
      XCTAssertTrue(model.hits.isEmpty)
      let playback = Playback()
      let runner = Task { await playback.run(video, model: model) }
      defer { runner.cancel() }
      for _ in 0..<100 {
        if playback.seconds > 0.3 || playback.error != nil { break }
        try await Task.sleep(for: .milliseconds(120))
      }
      XCTAssertNil(playback.error)
      XCTAssertGreaterThan(playback.seconds, 0.3)
      XCTAssertGreaterThan(playback.duration, 20)
      playback.setPlaying(false)
      playback.seek(0.25)
      try await Task.sleep(for: .seconds(1))
      XCTAssertEqual(playback.player.currentTime().seconds, playback.duration / 4, accuracy: 0.6)
      playback.save(video, model: model)
      XCTAssertEqual(model.position(video), 0.25, accuracy: 0.02)
      runner.cancel()
      await runner.value
      let resume = Playback()
      let again = Task { await resume.run(video, model: model) }
      for _ in 0..<70 {
        if resume.player.currentTime().seconds > playback.duration * 0.24 || resume.error != nil {
          break
        }
        try await Task.sleep(for: .milliseconds(100))
      }
      XCTAssertNil(resume.error)
      XCTAssertGreaterThan(resume.player.currentTime().seconds, playback.duration * 0.24)
      again.cancel()
      await again.value
      try await client.disconnect()
      do {
        _ = try await client.library()
        XCTFail("Revoked pairing succeeded")
      } catch HubError.expired {}
    }
  #endif

  func testOriginalFutureLanguageHonorsCutoffAndTrackPreferencesDecode() throws {
    let source = """
      {
        "up": [
          {"id":"e-42-1-3","name":"Series","status":"Ready","synopsis":"","original_language":"jpn"},
          {"id":"e-42-2-1","name":"Series","status":"Queued","synopsis":"","detail":"Retrying slow source"}
        ],
        "ready": [{"id":"m-42","name":"Film","status":"Ready","synopsis":""}],
        "discover": [], "library": [],
        "futureLanguageAfter":{"42":[1,3]},
        "futureLanguages":{"42":"original"},
        "trackPreferences":{"42":{"audio":"jpn","subtitles":"off"},"m-42":{"subtitles":"ita"}}
      }
      """
    let shelves = try JSONDecoder().decode(Shelves.self, from: Data(source.utf8))
    XCTAssertNil(shelves.playbackLanguage(for: shelves.up[0]))
    XCTAssertEqual(shelves.playbackLanguage(for: shelves.up[1]), "original")
    XCTAssertEqual(shelves.up[0].originalLanguage, "jpn")
    XCTAssertNil(shelves.ready[0].originalLanguage)
    XCTAssertEqual(shelves.up[1].availability, "Retrying slow source")
    XCTAssertEqual(shelves.trackPreferences?[shelves.up[1].showKey]?.subtitles, "off")
    XCTAssertEqual(shelves.trackPreferences?[shelves.ready[0].showKey]?.subtitles, "ita")
  }

  @MainActor
  func testMiniSubtitleReadinessFollowsTheRequestedTrack() throws {
    let source = """
      {"ok":true,"title":{"id":"m-42","name":"Film","status":"Ready","ready":true,
       "originalLanguage":"jpn","audio":["jpn"],"subtitles":["ita","eng"],
       "requests":[{"action":"subtitles","language":"jpn","status":"queued"}]}}
      """
    let response = try JSONDecoder().decode(MiniActionStatus.self, from: Data(source.utf8))
    var title = try XCTUnwrap(response.title)
    let original = try XCTUnwrap(title.originalLanguage)
    XCTAssertEqual(title.requests?.first?.language, original)
    XCTAssertEqual(title.requests?.first?.active, true)
    XCTAssertTrue(MiniReadiness.Trigger.audio(original).ready(title))
    XCTAssertTrue(MiniReadiness.Trigger.subtitles("ita").ready(title))
    XCTAssertTrue(MiniReadiness.Trigger.subtitles("eng").ready(title))
    XCTAssertFalse(MiniReadiness.Trigger.subtitles(original).ready(title))
    title.subtitles?.append(original)
    XCTAssertTrue(MiniReadiness.Trigger.subtitles(original).ready(title))
    title.ready = false
    XCTAssertFalse(MiniReadiness.Trigger.subtitles(original).ready(title))
  }

  func testTrackLanguageKeepsExplicitOffAndDefaultsToEnglishThenItalian() {
    XCTAssertEqual(TrackLanguage.code("ja-JP"), "jpn")
    XCTAssertEqual(TrackLanguage.code("fr-CA"), "fre")
    XCTAssertNil(TrackLanguage.code("und"))
    XCTAssertEqual(TrackLanguage.subtitlePreference(future: "ita", synced: "off", local: "eng"), "ita")
    XCTAssertEqual(
      TrackLanguage.subtitlePreference(future: "original", synced: "off", local: "eng"), "off")
    XCTAssertEqual(TrackLanguage.subtitlePreference(future: nil, synced: nil, local: "off"), "off")
    XCTAssertEqual(
      TrackLanguage.subtitlePreference(future: "original", synced: "ita", local: "off"), "ita")
    XCTAssertEqual(
      TrackLanguage.subtitlePreference(future: nil, synced: nil, local: "vtt-eng"), "vtt-eng")
    XCTAssertNil(TrackLanguage.subtitlePreference(future: "original", synced: nil, local: nil))
    XCTAssertEqual(TrackLanguage.automaticSubtitles(audio: "jpn", available: ["ita", "eng"]), "eng")
    XCTAssertEqual(TrackLanguage.automaticSubtitles(audio: "ja", available: ["ita", "spa"]), "ita")
    XCTAssertNil(TrackLanguage.automaticSubtitles(audio: "it-IT", available: ["eng"]))
    XCTAssertNil(TrackLanguage.automaticSubtitles(audio: "eng", available: ["ita"]))
    XCTAssertNil(TrackLanguage.automaticSubtitles(audio: "und", available: ["eng"]))
  }

  #if DEBUG && targetEnvironment(simulator)
    func testTrackPreferenceRoundTripAcrossPairedClients() async throws {
      let address = "http://127.0.0.1:19190"
      let writer = Companion(
        pairing: try await Companion.pair(address: address, code: "012345ABCDEF"))
      let reader = Companion(
        pairing: try await Companion.pair(address: address, code: "012345ABCDEF"))
      let initial = try await writer.library()
      try XCTSkipUnless(initial.capabilities?.contains("track-preferences") == true)
      let title = try XCTUnwrap(initial.up.first(where: { $0.id == "e-3-2-9" }))
      try await writer.setTrackPreference(audio: "original", subtitles: nil, for: title)
      try await writer.setTrackPreference(audio: nil, subtitles: "off", for: title)
      let refreshed = try await reader.library()
      XCTAssertEqual(refreshed.trackPreferences?[title.showKey]?.audio, "original")
      XCTAssertEqual(refreshed.trackPreferences?[title.showKey]?.subtitles, "off")
      try await writer.disconnect()
      try await reader.disconnect()
    }
  #endif

  func testCacheHealthAndPrioritizedDecodingBackwardCompatible() throws {
    let legacy =
      #"{"up":[{"id":"e-1-2-9","name":"Legacy","season":2,"episode":9,"status":"Queued","synopsis":""}],"library":[],"ready":[],"discover":[]}"#
    let legacyShelves = try JSONDecoder().decode(Shelves.self, from: Data(legacy.utf8))
    XCTAssertNil(legacyShelves.health)
    XCTAssertNil(legacyShelves.up[0].prioritized)
    XCTAssertNil(legacyShelves.up[0].stage)
    XCTAssertEqual(legacyShelves.up[0].availability, "Queued")

    let rich = """
      {"up":[
        {"id":"e-1-2-9","name":"Downloading Ep","season":2,"episode":9,"status":"Queued","synopsis":"","prioritized":true,"stage":"Downloading"},
        {"id":"e-1-2-10","name":"Prioritized Ep","season":2,"episode":10,"status":"Queued","synopsis":"","prioritized":true}
      ],"library":[],"ready":[],"discover":[],"capabilities":["prioritize","health"],
      "health":{"status":"degraded","code":"low_disk","message":"Mini disk low (0.5 GB above 30 GB reserve) — downloads paused","freeBytes":30500000000,"reserveBytes":30000000000}}
      """
    let shelves = try JSONDecoder().decode(Shelves.self, from: Data(rich.utf8))
    XCTAssertEqual(shelves.health?.degraded, true)
    XCTAssertEqual(shelves.health?.heading, "Mini disk low")
    XCTAssertEqual(shelves.up[0].availability, "Downloading on Mini")
    XCTAssertEqual(shelves.up[1].availability, "Prioritized")

    let paused =
      #"{"status":"degraded","code":"sync_paused","message":"Waiting for Trakt sync"}"#
    XCTAssertEqual(
      try JSONDecoder().decode(CacheHealth.self, from: Data(paused.utf8)).heading,
      "Mini sync paused")
  }
}
