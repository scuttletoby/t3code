import Foundation

/// The rights the Free-time account is refused, as macOS keeps them: one entry, read before all others.
enum Entry {
  /// read, write, execute, append, delete, delete child, attributes, rights, owner
  static let everything: UInt32 = 0x3ffe
  /// For a folder above a project: put nothing into it, take nothing out, change nothing of it.
  static let noChange: UInt32 = 1 << 2 | 1 << 5 | 1 << 6 | 1 << 4 | 1 << 8 | 1 << 12 | 1 << 13
  /// For the person's home folder: no names, no way through, no attributes.
  static let noWay: UInt32 = 1 << 1 | 1 << 3 | 1 << 7 | 1 << 9 | 1 << 11
  static let inherit = UInt32(KAUTH_ACE_FILE_INHERIT | KAUTH_ACE_DIRECTORY_INHERIT)
}

private let aceSize = MemoryLayout<kauth_ace>.size
private let headSize = 44  // magic, owner, group, entry count, flags
private let countAt = 36
private let noAcl = UInt32.max

func guidBytes(_ uid: uid_t) -> [UInt8]? {
  var id = [UInt8](repeating: 0, count: 16)
  return mbr_uid_to_uuid(uid, &id) == 0 ? id : nil
}

/// One file's rights list, as the kernel hands it out.
struct Rights {
  private var head: [UInt8]
  private var entries: [[UInt8]]

  init(_ raw: UnsafeRawPointer?, _ length: Int) {
    head = [UInt8](repeating: 0, count: headSize)
    entries = []
    guard let raw, length >= headSize else {
      head.replaceSubrange(0..<4, with: withUnsafeBytes(of: UInt32(KAUTH_FILESEC_MAGIC)) { Array($0) })
      return
    }
    head = Array(UnsafeRawBufferPointer(start: raw, count: headSize))
    let count = raw.loadUnaligned(fromByteOffset: countAt, as: UInt32.self)
    guard count != noAcl else { return }
    for i in 0..<Int(count) where headSize + (i + 1) * aceSize <= length {
      entries.append(
        Array(UnsafeRawBufferPointer(start: raw + headSize + i * aceSize, count: aceSize)))
    }
  }

  private static func word(_ ace: [UInt8], _ at: Int) -> UInt32 {
    ace.withUnsafeBytes { $0.loadUnaligned(fromByteOffset: at, as: UInt32.self) }
  }

  /// Our entry is there with all its rights, and nothing that lets anybody in is read before it.
  func refuses(_ guid: [UInt8], _ rights: UInt32, passedOn: Bool) -> Bool {
    for ace in entries {
      let flags = Self.word(ace, 16)
      if flags & UInt32(KAUTH_ACE_KINDMASK) == UInt32(KAUTH_ACE_PERMIT) { return false }
      let wanted = passedOn ? Entry.inherit : 0
      if ace.starts(with: guid), flags & UInt32(KAUTH_ACE_KINDMASK) == UInt32(KAUTH_ACE_DENY),
        Self.word(ace, 20) & rights == rights, flags & wanted == wanted,
        flags & UInt32(KAUTH_ACE_LIMIT_INHERIT | KAUTH_ACE_ONLY_INHERIT) == 0
      {
        return true
      }
    }
    return false
  }

  func names(_ guids: [[UInt8]]) -> Bool { entries.contains { ace in guids.contains { ace.starts(with: $0) } } }

  mutating func refuse(_ guid: [UInt8], _ rights: UInt32, passedOn: Bool, forget: [[UInt8]]) {
    drop(forget + [guid])
    var ace = guid
    let flags = UInt32(KAUTH_ACE_DENY) | (passedOn ? Entry.inherit : 0)
    withUnsafeBytes(of: flags) { ace.append(contentsOf: $0) }
    withUnsafeBytes(of: rights) { ace.append(contentsOf: $0) }
    entries.insert(ace, at: 0)
  }

  mutating func drop(_ guids: [[UInt8]]) {
    entries.removeAll { ace in guids.contains { ace.starts(with: $0) } }
  }

  /// The buffer setattrlist wants: where the list starts, how long it is, the list.
  var buffer: [UInt8] {
    var list = head
    let count = entries.isEmpty ? noAcl : UInt32(entries.count)
    list.replaceSubrange(countAt..<countAt + 4, with: withUnsafeBytes(of: count) { Array($0) })
    for ace in entries { list.append(contentsOf: ace) }
    var out: [UInt8] = []
    withUnsafeBytes(of: Int32(8)) { out.append(contentsOf: $0) }
    withUnsafeBytes(of: UInt32(list.count)) { out.append(contentsOf: $0) }
    return out + list
  }
}

