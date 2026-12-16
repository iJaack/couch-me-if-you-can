import AppKit
import Contacts
import CoreImage
import Foundation

let test = CommandLine.arguments.dropFirst().first == "--check"
let began = Date()
func stop(_ code: Int32) -> Never { exit(code) }
let dummy =
  "TV Hub address    https://mini.example.ts.net:10443\nOne-time code     012345ABCDEF\nOpen TV Hub"
let input =
  test ? dummy : String(decoding: FileHandle.standardInput.readDataToEndOfFile(), as: UTF8.self)
let lines = input.split(separator: "\n").map(String.init)
guard let line = lines.first(where: { $0.hasPrefix("TV Hub address") }),
  let other = lines.first(where: { $0.hasPrefix("One-time code") })
else { stop(2) }
let origin = String(line.dropFirst("TV Hub address".count)).trimmingCharacters(in: .whitespaces)
let code = String(other.dropFirst("One-time code".count)).trimmingCharacters(in: .whitespaces)
guard
  origin.range(of: #"^https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net:10443$"#, options: .regularExpression)
    != nil,
  code.range(of: "^[A-F0-9]{12}$", options: .regularExpression) != nil
else { stop(3) }
let payload = [
  "BEGIN:VCARD", "VERSION:3.0", "N:TV Hub;;;;", "FN:TV Hub", "URL;TYPE=HOME:" + origin,
  "NOTE:" + code, "END:VCARD", "",
].joined(separator: "\r\n")
let data = Data(payload.utf8)
guard
  let generator = CIFilter(
    name: "CIQRCodeGenerator", parameters: ["inputMessage": data, "inputCorrectionLevel": "M"]),
  let raw = generator.outputImage
else { stop(4) }
let margin: CGFloat = 5
let bounds = raw.extent.insetBy(dx: -margin, dy: -margin)
let factor = max(3, floor(390.0 / bounds.width))
let solid = raw.composited(over: CIImage(color: CIColor.white).cropped(to: bounds))
let qr = solid.transformed(by: CGAffineTransform(scaleX: factor, y: factor))
let ctx = CIContext(options: [.useSoftwareRenderer: true])
guard let cg = ctx.createCGImage(qr, from: qr.extent) else { stop(5) }
let check = CIImage(cgImage: cg)
let detector = CIDetector(
  ofType: CIDetectorTypeQRCode, context: ctx, options: [CIDetectorAccuracy: CIDetectorAccuracyHigh])
let decoded = (detector?.features(in: check).first as? CIQRCodeFeature)?.messageString
let matched = decoded == payload
if test {
  let matches = try? CNContactVCardSerialization.contacts(with: data)
  guard let card = matches?.first, card.urlAddresses.first?.value as String? == origin,
    card.note == code, matched
  else {
    print("check failed", matched)
    stop(6)
  }
  print("Fixture passed QR decode and native vCard address and code check.", cg.width, "px")
  exit(0)
}
guard matched else { stop(6) }
let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let alert = NSAlert()
alert.messageText = "TV Hub   ·   Pair your iPhone"
let expiry = DateFormatter.localizedString(
  from: began.addingTimeInterval(599), dateStyle: .none, timeStyle: .short)
alert.informativeText =
  "In TV Hub, tap Scan Mac QR and check the Mini’s address. To enter it manually, use the details below.\n\nUse before "
  + expiry + " with Tailscale connected."
let size = CGFloat(cg.width)
let width = max(
  468.0, size,
  min(
    850,
    ceil(
      (origin as NSString).size(withAttributes: [
        .font: NSFont.systemFont(ofSize: 14, weight: .medium)
      ]).width) + 10))
let body = NSView(frame: NSRect(x: 0, y: 0, width: width, height: size + 75))
let image = NSImage(cgImage: cg, size: NSSize(width: size, height: size))
let view = NSImageView(
  frame: NSRect(x: floor((width - size) / 2), y: 75, width: size, height: size))
view.image = image
view.imageScaling = .scaleNone
body.addSubview(view)
func add(_ text: String, _ y: CGFloat, _ font: NSFont) {
  let label = NSTextField(labelWithString: text)
  label.font = font
  label.alignment = .center
  label.isSelectable = true
  label.isEditable = false
  label.frame = NSRect(x: 0, y: y, width: width, height: 30)
  label.maximumNumberOfLines = 1
  body.addSubview(label)
}
add(origin, 38, .systemFont(ofSize: 14, weight: .medium))
add(code, 3, .monospacedSystemFont(ofSize: 22, weight: .bold))
alert.accessoryView = body
alert.addButton(withTitle: "Close")
alert.window.title = "TV Hub"
alert.window.isRestorable = false
let timer = Timer(
  timeInterval: max(0.1, began.addingTimeInterval(598).timeIntervalSinceNow), repeats: false
) { _ in NSApplication.shared.abortModal() }
RunLoop.main.add(timer, forMode: .common)
app.activate()
alert.window.center()
alert.window.makeKeyAndOrderFront(nil)
_ = alert.runModal()
alert.window.orderOut(nil)
