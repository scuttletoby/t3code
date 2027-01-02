import Foundation

struct Ran {
  let status: Int32
  let out: Data
  let err: String
  var text: String { String(decoding: out, as: UTF8.self) }
}

/// Runs one of macOS's own tools by its full path, with nothing of the caller's environment.
@discardableResult
func run(_ tool: String, _ args: [String], input: Data? = nil) -> Ran {
  let process = Process(), out = Pipe(), err = Pipe()
  process.executableURL = URL(fileURLWithPath: tool)
  process.arguments = args
  process.environment = ["PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"]
  process.currentDirectoryURL = URL(fileURLWithPath: "/")
  process.standardOutput = out
  process.standardError = err
  let feed = Pipe()
  process.standardInput = input == nil ? FileHandle.nullDevice : feed
  do { try process.run() } catch { return Ran(status: -1, out: Data(), err: "\(error)") }
  if let input {
    try? feed.fileHandleForWriting.write(contentsOf: input)
    try? feed.fileHandleForWriting.close()
  }
  var said = Data()
  let reader = DispatchQueue(label: "stderr")
  let done = DispatchGroup()
  reader.async(group: done) { said = err.fileHandleForReading.readDataToEndOfFile() }
  let data = out.fileHandleForReading.readDataToEndOfFile()
  done.wait()
  process.waitUntilExit()
  return Ran(
    status: process.terminationStatus, out: data, err: String(decoding: said, as: UTF8.self))
}

func must(_ step: String, _ tool: String, _ args: [String]) throws {
  let ran = run(tool, args)
  if ran.status != 0 {
    throw Reason.stepFailed(
      step: "\(step): \((ran.text + ran.err).trimmingCharacters(in: .whitespacesAndNewlines))")
  }
}

func plist(_ ran: Ran) -> [String: Any]? {
  guard ran.status == 0 else { return nil }
  return (try? PropertyListSerialization.propertyList(from: ran.out, format: nil)) as? [String: Any]
}

func exists(_ path: String) -> Bool {
  var s = stat()
  return lstat(path, &s) == 0
}

/// Written whole or not at all: a cut never leaves half a file.
func write(_ data: Data, to path: String, mode: mode_t) throws {
  let new = path + ".new"
  unlink(new)
  let fd = open(new, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, mode)
  guard fd >= 0 else { throw Reason.stepFailed(step: "write \(path): \(String(cString: strerror(errno)))") }
  defer { close(fd) }
  let wrote = data.withUnsafeBytes { Darwin.write(fd, $0.baseAddress, $0.count) }
  guard wrote == data.count, fchown(fd, 0, 0) == 0, fchmod(fd, mode) == 0, fsync(fd) == 0,
    rename(new, path) == 0
  else { throw Reason.stepFailed(step: "write \(path): \(String(cString: strerror(errno)))") }
}

func sysctlText(_ name: String) -> String {
  var size = 0
  sysctlbyname(name, nil, &size, nil, 0)
  var bytes = [CChar](repeating: 0, count: max(size, 1))
  sysctlbyname(name, &bytes, &size, nil, 0)
  return String(cString: bytes)
}

func sysctlFlag(_ name: String) -> Bool {
  var value: Int32 = 0, size = MemoryLayout<Int32>.size
  return sysctlbyname(name, &value, &size, nil, 0) == 0 && value != 0
}
