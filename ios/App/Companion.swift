import Foundation
import Network
import Security

enum HubError: Error, LocalizedError, Equatable {
  case session, damaged, changed, storage
  case space(Int64)
  case address, pairing, expired, identity, network, invalid, unavailable, keychain, library
  case qr, cameraDenied, cameraUnavailable, lookup, offline, timeout, refused, secure, service

  static func connection(_ error: Error) -> HubError {
    if let failure = error as? HubError { return failure }
    let failure = error as NSError
    if failure.domain == NSCocoaErrorDomain {
      return failure.code == NSFileWriteOutOfSpaceError ? .space(0) : .storage
    }
    if failure.domain == NSPOSIXErrorDomain, failure.code == ENOSPC { return .space(0) }
    guard let urlError = error as? URLError else { return .network }
    switch urlError.code {
    case .cannotFindHost, .dnsLookupFailed: return .lookup
    case .notConnectedToInternet, .dataNotAllowed, .internationalRoamingOff: return .offline
    case .cannotWriteToFile, .cannotCreateFile, .cannotMoveFile:
      if let reason = failure.userInfo[NSUnderlyingErrorKey] as? Error { return connection(reason) }
      return .storage
    case .timedOut: return .timeout
    case .cannotConnectToHost: return .refused
    case .secureConnectionFailed, .serverCertificateHasBadDate, .serverCertificateNotYetValid,
      .serverCertificateUntrusted, .serverCertificateHasUnknownRoot,
      .appTransportSecurityRequiresSecureConnection:
      return .secure
    default: return .network
    }
  }

  var title: String {
    switch self {
    case .expired: "Pair this iPhone again"
    case .unavailable: "No longer on the Mini"
    case .session: "Session ended"
    case .changed, .invalid: "Couldn’t verify this video"
    case .storage: "Can’t save on this iPhone"
    case .space(let needed):
      needed > 0 ? "Free up \(DownloadSize.text(needed))" : "Not enough space"
    case .damaged: "This copy won’t open"
    case .network: "Can’t reach the Mini"
    case .lookup: "Mini not found"
    case .offline: "You’re offline"
    case .timeout: "Mini timed out"
    case .refused, .service: "Mini unavailable"
    case .secure: "Connection not secure"
    case .qr: "Unrecognized QR"
    case .cameraDenied: "Camera access is off"
    case .cameraUnavailable: "Camera unavailable"
    case .pairing: "Check the code"
    case .address: "Check the address"
    case .identity: "Check Tailscale"
    default: "Couldn’t pair"
    }
  }

  var retryable: Bool {
    switch self {
    case .lookup, .offline, .timeout, .refused, .service, .network, .identity, .secure: true
    default: false
    }
  }

  var isTransientConnectionFailure: Bool {
    switch self {
    case .lookup, .offline, .timeout, .refused, .network: true
    default: false
    }
  }

  var errorDescription: String? {
    switch self {
    case .qr: "Scan the TV Hub code from pair.command on your Mac."
    case .cameraDenied:
      "Allow camera access for TV Hub in Settings, or enter the details from your Mac."
    case .cameraUnavailable:
      "Close other camera apps and try again, or enter the details from your Mac."
    case .lookup:
      "Your device couldn’t look up the Mini’s address. Check that Tailscale is connected and its DNS is on."
    case .offline: "Connect to Wi-Fi or enable mobile data for TV Hub, then reconnect Tailscale."
    case .timeout:
      "The Mini didn’t reply in time. Check that it’s awake and Tailscale is connected on both devices."
    case .refused:
      "Check that the Mini’s mobile service is running and accepting connections on port 10443."
    case .secure:
      "The secure connection failed. Check the Mini’s address, certificate and device clocks."
    case .service:
      "The Mini’s mobile service returned an error. Check the service on your Mac and retry."
    case .address: "Use the private HTTPS address ending in .ts.net:10443 from your Mac."
    case .pairing: "Code invalid or expired. Generate a new code on your Mac."
    case .expired:
      "Get a fresh pairing code from the same Mini. Your downloads stay on this iPhone."
    case .identity: "Access denied. Connect Tailscale with the same account as your Mini."
    case .network:
      "Check that the Mini is awake and Tailscale is connected on both devices, then retry."
    case .invalid: "The Mini returned an unexpected response. Check the mobile service."
    case .unavailable:
      "Save this title on the Mini and refresh your library to stream or download it again."
    case .session: "The Mini ended this session. Try again to start a new one."
    case .storage: "Check iPhone Storage in Settings and try again."
    case .changed: "The file changed or was incomplete. Try again to download a fresh copy."
    case .space:
      "Remove a download, or go to Settings › General › iPhone Storage. You can still stream from the Mini."
    case .damaged:
      "The file on this iPhone is missing or damaged. Download a fresh copy from the Mini or stream it instead."
    case .keychain: "Unlock this device to use the pairing in Keychain."
    case .library: "Couldn’t save your library on this device."
    }
  }
}

