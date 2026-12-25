import SwiftUI

enum LibrarySection: String, CaseIterable {
  case watchlist = "Watchlist"
  case history = "History"
  case ratings = "Ratings"
  case downloads = "Downloads"
}

struct SharedPoint: Codable, Sendable {
  let position: Double?
  let duration: Double?
  let source: String
  let at: Double
}

struct TraktReply: Decodable, Sendable {
  let ok: Bool
  let reason: String?
}

struct TraktEvent: Codable, Identifiable, Sendable {
  let account: String
  let op: String
  let key: String
  var request = UUID().uuidString
  var at = Date().timeIntervalSince1970
  var rating: Int?
  var historyId: String?
  var position: Double?
  var duration: Double?
  var offline: Bool?
  var base: Double?
  var replace: Bool?
  var title: Title?
  var imported: Bool?
  var id: String { request }
  var isPosition: Bool { ["position", "pause", "start"].contains(op) }
}

struct TraktActivity: Codable, Sendable {
  var account: String
  var available: Bool
  var watchlist: [Title] = []
  var history: [Title] = []
  var ratings: [Title] = []
  var progress: [String: SharedPoint] = [:]
  var aliases: [String: String] = [:]
  var unmatched: [String] = []
  var pending = 0
  var updated = 0.0
  var changes: [TraktEvent]?
}

extension Title {
  var activityID: String? {
    if id.wholeMatch(of: /(?:[ms]-[1-9][0-9]*|e-[1-9][0-9]*-[1-9][0-9]*-[1-9][0-9]*)/) != nil {
      return id
    }
    if let trakt, trakt > 0 {
      if let season, let episodeNumber, season > 0, episodeNumber > 0 {
        return "e-\(trakt)-\(season)-\(episodeNumber)"
      }
      return category == .show ? "s-\(trakt)" : "m-\(trakt)"
    }
    if let imdb, imdb.wholeMatch(of: /tt[0-9]{7,10}/) != nil {
      return "\(category.rawValue)-\(imdb)"
    }
    return nil
  }

  var watchDate: String? {
    guard let watchedAt else { return nil }
    return Date(timeIntervalSince1970: watchedAt).formatted(date: .abbreviated, time: .shortened)
  }
}

extension Screening {
  var account: String { snapshot.activity?.account ?? "" }
  var linked: Bool { !account.isEmpty }
  var localChanges: [TraktEvent] { (snapshot.outbox ?? []).filter { $0.account == account } }
  var conflicts: [TraktEvent] { (snapshot.conflicts ?? []).filter { $0.account == account } }
  var changes: [TraktEvent] { (snapshot.activity?.changes ?? []) + localChanges }
  var syncStatus: String? {
    guard let activity = snapshot.activity else { return nil }
    if !linked { return "Trakt disconnected" }
    if !conflicts.isEmpty { return "Choose where to resume" }
    let count = localChanges.count + activity.pending
    let offline = downloads.path == .offline || activityOffline || !activity.available
    if count > 0 { return (offline ? "Offline · " : "") + "\(count) pending" }
    if !activity.unmatched.isEmpty { return "Some titles couldn’t be matched" }
    return offline ? "Trakt offline" : nil
  }

  func activityKey(_ title: Title) -> String? {
    guard let raw = title.activityID else { return nil }
    return snapshot.activity?.aliases[raw] ?? raw
  }

  func watchKey(_ title: Title) -> String? {
    guard let key = activityKey(title) else { return nil }
    if key.hasPrefix("e-") { return "s-" + key.split(separator: "-")[1] }
    return key
  }

  var savedKeys: Set<String> {
    var ids = Set((snapshot.activity?.watchlist ?? []).compactMap(watchKey))
    for edit in changes {
      let key = snapshot.activity?.aliases[edit.key] ?? edit.key
      if edit.op == "save" { ids.insert(key) }
      if edit.op == "unsave" { ids.remove(key) }
    }
    return ids
  }

  func playable(_ card: Title, allowPremiere: Bool = false) -> Title {
    let source = downloads.available + shelves.all
    guard let key = activityKey(card) else { return card }
    guard
      var title = source.first(where: { activityKey($0) == key && $0.ready })
        ?? (allowPremiere ? source.first(where: { watchKey($0) == key && $0.ready }) : nil)
    else { return card }
    title.watchedAt = card.watchedAt
    title.historyId = card.historyId
    title.rating = card.rating
    title.score = card.score ?? title.score
    return title
  }

  var watchlist: [Title] {
    guard linked else { return (saved + shelves.library).catalogueTitles }
    let ids = savedKeys
    var seen = Set<String>()
    let coming = changes.reversed().compactMap { $0.op == "save" ? $0.title : nil }
    return (coming + (snapshot.activity?.watchlist ?? []) + shelves.library).compactMap { card in
      guard let key = watchKey(card), ids.contains(key), seen.insert(key).inserted else {
        return nil
      }
      return playable(card, allowPremiere: true)
    }
  }

  var plays: [Title] {
    let removed = Set(changes.filter { $0.op == "remove" }.compactMap(\.historyId))
    return (snapshot.activity?.history ?? []).filter { !removed.contains($0.historyId ?? "") }
  }

  func personalRating(_ key: String) -> Int? {
    if let event = changes.last(where: { $0.key == key && ["rate", "unrate"].contains($0.op) }) {
      return event.rating
    }
    return snapshot.activity?.ratings.first(where: { $0.id == key })?.rating
  }

