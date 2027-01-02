import Foundation

/// T3's program for protected projects on a Mac (#3229): `setup`, `check`, `repair`, `stop`, `start`
/// and `undo`. As an administrator it does them; as the person it asks the jobs setup made, each
/// behind a socket only that person can open. One JSON object is the answer, or sentences in a Terminal.

enum Usage: Error {
  case wrong(String)
  case missing(String)
  case nothing
}

private var steps = 0
/// Where a run can be cut off. The lab's own build does that on purpose, to see what is left.
func step(_ name: String) {
  #if LAB
    steps += 1
    if ProcessInfo.processInfo.environment["LAB_TIMES"] != nil {
      FileHandle.standardError.write(Data("at \(Int(Date().timeIntervalSince(began) * 1000)) ms: \(name)\n".utf8))
    }
    if ProcessInfo.processInfo.environment["LAB_CUT"] == "\(steps)" {
      FileHandle.standardError.write(Data("cut before step \(steps): \(name)\n".utf8))
      kill(getpid(), SIGKILL)
    }
  #endif
}

private let began = Date()
private let args = Array(CommandLine.arguments.dropFirst())
private let verb = args.first ?? ""

private func answer(_ report: Report, usage: String? = nil, declined: Bool = false) -> Never {
  let first = report.faults.first
  let sentences =
    first.map { fault in
      var said = ["Not protected on this machine.", fault.reason.parts.text, "No agents start on this project here."]
      if report.staysClosed { said.append("The folder stays closed to Free time.") }
      return said.joined(separator: " ")
    } ?? usage
  if isatty(1) == 1 {
    print(sentences ?? (verb == "undo" ? "Nothing is protected on this Mac any more." : "Done."))
    for fault in report.faults.dropFirst() { print("Also: \(fault.reason.parts.text)") }
    if let kept = report.kept { print("The projects of Free time are now in \(kept).") }
  } else {
    var out: [String: Any] = [
      "version": 1, "action": verb == "button" ? args.last! : verb, "ok": report.faults.isEmpty && usage == nil,
      "setUp": report.setUp, "staysClosed": report.staysClosed, "running": report.running,
      "at": ISO8601DateFormatter().string(from: began), "ms": Int(-began.timeIntervalSinceNow * 1000),
      "files": report.files,
      "folders": report.folders.map { ["path": $0.path, "number": ["volume": $0.number.volume, "file": $0.number.file]] },
    ]
    if report.faults.isEmpty, !report.drives.isEmpty { out["closed"] = true }
    if first != nil { out["closed"] = false }
    if declined { out["declined"] = true }
    out["window"] = report.window
    out["drives"] = report.drives
    if let first { out["reason"] = ["key": first.reason.parts.key, "blanks": first.reason.parts.blanks] }
    if let sentences { out["text"] = sentences }
    if !report.faults.isEmpty { out["all"] = report.faults.map { "\($0.reason.parts.key): \($0.detail)" } }
    if let kept = report.kept { out["kept"] = kept }
    let data = try! JSONSerialization.data(withJSONObject: out, options: [.sortedKeys, .withoutEscapingSlashes])
    FileHandle.standardOutput.write(data + Data("\n".utf8))
  }
  exit(report.faults.isEmpty && usage == nil ? 0 : 1)
}

/// The person's side: presses the button and hands on what comes back.
private func press(_ verb: String) -> Never {
  let fd = socket(AF_UNIX, SOCK_STREAM, 0)
  var address = sockaddr_un()
  address.sun_family = sa_family_t(AF_UNIX)
  let path = "\(Place.buttons)/\(verb)"
  withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: path.utf8) }
  let size = socklen_t(MemoryLayout<sockaddr_un>.size)
  let connected = withUnsafePointer(to: &address) {
    $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, size) }
  }
  if connected != 0 {
    if errno == EACCES || errno == EPERM { answer(Report(faults: [(.otherAccount, "")])) }
    if exists(Place.base) || exists(Place.record) { answer(Report(faults: [(.setupNotFinished, "no button")])) }
    answer(Report(setUp: false), usage: "Nothing is protected on this Mac.")
  }
  let data = FileHandle(fileDescriptor: fd).readDataToEndOfFile()
  guard let said = try? JSONSerialization.jsonObject(with: data) as? [String: Any], let ok = said["ok"] as? Bool else {
    answer(Report(faults: [(.setupNotFinished, "the button gave no answer")]))
  }
  if isatty(1) == 1 { print(said["text"] as? String ?? "Done.") } else { FileHandle.standardOutput.write(data) }
  exit(ok ? 0 : 1)
}

