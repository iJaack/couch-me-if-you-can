// TVHubServer runs every Couch Me If You Can background service on the Mini.
// launchd starts it from the app bundle. It reads the household service list from
// ~/Library/Application Support/Couch Me If You Can/server.json, keeps long-running
// services alive, runs scheduled jobs and reports their state for the app.
import Darwin
import Foundation

struct ServiceConfig: Decodable {
  var name: String
  var run: [String]
  var python: String?
  var cwd: String?
  var env: [String: String]?
  var umask: Int?
  var keepAlive: Bool?
  var runAtLoad: Bool?
  var every: Int?
  var times: [String]?
  var watch: String?
  var enabled: Bool?
}

struct ServerConfig: Decodable {
  var python: String
  var environment: [String: String]?
  var services: [ServiceConfig]
}

let fileManager = FileManager.default
let home = fileManager.homeDirectoryForCurrentUser
// TVHUB_SERVER_HOME points tests at a scratch folder instead of the household data.
let override = ProcessInfo.processInfo.environment["TVHUB_SERVER_HOME"].map { URL(filePath: $0) }
let support = override ?? home.appending(path: "Library/Application Support/Couch Me If You Can")
let logs = override?.appending(path: "Logs") ?? home.appending(path: "Library/Logs/Couch Me If You Can")
// launchd can pass a bundle-relative argv[0] with / as the working directory.
var pathSize: UInt32 = 0
_NSGetExecutablePath(nil, &pathSize)
var pathBuffer = [CChar](repeating: 0, count: Int(pathSize))
guard _NSGetExecutablePath(&pathBuffer, &pathSize) == 0 else {
  fatalError("Cannot locate the server executable")
}
let executables = URL(filePath: String(cString: pathBuffer)).resolvingSymlinksInPath().deletingLastPathComponent()
let resources = executables.deletingLastPathComponent().appending(path: "Resources")
let queue = DispatchQueue(label: "me.jaack.tvhub.server")
let maxLog = 20 * 1024 * 1024

func note(_ text: String) {
  let line = ISO8601DateFormatter().string(from: Date()) + " " + text + "\n"
  FileHandle.standardError.write(Data(line.utf8))
}

func resolve(_ path: String) -> String {
  if path.hasPrefix("Server/") { return resources.appending(path: path).path }
  if path.hasPrefix("~/") { return home.appending(path: String(path.dropFirst(2))).path }
  return path
}

final class Service {
  let config: ServiceConfig
  var pid: pid_t = 0
  var source: DispatchSourceProcess?
  var since: Date?
  var restarts = 0
  var lastExit: Int32?
  var lastRun: Date?
  var next: Date?
  var watched: Date?
  var stopping = false

  init(_ config: ServiceConfig) { self.config = config }

  var scheduled: Bool { config.every != nil || config.times != nil || config.watch != nil }
  var running: Bool { pid > 0 }
}

var services: [Service] = []
var python = ""
var baseEnvironment: [String: String] = [:]
var shuttingDown = false

func openLog(_ name: String) -> Int32 {
  try? fileManager.createDirectory(at: logs, withIntermediateDirectories: true)
  let log = logs.appending(path: name + ".log")
  if let size = (try? fileManager.attributesOfItem(atPath: log.path))?[.size] as? Int, size > maxLog {
    let previous = logs.appending(path: name + ".log.1")
    try? fileManager.removeItem(at: previous)
    try? fileManager.moveItem(at: log, to: previous)
  }
  return open(log.path, O_WRONLY | O_CREAT | O_APPEND, 0o600)
}

