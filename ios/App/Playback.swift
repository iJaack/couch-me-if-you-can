import AVFoundation
import SwiftUI

#if os(macOS)
struct VideoSurface: NSViewRepresentable {
  let player: AVPlayer
  let picture: PictureSession

  func makeNSView(context: Context) -> NSView {
    let view = NSView()
    view.wantsLayer = true
    let layer = AVPlayerLayer(player: player)
    view.layer = layer
    picture.attach(layer)
    return view
  }

  func updateNSView(_ view: NSView, context: Context) {
    (view.layer as? AVPlayerLayer)?.player = player
  }
}
#else
struct VideoSurface: UIViewRepresentable {
  let player: AVPlayer
  let picture: PictureSession

  final class Surface: UIView {
    override class var layerClass: AnyClass { AVPlayerLayer.self }
  }

  func makeUIView(context: Context) -> Surface {
    let view = Surface()
    if let layer = view.layer as? AVPlayerLayer {
      layer.player = player
      picture.attach(layer)
    }
    return view
  }

  func updateUIView(_ uiView: Surface, context: Context) {
    (uiView.layer as? AVPlayerLayer)?.player = player
  }
}

#endif

// Audio-session negotiation can block while routes change. A lease identifier
// prevents a late teardown from silencing a newer player.
actor MovieAudio {
  static let shared = MovieAudio()
  private var owner: UUID?

  func acquire(_ id: UUID) throws {
    #if os(iOS)
    let audio = AVAudioSession.sharedInstance()
    try audio.setCategory(.playback, mode: .moviePlayback)
    try audio.setActive(true)
    #endif
    owner = id
  }

  func release(_ id: UUID) {
    guard owner == id else { return }
    #if os(iOS)
    try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    #endif
    owner = nil
  }
}

@MainActor @Observable
final class Playback {
  let player = AVPlayer()
  let tracks = MediaTracks()
  var duration = 0.0
  var seconds = 0.0
  var playing = true
  var scrubbing = false
  var failure: HubError?
  var error: String? { failure?.localizedDescription }
  var loading = true
  var stalled = false
  var ended = false
  private var seekedToEnd = false
  private var seeking = false
  private var generation = UUID()
  private var seekID = UUID()
  private var reporting = false
  private var completed = false
  private var advanced = false

  static func reachedWatchedCutoff(
    _ title: Title, seconds: Double, duration: Double, advanced: Bool
  ) -> Bool {
    guard advanced, duration > 0, seconds > 0 else { return false }
    let remaining = duration - seconds
    if title.id.hasPrefix("e-") { return remaining <= 20 }
    return title.id.hasPrefix("m-") && remaining <= 180
  }

  var fraction: Double { duration > 0 ? min(max(seconds / duration, 0), 1) : 0 }

  func setPlaying(_ play: Bool) {
    if play && ended { seek(0) }
    playing = play
    if play && !scrubbing && !loading && error == nil { player.play() } else { player.pause() }
  }

  static func jump(at x: CGFloat) -> Double {
    x < 0.45 ? -10 : (x > 0.55 ? 10 : 0)
  }

  @discardableResult
  func jump(at x: CGFloat) -> Double {
    let delta = Self.jump(at: x)
    guard delta != 0, duration > 0, !loading, !scrubbing, failure == nil else { return 0 }
    seek((seconds + delta) / duration)
    return delta
  }

  func seek(_ value: Double) {
    guard duration > 0, value.isFinite else { return }
    seekedToEnd = value >= 1
    ended = false
    advanced = false
    seconds = max(0, min(value, 1)) * duration
    if scrubbing { return }
    let id = UUID()
    seekID = id
    seeking = true
    player.seek(
      to: CMTime(seconds: seconds, preferredTimescale: 600),
      toleranceBefore: .zero, toleranceAfter: .zero
    ) { [weak self] _ in
      Task { @MainActor in
        guard let self, self.seekID == id else { return }
        self.seeking = false
      }
    }
  }

  func skip(to targetSeconds: Double) {
    guard duration > 0, targetSeconds.isFinite, !loading, !scrubbing, failure == nil else { return }
    seek(targetSeconds / duration)
  }

  func finishPlayback() {
    seconds = duration
    setPlaying(false)
    ended = !seekedToEnd
  }

  func scrub(_ active: Bool) {
    scrubbing = active
    if active {
      player.pause()
    } else {
      seek(fraction)
      setPlaying(playing)
    }
  }

  func save(_ title: Title, model: Screening) {
    guard duration > 0, seconds > 0, !seeking, !scrubbing, !completed, model.client != nil else {
      return
    }
    if advanced, seconds < duration, playing || reporting {
      model.enqueue(
        playing ? "position" : "pause", key: title.id, title: title,
        position: seconds, duration: duration)
      if !playing { reporting = false }
    }
    model.snapshot.progress[title.id] = ProgressMark(
      seconds: seconds, duration: duration, date: Date())
    model.persist()
  }