/// macOS's own administrator question, once, for a run without a Terminal on a Mac somebody sits at.
private func askAdministrator() -> Never {
  let needs = "This needs an administrator: run it with sudo."
  var console = stat()
  let window = stat("/dev/console", &console) == 0 && console.st_uid == getuid()
  if isatty(1) == 1 || !window { answer(Report(setUp: exists(Place.base)), usage: needs) }
  var command = [CommandLine.executable, verb]
  // In a file only the person reads: every account sees the command line of a program.
  let file = NSTemporaryDirectory() + "t3-protected-\(UUID().uuidString).json"
  if verb == "setup" {
    guard let data = args.count > 1 ? FileManager.default.contents(atPath: args[1]) : FileHandle.standardInput.readDataToEndOfFile(),
      FileManager.default.createFile(atPath: file, contents: data, attributes: [.posixPermissions: 0o600])
    else { answer(Report(setUp: exists(Place.base)), usage: "The request cannot be used: file.") }
    command.append(file)
  }
  let quoted = command.map { "'" + $0.replacingOccurrences(of: "'", with: "'\\''") + "'" }.joined(separator: " ")
  let asked = run(
    "/usr/bin/osascript",
    [
      "-e", "on run {command, why}",
      "-e", "do shell script command with prompt why with administrator privileges without altering line endings",
      "-e", "end run", quoted + " || true",
      verb == "setup" ? "T3 Code wants to protect your project on this Mac." : "T3 Code wants to end the protection of your projects on this Mac.",
    ])
  unlink(file)
  if asked.status == 0, let said = try? JSONSerialization.jsonObject(with: asked.out) as? [String: Any] {
    FileHandle.standardOutput.write(asked.out)
    exit(said["ok"] as? Bool == true ? 0 : 1)
  }
  // -128: the person closed the question. Anything else: it could not be asked here.
  if asked.err.contains("(-128)") {
    answer(Report(setUp: exists(Place.base)), usage: "Nothing was changed: nobody said yes to the administrator question.", declined: true)
  }
  answer(Report(setUp: exists(Place.base)), usage: needs)
}

/// Hidden verbs, run as the account: root drops to it first and cannot come back.
private func asFree() -> Never {
  guard args.count >= 3, let id = uid_t(args[1]), id >= 500, initgroups(FreeTime.name, Int32(id)) == 0 || setgroups(0, nil) == 0,
    setgid(id) == 0, setuid(id) == 0, getuid() == id, geteuid() == id
  else { exit(77) }
  switch args[2] {
  case "end-all":
    // Everything of this account but this program, in one call.
    _ = Darwin.kill(-1, SIGKILL)
    exit(0)
  case "try":
    guard let tries = try? JSONDecoder().decode([Try].self, from: FileHandle.standardInput.readDataToEndOfFile()),
      let out = try? JSONEncoder().encode(attempt(tries))
    else { exit(1) }
    FileHandle.standardOutput.write(out)
    exit(0)
  case "run" where args.count > 3:
    setenv("HOME", FreeTime.home, 1)
    become(Array(args.dropFirst(3)))
  default: exit(64)
  }
}

private func become(_ command: [String]) -> Never {
  var list = command.map { strdup($0) } + [nil]
  execv(command[0], &list)
  FileHandle.standardError.write(Data("\(command[0]): \(String(cString: strerror(errno)))\n".utf8))
  exit(127)
}

/// The Free-time job itself, already as the account: its keychain is open first, so that nothing
/// waits for a window that nobody can see. The account has no password, so the keychain has none.
private func freeTime() -> Never {
  guard getuid() >= 500, args.count > 1 else { exit(64) }
  chdir(FreeTime.home)
  let log = open("free-time.log", O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, 0o600)
  if log >= 0 {
    dup2(log, 1)
    dup2(log, 2)
    close(log)
  }
  let keychain = FreeTime.home + "/Library/Keychains/login.keychain-db", security = "/usr/bin/security"
  mkdir(FreeTime.home + "/Library/Keychains", 0o700)
  if !exists(keychain) { runAtHome(security, ["create-keychain", "-p", "", keychain]) }
  runAtHome(security, ["unlock-keychain", "-p", "", keychain])
  runAtHome(security, ["set-keychain-settings", keychain])
  runAtHome(security, ["default-keychain", "-d", "user", "-s", keychain])
  runAtHome(security, ["list-keychains", "-d", "user", "-s", keychain])
  become(Array(args.dropFirst()))
}

private func runAtHome(_ tool: String, _ args: [String]) {
  let process = Process()
  process.executableURL = URL(fileURLWithPath: tool)
  process.arguments = args
  try? process.run()
  process.waitUntilExit()
}

private func request() throws -> Request {
  let data: Data
  if args.count > 1 {
    guard let file = FileManager.default.contents(atPath: args[1]) else { throw Usage.wrong("file") }
    data = file
  } else {
    data = FileHandle.standardInput.readDataToEndOfFile()
  }
  guard let request = try? JSONDecoder().decode(Request.self, from: data) else { throw Usage.wrong("request") }
  return request
}

signal(SIGPIPE, SIG_IGN)
if verb == "as-free" { asFree() }
if verb == "free-time" { freeTime() }
guard ["setup", "check", "repair", "stop", "start", "undo", "button"].contains(verb) else {
  print("usage: t3-protected setup [request.json] | check | repair | stop | start | undo")
  exit(64)
}
if geteuid() != 0 {
  if FreeTime.buttons.contains(verb) { press(verb) }
  askAdministrator()
}
// The administrator question of a window gives root's rights but not its number.
guard setgid(0) == 0, setuid(0) == 0 else { exit(77) }
umask(0o022)
chdir("/")
do {
  switch verb == "button" ? args.last! : verb {
  case "setup" where verb != "button": answer(try setup(request()))
  case "undo" where verb != "button": answer(try undo())
  case "check": answer(try check())
  case "repair": answer(try repair(pressed: verb == "button" ? "repair" : nil))
  case "stop": answer(try stop())
  case "start": answer(try start())
  default: exit(64)
  }
} catch let reason as Reason {
  answer(Report(faults: [(reason, "")]))
} catch Usage.nothing {
  answer(Report(setUp: false), usage: "Nothing is protected on this Mac.")
} catch Usage.missing(let folder) {
  answer(Report(), usage: "\(folder) is protected and not in this request. Name it there, or under reopen.")
} catch Usage.wrong(let part) {
  answer(Report(setUp: exists(Place.base)), usage: "The request cannot be used: \(part).")
} catch {
  answer(Report(faults: [(.stepFailed(step: "\(error)"), "")]))
}
