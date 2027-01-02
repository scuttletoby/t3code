import Foundation

struct Report {
  var faults: [(reason: Reason, detail: String)] = []
  var staysClosed = false
  var folders: [ClosedFolder] = []
  var running = false
  var kept: String?
  var setUp = true
  var files = 0
  /// Somebody is signed in at a window of this Mac.
  var window = false
  /// The file system of each closed folder's drive, by the folder's path.
  var drives: [String: String] = [:]
}

/// Where a folder above starts to be the Mac's own, closed to changes by everybody but an administrator.
private let systemFolders: Set = ["/", "/Users", "/Volumes", "/opt", "/private", "/System/Volumes/Data"]

private func above(_ state: State) -> [(path: String, rights: UInt32)] {
  var all: [String: UInt32] = [:]
  if let home = state.home?.path { all[home] = Entry.noWay }
  for folder in state.folders {
    var at = (folder.path as NSString).deletingLastPathComponent
    while !systemFolders.contains(at) {
      all[at, default: 0] |= Entry.noChange
      at = (at as NSString).deletingLastPathComponent
    }
  }
  for folder in state.folders { all[folder.path] = nil }
  return all.sorted { $0.key < $1.key }.map { ($0.key, $0.value) }
}

// MARK: what may be set up at all

private func refuseMachine() throws {
  if !isAppleChip() { throw Reason.processorRefused(computer: "a Mac with an Intel chip") }
  let version = systemVersion()
  let major = Int(version.split(separator: ".").first ?? "") ?? 0
  // The versions the attacks ran on (.github/workflows/fork-protected-mac.yml).
  if major > 26 { throw Reason.versionNotProven(system: "macOS \(version)", tested: "26") }
  if (1..<15).contains(major) { throw Reason.systemTooOld(system: "macOS 15") }
  if major != 15, major != 26 { throw Reason.systemNotProven(system: "macOS \(version)") }
}

private func refusePlace(_ path: String, _ opened: Opened, person: passwd, home: String) throws {
  let own = ["/System", "/Library", "/private", "/usr", "/bin", "/sbin", "/Applications", "/cores", "/dev", "\(home)/Library"]
  if systemFolders.contains(path) || path == "/Users/Shared" || path == opened.drive.mount
    || home == path || home.hasPrefix(path + "/") || own.contains(where: { path == $0 || path.hasPrefix($0 + "/") })
  {
    throw Reason.folderTooWide(folder: path)
  }
  try refuseDrive(opened.drive, of: path)
  // On a disk without owners until now, a file belongs to nobody; then it becomes the person's.
  if opened.info.st_uid != person.pw_uid, opened.info.st_uid != 99 { throw Reason.folderNotYours(folder: path) }
}

/// The real path in the disk's own spelling, without a link in it.
private func open(asked path: String) throws -> (path: String, opened: Opened) {
  // Looked up in the list of drives first: a network drive may hang, or keep even root out.
  let drive = mounts().filter { path.hasPrefix($0.mount + "/") }.max { $0.mount.count < $1.mount.count }
  if let drive { try refuseNetwork(drive) }
  var real = [CChar](repeating: 0, count: Int(MAXPATHLEN))
  guard path.hasPrefix("/"), realpath(path, &real) != nil, let first = Opened(String(cString: real)) else {
    throw errno == EPERM ? Reason.cannotLook(file: path) : Reason.folderMissing(folder: path)
  }
  defer { close(first.fd) }
  var name = [CChar](repeating: 0, count: Int(MAXPATHLEN))
  guard fcntl(first.fd, F_GETPATH, &name) == 0, let opened = Opened(String(cString: name)) else {
    throw Reason.folderMissing(folder: path)
  }
  return (String(cString: name), opened)
}

// MARK: setup