struct Item {
  let name: UnsafePointer<CChar>
  let type: UInt32
  let device: dev_t
  let owner: uid_t
  let flags: UInt32
  let file: UInt64
  let rights: Rights
  let mounted: Bool
  var isFolder: Bool { type == UInt32(VDIR.rawValue) }
}

private let wanted: attrlist = {
  var list = attrlist()
  list.bitmapcount = UInt16(ATTR_BIT_MAP_COUNT)
  list.commonattr =
    ATTR_CMN_RETURNED_ATTRS | UInt32(ATTR_CMN_NAME) | UInt32(ATTR_CMN_DEVID)
    | UInt32(ATTR_CMN_OBJTYPE) | UInt32(ATTR_CMN_OWNERID) | UInt32(ATTR_CMN_FLAGS)
    | UInt32(ATTR_CMN_EXTENDED_SECURITY) | UInt32(ATTR_CMN_FILEID)
  list.dirattr = UInt32(ATTR_DIR_MOUNTSTATUS)
  return list
}()

/// One record of getattrlistbulk or fgetattrlist. `nil` when a part we need is missing.
private func item(_ record: UnsafeRawPointer, bulk: Bool) -> Item? {
  var at = record + 4
  func take<T>(_ type: T.Type) -> T {
    defer { at += MemoryLayout<T>.size }
    return at.loadUnaligned(as: type)
  }
  let got = take(attribute_set_t.self)
  func has(_ bit: Int32) -> Bool { got.commonattr & UInt32(bitPattern: bit) != 0 }
  if bulk, has(ATTR_CMN_ERROR), take(UInt32.self) != 0 { return nil }
  guard has(ATTR_CMN_NAME), has(ATTR_CMN_DEVID), has(ATTR_CMN_OBJTYPE), has(ATTR_CMN_OWNERID),
    has(ATTR_CMN_FLAGS), has(ATTR_CMN_FILEID)
  else { return nil }
  let nameAt = at
  let name = take(attrreference_t.self)
  let device = take(dev_t.self)
  let type = take(UInt32.self)
  let owner = take(uid_t.self)
  let flags = take(UInt32.self)
  var rights = Rights(nil, 0)
  if has(ATTR_CMN_EXTENDED_SECURITY) {
    let listAt = at
    let list = take(attrreference_t.self)
    rights = Rights(
      list.attr_length == 0 ? nil : listAt + Int(list.attr_dataoffset), Int(list.attr_length))
  }
  let file = take(UInt64.self)
  let mounted = got.dirattr & UInt32(ATTR_DIR_MOUNTSTATUS) != 0 && take(UInt32.self) != 0
  return Item(
    name: (nameAt + Int(name.attr_dataoffset)).assumingMemoryBound(to: CChar.self), type: type,
    device: device, owner: owner, flags: flags, file: file, rights: rights, mounted: mounted)
}

func look(_ fd: Int32) -> Item? {
  var list = wanted
  let size = 16384
  // The name points into these bytes: a caller of `look` has the path and must not read it.
  let bytes = UnsafeMutableRawPointer.allocate(byteCount: size, alignment: 8)
  defer { bytes.deallocate() }
  guard fgetattrlist(fd, &list, bytes, size, 0) == 0 else { return nil }
  return item(bytes, bulk: false)
}

private var aclOnly: attrlist = {
  var list = attrlist()
  list.bitmapcount = UInt16(ATTR_BIT_MAP_COUNT)
  list.commonattr = UInt32(ATTR_CMN_EXTENDED_SECURITY)
  return list
}()

func set(_ rights: Rights, on fd: Int32) -> Bool {
  var bytes = rights.buffer
  return fsetattrlist(fd, &aclOnly, &bytes, bytes.count, 0) == 0
}

private let locks = UInt32(UF_IMMUTABLE | UF_APPEND) | UInt32(SF_IMMUTABLE | SF_APPEND)

private func setFlags(_ flags: UInt32, _ folder: Int32, _ name: UnsafePointer<CChar>) -> Bool {
  var list = attrlist(), value = flags
  list.bitmapcount = UInt16(ATTR_BIT_MAP_COUNT)
  list.commonattr = UInt32(ATTR_CMN_FLAGS)
  return setattrlistat(folder, name, &list, &value, 4, UInt32(FSOPT_NOFOLLOW)) == 0
}

