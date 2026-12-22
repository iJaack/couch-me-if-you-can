import CoreImage.CIFilterBuiltins
import ServiceManagement
import SwiftUI

enum MacHost {
  private static let home = FileManager.default.homeDirectoryForCurrentUser
  private static let state = home.appending(path: "Library/Application Support/TV Hub Mobile")
  private static let cache = home.appending(path: "Library/Application Support/Letto")
  private static let agent = home.appending(path: "Library/LaunchAgents/me.jaack.tvhub.mobile.plist")
  private static let endpoint = URL(string: "http://127.0.0.1:19189/v1/library")!
  private static let skipAutomaticPairing = "skipAutomaticHostPairing"

  static var detected: Bool {
    (MacServer.configured || FileManager.default.fileExists(atPath: agent.path))
      && FileManager.default.fileExists(atPath: state.appending(path: "owner.json").path)
  }

  static func suppressAutomaticPairing() {
    UserDefaults.standard.set(true, forKey: skipAutomaticPairing)
  }

  static func automaticInvitation() async throws -> PairInvite? {
    guard detected, !UserDefaults.standard.bool(forKey: skipAutomaticPairing),
          await isRunning(), !Task.isCancelled
    else { return nil }
    let invitation = try await issue(local: true)
    return try PairInvite(address: invitation.origin.absoluteString, code: invitation.code)
  }

  struct Status: Sendable {
    let running: Bool
    let origin: URL?
    let mediaBytes: Int64?
    let trakt: Bool
    let devices: Int?
  }

  struct Invitation: Sendable {
    let origin: URL
    let code: String
    let expires: Date

    var qr: CGImage? {
      let payload = [
        "BEGIN:VCARD", "VERSION:3.0", "N:TV Hub;;;;", "FN:TV Hub",
        "URL;TYPE=HOME:" + origin.absoluteString, "NOTE:" + code, "END:VCARD", "",
      ].joined(separator: "\r\n")
      let filter = CIFilter.qrCodeGenerator()
      filter.message = Data(payload.utf8)
      filter.correctionLevel = "M"
      guard let modules = filter.outputImage else { return nil }
      let margin = modules.extent.insetBy(dx: -4, dy: -4)
      let image = modules.composited(over: CIImage(color: .white).cropped(to: margin))
        .transformed(by: .init(scaleX: 6, y: 6))
      return CIContext().createCGImage(image, from: image.extent)
    }
  }

  private static func run(_ executable: URL, _ arguments: [String]) throws -> Data {
    let command = Process()
    let output = Pipe()
    command.executableURL = executable
    command.arguments = arguments
    command.standardOutput = output
    command.standardError = FileHandle.nullDevice
    try command.run()
    let data = output.fileHandleForReading.readDataToEndOfFile()
    command.waitUntilExit()
    guard command.terminationStatus == 0 else { throw HubError.service }
    return data
  }

  private static func privateOrigin() -> URL? {
    guard let command = [
      home.appending(path: ".local/bin/tailscale").path,
      "/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/opt/homebrew/bin/tailscale",
      "/usr/local/bin/tailscale",
    ].first(where: FileManager.default.isExecutableFile(atPath:)) else { return nil }
    let executable = URL(filePath: command)
    guard let data = try? run(executable, ["status", "--json"]),
      let status = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
      status["BackendState"] as? String == "Running",
      let device = status["Self"] as? [String: Any], let name = device["DNSName"] as? String,
      let origin = try? Pairing.address("https://\(name.trimmingCharacters(in: CharacterSet(charactersIn: "."))):10443"),
      let host = origin.host, let serve = try? run(executable, ["serve", "status", "--json"]),
      let routes = try? JSONSerialization.jsonObject(with: serve) as? [String: Any]
    else { return nil }
    let key = "\(host):10443"
    let web = routes["Web"] as? [String: [String: [String: [String: String]]]]
    let funnel = routes["AllowFunnel"] as? [String: Bool]
    guard let proxy = web?[key]?["Handlers"]?["/"]?["Proxy"],
      ["http://127.0.0.1:19189", "http://127.0.0.1:19189/"].contains(proxy),
      funnel?[key] != true
    else { return nil }
    return origin
  }