func setup(_ request: Request) throws -> Report {
  try refuseMachine()
  let slug = #"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$"#
  for project in request.projects {
    for name in [project.account.instanceId, project.account.driver] where name.range(of: slug, options: .regularExpression) == nil {
      throw Usage.wrong("account")
    }
    if let login = project.account.login, login.base.trimmingCharacters(in: .whitespaces) != login.base || login.base.isEmpty || login.workspaceId?.isEmpty == true {
      throw Usage.wrong("login")
    }
  }
  if request.projects.isEmpty { throw Usage.wrong("projects") }
  if let command = request.freeTime, command.first?.hasPrefix("/") != true { throw Usage.wrong("freeTime") }
  guard let found = getpwnam(request.person), found.pointee.pw_uid >= 500, request.person != FreeTime.name else {
    throw Usage.wrong("person")
  }
  let person = found.pointee
  let old = try State.load()
  if let old, old.personId != person.pw_uid { throw Reason.otherAccount }
  try Record.refuseCompany()
  try FreeTime.refuseTaken(old)
  let home = try open(asked: String(cString: person.pw_dir))
  defer { close(home.opened.fd) }
  try refuseDrive(home.opened.drive, of: home.path)
  if home.opened.info.st_uid != person.pw_uid { throw Reason.folderNotYours(folder: home.path) }

  var state = old ?? State(person: request.person, personId: person.pw_uid, projects: [])
  var projects = request.projects, folders: [ClosedFolder] = [], isNew = old == nil
  func take(_ asked: String) throws -> String {
    let (path, opened) = try open(asked: asked)
    defer { close(opened.fd) }
    try refusePlace(path, opened, person: person, home: home.path)
    if folders.contains(where: { $0.path == path }) { return path }
    if let known = state.folders.first(where: { $0.number == opened.number }) {
      folders.append(ClosedFolder(path: path, number: known.number, mode: known.mode))
    } else {
      isNew = true
      folders.append(ClosedFolder(path: path, number: opened.number, mode: opened.info.st_mode & 0o7777))
    }
    return path
  }
  for i in projects.indices {
    projects[i].folder = try take(projects[i].folder)
    projects[i].linkedFolders = try projects[i].linkedFolders?.map(take)
  }
  let gone = state.folders.filter { had in !folders.contains { $0.number == had.number } }
  for folder in gone where request.reopen?.contains(folder.path) != true { throw Usage.missing(folder.path) }
  if isNew { state.closedAt = nil; state.cleanBackupDisks = [] }
  if let bad = try Copies.oldBackups(state).bad.first { throw Reason.backupDisk(disk: bad) }
  if request.removeRestorePoints != true { throw Reason.restorePoints }

  // From here on the Mac is changed.
  step("record folder")
  for path in [Place.support, Place.base, Place.buttons] {
    if !exists(path) { mkdir(path, 0o755) }
    let fd = open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
    guard fd >= 0, fchown(fd, 0, 0) == 0, fchmod(fd, 0o755) == 0 else { throw Reason.stepFailed(step: path) }
    close(fd)
  }
  return try locked(Place.lock) { _ in
    state.phase = .settingUp
    state.home = Marked(path: home.path, number: home.opened.number)
    state.projects = projects
    state.freeTime = request.freeTime ?? state.freeTime
    if !gone.isEmpty {
      step("open what is no longer protected")
      try FreeTime.stop(state)
      for folder in gone { try reopen(folder, state) }
    }
    state.folders = folders
    try state.save()
    step("program")
    if let own = FileManager.default.contents(atPath: CommandLine.executable), own != FileManager.default.contents(atPath: Place.program) {
      try write(own, to: Place.program, mode: 0o755)
    }
    return try apply(&state, pressed: nil)
  }
}

/// Everything setup and repair have in common. Each step looks first and does only what is missing.
private func apply(_ state: inout State, pressed: String?) throws -> Report {
  try FreeTime.make(&state)
  guard let free = state.free else { throw Reason.setupNotFinished }
  // What is already open stays readable until its program ends, so the stop comes before the closing.
  step("stop Free time")
  try FreeTime.stop(state)
  try FreeTime.makeHome(state)
  try FreeTime.makeJobs(state, pressed: pressed)

  let marked = above(state)
  step("remember the folders above")
  for (path, _) in marked {
    guard let opened = Opened(path) else { throw Reason.cannotLook(file: path) }
    defer { close(opened.fd) }
    let mark = Marked(path: path, number: opened.number)
    if !state.above.contains(mark) { state.above.append(mark) }
  }
  try state.save()
  try closeFolders(&state, free)
  step("close the home folder and the folders above")
  for (path, rights) in marked {
    guard let opened = Opened(path) else { throw Reason.cannotLook(file: path) }
    defer { close(opened.fd) }
    if !refuse(opened.fd, rights, passedOn: false, state, free) { throw Reason.cannotClose(file: path) }
  }
  for mark in state.above where !marked.contains(where: { $0.path == mark.path }) { _ = forget(mark, state) }
  state.above.removeAll { mark in !marked.contains { $0.path == mark.path } }
  step("old copies on the same disks")
  if state.closedAt == nil { state.closedAt = Date() }
  let old = try Copies.of(drives(state))
  state.oldCopies = old.map(\.name)
  try state.save()
  Copies.remove(old)
  step("test")
  state.phase = .protected
  let report = try test(&state, recordToo: false)
  // Not good: nobody may find a finished setup, so the phase on the disk stays the old one.
  if !report.faults.isEmpty { return report }
  step("record")
  let record = try Record.make(state)
  if FileManager.default.contents(atPath: Place.record) != record { try write(record, to: Place.record, mode: 0o644) }
  step("finish")
  try state.save()
  return report
}