struct Pairing: Codable, Equatable, Sendable {
  let origin: URL
  let token: String

  static func address(_ input: String) throws -> URL {
    let text = input.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    let label = #"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"#
    let pattern = #"^https://\#(label)\.\#(label)\.ts\.net:10443/?$"#
    var valid = text.range(of: pattern, options: .regularExpression) != nil
    #if DEBUG && targetEnvironment(simulator)
      valid = valid || text == "http://127.0.0.1:19190"
    #endif
    guard valid, let url = URL(string: text) else { throw HubError.address }
    return url
  }

  private static var keyAccount: String {
    #if os(macOS)
    "mac"
    #else
    "mobile"
    #endif
  }

  private static let key: [String: String] = [
    kSecClass as String: kSecClassGenericPassword as String,
    kSecAttrService as String: "me.jaack.tvhub.companion",
    kSecAttrAccount as String: keyAccount,
  ]

  static func current() throws -> Pairing? {
    var query: [String: Any] = key
    query[kSecReturnData as String] = true
    var item: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &item)
    if status == errSecItemNotFound { return nil }
    guard status == errSecSuccess, let bytes = item as? Data,
      let value = try? JSONDecoder().decode(Pairing.self, from: bytes),
      (try? address(value.origin.absoluteString)) != nil
    else { throw HubError.keychain }
    return value
  }

  func store(replacing: Bool = false) throws {
    var record: [String: Any] = Self.key
    #if os(iOS)
    record[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
    #endif
    record[kSecValueData as String] = try JSONEncoder().encode(self)
    if replacing {
      guard
        SecItemUpdate(
          Self.key as CFDictionary,
          [kSecValueData as String: record[kSecValueData as String]!] as CFDictionary)
          == errSecSuccess
      else { throw HubError.keychain }
      return
    }
    guard SecItemAdd(record as CFDictionary, nil) == errSecSuccess else { throw HubError.keychain }
  }

  static func clear() throws {
    let status = SecItemDelete(key as CFDictionary)
    guard status == errSecSuccess || status == errSecItemNotFound else { throw HubError.keychain }
  }
}

private final class NoRedirect: NSObject, URLSessionTaskDelegate {
  func urlSession(
    _ session: URLSession, task: URLSessionTask,
    willPerformHTTPRedirection response: HTTPURLResponse,
    newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void
  ) {
    completionHandler(nil)
  }
}

struct Companion: Sendable {
  let pairing: Pairing
  var viewer = "jaack"
  private var api: String { viewer == "jaack" ? "v1" : "v1/profiles/alexa" }
  private static let http = session()
  private static let libraryHTTP = session(resourceTimeout: 25)

  enum Traffic: Hashable {
    case regular, library, unmeteredDownload
  }

