import AVKit
import SwiftUI

/// The layer stays mounted throughout PiP. No replacement item, second lease
/// or speculative Trakt session is needed to return to the player.
@MainActor @Observable
final class PictureSession: NSObject, @preconcurrency AVPictureInPictureControllerDelegate {
  @ObservationIgnored private var controller: AVPictureInPictureController?
  @ObservationIgnored private var observation: NSKeyValueObservation?
  @ObservationIgnored weak var model: Screening?
  @ObservationIgnored var restoreStandalone: (() -> Bool)?
  @ObservationIgnored private var automatic = false
  @ObservationIgnored private var restoring = false
  @ObservationIgnored private var backgroundCheck: Task<Void, Never>?
  private(set) var possible = false
  private(set) var presenting = false
  var message: String?

  func attach(_ layer: AVPlayerLayer) {
    guard AVPictureInPictureController.isPictureInPictureSupported(),
      let pip = AVPictureInPictureController(playerLayer: layer)
    else { return }
    pip.delegate = self
    controller = pip
    allowAutomatic(automatic)
    observation = pip.observe(\.isPictureInPicturePossible, options: [.initial, .new]) {
      [weak self] _, _ in
      Task { @MainActor in
        self?.possible = self?.controller?.isPictureInPicturePossible == true
      }
    }
  }

  func allowAutomatic(_ allow: Bool) {
    #if os(iOS)
    automatic = allow
    controller?.canStartPictureInPictureAutomaticallyFromInline = allow
    #endif
  }

  func enter() {
    guard let controller, controller.isPictureInPicturePossible else {
      message =
        AVPictureInPictureController.isPictureInPictureSupported()
        ? "Picture in Picture isn’t available right now. You can keep watching here."
        : "This device doesn’t support Picture in Picture. You can keep watching here."
      return
    }
    controller.startPictureInPicture()
  }

  func returnToPlayer() {
    restoring = true
    model?.inPicture = false
    controller?.stopPictureInPicture()
  }

  func detach() {
    backgroundCheck?.cancel()
    controller?.delegate = nil
    controller?.stopPictureInPicture()
    observation = nil
    controller = nil
    model = nil
    restoreStandalone = nil
    automatic = false
  }

  func scene(_ phase: ScenePhase, pause: @escaping @MainActor () -> Void) {
    backgroundCheck?.cancel()
    guard phase == .background, !presenting else { return }
    #if os(iOS)
    // iOS may announce automatic PiP after the scene resigns active.
    guard possible, controller?.canStartPictureInPictureAutomaticallyFromInline == true
    else {
      pause()
      return
    }
    backgroundCheck = Task {
      do { try await Task.sleep(for: .milliseconds(700)) } catch { return }
      if !presenting { pause() }
    }
    #endif
  }

  func pictureInPictureControllerWillStartPictureInPicture(
    _ controller: AVPictureInPictureController
  ) {
    presenting = true
    restoring = false
  }

  func pictureInPictureControllerDidStartPictureInPicture(
    _ controller: AVPictureInPictureController
  ) {
    model?.inPicture = true
  }

  func pictureInPictureController(
    _ controller: AVPictureInPictureController,
    failedToStartPictureInPictureWithError error: any Error
  ) {
    presenting = false
    model?.inPicture = false
    message = "Picture in Picture couldn’t start. You can continue watching here."
  }

  func pictureInPictureController(
    _ controller: AVPictureInPictureController,
    restoreUserInterfaceForPictureInPictureStopWithCompletionHandler completion:
      @escaping (Bool) -> Void
  ) {
    if let restoreStandalone {
      completion(restoreStandalone())
      return
    }
    guard let model, model.playing != nil else {
      completion(false)
      return
    }
    restoring = true
    model.showConnection = false
    model.downloads.panel = nil
    model.showSync = false
    model.showImports = false
    model.inPicture = false
    completion(true)
  }

  func pictureInPictureControllerDidStopPictureInPicture(_ controller: AVPictureInPictureController)
  {
    presenting = false
    model?.inPicture = false
    if !restoring { model?.playing = nil }
  }
}
