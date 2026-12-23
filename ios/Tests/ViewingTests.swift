import AVKit
import XCTest

@testable import TVHub

@MainActor
final class ViewingTests: XCTestCase {
  func testIntroRangeAndTitlePersistence() throws {
    let intro = IntroRange(start: 5, end: 18)
    XCTAssertTrue(intro.contains(5, duration: 22))
    XCTAssertTrue(intro.contains(17.49, duration: 22))
    XCTAssertFalse(intro.contains(4.99, duration: 22))
    XCTAssertFalse(intro.contains(17.5, duration: 22))
    XCTAssertFalse(intro.contains(10, duration: 21.99))
    XCTAssertFalse(intro.contains(.nan, duration: 22))
    XCTAssertFalse(intro.contains(10, duration: .infinity))
    XCTAssertFalse(IntroRange(start: -1, end: 18).contains(10, duration: 22))
    XCTAssertFalse(IntroRange(start: 5, end: 9).contains(6, duration: 22))
    XCTAssertFalse(IntroRange(start: 5, end: .nan).contains(6, duration: 22))

    var episode = Title(id: "e-1-2-3", name: "Series", status: "Ready", synopsis: "")
    let encoder = JSONEncoder()
    let decoder = JSONDecoder()
    XCTAssertNil(try decoder.decode(Title.self, from: encoder.encode(episode)).intro)
    episode.intro = intro
    XCTAssertEqual(try decoder.decode(Title.self, from: encoder.encode(episode)).intro, intro)
  }

  func testSkipPreservesPlaybackIntentAndHonorsGuards() {
    let playback = Playback()
    playback.duration = 90
    playback.seconds = 5
    playback.skip(to: 18)
    XCTAssertEqual(playback.seconds, 5)
    playback.loading = false
    playback.scrubbing = true
    playback.skip(to: 18)
    XCTAssertEqual(playback.seconds, 5)
    playback.scrubbing = false
    playback.failure = .damaged
    playback.skip(to: 18)
    XCTAssertEqual(playback.seconds, 5)
    playback.failure = nil
    playback.playing = false
    playback.skip(to: 18)
    XCTAssertEqual(playback.seconds, 18)
    XCTAssertFalse(playback.playing)
    XCTAssertFalse(playback.ended)
  }

  func testOnlyNaturalEndMarksPlaybackEndedAndReplayResetsIt() {
    let playback = Playback()
    playback.duration = 90
    playback.loading = false
    playback.finishPlayback()
    XCTAssertEqual(playback.seconds, 90)
    XCTAssertTrue(playback.ended)
    XCTAssertFalse(playback.playing)

    playback.setPlaying(true)
    XCTAssertEqual(playback.seconds, 0)
    XCTAssertFalse(playback.ended)

    playback.seek(1)
    playback.finishPlayback()
    XCTAssertFalse(playback.ended)
    playback.seek(0.9)
    playback.finishPlayback()
    XCTAssertTrue(playback.ended)
  }

  func testLiveChannelDecodesFixtureAndResolvesGuide() throws {
    let payload = Data("""
      {"id":"live.fixture","name":"Fixture News","number":"5","logo":null,"quality":"720p",
       "stream":"https://live.example.test/index.m3u8","country":"IT","categories":[],
       "schedule":[[100,200,"Current"],[200,300,"Next"]],"expiresAt":350}
      """.utf8)
    let channel = try JSONDecoder().decode(LiveChannel.self, from: payload)
    XCTAssertTrue(channel.available(at: 349))
    XCTAssertFalse(channel.available(at: 350))
    XCTAssertEqual(channel.programmes(at: 100).current?.title, "Current")
    XCTAssertEqual(channel.programmes(at: 100).next?.title, "Next")
    XCTAssertEqual(channel.programmes(at: 200).current?.title, "Next")
    XCTAssertNil(channel.programmes(at: 300).current)
    XCTAssertNil(channel.logoURL)
    let restored = try JSONDecoder().decode(LiveChannel.self, from: JSONEncoder().encode(channel))
    XCTAssertEqual(restored.programmes(at: 200).current?.title, "Next")
  }

  func testBackgroundPausesWhenPictureIsUnavailable() {
    let picture = PictureSession()
    var paused = false
    picture.scene(.inactive) { paused = true }
    XCTAssertFalse(paused)
    picture.scene(.background) { paused = true }
    XCTAssertTrue(paused)
    picture.enter()
    XCTAssertFalse(picture.presenting)
    XCTAssertNotNil(picture.message)
    print(
      "AVKit Picture in Picture supported on this runtime:",
      AVPictureInPictureController.isPictureInPictureSupported())
  }

  func testDoubleTapZones() {
    XCTAssertEqual(
      [0, 0.44, 0.45, 0.5, 0.55, 0.56, 1].map { Playback.jump(at: $0) },
      [-10, -10, 0, 0, 0, 10, 10])
  }