  static func status() async -> Status {
    let metadata = Task.detached(priority: .utility) {
      let media = cache.appending(path: "media-cache/media")
      let keys: Set<URLResourceKey> = [.isRegularFileKey, .fileSizeKey]
      let files = try? FileManager.default.contentsOfDirectory(
        at: media, includingPropertiesForKeys: Array(keys), options: [.skipsHiddenFiles])
      let bytes = files?.reduce(Int64.zero) { total, file in
        guard file.pathExtension == "mp4", let info = try? file.resourceValues(forKeys: keys),
          info.isRegularFile == true, let size = info.fileSize else { return total }
        return total + Int64(size)
      }
      let devicesFile = state.appending(path: "devices.json")
      let devices: Int?
      if FileManager.default.fileExists(atPath: devicesFile.path) {
        devices = (try? JSONDecoder().decode([String: Double].self, from: Data(contentsOf: devicesFile)))?
          .values.filter { $0 > Date().timeIntervalSince1970 }.count
      } else {
        devices = 0
      }
      let trakt = FileManager.default.isReadableFile(atPath: cache.appending(path: "trakt-session.json").path)
      return (privateOrigin(), bytes, trakt, devices)
    }
    let running = await isRunning()
    let (origin, bytes, trakt, devices) = await metadata.value
    return Status(running: running, origin: origin, mediaBytes: bytes, trakt: trakt, devices: devices)
  }

  private static func isRunning() async -> Bool {
    var probe = URLRequest(url: endpoint, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 3)
    probe.httpMethod = "HEAD"
    let response = try? await URLSession.shared.data(for: probe).1 as? HTTPURLResponse
    return response?.statusCode == 403
  }

  private static func runCompanion(_ arguments: [String]) throws -> Data {
    guard detected, let worker = MacServer.scripts?.appending(path: "mobile.py"),
      FileManager.default.isReadableFile(atPath: worker.path),
      let executable = MacServer.python ?? legacyPython()
    else { throw HubError.service }
    return try run(URL(filePath: executable), ["-B", worker.path] + arguments)
  }

  // Before the unified server, the companion had its own launch agent.
  private static func legacyPython() -> String? {
    guard let data = try? Data(contentsOf: agent),
      let plist = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
      let executable = (plist["ProgramArguments"] as? [String])?.first,
      executable.hasPrefix("/"), FileManager.default.isExecutableFile(atPath: executable)
    else { return nil }
    return executable
  }

  static func cacheDashboard() async throws -> CacheDashboardSnapshot {
    try await Task.detached(priority: .utility) {
      let response = try runCompanion(["cache-dashboard", "--base", cache.path])
      return try JSONDecoder().decode(CacheDashboardSnapshot.self, from: response)
    }.value
  }

  static func retryCacheItem(_ id: String) async throws -> Bool {
    struct Response: Decodable { let ok: Bool }
    return try await Task.detached(priority: .userInitiated) {
      let response = try runCompanion(["cache-dashboard", "--base", cache.path, "--retry", id])
      return try JSONDecoder().decode(Response.self, from: response).ok
    }.value
  }

  static func prioritizeCacheItem(_ id: String) async throws -> Bool {
    struct Response: Decodable { let ok: Bool }
    return try await Task.detached(priority: .userInitiated) {
      let response = try runCompanion(["cache-dashboard", "--base", cache.path, "--prioritize", id])
      return try JSONDecoder().decode(Response.self, from: response).ok
    }.value
  }

  static func issue(local: Bool = false) async throws -> Invitation {
    try await Task.detached(priority: .userInitiated) {
      guard detected, let origin = privateOrigin() else { throw HubError.service }
      let action = local ? "issue-local" : "issue"
      let data = try runCompanion([action, "--root", state.path])
      let code = String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
      guard code.range(of: "^[A-F0-9]{12}$", options: .regularExpression) != nil else {
        throw HubError.invalid
      }
      return Invitation(origin: origin, code: code, expires: Date().addingTimeInterval(599))
    }.value
  }
}

