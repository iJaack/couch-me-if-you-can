import XCTest

#if targetEnvironment(simulator)
  @available(iOS 27.1, *)
  @MainActor
  final class DownloadTests: XCTestCase {
    private let app = XCUIApplication()

    private func launch(_ path: String, cover: Bool = false, large: Bool = false) throws {
      continueAfterFailure = false
      guard XCUIDevice.shared.hinge != nil else { throw XCTSkip("Use an isolated Duo.") }
      posture(cover ? "closed" : "open")
      app.launchEnvironment["TVHUB_TEST_PATH"] = path
      app.launchArguments =
        large
        ? ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXL"] : []
      app.launch()
      // The cover can rotate during launch. Set orientation on the active window.
      posture("portrait")
      // Restarting the disposable fixture invalidates the previous pairing.
      // Exercise the same recovery a user sees without erasing any downloads.
      if path != "off", app.buttons["Pair again"].firstMatch.waitForExistence(timeout: 1.5) {
        tap("Pair again")
      }
      if app.buttons["Enter manually"].waitForExistence(timeout: 1.5) {
        XCTAssertNotEqual(path, "off")
        tap("Enter manually")
        let address = app.textFields.firstMatch
        address.tap()
        address.typeText("http://127.0.0.1:19190\n")
        let code = app.textFields["Pairing code"].firstMatch
        code.tap()
        code.typeText("012345ABCDEF\n")
        tap("Jaack")
      }
      XCTAssertTrue(app.buttons["Connection"].firstMatch.waitForExistence(timeout: 10))
    }

    // XCTest on the Duo runtime exposes the hinge but rejects angle writes.
    // Change the simulator pose at these markers using the isolated device controls.
    private func posture(_ value: String) {
      print("DOWNLOAD_POSE \(value)")
      Thread.sleep(forTimeInterval: 5)
    }

    private func tap(_ name: String, timeout: Double = 7) {
      let element = app.buttons[name].firstMatch
      XCTAssertTrue(element.waitForExistence(timeout: timeout), "Expected \(name)")
      element.tap()
    }

    private func capture(_ name: String, delay: Double = 0.65) {
      Thread.sleep(forTimeInterval: delay)
      let size = app.frame.size
      let display = max(size.width, size.height) > 800 ? 3 : 1
      print("DOWNLOAD_FRAME \(name) \(display) \(size.width) \(size.height)")
      let screenshot = XCTAttachment(screenshot: app.screenshot())
      screenshot.name = name
      screenshot.lifetime = .keepAlways
      add(screenshot)
      Thread.sleep(forTimeInterval: 0.9)
    }

    private func cleanTitle() {
      if app.buttons["Downloaded"].firstMatch.exists {
        tap("Downloaded")
        tap("Remove from iPhone")
      }
      if app.buttons["Manage download"].firstMatch.exists {
        tap("Manage download")
        tap("Cancel download")
      }
      XCTAssertTrue(app.buttons["Download"].firstMatch.waitForExistence(timeout: 5))
    }

    func testCancelRemovingTraktPlay() throws {
      try launch("wifi", cover: true)
      tap("Library")
      try XCTSkipUnless(
        app.buttons["History"].firstMatch.waitForExistence(timeout: 5), "Use the --trakt fixture")
      tap("History")
      let plays = app.buttons.matching(
        NSPredicate(format: "label BEGINSWITH %@", "Remove play from "))
      XCTAssertTrue(plays.firstMatch.waitForExistence(timeout: 5))
      let original = plays.firstMatch.label
      plays.firstMatch.tap()
      let dialog = app.alerts.firstMatch
      XCTAssertTrue(dialog.waitForExistence(timeout: 4))
      XCTAssertTrue(dialog.buttons["Remove play"].isHittable)
      XCTAssertTrue(dialog.buttons["Cancel"].isHittable)
      capture("confirm-one-trakt-play")
      dialog.buttons["Cancel"].tap()
      XCTAssertTrue(dialog.waitForNonExistence(timeout: 3))
      XCTAssertEqual(plays.firstMatch.label, original)
    }

    func testFoldedTransfer() throws {
      try launch("cellular", cover: true)
      cleanTitle()
      // Reproduce the full action row of a partially watched title.
      if !app.buttons["Start over"].firstMatch.exists {
        tap("Stream")
        tap("Skip forward 10 seconds", timeout: 12)
        tap("Pause")
        tap("Close player")
      }
      let icon = { (name: String, primary: String) in
        let button = self.app.buttons[name].firstMatch
        XCTAssertTrue(button.waitForExistence(timeout: 5))
        XCTAssertTrue(button.isHittable)
        XCTAssertEqual(button.frame.width, 44, accuracy: 1)
        XCTAssertEqual(button.frame.height, 44, accuracy: 1)
        XCTAssertEqual(
          button.frame.midY, self.app.buttons[primary].firstMatch.frame.midY, accuracy: 1)
      }
      icon("Download", "Stream")
      icon("Start over", "Stream")
      icon("Title info", "Stream")
      capture("folded-stream", delay: 1.4)
      tap("Title info")
      icon("Download", "Stream")
      capture("folded-detail")
      tap("Close details")
      tap("Download")
      // Wait at a user decision so the test cannot race the short sample.
      tap("Wait for Wi-Fi")
      icon("Manage download", "Stream")
      tap("Manage download")
      XCTAssertTrue(app.buttons["Use cellular this time"].waitForExistence(timeout: 3))
      posture("open")
      tap("Use cellular this time")
      XCTAssertTrue(app.buttons["Downloaded"].firstMatch.waitForExistence(timeout: 25))
      XCTAssertGreaterThan(app.buttons["Downloaded"].firstMatch.frame.width, 90)
      posture("closed")
      icon("Downloaded", "Play")
      capture("folded-play")
      posture("landscape-left")
      icon("Downloaded", "Play")
      capture("outer-landscape-play")
      posture("portrait")
      tap("Downloaded")
      tap("Remove from iPhone")
      icon("Download", "Stream")
      posture("open")
      XCTAssertGreaterThan(app.buttons["Download"].firstMatch.frame.width, 90)
    }

    func testDownloadAndPlayOffline() throws {
      try launch("wifi")
      cleanTitle()
      XCTAssertFalse(app.buttons["Save to library"].exists)
      XCTAssertTrue(app.buttons["Stream"].firstMatch.exists)
      // A repeated run keeps the prior playhead. Keep both ten-second seeks
      // inside the short fixture instead of trying to pause a finished movie.
      if app.buttons["Start over"].firstMatch.exists {
        tap("Start over")
        tap("Pause", timeout: 12)
        tap("Close player")
      }
      capture("open-stream", delay: 2)
      tap("Stream")
      tap("Skip forward 10 seconds", timeout: 12)
      tap("Pause")
      tap("Close player")
      tap("Download")
      tap("Manage download")
      tap("Pause download")
      XCTAssertTrue(app.staticTexts["Download paused"].waitForExistence(timeout: 3))
      capture("pause")
      tap("Resume download")
      XCTAssertTrue(app.buttons["Downloaded"].firstMatch.waitForExistence(timeout: 25))
      XCTAssertTrue(app.buttons["Play"].firstMatch.exists)
      XCTAssertFalse(app.buttons["Stream"].exists)
      capture("open-ready")
      app.terminate()
      try launch("off", cover: true)
      XCTAssertTrue(app.buttons["Downloaded"].firstMatch.waitForExistence(timeout: 5))
      capture("cover-offline")
      tap("Play")
      XCTAssertTrue(app.staticTexts["On this iPhone"].waitForExistence(timeout: 6))
      tap("Skip forward 10 seconds", timeout: 12)
      tap("Pause")
      capture("offline-player")
      tap("Close player")
      tap("Library")
      tap("Downloads")
      // Other tests (or a previous run) can leave a saved episode here.
      // Removal must affect exactly this movie, not empty the whole list.
      let movie = "Manage Dune: Part Two"
      let saved = app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", "Manage "))
      XCTAssertTrue(app.buttons[movie].waitForExistence(timeout: 5))
      let remaining = Set(saved.allElementsBoundByIndex.map(\.label)).subtracting([movie])
      capture("list")
      tap("Play")
      tap("Pause", timeout: 12)
      tap("Close player")
      tap("Home")
      tap("Downloaded")
      capture("remove")
      tap("Keep download")
      tap("Downloaded")
      tap("Remove from iPhone")
      tap("Stream")
      XCTAssertTrue(app.staticTexts["You’re offline"].waitForExistence(timeout: 5))
      tap("View Downloads")
      if let other = remaining.first {
        XCTAssertTrue(app.buttons[other].waitForExistence(timeout: 5))
      } else {
        XCTAssertTrue(app.staticTexts["No downloads yet"].waitForExistence(timeout: 5))
      }
      XCTAssertEqual(Set(saved.allElementsBoundByIndex.map(\.label)), remaining)
      capture("after-removal")
      tap("Close downloads")
      posture("open")
    }

    func testCellularDecision() throws {
      try launch("cellular")
      cleanTitle()
      tap("Download")
      XCTAssertTrue(app.buttons["Wait for Wi-Fi"].waitForExistence(timeout: 6))
      capture("cellular")
      tap("Wait for Wi-Fi")
      tap("Manage download")
      tap("Use cellular this time")
      XCTAssertTrue(app.buttons["Downloaded"].firstMatch.waitForExistence(timeout: 25))
      tap("Downloaded")
      tap("Remove from iPhone")
      tap("Download")
      tap("Cancel download")
      XCTAssertTrue(app.buttons["Download"].firstMatch.waitForExistence(timeout: 5))
    }

    func testMissingVideo() throws {
      try launch("both")
      cleanTitle()
      tap("Library")
      tap("Klaus")
      tap("Download")
      XCTAssertTrue(
        app.staticTexts["No longer on the Mini"].firstMatch.waitForExistence(timeout: 7))
      tap("Cancel download")
      let view = app.buttons["View Downloads"].firstMatch
      XCTAssertTrue(view.waitForExistence(timeout: 6))
      XCTAssertFalse(app.buttons["Play"].exists)
      XCTAssertFalse(app.buttons["Stream"].exists)
      XCTAssertGreaterThanOrEqual(view.frame.height, 44)
      capture("open-gone", delay: 1.6)
      tap("View Downloads")
      tap("Close downloads")
      posture("landscape-left")
      XCTAssertTrue(view.waitForExistence(timeout: 7))
      capture("wide-gone", delay: 1.2)
      tap("View Downloads")
      tap("Close downloads")
      posture("portrait")
      XCTAssertTrue(view.waitForExistence(timeout: 7), "Keep the title selected after rotation")
      posture("closed")
      posture("portrait")
      XCTAssertTrue(view.waitForExistence(timeout: 7))
      capture("cover-gone", delay: 1.2)
      tap("View Downloads")
      tap("Close downloads")
      posture("open")
      posture("portrait")
    }

    func testReadingAndPostures() throws {
      try launch("wifi")
      cleanTitle()
      posture("landscape-left")
      capture("wide-stream", delay: 1.4)
      posture("half-open")
      XCTAssertTrue(app.buttons["Download"].firstMatch.isHittable)
      capture("book-stream", delay: 1.4)
      posture("portrait")
      XCTAssertTrue(app.buttons["Stream"].firstMatch.exists)
      capture("laptop-stream", delay: 1.4)
      posture("open")
      app.terminate()
      try launch("cellular", large: true)
      tap("Download")
      XCTAssertTrue(app.buttons["Wait for Wi-Fi"].waitForExistence(timeout: 6))
      capture("large-cellular", delay: 1.4)
      tap("Wait for Wi-Fi")
      tap("Manage download")
      tap("Cancel download")
    }
  }
#endif
