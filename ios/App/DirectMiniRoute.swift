import Foundation
import Network

// A loopback CONNECT proxy lets URLSession keep the paired HTTPS hostname for SNI
// and trust evaluation for both Bonjour and the configured Tailscale IP.
struct DirectMiniRoute: Sendable {
  let pairedHost: String
  let home: Bool

  // The household Mini is set at build time in ios/Config/Local.xcconfig, which git ignores.
  // Without it, the remote path uses ordinary DNS.
  private static let hostname = configured("TVHubDirectHost")
  private static let port: NWEndpoint.Port = 10443
  private static let address = configured("TVHubDirectAddress").flatMap(IPv4Address.init)

  private static func configured(_ key: String) -> String? {
    guard let value = Bundle.main.object(forInfoDictionaryKey: key) as? String else { return nil }
    let trimmed = value.trimmingCharacters(in: .whitespaces)
    return trimmed.isEmpty ? nil : trimmed
  }
  private static let loopback = IPv4Address.loopback
  private static let queue = DispatchQueue(label: "me.jaack.tvhub.direct-mini")

  static func applies(to origin: URL) -> Bool {
    applies(to: origin, hostname: hostname, address: address)
  }

  static func applies(to origin: URL, hostname: String?, address: IPv4Address?) -> Bool {
    guard let hostname, address != nil else { return false }
    return origin.scheme == "https" && origin.host == hostname && origin.port == Int(port.rawValue)
  }

  func start(restrictData: Bool) async throws -> (NWListener, ProxyConfiguration) {
    let parameters = NWParameters.tcp
    parameters.requiredLocalEndpoint = .hostPort(host: .ipv4(Self.loopback), port: .any)
    let listener = try NWListener(using: parameters)
    listener.newConnectionHandler = { client in
      client.start(queue: Self.queue)
      readConnect(client, buffered: Data(), restrictData: restrictData)
    }
    let proxyPort: NWEndpoint.Port = try await withCheckedThrowingContinuation { continuation in
      listener.stateUpdateHandler = { state in
        switch state {
        case .ready:
          listener.stateUpdateHandler = nil
          if let port = listener.port {
            continuation.resume(returning: port)
          } else {
            listener.cancel()
            continuation.resume(throwing: URLError(.cannotConnectToHost))
          }
        case .failed(let error), .waiting(let error):
          listener.stateUpdateHandler = nil
          listener.cancel()
          continuation.resume(throwing: error)
        default:
          break
        }
      }
      listener.start(queue: Self.queue)
    }
    var proxy = ProxyConfiguration(httpCONNECTProxy: .hostPort(host: .ipv4(Self.loopback), port: proxyPort))
    proxy.allowFailover = false
    return (listener, proxy)
  }

  private static let headerEnd = Data([13, 10, 13, 10])
  private var connectLine: String { "CONNECT \(pairedHost):10443 HTTP/1.1" }

  private func readConnect(_ client: NWConnection, buffered: Data, restrictData: Bool) {
    client.receive(minimumIncompleteLength: 1, maximumLength: 8192 - buffered.count) {
      chunk, _, complete, error in
      guard !complete, error == nil, let chunk, !chunk.isEmpty else {
        client.cancel()
        return
      }
      let header = buffered + chunk
      if let end = header.range(of: Self.headerEnd) {
        guard end.upperBound == header.endIndex,
          let firstLine = header.range(of: Data([13, 10])),
          header.prefix(upTo: firstLine.lowerBound).elementsEqual(connectLine.utf8)
        else {
          client.cancel()
          return
        }
        connect(client, restrictData: restrictData)
      } else if header.count < 8192 {
        readConnect(client, buffered: header, restrictData: restrictData)
      } else {
        client.cancel()
      }
    }
  }

  private func connect(_ client: NWConnection, restrictData: Bool) {
    let parameters = NWParameters.tcp
    parameters.preferNoProxies = true
    if restrictData {
      parameters.prohibitedInterfaceTypes = [.cellular]
      parameters.prohibitExpensivePaths = true
      parameters.prohibitConstrainedPaths = true
    }
    let endpoint: NWEndpoint
    if home {
      parameters.prohibitedInterfaceTypes = [.cellular, .other, .loopback]
      endpoint = .service(name: "TV Hub", type: "_tvhub._tcp", domain: "local.", interface: nil)
    } else {
      guard let address = Self.address else { client.cancel(); return }
      endpoint = .hostPort(host: .ipv4(address), port: Self.port)
    }
    let upstream = NWConnection(to: endpoint, using: parameters)
    let timeout = DispatchSource.makeTimerSource(queue: Self.queue)
    timeout.setEventHandler {
      client.cancel()
      upstream.cancel()
    }
    timeout.schedule(deadline: .now() + .seconds(home ? 2 : 10))
    timeout.activate()
    upstream.stateUpdateHandler = { state in
      switch state {
      case .ready:
        timeout.cancel()
        upstream.stateUpdateHandler = nil
        client.send(
          content: Data("HTTP/1.1 200 Connection Established\r\n\r\n".utf8),
          completion: .contentProcessed { error in
            guard error == nil else {
              client.cancel()
              upstream.cancel()
              return
            }
            Self.forward(client, to: upstream)
            Self.forward(upstream, to: client)
          })
      case .waiting, .failed, .cancelled:
        timeout.cancel()
        upstream.stateUpdateHandler = nil
        client.cancel()
        upstream.cancel()
      default:
        break
      }
    }
    upstream.start(queue: Self.queue)
  }

  private static func forward(_ source: NWConnection, to destination: NWConnection) {
    source.receive(minimumIncompleteLength: 1, maximumLength: 64 * 1024) {
      chunk, _, complete, error in
      guard error == nil else {
        source.cancel()
        destination.cancel()
        return
      }
      destination.send(
        content: chunk, contentContext: complete ? .finalMessage : .defaultMessage,
        isComplete: complete, completion: .contentProcessed { error in
          if error != nil || complete {
            source.cancel()
            destination.cancel()
          } else {
            Self.forward(source, to: destination)
          }
        })
    }
  }
}
