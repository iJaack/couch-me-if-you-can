import AVFoundation
import Observation

extension Title {
  var showKey: String {
    if id.hasPrefix("e-") {
      return id.split(separator: "-").dropFirst().first.map(String.init) ?? id
    }
    return id
  }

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
      let code = futureLanguages?[String(parts[1])], ["ita", "eng", "original"].contains(code)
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

  /// Advance unattended only to the Mini's successor or the adjacent episode, never over a gap.
  func autoNextEpisode(after title: Title) -> Title? {
    guard let next = nextEpisode(after: title) else { return nil }
    if shelves.following?[title.id] != nil { return next }
    guard next.season == title.season, let number = title.episodeNumber,
      next.episodeNumber == number + 1
    else { return nil }
    return next
  }
}

enum TrackLanguage {
  static func code(_ value: String?) -> String? {
    guard let tag = value?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
      .split(whereSeparator: { $0 == "-" || $0 == "_" }).first.map(String.init),
      tag.range(of: "^[a-z]{2,3}$", options: .regularExpression) != nil,
      !["und", "mul", "zxx", "mis"].contains(tag)
    else { return nil }
    return aliases[tag] ?? tag
  }

  private static let aliases = [
    "en": "eng", "it": "ita", "es": "spa", "ja": "jpn", "ko": "kor",
    "fr": "fre", "de": "ger", "pt": "por", "zh": "chi", "ru": "rus",
    "hi": "hin", "tr": "tur", "sv": "swe", "da": "dan", "no": "nor",
    "nb": "nor", "nn": "nor", "nl": "dut", "pl": "pol", "ar": "ara",
    "th": "tha", "id": "ind", "cs": "cze", "hu": "hun", "el": "gre",
    "he": "heb", "vi": "vie", "uk": "ukr", "ro": "rum", "fi": "fin",
    "fra": "fre", "deu": "ger", "zho": "chi", "nld": "dut", "ces": "cze",
    "ell": "gre", "ron": "rum", "nob": "nor", "nno": "nor", "fas": "per",
    "msa": "may", "slk": "slo", "sqi": "alb", "hye": "arm", "eus": "baq",
    "kat": "geo", "isl": "ice", "mkd": "mac", "cym": "wel", "mya": "bur",
  ]

  static func name(_ code: String) -> String {
    Locale.current.localizedString(forLanguageCode: code) ?? code.uppercased()
  }

  static func subtitlePreference(future: String?, synced: String?, local: String?) -> String? {
    let saved = synced ?? local
    return future == "original" ? saved : future ?? saved
  }

  static func automaticSubtitles(audio: String?, available: [String]) -> String? {
    guard let audio = code(audio), audio != "eng", audio != "ita" else { return nil }
    return ["eng", "ita"].first(where: available.contains)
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
    var languageCode: String? {
      TrackLanguage.code(sidecar ?? option?.extendedLanguageTag ?? option?.locale?.identifier)
    }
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
  private var pendingPreference: Task<Void, Never>?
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
    let synced = model.shelves.trackPreferences?[title.showKey]
    let preference = model.snapshot.tracks?[title.trackKey]
    let savedAudio = language ?? synced?.audio
    let preferredAudio = savedAudio == "original" ? TrackLanguage.code(title.originalLanguage) : savedAudio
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
      if kind == .audio {
        if savedAudio == "original", preferredAudio == nil {
          if let fileDefault = group.defaultOption { item.select(fileDefault, in: group) }
        } else if let choice = choices.first(where: { choice in
          if let preferredAudio { return choice.languageCode == TrackLanguage.code(preferredAudio) }
          return choice.id == preference?.audio
        }) {
          item.select(choice.option, in: group)
        } else if savedAudio == "original", let fileDefault = group.defaultOption {
          item.select(fileDefault, in: group)
        }
      }
      update(kind)
    }
    for code in title.captions ?? [] {
      _ = await addSidecar(code, title: title, model: model)
    }
    guard !changedSubtitles, self.item === item, !Task.isCancelled,
      let choices = options[.subtitles] else { return }
    let saved = TrackLanguage.subtitlePreference(
      future: language, synced: synced?.subtitles, local: preference?.subtitles)
    let selected: Choice?
    if let saved {
      selected = choices.first { $0.id == saved || $0.id == "vtt-" + saved }
        ?? choices.first { $0.languageCode != nil && $0.languageCode == TrackLanguage.code(saved) }
    } else {
      let audioChoices = options[.audio] ?? []
      let active = audioChoices.first { $0.id == current[.audio] }
      let audio = active?.languageCode ?? (audioChoices.count == 1 ? title.originalLanguage : nil)
      let automatic = TrackLanguage.automaticSubtitles(
        audio: audio, available: choices.compactMap(\.languageCode))
      selected = choices.first { automatic != nil && $0.languageCode == automatic }
    }
    if let choice = selected ?? choices.first(where: { $0.id == "off" }) {
      select(choice, kind: .subtitles, title: title, model: model, remember: false)
    }
  }

  private func addSidecar(
    _ code: String, title: Title, model: Screening, prefer: Bool = false
  ) async -> Choice? {
    guard let item, groups[.subtitles]?.allowsEmptySelection != false, let client = model.client,
      let file = try? await Caption.load(title, code: code, movie: model.playbackFile, client: client)
    else { return nil }
    let parsed = await Task.detached(priority: .utility) { Caption.parse(file) }.value
    guard !parsed.isEmpty, self.item === item, !Task.isCancelled else { return nil }
    let name = ["ita": "Italiano", "eng": "English", "spa": "Español"][code] ?? TrackLanguage.name(code)
    let choice = Choice(name: name, option: nil, sidecar: code)
    if options[.subtitles] == nil {
      options[.subtitles] = [Choice(name: "Off", option: nil)]
      current[.subtitles] = "off"
    }
    cues[choice.id] = parsed
    if options[.subtitles]?.contains(where: { $0.id == choice.id }) == false {
      if prefer {
        options[.subtitles]?.insert(choice, at: 1)
      } else {
        options[.subtitles]?.append(choice)
      }
    }
    return choice
  }

  func selectMiniCaption(_ code: String, title: Title, model: Screening) async -> Bool {
    guard let choice = await addSidecar(code, title: title, model: model, prefer: true) else { return false }
    select(choice, kind: .subtitles, title: title, model: model)
    return current[.subtitles] == choice.id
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
    let code = choice.id == "off" ? "off" : choice.languageCode
    let audio = kind == .audio && code?.count == 3 ? code : nil
    let subtitles = kind == .subtitles && code?.count == 3 ? code : nil
    if let client = model.client, audio != nil || subtitles != nil {
      var synced = model.snapshot.shelves.trackPreferences ?? [:]
      var tracks = synced[title.showKey] ?? SyncedTrackPreference()
      if let audio { tracks.audio = audio }
      if let subtitles { tracks.subtitles = subtitles }
      synced[title.showKey] = tracks
      model.snapshot.shelves.trackPreferences = synced
      let previous = pendingPreference
      pendingPreference = Task {
        await previous?.value
        try? await client.setTrackPreference(audio: audio, subtitles: subtitles, for: title)
      }
    }
    model.persist()
  }
}