func spawn(_ service: Service) {
  let config = service.config
  let interpreter = config.python.map(resolve) ?? python
  let arguments = [interpreter, "-B"] + config.run.map(resolve)
  var environment = ProcessInfo.processInfo.environment
  environment.merge(baseEnvironment) { $1 }
  environment.merge(config.env ?? [:]) { $1 }
  environment["TVHUB_HELPERS"] = executables.path
  environment["PYTHONDONTWRITEBYTECODE"] = "1"
  environment["PYTHONUNBUFFERED"] = "1"
  let log = openLog(config.name)
  guard log >= 0 else { note("\(config.name): cannot open log"); return }
  defer { close(log) }

  var actions: posix_spawn_file_actions_t?
  posix_spawn_file_actions_init(&actions)
  defer { posix_spawn_file_actions_destroy(&actions) }
  posix_spawn_file_actions_addopen(&actions, 0, "/dev/null", O_RDONLY, 0)
  posix_spawn_file_actions_adddup2(&actions, log, 1)
  posix_spawn_file_actions_adddup2(&actions, log, 2)
  if let cwd = config.cwd { posix_spawn_file_actions_addchdir(&actions, resolve(cwd)) }
  var attributes: posix_spawnattr_t?
  posix_spawnattr_init(&attributes)
  defer { posix_spawnattr_destroy(&attributes) }
  // A separate process group lets shutdown reach helpers such as Caddy and FFmpeg.
  // The supervisor ignores SIGTERM and SIGINT itself, so children get default handlers back.
  posix_spawnattr_setflags(
    &attributes,
    Int16(POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_CLOEXEC_DEFAULT | POSIX_SPAWN_SETSIGDEF | POSIX_SPAWN_SETSIGMASK))
  posix_spawnattr_setpgroup(&attributes, 0)
  var defaults = sigset_t()
  sigfillset(&defaults)
  posix_spawnattr_setsigdefault(&attributes, &defaults)
  var mask = sigset_t()
  sigemptyset(&mask)
  posix_spawnattr_setsigmask(&attributes, &mask)

  let argv = arguments.map { strdup($0) } + [nil]
  let envp = environment.map { strdup("\($0.key)=\($0.value)") } + [nil]
  defer { (argv + envp).forEach { free($0) } }
  let previousMask = umask(mode_t(config.umask ?? 0o022))
  var pid: pid_t = 0
  let result = posix_spawn(&pid, interpreter, &actions, &attributes, argv, envp)
  umask(previousMask)
  guard result == 0 else {
    note("\(config.name): spawn failed \(result)")
    service.lastExit = -1
    retry(service)
    return
  }
  service.pid = pid
  service.since = Date()
  service.lastRun = Date()
  service.stopping = false
  note("\(config.name): started \(pid)")
  let source = DispatchSource.makeProcessSource(identifier: pid, eventMask: .exit, queue: queue)
  source.setEventHandler { exited(service) }
  service.source = source
  source.resume()
  writeStatus()
}

func exited(_ service: Service) {
  var status: Int32 = 0
  waitpid(service.pid, &status, 0)
  let code = (status & 0x7f) == 0 ? (status >> 8) & 0xff : -(status & 0x7f)
  note("\(service.config.name): exited \(code)")
  service.source?.cancel()
  service.source = nil
  service.pid = 0
  service.lastExit = code
  let uptime = service.since.map { Date().timeIntervalSince($0) } ?? 0
  service.since = nil
  if uptime > 300 { service.restarts = 0 }
  if service.config.keepAlive == true && !shuttingDown && !service.stopping {
    service.restarts += 1
    retry(service)
  }
  writeStatus()
}

func retry(_ service: Service) {
  guard service.config.keepAlive == true, !shuttingDown else { return }
  let delay = min(60.0, 5.0 * pow(2.0, Double(max(0, service.restarts - 1))))
  service.next = Date().addingTimeInterval(delay)
  queue.asyncAfter(deadline: .now() + delay) {
    guard !shuttingDown, !service.running else { return }
    service.next = nil
    spawn(service)
  }
}

func minutes(_ time: String) -> Int? {
  let parts = time.split(separator: ":").compactMap { Int($0) }
  guard parts.count == 2, (0..<24).contains(parts[0]), (0..<60).contains(parts[1]) else { return nil }
  return parts[0] * 60 + parts[1]
}

let startedAt = Date()
var lastTick = startedAt
var scheduler: DispatchSourceTimer?