private func closeFolders(_ state: inout State, _ free: FreeAccount) throws {
  // Asked and kept before the closing hides it: a backup made while it was open holds an open copy.
  if state.closedAt != nil, !rootsClosed(state, free) {
    state.closedAt = nil
    state.cleanBackupDisks = []
    try state.save()
  }
  step("close the folders")
  // One change of the folder itself shuts the whole tree at once, whatever it holds.
  for folder in state.folders {
    guard let opened = Opened(folder.path) else { throw Reason.folderMissing(folder: folder.path) }
    defer { close(opened.fd) }
    if opened.number != folder.number { throw Reason.folderChanged(folder: folder.path) }
    if opened.info.st_uid == 99 { fchown(opened.fd, state.personId, gid_t.max) }
    guard fchmod(opened.fd, 0o700) == 0, refuse(opened.fd, Entry.everything, passedOn: true, state, free) else {
      throw Reason.cannotClose(file: folder.path)
    }
  }
  step("close every file")
  for folder in state.folders {
    guard let opened = Opened(folder.path) else { throw Reason.folderMissing(folder: folder.path) }
    defer { close(opened.fd) }
    let done = walk(opened.fd, folder.path, .close(person: state.personId), free: free.uid, guid: free.bytes, earlier: state.forget)
    if let first = done.unseen.first { throw Reason.cannotLook(file: first) }
    if let first = done.open.first ?? done.theirs.first { throw Reason.cannotClose(file: first) }
    if let first = done.disks.first { throw Reason.fileOpen(file: first) }
  }
}

private func drives(_ state: State) -> [Drive] {
  var found: [String: Drive] = [:]
  for path in state.folders.map(\.path) + [state.home?.path].compactMap({ $0 }) {
    guard let opened = Opened(path) else { continue }
    found[opened.drive.mount] = opened.drive
    close(opened.fd)
  }
  return Array(found.values)
}

private func refuse(_ fd: Int32, _ rights: UInt32, passedOn: Bool, _ state: State, _ free: FreeAccount) -> Bool {
  guard let now = look(fd) else { return false }
  if now.rights.refuses(free.bytes, rights, passedOn: passedOn), !now.rights.names(state.forget) { return true }
  var wanted = now.rights
  wanted.refuse(free.bytes, rights, passedOn: passedOn, forget: state.forget)
  return set(wanted, on: fd)
}

private func rootClosed(_ opened: Opened, _ state: State, _ free: FreeAccount) -> Bool {
  opened.info.st_mode & 0o7777 == 0o700 && opened.info.st_uid == state.personId
    && look(opened.fd)?.rights.refuses(free.bytes, Entry.everything, passedOn: true) == true
}

private func rootsClosed(_ state: State, _ free: FreeAccount) -> Bool {
  let folders = state.folders.allSatisfy { folder in
    guard let opened = Opened(folder.path) else { return false }
    defer { close(opened.fd) }
    return rootClosed(opened, state, free)
  }
  guard folders, let home = state.home, let opened = Opened(home.path) else { return false }
  defer { close(opened.fd) }
  return look(opened.fd)?.rights.refuses(free.bytes, Entry.noWay, passedOn: false) == true
}

// MARK: check