  private actor DirectSessions {
    private struct Route {
      let listener: NWListener
      let session: URLSession
    }

    private struct Key: Hashable {
      let host: String
      let traffic: Traffic
      let home: Bool
    }
    private var routes: [Key: Task<Route, Error>] = [:]
    private var retryAfter: [String: ContinuousClock.Instant] = [:]

    func failed(_ host: String) { retryAfter[host] = .now + .seconds(10) }
    func canTry(_ host: String) -> Bool { retryAfter[host].map { $0 <= .now } ?? true }

    func session(for traffic: Traffic, host: String, home: Bool) async throws -> URLSession {
      let key = Key(host: host, traffic: traffic, home: home)
      if let route = routes[key] { return try await route.value.session }
      let route = Task {
        let (listener, proxy) = try await DirectMiniRoute(pairedHost: host, home: home).start(
          restrictData: traffic == .unmeteredDownload)
        let config = Companion.configuration(resourceTimeout: traffic == .library ? 25 : nil)
        config.proxyConfigurations = [proxy]
        let session = URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
        return Route(listener: listener, session: session)
      }
      routes[key] = route
      do {
        return try await route.value.session
      } catch {
        routes[key] = nil
        throw error
      }
    }
  }

  private static let directSessions = DirectSessions()

  private static func configuration(resourceTimeout: TimeInterval?) -> URLSessionConfiguration {
    let config = URLSessionConfiguration.ephemeral
    config.httpShouldSetCookies = false
    config.urlCache = nil
    config.allowsCellularAccess = true
    config.timeoutIntervalForRequest = 20
    if let resourceTimeout { config.timeoutIntervalForResource = resourceTimeout }
    return config
  }

  private static func session(resourceTimeout: TimeInterval? = nil) -> URLSession {
    URLSession(configuration: configuration(resourceTimeout: resourceTimeout),
      delegate: NoRedirect(), delegateQueue: nil)
  }

  private func session(for traffic: Traffic = .regular) async throws -> URLSession {
    #if os(iOS)
    if let host = pairing.origin.host, DirectMiniRoute.applies(to: pairing.origin) {
      return try await Self.directSessions.session(for: traffic, host: host, home: false)
    }
    #endif
    return traffic == .library ? Self.libraryHTTP : Self.http
  }

  // The CONNECT tunnel changes only the socket destination. URLSession still
  // authenticates the original paired DNS name before sending any HTTP bytes.
  func routed<T: Sendable>(
    _ request: URLRequest, traffic: Traffic,
    operation: (URLSession) async throws -> T
  ) async throws -> T {
    if !pairing.token.isEmpty, pairing.origin.scheme == "https",
      let host = pairing.origin.host, await Self.directSessions.canTry(host) {
      var submittedWrite = false
      do {
        let local = try await Self.directSessions.session(for: traffic, host: host, home: true)
        if request.httpMethod == "POST" {
          // A lost response must never duplicate a state-changing operation.
          var probe = URLRequest(url: pairing.origin.appending(path: "v1/home"))
          probe.httpMethod = "HEAD"
          probe.timeoutInterval = 3
          probe.setValue("Bearer " + pairing.token, forHTTPHeaderField: "Authorization")
          let (_, response) = try await local.data(for: probe)
          guard let http = response as? HTTPURLResponse else { throw HubError.invalid }
          switch http.statusCode {
          case 200: submittedWrite = true
          case 401: throw HubError.expired
          case 403: throw HubError.identity
          default: throw HubError.service
          }
        }
        return try await operation(local)
      } catch {
        try Task.checkCancellation()
        guard error is NWError || (error is URLError && (error as? URLError)?.code != .cancelled)
        else { throw error }
        await Self.directSessions.failed(host)
        if submittedWrite { throw error }
      }
    }
    return try await operation(session(for: traffic))
  }

  static func pair(address: String, code: String, deviceName: String? = nil) async throws -> Pairing {
    let invite = try PairInvite(address: address, code: code)
    let url = invite.origin
    let client = Companion(pairing: Pairing(origin: url, token: ""))
    struct Response: Decodable { let token: String }
    var payload: [String: Any] = ["code": invite.code]
    if let deviceName, !deviceName.isEmpty { payload["name"] = String(deviceName.prefix(48)) }
    let response: Response = try await client.request("pair", body: payload)
    guard !response.token.isEmpty else { throw HubError.invalid }
    return Pairing(origin: url, token: response.token)
  }