// Runs every 15 seconds. Starts due jobs once and never overlaps a job with itself.
func tick(starting: Bool = false) {
  let now = Date()
  let calendar = Calendar.current
  for service in services where service.scheduled && !service.running {
    // Older server.json files started interval jobs immediately.
    var due = starting && (service.config.runAtLoad ?? (service.config.every != nil))
    if let every = service.config.every {
      due = due || now.timeIntervalSince(service.lastRun ?? startedAt) >= Double(every)
    }
    for time in service.config.times ?? [] {
      guard let mark = minutes(time) else { continue }
      let start = calendar.startOfDay(for: now).addingTimeInterval(Double(mark * 60))
      if lastTick < start && start <= now { due = true }
    }
    if let path = service.config.watch {
      let changed = (try? fileManager.attributesOfItem(atPath: resolve(path)))?[.modificationDate] as? Date
      if let changed, changed != service.watched {
        if service.watched != nil { due = true }
        service.watched = changed
      }
    }
    if due { spawn(service) }
    if let every = service.config.every {
      service.next = (service.lastRun ?? startedAt).addingTimeInterval(Double(every))
    }
  }
  lastTick = now
  writeStatus()
}

func writeStatus() {
  let formatter = ISO8601DateFormatter()
  let rows: [[String: Any]] = services.map { service in
    var row: [String: Any] = [
      "name": service.config.name,
      "state": service.running ? "running" : service.scheduled ? "scheduled" : service.next == nil ? "stopped" : "restarting",
      "restarts": service.restarts,
    ]
    if service.running { row["pid"] = Int(service.pid) }
    if let since = service.since { row["since"] = formatter.string(from: since) }
    if let last = service.lastRun { row["lastRun"] = formatter.string(from: last) }
    if let next = service.next { row["next"] = formatter.string(from: next) }
    if let code = service.lastExit { row["lastExit"] = Int(code) }
    return row
  }
  let status: [String: Any] = [
    "updated": formatter.string(from: Date()), "pid": Int(getpid()), "services": rows,
  ]
  guard let data = try? JSONSerialization.data(withJSONObject: status, options: [.prettyPrinted, .sortedKeys])
  else { return }
  try? data.write(to: support.appending(path: "server-status.json"), options: .atomic)
}

func shutdown() {
  guard !shuttingDown else { return }
  shuttingDown = true
  note("stopping services")
  for service in services where service.running {
    service.stopping = true
    kill(-service.pid, SIGTERM)
  }
  queue.asyncAfter(deadline: .now() + 10) {
    for service in services where service.running { kill(-service.pid, SIGKILL) }
    writeStatus()
    exit(0)
  }
  if !services.contains(where: \.running) { writeStatus(); exit(0) }
  queue.asyncAfter(deadline: .now() + 0.5, execute: waitForStop)
}

func waitForStop() {
  if services.contains(where: \.running) {
    queue.asyncAfter(deadline: .now() + 0.5, execute: waitForStop)
  } else {
    writeStatus()
    exit(0)
  }
}

// launchd gives the agent no terminal, so the supervisor's own notes go to server.log.
if isatty(2) == 0 {
  let log = openLog("server")
  if log >= 0 { dup2(log, 2); close(log) }
}

let configURL = support.appending(path: "server.json")
guard let data = try? Data(contentsOf: configURL),
  let config = try? JSONDecoder().decode(ServerConfig.self, from: data)
else {
  note("No valid server.json in \(support.path). Nothing to run.")
  // Stay alive quietly so launchd does not restart this agent in a loop.
  dispatchMain()
}
python = resolve(config.python)
guard fileManager.isExecutableFile(atPath: python) else {
  note("Python is missing at \(python)")
  sleep(60)
  exit(1)
}
baseEnvironment = config.environment ?? [:]
services = config.services.filter { $0.enabled != false }.map(Service.init)
for name in Dictionary(grouping: services, by: \.config.name).filter({ $0.value.count > 1 }).keys {
  note("Duplicate service name \(name). Fix server.json.")
  exit(1)
}

signal(SIGTERM, SIG_IGN)
signal(SIGINT, SIG_IGN)
let terminate = DispatchSource.makeSignalSource(signal: SIGTERM, queue: queue)
terminate.setEventHandler(handler: shutdown)
terminate.resume()
let interrupt = DispatchSource.makeSignalSource(signal: SIGINT, queue: queue)
interrupt.setEventHandler(handler: shutdown)
interrupt.resume()

queue.async {
  note("starting \(services.count) services from \(resources.path)")
  for service in services where !service.scheduled { spawn(service) }
  tick(starting: true)
  let timer = DispatchSource.makeTimerSource(queue: queue)
  timer.schedule(deadline: .now() + 15, repeating: 15)
  timer.setEventHandler { tick() }
  timer.resume()
  scheduler = timer
}
dispatchMain()