/// Looks at everything, changes nothing but the list of backup disks seen to be clean.
private func test(_ state: inout State, recordToo: Bool) throws -> Report {
  var report = Report(folders: state.folders)
  var console = stat()
  report.window = stat("/dev/console", &console) == 0 && console.st_uid != 0
  let say = { (reason: Reason, detail: String) in report.faults.append((reason, detail)) }
  if state.check != 1 { say(.recordOtherCheck, "check \(state.check)") }
  if state.phase != .protected { say(.setupNotFinished, "phase \(state.phase.rawValue)") }
  do { try refuseMachine() } catch let reason as Reason { say(reason, "this Mac") }
  do { try Record.refuseCompany() } catch let reason as Reason { say(reason, "the policy file") }
  for path in [Place.support, Place.base, Place.buttons, Place.program, Place.state] + (recordToo ? [Place.record] : []) {
    var info = stat()
    if lstat(path, &info) != 0 || info.st_uid != 0 || info.st_mode & 0o022 != 0 || info.st_mode & S_IFMT == S_IFLNK {
      say(path == Place.record ? .recordUnreadable : .setupNotFinished, "\(path) is missing or open to change")
    }
  }
  if recordToo, FileManager.default.contents(atPath: Place.record) != (try? Record.make(state)) {
    say(.setupNotFinished, "the record is not the one setup wrote")
  }
  FreeTime.check(state, say)
  FreeTime.checkJobs(state, say)
  guard let free = state.free else { return report }

  var tries: [Try] = [], closed = true
  for folder in state.folders {
    guard let opened = Opened(folder.path) else {
      say(errno == EPERM ? .cannotLook(file: folder.path) : .folderMissing(folder: folder.path), "")
      continue
    }
    defer { close(opened.fd) }
    if opened.number != folder.number {
      say(.folderChanged(folder: folder.path), "")
      continue
    }
    report.drives[folder.path] = opened.drive.formatName
    do { try refuseDrive(opened.drive, of: folder.path) } catch let reason as Reason { say(reason, folder.path) }
    if !rootClosed(opened, state, free) {
      closed = false
      say(.fileOpen(file: folder.path), "the folder itself is open")
    }
    let seen = walk(opened.fd, folder.path, .look, free: free.uid, guid: free.bytes, earlier: [])
    report.files += seen.files
    if let first = seen.unseen.first { say(.cannotLook(file: first), "\(seen.unseen.count) places not seen") }
    if let first = seen.open.first { say(.fileOpen(file: first), "\(seen.open.count) entries without our entry first") }
    if let first = seen.theirs.first { say(.fileOpen(file: first), "\(seen.theirs.count) entries belong to Free time or to nobody") }
    if let first = seen.disks.first { say(.fileOpen(file: first), "another disk inside the folder") }
    tries.append(Try(path: folder.path, folder: true))
    if let file = seen.firstFile { tries.append(Try(path: file, folder: false)) }
  }
  for (path, rights) in above(state) {
    guard let opened = Opened(path) else {
      say(.cannotLook(file: path), "")
      continue
    }
    defer { close(opened.fd) }
    if look(opened.fd)?.rights.refuses(free.bytes, rights, passedOn: false) != true {
      say(.fileOpen(file: path), path == state.home?.path ? "the home folder is open" : "the folder above can be changed")
    }
  }
  if let home = state.home { tries.append(Try(path: home.path, folder: true)) }
  do {
    let left = try Copies.of(drives(state)).filter { state.oldCopies.contains($0.name) }
    if let first = left.first { say(.fileOpen(file: "the restore point \(first.name)"), "\(left.count) old copies of the disk") }
    let backups = try Copies.oldBackups(state)
    for disk in backups.bad { say(.backupDisk(disk: disk), "") }
    if !Set(backups.clean).isSubset(of: state.cleanBackupDisks) {
      state.cleanBackupDisks += backups.clean
      if recordToo { try state.save() }
    }
  } catch let reason as Reason { say(reason, "old copies") }
  // The last word is a real try as the account itself.
  let tried = FreeTime.asFree(free, ["try"], input: try JSONEncoder().encode(tries))
  guard tried.status == 0, let got = try? JSONDecoder().decode([String].self, from: tried.out) else {
    say(.setupNotFinished, "the try as the account did not run: \(tried.err)")
    return report
  }
  for path in got { say(.fileOpen(file: path), "the account opened it") }
  report.staysClosed = closed && got.isEmpty && !state.folders.isEmpty
  report.running = FreeTime.works(free)
  return report
}

struct Try: Codable {
  let path: String
  let folder: Bool
}

