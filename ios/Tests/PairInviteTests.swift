import CoreImage
import XCTest

@testable import TVHub

final class PairInviteTests: XCTestCase {
  private let address = "https://mini.example.ts.net:10443"
  private let code = "012345ABCDEF"
  private var card: String {
    [
      "BEGIN:VCARD", "VERSION:3.0", "N:TV Hub;;;;", "FN:TV Hub", "URL;TYPE=HOME:" + address,
      "NOTE:" + code, "END:VCARD", "",
    ].joined(separator: "\r\n")
  }

  func testScanRoundTrip() throws {
    let source = try XCTUnwrap(
      CIFilter(
        name: "CIQRCodeGenerator",
        parameters: [
          "inputMessage": Data(card.utf8), "inputCorrectionLevel": "M",
        ])?.outputImage)
    let background = CIImage(color: .white).cropped(to: source.extent.insetBy(dx: -5, dy: -5))
    let image = source.composited(over: background).transformed(by: .init(scaleX: 6, y: 6))
    let cg = try XCTUnwrap(
      CIContext(options: [.useSoftwareRenderer: true]).createCGImage(image, from: image.extent))
    let detector = try XCTUnwrap(
      CIDetector(
        ofType: CIDetectorTypeQRCode, context: CIContext(options: [.useSoftwareRenderer: true]),
        options: [CIDetectorAccuracy: CIDetectorAccuracyHigh]))
    let decoded = try XCTUnwrap(
      (detector.features(in: CIImage(cgImage: cg)).first as? CIQRCodeFeature)?.messageString)
    let invite = try PairInvite(qr: decoded)
    XCTAssertEqual(invite.displayAddress, "mini.example.ts.net:10443")
    XCTAssertEqual(invite.code, code)
    XCTAssertEqual(invite, try PairInvite(address: address, code: "0123-45ab cdef"))
    XCTAssertEqual(invite, try PairInvite(qr: card.replacingOccurrences(of: "\r\n", with: "\n")))
  }

  func testRejectUnexpectedScans() {
    for unsafe in [
      address, card + "URL:other", card + card, String(repeating: "A", count: 513),
      card.replacingOccurrences(of: "FN:TV Hub", with: "FN:Example"),
      card.replacingOccurrences(of: "NOTE:", with: "NOTE:012345ABCDEF\r\nNOTE:"),
      card.replacingOccurrences(of: "https:", with: "http:"),
      card.replacingOccurrences(of: "10443", with: "443"),
      card.replacingOccurrences(of: address, with: address + "/pair"),
      card.replacingOccurrences(of: address, with: address + "?code=1"),
      card.replacingOccurrences(
        of: address, with: "https://mini.example.ts.net@other.example.ts.net:10443"),
      card.replacingOccurrences(of: code, with: "012345ABCDEG"),
      card.replacingOccurrences(of: code, with: "012345ABCDE"),
      card.replacingOccurrences(of: code, with: "０12345ABCDEF"),
    ] {
      XCTAssertThrowsError(try PairInvite(qr: unsafe)) { XCTAssertEqual($0 as? HubError, .qr) }
    }
  }

  func testActionableFailures() {
    for (error, expected): (URLError.Code, HubError) in [
      (.dnsLookupFailed, .lookup), (.cannotFindHost, .lookup), (.cannotConnectToHost, .refused),
      (.timedOut, .timeout), (.dataNotAllowed, .offline), (.notConnectedToInternet, .offline),
      (.serverCertificateUntrusted, .secure), (.secureConnectionFailed, .secure),
      (.networkConnectionLost, .network),
    ] {
      let issue = HubError.connection(URLError(error))
      XCTAssertEqual(issue, expected)
      XCTAssertTrue(issue.retryable)
      XCTAssertFalse(issue.localizedDescription.isEmpty)
    }
    XCTAssertEqual(HubError.connection(HubError.identity), .identity)
    XCTAssertFalse(HubError.pairing.retryable)
    XCTAssertFalse(HubError.qr.retryable)
  }
}
