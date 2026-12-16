import AVFoundation
import SwiftUI

struct VideoSurface: UIViewRepresentable {
  let player: AVPlayer

  final class Surface: UIView {
    override class var layerClass: AnyClass { AVPlayerLayer.self }
  }

  func makeUIView(context: Context) -> Surface {
    let view = Surface()
    (view.layer as? AVPlayerLayer)?.player = player
    return view
  }

  func updateUIView(_ uiView: Surface, context: Context) {
    (uiView.layer as? AVPlayerLayer)?.player = player
  }
}

// Audio-session negotiation can block while routes change. A lease identifier
// prevents a late teardown from silencing a newer player.
private actor MovieAudio {
  static let shared = MovieAudio()
  private var owner: UUID?

  func acquire(_ id: UUID) throws {
    let audio = AVAudioSession.sharedInstance()
    try audio.setCategory(.playback, mode: .moviePlayback)
    try audio.setActive(true)
    owner = id
  }

  func release(_ id: UUID) {
    guard owner == id else { return }
    try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    owner = nil
  }
}

@MainActor @Observable
final class Playback {
  let player = AVPlayer()
  var duration = 0.0
  var seconds = 0.0
  var playing = true
  var scrubbing = false
  var failure: HubError?
  var error: String? { failure?.localizedDescription }
  var loading = true
  var stalled = false
  private var seeking = false
  private var generation = UUID()
  private var seekID = UUID()

  var fraction: Double { duration > 0 ? min(max(seconds / duration, 0), 1) : 0 }

  func setPlaying(_ play: Bool) {
    playing = play
    if play && !scrubbing && !loading && error == nil { player.play() } else { player.pause() }
  }

  func seek(_ value: Double) {
    guard duration > 0 else { return }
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
    guard duration > 0, !seeking, !scrubbing, model.client != nil else { return }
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
    loading = true
    failure = nil
    stalled = false
    seeking = false
    scrubbing = false
    var leased = false
    defer {
      if id == generation {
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
      player.replaceCurrentItem(with: item)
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
          seconds = min(model.snapshot.progress[title.id]?.seconds ?? 0, duration)
          if seconds > 0 { seek(fraction) }
          setPlaying(playing)
          lastMovement = Date()
        }
        if !loading && !scrubbing && !seeking {
          let actual = player.currentTime().seconds
          if actual.isFinite {
            if abs(seconds - actual) > 0.04 { lastMovement = Date() }
            seconds = max(0, min(actual, duration))
            if seconds >= duration - 0.05 && player.timeControlStatus == .paused {
              seconds = duration
              setPlaying(false)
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
        failure = issue
        loading = false
        stalled = false
        playing = false
      }
    }
  }
}
