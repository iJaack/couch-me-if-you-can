import Foundation

struct Channel: Codable, Identifiable, Sendable {
  let id: String
  let name: String
  let number: Int
  let program: String
  let start: Double
  let end: Double
  func live(at now: Double) -> Bool { start <= now && now < end }
}

struct Room: Decodable, Identifiable, Sendable {
  struct Action: Decodable, Identifiable, Sendable {
    let id: String
    let name: String
  }
  let id: String
  let name: String
  let actions: [Action]
}

struct TVConfirmation: Decodable, Identifiable, Sendable {
  let room: String
  let action: String
  let confirmation: String
  var id: String { confirmation }
}

struct Provider: Identifiable {
  let id: String
  let name: String
  let url: URL
  let exact: Bool

  // Construct links from service identifiers. Arbitrary URLs from catalogue
  // entries or paired servers never reach openURL.
  static func options(_ values: [String], kind: SearchKind) -> [Provider] {
    var result: [Provider] = []
    for value in values {
      let parts = value.split(separator: ":", maxSplits: 1)
      guard let first = parts.first else { continue }
      let id = String(first)
      let target = parts.count > 1 ? String(parts[1]) : ""
      let service: (String, String)
      var path: String?
      switch id {
      case "netflix":
        service = ("Netflix", "www.netflix.com")
        if target.wholeMatch(of: /[0-9]{7,9}/) != nil { path = "/title/" + target }
      case "apple":
        service = ("Apple TV", "tv.apple.com")
        if target.wholeMatch(of: /umc\.cmc\.[a-z0-9]{16,32}/) != nil {
          path = "/it/" + (kind == .movie ? "movie/" : "show/") + target
        }
      case "prime": service = ("Prime Video", "www.primevideo.com")
      case "disney": service = ("Disney+", "www.disneyplus.com")
      case "max": service = ("HBO Max", "www.hbomax.com")
      case "now": service = ("NOW", "www.nowtv.it")
      case "rai": service = ("RaiPlay", "www.raiplay.it")
      case "mediaset": service = ("Mediaset Infinity", "mediasetinfinity.mediaset.it")
      default: continue
      }
      guard let url = URL(string: "https://" + service.1 + (path ?? "/")) else { continue }
      let option = Provider(id: id, name: service.0, url: url, exact: path != nil)
      if let index = result.firstIndex(where: { $0.id == id }) {
        if option.exact { result[index] = option }
      } else {
        result.append(option)
      }
    }
    return result
  }
}

extension Screening {
  func pin(_ title: Title) -> Bool? {
    guard shelves.capabilities?.contains("retention") == true else { return nil }
    return confirmedPins[title.id] ?? shelves.all.first(where: { $0.id == title.id })?.pinned
      ?? title.pinned
  }

  func keep(_ title: Title, pinned: Bool) async {
    guard let client, pin(title) != nil, pinChanges.insert(title.id).inserted else { return }
    defer { pinChanges.remove(title.id) }
    pinErrors[title.id] = nil
    do {
      try await client.keep(title, pinned: pinned)
      guard self.client?.pairing == client.pairing else { return }
      confirmedPins[title.id] = pinned
    } catch {
      guard self.client?.pairing == client.pairing else { return }
      pinErrors[title.id] =
        "The Mini didn’t confirm the change. Refresh your library and try again."
    }
  }
}
