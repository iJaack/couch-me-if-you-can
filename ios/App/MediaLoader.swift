import AVFoundation
import UniformTypeIdentifiers

/// The asset URL is deliberately inert. Authorization and the lease travel only
/// on bounded HTTPS requests to the paired server. All callbacks use .main.
@MainActor
final class MediaLoader: NSObject, @preconcurrency AVAssetResourceLoaderDelegate {
  private let client: Companion
  private let title: Title
  private let session: String
  private(set) var failure: HubError?
  private var tasks = [ObjectIdentifier: Task<Void, Never>]()

  init(client: Companion, title: Title, session: String) {
    self.client = client
    self.title = title
    self.session = session
  }

  func makeAsset() -> AVURLAsset {
    let asset = AVURLAsset(url: URL(string: "tvhub-media://player/stream.mp4")!)
    asset.resourceLoader.setDelegate(self, queue: .main)
    return asset
  }

  func resourceLoader(
    _ loader: AVAssetResourceLoader,
    shouldWaitForLoadingOfRequestedResource request: AVAssetResourceLoadingRequest
  ) -> Bool {
    let id = ObjectIdentifier(request)
    tasks[id] = Task { [weak self] in
      guard let self else { return }
      defer { tasks[id] = nil }
      do {
        try await serve(request)
        if !Task.isCancelled { request.finishLoading() }
      } catch {
        if !Task.isCancelled {
          failure = HubError.connection(error)
          request.finishLoading(with: error)
        }
      }
    }
    return true
  }

  private func serve(_ request: AVAssetResourceLoadingRequest) async throws {
    let data = request.dataRequest
    var offset = data?.currentOffset ?? 0
    let first = data?.requestedOffset ?? 0
    let length = Int64(data?.requestedLength ?? 2)
    guard offset >= 0, first >= 0, length > 0 else { throw HubError.invalid }
    let (limit, overflow) = first.addingReportingOverflow(length)
    var stop = overflow || data?.requestsAllDataToEndOfResource == true ? Int64.max : limit
    while offset < stop {
      try Task.checkCancellation()
      let end = offset + min(stop - offset, 524_288) - 1
      let (bytes, total) = try await client.range(
        title.id, session: session, start: offset, end: end)
      try Task.checkCancellation()
      if let info = request.contentInformationRequest {
        info.contentType = UTType.mpeg4Movie.identifier
        info.contentLength = total
        info.isByteRangeAccessSupported = true
      }
      guard let data else { break }
      data.respond(with: bytes)
      offset += Int64(bytes.count)
      stop = min(stop, total)
    }
  }

  func resourceLoader(
    _ loader: AVAssetResourceLoader, didCancel request: AVAssetResourceLoadingRequest
  ) {
    tasks.removeValue(forKey: ObjectIdentifier(request))?.cancel()
  }

  func cancel() {
    for task in tasks.values { task.cancel() }
    tasks.removeAll()
  }
}
