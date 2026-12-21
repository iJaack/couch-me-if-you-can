import Foundation

/// The TV cache stores optional WebVTT tracks beside the MP4. Keep them
/// separate from the verified movie so video checksums and byte ranges stay valid.
struct Caption: Sendable, Equatable {
  static let languages = [
    (code: "ita", name: "Italiano"), (code: "eng", name: "English"), (code: "spa", name: "Español"),
  ]

  let start: Double
  let end: Double
  let text: String

  static func parse(_ file: String) -> [Caption] {
    guard file.hasPrefix("WEBVTT"), file.utf8.count <= 750_000 else { return [] }
    func time(_ stamp: Substring) -> Double? {
      let fields = stamp.split(separator: ":")
      guard (2...3).contains(fields.count) else { return nil }
      var result = 0.0
      for field in fields {
        guard let value = Double(field), value.isFinite, value >= 0 else { return nil }
        result = result * 60 + value
      }
      return result
    }
    return file.replacingOccurrences(of: "\r\n", with: "\n").components(separatedBy: "\n\n")
      .compactMap { block in
        let lines = block.split(separator: "\n")
        guard let index = lines.firstIndex(where: { $0.contains("-->") }) else { return nil }
        let timing = lines[index].split(separator: " ")
        guard timing.count >= 3, timing[1] == "-->", let start = time(timing[0]),
          let end = time(timing[2]), end > start
        else { return nil }
        let text = lines.dropFirst(index + 1).joined(separator: "\n")
          .replacingOccurrences(of: "<[^>]{1,128}>", with: "", options: .regularExpression)
          .replacingOccurrences(of: "&amp;", with: "&")
        guard !text.isEmpty, text.count <= 800 else { return nil }
        return Caption(start: start, end: end, text: text)
      }.sorted { $0.start < $1.start }
  }

  static func load(_ title: Title, code: String, movie: URL?, client: Companion) async throws
    -> String
  {
    guard languages.contains(where: { $0.code == code }) else { throw HubError.invalid }
    if let movie {
      let url = movie.deletingPathExtension().appendingPathExtension(code + ".vtt")
      guard let size = try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize, size <= 750_000,
        OfflineFile.hasSize(url, Int64(size))
      else { throw HubError.unavailable }
      return try String(contentsOf: url, encoding: .utf8)
    }
    return try await client.captions(title, language: code)
  }
}
