import Foundation

/// Everything of T3's on this Mac that only an administrator can change.
enum Place {
  static let support = "/Library/Application Support/T3Code"
  /// The record T3 reads at each start (managedPolicyPath in packages/shared/src/managedPolicyFile.ts).
  static let record = support + "/policy.json"
  static let base = support + "/protected"
  static let state = base + "/state.json"
  static let program = base + "/t3-protected"
  static let lock = base + "/lock"
  static let stops = base + "/stops"
  static let buttons = base + "/run"
  static let jobs = "/Library/LaunchDaemons"
  static let companyProfile = "/Library/Managed Preferences/com.t3tools.t3code.plist"
}

/// What of the record the administrator's yes was for (ProtectedProjectEntry without its numbers).
struct Request: Codable {
  struct Login: Codable {
    var base: String
    var workspaceId: String?
  }
  struct Account: Codable {
    var instanceId: String
    var driver: String
    var login: Login?
  }
  struct Project: Codable {
    var folder: String
    var account: Account
    var linkedFolders: [String]?
  }
  /// Short name of the account whose T3 opens the protected projects.
  var person: String
  var projects: [Project]
  /// Closed until now and not in `projects` any more: opened again. Never a silent change.
  var reopen: [String]?
  /// What Free time runs, from its home folder. Without it nothing is started.
  var freeTime: [String]?
  /// The yes to losing local restore points.
  var removeRestorePoints: Bool?
}

struct FolderNumber: Codable, Equatable {
  var volume: String
  var file: String
}

struct ClosedFolder: Codable {
  var path: String
  var number: FolderNumber
  var mode: UInt16
}

/// A folder above, or the home folder, that carries our entry. Kept by number too: it can be renamed.
struct Marked: Codable, Equatable {
  var path: String
  var number: FolderNumber
}

struct FreeAccount: Codable, Equatable {
  var uid: uid_t
  var guid: String
  var bytes: [UInt8] {
    let u = UUID(uuidString: guid)!.uuid
    return withUnsafeBytes(of: u) { Array($0) }
  }
}

struct State: Codable {
  enum Phase: String, Codable { case settingUp, protected, undoing }
  var check = 1
  var phase = Phase.settingUp
  var person: String
  var personId: uid_t
  var free: FreeAccount?
  var earlier: [FreeAccount] = []
  var folders: [ClosedFolder] = []
  var above: [Marked] = []
  var home: Marked?
  var projects: [Request.Project]
  var freeTime: [String]?
  /// The lists of accounts without timed jobs that T3 made, to be removed with it.
  var madeDeny: [String] = []
  /// Restore points that were there when the folders had just been closed.
  var oldCopies: [String] = []
  /// Since when nothing could be read, and the backup disks seen without an older backup since then.
  var closedAt: Date?
  var cleanBackupDisks: [String] = []

  static func load() throws -> State? {
    guard exists(Place.state) else { return nil }
    guard let data = FileManager.default.contents(atPath: Place.state),
      let state = try? JSONDecoder().decode(State.self, from: data)
    else { throw Reason.recordUnreadable }
    return state
  }
  func save() throws {
    try write(try JSONEncoder().encode(self), to: Place.state, mode: 0o600)
  }
  var forget: [[UInt8]] { earlier.map(\.bytes) }
}

/// The policy file T3 reads. Anything else in it is a company's own.
enum Record {
  static let organization = "T3 Code protected projects"

  static func make(_ state: State) throws -> Data {
    guard let free = state.free else { throw Reason.setupNotFinished }
    let number = { (path: String) -> [String: Any] in
      guard let f = state.folders.first(where: { $0.path == path }) else { throw Reason.setupNotFinished }
      return ["path": f.path, "number": ["volume": f.number.volume, "file": f.number.file]]
    }
    var accounts: [String: Any] = ["person": "\(state.personId)", "freeTime": "\(free.uid)"]
    if !state.earlier.isEmpty { accounts["earlierFreeTime"] = state.earlier.map { "\($0.uid)" } }
    let projects = try state.projects.map { project -> [String: Any] in
      var account: [String: Any] = [
        "instanceId": project.account.instanceId, "driver": project.account.driver,
      ]
      if let login = project.account.login {
        var out = ["base": login.base]
        out["workspaceId"] = login.workspaceId
        account["login"] = out
      }
      var entry: [String: Any] = ["folder": try number(project.folder), "account": account]
      if let linked = project.linkedFolders, !linked.isEmpty {
        entry["linkedFolders"] = try linked.map(number)
      }
      return entry
    }
    return try JSONSerialization.data(
      withJSONObject: [
        "schemaVersion": 1, "organization": organization,
        "protectedProjects": [
          "version": 1, "checkVersion": state.check, "host": "mac", "accounts": accounts,
          "projects": projects,
        ],
      ], options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
  }

  /// Refuses a policy T3 did not write, whoever wrote it.
  static func refuseCompany() throws {
    if exists(Place.companyProfile) {
      let file = NSDictionary(contentsOfFile: Place.companyProfile)
      throw Reason.companyPolicy(company: file?["organization"] as? String ?? "A company profile")
    }
    guard exists(Place.record) else { return }
    guard let data = FileManager.default.contents(atPath: Place.record),
      let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
    else { throw Reason.recordUnreadable }
    let name = json["organization"] as? String
    if name != organization
      || !Set(json.keys).isSubset(of: ["schemaVersion", "organization", "protectedProjects"])
    {
      throw Reason.companyPolicy(company: name ?? "Somebody else")
    }
  }
}
