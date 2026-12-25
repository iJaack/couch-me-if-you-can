import AVFoundation
import CryptoKit
import Foundation

extension Title {
  var hasMediaID: Bool {
    id.wholeMatch(of: /(?:m-[1-9][0-9]{0,11}|e-[1-9][0-9]{0,11}-[1-9][0-9]{0,2}-[1-9][0-9]{0,3})/)
      != nil
  }
}

enum DownloadSize {
  static func text(_ bytes: Int64) -> String {
    ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
  }

  static func check(_ needed: Int64, available: Int64?) throws {
    guard needed > 0 else { throw HubError.invalid }
    // Leave room for the manifest and file system bookkeeping.
    if let available, needed > max(0, available - 16_777_216) {
      throw HubError.space(needed - max(0, available - 16_777_216))
    }
  }
}

struct OfflineFile: Codable, Sendable {
  let title: Title
  let size: Int64
  let hash: Data
  let saved: Date
  /// When the download was asked for. Missing in records from earlier builds.
  var requested: Date?

  static func hasSize(_ url: URL, _ size: Int64) -> Bool {
    guard size > 0,
      let values = try? url.resourceValues(forKeys: [
        .isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey,
      ])
    else { return false }
    return values.isRegularFile == true && values.isSymbolicLink != true
      && values.fileSize == Int(exactly: size)
  }

  // Read in bounded chunks off the main actor, including on an offline cold launch.
  @concurrent static func inspect(_ url: URL, size: Int64) async throws -> Data {
    guard hasSize(url, size) else { throw HubError.damaged }
    let asset = AVURLAsset(url: url)
    guard try await asset.load(.isPlayable),
      try await asset.load(.duration).seconds.isFinite,
      try await asset.load(.duration).seconds > 0,
      try await !asset.loadTracks(withMediaType: .video).isEmpty
    else { throw HubError.damaged }
    let handle = try FileHandle(forReadingFrom: url)
    defer { try? handle.close() }
    var digest = SHA256()
    var total: Int64 = 0
    while let chunk = try handle.read(upToCount: 1_048_576), !chunk.isEmpty {
      try Task.checkCancellation()
      total += Int64(chunk.count)
      digest.update(data: chunk)
    }
    guard total == size else { throw HubError.damaged }
    return Data(digest.finalize())
  }
}

/// One directory per Mini and one atomically published directory per exact episode or movie.
/// No paths, pairing codes, session IDs or tokens are serialized with a download.
struct OfflineStore: Sendable {
  let root: URL
  private var fm: FileManager { FileManager.default }

  init(base: URL, origin: URL) {
    let identity = origin.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
    let key = SHA256.hash(data: Data(identity.utf8)).map { String(format: "%02x", $0) }.joined()
    root = base.appending(path: key)
  }

  func prepare() throws {
    var directory = root
    try fm.createDirectory(
      at: directory, withIntermediateDirectories: true,
      attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication])
    var options = URLResourceValues()
    options.isExcludedFromBackup = true
    try directory.setResourceValues(options)
  }

  func stage() throws -> URL {
    try prepare()
    let folder = root.appending(path: ".incoming-\(UUID().uuidString)")
    try fm.createDirectory(at: folder, withIntermediateDirectories: false)
    return folder
  }

  func directory(_ title: Title) -> URL {
    root.appending(path: title.id)
  }

  func movie(_ title: Title) -> URL {
    directory(title).appending(path: "video.mp4")
  }

  func available() throws -> Int64? {
    try root.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey])
      .volumeAvailableCapacityForImportantUsage
  }

  func restore() throws -> [String: OfflineFile] {
    guard fm.fileExists(atPath: root.path) else { return [:] }
    var records = [String: OfflineFile]()
    for folder in try fm.contentsOfDirectory(at: root, includingPropertiesForKeys: nil) {
      if folder.lastPathComponent.hasPrefix(".incoming-") {
        try? fm.removeItem(at: folder)
        continue
      }
      guard let data = try? Data(contentsOf: folder.appending(path: "info.json")),
        let record = try? JSONDecoder().decode(OfflineFile.self, from: data),
        record.title.hasMediaID, record.title.id == folder.lastPathComponent,
        record.hash.count == 32, record.size > 0
      else { continue }
      records[record.title.id] = record
    }
    return records
  }

  var pending: URL { root.appending(path: "pending.json") }
  func savePending(_ titles: [Title]) throws {
    try prepare()
    try JSONEncoder().encode(titles).write(to: pending, options: .atomic)
  }

  func publish(_ record: OfflineFile, from stage: URL) throws {
    guard record.title.hasMediaID,
      OfflineFile.hasSize(stage.appending(path: "video.mp4"), record.size)
    else { throw HubError.damaged }
    try JSONEncoder().encode(record).write(to: stage.appending(path: "info.json"), options: .atomic)
    let target = directory(record.title)
    if fm.fileExists(atPath: target.path) {
      _ = try fm.replaceItemAt(target, withItemAt: stage)
    } else {
      try fm.moveItem(at: stage, to: target)
    }
  }

  func remove(_ title: Title) throws {
    guard title.hasMediaID else { throw HubError.invalid }
    if fm.fileExists(atPath: directory(title).path) { try fm.removeItem(at: directory(title)) }
  }

  func clear() throws {
    if fm.fileExists(atPath: root.path) { try fm.removeItem(at: root) }
  }
}
