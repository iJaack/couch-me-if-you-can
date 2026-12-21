import AVFoundation
import XCTest

@testable import TVHub

#if DEBUG && targetEnvironment(simulator)
  @MainActor
  final class DownloadTests: XCTestCase {
    private func fixture(_ path: DownloadPath = .wifi) async throws -> (Screening, Title, URL) {
      let base = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
      addTeardownBlock { try? FileManager.default.removeItem(at: base) }
      let downloads = Downloads(base: base, watch: false)
      downloads.update(path)
      let model = Screening(downloads: downloads)
      model.client = Companion(
        pairing: try await Companion.pair(
          address: "http://127.0.0.1:19190", code: "012345ABCDEF"))
      await model.refresh()
      return (model, try XCTUnwrap(model.shelves.featured), base)
    }

    private func waitFor(
      _ condition: () -> Bool, timeout: Double = 14,
      file: StaticString = #filePath, line: UInt = #line
    ) async throws {
      let until = Date().addingTimeInterval(timeout)
      while !condition() && Date() < until { try await Task.sleep(for: .milliseconds(50)) }
      XCTAssertTrue(condition(), "State did not arrive within \(timeout)s", file: file, line: line)
      if !condition() { throw HubError.timeout }
    }

    func testFourNetworkCombinationsAndUnknownCosts() {
      for (wifi, cell, expected) in [
        (true, true, DownloadPath.wifi), (true, false, .wifi),
        (false, true, .cellular), (false, false, .offline),
      ] {
        XCTAssertEqual(
          DownloadPath.classify(
            connected: wifi || cell,
            wifi: wifi, cellular: cell, limited: false), expected)
      }
      XCTAssertEqual(
        DownloadPath.classify(
          connected: true, wifi: false,
          cellular: false, limited: false), .limited)
      XCTAssertEqual(
        DownloadPath.classify(
          connected: true, wifi: true,
          cellular: false, limited: true), .limited)
      XCTAssertEqual(
        DownloadPath.classify(
          connected: false, wifi: true,
          cellular: true, limited: false), .offline)
    }

    func testCapacityAndFailures() throws {
      XCTAssertNoThrow(try DownloadSize.check(10_000_000, available: 30_000_000))
      XCTAssertThrowsError(try DownloadSize.check(20_000_000, available: 30_000_000)) {
        XCTAssertEqual($0 as? HubError, .space(6_777_216))
      }
      XCTAssertEqual(HubError.connection(CocoaError(.fileWriteOutOfSpace)), .space(0))
      XCTAssertEqual(HubError.connection(URLError(.timedOut)), .timeout)
      XCTAssertEqual(HubError.connection(URLError(.networkConnectionLost)), .network)
      XCTAssertEqual(HubError.connection(URLError(.dataNotAllowed)), .offline)
      for (status, issue) in [
        (401, HubError.expired), (403, .identity), (404, .unavailable),
        (409, .session), (503, .service), (206, .service), (302, .service), (200, .invalid),
      ] {
        let response = try XCTUnwrap(
          HTTPURLResponse(
            url: URL(string: "https://example.invalid")!,
            statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "text/html"]))
        XCTAssertThrowsError(try Companion.length(response)) {
          XCTAssertEqual($0 as? HubError, issue)
        }
      }
    }

    func testHandoffConsentAndCancel() async throws {
      let (model, title, _) = try await fixture()
      let dl = model.downloads
      let client = try XCTUnwrap(model.client)
      for allowed in [true, false] {
        let request = try client.mediaRequest(title, session: UUID().uuidString, cellular: allowed)
        XCTAssertEqual(request.allowsCellularAccess, allowed)
        XCTAssertEqual(request.allowsExpensiveNetworkAccess, allowed)
        XCTAssertEqual(request.allowsConstrainedNetworkAccess, allowed)
      }
      dl.start(title)
      try await waitFor { (dl.jobs[title.id]?.received ?? 0) > 0 }
      XCTAssertFalse(dl.ready(title))
      dl.update(.cellular)
      XCTAssertEqual(dl.jobs[title.id]?.phase, .waiting)
      XCTAssertEqual(dl.panel, .manage(title))
      let previous = dl.jobs[title.id]?.received
      try await Task.sleep(for: .milliseconds(300))
      XCTAssertEqual(dl.jobs[title.id]?.received, previous)
      dl.update(.wifi)
      try await waitFor { dl.jobs[title.id]?.phase == .receiving }
      XCTAssertTrue(dl.jobs[title.id]?.restarted == true)
      dl.pause(title)
      dl.update(.offline)
      dl.update(.cellular)
      XCTAssertEqual(dl.jobs[title.id]?.phase, .paused)
      dl.start(title)
      try await waitFor { dl.jobs[title.id]?.phase == .waiting }
      XCTAssertEqual(dl.jobs[title.id]?.total, title.bytes)
      dl.start(title, cellular: true)
      try await waitFor { (dl.jobs[title.id]?.received ?? 0) > 0 }
      dl.update(.offline)
      XCTAssertEqual(dl.jobs[title.id]?.phase, .offline)
      dl.update(.cellular)
      try await waitFor { dl.jobs[title.id]?.phase == .receiving }
      let other = try XCTUnwrap(model.shelves.up.last)
      dl.start(other)
      try await waitFor { dl.jobs[other.id]?.phase == .waiting }
      XCTAssertEqual(dl.jobs[other.id]?.allowCellular, false)
      dl.cancel(other)
      dl.cancel(title)
      try await Task.sleep(for: .milliseconds(350))
      XCTAssertTrue(dl.titles.isEmpty)
      XCTAssertNil(dl.localURL(title))
    }

    func testRelaunchOfflineAfterRevocationSeekAndRemove() async throws {
      let (model, _, base) = try await fixture()
      let title = try XCTUnwrap(model.shelves.up.first { $0.id == "e-2-2-1" })
      let client = try XCTUnwrap(model.client)
      model.downloads.start(title)
      try await waitFor { model.downloads.ready(title) }
      let url = try XCTUnwrap(model.downloads.localURL(title))
      let folder = url.deletingLastPathComponent().deletingLastPathComponent()
      XCTAssertTrue(
        try folder.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup == true)
      let info = try Data(contentsOf: url.deletingLastPathComponent().appending(path: "info.json"))
      XCTAssertFalse(String(decoding: info, as: UTF8.self).contains(client.pairing.token))
      try await client.disconnect()
      let dl = Downloads(base: base, watch: false)
      dl.update(.offline)
      let cold = Screening(downloads: dl)
      cold.client = client
      XCTAssertEqual(dl.available, [title])
      let duration = try await AVURLAsset(url: url).load(.duration).seconds
      cold.snapshot.progress[title.id] = ProgressMark(seconds: 9, duration: duration, date: Date())
      dl.unavailable(title)
      if title.captions?.contains("ita") == true {
        cold.snapshot.tracks = [title.trackKey: TrackPreferences(subtitles: "vtt-ita")]
      }
      cold.start(title)
      XCTAssertEqual(cold.playbackFile, url)
      let playback = Playback()
      let run = Task { await playback.run(title, model: cold) }
      defer { run.cancel() }
      try await waitFor { playback.seconds > 9.2 }
      if title.captions?.contains("ita") == true {
        try await waitFor { playback.tracks.caption(at: 10) == "Il viaggio continua" }
      }
      if title.captions?.contains("spa") == true {
        try await waitFor { playback.tracks.options[.subtitles]?.contains { $0.id == "vtt-spa" } == true }
        let spanish = try XCTUnwrap(playback.tracks.options[.subtitles]?.first { $0.id == "vtt-spa" })
        XCTAssertEqual(spanish.name, "Español")
        playback.tracks.select(spanish, kind: .subtitles, title: title, model: cold)
        XCTAssertEqual(playback.tracks.caption(at: 10), "El viaje continúa")
      }
      XCTAssertNil(playback.error)
      dl.update(.wifi)
      dl.update(.offline)
      playback.setPlaying(false)
      playback.seek(0.35)
      try await waitFor {
        abs(playback.player.currentTime().seconds - 0.35 * playback.duration) < 0.4
      }
      run.cancel()
      await run.value
      dl.remove(title)
      XCTAssertFalse(dl.ready(title))
      XCTAssertFalse(FileManager.default.fileExists(atPath: url.path))
      XCTAssertEqual(cold.position(title), 0.35, accuracy: 0.03)
      XCTAssertTrue(dl.missing.contains(title.id))
      cold.playing = nil
      cold.start(title)
      XCTAssertEqual(dl.panel, .streamIssue(title, .unavailable))
      XCTAssertNil(cold.playing)
    }

    func testCorruptionIncludingSameLengthAndRepair() async throws {
      let (model, title, base) = try await fixture()
      let dl = model.downloads
      dl.start(title)
      try await waitFor { dl.ready(title) }
      let url = try XCTUnwrap(dl.localURL(title))
      let bytes = try FileHandle(forUpdating: url)
      let length = try bytes.seekToEnd()
      try bytes.seek(toOffset: length - 10)
      let original = try XCTUnwrap(bytes.read(upToCount: 1)?.first)
      try bytes.seek(toOffset: length - 10)
      try bytes.write(contentsOf: Data([original ^ 1]))
      try bytes.close()
      model.start(title)
      let player = Playback()
      await player.run(title, model: model)
      XCTAssertEqual(player.failure, .damaged)
      XCTAssertFalse(dl.ready(title))
      XCTAssertTrue(dl.damaged.contains(title.id))
      model.playing = nil
      model.start(title)
      XCTAssertNil(model.playing)
      XCTAssertEqual(dl.panel, .manage(title))
      dl.start(title)
      try await waitFor { dl.ready(title) }
      XCTAssertTrue(dl.damaged.isEmpty)
      try Data([0, 1, 2]).write(to: url)
      let restored = Downloads(base: base, watch: false)
      restored.attach(try XCTUnwrap(model.client))
      XCTAssertFalse(restored.ready(title))
      XCTAssertTrue(restored.damaged.contains(title.id))
      try FileManager.default.removeItem(at: url)
      XCTAssertNil(dl.localURL(title))
      let separate = Downloads(base: base, watch: false)
      separate.attach(
        Companion(
          pairing: Pairing(
            origin: URL(string: "https://other.example.ts.net:10443")!, token: "fixture")))
      XCTAssertTrue(separate.titles.isEmpty)
      try dl.erase()
      XCTAssertFalse(FileManager.default.fileExists(atPath: url.deletingLastPathComponent().path))
    }

    func testEpisodeIsStoredByExactIdentityAndSurvivesCatalogueEviction() async throws {
      let (model, _, _) = try await fixture()
      let dl = model.downloads
      let episode = try XCTUnwrap(model.shelves.all.first { $0.id == "e-2-2-1" })
      let next = Title(
        id: "e-2-2-2", name: episode.name, status: "Ready", synopsis: "",
        imdb: episode.imdb, season: 2, episodeNumber: 2)
      dl.start(episode)
      dl.update(.cellular)
      try await waitFor { dl.jobs[episode.id]?.phase == .waiting }
      XCTAssertGreaterThan(dl.jobs[episode.id]?.total ?? 0, 0)
      dl.update(.wifi)
      try await waitFor { dl.ready(episode) }
      XCTAssertFalse(dl.ready(next))
      XCTAssertNil(dl.localURL(next))
      let evicted = Title(id: episode.id, name: episode.name, status: "Unavailable", synopsis: "")
      dl.reconcile([evicted], previous: [episode])
      dl.update(.offline)
      model.start(evicted)
      XCTAssertNotNil(model.playbackFile)
      XCTAssertEqual(dl.available, [episode])
      dl.remove(episode)
      XCTAssertEqual(dl.availability(evicted), HubError.unavailable.title)
    }

    func testLeaseErrorsAndOfflineRecovery() async throws {
      let (model, title, _) = try await fixture()
      let dl = model.downloads
      for (id, issue) in [("e-5-1-1", HubError.identity), ("m-6", .session), ("m-8", .unavailable)]
      {
        let item = try XCTUnwrap(model.shelves.all.first { $0.id == id })
        dl.start(item)
        try await waitFor { dl.jobs[id]?.phase == .failed(issue) }
        XCTAssertEqual(dl.missing.contains(id), issue == .unavailable)
        dl.cancel(item)
      }
      dl.update(.offline)
      dl.start(title)
      XCTAssertEqual(dl.jobs[title.id]?.phase, .offline)
      model.start(title)
      XCTAssertNil(model.playing)
      XCTAssertEqual(dl.panel, .streamIssue(title, .offline))
      try await model.client?.disconnect()
      dl.update(.wifi)
      try await waitFor { dl.jobs[title.id]?.phase == .failed(.expired) }
      XCTAssertFalse(dl.ready(title))
    }

    func testNoPartialOnRelaunchOrLateCancellation() async throws {
      let (model, title, base) = try await fixture(.cellular)
      let dl = model.downloads
      let client = try XCTUnwrap(model.client)
      dl.start(title, cellular: true)
      try await waitFor { (dl.jobs[title.id]?.received ?? 0) > 0 }
      dl.pause(title)
      let restored = Downloads(base: base, watch: false)
      restored.attach(client)
      XCTAssertEqual(restored.jobs[title.id]?.phase, .paused)
      XCTAssertEqual(restored.jobs[title.id]?.allowCellular, false)
      XCTAssertNil(restored.localURL(title))
      restored.update(.wifi)
      restored.start(title)
      try await waitFor { (restored.jobs[title.id]?.percent ?? 0) > 90 }
      restored.cancel(title)
      try await Task.sleep(for: .seconds(1))
      XCTAssertNil(restored.localURL(title))
      XCTAssertTrue(restored.titles.isEmpty)
      dl.start(title, cellular: true)
      try await waitFor { (dl.jobs[title.id]?.received ?? 0) > 0 }
      try dl.erase()
      try await Task.sleep(for: .milliseconds(350))
      XCTAssertTrue(dl.files.isEmpty)
      XCTAssertTrue(dl.jobs.isEmpty)
    }

    func testStreamBreakAndRetry() async throws {
      let (model, _, _) = try await fixture()
      let title = try XCTUnwrap(model.shelves.up.first { $0.id == "e-2-2-1" })
      let dl = model.downloads
      model.start(title)
      let stream = Playback()
      let running = Task { await stream.run(title, model: model) }
      defer { running.cancel() }
      try await waitFor { stream.seconds > 0.4 }
      dl.update(.offline)
      await running.value
      XCTAssertEqual(stream.failure, .offline)
      let saved = model.position(title)
      XCTAssertGreaterThan(saved, 0)
      dl.update(.cellular)
      stream.playing = true
      let retry = Task { await stream.run(title, model: model) }
      defer { retry.cancel() }
      try await waitFor { stream.fraction > saved && stream.failure == nil }
    }
  }
#endif
