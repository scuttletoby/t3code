import Foundation

/// The second account, its jobs, and ending everything it runs.
enum FreeTime {
  static let name = "t3free"
  static let home = "/Users/" + name
  private static let user = "/Users/" + name
  private static let group = "/Groups/" + name
  private static let mark = "T3 Code Free time"
  private static let dscl = "/usr/bin/dscl"
  private static let denyLists = ["/private/var/at/cron.deny", "/private/var/at/at.deny"]

  private static func read(_ path: String) -> [String: [String]]? {
    guard let found = plist(run(dscl, ["-plist", ".", "-read", path])) else { return nil }
    return found.reduce(into: [:]) { out, pair in
      out[pair.key.components(separatedBy: ":").last!] = pair.value as? [String]
    }
  }
  private static func set(_ path: String, _ key: String, _ value: String, _ now: [String: [String]]?) throws {
    if now?[key] != [value] { try must("account \(key)", dscl, [".", "-create", path, key, value]) }
  }
  private static func flush() {
    run("/usr/bin/dscacheutil", ["-flushcache"])
    run("/usr/bin/dsmemberutil", ["flushcache"])
  }

  /// An account or a folder of that name that T3 did not make is never taken over. A record without a
  /// number is one a cut setup had only begun.
  static func refuseTaken(_ state: State?) throws {
    let user = read(user), group = read(group)
    for (what, number) in [(user, "UniqueID"), (group, "PrimaryGroupID")] {
      if let what, what[number] != nil, what["Comment"] != [mark] { throw Reason.accountTaken(name: name) }
    }
    if user == nil, state?.free == nil, exists(home) { throw Reason.accountTaken(name: home) }
  }

  static func make(_ state: inout State) throws {
    try refuseTaken(state)
    var found = read(user)
    let number = try found?["UniqueID"]?.first.flatMap { uid_t($0) } ?? state.free?.uid ?? unused()
    step("group")
    let group = read(Self.group)
    try set(Self.group, "Comment", mark, group)
    try set(Self.group, "RealName", mark, group)
    try set(Self.group, "PrimaryGroupID", "\(number)", group)
    step("account name")
    try set(user, "Comment", mark, found)
    try set(user, "IsHidden", "1", found)
    try set(user, "RealName", mark, found)
    step("account numbers")
    // Its own group, never staff: staff is how one ordinary Mac account reads another one's home folder.
    try set(user, "PrimaryGroupID", "\(number)", found)
    try set(user, "UniqueID", "\(number)", found)
    step("account home and shell")
    // No password is ever set, so there is none to keep and none to sign in with.
    try set(user, "NFSHomeDirectory", home, found)
    try set(user, "UserShell", "/bin/zsh", found)
    flush()
    found = read(user)
    guard let guid = found?["GeneratedUID"]?.first, UUID(uuidString: guid) != nil else {
      throw Reason.stepFailed(step: "account number")
    }
    let free = FreeAccount(uid: number, guid: guid)
    if let old = state.free, old != free, !state.earlier.contains(old) { state.earlier.append(old) }
    state.free = free
    try state.save()
    step("no sign-in of any kind")
    // A key an agent leaves in its own .ssh would open the stopped account again; a system job starts all the same.
    if !signInOff() { try must("sign-in off", "/usr/bin/pwpolicy", ["-u", name, "-disableuser"]) }
    step("groups")
    for group in extraGroups(free) {
      run("/usr/sbin/dseditgroup", ["-o", "edit", "-d", name, "-t", "user", group])
    }
    flush()
    step("no timed jobs")
    for list in denyLists {
      let text = (try? String(contentsOfFile: list, encoding: .utf8)) ?? ""
      if text.split(separator: "\n").contains(Substring(name)) { continue }
      if !exists(list) {
        state.madeDeny.append(list)
        try state.save()
      }
      let gap = text.isEmpty || text.hasSuffix("\n") ? "" : "\n"
      try write(Data((text + gap + name + "\n").utf8), to: list, mode: 0o644)
    }
  }

  private static func unused() throws -> uid_t {
    for number in uid_t(540)..<600 where getpwuid(number) == nil && getgrgid(number) == nil { return number }
    throw Reason.stepFailed(step: "no free account number")
  }

