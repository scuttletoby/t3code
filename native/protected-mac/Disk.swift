import Foundation

struct Drive {
  let mount: String
  let device: String
  let format: String
  let local: Bool
  let owners: Bool
  var formatName: String {
    ["apfs": "APFS", "hfs": "Mac OS Extended", "exfat": "exFAT", "msdos": "FAT32", "ntfs": "NTFS"][format] ?? format
  }
}

func readDrive(_ fs: statfs) -> Drive {
  var fs = fs
  func text<T>(_ field: inout T) -> String {
    withUnsafeBytes(of: &field) { String(cString: $0.bindMemory(to: CChar.self).baseAddress!) }
  }
  return Drive(
    mount: text(&fs.f_mntonname), device: text(&fs.f_mntfromname), format: text(&fs.f_fstypename),
    local: fs.f_flags & UInt32(MNT_LOCAL) != 0,
    owners: fs.f_flags & UInt32(MNT_IGNORE_OWNERSHIP) == 0)
}

func mounts() -> [Drive] {
  var list: UnsafeMutablePointer<statfs>?
  let count = getmntinfo_r_np(&list, MNT_NOWAIT)
  defer { free(list) }
  return (0..<Int(max(count, 0))).map { readDrive(list![$0]) }
}

/// A folder as macOS sees it, opened without following a single link on the way.
struct Opened {
  let fd: Int32
  let info: stat
  let drive: Drive
  let number: FolderNumber

  init?(_ path: String) {
    let fd = open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW_ANY)
    guard fd >= 0 else { return nil }
    var info = stat(), fs = statfs()
    guard fstat(fd, &info) == 0, fstatfs(fd, &fs) == 0 else {
      close(fd)
      return nil
    }
    var list = attrlist()
    list.bitmapcount = UInt16(ATTR_BIT_MAP_COUNT)
    list.volattr = UInt32(ATTR_VOL_INFO) | UInt32(ATTR_VOL_UUID)
    var bytes = [UInt8](repeating: 0, count: 20)
    let drive = readDrive(fs)
    var volume = ""
    if getattrlist(drive.mount, &list, &bytes, bytes.count, 0) == 0 {
      volume = bytes.withUnsafeBytes { NSUUID(uuidBytes: $0.baseAddress!.assumingMemoryBound(to: UInt8.self) + 4).uuidString }
    }
    self.fd = fd
    self.info = info
    self.drive = drive
    number = FolderNumber(volume: volume, file: "\(info.st_ino)")
  }
}

/// The same folder by its number, wherever it was moved on its disk.
func find(_ path: String, _ number: FolderNumber) -> Opened? {
  if let here = Opened(path) {
    if here.number == number { return here }
    close(here.fd)
  }
  for mount in mounts() where mount.local {
    guard let root = Opened(mount.mount) else { continue }
    defer { close(root.fd) }
    guard root.number.volume == number.volume, let file = UInt64(number.file) else { continue }
    var fs = statfs()
    guard fstatfs(root.fd, &fs) == 0 else { continue }
    var name = [CChar](repeating: 0, count: Int(MAXPATHLEN))
    var volume = fs.f_fsid
    guard fsgetpath(&name, name.count, &volume, file) > 0, let moved = Opened(String(cString: name))
    else { continue }
    if moved.number == number { return moved }
    close(moved.fd)
  }
  return nil
}

func refuseNetwork(_ drive: Drive) throws {
  if !drive.local { throw Reason.folderNotLocal(place: "a network drive") }
}

func refuseDrive(_ drive: Drive, of path: String) throws {
  let name = (drive.mount as NSString).lastPathComponent
  let shown = drive.mount == "/System/Volumes/Data" || name.isEmpty ? "of this Mac" : name
  try refuseNetwork(drive)
  let format = drive.formatName
  if drive.format != "apfs", drive.format != "hfs" { throw Reason.driveCannotHold(drive: shown, format: format) }
  if !drive.owners { throw Reason.driveCannotHold(drive: shown, format: "\(format), set to ignore owners") }
}

/// A restore point keeps the rights of its day, and every account may mount one by itself.
enum Copies {
  private static func list(_ volume: String) -> [String]? {
    guard let all = plist(run("/usr/sbin/diskutil", ["apfs", "listSnapshots", "-plist", volume]))?["Snapshots"] as? [[String: Any]]
    else { return nil }
    return all.compactMap { $0["SnapshotName"] as? String }
  }

  static func of(_ drives: [Drive]) throws -> [(drive: Drive, name: String)] {
    try drives.filter { $0.format == "apfs" }.flatMap { drive in
      guard let names = list(drive.mount) else { throw Reason.cannotLook(file: "the restore points of \(drive.mount)") }
      return names.map { (drive, $0) }
    }
  }

  /// One that is mounted cannot be removed, whoever mounted it.
  static func remove(_ copies: [(drive: Drive, name: String)]) {
    for copy in copies {
      for mount in mounts() where mount.device.hasPrefix(copy.name + "@") {
        if unmount(mount.mount, MNT_FORCE) != 0 { run("/sbin/umount", ["-f", mount.mount]) }
      }
      run("/usr/sbin/diskutil", ["apfs", "deleteSnapshot", copy.drive.mount, "-name", copy.name])
    }
  }

  /// Attached backup disks that can hold a backup from before `closed`. A disk once seen without one
  /// stays good: later backups on it are made later. Names carry the local time of their day, so a
  /// disk seen for the first time has to be clear of it by more than any two time zones differ.
  static func oldBackups(_ state: State) throws -> (bad: [String], clean: [String]) {
    var bad: [String] = [], clean: [String] = []
    for mount in mounts() where mount.local && mount.format == "hfs" {
      if exists(mount.mount + "/Backups.backupdb") { bad.append((mount.mount as NSString).lastPathComponent) }
    }
    guard let all = plist(run("/usr/sbin/diskutil", ["apfs", "list", "-plist"]))?["Containers"] as? [[String: Any]]
    else { throw Reason.cannotLook(file: "the attached disks") }
    let volumes = all.flatMap { $0["Volumes"] as? [[String: Any]] ?? [] }
    for volume in volumes where (volume["Roles"] as? [String] ?? []).contains("Backup") {
      guard let id = volume["APFSVolumeUUID"] as? String, let device = volume["DeviceIdentifier"] as? String
      else { throw Reason.cannotLook(file: "an attached backup disk") }
      if state.cleanBackupDisks.contains(id) { continue }
      let name = volume["Name"] as? String ?? device
      guard let names = list(device) else {
        bad.append(name)
        continue
      }
      let closed = state.closedAt ?? .distantFuture
      if names.allSatisfy({ (day($0) ?? .distantPast) > closed.addingTimeInterval(27 * 3600) }) {
        clean.append(id)
      } else {
        bad.append(name)
      }
    }
    return (bad, clean)
  }

  private static func day(_ name: String) -> Date? {
    guard let at = name.range(of: #"\d{4}-\d\d-\d\d-\d{6}"#, options: .regularExpression) else { return nil }
    let form = DateFormatter()
    form.locale = Locale(identifier: "en_US_POSIX")
    form.timeZone = TimeZone(secondsFromGMT: 0)
    form.dateFormat = "yyyy-MM-dd-HHmmss"
    return form.date(from: String(name[at]))
  }
}