/// Changes one entry of `folder` by its name there, never through a link somebody puts in its place.
/// A file locked in Finder refuses that, also to root: unlocked for this one change only.
private func change(
  _ item: Item, in folder: Int32, rights: Rights?, owner: uid_t?
) -> Bool {
  let locked = item.flags & locks != 0
  if locked, !setFlags(item.flags & ~locks, folder, item.name) { return false }
  defer { if locked { _ = setFlags(item.flags, folder, item.name) } }
  if let owner, fchownat(folder, item.name, owner, gid_t.max, AT_SYMLINK_NOFOLLOW) != 0 { return false }
  guard let rights else { return true }
  var bytes = rights.buffer
  return setattrlistat(folder, item.name, &aclOnly, &bytes, bytes.count, UInt32(FSOPT_NOFOLLOW)) == 0
}

struct Walked {
  var files = 0
  var changed = 0
  /// Entries that are still open, foreign disks inside the folder, and places macOS did not show.
  var open: [String] = []
  var unseen: [String] = []
  var disks: [String] = []
  var theirs: [String] = []
  var firstFile: String?
  var clean: Bool { open.isEmpty && unseen.isEmpty && disks.isEmpty && theirs.isEmpty }
}

enum Work {
  /// Only looks.
  case look
  /// Every entry refuses the account; what belongs to it, or to nobody, becomes the person's.
  case close(person: uid_t)
  /// Takes our entries away and nothing else.
  case reopen
  /// Hands over what the account made, and nothing it only linked to.
  case handOver(person: uid_t)
}

/// Goes through everything in the folder `top`, on its own disk, by open folders and never by a path.
func walk(
  _ top: Int32, _ path: String, _ work: Work, free: uid_t, guid: [UInt8], earlier: [[UInt8]]
) -> Walked {
  var result = Walked()
  let size = 1 << 18
  let bytes = UnsafeMutableRawPointer.allocate(byteCount: size, alignment: 8)
  defer { bytes.deallocate() }
  var own = stat()
  guard fstat(top, &own) == 0 else {
    result.unseen.append(path)
    return result
  }

  func visit(_ item: Item, _ folder: Int32, _ here: () -> String) {
    result.files += 1
    let link = item.type == UInt32(VLNK.rawValue)
    switch work {
    case .look, .close:
      // A disk attached without owners stores "nobody"; an owner can always change a file's rights.
      let theirs = item.owner == free || item.owner == 99
      let shut = link || item.rights.refuses(guid, Entry.everything, passedOn: item.isFolder)
      if result.firstFile == nil, item.type == UInt32(VREG.rawValue) { result.firstFile = here() }
      if !theirs && shut { return }
      if case .close(let person) = work {
        var rights = item.rights
        rights.refuse(guid, Entry.everything, passedOn: item.isFolder, forget: earlier)
        if change(item, in: folder, rights: shut ? nil : rights, owner: theirs ? person : nil) {
          result.changed += 1
          return
        }
      }
      if theirs { result.theirs.append(here()) } else { result.open.append(here()) }
    case .reopen:
      if link || !item.rights.names(earlier + [guid]) { return }
      var rights = item.rights
      rights.drop(earlier + [guid])
      if change(item, in: folder, rights: rights, owner: nil) {
        result.changed += 1
      } else {
        result.open.append(here())
      }
    case .handOver(let person):
      if item.owner != free { return }
      if change(item, in: folder, rights: nil, owner: person) {
        result.changed += 1
      } else {
        result.theirs.append(here())
      }
    }
  }

  func enter(_ folder: Int32, _ here: String) {
    var below: [String] = []
    while true {
      var list = wanted
      let count = getattrlistbulk(folder, &list, bytes, size, 0)
      if count == 0 { break }
      guard count > 0 else {
        result.unseen.append(here)
        return
      }
      var at = UnsafeRawPointer(bytes)
      for _ in 0..<count {
        let length = Int(at.loadUnaligned(as: UInt32.self))
        defer { at += length }
        guard let item = item(at, bulk: true) else {
          result.unseen.append(here)
          continue
        }
        let name = String(cString: item.name)
        if item.mounted || item.device != own.st_dev {
          result.disks.append("\(here)/\(name)")
          continue
        }
        visit(item, folder) { "\(here)/\(name)" }
        if item.isFolder { below.append(name) }
      }
    }
    for name in below {
      let fd = openat(folder, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
      if fd < 0 {
        // Gone meanwhile is no hole; refused is one.
        if errno != ENOENT { result.unseen.append("\(here)/\(name)") }
        continue
      }
      enter(fd, "\(here)/\(name)")
      close(fd)
    }
  }
  enter(top, path)
  return result
}