  private func send(
    _ request: URLRequest, traffic: Traffic = .regular
  ) async throws -> (Data, HTTPURLResponse) {
    var req = request
    if !pairing.token.isEmpty {
      req.setValue("Bearer " + pairing.token, forHTTPHeaderField: "Authorization")
    }
    let (data, response) = try await routed(req, traffic: traffic) { try await $0.data(for: req) }
    guard let http = response as? HTTPURLResponse else { throw HubError.network }
    switch http.statusCode {
    case 200, 206: return (data, http)
    case 401: throw pairing.token.isEmpty ? HubError.pairing : HubError.expired
    case 403: throw HubError.identity
    case 404: throw pairing.token.isEmpty ? HubError.service : HubError.unavailable
    case 409: throw pairing.token.isEmpty ? HubError.service : HubError.session
    case 416: throw HubError.changed
    default: throw HubError.service
    }
  }

  func request<Value: Decodable>(
    _ path: String, query: [URLQueryItem] = [],
    body: [String: Any]? = nil, traffic: Traffic = .regular
  ) async throws -> Value {
    var url = pairing.origin.appending(path: "\(api)/\(path)")
    if !query.isEmpty {
      var components = URLComponents(url: url, resolvingAgainstBaseURL: false)!
      components.queryItems = query
      // The Mini uses form-style query parsing, where an unescaped plus is a space.
      components.percentEncodedQuery = components.percentEncodedQuery?.replacingOccurrences(
        of: "+", with: "%2B")
      guard let encoded = components.url else { throw HubError.invalid }
      url = encoded
    }
    var req = URLRequest(url: url)
    if let body {
      req.httpMethod = "POST"
      req.httpBody = try JSONSerialization.data(withJSONObject: body)
      req.setValue("application/json", forHTTPHeaderField: "Content-Type")
    }
    let (data, _) = try await send(req, traffic: traffic)
    guard let value = try? JSONDecoder().decode(Value.self, from: data) else {
      throw HubError.invalid
    }
    return value
  }

  func miniActions(_ id: String, next: Bool = false) async throws -> MiniActionStatus {
    var query = [URLQueryItem(name: "id", value: id)]
    if next { query.append(.init(name: "next", value: "1")) }
    return try await request("title-actions", query: query)
  }

  func miniAction(
    _ id: String, action: String, language: String?, episodes: [String]?
  ) async throws -> MiniActionReply {
    var body: [String: Any] = ["id": id, "action": action]
    if let language { body["language"] = language }
    if let episodes { body["episodes"] = episodes }
    return try await request("title-actions", body: body)
  }

  func captions(_ title: Title, language: String) async throws -> String {
    struct Sidecar: Decodable { let text: String }
    let file: Sidecar = try await request(
      "captions",
      query: [.init(name: "id", value: title.id), .init(name: "language", value: language)])
    guard file.text.utf8.count <= 750_000 else { throw HubError.invalid }
    return file.text
  }

  func keep(_ title: Title, pinned: Bool) async throws {
    struct Confirmation: Decodable { let pinned: Bool }
    let result: Confirmation = try await request("keep", body: ["id": title.id, "pinned": pinned])
    guard result.pinned == pinned else { throw HubError.invalid }
  }

  func prioritize(_ title: Title) async throws {
    let result: Reply = try await request("prioritize", body: ["id": title.id])
    guard result.ok else { throw HubError.unavailable }
  }

  func setFutureLanguage(_ language: String, for title: Title) async throws {
    struct Confirmation: Decodable { let language: String }
    let result: Confirmation = try await request(
      "future-language", body: ["id": title.id, "language": language])
    guard result.language == language else { throw HubError.invalid }
  }

  func setTrackPreference(audio: String?, subtitles: String?, for title: Title) async throws {
    var body = ["id": title.id]
    body["audio"] = audio
    body["subtitles"] = subtitles
    let result: Reply = try await request("track-preference", body: body)
    guard result.ok else { throw HubError.unavailable }
  }

