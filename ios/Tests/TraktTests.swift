import XCTest

@testable import TVHub

@MainActor
final class TraktTests: XCTestCase {
  private func screen() -> Screening {
    let model = Screening(downloads: Downloads(watch: false))
    model.receive(TraktActivity(account: "one", available: true))
    return model
  }

  private let episode = Title(
    id: "e-42-2-1", name: "Series", status: "Ready", synopsis: "",
    season: 2, episodeNumber: 1)
  private let movie = Title(id: "m-5", name: "Movie", status: "Ready", synopsis: "")

  #if DEBUG && targetEnvironment(simulator)
    func testTwoPairedClientsAndOfflineRecovery() async throws {
      func paired() async throws -> Screening {
        let model = screen()
        model.downloads.update(.wifi)
        model.client = Companion(
          pairing: try await Companion.pair(
            address: "http://127.0.0.1:19190", code: "012345ABCDEF"))
        await model.refresh()
        return model
      }
      let phone = try await paired()
      try XCTSkipUnless(
        phone.account == "debug-household", "Use the --trakt fixture for two clients")
      let other = try await paired()
      let feature = try XCTUnwrap(phone.shelves.featured)
      let episode = try XCTUnwrap(phone.shelves.up.first(where: { $0.id == "e-2-2-1" }))
      let first = try XCTUnwrap(phone.plays.first)
      XCTAssertTrue(phone.isSaved(feature))
      XCTAssertEqual(phone.personalRating(episode.id), 7)
      XCTAssertEqual(phone.personalRating("s-2"), 8)
      XCTAssertEqual(phone.plays.count, 2)
      phone.downloads.update(.offline)
      phone.toggle(feature)
      phone.enqueue("rate", key: episode.id, title: episode, rating: 10)
      phone.enqueue("remove", key: first.id, history: first.historyId)
      phone.enqueue("pause", key: feature.id, position: 19, duration: 42)
      await phone.syncActivity()
      XCTAssertEqual(phone.localChanges.count, 4)
      XCTAssertTrue(other.isSaved(feature))
      phone.downloads.update(.wifi)
      for _ in 0..<80 {
        await phone.syncActivity()
        if phone.localChanges.isEmpty && !phone.syncingActivity { break }
        try await Task.sleep(for: .milliseconds(50))
      }
      XCTAssertTrue(phone.localChanges.isEmpty)
      await other.syncActivity()
      XCTAssertFalse(other.isSaved(feature))
      XCTAssertEqual(other.personalRating(episode.id), 10)
      XCTAssertEqual(other.personalRating("s-2"), 8)
      XCTAssertEqual(other.plays.count, 1)
      XCTAssertNotEqual(other.plays.first?.historyId, first.historyId)
      XCTAssertEqual(other.snapshot.progress[feature.id]?.seconds, 19)
      other.enqueue("finish", key: feature.id)
      await other.syncActivity()
      await phone.syncActivity()
      XCTAssertNil(phone.snapshot.progress[feature.id])
      XCTAssertEqual(phone.plays.first?.id, feature.id)
    }
  #endif

  func testQueueRestorationAndAccountBoundary() async throws {
    let model = screen()
    model.toggle(episode)
    XCTAssertEqual(model.localChanges.first?.key, "s-42")
    XCTAssertTrue(model.isSaved(episode))
    model.enqueue("rate", key: episode.id, title: episode, rating: 7)
    model.enqueue("rate", key: "s-42", title: episode, rating: 9)
    let restored = screen()
    restored.snapshot = try JSONDecoder().decode(
      Snapshot.self, from: JSONEncoder().encode(model.snapshot))
    XCTAssertEqual(restored.personalRating(episode.id), 7)
    XCTAssertEqual(restored.personalRating("s-42"), 9)
    restored.receive(TraktActivity(account: "other", available: true))
    XCTAssertFalse(restored.isSaved(episode))
    XCTAssertTrue(restored.localChanges.isEmpty)
    restored.receive(TraktActivity(account: "", available: false))
    restored.toggle(movie)
    XCTAssertTrue(restored.localChanges.isEmpty)
    XCTAssertEqual(restored.saved, [movie])
    restored.receive(TraktActivity(account: "one", available: true))
    XCTAssertEqual(restored.localChanges.map(\.request), model.localChanges.map(\.request))
  }

  func testOnlySelectedImportRetiresAfterConfirmation() async {
    let model = screen()
    let old = Title(
      id: "imdb-tt1234567", name: "Movie", status: "Unavailable", synopsis: "", imdb: "tt1234567")
    model.snapshot.saved = [episode, old]
    XCTAssertTrue(model.localChanges.isEmpty)
    model.snapshot.imports = [
      TraktEvent(account: "one", op: "save", key: "movie-tt1234567", title: old, imported: true)
    ]
    model.receive(TraktActivity(account: "one", available: false))
    XCTAssertEqual(model.saved.count, 2)
    model.receive(
      TraktActivity(
        account: "one", available: true, watchlist: [movie],
        aliases: ["movie-tt1234567": "m-5"]))
    XCTAssertEqual(model.saved, [episode])
    XCTAssertTrue(model.isSaved(old))
    model.toggle(movie)
    XCTAssertEqual(model.privateSaves, [episode])
    XCTAssertTrue(model.watchlist.isEmpty)
  }

