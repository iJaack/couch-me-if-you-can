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

struct LiveChannel: Codable, Identifiable, Sendable {
  struct Programme: Codable, Sendable {
    let start: Double
    let end: Double
    let title: String

    init(from decoder: any Decoder) throws {
      var values = try decoder.unkeyedContainer()
      start = try values.decode(Double.self)
      end = try values.decode(Double.self)
      title = try values.decode(String.self)
    }

    func encode(to encoder: any Encoder) throws {
      var values = encoder.unkeyedContainer()
      try values.encode(start)
      try values.encode(end)
      try values.encode(title)
    }
  }

  let id: String
  let name: String
  let number: String?
  let logo: String?
  let quality: String?
  let stream: String
  let country: String
  let categories: [String]
  let schedule: [Programme]
  let expiresAt: Double

  var streamURL: URL? { Self.httpsURL(stream) }
  var logoURL: URL? { logo.flatMap(Self.httpsURL) }

  func available(at now: Double) -> Bool {
    !id.isEmpty && !name.isEmpty && streamURL != nil && expiresAt > now
  }

  func programmes(at now: Double) -> (current: Programme?, next: Programme?) {
    let current = schedule.filter { $0.start <= now && now < $0.end }.max { $0.start < $1.start }
    let next = schedule.filter { $0.end > $0.start && $0.start > now && $0.start >= (current?.end ?? now) }
      .min { $0.start < $1.start }
    return (current, next)
  }

  private static func httpsURL(_ text: String) -> URL? {
    guard let url = URL(string: text), url.scheme?.lowercased() == "https",
      let host = url.host, !host.isEmpty, url.user == nil, url.password == nil
    else { return nil }
    return url
  }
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

  func isPrioritized(_ title: Title) -> Bool {
    prioritizedIDs.contains(title.id)
      || shelves.all.first(where: { $0.id == title.id })?.prioritized == true
      || title.prioritized == true
  }

  func prioritize(_ title: Title) async {
    guard let client,
      shelves.capabilities?.contains("prioritize") == true,
      !title.ready,
      !isPrioritized(title),
      prioritizing.insert(title.id).inserted
    else { return }
    defer { prioritizing.remove(title.id) }
    prioritizeErrors[title.id] = nil
    do {
      try await client.prioritize(title)
      guard self.client?.pairing == client.pairing else { return }
      prioritizedIDs.insert(title.id)
      await refresh()
    } catch {
      guard self.client?.pairing == client.pairing else { return }
      prioritizeErrors[title.id] =
        "Couldn’t prioritize on the Mini. Check the connection and try again."
    }
  }
}