struct MacHostSections: View {
  @Environment(\.openWindow) private var openWindow
  @State private var status: MacHost.Status?
  @State private var server: MacServer.Status?
  @State private var invite: MacHost.Invitation?
  @State private var devicesExpanded = false
  @State private var busy = false
  @State private var message: String?

  private func refresh() async {
    server = MacServer.status()
    status = await MacHost.status()
  }

  private var deviceCount: String { status?.devices.map(String.init) ?? "Unavailable" }

  var body: some View {
    Section {
      LabeledContent("Mac mini · This Mac") {
        Label(status.map { $0.running ? "Running" : "Unavailable" } ?? "Checking…",
              systemImage: status?.running == true ? "checkmark.circle.fill" : "circle")
          .foregroundStyle(.primary)
      }
      LabeledContent("Private connection", value: status?.origin == nil ? "Unavailable" : "Tailscale")
      if status?.running == true {
        Text("Keeps running when you close this window.").foregroundStyle(.secondary)
      }
      Button("Check server") { Task { await refresh() } }
    }
    let services = server?.services ?? []
    if !services.isEmpty || MacServer.agent.status == .requiresApproval {
      Section("Services") {
        ForEach(services) { service in
          LabeledContent(service.title) {
            Label(service.state.capitalized,
                  systemImage: service.healthy ? "checkmark.circle.fill" : "exclamationmark.circle")
              .foregroundStyle(.primary)
          }
        }
        if MacServer.agent.status == .requiresApproval {
          Text("Allow Couch Me If You Can in System Settings › General › Login Items.")
            .foregroundStyle(.primary)
          Button("Open Login Items") { SMAppService.openSystemSettingsLoginItems() }
        }
      }
    }
    Section("Server") {
      Button {
        openWindow(id: "server-dashboard")
      } label: {
        Label("Open Server Dashboard", systemImage: "server.rack")
      }
      LabeledContent("Media cache", value: status?.mediaBytes.map {
        ByteCountFormatter.string(fromByteCount: $0, countStyle: .file)
      } ?? "Unavailable")
      LabeledContent("Trakt", value: status.map { $0.trakt ? "Configured" : "Not configured" } ?? "Checking…")
      DisclosureGroup("Devices", isExpanded: $devicesExpanded) {
        LabeledContent("Paired devices", value: deviceCount)
        Button("Pair Device…") {
          busy = true
          message = nil
          Task {
            defer { busy = false }
            do { invite = try await MacHost.issue() }
            catch { message = "Turn on Tailscale and check the Mini’s private TV Hub connection." }
          }
        }
        .disabled(busy || status?.running != true || status?.origin == nil)
        if let message { Text(message).foregroundStyle(.primary) }
      }
    }
    .task { await refresh() }
    .sheet(isPresented: Binding(get: { invite != nil }, set: { if !$0 { invite = nil } })) {
      if let invite {
        VStack(spacing: 14) {
          Text("Pair a device").font(.title2.bold())
          Text("Scan with TV Hub on iPhone, or enter these details on another Mac.")
          if let qr = invite.qr {
            Image(decorative: qr, scale: 1).resizable().interpolation(.none)
              .frame(width: 212, height: 212).accessibilityHidden(true)
          }
          Text(invite.origin.absoluteString).textSelection(.enabled)
          Text(invite.code).font(.title3.monospaced().bold()).textSelection(.enabled)
          Text("Expires at \(invite.expires.formatted(date: .omitted, time: .shortened))")
            .foregroundStyle(.secondary)
          Button("Done") { self.invite = nil }.keyboardShortcut(.defaultAction)
        }
        .padding(24).privacySensitive()
        .task {
          try? await Task.sleep(for: .seconds(max(0, invite.expires.timeIntervalSinceNow)))
          if !Task.isCancelled { self.invite = nil }
        }
      }
    }
  }
}
