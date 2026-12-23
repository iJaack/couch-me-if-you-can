import XCTest

@MainActor
final class PairFlowTests: XCTestCase {
  #if targetEnvironment(simulator)
    private let app = XCUIApplication()
    private let local = "http://127.0.0.1:19190"
    private let sample = "012345ABCDEF"

    private func card(_ address: String) -> String {
      [
        "BEGIN:VCARD", "VERSION:3.0", "N:TV Hub;;;;", "FN:TV Hub",
        "URL;TYPE=HOME:" + address, "NOTE:" + sample, "END:VCARD", "",
      ].joined(separator: "\r\n")
    }

    private func launch(_ fixture: String) {
      app.terminate()
      app.launchEnvironment["TVHUB_SCAN_FIXTURE"] = fixture
      app.launchEnvironment["TVHUB_DNS_ONCE"] = "1"
      app.launch()
      XCTAssertTrue(app.buttons["Scan Mac QR"].waitForExistence(timeout: 8))
    }

    private func tap(_ element: XCUIElement) {
      XCTAssertTrue(element.waitForExistence(timeout: 8))
      element.tap()
    }

    private func capture(_ name: String) {
      Thread.sleep(forTimeInterval: 0.8)
      // XCUIApplication.screenshot can return the inactive cover when the Duo is open.
      // Let the operator capture the active native panel at this marker.
      if max(app.frame.width, app.frame.height) > 800 && name.hasPrefix("panel-") {
        print("PAIR_FRAME \(name) \(app.frame.size)")
        Thread.sleep(forTimeInterval: 2)
        return
      }
      let frame = XCTAttachment(screenshot: app.screenshot())
      frame.lifetime = .keepAlways
      frame.name = name
      add(frame)
      print("PAIR_FRAME \(name) \(app.frame.size)")
    }

    private func connected() {
      let status = app.buttons["Connection"].firstMatch
      XCTAssertTrue(status.waitForExistence(timeout: 10))
      let ready = app.buttons.matching(
        NSPredicate(
          format: "label == %@ AND value == %@", "Connection", "Connected through Tailscale")
      ).firstMatch
      XCTAssertTrue(ready.waitForExistence(timeout: 8))
    }

    private func disconnectFixture() {
      tap(app.buttons["Connection"].firstMatch)
      let disconnect = app.buttons["Disconnect this device"].firstMatch
      XCTAssertTrue(app.navigationBars["Connection"].waitForExistence(timeout: 8))
      for _ in 0..<4 {
        if disconnect.exists && disconnect.isHittable { break }
        app.collectionViews.firstMatch.swipeUp()
      }
      tap(disconnect)
      tap(app.buttons["Disconnect"])
      XCTAssertTrue(app.buttons["Scan Mac QR"].waitForExistence(timeout: 6))
    }

    // Run on the active panel. The separate display check also works in a half-open posture.
    func testConfirmationLayout() {
      continueAfterFailure = false
      launch(card("https://mini.example.ts.net:10443"))
      capture("panel-start")
      tap(app.buttons["Scan Mac QR"])
      let host = app.staticTexts["mini.example.ts.net:10443"]
      XCTAssertTrue(host.waitForExistence(timeout: 4))
      XCTAssertTrue(host.isHittable)
      XCTAssertTrue(app.buttons["Pair this device"].isHittable)
      capture("panel-confirm")
      tap(app.buttons["Cancel"])
      XCTAssertTrue(app.buttons["Scan Mac QR"].waitForExistence(timeout: 4))
      launch(card(local))
      tap(app.buttons["Scan Mac QR"])
      tap(app.buttons["Pair this device"])
      XCTAssertTrue(app.staticTexts["Mini not found"].waitForExistence(timeout: 4))
      capture("panel-retry")
      tap(app.buttons["Enter manually"])
      XCTAssertTrue(app.textFields["Pairing code"].waitForExistence(timeout: 4))
      capture("panel-manual")
    }