  func testNextEpisodeUsesTheSameSeriesAndPlayableCopiesOnly() {
    func episode(_ id: String, _ season: Int, _ number: Int, aired: Bool = true) -> Title {
      Title(
        id: "e-\(id)-\(season)-\(number)", name: "Series", status: "Ready", synopsis: "",
        season: season, episodeNumber: number, aired: aired)
    }
    let current = episode("9", 1, 3)
    let available = episode("9", 1, 5)
    let other = episode("10", 1, 4)
    let later = episode("9", 2, 1)
    let all = [later, other, episode("9", 1, 1), episode("9", 1, 4, aired: false), available]
    XCTAssertEqual(current.nextEpisode(in: all) { _ in true }, available)
    XCTAssertEqual(current.nextEpisode(in: all) { $0 != available }, later)
    XCTAssertNil(current.nextEpisode(in: all) { _ in false })
    XCTAssertEqual(available.trackKey, current.trackKey)
    XCTAssertNotEqual(other.trackKey, current.trackKey)
  }

  func testAutoNextNeverSkipsAnEpisode() {
    func episode(_ season: Int, _ number: Int) -> Title {
      Title(id: "e-9-\(season)-\(number)", name: "Show", status: "Ready", synopsis: "",
        season: season, episodeNumber: number)
    }
    let model = Screening(downloads: Downloads(watch: false))
    model.downloads.update(.wifi)
    model.route = .home
    let current = episode(1, 1)
    model.snapshot.shelves = Shelves()
    model.snapshot.shelves.up = [current, episode(1, 4)]
    XCTAssertEqual(model.nextEpisode(after: current)?.id, "e-9-1-4")
    XCTAssertNil(model.autoNextEpisode(after: current))
    model.snapshot.shelves.up.append(episode(1, 2))
    XCTAssertEqual(model.autoNextEpisode(after: current)?.id, "e-9-1-2")
    model.snapshot.shelves.following = [current.id: episode(2, 1)]
    XCTAssertEqual(model.autoNextEpisode(after: current)?.id, "e-9-2-1")
  }

  func testClosingPictureClearsPlayerState() {
    let model = Screening(downloads: Downloads(watch: false))
    let movie = Title(id: "m-1", name: "Film", status: "Ready", synopsis: "")
    model.playing = movie
    model.inPicture = true
    model.playing = nil
    XCTAssertFalse(model.inPicture)
    XCTAssertNil(model.restartOnReturn)
  }

  func testGuideAndDestinations() {
    let channel = Channel(id: "one", name: "One", number: 1, program: "Film", start: 5, end: 9)
    XCTAssertFalse(channel.live(at: 4))
    XCTAssertTrue(channel.live(at: 5))
    XCTAssertFalse(channel.live(at: 9))
    let links = Provider.options(
      ["netflix", "netflix:81111111", "netflix:bad", "apple:bad", "other"],
      kind: .movie)
    XCTAssertEqual(
      links.map(\.url.absoluteString),
      ["https://www.netflix.com/title/81111111", "https://tv.apple.com/"])
    XCTAssertEqual(links.map(\.exact), [true, false])
  }

  func testWebVTTTimingAndDecoration() {
    let sample =
      "WEBVTT\r\n\r\n1\r\n00:04.000 --> 00:06.100 align:start\r\n<i>One</i> &amp; two\r\n\r\n00:05.000 --> 00:03.200\r\nBad"
    XCTAssertEqual(Caption.parse(sample), [Caption(start: 4, end: 6.1, text: "One & two")])
    XCTAssertTrue(Caption.parse("not a movie").isEmpty)
  }

  #if DEBUG && targetEnvironment(simulator)
    func testFutureLanguageSelectsBothTracks() async throws {
      let model = Screening(downloads: Downloads(watch: false))
      model.downloads.update(.wifi)
      model.client = Companion(
        pairing: try await Companion.pair(address: "http://127.0.0.1:19190", code: "012345ABCDEF"))
      await model.refresh()
      guard model.shelves.capabilities != nil else { return }
      let first = try XCTUnwrap(model.shelves.up.first { $0.id == "e-2-2-1" })
      let next = try XCTUnwrap(model.nextEpisode(after: first))
      model.snapshot.shelves.futureLanguages = ["2": "ita"]
      model.snapshot.shelves.futureLanguageAfter = ["2": [2, 1]]
      model.snapshot.tracks = [next.trackKey: TrackPreferences(subtitles: "off")]
      XCTAssertNil(model.shelves.playbackLanguage(for: first))
      XCTAssertEqual(model.shelves.playbackLanguage(for: next), "ita")
      let playback = Playback()
      let runner = Task { await playback.run(next, model: model) }
      defer { runner.cancel() }
      for _ in 0..<90 {
        if playback.tracks.current[.subtitles] == "vtt-ita" { break }
        try await Task.sleep(for: .milliseconds(120))
      }
      XCTAssertTrue(playback.tracks.current[.audio]?.hasPrefix("it") == true)
      XCTAssertEqual(playback.tracks.caption(at: 20), "Il viaggio continua")
      XCTAssertEqual(model.snapshot.tracks?[next.trackKey]?.subtitles, "off")
      runner.cancel()
      await runner.value
    }