  func providers(_ title: Title) async throws -> [Provider] {
    guard let trakt = title.trakt else { throw HubError.unavailable }
    struct Availability: Decodable {
      let offers: [String]
      let region: String
    }
    let result: Availability = try await request(
      "availability",
      body: [
        "name": String(title.name.prefix(80)), "type": title.category.rawValue, "trakt": trakt,
      ])
    guard result.region == "IT" else { throw HubError.invalid }
    return Provider.options(result.offers, kind: title.category)
  }

  func rooms() async throws -> [Room] {
    struct Reply: Decodable { let rooms: [Room] }
    let result: Reply = try await request("rooms")
    return result.rooms
  }

  func prepare(_ action: String, on room: Room) async throws -> TVConfirmation {
    try await request("television", body: ["room": room.id, "action": action])
  }

  func launch(_ action: String, on room: Room, confirmation: String) async throws {
    let result: Reply = try await request(
      "television", body: ["room": room.id, "action": action, "confirm": confirmation])
    guard result.ok else { throw HubError.invalid }
  }

  func youtube(_ action: String? = nil) async throws -> YouTubeResponse {
    try await request("youtube", body: action.map { ["action": $0] })
  }

  func activity() async throws -> TraktActivity { try await request("trakt") }

  func submit(_ event: TraktEvent) async throws -> TraktReply {
    var payload =
      try JSONSerialization.jsonObject(with: JSONEncoder().encode(event)) as? [String: Any]
    payload?.removeValue(forKey: "title")
    guard let payload else { throw HubError.invalid }
    return try await request("trakt", body: payload)
  }

  func library() async throws -> Shelves {
    let shelves: Shelves = try await request("library", traffic: .library)
    guard (shelves.viewer ?? "jaack") == viewer else { throw HubError.invalid }
    return shelves
  }

  struct Results: Decodable, Sendable {
    let titles: [Title]
    let next: String?
    let missing: [String]?
  }

  func search(_ criteria: CatalogueQuery, page: Int, source: String) async throws -> Results {
    try await request(
      "search",
      query: [
        .init(name: "q", value: String(criteria.term.prefix(80))),
        .init(name: "type", value: criteria.kind.rawValue),
        .init(name: "page", value: String(page)),
        .init(name: "source", value: source),
      ])
  }

  func recommendations(_ kind: SearchKind) async throws -> [Title] {
    let results: Results = try await request(
      "recommendations",
      query: [
        .init(name: "type", value: kind.rawValue)
      ])
    return results.titles
  }

  struct Reply: Decodable { let ok: Bool }

  func disconnect() async throws {
    let reply: Reply = try await request("disconnect", body: ["confirm": true])
    guard reply.ok else { throw HubError.invalid }
  }

  func lease(_ title: Title, session: String, action: String) async throws {
    do {
      let reply: Reply = try await request(
        "lease", body: ["id": title.id, "session": session, "action": action])
      guard reply.ok else { throw HubError.unavailable }
    } catch HubError.session where action == "start" {
      // Older Minis may reply 409 for both a busy lease and an evicted file.
      if let latest = try? await library().all.first(where: { $0.id == title.id }), !latest.ready {
        throw HubError.unavailable
      }
      throw HubError.session
    }
  }