    func testChooseProfileAfterPairing() {
      continueAfterFailure = false
      app.launchEnvironment["TVHUB_TEST_PATH"] = "wifi"
      app.launch()
      if app.buttons["Connection"].firstMatch.waitForExistence(timeout: 2) {
        disconnectFixture()
      }
      tap(app.buttons["Enter manually"])
      let address = app.textFields.firstMatch
      tap(address)
      address.typeText(local + "\n")
      let code = app.textFields["Pairing code"].firstMatch
      tap(code)
      code.typeText(sample + "\n")
      XCTAssertTrue(app.buttons["Jaack"].waitForExistence(timeout: 8))
      tap(app.buttons["Alexa"])
      connected()

      let switchProfile = app.buttons.matching(
        NSPredicate(format: "label CONTAINS %@", "Switch Profile · Alexa")
      ).firstMatch
      tap(switchProfile)
      tap(app.buttons["Jaack"])
      connected()
      app.terminate()
      app.launch()
      connected()
      XCTAssertFalse(app.buttons["Jaack"].exists)
      disconnectFixture()
    }

    func testPairFlow() throws {
      continueAfterFailure = false
      guard #available(iOS 27.1, *), XCUIDevice.shared.hinge != nil else {
        throw XCTSkip("Use an isolated iPhone Duo simulator.")
      }
      XCUIDevice.shared.orientation = .portrait
      launch("denied")
      capture("scan")
      tap(app.buttons["Scan Mac QR"])
      XCTAssertTrue(app.staticTexts["Camera access is off"].waitForExistence(timeout: 4))
      XCTAssertTrue(app.buttons["Open Settings"].exists)
      capture("denied")
      tap(app.buttons["Cancel"])
      tap(app.buttons["Scan Mac QR"])
      XCTAssertTrue(app.staticTexts["Camera access is off"].waitForExistence(timeout: 4))
      tap(app.buttons["Enter manually"])
      XCTAssertTrue(app.textFields["Pairing code"].exists)
      capture("manual")
      tap(app.buttons["Cancel"])

      launch("https://example.com")
      tap(app.buttons["Scan Mac QR"])
      XCTAssertTrue(app.staticTexts["Unrecognized QR"].waitForExistence(timeout: 4))
      XCTAssertFalse(app.buttons["Pair this device"].exists)

      launch(card("https://mini.example.ts.net:10443"))
      tap(app.buttons["Scan Mac QR"])
      XCTAssertTrue(app.staticTexts["Pair with this Mini?"].waitForExistence(timeout: 4))
      XCTAssertTrue(app.staticTexts["mini.example.ts.net:10443"].exists)
      XCTAssertFalse(app.staticTexts[sample].exists)
      capture("confirm")
      tap(app.buttons["Cancel"])
      XCTAssertTrue(app.buttons["Scan Mac QR"].waitForExistence(timeout: 4))

      launch(card(local))
      tap(app.buttons["Scan Mac QR"])
      XCTAssertTrue(app.staticTexts["127.0.0.1:19190"].waitForExistence(timeout: 4))
      tap(app.buttons["Pair this device"])
      XCTAssertTrue(app.staticTexts["Mini not found"].waitForExistence(timeout: 4))
      capture("retry")
      XCTAssertTrue(app.buttons["Cancel"].isHittable)
      tap(app.buttons["Try again"])
      tap(app.buttons["Jaack"])
      connected()
      app.terminate()
      app.launchEnvironment.removeValue(forKey: "TVHUB_DNS_ONCE")
      app.launchEnvironment.removeValue(forKey: "TVHUB_SCAN_FIXTURE")
      app.launch()
      connected()
      disconnectFixture()

      tap(app.buttons["Enter manually"])
      let address = app.textFields.firstMatch
      tap(address)
      address.typeText(local + "\n")
      let code = app.textFields["Pairing code"].firstMatch
      tap(code)
      code.typeText("000000000000")
      XCTAssertEqual(code.label, "Pairing code")
      code.typeText("\n")
      XCTAssertTrue(app.staticTexts["Check the code"].waitForExistence(timeout: 6))
      tap(app.buttons["Enter manually"])
      XCTAssertEqual(address.value as? String, local)
      tap(code)
      code.typeText(sample + "\n")
      tap(app.buttons["Alexa"])
      connected()
      disconnectFixture()
    }
  #endif
}
