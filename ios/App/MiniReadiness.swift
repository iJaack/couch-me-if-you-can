#if os(iOS)
import BackgroundTasks
#endif
import CryptoKit
import Observation
import UserNotifications

private final class MiniReadinessPresentation: NSObject, UNUserNotificationCenterDelegate, Sendable {
  func userNotificationCenter(
    _ center: UNUserNotificationCenter,
    willPresent notification: UNNotification
  ) async -> UNNotificationPresentationOptions {
    [.banner, .list]
  }
}

@MainActor @Observable
final class MiniReadiness {
  enum Trigger: Codable, Equatable, Sendable {
    case playable, picture, audio(String), subtitles(String)

    var label: String {
      switch self {
      case .playable: "playable"
      case .picture: "verified 4K"
      case .audio(let code): "\(TrackLanguage.name(code)) audio"
      case .subtitles(let code): "\(TrackLanguage.name(code)) subtitles"
      }
    }

    func ready(_ status: MiniTitleStatus) -> Bool {
      guard status.ready == true else { return false }
      switch self {
      case .playable: return true
      case .picture:
        return status.nativeUhd == true
          || (status.quality?.height == 2160 && status.quality?.upscaled != true)
      case .audio(let code): return status.audio?.contains(code) == true
      case .subtitles(let code): return status.subtitles?.contains(code) == true
      }
    }
  }

  struct Entry: Codable, Equatable, Identifiable, Sendable {
    let id: String
    let scope: String
    let title: String
    let trigger: Trigger
    let expiry: Date
  }

  static let shared = MiniReadiness()
  static let taskID = "me.jaack.tvhub.readiness"
  private let storageKey = "mini.readiness"
  private var pending: [Entry] = []
  private var checking = false
  private let presentation = MiniReadinessPresentation()

  private init() {
    UNUserNotificationCenter.current().delegate = presentation
    if let data = UserDefaults.standard.data(forKey: storageKey),
      let saved = try? JSONDecoder().decode([Entry].self, from: data)
    {
      pending = saved.filter { $0.expiry > .now }
    }
  }

  private func scope(_ client: Companion) -> String {
    let source = client.pairing.origin.absoluteString + "|" + client.pairing.token + "|" + client.viewer
    return SHA256.hash(data: Data(source.utf8)).compactMap { String(format: "%02x", $0) }.joined()
  }

  func entries(for title: String, client: Companion) -> [Entry] {
    let key = scope(client)
    return pending.filter { $0.scope == key && $0.title == title }
  }

  func add(_ title: String, trigger: Trigger, client: Companion) async -> String {
    let center = UNUserNotificationCenter.current()
    do {
      guard try await center.requestAuthorization(options: [.alert]) else {
        return "Notifications are off. Allow them for TV Hub in Settings to use readiness alerts."
      }
    } catch {
      return "Could not check notification permission."
    }
    guard !entries(for: title, client: client).contains(where: { $0.trigger == trigger }) else {
      return "This alert is already on."
    }
    pending.removeAll { $0.expiry <= .now }
    guard pending.count < 24 else { return "Cancel an existing alert before adding another." }
    pending.append(Entry(id: UUID().uuidString, scope: scope(client), title: title, trigger: trigger,
                         expiry: .now.addingTimeInterval(7 * 86400)))
    save()
    #if os(iOS)
    schedule()
    #endif
    return "Alert on for \(trigger.label). It expires in seven days."
  }

  func cancel(_ entry: Entry) {
    pending.removeAll { $0.id == entry.id }
    let center = UNUserNotificationCenter.current()
    center.removePendingNotificationRequests(withIdentifiers: [entry.id])
    center.removeDeliveredNotifications(withIdentifiers: [entry.id])
    save()
    #if os(iOS)
    if pending.isEmpty { BGTaskScheduler.shared.cancel(taskRequestWithIdentifier: Self.taskID) }
    #endif
  }

  func clear() {
    for entry in pending { cancel(entry) }
    UNUserNotificationCenter.current().removeAllDeliveredNotifications()
  }

  private func save() {
    if let data = try? JSONEncoder().encode(pending) {
      UserDefaults.standard.set(data, forKey: storageKey)
    }
  }

  #if os(iOS)
  func schedule() {
    guard !pending.isEmpty else { return }
    let request = BGAppRefreshTaskRequest(identifier: Self.taskID)
    request.earliestBeginDate = .now.addingTimeInterval(15 * 60)
    // iOS owns the schedule. Foreground checks remain active if a refresh is denied.
    try? BGTaskScheduler.shared.submit(request)
  }

  #endif

  func check(client: Companion?) async {
    guard let client, !checking else { return }
    let key = scope(client)
    if pending.contains(where: { $0.expiry <= .now }) {
      pending.removeAll { $0.expiry <= .now }
      save()
    }
    let entries = pending.filter { $0.scope == key }
    guard !entries.isEmpty else { return }
    checking = true
    defer { checking = false }
    let center = UNUserNotificationCenter.current()
    let settings = await center.notificationSettings()
    #if os(iOS)
    let accepted: [UNAuthorizationStatus] = [.authorized, .provisional, .ephemeral]
    #else
    let accepted: [UNAuthorizationStatus] = [.authorized, .provisional]
    #endif
    guard accepted.contains(settings.authorizationStatus) else { return }
    for (title, items) in Dictionary(grouping: entries, by: \.title) {
      guard !Task.isCancelled else { return }
      guard let result = try? await client.miniActions(title), let status = result.title else { continue }
      for entry in items where entry.trigger.ready(status) && pending.contains(entry) {
        let content = UNMutableNotificationContent()
        content.title = "TV Hub"
        content.body = "Something you requested is ready. Open TV Hub for details."
        do {
          try await center.add(UNNotificationRequest(identifier: entry.id, content: content, trigger: nil))
          guard pending.contains(entry) else {
            center.removeDeliveredNotifications(withIdentifiers: [entry.id])
            center.removePendingNotificationRequests(withIdentifiers: [entry.id])
            continue
          }
          pending.removeAll { $0.id == entry.id }
          save()
        } catch { continue }
      }
    }
  }

  #if os(iOS)
  func backgroundRefresh() async {
    defer { schedule() }
    guard let pairing = try? Pairing.current() else { return }
    let viewer = UserDefaults.standard.string(forKey: Screening.viewerKey) == "alexa" ? "alexa" : "jaack"
    await check(client: Companion(pairing: pairing, viewer: viewer))
  }
  #endif
}