  var ratedTitles: [Title] {
    var seen = Set<String>()
    let added = changes.reversed().compactMap {
      $0.op == "rate" && $0.title?.activityID == $0.key ? $0.title : nil
    }
    return (added + (snapshot.activity?.ratings ?? [])).compactMap { card in
      guard let key = activityKey(card), let score = personalRating(key), seen.insert(key).inserted
      else { return nil }
      var item = playable(card)
      item.rating = score
      return item
    }
  }

  var privateSaves: [Title] {
    let keys = savedKeys
    return saved.filter { !keys.contains(watchKey($0) ?? "") }
  }

  func enqueue(
    _ op: String, key: String, title: Title? = nil, rating: Int? = nil,
    history: String? = nil, position: Double? = nil, duration: Double? = nil,
    imported: Bool = false
  ) {
    guard linked else { return }
    let event = TraktEvent(
      account: account, op: op, key: key, rating: rating, historyId: history,
      position: position, duration: duration,
      offline: downloads.path == .offline || activityOffline,
      base: playbackBaseline, title: title, imported: imported)
    var queue = snapshot.outbox ?? []
    if event.isPosition || op == "finish" {
      queue.removeAll { $0.account == account && $0.key == key && $0.isPosition }
    }
    queue.append(event)
    snapshot.outbox = queue
    persist()
    if client != nil { Task { await syncActivity() } }
  }

  func resolve(_ conflict: TraktEvent, usePhone: Bool) {
    snapshot.conflicts?.removeAll { $0.id == conflict.id }
    if usePhone {
      var replacement = conflict
      replacement.at = Date().timeIntervalSince1970
      replacement.offline = false
      replacement.replace = true
      replacement.request = UUID().uuidString
      snapshot.outbox = (snapshot.outbox ?? []) + [replacement]
    } else if let point = snapshot.activity?.progress[conflict.key] {
      use(point, for: conflict.key)
    }
    persist()
    Task { await syncActivity() }
  }

  private func use(_ mark: SharedPoint, for key: String) {
    if let seconds = mark.position, let duration = mark.duration, seconds > 0, seconds < duration {
      snapshot.progress[key] = ProgressMark(
        seconds: seconds, duration: duration,
        date: Date(timeIntervalSince1970: mark.at))
    } else {
      snapshot.progress[key] = nil
    }
  }

  func receive(_ state: TraktActivity) {
    if let old = snapshot.activity, old.account != state.account {
      snapshot.progress.removeAll()
      selection.removeAll()
      showDetail = false
    }
    var fresh = state
    if state.account == account {
      let previous = changes
      fresh.changes = state.changes?.map { event in
        var item = event
        item.title = previous.first { $0.id == event.id }?.title
        return item
      }
    }
    snapshot.activity = fresh
    guard linked else { return }
    // Retire only explicit imports, once the canonical Watchlist confirms them.
    let confirmed = Set(state.watchlist.map(\.id))
    let imported = (snapshot.imports ?? []).filter {
      $0.account == account && confirmed.contains(state.aliases[$0.key] ?? $0.key)
    }
    if !imported.isEmpty {
      let ids = Set(imported.compactMap { $0.title?.id })
      snapshot.saved.removeAll { ids.contains($0.id) }
      snapshot.imports?.removeAll { $0.account == state.account && ids.contains($0.title?.id ?? "") }
    }
    let pending = Set((localChanges + conflicts).map(\.key))
    for (key, mark) in state.progress where playing?.id != key && !pending.contains(key) {
      let local = snapshot.progress[key]
      if mark.at > (local?.date.timeIntervalSince1970 ?? -1) || local == nil {
        use(mark, for: key)
      }
    }
    removeWatchedDownloads()
  }

  /// Uses confirmed plays only, so an offline finish keeps its file until Trakt has the play.
  private func removeWatchedDownloads() {
    let latest = Dictionary(
      plays.compactMap { play in
        activityKey(play).flatMap { key in play.watchedAt.map { (key, $0) } }
      }, uniquingKeysWith: max)
    for title in downloads.titles where playing?.id != title.id {
      if let key = activityKey(title), let watched = latest[key] {
        downloads.removeWatched(title, at: watched)
      }
    }
  }

  func syncActivity() async {
    guard let client, downloads.path != .offline, !repairing else { return }
    if syncingActivity {
      syncAgain = true
      return
    }
    syncingActivity = true
    defer {
      syncingActivity = false
      if syncAgain {
        syncAgain = false
        Task { await syncActivity() }
      }
    }
    do {
      let state = try await client.activity()
      guard self.client?.pairing == client.pairing else { return }
      receive(state)
      activityOffline = false
      var submitted = false
      while let entry = localChanges.first, linked {
        let reply = try await client.submit(entry)
        guard self.client?.pairing == client.pairing else { return }
        if !reply.ok {
          if reply.reason == "conflict" {
            var unresolved = snapshot.conflicts ?? []
            unresolved.removeAll { $0.account == account && $0.key == entry.key }
            unresolved.append(entry)
            snapshot.conflicts = unresolved
          } else if reply.reason != "play" {
            activityOffline = true
            break
          }
        }
        if reply.ok, entry.imported == true {
          snapshot.imports = (snapshot.imports ?? []) + [entry]
        }
        if reply.ok && !entry.isPosition && entry.op != "retry" {
          // Keep the title while its receipt is queued on the Mini.
          let accepted = snapshot.activity?.changes ?? []
          if !accepted.contains(where: { $0.id == entry.id }) {
            snapshot.activity?.changes = accepted + [entry]
          }
        }
        snapshot.outbox?.removeAll { $0.id == entry.id }
        submitted = true
        persist()
      }
      if submitted {
        let result = try await client.activity()
        guard self.client?.pairing == client.pairing else { return }
        receive(result)
      }
      persist()
    } catch {
      if self.client?.pairing == client.pairing { activityOffline = true }
    }
  }
}
