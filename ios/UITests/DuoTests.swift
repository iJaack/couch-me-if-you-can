import XCTest

@MainActor
final class DuoTests: XCTestCase {
  let app = XCUIApplication()

  private func capture(_ name: String, wait: TimeInterval = 1.15) {
    Thread.sleep(forTimeInterval: wait)
    // XCUIScreen.main can keep pointing to the cover after unfolding.
    // Capture the active panel, using the matching display in Simulator.
    print("DUO_FRAME \(name)")
    Thread.sleep(forTimeInterval: 1.5)
  }

  private func tap(_ element: XCUIElement) {
    XCTAssertTrue(element.waitForExistence(timeout: 8), "Control missing")
    element.tap()
  }

  #if targetEnvironment(simulator)
    private func launchFixture() throws {
      guard #available(iOS 27.1, *), XCUIDevice.shared.hinge != nil else {
        throw XCTSkip("Use an isolated iPhone Duo simulator.")
      }
      continueAfterFailure = false
      app.launchEnvironment["TVHUB_TEST_PATH"] = "wifi"
      app.launch()
      if app.buttons["Enter manually"].waitForExistence(timeout: 2) {
        tap(app.buttons["Enter manually"])
        let address = app.textFields.firstMatch
        tap(address)
        address.typeText("http://127.0.0.1:19190\n")
        let code = app.textFields["Pairing code"].firstMatch
        tap(code)
        code.typeText("012345ABCDEF\n")
        tap(app.buttons["Jaack"])
      }
    }

    func testFullscreenLiveOverlay() throws {
      app.launchArguments.append("--live-video-fixture")
      try launchFixture()
      tap(app.buttons["TV & live guide"].firstMatch)
      tap(app.buttons["Sport"].firstMatch)
      func assertNavigationHidden() {
        XCTAssertFalse(app.tabBars.firstMatch.exists)
        XCTAssertFalse(app.toolbars.firstMatch.exists)
        XCTAssertFalse(app.images["Dune: Part Two"].firstMatch.exists)
        XCTAssertFalse(app.buttons["Watch Fixture Sport"].firstMatch.exists)
        XCTAssertFalse(app.buttons["Refresh"].firstMatch.exists)
      }
      tap(app.buttons["Watch Fixture Sport"].firstMatch)
      let close = app.buttons["Close"].firstMatch
      XCTAssertTrue(app.staticTexts["Fixture now"].waitForExistence(timeout: 8))
      assertNavigationHidden()
      XCTAssertTrue(close.waitForNonExistence(timeout: 10))
      assertNavigationHidden()
      let video = app.coordinate(withNormalizedOffset: CGVector(dx: 0.3, dy: 0.3))
      tap(app.buttons["Show controls"].firstMatch)
      XCTAssertTrue(close.waitForExistence(timeout: 2))
      video.tap()
      XCTAssertTrue(close.waitForNonExistence(timeout: 2))
      // The finite fixture ends while the overlay is hidden.
      XCTAssertTrue(app.staticTexts["Channel unavailable"].waitForExistence(timeout: 32))
      XCTAssertTrue(close.exists)
      assertNavigationHidden()
      tap(app.buttons["Retry"].firstMatch)
      XCTAssertTrue(app.staticTexts["Fixture now"].waitForExistence(timeout: 5))
      tap(close)
      XCTAssertTrue(app.buttons["Watch Fixture Sport"].firstMatch.waitForExistence(timeout: 5))
    }

    func testLiveGuideAndUnavailableStream() throws {
      try launchFixture()
      tap(app.buttons["TV & live guide"].firstMatch)
      XCTAssertTrue(app.staticTexts["On your TV"].waitForExistence(timeout: 5))
      let news = app.buttons["Watch Fixture News"].firstMatch
      XCTAssertTrue(news.waitForExistence(timeout: 5))
      XCTAssertFalse(app.buttons["Watch Expired Fixture"].exists)
      tap(app.buttons["Sport"].firstMatch)
      XCTAssertTrue(app.buttons["Watch Fixture Sport"].firstMatch.waitForExistence(timeout: 3))
      tap(app.buttons["Italia"].firstMatch)
      tap(news)
      XCTAssertTrue(app.staticTexts["Channel unavailable"].waitForExistence(timeout: 10))
      XCTAssertFalse(app.sliders.firstMatch.exists)
      tap(app.buttons["Close"].firstMatch)
      XCTAssertTrue(news.waitForExistence(timeout: 5))

      app.terminate()
      app.launchEnvironment["TVHUB_TEST_PATH"] = "off"
      app.launch()
      tap(app.buttons["TV & live guide"].firstMatch)
      XCTAssertTrue(app.staticTexts["Mini is offline"].waitForExistence(timeout: 5))
      XCTAssertFalse(news.exists)
    }

    func testTabletopHomeConnection() throws {
      try launchFixture()
      let connection = app.buttons["Connection"].firstMatch
      XCTAssertTrue(connection.waitForExistence(timeout: 10))
      // Check the actual upper pane. The simulator may not expose a hinge angle.
      let pane = app.scrollViews.containing(.button, identifier: "Connection").firstMatch
      try XCTSkipUnless(
        app.frame.height > app.frame.width && pane.exists && pane.frame.maxY < app.frame.midY,
        "Half-open the Duo in portrait.")
      XCTAssertTrue(connection.isHittable)
      XCTAssertGreaterThanOrEqual(connection.frame.height, 44)
      XCTAssertEqual(connection.frame.midY, 50, accuracy: 1)
      let upNext = app.staticTexts["Up Next"].firstMatch
      XCTAssertTrue(upNext.waitForExistence(timeout: 5))
      XCTAssertGreaterThan(upNext.frame.minY, app.frame.midY)
      let shelf = upNext.frame
      tap(connection)
      let done = app.buttons["Done"].firstMatch
      tap(done)
      XCTAssertTrue(done.waitForNonExistence(timeout: 5))
      XCTAssertEqual(upNext.frame, shelf)
    }
  #endif

  func testCatalogue() throws {
    #if targetEnvironment(simulator)
      try launchFixture()
      tap(app.buttons["Discover"].firstMatch)
      XCTAssertTrue(app.staticTexts["Because you watched Severance"].waitForExistence(timeout: 6))
      tap(app.buttons["Silo"].firstMatch)
      tap(app.buttons["Close details"].firstMatch)
      tap(app.buttons["Search"].firstMatch)
      let field = app.textFields.firstMatch
      tap(field)
      field.typeText("Dune\n")
      let connection = app.buttons["Connection"].firstMatch
      XCTAssertTrue(connection.waitForExistence(timeout: 3))
      if app.frame.width >= 580, app.frame.height > app.frame.width {
        XCTAssertEqual(connection.frame.midY, field.frame.midY, accuracy: 1)
        XCTAssertLessThan(connection.frame.midY, 60)
      }
      tap(connection)
      tap(app.buttons["Done"].firstMatch)
      tap(app.buttons["Series"].firstMatch)
      XCTAssertTrue(app.buttons["Children of Dune"].firstMatch.waitForExistence(timeout: 4))
      XCTAssertFalse(app.buttons["Dune: Part Two"].exists)
      tap(app.buttons["Dune: Prophecy"].firstMatch)
      XCTAssertTrue(app.buttons["Close details"].firstMatch.waitForExistence(timeout: 3))
      XCTAssertFalse(app.buttons["Play"].exists)
      XCTAssertFalse(app.buttons["Download"].exists)
      XCTAssertFalse(app.buttons["Stream"].exists)
      tap(app.buttons["Close details"].firstMatch)
      tap(app.buttons["Movies"].firstMatch)
      tap(app.buttons["Dune: Part Two"].firstMatch)
      XCTAssertTrue(app.buttons["Stream"].firstMatch.waitForExistence(timeout: 4))
      XCTAssertTrue(app.buttons["Download"].firstMatch.exists)
      tap(app.buttons["Close details"].firstMatch)
      tap(app.buttons["All"].firstMatch)
      tap(app.buttons["Clear search"].firstMatch)
      field.typeText("error\n")
      XCTAssertTrue(app.buttons["Retry search"].firstMatch.waitForExistence(timeout: 5))
      tap(app.buttons["Clear search"].firstMatch)
      field.typeText("blank\n")
      XCTAssertFalse(app.buttons["Retry search"].exists)
      tap(app.buttons["Clear search"].firstMatch)
      field.typeText("Dune\n")
      XCTAssertTrue(app.buttons["Dune: Prophecy"].firstMatch.waitForExistence(timeout: 4))
      app.swipeUp()
      XCTAssertTrue(app.buttons["Jodorowsky’s Dune"].firstMatch.waitForExistence(timeout: 6))
    #else
      throw XCTSkip("The fixture runs only in an isolated simulator.")
    #endif
  }

  func testDuo() throws {
    #if targetEnvironment(simulator)
      guard #available(iOS 27.1, *), XCUIDevice.shared.hinge != nil else {
        throw XCTSkip("Use an isolated iPhone Duo simulator.")
      }
      continueAfterFailure = false
      // The simulator operator drives the actual hinge. Read back the live
      // window after each panel change, since native orientation can differ.
      func pose(_ label: String) {
        print("DUO_POSE \(label)")
        Thread.sleep(forTimeInterval: 6)
      }
      func rotate(_ label: String) {
        print("DUO_ORIENTATION \(label)")
        Thread.sleep(forTimeInterval: 5)
      }
      print("DUO_POSE closed")
      app.launchEnvironment["TVHUB_TEST_PATH"] = "wifi"
      app.launch()
      if app.buttons["Enter manually"].waitForExistence(timeout: 3) {
        capture("setup")
        tap(app.buttons["Enter manually"])
        let address = app.textFields.firstMatch
        tap(address)
        address.typeText("http://127.0.0.1:19190\n")
        let code = app.textFields["Pairing code"].firstMatch
        tap(code)
        code.typeText("012345ABCDEF\n")
        tap(app.buttons["Jaack"])
      }
      XCTAssertTrue(app.buttons["Connection"].firstMatch.waitForExistence(timeout: 10))
      XCTAssertEqual(
        app.buttons["Connection"].firstMatch.value as? String, "Connected through Tailscale")
      capture("home", wait: 3)
      rotate("landscape-left")
      capture("cover-landscape")
      rotate("portrait")
      tap(app.buttons["Severance"].firstMatch)
      XCTAssertTrue(app.buttons["Close details"].waitForExistence(timeout: 4))
      capture("detail")
      if app.buttons["Download"].firstMatch.exists {
        tap(app.buttons["Download"].firstMatch)
      }
      XCTAssertTrue(app.buttons["Downloaded"].firstMatch.waitForExistence(timeout: 30))
      pose("open")
      rotate("portrait")
      capture("inner-portrait", wait: 2)
      XCTAssertTrue(app.buttons["Downloaded"].firstMatch.waitForExistence(timeout: 4))
      rotate("landscape-left")
      capture("inner", wait: 2)
      XCTAssertGreaterThan(max(app.frame.width, app.frame.height), 800)
      XCTAssertTrue(app.buttons["Downloaded"].firstMatch.waitForExistence(timeout: 5))
      pose("half-open")
      capture("book", wait: 2)
      rotate("portrait")
      capture("laptop", wait: 2)
      rotate("landscape-left")
      let start = app.buttons.matching(NSPredicate(format: "label IN %@", ["Play", "Stream"]))
        .firstMatch
      tap(start)
      XCTAssertTrue(app.buttons["Pause"].firstMatch.waitForExistence(timeout: 10))
      tap(app.buttons["Skip forward 10 seconds"].firstMatch)
      tap(app.buttons["Pause"].firstMatch)
      capture("player")
      rotate("portrait")
      capture("laptop-player")
      rotate("landscape-left")
      pose("open")
      capture("open-player", wait: 2)
      tap(app.buttons["Close player"].firstMatch)
      pose("closed")
      rotate("portrait")
      if app.buttons["Close details"].waitForExistence(timeout: 5) {
        tap(app.buttons["Close details"])
      }
      capture("resume")
      XCTAssertTrue(app.staticTexts["Continue Watching"].exists)
      tap(app.buttons["Discover"].firstMatch)
      capture("discover")
      tap(app.buttons["Library"].firstMatch)
      capture("library")
      tap(app.buttons["Search"].firstMatch)
      let field = app.textFields.firstMatch
      tap(field)
      field.typeText("error")
      XCTAssertTrue(app.buttons["Retry search"].waitForExistence(timeout: 5))
      tap(app.buttons["Clear search"].firstMatch)
      field.typeText("blank")
      capture("empty")
      XCTAssertFalse(app.buttons["Retry search"].exists)
      tap(app.buttons["Clear search"].firstMatch)
      field.typeText("Silo")
      capture("search")
      tap(app.buttons["Silo"].firstMatch)
      capture("result")
      tap(app.buttons["Connection"].firstMatch)
      XCTAssertTrue(app.buttons["Check connection"].waitForExistence(timeout: 4))
      capture("connection")
      tap(app.buttons["Check connection"].firstMatch)
      XCTAssertTrue(app.buttons["Close details"].waitForExistence(timeout: 4))
    #else
      throw XCTSkip("Fixture tests run on the isolated simulator only.")
    #endif
  }
}
