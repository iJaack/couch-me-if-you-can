import AVFoundation
import Observation

extension Title {
  var trackKey: String {
    guard category == .show else { return id }
    if let imdb { return "show-\(imdb)" }
    let parts = id.split(separator: "-")
    if parts.count == 4, parts[0] == "e", let series = Int(parts[1]) {
      return "series-\(series)"
    }
    return id
  }

  func nextEpisode(in candidates: [Title], playable: (Title) -> Bool) -> Title? {
    guard let season, let episodeNumber, season > 0 else { return nil }
    return candidates.filter {
      guard let s = $0.season, let e = $0.episodeNumber, $0.aired != false,
        $0.trackKey == trackKey, e > 0
      else { return false }
      return (s, e) > (season, episodeNumber) && playable($0)
    }.min { ($0.season ?? 0, $0.episodeNumber ?? 0) < ($1.season ?? 0, $1.episodeNumber ?? 0) }
  }
}

extension Shelves {
  func playbackLanguage(for title: Title) -> String? {
    let parts = title.id.split(separator: "-")
    guard parts.count == 4, parts[0] == "e",
      let season = Int(parts[2]), let episode = Int(parts[3]),
      let after = futureLanguageAfter?[String(parts[1])], after.count == 2,
      (season, episode) > (after[0], after[1]),
      let code = futureLanguages?[String(parts[1])], code == "ita" || code == "eng"
    else { return nil }
    return code
  }
}

extension Screening {
  func nextEpisode(after title: Title) -> Title? {
    func available(_ other: Title) -> Bool {
      if downloads.files[other.id] != nil { return downloads.ready(other) }
      return other.ready && !downloads.missing.contains(other.id) && downloads.path != .offline
        && route != .disconnected
    }
    if let following = shelves.following?[title.id] {
      return title.nextEpisode(in: [following], playable: available)
    }
    return title.nextEpisode(in: shelves.all + downloads.available, playable: available)
  }
}

struct TrackPreferences: Codable {
  var audio: String?
  var subtitles: String?
}

enum TrackKind { case audio, subtitles }

@MainActor @Observable
final class MediaTracks {
  struct Choice: Identifiable {
    let name: String
    let option: AVMediaSelectionOption?
    var sidecar: String? = nil
    var id: String {
      if let sidecar { return "vtt-" + sidecar }
      guard let option else { return "off" }
      let language = option.extendedLanguageTag ?? option.locale?.identifier ?? ""
      return "\(language)|\(name)"
    }
  }

  private(set) var options: [TrackKind: [Choice]] = [:]
  private(set) var current: [TrackKind: String] = [:]
  private var groups: [TrackKind: AVMediaSelectionGroup] = [:]
  private weak var item: AVPlayerItem?
  var warning: String?
  private var changedSubtitles = false
  private var cues = [String: [Caption]]()

  func caption(at seconds: Double) -> String? {
    guard let selected = current[.subtitles], let list = cues[selected] else { return nil }
    var lower = 0
    var upper = list.count
    while lower < upper {
      let middle = (lower + upper) / 2
      if list[middle].start <= seconds { lower = middle + 1 } else { upper = middle }
    }
    guard lower > 0, seconds < list[lower - 1].end else { return nil }
    return list[lower - 1].text
  }

  func reset() {
    changedSubtitles = false
    cues = [:]
    groups = [:]
    options = [:]
    current = [:]
    warning = nil
    item = nil
  }