  func testPlayRemovalAffectsOneTimestampAndSurvivesLargeIDs() async throws {
    let model = screen()
    var old = movie
    old.historyId = "576460752303423488"
    var newer = movie
    newer.historyId = "576460752303423489"
    model.receive(TraktActivity(account: "one", available: true, history: [newer, old]))
    model.enqueue("remove", key: movie.id, history: newer.historyId)
    XCTAssertEqual(model.plays.map(\.historyId), [old.historyId])
    let event = try XCTUnwrap(model.localChanges.first)
    model.receive(
      TraktActivity(
        account: "one", available: true, history: [newer, old], pending: 1, changes: [event]))
    model.snapshot.outbox = []
    XCTAssertEqual(model.plays.map(\.historyId), [old.historyId])
  }

  func testConflictBlocksOverwriteAndSupportsBothChoices() async throws {
    let model = screen()
    let point = SharedPoint(position: 65, duration: 100, source: "TV", at: 41)
    let state = TraktActivity(account: "one", available: true, progress: ["m-5": point])
    model.snapshot.progress["m-5"] = ProgressMark(
      seconds: 9, duration: 100, date: Date(timeIntervalSince1970: 22))
    let conflict = TraktEvent(
      account: "one", op: "pause", key: "m-5", position: 9, duration: 100, offline: true)
    model.snapshot.conflicts = [conflict]
    model.receive(state)
    XCTAssertEqual(model.position(movie), 0.09, accuracy: 0.001)
    model.resolve(conflict, usePhone: false)
    XCTAssertEqual(model.position(movie), 0.65, accuracy: 0.001)
    XCTAssertTrue(model.localChanges.isEmpty)
    model.snapshot.conflicts = [conflict]
    model.resolve(conflict, usePhone: true)
    let replacement = try XCTUnwrap(model.localChanges.first)
    XCTAssertEqual(replacement.position, 9)
    XCTAssertEqual(replacement.replace, true)
    XCTAssertNotEqual(replacement.id, conflict.id)
    model.enqueue("position", key: movie.id, position: 25, duration: 100)
    model.enqueue("finish", key: movie.id)
    XCTAssertEqual(model.localChanges.map(\.op), ["finish"])
  }

  func testWatchedTitlesLeaveThePhoneUnlessDownloadedForARewatch() async throws {
    let base = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
    addTeardownBlock { try? FileManager.default.removeItem(at: base) }
    let origin = try XCTUnwrap(URL(string: "https://mini.example.ts.net:10443"))
    let store = OfflineStore(base: base, origin: origin)
    let asked = Date(timeIntervalSince1970: 1_000_030)
    func save(_ title: Title, requested: Date?) throws {
      let stage = try store.stage()
      try Data("video".utf8).write(to: stage.appending(path: "video.mp4"))
      try store.publish(
        OfflineFile(
          title: title, size: 5, hash: Data(count: 32),
          saved: requested == nil ? asked : asked.addingTimeInterval(9000), requested: requested),
        from: stage)
    }
    let kept = Title(id: "e-42-2-2", name: "Series", status: "Ready", synopsis: "")
    try save(episode, requested: asked)
    try save(movie, requested: nil)
    try save(kept, requested: asked)
    let downloads = Downloads(base: base, watch: false)
    downloads.attach(Companion(pairing: Pairing(origin: origin, token: "test")))
    let model = Screening(downloads: downloads)
    func receive(_ time: Double) {
      model.receive(
        TraktActivity(
          account: "one", available: true,
          history: [episode, movie].map {
            var play = $0
            play.watchedAt = time
            return play
          }))
    }
    receive(999_900)
    XCTAssertEqual(downloads.available.count, 3)
    model.playing = movie
    // The play shares a minute with the request, and precedes the end of the transfer.
    receive(999_960 + 60)
    XCTAssertFalse(downloads.ready(episode))
    XCTAssertFalse(FileManager.default.fileExists(atPath: store.directory(episode).path))
    XCTAssertTrue(downloads.ready(movie))
    model.playing = nil
    receive(999_960 + 60)
    XCTAssertEqual(downloads.available, [kept])
    XCTAssertEqual(Array(try store.restore().keys), [kept.id])
  }

  func testPlaybackThresholds() async {
    XCTAssertFalse(
      Playback.reachedWatchedCutoff(movie, seconds: 1019.99, duration: 1200, advanced: true))
    XCTAssertTrue(
      Playback.reachedWatchedCutoff(movie, seconds: 1020, duration: 1200, advanced: true))
    XCTAssertFalse(
      Playback.reachedWatchedCutoff(movie, seconds: 1200, duration: 1200, advanced: false))
    XCTAssertFalse(
      Playback.reachedWatchedCutoff(episode, seconds: 79.99, duration: 100, advanced: true))
    XCTAssertTrue(
      Playback.reachedWatchedCutoff(episode, seconds: 80, duration: 100, advanced: true))
    XCTAssertFalse(
      Playback.reachedWatchedCutoff(episode, seconds: 100, duration: 100, advanced: false))
  }
}