  static func makeHome(_ state: State) throws {
    guard let free = state.free else { throw Reason.setupNotFinished }
    step("home folder")
    if !exists(home + "/Library") { run("/usr/sbin/createhomedir", ["-c", "-u", name]) }
    if !exists(home) { mkdir(home, 0o700) }
    let fd = open(home, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
    guard fd >= 0 else { throw Reason.stepFailed(step: "home folder") }
    defer { close(fd) }
    guard fchown(fd, free.uid, free.uid) == 0, fchmod(fd, 0o700) == 0 else {
      throw Reason.stepFailed(step: "home folder")
    }
    step("shared projects folder")
    // By the account itself: what its agents put in the way then leads root nowhere.
    let person = state.person
    let see = "user:\(person) allow list,search,readattr,readextattr,readsecurity"
    let edit = "user:\(person) allow list,add_file,search,add_subdirectory,delete_child,read,write,append,execute,delete,readattr,writeattr,readextattr,writeextattr,readsecurity,file_inherit,directory_inherit"
    let made = asFree(free, ["run", "/bin/sh", "-c", #"cd && mkdir -p projects && chmod -N . projects && chmod +a "$0" . && chmod +a "$1" projects"#, see, edit])
    if made.status != 0 { throw Reason.stepFailed(step: "projects folder: \(made.err)") }
  }

  static func signInOff() -> Bool {
    let said = run("/usr/bin/pwpolicy", ["-u", name, "-authentication-allowed"])
    return (said.text + said.err).contains("disabled")
  }

  private static func groups(of name: String, _ gid: uid_t) -> Set<Int32>? {
    var ids = [Int32](repeating: 0, count: 256), count = Int32(ids.count)
    guard getgrouplist(name, Int32(bitPattern: gid), &ids, &count) >= 0 else { return nil }
    return Set(ids.prefix(Int(count)))
  }

  /// Groups beyond its own and those macOS puts every account in, which its `nobody` shows.
  static func extraGroups(_ free: FreeAccount) -> [String] {
    guard let own = groups(of: name, free.uid), let all = groups(of: "nobody", uid_t(bitPattern: -2)) else {
      return ["unknown"]
    }
    let never: Set<Int32> = [0, 20, 80]  // wheel, staff, admin, also where somebody put everyone in them
    return own.subtracting(all.subtracting(never)).subtracting([Int32(free.uid)])
      .sorted { (never.contains($0) ? 0 : 1, $0) < (never.contains($1) ? 0 : 1, $1) }.map { id in
      getgrgid(gid_t(id)).map { String(cString: $0.pointee.gr_name) } ?? "\(id)"
    }.filter { $0 != "com.apple.access_disabled" }  // How macOS keeps "may not sign in": see signInOff.
  }

  static func check(_ state: State, _ say: (Reason, String) -> Void) {
    guard let free = state.free, let user = read(user) else { return say(.setupNotFinished, "the account is missing") }
    flush()
    if user["GeneratedUID"] != [free.guid] || user["UniqueID"] != ["\(free.uid)"] {
      say(.setupNotFinished, "the account was made again")
    }
    if user["PrimaryGroupID"] != ["\(free.uid)"] {
      let id = user["PrimaryGroupID"]?.first.flatMap { gid_t($0) }
      let name = id.flatMap { getgrgid($0) }.map { String(cString: $0.pointee.gr_name) }
      say(.tooManyRights(group: name ?? "another group"), "its own group was changed")
    }
    for group in extraGroups(free) { say(.tooManyRights(group: group), "in the group \(group)") }
    if !signInOff() { say(.tooManyRights(group: "sign-in"), "the account can sign in") }
    for list in denyLists {
      let text = (try? String(contentsOfFile: list, encoding: .utf8)) ?? ""
      if !text.split(separator: "\n").contains(Substring(name)) { say(.setupNotFinished, "timed jobs are allowed") }
    }
  }

  // MARK: jobs

  static let job = "codes.t3.freetime"
  static let buttons = ["start", "stop", "check", "repair"]
  private static func button(_ verb: String) -> String { "codes.t3.protected." + verb }

  private static func file(_ label: String) -> String { "\(Place.jobs)/\(label).plist" }

  private static func wanted(_ state: State) throws -> [(label: String, data: Data, socket: String?)] {
    var jobs: [(String, [String: Any], String?)] = buttons.map { verb in
      let socket = "\(Place.buttons)/\(verb)"
      return (
        button(verb),
        [
          "ProgramArguments": [Place.program, "button", verb], "inetdCompatibility": ["Wait": false],
          "Sockets": ["s": ["SockPathName": socket, "SockPathOwner": Int(state.personId), "SockPathMode": 0o600]],
        ], socket
      )
    }
    if let command = state.freeTime {
      // SessionCreate: without a session of its own there is no keychain, and no browser on macOS 15.
      jobs.append(
        (
          job,
          [
            "ProgramArguments": [Place.program, "free-time"] + command, "UserName": name, "GroupName": name,
            "InitGroups": true, "SessionCreate": true, "WorkingDirectory": home, "ProcessType": "Interactive",
            "EnvironmentVariables": [
              "HOME": home, "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            ],
          ], nil
        ))
    }
    return try jobs.map { label, keys, socket in
      var keys = keys
      keys["Label"] = label
      return (label, try PropertyListSerialization.data(fromPropertyList: keys, format: .xml, options: 0), socket)
    }
  }

  private static func loaded(_ label: String) -> Bool { run("/bin/launchctl", ["print", "system/\(label)"]).status == 0 }

  static func makeJobs(_ state: State, pressed: String?) throws {
    step("jobs")
    for job in try wanted(state) where FileManager.default.contents(atPath: file(job.label)) != job.data {
      try write(job.data, to: file(job.label), mode: 0o644)
      // The button this very run came through stays as it is: ending it would end the run.
      if job.label != pressed.map(button) { run("/bin/launchctl", ["bootout", "system/\(job.label)"]) }
    }
    if state.freeTime == nil { unlink(file(job)) }
    step("buttons")
    for verb in buttons where verb != pressed {
      let label = button(verb)
      if loaded(label), exists("\(Place.buttons)/\(verb)") { continue }
      run("/bin/launchctl", ["bootout", "system/\(label)"])
      run("/bin/launchctl", ["enable", "system/\(label)"])
      try must("button \(verb)", "/bin/launchctl", ["bootstrap", "system", file(label)])
    }
  }

  static func checkJobs(_ state: State, _ say: (Reason, String) -> Void) {
    for job in (try? wanted(state)) ?? [] {
      if FileManager.default.contents(atPath: file(job.label)) != job.data {
        say(.setupNotFinished, "the job \(job.label) was changed")
      } else if let socket = job.socket, !exists(socket) {
        say(.setupNotFinished, "the button \(socket) is missing")
      }
    }
    if state.freeTime == nil, exists(file(job)) { say(.setupNotFinished, "an unknown Free-time job") }
  }

  static func removeJobs() {
    for label in buttons.map(button) + [job] {
      run("/bin/launchctl", ["enable", "system/\(label)"])
      run("/bin/launchctl", ["bootout", "system/\(label)"])
      unlink(file(label))
      unlink(file(label) + ".new")
    }
  }

  // MARK: start and stop

  /// Runs this program as the account. Needs nothing of the account but its number.
  static func asFree(_ free: FreeAccount, _ args: [String], input: Data? = nil) -> Ran {
    run(CommandLine.executable, ["as-free", "\(free.uid)"] + args, input: input)
  }

  static func running(_ free: FreeAccount) -> [pid_t] {
    var found = Set<pid_t>()
    for kind in [PROC_UID_ONLY, PROC_RUID_ONLY] {
      let size = proc_listpids(UInt32(kind), free.uid, nil, 0)
      guard size > 0 else { continue }
      var ids = [pid_t](repeating: 0, count: Int(size) / 4 + 64)
      let got = proc_listpids(UInt32(kind), free.uid, &ids, Int32(ids.count * 4))
      found.formUnion(ids.prefix(Int(max(got, 0)) / 4).filter { $0 > 0 })
    }
    return Array(found)
  }

  /// Does it run anything but the helpers macOS starts by itself for every account?
  static func works(_ free: FreeAccount) -> Bool {
    running(free).contains { id in
      var path = [CChar](repeating: 0, count: Int(4 * MAXPATHLEN))
      guard proc_pidpath(id, &path, UInt32(path.count)) > 0 else { return kill(id, 0) == 0 }
      let file = String(cString: path)
      return !["/usr/sbin/", "/usr/libexec/", "/System/"].contains { file.hasPrefix($0) }
    }
  }

  /// A start that is still testing when this happens does not start afterwards: it compares `stops`.
  static func stop(_ state: State) throws {
    guard let free = state.free else { return }
    try locked(Place.stops) { fd in
      var count = [UInt8](repeating: 0, count: 32)
      let n = pread(fd, &count, 32, 0)
      let next = (Int(String(decoding: count.prefix(max(n, 0)), as: UTF8.self)) ?? 0) + 1
      let text = Array("\(next)".utf8)
      guard pwrite(fd, text, text.count, 0) == text.count else { throw Reason.stopNotConfirmed }
      run("/bin/launchctl", ["disable", "system/\(job)"])
      run("/bin/launchctl", ["bootout", "system/\(job)"])
    }
    for round in 0..<60 {
      if running(free).isEmpty {
        usleep(200_000)
        if running(free).isEmpty { return }
      }
      if round % 10 == 0 {
        run("/bin/launchctl", ["bootout", "user/\(free.uid)"])
        run("/usr/bin/crontab", ["-u", name, "-r"])
      }
      // By the account itself and all at once: programs that start each other outrun a list.
      _ = asFree(free, ["end-all"])
      usleep(50_000)
    }
    throw Reason.stopNotConfirmed
  }

  static func stops() -> String { (try? String(contentsOfFile: Place.stops, encoding: .utf8)) ?? "" }

  static func start(_ state: State, unless stopsBefore: String) throws -> Bool {
    guard state.freeTime != nil else { return false }
    return try locked(Place.stops) { _ in
      if stops() != stopsBefore { return false }
      run("/bin/launchctl", ["enable", "system/\(job)"])
      if !loaded(job) { try must("start", "/bin/launchctl", ["bootstrap", "system", file(job)]) }
      try must("start", "/bin/launchctl", ["kickstart", "system/\(job)"])
      return true
    }
  }

  // MARK: undo

  /// What the person made with Free time is theirs: it moves to their home folder, the rest goes.
  static func remove(_ state: State) throws -> String? {
    var kept: String?
    if let free = state.free {
      step("keep the projects")
      let projects = home + "/projects"
      let fd = open(projects, O_RDONLY | O_DIRECTORY | O_NOFOLLOW_ANY | O_CLOEXEC)
      if fd >= 0 {
        defer { close(fd) }
        if (try? FileManager.default.contentsOfDirectory(atPath: projects))?.isEmpty == false {
          let handed = walk(fd, projects, .handOver(person: state.personId), free: free.uid, guid: free.bytes, earlier: [])
          guard handed.theirs.isEmpty, handed.unseen.isEmpty, fchown(fd, state.personId, gid_t.max) == 0 else {
            throw Reason.stepFailed(step: "keep \(projects)")
          }
          guard let personHome = state.home?.path else { throw Reason.setupNotFinished }
          // A home folder on another disk cannot take them by a move: then they stay beside it.
          search: for place in [personHome, "/Users/Shared"] {
            for n in 1..<100 {
              let to = "\(place)/Free time projects" + (n == 1 ? "" : " \(n)")
              if renamex_np(projects, to, UInt32(RENAME_EXCL)) == 0 {
                kept = to
                break search
              }
              if errno != EEXIST { break }
            }
          }
          if kept == nil { throw Reason.stepFailed(step: "keep \(projects)") }
        }
      }
      step("temporary folder")
      let temp = asFree(free, ["run", "/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"]).text.trimmingCharacters(in: .whitespacesAndNewlines)
      if temp.range(of: #"^/var/folders/[a-z0-9_+]+/[a-z0-9_+]+/T/$"#, options: .regularExpression) != nil {
        run("/bin/rm", ["-rf", "/private" + temp.dropLast(3)])
      }
    }
    step("home folder of Free time")
    run("/bin/rm", ["-rf", home])
    step("timed jobs")
    for list in denyLists {
      guard let text = try? String(contentsOfFile: list, encoding: .utf8) else { continue }
      let rest = text.components(separatedBy: "\n").filter { $0 != name }.joined(separator: "\n")
      if rest.isEmpty, state.madeDeny.contains(list) { unlink(list) } else if rest != text { try write(Data(rest.utf8), to: list, mode: 0o644) }
    }
    step("account")
    for path in [user, group] where read(path)?["Comment"] == [mark] {
      try must("remove the account", dscl, [".", "-delete", path])
    }
    flush()
    return kept
  }
}

extension CommandLine {
  static let executable: String = {
    var size = UInt32(MAXPATHLEN)
    var path = [CChar](repeating: 0, count: Int(size))
    _NSGetExecutablePath(&path, &size)
    return String(cString: path)
  }()
}

func locked<T>(_ path: String, shared: Bool = false, _ work: (Int32) throws -> T) throws -> T {
  let fd = open(path, O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0o600)
  guard fd >= 0, flock(fd, shared ? LOCK_SH : LOCK_EX) == 0 else { throw Reason.stepFailed(step: "lock \(path)") }
  defer { close(fd) }
  return try work(fd)
}