  func load(_ item: AVPlayerItem, title: Title, model: Screening) async {
    self.item = item
    let language = model.shelves.playbackLanguage(for: title)
    let preference = model.snapshot.tracks?[title.trackKey]
    let movie = model.playbackFile
    for kind in [TrackKind.audio, .subtitles] {
      let trait: AVMediaCharacteristic = kind == .audio ? .audible : .legible
      guard let group = try? await item.asset.loadMediaSelectionGroup(for: trait),
        !Task.isCancelled, self.item === item
      else { continue }
      let playable = group.options.filter { $0.isPlayable }
      guard !playable.isEmpty else { continue }
      groups[kind] = group
      var choices: [Choice] = []
      if kind == .subtitles && group.allowsEmptySelection {
        choices.append(Choice(name: "Off", option: nil))
      }
      for option in playable {
        var name = option.displayName
        if option.hasMediaCharacteristic(.describesVideoForAccessibility),
          !name.localizedCaseInsensitiveContains("description"), !name.hasSuffix(" AD")
        {
          name += " AD"
        }
        if option.hasMediaCharacteristic(.containsOnlyForcedSubtitles),
          !name.localizedCaseInsensitiveContains("forced")
        {
          name += " (Forced)"
        }
        if choices.contains(where: { $0.name == name }) { name += " \(choices.count + 1)" }
        choices.append(Choice(name: name, option: option))
      }
      options[kind] = choices
      let saved = kind == .audio ? preference?.audio : preference?.subtitles
      if let language {
        let tags = language == "ita" ? ["it", "ita"] : ["en", "eng"]
        let matching = choices.first { choice in
          guard let option = choice.option else { return false }
          let tag = option.extendedLanguageTag ?? option.locale?.identifier ?? ""
          return tags.contains(String(tag.lowercased().prefix { $0 != "-" && $0 != "_" }))
        }
        if let matching {
          item.select(matching.option, in: group)
        } else if kind == .subtitles && group.allowsEmptySelection {
          item.select(nil, in: group)
        }
      } else if let choice = choices.first(where: { $0.id == saved }) {
        item.select(choice.option, in: group)
      }
      update(kind)
    }
    guard groups[.subtitles]?.allowsEmptySelection != false, let client = model.client else {
      return
    }
    for code in ["ita", "eng"] where title.captions?.contains(code) == true {
      guard let file = try? await Caption.load(title, code: code, movie: movie, client: client)
      else { continue }
      let parsed = await Task.detached(priority: .utility) { Caption.parse(file) }.value
      guard !parsed.isEmpty, self.item === item, !Task.isCancelled else { continue }
      let choice = Choice(name: code == "ita" ? "Italiano" : "English", option: nil, sidecar: code)
      if options[.subtitles] == nil {
        options[.subtitles] = [Choice(name: "Off", option: nil)]
        current[.subtitles] = "off"
      }
      if options[.subtitles]?.contains(where: { $0.name == choice.name }) == true { continue }
      cues[choice.id] = parsed
      options[.subtitles]?.append(choice)
      let wanted = language.map { "vtt-" + $0 } ?? preference?.subtitles
      if !changedSubtitles && wanted == choice.id {
        select(choice, kind: .subtitles, title: title, model: model, remember: false)
      }
    }
  }

  private func update(_ kind: TrackKind) {
    guard let group = groups[kind], let item else { return }
    let selection = item.currentMediaSelection.selectedMediaOption(in: group)
    current[kind] = options[kind]?.first { $0.option == selection }?.id
  }

  func name(_ kind: TrackKind) -> String {
    options[kind]?.first { $0.id == current[kind] }?.name ?? "Automatic"
  }

  func select(_ choice: Choice, kind: TrackKind, title: Title, model: Screening, remember: Bool = true) {
    guard let item, options[kind]?.contains(where: { $0.id == choice.id }) == true else { return }
    if let group = groups[kind] {
      let previous = item.currentMediaSelection.selectedMediaOption(in: group)
      item.select(choice.option, in: group)
      update(kind)
      guard current[kind] == (choice.sidecar != nil ? "off" : choice.id) else {
        item.select(previous, in: group)
        update(kind)
        warning = "This track isn’t available on the current copy."
        return
      }
    }
    if choice.sidecar != nil || groups[kind] == nil { current[kind] = choice.id }
    warning = nil
    guard remember else { return }
    if kind == .subtitles { changedSubtitles = true }
    var preferences = model.snapshot.tracks ?? [:]
    var saved = preferences[title.trackKey] ?? TrackPreferences()
    if kind == .audio { saved.audio = choice.id } else { saved.subtitles = choice.id }
    preferences[title.trackKey] = saved
    model.snapshot.tracks = preferences
    model.persist()
  }
}