    func testNaturalEndNotificationStillWorksAfterReplay() async throws {
      let model = Screening(downloads: Downloads(watch: false))
      model.downloads.update(.wifi)
      model.client = Companion(
        pairing: try await Companion.pair(address: "http://127.0.0.1:19190", code: "012345ABCDEF"))
      await model.refresh()
      let title = try XCTUnwrap(model.shelves.up.first { $0.id == "e-2-2-1" })
      let playback = Playback()
      let runner = Task { await playback.run(title, model: model) }
      defer { runner.cancel() }
      for _ in 0..<90 where playback.loading {
        try await Task.sleep(for: .milliseconds(100))
      }
      XCTAssertNil(playback.error)
      let duration = playback.duration
      guard duration > 2 else { XCTFail("Fixture did not load"); return }

      playback.seek(1)
      try await Task.sleep(for: .milliseconds(750))
      XCTAssertFalse(playback.ended)

      for _ in 0..<2 {
        playback.seek((duration - 0.8) / duration)
        playback.setPlaying(true)
        for _ in 0..<50 where !playback.ended {
          try await Task.sleep(for: .milliseconds(100))
        }
        XCTAssertTrue(playback.ended)
        XCTAssertFalse(playback.playing)
      }
      runner.cancel()
      await runner.value
    }

    func testFixtureControlsAndTracks() async throws {
      let model = Screening(downloads: Downloads(watch: false))
      model.downloads.update(.wifi)
      let client = Companion(
        pairing: try await Companion.pair(address: "http://127.0.0.1:19190", code: "012345ABCDEF"))
      model.client = client
      await model.refresh()
      let video = try XCTUnwrap(model.shelves.featured)
      if model.shelves.capabilities == nil {
        XCTAssertNil(model.pin(video))
        XCTAssertNil(model.shelves.guide)
        return
      }
      XCTAssertEqual(model.shelves.guide?.first?.number, 1)
      let first = try XCTUnwrap(model.shelves.up.first(where: { $0.id == "e-2-2-1" }))
      XCTAssertEqual(first.intro, IntroRange(start: 5, end: 18))
      XCTAssertTrue(model.shelves.capabilities?.contains("skip-intro") == true)
      XCTAssertEqual(model.nextEpisode(after: first)?.id, "e-2-2-2")
      let services = try await client.providers(first)
      XCTAssertEqual(services.map(\.id), ["netflix", "prime", "apple"])
      model.downloads.update(.offline)
      XCTAssertNil(model.nextEpisode(after: first))
      model.downloads.update(.wifi)
      for desired in [true, false] {
        await model.keep(video, pinned: desired)
        XCTAssertEqual(model.pin(video), desired)
      }
      model.start(video)
      model.inPicture = true
      model.start(video, restart: true)
      XCTAssertTrue(model.inPicture)
      XCTAssertEqual(model.restartOnReturn, true)
      model.playing = nil
      XCTAssertNil(model.restartOnReturn)
      let rooms = try await client.rooms()
      let room = try XCTUnwrap(rooms.first { $0.id == "study" })
      let request = try await client.prepare("channel-1", on: room)
      try await client.launch("channel-1", on: room, confirmation: request.confirmation)
      do {
        try await client.launch("channel-1", on: room, confirmation: request.confirmation)
        XCTFail("Already used confirmation accepted")
      } catch {}
      let playback = Playback()
      let runner = Task { await playback.run(video, model: model) }
      defer { runner.cancel() }
      for _ in 0..<90 {
        if playback.seconds > 0.3 && playback.tracks.options[.subtitles] != nil { break }
        try await Task.sleep(for: .milliseconds(120))
      }
      XCTAssertNil(playback.error)
      playback.setPlaying(false)
      playback.seek(0)
      XCTAssertEqual(playback.jump(at: 0.1), -10)
      XCTAssertEqual(playback.seconds, 0)
      XCTAssertEqual(playback.jump(at: 0.9), 10)
      XCTAssertEqual(playback.jump(at: 0.95), 10)
      XCTAssertEqual(playback.seconds, 20, accuracy: 0.01)
      try await Task.sleep(for: .milliseconds(600))
      XCTAssertEqual(playback.player.currentTime().seconds, 20, accuracy: 0.4)
      XCTAssertFalse(playback.playing)
      let tracks = playback.tracks
      let audio = try XCTUnwrap(tracks.options[.audio]?.first { $0.id != tracks.current[.audio] })
      tracks.select(audio, kind: .audio, title: video, model: model)
      XCTAssertEqual(tracks.current[.audio], audio.id)
      let sidecar = try XCTUnwrap(tracks.options[.subtitles]?.first { $0.sidecar == "ita" })
      tracks.select(sidecar, kind: .subtitles, title: video, model: model)
      XCTAssertEqual(tracks.caption(at: 20), "Il viaggio continua")
      XCTAssertNil(tracks.caption(at: 43))
      XCTAssertEqual(model.snapshot.tracks?[video.trackKey]?.audio, audio.id)
      XCTAssertEqual(model.snapshot.tracks?[video.trackKey]?.subtitles, sidecar.id)
      playback.seek(0.99)
      playback.jump(at: 1)
      XCTAssertEqual(playback.seconds, playback.duration)
      runner.cancel()
      await runner.value
    }
  #endif
}