  func run(_ title: Title, model: Screening) async {
    guard let client = model.client else { return }
    let id = UUID()
    generation = id
    let session = id.uuidString.lowercased()
    let local = model.playbackFile
    let loader = local == nil ? MediaLoader(client: client, title: title, session: session) : nil
    duration = 0
    seconds = 0
    ended = false
    seekedToEnd = false
    loading = true
    reporting = false
    advanced = false
    completed = false
    failure = nil
    stalled = false
    seeking = false
    scrubbing = false
    var leased = false
    defer {
      if id == generation {
        playing = false
        save(title, model: model)
        player.pause()
        player.replaceCurrentItem(with: nil)
      }
      loader?.cancel()
      Task { await MovieAudio.shared.release(id) }
      if leased {
        Task {
          try? await client.lease(title, session: session, action: "stop")
        }
      }
    }
    do {
      let item: AVPlayerItem
      if let local {
        guard let record = model.downloads.files[title.id] else { throw HubError.damaged }
        do {
          let hash = try await OfflineFile.inspect(local, size: record.size)
          guard hash == record.hash else { throw HubError.damaged }
        } catch { throw HubError.damaged }
        item = AVPlayerItem(url: local)
      } else if let loader {
        try await client.lease(title, session: session, action: "start")
        leased = true
        item = AVPlayerItem(asset: loader.makeAsset())
      } else {
        throw HubError.invalid
      }
      try Task.checkCancellation()
      try await MovieAudio.shared.acquire(id)
      try Task.checkCancellation()
      var didEnd = false
      let ending = Task { @MainActor in
        for await _ in NotificationCenter.default.notifications(
          named: AVPlayerItem.didPlayToEndTimeNotification, object: item
        ).map({ _ in true }) {
          didEnd = true
        }
      }
      defer { ending.cancel() }
      player.replaceCurrentItem(with: item)
      let trackLoad = Task { await tracks.load(item, title: title, model: model) }
      defer {
        trackLoad.cancel()
        tracks.reset()
      }
      var heartbeat = Date()
      var savedAt = Date()
      var lastMovement = Date()
      while id == generation {
        try Task.checkCancellation()
        if leased && model.downloads.path == .offline { throw HubError.offline }
        if item.status == .failed || player.status == .failed {
          throw loader?.failure ?? (leased ? HubError.invalid : .damaged)
        }
        if loading, item.status == .readyToPlay, item.duration.seconds.isFinite,
          item.duration.seconds > 0
        {
          duration = item.duration.seconds
          loading = false
          let resume = model.snapshot.progress[title.id]
          seconds = 0
          if let resume, abs(resume.duration - duration) <= 2, resume.seconds < duration {
            seconds = resume.seconds
          }
          if seconds > 0 { seek(fraction) }
          setPlaying(playing)
          lastMovement = Date()
        }
        if !loading && !scrubbing && !seeking {
          // System transport (including PiP) operates on the same player.
          // A buffering player still intends to play.
          let wantsPlayback = player.timeControlStatus != .paused
          if wantsPlayback != playing { playing = wantsPlayback }
          let actual = player.currentTime().seconds
          if actual.isFinite {
            let delta = actual - seconds
            if abs(delta) > 0.04 { lastMovement = Date() }
            if playing, delta > 0.04, delta < 3, !completed {
              advanced = true
              if !reporting, actual < duration {
                reporting = true
                model.enqueue(
                  "start", key: title.id, title: title, position: actual, duration: duration)
              }
            }
            seconds = max(0, min(actual, duration))
            if actual < duration - 1 && playing {
              didEnd = false
              seekedToEnd = false
              ended = false
            }
            let reachedEnd = didEnd && seconds >= duration - 0.05
            if !completed,
              Self.reachedWatchedCutoff(
                title, seconds: seconds, duration: duration, advanced: advanced)
            {
              completed = true
              reporting = false
              model.snapshot.progress[title.id] = nil
              model.enqueue("finish", key: title.id, title: title)
              model.persist()
            }
            if reachedEnd {
              didEnd = false
              finishPlayback()
            }
          }
          if Date().timeIntervalSince(savedAt) > 10 {
            save(title, model: model)
            savedAt = Date()
          }
        }
        if (!playing || scrubbing) && !loading { lastMovement = Date() }
        let idle = Date().timeIntervalSince(lastMovement)
        stalled = idle > 2
        if idle > 30 { throw loader?.failure ?? (leased ? HubError.timeout : .damaged) }
        if leased, Date().timeIntervalSince(heartbeat) > 35 {
          try await client.lease(title, session: session, action: "heartbeat")
          heartbeat = Date()
        }
        try await Task.sleep(for: .milliseconds(250))
      }
    } catch {
      if !Task.isCancelled, id == generation {
        let issue = HubError.connection(error)
        if issue == .damaged { model.downloads.markDamaged(title) }
        if issue == .unavailable { model.downloads.unavailable(title) }
        ended = false
        failure = issue
        loading = false
        stalled = false
        playing = false
      }
    }
  }
}