  func range(_ id: String, session: String, start: Int64, end: Int64) async throws -> (Data, Int64)
  {
    guard start >= 0, end >= start, end - start < 1_048_576,
      id.range(of: #"^[me]-[0-9-]+$"#, options: .regularExpression) != nil
    else { throw HubError.invalid }
    var req = URLRequest(url: pairing.origin.appending(path: "\(api)/media/\(id)"))
    req.setValue("bytes=\(start)-\(end)", forHTTPHeaderField: "Range")
    req.setValue(session, forHTTPHeaderField: "X-Playback-Session")
    let (data, response) = try await send(req)
    guard response.statusCode == 206, response.mimeType == "video/mp4",
      let header = response.value(forHTTPHeaderField: "Content-Range"),
      let total = Int64(header.split(separator: "/").last ?? ""), total > start,
      header == "bytes \(start)-\(min(end, total - 1))/\(total)",
      Int64(data.count) == min(end, total - 1) - start + 1
    else { throw HubError.invalid }
    return (data, total)
  }
}

// A download owns its lease. It never uses the player's byte ranges or joins two
// responses. The Mini can replace a cached file without changing its length.
extension Companion {
  private static func transfer(
    _ request: URLRequest, session: URLSession, size: Int64, destination: URL,
    progress: @escaping @Sendable (Int64) -> Void
  ) async throws {
    // Use the owning task's counters. A completion-based download can bypass
    // URLSessionDownloadDelegate progress callbacks on the Duo runtime.
    let (events, completion) = AsyncThrowingStream<Void, Error>.makeStream()
    let task = session.downloadTask(with: request) { file, response, error in
      do {
        if let error { throw error }
        guard let file, let response, try length(response) == size else { throw HubError.changed }
        // The temporary URL expires when this callback returns.
        try FileManager.default.moveItem(at: file, to: destination)
        completion.finish()
      } catch {
        completion.finish(throwing: error)
      }
    }
    try Task.checkCancellation()
    task.resume()
    let monitor = Task {
      var last: Int64 = 0
      while !Task.isCancelled {
        let count = task.countOfBytesReceived
        if count > last {
          progress(count)
          last = count
        }
        try await Task.sleep(for: .milliseconds(125))
      }
    }
    defer {
      monitor.cancel()
      task.cancel()
    }
    for try await _ in events {}
    try Task.checkCancellation()
  }

  func mediaRequest(_ title: Title, session: String, cellular: Bool) throws -> URLRequest {
    guard title.ready, title.hasMediaID else { throw HubError.invalid }
    var request = URLRequest(url: pairing.origin.appending(path: "\(api)/media/\(title.id)"))
    request.allowsCellularAccess = cellular
    request.allowsExpensiveNetworkAccess = cellular
    request.allowsConstrainedNetworkAccess = cellular
    request.setValue("Bearer " + pairing.token, forHTTPHeaderField: "Authorization")
    request.setValue(session, forHTTPHeaderField: "X-Playback-Session")
    request.setValue("identity", forHTTPHeaderField: "Accept-Encoding")
    return request
  }

  static func length(_ raw: URLResponse) throws -> Int64 {
    guard let response = raw as? HTTPURLResponse else { throw HubError.invalid }
    switch response.statusCode {
    case 401: throw HubError.expired
    case 403: throw HubError.identity
    case 404: throw HubError.unavailable
    case 409: throw HubError.session
    case 200: break
    default: throw HubError.service
    }
    guard response.mimeType == "video/mp4", response.expectedContentLength > 0 else {
      throw HubError.invalid
    }
    return response.expectedContentLength
  }

  func fetchMovie(
    _ title: Title, cellular: Bool, destination: URL,
    prepare: @Sendable (Int64) async throws -> Void,
    progress: @escaping @Sendable (Int64) -> Void
  ) async throws {
    let session = UUID().uuidString.lowercased()
    let request = try mediaRequest(title, session: session, cellular: cellular)
    try await lease(title, session: session, action: "start")
    defer { Task { try? await lease(title, session: session, action: "stop") } }
    // Only the metadata probe may use a metered connection before confirmation.
    var probe = try mediaRequest(title, session: session, cellular: true)
    probe.httpMethod = "HEAD"
    let (_, info) = try await routed(probe, traffic: .regular) { try await $0.data(for: probe) }
    let size = try Self.length(info)
    try await prepare(size)
    try Task.checkCancellation()
    try await withThrowingTaskGroup(of: Void.self) { group in
      group.addTask {
        while true {
          try await Task.sleep(for: .seconds(35))
          try await lease(title, session: session, action: "heartbeat")
        }
      }
      group.addTask {
        try await routed(request, traffic: cellular ? .regular : .unmeteredDownload) { downloadSession in
          try await Self.transfer(request, session: downloadSession, size: size,
            destination: destination, progress: progress)
        }
      }
      defer { group.cancelAll() }
      try await group.next()
    }
  }
}