/// Runs as the account: what of `tries` opens?
func attempt(_ tries: [Try]) -> [String] {
  tries.filter { one in
    let fd = open(one.path, O_RDONLY | O_NONBLOCK | O_CLOEXEC | (one.folder ? O_DIRECTORY : 0))
    if fd >= 0 { close(fd) }
    return fd >= 0 || (errno != EACCES && errno != EPERM)
  }.map(\.path)
}

private func current() throws -> State {
  guard let state = try State.load() else {
    throw exists(Place.base) || exists(Place.record) ? Reason.setupNotFinished : Usage.nothing
  }
  return state
}

func check() throws -> Report {
  _ = try current()
  return try locked(Place.lock, shared: true) { _ in
    var state = try current()
    return try test(&state, recordToo: true)
  }
}

func repair(pressed: String?) throws -> Report {
  _ = try current()
  return try locked(Place.lock) { _ in
    var state = try current()
    // A cut undo may only be finished as one.
    if state.phase == .undoing { throw Reason.setupNotFinished }
    try refuseMachine()
    try Record.refuseCompany()
    for folder in state.folders {
      guard let opened = Opened(folder.path) else { throw Reason.folderMissing(folder: folder.path) }
      defer { close(opened.fd) }
      if opened.number != folder.number { throw Reason.folderChanged(folder: folder.path) }
      try refuseDrive(opened.drive, of: folder.path)
    }
    // First of all: what was moved in may still have a name outside. The rest takes seconds and looks here again.
    if let free = state.free { try closeFolders(&state, free) }
    return try apply(&state, pressed: pressed)
  }
}

func stop() throws -> Report {
  let state = try current()
  try FreeTime.stop(state)
  return Report(folders: state.folders)
}

func start() throws -> Report {
  _ = try current()
  return try locked(Place.lock, shared: true) { _ in
    var state = try current()
    let stops = FreeTime.stops()
    var report = try test(&state, recordToo: true)
    if report.faults.isEmpty { report.running = try FreeTime.start(state, unless: stops) }
    return report
  }
}

// MARK: undo

private func forget(_ mark: Marked, _ state: State) -> Bool {
  guard let opened = find(mark.path, mark.number), let now = look(opened.fd) else { return false }
  defer { close(opened.fd) }
  let all = state.forget + [state.free?.bytes].compactMap { $0 }
  if !now.rights.names(all) { return true }
  var rights = now.rights
  rights.drop(all)
  return set(rights, on: opened.fd)
}

private func reopen(_ folder: ClosedFolder, _ state: State) throws {
  // On a disk that is not here, or deleted: its own entries name an account that will be gone.
  guard let opened = find(folder.path, folder.number), let free = state.free else { return }
  defer { close(opened.fd) }
  let done = walk(opened.fd, folder.path, .reopen, free: free.uid, guid: free.bytes, earlier: state.forget)
  if let first = done.open.first ?? done.unseen.first { throw Reason.stepFailed(step: "open \(first)") }
  guard var rights = look(opened.fd)?.rights else { throw Reason.stepFailed(step: "open \(folder.path)") }
  rights.drop(state.forget + [free.bytes])
  guard set(rights, on: opened.fd), fchmod(opened.fd, folder.mode) == 0 else {
    throw Reason.stepFailed(step: "open \(folder.path)")
  }
}

func undo() throws -> Report {
  if !exists(Place.base) {
    try removeRecord()
    return Report(setUp: false)
  }
  return try locked(Place.lock) { _ in
    var report = Report(setUp: false)
    if var state = try State.load() {
      step("stop Free time")
      try FreeTime.stop(state)
      step("say that it is open")
      state.phase = .undoing
      try state.save()
      step("open the folders")
      for folder in state.folders { try reopen(folder, state) }
      step("open the home folder and the folders above")
      for mark in state.above { _ = forget(mark, state) }
      step("remove the jobs")
      FreeTime.removeJobs()
      report.kept = try FreeTime.remove(state)
    }
    step("remove the record")
    try removeRecord()
    step("remove the rest")
    run("/bin/rm", ["-rf", Place.base])
    rmdir(Place.support)
    return report
  }
}

private func removeRecord() throws {
  guard exists(Place.record) else { return }
  do { try Record.refuseCompany() } catch { return }
  unlink(Place.record)
}
