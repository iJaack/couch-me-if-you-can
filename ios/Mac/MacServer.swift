import Foundation
import ServiceManagement

/// The Mini's background services run from this app bundle under one launch agent.
/// TVHubServer reads server.json and keeps the cache worker, the companion, the TV
/// watcher and the daily jobs running. This type registers that agent and reads its status.
enum MacServer {
  static let label = "me.jaack.tvhub.server"
  static let support = FileManager.default.homeDirectoryForCurrentUser
    .appending(path: "Library/Application Support/Couch Me If You Can")
  static let config = support.appending(path: "server.json")
  private static let statusFile = support.appending(path: "server-status.json")

  static var agent: SMAppService { .agent(plistName: "\(label).plist") }

  static var configured: Bool { FileManager.default.fileExists(atPath: config.path) }

  /// The Python interpreter server.json names for the bundled scripts.
  static var python: String? {
    struct Config: Decodable { let python: String }
    guard let data = try? Data(contentsOf: config),
      var python = try? JSONDecoder().decode(Config.self, from: data).python
    else { return nil }
    if python.hasPrefix("~/") {
      python = FileManager.default.homeDirectoryForCurrentUser.appending(path: String(python.dropFirst(2))).path
    }
    guard python.hasPrefix("/"), FileManager.default.isExecutableFile(atPath: python)
    else { return nil }
    return python
  }

  static var scripts: URL? { Bundle.main.resourceURL?.appending(path: "Server") }

  struct Service: Decodable, Identifiable, Sendable {
    let name: String
    let state: String
    let restarts: Int
    let lastRun: Date?
    let lastExit: Int?

    var id: String { name }

    var title: String {
      let room = name.split(separator: "-").last.map { String($0).capitalized } ?? name
      switch name {
      case "cache": return "Media cache"
      case "companion": return "iPhone companion"
      case "daily": return "Daily feed"
      case "feed": return "Feed copies"
      case _ where name.hasPrefix("launcher-watch-"): return "TV watcher · \(room)"
      default: return name.split(separator: "-").map { $0.capitalized }.joined(separator: " ")
      }
    }

    var healthy: Bool {
      switch state {
      case "running": true
      case "scheduled": (lastExit ?? 0) == 0
      default: false
      }
    }
  }

  struct Status: Sendable {
    let updated: Date
    let services: [Service]
  }

  static func status() -> Status? {
    struct File: Decodable {
      let updated: Date
      let services: [Service]
    }
    let decoder = JSONDecoder()
    decoder.dateDecodingStrategy = .iso8601
    guard let data = try? Data(contentsOf: statusFile),
      let file = try? decoder.decode(File.self, from: data)
    else { return nil }
    return Status(updated: file.updated, services: file.services)
  }

  static func describe(_ status: SMAppService.Status) -> String {
    switch status {
    case .enabled: "enabled"
    case .requiresApproval: "requires-approval"
    case .notRegistered: "not-registered"
    case .notFound: "not-found"
    @unknown default: "unknown"
    }
  }

  /// Handles the installer's command-line actions and exits before any window opens.
  static func handleCommandLine() {
    let arguments = CommandLine.arguments.dropFirst()
    guard let action = arguments.first(where: { $0.hasPrefix("--") && $0.hasSuffix("-server") })
    else { return }
    do {
      switch action {
      case "--register-server": try agent.register()
      case "--unregister-server": try agent.unregister()
      case "--status-server": break
      default:
        FileHandle.standardError.write(Data("Unknown action \(action)\n".utf8))
        exit(2)
      }
      print(describe(agent.status))
      exit(0)
    } catch {
      FileHandle.standardError.write(Data("\(action) failed: \(error.localizedDescription)\n".utf8))
      print(describe(agent.status))
      exit(1)
    }
  }
}
