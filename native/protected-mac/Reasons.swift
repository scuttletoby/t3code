import Foundation

/// Why this Mac does not count as protected. Key, blanks and sentence are those of PROTECTED_REASONS
/// in packages/contracts/src/forkProtectedProjects.ts; the ones after the blank line only a Mac has.
enum Reason: Error {
  case systemNotProven(system: String)
  case versionNotProven(system: String, tested: String)
  case processorRefused(computer: String)
  case systemTooOld(system: String)
  case driveCannotHold(drive: String, format: String)
  case folderNotLocal(place: String)
  case tooManyRights(group: String)
  case companyPolicy(company: String)
  case setupNotFinished
  case fileOpen(file: String)
  case stopNotConfirmed
  case recordUnreadable
  case recordOtherCheck
  case otherAccount
  case folderMissing(folder: String)
  case folderChanged(folder: String)

  case folderTooWide(folder: String)
  case folderNotYours(folder: String)
  case accountTaken(name: String)
  case backupDisk(disk: String)
  case restorePoints
  case cannotLook(file: String)
  case cannotClose(file: String)
  case stepFailed(step: String)

  var parts: (key: String, blanks: [String: String], text: String) {
    switch self {
    case .systemNotProven(let system):
      return ("system-not-proven", ["system": system], "T3 has not been tested on \(system) yet.")
    case .versionNotProven(let system, let tested):
      return (
        "version-not-proven", ["system": system, "tested": tested],
        "This computer now runs \(system). T3 has only been tested up to \(tested)."
      )
    case .processorRefused(let computer):
      return ("processor-refused", ["computer": computer], "T3 cannot run Free time on \(computer).")
    case .systemTooOld(let system):
      return ("system-too-old", ["system": system], "T3 can protect projects only from \(system) on.")
    case .driveCannotHold(let drive, let format):
      return (
        "drive-cannot-hold", ["drive": drive, "format": format, "formats": "APFS"],
        "The drive \(drive) (\(format)) cannot keep other accounts out. Move the project to a drive with APFS."
      )
    case .folderNotLocal(let place):
      return (
        "folder-not-local", ["place": place],
        "This folder is on \(place). T3 cannot see who else can open it."
      )
    case .tooManyRights(let group):
      return (
        "too-many-rights", ["group": group], "The Free-time account has too many rights (\(group))."
      )
    case .companyPolicy(let company):
      return (
        "company-policy", ["company": company], "\(company) manages T3 on this computer. Ask them."
      )
    case .setupNotFinished: return ("setup-not-finished", [:], "Setup was not finished.")
    case .fileOpen(let file):
      return ("file-open", ["file": file], "Free time can read \(file).")
    case .stopNotConfirmed:
      return ("stop-not-confirmed", [:], "T3 could not stop Free time. Restart the computer.")
    case .recordUnreadable:
      return ("record-unreadable", [:], "T3 cannot read the record of protected projects.")
    case .recordOtherCheck:
      return ("record-other-check", [:], "The protection was set up by another version of T3.")
    case .otherAccount:
      return (
        "other-account", [:], "T3 runs in another account than the one that set up the protection."
      )
    case .folderMissing(let folder):
      return (
        "folder-missing", ["folder": folder], "T3 cannot find the protected folder \(folder)."
      )
    case .folderChanged(let folder):
      return (
        "folder-changed", ["folder": folder],
        "The folder \(folder) is not the one that was protected. It was moved or replaced."
      )
    case .folderTooWide(let folder):
      return (
        "folder-too-wide", ["folder": folder],
        "\(folder) holds more than one project. Pick the project's own folder."
      )
    case .folderNotYours(let folder):
      return (
        "folder-not-yours", ["folder": folder],
        "The folder \(folder) belongs to another account on this Mac."
      )
    case .accountTaken(let name):
      return (
        "account-taken", ["name": name],
        "\(name) is already there and T3 did not make it. Remove it, then set up again."
      )
    case .backupDisk(let disk):
      return (
        "backup-disk", ["disk": disk],
        "The backup disk \(disk) can hold copies from before the protection. Detach it, or delete its older backups."
      )
    case .restorePoints:
      return (
        "restore-points", [:],
        "Setup removes this Mac's local restore points, and every repair removes them again, because they keep old, open copies. Backups on other disks stay."
      )
    case .cannotLook(let file):
      return ("cannot-look", ["file": file], "macOS does not let T3 look at \(file).")
    case .cannotClose(let file):
      return ("cannot-close", ["file": file], "T3 could not close \(file) to Free time.")
    case .stepFailed(let step):
      return ("step-failed", ["step": step], "A step did not work: \(step).")
    }
  }
}
