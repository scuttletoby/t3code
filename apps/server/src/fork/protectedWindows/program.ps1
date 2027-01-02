# T3 Code, protected projects: the Windows part. One program for a Windows PC and for Windows Server without a window.
#
#   setup    closes the folders, makes the Free-time account, its tasks and the record. Administrator. Run again to repair or add.
#   check    is it closed right now? No administrator, changes nothing.
#   repair   writes the folders' rights again. No administrator.
#   stop     ends everything of Free time and keeps it from starting. No administrator.
#   allow    lets Free time start again, and waits until it can. No administrator.
#   undo     takes everything back. Administrator.
#
# By hand, in Windows PowerShell as administrator:  powershell -ExecutionPolicy Bypass -File <this file> -Action setup -InputFile wanted.json
# It answers with one line of JSON; the steps go to the error output. What the input and the answer hold: ../protectedWindows.ts
#
# Order of setup: what it is about to do is noted first (state.json), the record comes last. So a setup that stopped half-way
# never looks finished, and the next one, or undo, knows everything that was touched.
param(
  [Parameter(Mandatory = $true)]
  [ValidateSet('setup', 'check', 'repair', 'stop', 'allow', 'undo', 'task-stop', 'task-allow', 'task-test')]
  [string]$Action,
  [string]$InputFile = '',
  [string]$InputText = '',
  # Where an answer is left for a caller that cannot read this window: a name inside T3's own folder.
  [string]$Reply = '',
  # A number that comes back with the answer of a task, so that an old answer is never taken for a new one.
  [string]$Code = ''
)
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
# Modules come from Windows only: in an administrator's window a folder of the person must not be looked at.
$env:PSModulePath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\Modules"
if ($PSVersionTable.PSEdition -eq 'Core' -or -not [Environment]::Is64BitProcess) { throw 'Start this with the 64-bit Windows PowerShell 5.1 of Windows.' }

# Not ProgramData, where a user can make the folder first and own it (managedPolicyFile.ts).
$Root = 'C:\Program Files\T3Code'; $Record = "$Root\policy.json"; $Dir = "$Root\protected"; $StateFile = "$Dir\state.json"
$Organization = 'T3 Code protected projects'; $CheckVersion = 1
$AccountName = 't3-free-time'; $AccountText = 'T3 Code: agents of projects that are not protected'
$Tasks = '\T3Code\'; $TaskRun = 'Free time'; $TaskTest = 'Free time test'; $TaskStop = 'Free time stop'; $TaskAllow = 'Free time allow'
$PowerShell = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$Denied = 'SeDenyInteractiveLogonRight', 'SeDenyRemoteInteractiveLogonRight', 'SeDenyNetworkLogonRight'
$SignInList = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\SpecialAccounts\UserList'

function Step([string]$Name) { [Console]::Error.WriteLine("step $Name") }
# A refusal a person reads: a key of PROTECTED_REASONS with its blanks. `detail` is for the log.
function Refuse([string]$Key, [hashtable]$Blanks = @{}, [string]$Detail = '') {
  $script:Refusal = [ordered]@{ key = $Key }; if ($Blanks.Count) { $script:Refusal.blanks = $Blanks }
  $script:Detail = $Detail; throw 'refused'
}
# A refusal with a sentence of its own: this folder or this input cannot be used.
function Impossible([string]$Text) { $script:NotPossible = $Text; throw 'refused' }
function ToJson($Value) {
  [regex]::Replace((ConvertTo-Json $Value -Depth 12 -Compress), '[^\x20-\x7e]', { param($m) '\u{0:x4}' -f [int][char]$m.Value })
}
# In full or not at all, also when the computer stops now.
function WriteWhole([string]$File, [string]$Text) {
  $bytes = (New-Object Text.UTF8Encoding $false).GetBytes($Text)
  $s = New-Object IO.FileStream "$File.new", 'Create'; try { $s.Write($bytes, 0, $bytes.Length); $s.Flush($true) } finally { $s.Dispose() }
  for ($i = 0; ; $i++) {
    # Somebody may be reading it at this moment.
    try { if (Test-Path -LiteralPath $File) { [IO.File]::Replace("$File.new", $File, [NullString]::Value) } else { [IO.File]::Move("$File.new", $File) }; break }
    catch { if ($i -ge 40) { throw }; Start-Sleep -Milliseconds 50 }
  }
}
function IsAdministrator { ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.SecurityIdentifier]'S-1-5-32-544') }
function MySid { [Security.Principal.WindowsIdentity]::GetCurrent().User.Value }
function NameOf([string]$Sid) { try { ([Security.Principal.SecurityIdentifier]$Sid).Translate([Security.Principal.NTAccount]).Value } catch { $null } }

$NativeSource = @'
using System; using System.Collections.Generic; using System.IO; using System.Runtime.InteropServices;
using System.Security.AccessControl; using System.Security.Principal; using System.Text;

public static class T3Native {
  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode, Pack = 4)] struct FindData {
    public uint Attributes; public long Created, Accessed, Written; public uint SizeHigh, SizeLow, Tag, Reserved;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string Name;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 14)] public string Short;
  }
  [StructLayout(LayoutKind.Sequential)] struct HandleInfo {
    public uint Attributes; public uint C1, C2, A1, A2, W1, W2; public uint Volume, SizeHigh, SizeLow, Links, IndexHigh, IndexLow;
  }
  [StructLayout(LayoutKind.Sequential)] struct TagInfo { public uint Attributes, Tag; }
  [StructLayout(LayoutKind.Sequential)] struct LsaText { public ushort Length, Max; public IntPtr Buffer; }
  [StructLayout(LayoutKind.Sequential)] struct LsaObject { public int Length; public IntPtr Root, Name; public int Attributes; public IntPtr Sd, Qos; }
  [StructLayout(LayoutKind.Sequential)] struct Session { public int Id; public IntPtr Station; public int State; }

  [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)] static extern IntPtr CreateFileW(string f, uint access, uint share, IntPtr sa, uint mode, uint flags, IntPtr t);
  [DllImport("kernel32")] static extern bool CloseHandle(IntPtr h);
  [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)] static extern IntPtr FindFirstFileExW(string f, int level, out FindData d, int op, IntPtr filter, int flags);
  [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool FindNextFileW(IntPtr h, out FindData d);
  [DllImport("kernel32")] static extern bool FindClose(IntPtr h);
  [DllImport("kernel32", SetLastError = true)] static extern bool GetFileInformationByHandle(IntPtr h, out HandleInfo i);
  [DllImport("kernel32", SetLastError = true)] static extern bool GetFileInformationByHandleEx(IntPtr h, int kind, out TagInfo i, int size);
  [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)] static extern int GetFinalPathNameByHandleW(IntPtr h, StringBuilder b, int size, int flags);
  [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool GetVolumeInformationByHandleW(IntPtr h, IntPtr name, int n, IntPtr serial, IntPtr len, IntPtr flags, StringBuilder fs, int size);
  [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool GetVolumePathNameW(string f, StringBuilder b, int size);
  [DllImport("kernel32", CharSet = CharSet.Unicode)] static extern int GetDriveTypeW(string root);
  [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool CopyFileW(string from, string to, bool mustBeNew);
  [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool MoveFileExW(string from, string to, int flags);
  [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool DeleteFileW(string f);
  [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool SetFileAttributesW(string f, uint a);
  [DllImport("kernel32")] static extern IntPtr GetCurrentProcess();
  [DllImport("advapi32", SetLastError = true)] static extern bool GetKernelObjectSecurity(IntPtr h, int info, byte[] sd, int size, out int need);
  [DllImport("advapi32", SetLastError = true)] static extern bool SetKernelObjectSecurity(IntPtr h, int info, byte[] sd);
  [DllImport("advapi32", CharSet = CharSet.Unicode)] static extern int SetNamedSecurityInfoW(string name, int type, int info, IntPtr owner, IntPtr group, byte[] dacl, IntPtr sacl);
  [DllImport("advapi32", SetLastError = true)] static extern bool OpenProcessToken(IntPtr p, int access, out IntPtr t);
  [DllImport("advapi32", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool LookupPrivilegeValueW(string s, string n, out long luid);
  [DllImport("advapi32", SetLastError = true)] static extern bool AdjustTokenPrivileges(IntPtr t, bool all, byte[] p, int n, IntPtr a, IntPtr b);
  [DllImport("advapi32")] static extern uint LsaOpenPolicy(IntPtr sys, ref LsaObject a, int access, out IntPtr h);
  [DllImport("advapi32")] static extern uint LsaAddAccountRights(IntPtr h, byte[] sid, LsaText[] r, int n);
  [DllImport("advapi32")] static extern uint LsaRemoveAccountRights(IntPtr h, byte[] sid, bool all, LsaText[] r, int n);
  [DllImport("advapi32")] static extern uint LsaClose(IntPtr h);
  [DllImport("netapi32", CharSet = CharSet.Unicode)] static extern int NetUserGetLocalGroups(string s, string user, int level, int flags, out IntPtr b, int max, out int n, out int total);
  [DllImport("netapi32", CharSet = CharSet.Unicode)] static extern int NetLocalGroupGetMembers(string s, string group, int level, out IntPtr b, int max, out int n, out int total, IntPtr resume);
  [DllImport("netapi32", CharSet = CharSet.Unicode)] static extern int NetGetJoinInformation(string s, out IntPtr name, out int status);
  [DllImport("netapi32")] static extern int NetApiBufferFree(IntPtr b);
  [DllImport("wtsapi32")] static extern bool WTSEnumerateSessionsW(IntPtr s, int r, int v, out IntPtr b, out int n);
  [DllImport("wtsapi32", CharSet = CharSet.Unicode)] static extern bool WTSQuerySessionInformationW(IntPtr s, int id, int kind, out IntPtr b, out int n);
  [DllImport("wtsapi32")] static extern void WTSFreeMemory(IntPtr b);

  const uint ShareAll = 7, OpenExisting = 3, Backup = 0x02000000, NoFollow = 0x00200000;
  const uint ReadControl = 0x20000, WriteDac = 0x40000, WriteOwner = 0x80000, ReadAttributes = 0x80;
  const int Owner = 1, Dacl = 4, TakeFromAbove = 0x20000000, TakeNothing = unchecked((int)0x80000000);
  static readonly IntPtr Bad = new IntPtr(-1);
  const string Sy = "S-1-5-18", Ba = "S-1-5-32-544";
  // Groups every local account is in, whatever anybody does.
  static readonly string[] Everybody = { "S-1-1-0", "S-1-2-0", "S-1-5-2", "S-1-5-3", "S-1-5-4", "S-1-5-7", "S-1-5-11", "S-1-5-15", "S-1-5-113", "S-1-5-32-545", "S-1-5-32-546", "S-1-3-4" };

  // Names longer than 260 letters are ordinary in a project, and only this form opens them.
  static string Long(string p) { return p.StartsWith(@"\\") ? p : @"\\?\" + p; }
  static string Short(string p) { return p.StartsWith(@"\\?\UNC\") ? @"\\" + p.Substring(8) : p.StartsWith(@"\\?\") ? p.Substring(4) : p; }
  static string In(string dir, string name) { return dir.EndsWith("\\") ? dir + name : dir + "\\" + name; }
  public static bool Inside(string path, string root) {
    return path.Equals(root, StringComparison.OrdinalIgnoreCase) || path.StartsWith(root.EndsWith("\\") ? root : root + "\\", StringComparison.OrdinalIgnoreCase);
  }
  static IntPtr Open(string p, uint access, bool follow) { return CreateFileW(Long(p), access, ShareAll, IntPtr.Zero, OpenExisting, Backup | (follow ? 0 : NoFollow), IntPtr.Zero); }
  static string Final(IntPtr h) {
    var b = new StringBuilder(1024); int n = GetFinalPathNameByHandleW(h, b, b.Capacity, 0);
    if (n > b.Capacity) { b = new StringBuilder(n + 1); n = GetFinalPathNameByHandleW(h, b, b.Capacity, 0); }
    return n == 0 ? null : Short(b.ToString());
  }

  /// The real path, without a link or a made-up drive letter in it. Null: not there, or not to be opened.
  public static string RealPath(string p) { var h = Open(p, 0, true); if (h == Bad) return null; try { return Final(h); } finally { CloseHandle(h); } }

  /// Volume number, file number, file system, drive kind (2 removable, 3 fixed, 4 network), "dir" or "file".
  public static string[] Facts(string p) {
    var h = Open(p, 0, true); if (h == Bad) return null;
    try {
      HandleInfo i; if (!GetFileInformationByHandle(h, out i)) return null;
      var fs = new StringBuilder(64); GetVolumeInformationByHandleW(h, IntPtr.Zero, 0, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, fs, 64);
      var root = new StringBuilder(1024); GetVolumePathNameW(p, root, root.Capacity);
      return new[] { i.Volume.ToString("x8"), (((ulong)i.IndexHigh << 32) | i.IndexLow).ToString("x16"), fs.ToString(), GetDriveTypeW(root.ToString()).ToString(), (i.Attributes & 16) != 0 ? "dir" : "file", root.ToString() };
    } finally { CloseHandle(h); }
  }

  static RawSecurityDescriptor Read(IntPtr h) {
    var b = new byte[1024]; int need;
    if (!GetKernelObjectSecurity(h, Owner | Dacl, b, b.Length, out need)) {
      if (need <= b.Length) return null;
      b = new byte[need]; if (!GetKernelObjectSecurity(h, Owner | Dacl, b, b.Length, out need)) return null;
    }
    return new RawSecurityDescriptor(b, 0);
  }
  static RawSecurityDescriptor Read(string p) { var h = Open(p, ReadControl, false); if (h == Bad) return null; try { return Read(h); } finally { CloseHandle(h); } }

  /// Written through an open file whose real name was looked at, so nobody can slip a link in between.
  /// Nothing is passed on below by Windows itself.
  static bool Write(string p, RawSecurityDescriptor sd, bool owner) {
    var h = Open(p, WriteDac | ReadControl | ReadAttributes | (owner ? WriteOwner : 0), false); if (h == Bad) return false;
    try {
      TagInfo t; if (!GetFileInformationByHandleEx(h, 9, out t, 8) || ((t.Attributes & 0x400) != 0 && (t.Tag & 0x20000000) != 0)) return false;
      if (!string.Equals(Final(h), p, StringComparison.OrdinalIgnoreCase)) return false;
      // Windows drops the mark "inherited from above" unless it is asked for in the same call.
      var f = sd.ControlFlags; if ((f & ControlFlags.DiscretionaryAclAutoInherited) != 0) sd.SetFlags(f | ControlFlags.DiscretionaryAclAutoInheritRequired);
      var b = new byte[sd.BinaryLength]; sd.GetBinaryForm(b, 0);
      int info = Dacl | ((f & ControlFlags.DiscretionaryAclProtected) != 0 ? TakeNothing : TakeFromAbove);
      return SetKernelObjectSecurity(h, info | (owner ? Owner : 0), b);
    } finally { CloseHandle(h); }
  }

  /// Everything below a folder, the folder first and each folder before what is in it. Links are handed out, never followed.
  sealed class Entry { public string Path; public bool Dir, Link, Unreadable; }
  static IEnumerable<Entry> Walk(string root) {
    var todo = new Stack<string>(); todo.Push(root); yield return new Entry { Path = root, Dir = true };
    while (todo.Count > 0) {
      var dir = todo.Pop(); FindData d; var h = FindFirstFileExW(Long(In(dir, "*")), 1, out d, 0, IntPtr.Zero, 2);
      if (h == Bad) { int e = Marshal.GetLastWin32Error(); if (e != 2 && e != 3 && e != 18) yield return new Entry { Path = dir, Dir = true, Unreadable = true }; continue; }
      bool more = true;
      try {
        while (more) {
          if (d.Name != "." && d.Name != "..") {
            bool link = (d.Attributes & 0x400) != 0 && (d.Tag & 0x20000000) != 0, isDir = (d.Attributes & 16) != 0; var p = In(dir, d.Name);
            yield return new Entry { Path = p, Dir = isDir, Link = link };
            if (isDir && !link) todo.Push(p);
          }
          more = FindNextFileW(h, out d);
        }
      } finally { FindClose(h); }
    }
  }

  static bool Lets(RawSecurityDescriptor sd, HashSet<string> allowed, HashSet<string> others) {
    // An owner may always write new rights, whatever the list says.
    if (sd.Owner == null || others.Contains(sd.Owner.Value)) return true;
    if (sd.DiscretionaryAcl == null) return true;
    foreach (GenericAce a in sd.DiscretionaryAcl) {
      var q = a as QualifiedAce; if (q == null) return true;
      // S-1-15-...: packaged apps. Such a line adds nothing to an account that the other lines keep out.
      var who = q.SecurityIdentifier.Value; if (q.AceQualifier == AceQualifier.AccessAllowed && !allowed.Contains(who) && !who.StartsWith("S-1-15-")) return true;
    }
    return false;
  }
  static HashSet<string> Allowed(string person) { return new HashSet<string> { person, Sy, Ba }; }
  static HashSet<string> Others(string[] free) { var s = new HashSet<string>(Everybody); foreach (var f in free) s.Add(f); return s; }
  /// The program folders belong to Windows' own installer account.
  public static bool OnlyAdministratorsWrite(string p) {
    var sd = Read(p); if (sd == null || sd.DiscretionaryAcl == null || sd.Owner == null) return false;
    var ok = new HashSet<string> { Sy, Ba, "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464" };
    if (!ok.Contains(sd.Owner.Value)) return false;
    foreach (GenericAce a in sd.DiscretionaryAcl) {
      var q = a as QualifiedAce; if (q == null) return false;
      if (q.AceQualifier != AceQualifier.AccessAllowed || ok.Contains(q.SecurityIdentifier.Value) || (q.AceFlags & AceFlags.InheritOnly) != 0) continue;
      if ((q.AccessMask & 0x500D0156) != 0) return false;
    }
    return true;
  }
  public static bool Closed(string p, string person, string[] free) { var sd = Read(p); return sd != null && !Lets(sd, Allowed(person), Others(free)); }

  /// What is not closed below a folder: {"open" | "unsure" | "link", path, where a link leads}.
  public static List<string[]> Scan(string root, string person, string[] free, int most) {
    var found = new List<string[]>(); var allowed = Allowed(person); var others = Others(free);
    foreach (var e in Walk(root)) {
      if (found.Count >= most) break;
      if (e.Unreadable) { found.Add(new[] { "unsure", e.Path, "" }); continue; }
      if (e.Link) {
        var h = Open(e.Path, 0, true);
        if (h == Bad) { int x = Marshal.GetLastWin32Error(); if (x != 2 && x != 3) found.Add(new[] { "link", e.Path, "" }); continue; }
        try { found.Add(new[] { "link", e.Path, Final(h) ?? "" }); } finally { CloseHandle(h); }
        continue;
      }
      var sd = Read(e.Path);
      if (sd == null) { int x = Marshal.GetLastWin32Error(); if (x != 2 && x != 3) found.Add(new[] { "unsure", e.Path, "" }); }
      else if (Lets(sd, allowed, others)) found.Add(new[] { "open", e.Path, "" });
    }
    return found;
  }

  static string List(string person, string free, string marks) {
    return "(D;" + marks + ";FA;;;" + free + ")(A;" + marks + ";FA;;;" + person + ")(A;" + marks + ";FA;;;SY)(A;" + marks + ";FA;;;BA)";
  }
  /// Closes a folder: its whole list is written, never changed or reset, and what lets others in below gets the folder's rights.
  /// A file made by Free time is replaced by a copy: its maker keeps a say over it, and maybe an open handle.
  public static List<string[]> Close(string root, string person, string free, string[] allFree) {
    var said = new List<string[]>(); var allowed = Allowed(person); var others = Others(allFree); var makers = new HashSet<string>(allFree);
    var top = new RawSecurityDescriptor("O:" + person + "D:P" + List(person, free, "OICI"));
    var dir = new RawSecurityDescriptor("O:" + person + "D:AI" + List(person, free, "OICIID"));
    var file = new RawSecurityDescriptor("O:" + person + "D:AI" + List(person, free, "ID"));
    foreach (var e in Walk(root)) {
      if (e.Link) continue;
      if (e.Unreadable) { said.Add(new[] { "stuck", e.Path }); continue; }
      var now = Read(e.Path); bool isRoot = e.Path == root;
      if (now == null && !isRoot) { int x = Marshal.GetLastWin32Error(); if (x == 2 || x == 3) continue; }
      if (now != null && !isRoot && !Lets(now, allowed, others)) continue;
      var own = now == null || now.Owner == null || others.Contains(now.Owner.Value);
      if (!e.Dir && own && (now == null || now.Owner == null || makers.Contains(now.Owner.Value))) {
        var copy = e.Path + ".t3new";
        if (CopyFileW(Long(e.Path), Long(copy), false)) {
          SetFileAttributesW(Long(e.Path), 128);
          if (MoveFileExW(Long(copy), Long(e.Path), 1 | 8)) { said.Add(new[] { "replaced", e.Path }); now = Read(e.Path); if (now != null && !Lets(now, allowed, others)) continue; own = false; }
          else DeleteFileW(Long(copy));
        }
      }
      var want = isRoot ? top : e.Dir ? dir : file;
      said.Add(new[] { Write(e.Path, want, own) ? "closed" : "stuck", e.Path });
    }
    return said;
  }

  /// Every file's rights and owner as they are, for undo. Written in full under another name first.
  public static int Save(string root, string file) {
    int n = 0;
    using (var s = new FileStream(file + ".part", FileMode.Create)) using (var w = new StreamWriter(s, Encoding.Unicode)) {
      foreach (var e in Walk(root)) {
        if (e.Link) continue; if (e.Unreadable) throw new IOException("cannot read " + e.Path);
        var sd = Read(e.Path); if (sd == null) { int x = Marshal.GetLastWin32Error(); if (x == 2 || x == 3) continue; throw new IOException("cannot read the rights of " + e.Path); }
        w.Write(e.Path.Substring(root.Length)); w.Write('\t'); w.Write(sd.GetSddlForm(AccessControlSections.Owner | AccessControlSections.Access)); w.Write('\n'); n++;
      }
      w.Write("end\t" + n + "\n"); w.Flush(); s.Flush(true);
    }
    if (!MoveFileExW(file + ".part", file, 1 | 8)) throw new IOException("cannot keep " + file);
    return n;
  }
  /// Puts every right back as saved. What was made since takes the rights of the folder it is in.
  public static List<string> Restore(string root, string file) {
    var old = new Dictionary<string, string>(StringComparer.Ordinal); var failed = new List<string>(); bool whole = false;
    using (var r = new StreamReader(file, Encoding.Unicode)) { string l; while ((l = r.ReadLine()) != null) { var i = l.LastIndexOf('\t'); if (l.StartsWith("end\t")) { whole = l.Substring(4) == old.Count.ToString(); break; } old[l.Substring(0, i)] = l.Substring(i + 1); } }
    if (!whole) throw new IOException("the saved rights are damaged: " + file);
    var none = new byte[] { 2, 0, 8, 0, 0, 0, 0, 0 };
    foreach (var e in Walk(root)) {
      if (e.Link) continue; if (e.Unreadable) { failed.Add(e.Path); continue; }
      string was; if (!old.TryGetValue(e.Path.Substring(root.Length), out was)) {
        if (SetNamedSecurityInfoW(Long(e.Path), 1, Dacl | TakeFromAbove, IntPtr.Zero, IntPtr.Zero, none, IntPtr.Zero) != 0) failed.Add(e.Path); continue; }
      var now = Read(e.Path); if (now != null && now.GetSddlForm(AccessControlSections.Owner | AccessControlSections.Access) == was) continue;
      var want = new RawSecurityDescriptor(was); bool owner = now == null || now.Owner == null || now.Owner != want.Owner;
      if (!Write(e.Path, want, owner)) failed.Add(e.Path);
    }
    return failed;
  }

  // A folder above: Free time may pass through, not list, rename, delete or replace it. Listing would also let it watch the
  // names of changed files everywhere below. One line, for this folder only.
  const int AboveMask = 0x1 | 0x40 | 0x10000 | 0x40000 | 0x80000;
  static bool Ours(GenericAce a, ICollection<string> free) {
    var q = a as CommonAce; return q != null && q.AceQualifier == AceQualifier.AccessDenied && q.AceFlags == AceFlags.None && free.Contains(q.SecurityIdentifier.Value);
  }
  public static bool HasLine(string dir, string free) {
    var sd = Read(dir); if (sd == null || sd.DiscretionaryAcl == null) return false;
    foreach (GenericAce a in sd.DiscretionaryAcl) { var q = a as QualifiedAce; if (q == null || q.AceQualifier != AceQualifier.AccessDenied) return false; if (Ours(a, new[] { free }) && (q.AccessMask & AboveMask) == AboveMask) return true; }
    return false;
  }
  public static bool SetLine(string dir, string free, string[] old, bool add) {
    var sd = Read(dir); if (sd == null || sd.DiscretionaryAcl == null) return false; var l = sd.DiscretionaryAcl; var gone = new HashSet<string>(old); gone.Add(free);
    for (int i = l.Count - 1; i >= 0; i--) if (Ours(l[i], gone)) l.RemoveAce(i);
    if (add) l.InsertAce(0, new CommonAce(AceFlags.None, AceQualifier.AccessDenied, AboveMask, new SecurityIdentifier(free), false, null));
    return Write(dir, sd, false);
  }

  /// Gone at the next start of the computer: a loaded program file cannot be deleted now.
  public static void DeleteLater(string p) { MoveFileExW(p, null, 4); }
  public static void DeleteTreeLater(string root) {
    var dirs = new Stack<string>();
    foreach (var e in Walk(root)) { if (e.Dir && !e.Link) { if (!e.Unreadable) dirs.Push(e.Path); } else DeleteLater(Long(e.Path)); }
    while (dirs.Count > 0) DeleteLater(Long(dirs.Pop()));
  }

  /// An administrator still needs to ask for the rights to read and write past a file's own list.
  public static void Privileges() {
    IntPtr t; if (!OpenProcessToken(GetCurrentProcess(), 0x28, out t)) return;
    try {
      foreach (var n in new[] { "SeBackupPrivilege", "SeRestorePrivilege", "SeTakeOwnershipPrivilege" }) {
        long luid; if (!LookupPrivilegeValueW(null, n, out luid)) continue;
        var b = new byte[16]; BitConverter.GetBytes(1).CopyTo(b, 0); BitConverter.GetBytes(luid).CopyTo(b, 4); BitConverter.GetBytes(2).CopyTo(b, 12);
        AdjustTokenPrivileges(t, false, b, 0, IntPtr.Zero, IntPtr.Zero);
      }
    } finally { CloseHandle(t); }
  }
  public static void Right(string sid, string right, bool add) {
    var s = new SecurityIdentifier(sid); var b = new byte[s.BinaryLength]; s.GetBinaryForm(b, 0);
    var a = new LsaObject(); a.Length = Marshal.SizeOf(a); IntPtr h; uint e = LsaOpenPolicy(IntPtr.Zero, ref a, 0xF0FFF, out h); if (e != 0) throw new IOException("account rights: " + e.ToString("x"));
    var text = Marshal.StringToHGlobalUni(right);
    try {
      var u = new LsaText { Length = (ushort)(right.Length * 2), Max = (ushort)(right.Length * 2 + 2), Buffer = text };
      e = add ? LsaAddAccountRights(h, b, new[] { u }, 1) : LsaRemoveAccountRights(h, b, false, new[] { u }, 1);
      if (e != 0 && !(e == 0xC0000034 && !add)) throw new IOException("account right " + right + ": " + e.ToString("x"));
    } finally { Marshal.FreeHGlobal(text); LsaClose(h); }
  }
  static string SidOf(string name) { try { return new NTAccount(name).Translate(typeof(SecurityIdentifier)).Value; } catch (IdentityNotMappedException) { return name; } }
  /// The local groups of an account, as numbers.
  public static string[] GroupsOf(string user) {
    IntPtr b; int n, t; int e = NetUserGetLocalGroups(null, user, 0, 1, out b, -1, out n, out t); if (e != 0) throw new IOException("groups: " + e);
    try { var r = new string[n]; for (int i = 0; i < n; i++) r[i] = SidOf(Marshal.PtrToStringUni(Marshal.ReadIntPtr(b, i * IntPtr.Size))); return r; } finally { NetApiBufferFree(b); }
  }
  /// True when a group with power over the whole computer lets every account in.
  public static string PowerForEverybody() {
    foreach (var g in new[] { Ba, "S-1-5-32-547", "S-1-5-32-548", "S-1-5-32-549", "S-1-5-32-551", "S-1-5-32-578", "docker-users" }) {
      string name; try { name = g[0] == 'd' ? g : ((NTAccount)new SecurityIdentifier(g).Translate(typeof(NTAccount))).Value; } catch (IdentityNotMappedException) { continue; }
      name = name.Substring(name.IndexOf('\\') + 1); IntPtr b; int n, t; if (NetLocalGroupGetMembers(null, name, 0, out b, -1, out n, out t, IntPtr.Zero) != 0) continue;
      try { for (int i = 0; i < n; i++) if (Array.IndexOf(Everybody, new SecurityIdentifier(Marshal.ReadIntPtr(b, i * IntPtr.Size)).Value) >= 0) return name; } finally { NetApiBufferFree(b); }
    }
    return null;
  }
  /// The domain this computer belongs to, or null.
  public static string Domain() {
    IntPtr b; int status; if (NetGetJoinInformation(null, out b, out status) != 0) return null;
    try { return status == 3 ? Marshal.PtrToStringUni(b) : null; } finally { NetApiBufferFree(b); }
  }
  [DllImport("MDMRegistration", CharSet = CharSet.Unicode)] static extern int IsDeviceRegisteredWithManagement(out bool yes, int size, StringBuilder who);
  /// Windows' own answer: another server manages this computer.
  public static bool Managed() {
    try { bool yes; return IsDeviceRegisteredWithManagement(out yes, 256, new StringBuilder(256)) == 0 && yes; } catch (DllNotFoundException) { return false; } catch (EntryPointNotFoundException) { return false; }
  }
  /// Somebody is signed in at a window, here or over remote desktop.
  public static bool Window() {
    IntPtr b; int n; if (!WTSEnumerateSessionsW(IntPtr.Zero, 0, 1, out b, out n)) return true; bool seen = false;
    try {
      for (int i = 0; i < n; i++) {
        var s = (Session)Marshal.PtrToStructure(IntPtr.Add(b, i * Marshal.SizeOf(typeof(Session))), typeof(Session)); if (s.Id == 0) continue;
        IntPtr u; int size; if (!WTSQuerySessionInformationW(IntPtr.Zero, s.Id, 5, out u, out size)) continue;
        if (!string.IsNullOrEmpty(Marshal.PtrToStringUni(u))) seen = true; WTSFreeMemory(u);
      }
    } finally { WTSFreeMemory(b); }
    return seen;
  }
}
'@
function Load-Native {
  if ('T3Native' -as [type]) { return }
  $hash = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($NativeSource))).Replace('-', '').Substring(0, 16)
  $built = "$Dir\native-$hash.dll"
  if (Test-Path -LiteralPath $built) { Add-Type -Path $built; return }
  if (-not (IsAdministrator)) { Add-Type -TypeDefinition $NativeSource; return }
  # An administrator's program is never built in a folder where others could swap it.
  $keep = $env:TEMP; $tmp = "$Dir\build"; New-Item -ItemType Directory -Force $tmp | Out-Null
  try { $env:TEMP = $tmp; $env:TMP = $tmp; Add-Type -TypeDefinition $NativeSource -OutputAssembly "$tmp\$hash.dll"; Move-Item -Force "$tmp\$hash.dll" $built }
  finally { $env:TEMP = $keep; $env:TMP = $keep; Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue }
  Add-Type -Path $built
}

# ---------------------------------------------------------------- what is known

function Read-State {
  if (-not (Test-Path -LiteralPath $StateFile)) { return $null }
  $s = [IO.File]::ReadAllText($StateFile) | ConvertFrom-Json
  if ($null -eq $s -or $s.version -ne 1 -or -not $s.person) { throw "damaged: $StateFile" }
  $s
}
function Save-State { WriteWhole $StateFile (ToJson $script:State) }
function FreeSids { @(@($script:State.account.sid) + @($script:State.earlier) | Where-Object { $_ }) }
function Roots { @($script:State.folders | ForEach-Object { $_.path }) }
function ProfileOf([string]$Sid) {
  $p = (Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$Sid" -ErrorAction SilentlyContinue).ProfileImagePath
  if (-not $p) { Impossible "The account $(NameOf $Sid) has never signed in on this computer. Sign in once, then try again." }
  $real = [T3Native]::RealPath($p); if (-not $real) { Impossible "T3 cannot open the folder $p." }; $real
}
function Above([string[]]$Folders) {
  $all = New-Object Collections.Generic.List[string]
  foreach ($f in $Folders) { $up = [IO.Path]::GetDirectoryName($f); while ($up) { if (-not ($all -contains $up)) { $all.Add($up) }; $up = [IO.Path]::GetDirectoryName($up) } }
  $all.ToArray()
}

# ---------------------------------------------------------------- what this computer is

function Assert-Computer([string]$Person) {
  if ((Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\ProductOptions').ProductType -eq 'LanmanNT') { Refuse 'domain-controller' }
  $domain = [T3Native]::Domain(); if ($domain) { Refuse 'company-policy' @{ company = $domain } 'joined to a domain' }
  foreach ($k in @(Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Control\CloudDomainJoin\JoinInfo' -ErrorAction SilentlyContinue)) {
    $t = Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\CloudDomainJoin\TenantInfo\$($k.GetValue('TenantId'))" -ErrorAction SilentlyContinue
    Refuse 'company-policy' @{ company = $(if ($t.DisplayName) { $t.DisplayName } else { 'A company' }) } 'joined to a company in the cloud'
  }
  # Windows keeps entries of its own here; only a real management server has an address.
  foreach ($k in @(Get-ChildItem 'HKLM:\SOFTWARE\Microsoft\Enrollments' -ErrorAction SilentlyContinue)) {
    if ($k.GetValue('DiscoveryServiceFullURL') -and $k.GetValue('EnrollmentState') -eq 1) { Refuse 'company-policy' @{ company = 'A company' } "managed by $($k.GetValue('ProviderID'))" }
  }
  if ([T3Native]::Managed()) { Refuse 'company-policy' @{ company = 'A company' } 'managed from elsewhere' }
  $policy = Get-Item 'HKLM:\SOFTWARE\Policies\T3Tools\T3Code' -ErrorAction SilentlyContinue
  if ($policy -and ($policy.ValueCount -or $policy.SubKeyCount)) {
    $who = $policy.GetValue('Organization'); Refuse 'company-policy' @{ company = $(if ($who) { "$who" } else { 'A company' }) } 'a policy for T3 in the registry'
  }
  if ($Person -match '-500$' -or $Person -in 'S-1-5-18', 'S-1-5-19', 'S-1-5-20') { Refuse 'built-in-administrator' }
}
# Our own record, or none. Anything else in the policy file is a company's.
function Read-Record {
  if (-not (Test-Path -LiteralPath $Record)) { return $null }
  try { $r = [IO.File]::ReadAllText($Record) | ConvertFrom-Json } catch { Refuse 'record-unreadable' @{} "$_" }
  if ($null -eq $r) { Refuse 'record-unreadable' @{} 'empty' }
  $keys = @($r.PSObject.Properties.Name)
  if ($r.organization -ne $Organization -or @($keys | Where-Object { $_ -notin 'version', 'organization', 'protectedProjects' }).Count) {
    Refuse 'company-policy' @{ company = $(if ($r.organization) { "$($r.organization)" } else { 'A company' }) } 'a policy file of somebody else'
  }
  $r
}
# A damaged record of ours is written again by setup and removed by undo; the state says that it is ours.
function Read-OwnRecord {
  try { Read-Record } catch { if ($script:Refusal.key -ne 'record-unreadable' -or -not (Test-Path -LiteralPath $StateFile)) { throw }; $script:Refusal = $null; $null }
}
# A folder that can hold rights, by its real path.
function Resolve-Folder([string]$Path) {
  if (-not [IO.Path]::IsPathRooted($Path)) { Impossible "$Path is not a full path." }
  if ($Path -match '^\\\\[^?.]') { Refuse 'folder-not-local' @{ place = 'a network drive' } }
  $real = [T3Native]::RealPath($Path); if (-not $real) { Refuse 'folder-missing' @{ folder = $Path } }
  if ($real.StartsWith('\\')) { Refuse 'folder-not-local' @{ place = 'a network drive' } $real }
  $facts = [T3Native]::Facts($real); $drive = $real.Substring(0, 2)
  if (-not $facts -or $facts[4] -ne 'dir') { Impossible "$Path is not a folder." }
  if ($facts[3] -notin '2', '3') { Refuse 'folder-not-local' @{ place = $(if ($facts[3] -eq '4') { 'a network drive' } else { 'a drive of an unknown kind' }) } "drive kind $($facts[3])" }
  if ($facts[2] -notin 'NTFS', 'ReFS') { Refuse 'drive-cannot-hold' @{ drive = $drive; format = $facts[2]; formats = 'NTFS' } }
  @{ path = $real; volume = $facts[0]; file = $facts[1]; format = $facts[2]; mount = $facts[5] }
}
function Assert-Folder($Folder, [string]$PersonProfile) {
  $p = $Folder.path
  if (-not [IO.Path]::GetDirectoryName($p)) { Impossible 'A whole drive cannot be protected. Move the project into a folder.' }
  foreach ($own in $env:SystemRoot, 'C:\Program Files', 'C:\Program Files (x86)', 'C:\ProgramData') {
    if ([T3Native]::Inside($p, $own) -or [T3Native]::Inside($own, $p)) { Impossible "$p belongs to Windows or its programs. Move the project to another folder." }
  }
  if ([T3Native]::Inside($PersonProfile, $p)) { Impossible "$p holds a person's whole folder. Move the project into a folder of its own." }
  foreach ($k in @(Get-ChildItem 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\SyncRootManager' -ErrorAction SilentlyContinue)) {
    $roots = Get-Item "$($k.PSPath)\UserSyncRoots" -ErrorAction SilentlyContinue
    foreach ($n in @($roots.Property)) {
      $sync = [T3Native]::RealPath("$($roots.GetValue($n))"); if (-not $sync) { continue }
      if ([T3Native]::Inside($p, $sync) -or [T3Native]::Inside($sync, $p)) { Refuse 'folder-not-local' @{ place = 'a folder that is copied to the internet' } $k.PSChildName }
    }
  }
  # A drive that is itself a file is only as closed as that file. Seen from the administrator's side only.
  if ($Folder.mount) {
    $disk = Get-Partition -ErrorAction SilentlyContinue | Where-Object { $_.AccessPaths -contains $Folder.mount } | Get-Disk -ErrorAction SilentlyContinue
    if ($disk.BusType -eq 'File Backed Virtual') { Refuse 'folder-not-local' @{ place = 'a drive that is itself a file' } }
    if ($disk.BusType -eq 'iSCSI') { Refuse 'folder-not-local' @{ place = 'a network drive' } 'iSCSI' }
  }
}

# ---------------------------------------------------------------- the check

# Links out of the protected folders that nobody answered for.
function Open-Links($Found) {
  foreach ($x in $Found) {
    if ($x[0] -ne 'link') { continue }
    $to = $x[2]; $known = $false
    foreach ($r in @(Roots) + @($script:State.profile) + @($script:State.leftOpen)) { if ($r -and $to -and [T3Native]::Inside($to, $r)) { $known = $true; break } }
    if (-not $known) { [ordered]@{ link = $x[1]; target = $to } }
  }
}
function Assert-Account {
  $a = $script:State.account; $u = Get-LocalUser -SID $a.sid -ErrorAction SilentlyContinue
  if (-not $u) { Refuse 'setup-not-finished' @{} 'the Free-time account is gone' }
  foreach ($g in [T3Native]::GroupsOf($u.Name)) { if ($g -ne 'S-1-5-32-545') { $n = NameOf $g; Refuse 'too-many-rights' @{ group = $(if ($n) { $n } else { $g }) } } }
  $open = [T3Native]::PowerForEverybody(); if ($open) { Refuse 'too-many-rights' @{ group = $open } 'this group lets every account in' }
  $u.Enabled
}
function Task-Look([string]$Name) {
  $svc = New-Object -ComObject Schedule.Service; $svc.Connect()
  try { $t = $svc.GetFolder($Tasks.TrimEnd('\')).GetTask($Name) } catch { return $null }
  [ordered]@{ xml = $t.Xml; rights = $t.GetSecurityDescriptor(4) }
}
function Assert-Tasks {
  foreach ($n in $TaskRun, $TaskTest, $TaskStop, $TaskAllow) {
    $now = Task-Look $n; $was = $script:State.tasks.$n
    if (-not $now -or -not $was -or $now.xml -ne $was.xml -or $now.rights -ne $was.rights) { Refuse 'setup-not-finished' @{} "the task '$n' is missing or changed" }
  }
}
# Everything that can be read from the system's own rights. Returns the drives.
function Assert-Closed {
  foreach ($p in $Root, $Dir) { if (-not [T3Native]::OnlyAdministratorsWrite($p)) { Refuse 'setup-not-finished' @{} "others may write in $p" } }
  $free = FreeSids; $me = $script:State.person; $drives = [ordered]@{}
  foreach ($f in $script:State.folders) {
    $now = Resolve-Folder $f.path
    if ($now.path -ne $f.path -or $now.volume -ne $f.volume -or $now.file -ne $f.file) { Refuse 'folder-changed' @{ folder = $f.path } }
    $drives[$f.path] = $now.format
    $found = [T3Native]::Scan($f.path, $me, $free, 100000)
    foreach ($x in $found) { if ($x[0] -ne 'link') { Refuse 'file-open' @{ file = $x[1] } "$($x[0]): $(@($found | Where-Object { $_[0] -ne 'link' }).Count) in all" } }
    $link = @(Open-Links $found)[0]; if ($link) { Refuse 'file-open' @{ file = $(if ($link.target) { $link.target } else { $link.link }) } "behind the link $($link.link)" }
  }
  foreach ($p in @($script:State.profile)) { if (-not [T3Native]::Closed($p, $me, $free)) { Refuse 'file-open' @{ file = $p } "the person's folder" } }
  foreach ($d in @(Above (@(Roots) + @($script:State.profile)))) {
    if (-not [T3Native]::HasLine($d, $script:State.account.sid)) { Refuse 'setup-not-finished' @{} "Free time may list or change $d" }
  }
  $drives
}
# Starts a task and waits for the answer to this start, not to an earlier one. Null: it did not start, or said nothing.
# `Most`: how often. An account whose password was changed is locked by Windows after a few wrong starts, and says nothing here.
function Ask-Task([string]$Name, [scriptblock]$Answer, [int]$Seconds, [int]$Most = 1000) {
  $svc = New-Object -ComObject Schedule.Service; $svc.Connect(); $task = $svc.GetFolder($Tasks.TrimEnd('\')).GetTask($Name)
  $until = (Get-Date).AddSeconds($Seconds); $script:TaskSaid = 'no start'; $pause = 500
  for ($n = 0; $n -lt $Most -and (Get-Date) -lt $until; $n++) {
    if ($n) { Start-Sleep -Milliseconds $pause; if ($Most -lt 1000) { $pause *= 2 } }
    $code = Get-Random -Minimum 100000 -Maximum 30000000
    try { [void]$task.Run("$code") } catch { $script:TaskSaid = "$($_.Exception.Message)"; continue }
    $calm = 0
    while ((Get-Date) -lt $until -and $calm -lt 15) {
      Start-Sleep -Milliseconds 100; $a = & $Answer $task $code; if ($null -ne $a) { return $a }
      # Not running any more and still no answer: another start took its place, or the account cannot start yet.
      if ($task.State -eq 4 -or $task.State -eq 2) { $calm = 0 } else { $calm++ }
    }
    $script:TaskSaid = 'no answer to {0} starts' -f ($n + 1)
  }
  $null
}
# One real try by the Free-time account itself. What it answers is only a second look: its own programs could fake it.
function Try-AsFree([int]$Seconds, [int]$Most) {
  $list = [IO.File]::ReadAllText("$Dir\test.json") | ConvertFrom-Json; $paths = @($list.closed) + @($list.above)
  $a = Ask-Task $TaskTest { param($t, $c) $r = $t.LastTaskResult - $c * 64; if ($r -ge 0 -and $r -lt 64) { $r } } $Seconds $Most
  if ($null -eq $a) { Refuse 'setup-not-finished' @{} "the Free-time account does not start: $($script:TaskSaid)" }
  if ($a -eq 1) { Refuse 'too-many-rights' @{ group = $AccountName } 'seen by the account itself' }
  if ($a -eq 2) { Refuse 'check-old' @{ time = '-' } 'the try itself failed' }
  if ($a -ge 3) { Refuse 'file-open' @{ file = $paths[[Math]::Min($a - 3, $paths.Count - 1)] } 'seen by the account itself' }
}
function Check([switch]$Finishing, [switch]$NoTry) {
  try { $script:State = Read-State } catch { Refuse 'record-unreadable' @{} "$_" }
  if (-not $script:State) { Refuse 'setup-not-finished' @{} 'never set up' }
  if (-not $Finishing) {
    if ($script:State.phase -ne 'done') { Refuse 'setup-not-finished' @{} $script:State.phase }
    $r = Read-Record; if (-not $r) { Refuse 'setup-not-finished' @{} 'no record' }
    $acc = $r.protectedProjects.accounts
    if ($acc.freeTime -ne $script:State.account.sid -or $acc.person -ne $script:State.person) { Refuse 'setup-not-finished' @{} 'the record names other accounts' }
    $want = @($r.protectedProjects.projects | ForEach-Object { $_.folder; $_.linkedFolders } | Where-Object { $_ } | ForEach-Object { $_.path })
    foreach ($p in $want) { if ((Roots) -notcontains $p) { Refuse 'setup-not-finished' @{} "never closed: $p" } }
    if ((MySid) -ne $script:State.person -and -not (IsAdministrator)) { Refuse 'other-account' }
  }
  Assert-Computer $script:State.person
  $on = Assert-Account; Assert-Tasks; $drives = Assert-Closed
  # Switched off, nothing of Free time can run, so there is nobody to try it with.
  if ($on -and -not $NoTry) { Try-AsFree 60 4 }
  [ordered]@{ closed = $true; window = [T3Native]::Window(); drives = $drives; freeTime = $(if ($on) { 'ready' } else { 'stopped' }) }
}

# ---------------------------------------------------------------- stop and allow

# As the system: no new sign-in, then end everything until nothing is left twice in a row.
function Silence([string]$Sid) {
  Disable-LocalUser -SID $Sid; $name = NameOf $Sid; $calm = 0; $left = @()
  for ($i = 0; $i -lt 150 -and $calm -lt 3; $i++) {
    $left = @(Get-Process -IncludeUserName -ErrorAction SilentlyContinue | Where-Object { $_.UserName -eq $name })
    if ($left.Count) { $calm = 0; foreach ($p in $left) { try { $p.Kill() } catch {} } } else { $calm++; Start-Sleep -Milliseconds 150 }
  }
  $left.Count
}
# Tasks the account made for itself would start it again without a check.
function Remove-OwnTasks([string]$Sid) {
  $names = @($Sid, (NameOf $Sid), (NameOf $Sid).Split('\')[-1])
  foreach ($t in Get-ScheduledTask) {
    if ($t.Principal.UserId -in $names -and -not ($t.TaskPath -eq $Tasks -and $t.TaskName -in $TaskRun, $TaskTest)) { $t | Unregister-ScheduledTask -Confirm:$false; "$($t.TaskPath)$($t.TaskName)" }
  }
}
function Read-Answer([string]$Name, $Number) { $s = try { [IO.File]::ReadAllText("$Dir\$Name.json") | ConvertFrom-Json } catch {}; if ($s.code -eq "$Number") { $s } }
function Free-Enabled { (Get-LocalUser -SID $script:State.account.sid).Enabled }
function Stop-Free {
  $s = Ask-Task $TaskStop { param($t, $c) Read-Answer 'stopped' $c } 45
  # Looked at, not only believed: the account is off and its own task is not running.
  $svc = New-Object -ComObject Schedule.Service; $svc.Connect(); $busy = @($TaskRun, $TaskTest | Where-Object { $svc.GetFolder($Tasks.TrimEnd('\')).GetTask($_).State -eq 4 })
  if ($null -eq $s -or $s.left -ne 0 -or (Free-Enabled) -or $busy.Count) { Refuse 'stop-not-confirmed' @{} "left=$($s.left) $($script:TaskSaid) running=$busy" }
  [ordered]@{ stopped = $true }
}
function Allow-Free {
  # Never back on over an open folder.
  $c = Check -NoTry
  if ($c.freeTime -ne 'ready') {
    $s = Ask-Task $TaskAllow { param($t, $c) Read-Answer 'allowed' $c } 60; if ($null -eq $s) { Refuse 'setup-not-finished' @{} "Free time could not be switched on: $($script:TaskSaid)" }
  }
  # Windows needs a moment before the account can start: wait for the account, not for a clock.
  try { Try-AsFree 120 7 } catch { $why = $script:Refusal; $detail = $script:Detail; try { [void](Stop-Free) } catch {}; $script:Refusal = $why; $script:Detail = $detail; throw 'refused' }
  $c.freeTime = 'ready'; $c
}

# ---------------------------------------------------------------- setup

function Set-Rights([string]$Path, [string]$Sddl) {
  $isDir = Test-Path -LiteralPath $Path -PathType Container
  $acl = if ($isDir) { New-Object Security.AccessControl.DirectorySecurity } else { New-Object Security.AccessControl.FileSecurity }
  $acl.SetSecurityDescriptorSddlForm($Sddl, 'Owner,Access'); if ($isDir) { [IO.Directory]::SetAccessControl($Path, $acl) } else { [IO.File]::SetAccessControl($Path, $acl) }
}
function Make-OwnFolder([string]$Person) {
  $known = try { ([IO.File]::ReadAllText($StateFile) | ConvertFrom-Json).person } catch {}; if ($known) { $Person = $known }
  New-Item -ItemType Directory -Force $Root, $Dir | Out-Null
  # A new folder there also lets in whoever made it, which may be the person and so their agents. One that somebody else uses is left as it is.
  if (-not (Get-ChildItem -LiteralPath $Root -Force | Where-Object { $_.Name -notin 'protected', 'policy.json' })) { Set-Rights $Root 'O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FRFX;;;BU)' }
  # The person reads the state and the answers. Free time does not: the saved rights hold every file name.
  Set-Rights $Dir "O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FRFX;;;$Person)"
  Get-ChildItem -LiteralPath $Dir -Filter 'reply-*.json' | Where-Object { $_.LastWriteTime -lt (Get-Date).AddHours(-1) } | Remove-Item -Force
}
function Hold-Lock {
  try { $script:Lock = [IO.File]::Open("$Dir\lock", 'OpenOrCreate', 'ReadWrite', 'None') } catch { Impossible 'T3 is already setting up or undoing protection on this computer.' }
}
function Copies([string[]]$Mounts) {
  $ids = @(Get-CimInstance Win32_Volume | Where-Object { $Mounts -contains $_.Name } | ForEach-Object { $_.DeviceID })
  @(Get-CimInstance Win32_ShadowCopy -ErrorAction SilentlyContinue | Where-Object { $ids -contains $_.VolumeName })
}
function Make-Account {
  $s = $script:State; $u = if ($s.account.sid) { Get-LocalUser -SID $s.account.sid -ErrorAction SilentlyContinue }
  if (-not $u) { $u = Get-LocalUser $AccountName -ErrorAction SilentlyContinue; if ($u -and $u.Description -ne $AccountText.Substring(0, [Math]::Min(48, $AccountText.Length))) { Impossible "This computer already has another account with the name $AccountName." } }
  $random = New-Object byte[] 30; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($random)
  $plain = [Convert]::ToBase64String($random) + 'aA1!'; $secure = ConvertTo-SecureString $plain -AsPlainText -Force
  # Off until everything is closed.
  if ($u) {
    $there = [ADSI]"WinNT://$env:COMPUTERNAME/$($u.Name),user"; if ($there.InvokeGet('IsAccountLocked')) { $there.InvokeSet('IsAccountLocked', $false); $there.SetInfo() }
    Disable-LocalUser -SID $u.SID; Set-LocalUser -SID $u.SID -Password $secure -PasswordNeverExpires $true -UserMayChangePassword $false
  }
  else { $u = New-LocalUser $AccountName -Password $secure -PasswordNeverExpires -UserMayNotChangePassword -Disabled -Description $AccountText.Substring(0, [Math]::Min(48, $AccountText.Length)) }
  $sid = $u.SID.Value
  if ($s.account.sid -and $s.account.sid -ne $sid) { $s.earlier = @(@($s.earlier) + $s.account.sid | Where-Object { $_ } | Select-Object -Unique) }
  $s.account = [ordered]@{ name = $u.Name; sid = $sid }; Save-State
  foreach ($g in [T3Native]::GroupsOf($u.Name)) { if ($g -ne 'S-1-5-32-545') { Remove-LocalGroupMember -SID $g -Member $u.Name } }
  if ([T3Native]::GroupsOf($u.Name) -notcontains 'S-1-5-32-545') { Add-LocalGroupMember -SID 'S-1-5-32-545' -Member $u.Name }
  [T3Native]::Right($sid, 'SeBatchLogonRight', $true); foreach ($r in $Denied) { [T3Native]::Right($sid, $r, $true) }
  if (-not (Test-Path $SignInList)) { New-Item -Force $SignInList | Out-Null }
  New-ItemProperty $SignInList -Name $u.Name -Value 0 -PropertyType DWord -Force | Out-Null
  $plain
}
function Make-Tasks([string]$Password, $Start) {
  $s = $script:State; $me = $s.person; $sid = $s.account.sid; $user = NameOf $sid
  $common = @{ ExecutionTimeLimit = [TimeSpan]::Zero; AllowStartIfOnBatteries = $true; DontStopIfGoingOnBatteries = $true; Priority = 4 }
  $short = $common.Clone(); $short.ExecutionTimeLimit = [TimeSpan]::FromMinutes(1)
  $own = { param($a) New-ScheduledTaskAction -Execute $PowerShell -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$Dir\program.ps1`" -Action $a -Code `$(Arg0)" }
  $run = @{ Execute = "$($Start.command)" }; if ($Start.arguments) { $run.Argument = "$($Start.arguments)" }; $run.WorkingDirectory = $s.freeFolder
  Register-ScheduledTask $TaskRun -TaskPath $Tasks -Action (New-ScheduledTaskAction @run) -Settings (New-ScheduledTaskSettingsSet @common -MultipleInstances IgnoreNew) -User $user -Password $Password -RunLevel Limited -Force | Out-Null
  Register-ScheduledTask $TaskTest -TaskPath $Tasks -Action (& $own 'task-test') -Settings (New-ScheduledTaskSettingsSet @short -MultipleInstances Queue) -User $user -Password $Password -RunLevel Limited -Force | Out-Null
  # Free time is also switched off at each start of the computer: nothing of it runs before a good check.
  Register-ScheduledTask $TaskStop -TaskPath $Tasks -Action (& $own 'task-stop') -Trigger (New-ScheduledTaskTrigger -AtStartup) -Settings (New-ScheduledTaskSettingsSet @common -MultipleInstances Queue) -User 'S-1-5-18' -RunLevel Highest -Force | Out-Null
  Register-ScheduledTask $TaskAllow -TaskPath $Tasks -Action (& $own 'task-allow') -Settings (New-ScheduledTaskSettingsSet @common -MultipleInstances Queue) -User 'S-1-5-18' -RunLevel Highest -Force | Out-Null
  $svc = New-Object -ComObject Schedule.Service; $svc.Connect(); $looks = [ordered]@{}
  foreach ($n in $TaskRun, $TaskTest, $TaskStop, $TaskAllow) {
    # The person may start and read them, Free time may nothing. 16: no rights for the account a task runs as.
    $svc.GetFolder($Tasks.TrimEnd('\')).GetTask($n).SetSecurityDescriptor("D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;GRGX;;;$me)", 16); $looks[$n] = Task-Look $n
  }
  $s.tasks = $looks
}
function Setup($Wanted) {
  if (-not (IsAdministrator)) { Impossible 'Setting up needs an administrator.' }
  # Everything that can be refused is looked at before anything is changed.
  $me = if ($Wanted.person) { "$($Wanted.person)" } else { MySid }
  if (-not (NameOf $me)) { Impossible 'T3 does not know the account to protect the project for.' }
  Assert-Computer $me; $old = Read-OwnRecord; $person = ProfileOf $me
  $state = $null; try { $state = Read-State } catch { Step 'state damaged' }
  if ($state.phase -eq 'undone') { $state = $null }
  if (-not $state -and $old) {
    # The record outlived the state: what it names was closed by us.
    $a = $old.protectedProjects.accounts; $state = [pscustomobject]@{ version = 1; phase = 'setting-up'; person = $a.person; account = [pscustomobject]@{ name = $AccountName; sid = $a.freeTime }; earlier = @($a.earlierFreeTime); folders = @(); above = @() }
  }
  if ($state -and $state.phase -eq 'undoing') { Impossible 'Undoing was not finished. Undo again first.' }
  if ($state -and $state.person -ne $me) { Refuse 'other-account' }
  $folders = @(); $projects = @(); if (-not @($Wanted.projects).Count) { Impossible 'No project was named.' }
  foreach ($p in @($Wanted.projects)) {
    $f = Resolve-Folder $p.path; Assert-Folder $f $person; $folders += $f; $linked = @()
    foreach ($l in @($p.linkedFolders | Where-Object { $_ })) { $x = Resolve-Folder $l; Assert-Folder $x $person; $folders += $x; $linked += [ordered]@{ path = $x.path; number = [ordered]@{ volume = $x.volume; file = $x.file } } }
    $e = [ordered]@{ folder = [ordered]@{ path = $f.path; number = [ordered]@{ volume = $f.volume; file = $f.file } }; account = $p.account }; if ($linked.Count) { $e.linkedFolders = $linked }; $projects += $e
  }
  foreach ($was in @($state.folders | Where-Object { $_ })) { if (-not ($folders | Where-Object { $_.volume -eq $was.volume -and $_.file -eq $was.file })) { Impossible "$($was.path) is protected and not in this list. Undo first to take it out." } }
  foreach ($a in $folders) { foreach ($b in $folders) { if ($a.file -ne $b.file -and [T3Native]::Inside($a.path, $b.path)) { Impossible "$($a.path) is inside $($b.path). Protect only the outer folder." } } }
  $t3 = if ($Wanted.t3Home) { [T3Native]::RealPath($Wanted.t3Home) }; $free = "$($Wanted.freeTime.folder)"
  if (-not $free -or -not $Wanted.freeTime.command) { Impossible 'What Free time starts, and its folder, are missing.' }
  foreach ($r in @($folders | ForEach-Object { $_.path }) + $person) { if ([T3Native]::Inside($free, $r) -or [T3Native]::Inside($r, $free)) { Impossible "The folder for Free time ($free) cannot be there." } }
  if ($t3 -and -not (@($folders | ForEach-Object { $_.path }) + $person | Where-Object { [T3Native]::Inside($t3, $_) })) { Refuse 'file-open' @{ file = $t3 } "T3's own folder is outside the person's folder" }
  $sids = @(@($state.account.sid) + @($state.earlier) | Where-Object { $_ })
  if (-not [T3Native]::Closed($person, $me, $sids)) { Refuse 'file-open' @{ file = $person } "the person's folder" }
  if ($t3) { $x = @([T3Native]::Scan($t3, $me, $sids, 100000) | Where-Object { $_[0] -ne 'link' })[0]; if ($x) { Refuse 'file-open' @{ file = $x[1] } "in T3's own folder" } }
  if (-not [T3Native]::OnlyAdministratorsWrite($Root)) { Impossible "Others than administrators may write in $Root." }
  # Questions only the person can answer: links out of the project, and old copies Windows keeps of the drive.
  $script:State = [pscustomobject]@{ folders = $folders; profile = $person; leftOpen = @($Wanted.leftOpen | Where-Object { $_ } | ForEach-Object { $r = [T3Native]::RealPath($_); if ($r) { $r } else { $_ } }) }
  $scans = @{}; foreach ($f in $folders) { $scans[$f.path] = [T3Native]::Scan($f.path, $me, $sids, 1000000) }
  $links = @($folders | ForEach-Object { Open-Links $scans[$_.path] }); $wasOpen = @($folders | Where-Object { @($scans[$_.path] | Where-Object { $_[0] -ne 'link' }).Count })
  $copies = @(); if ($wasOpen.Count -or $state.copiesPending) { $copies = @(Copies @($folders | ForEach-Object { $_.mount })) }
  if ($links.Count -or ($copies.Count -and -not $Wanted.removeOldCopies)) {
    return [ordered]@{ done = $false; questions = [ordered]@{ links = @($links | Select-Object -First 200); oldCopies = $copies.Count } }
  }

  Step 'note'; Hold-Lock
  $keep = @{}; foreach ($w in @($state.folders | Where-Object { $_ })) { $keep["$($w.volume)-$($w.file)"] = $w.saved }
  $script:State = [pscustomobject][ordered]@{
    version = 1; phase = 'setting-up'; person = $me; profile = $person; account = [ordered]@{ name = $AccountName; sid = "$($state.account.sid)" }; earlier = @($state.earlier | Where-Object { $_ })
    folders = @($folders | ForEach-Object { [ordered]@{ path = $_.path; volume = $_.volume; file = $_.file; saved = "$($keep["$($_.volume)-$($_.file)"])" } })
    above = @(@($state.above) + @(Above (@($folders | ForEach-Object { $_.path }) + $person)) | Where-Object { $_ } | Select-Object -Unique)
    leftOpen = $script:State.leftOpen; freeFolder = $free; madeList = [bool]($state.madeList -or (-not $state -and -not (Test-Path $SignInList))); copiesPending = [bool]($wasOpen.Count -or $state.copiesPending); tasks = [ordered]@{}
  }
  Save-State
  if ($script:State.account.sid -and (Get-LocalUser -SID $script:State.account.sid -ErrorAction SilentlyContinue)) { Step 'quiet'; if (Silence $script:State.account.sid) { Refuse 'stop-not-confirmed' } }
  WriteWhole "$Dir\program.ps1" $script:Program
  Step 'save'
  foreach ($f in $script:State.folders) { if (-not $f.saved) { $n = "rights-$($f.volume)-$($f.file).txt"; if (-not (Test-Path -LiteralPath "$Dir\$n")) { [void][T3Native]::Save($f.path, "$Dir\$n") }; $f.saved = $n; Save-State } }
  Step 'account'; $password = Make-Account; $sid = $script:State.account.sid; $all = @(FreeSids)
  # Free time may read the program and the list of what to try, nothing else of this folder.
  WriteWhole "$Dir\test.json" (ToJson ([ordered]@{ closed = @(@(Roots) + $person + $Dir); above = @(Above (@(Roots) + $person)) }))
  foreach ($n in 'program.ps1', 'test.json') { Set-Rights "$Dir\$n" "O:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FRFX;;;$me)(A;;FRFX;;;$sid)" }
  Step 'close'
  foreach ($p in Roots) { $stuck = @([T3Native]::Close($p, $me, $sid, $all) | Where-Object { $_[0] -eq 'stuck' })[0]; if ($stuck) { Refuse 'file-open' @{ file = $stuck[1] } 'its rights cannot be changed' } }
  Step 'above'; foreach ($d in $script:State.above) { if (-not (Test-Path -LiteralPath $d)) { continue }; if (-not [T3Native]::SetLine($d, $sid, $all, $true)) { throw "cannot write the rights of $d" } }
  if ($script:State.copiesPending) { Step 'copies'; foreach ($c in Copies @($folders | ForEach-Object { $_.mount })) { if ($copies.ID -contains $c.ID) { $c | Remove-CimInstance } }; $script:State.copiesPending = $false; Save-State }
  Step 'free folder'; New-Item -ItemType Directory -Force $free | Out-Null
  $acl = [IO.Directory]::GetAccessControl($free, 'Access'); foreach ($x in @($all | Where-Object { $_ -ne $sid })) { $acl.PurgeAccessRules([Security.Principal.SecurityIdentifier]$x) }
  $acl.SetAccessRule((New-Object Security.AccessControl.FileSystemAccessRule ([Security.Principal.SecurityIdentifier]$sid), 'Modify', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
  $acl.SetAccessRule((New-Object Security.AccessControl.FileSystemAccessRule ([Security.Principal.SecurityIdentifier]$me), 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
  [IO.Directory]::SetAccessControl($free, $acl)
  # Windows signs the account in once to keep its password with the tasks, so it is on from here. Everything is closed by now.
  Step 'tasks'; [void]@(Remove-OwnTasks $sid); Enable-LocalUser -SID $sid; Make-Tasks $password $Wanted.freeTime; Save-State
  Step 'check'; $good = Check -Finishing
  Step 'record'
  $accounts = [ordered]@{ person = $me; freeTime = $sid }; if (@($script:State.earlier).Count) { $accounts.earlierFreeTime = @($script:State.earlier) }
  $server = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\ProductOptions').ProductType -ne 'WinNT'
  WriteWhole $Record (ToJson ([ordered]@{ version = 1; organization = $Organization; protectedProjects = [ordered]@{ version = 1; checkVersion = $CheckVersion; host = $(if ($server) { 'windows-server' } else { 'windows-pc' }); accounts = $accounts; projects = $projects } }))
  Set-Rights $Record 'O:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FRFX;;;BU)'
  $script:State.phase = 'done'; Save-State; Step 'done'
  [ordered]@{ done = $true; check = $good }
}

# ---------------------------------------------------------------- undo

# What Windows made for the account when it first ran. Once the account has run, Windows' own profile service holds its
# settings until the computer starts again, and no program can end that: then the folder goes at that start.
function Remove-AccountFolder([string]$Sid) {
  $p = Get-CimInstance Win32_UserProfile | Where-Object { $_.SID -eq $Sid }; if (-not $p) { return }
  try { $p | Remove-CimInstance -ErrorAction Stop; return } catch { Step "account folder: $($_.Exception.Message)" }
  [T3Native]::DeleteTreeLater($p.LocalPath); $script:State | Add-Member -Force atNextStart $true; Save-State; Remove-Item -Recurse -Force "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$Sid" -ErrorAction SilentlyContinue
  Step "at the next start: $($p.LocalPath)"
}
# The saved rights go only after everything they are needed for.
function Clean-Up {
  Get-ChildItem -LiteralPath $Dir -Force | Where-Object { $_.Name -notin 'state.json', 'lock' -and $_.Name -notlike 'native-*.dll' } | Remove-Item -Recurse -Force
  Remove-Item -LiteralPath $StateFile -Force; Get-ChildItem -LiteralPath $Dir -Filter 'native-*.dll' | ForEach-Object { [T3Native]::DeleteLater($_.FullName) }
  [T3Native]::DeleteLater($Dir); Step 'done'
}
function Undo {
  if (-not (IsAdministrator)) { Impossible 'Undoing needs an administrator.' }
  $r = Read-OwnRecord; $script:State = Read-State
  if (-not $script:State) { if ($r) { Refuse 'record-unreadable' @{} 'the record is there, what setup changed is not' }; return [ordered]@{ undone = $true; left = @(); atNextStart = $false } }
  Hold-Lock; $s = $script:State; $left = @(); if ($s.phase -eq 'undone') { Clean-Up; return [ordered]@{ undone = $true; left = $left; atNextStart = [bool]$s.atNextStart } }
  $s.phase = 'undoing'; Save-State; $all = @(FreeSids)
  $user = if ($s.account.sid) { Get-LocalUser -SID $s.account.sid -ErrorAction SilentlyContinue } else { Get-LocalUser $AccountName -ErrorAction SilentlyContinue | Where-Object { $_.Description -eq $AccountText.Substring(0, [Math]::Min(48, $AccountText.Length)) } }
  if ($user -and -not $s.account.sid) { $all += $user.SID.Value }
  Step 'quiet'; if ($user -and (Silence $user.SID.Value)) { Refuse 'stop-not-confirmed' }
  Step 'rights'
  foreach ($f in @($s.folders)) {
    if (-not $f.saved) { continue }; $now = [T3Native]::Facts($f.path)
    if (-not $now -or $now[0] -ne $f.volume -or $now[1] -ne $f.file) { $left += "$($f.path) was moved or replaced: its rights stay as they are"; continue }
    foreach ($x in [T3Native]::Restore($f.path, "$Dir\$($f.saved)")) { $left += $x }
  }
  Step 'above'; if ($all.Count) { foreach ($d in @($s.above)) { if ((Test-Path -LiteralPath $d) -and -not [T3Native]::SetLine($d, $all[0], $all, $false)) { $left += $d } } }
  if ($s.freeFolder -and (Test-Path -LiteralPath $s.freeFolder)) {
    # The projects of Free time are the person's work: they stay.
    $acl = [IO.Directory]::GetAccessControl($s.freeFolder, 'Access'); foreach ($x in $all) { $acl.PurgeAccessRules([Security.Principal.SecurityIdentifier]$x) }; [IO.Directory]::SetAccessControl($s.freeFolder, $acl)
  }
  Step 'tasks'; foreach ($t in @(Get-ScheduledTask -TaskPath $Tasks -ErrorAction SilentlyContinue)) { $t | Unregister-ScheduledTask -Confirm:$false }
  if ($user) { [void]@(Remove-OwnTasks $user.SID.Value) }
  $svc = New-Object -ComObject Schedule.Service; $svc.Connect(); try { $svc.GetFolder('\').DeleteFolder($Tasks.Trim('\'), 0) } catch {}
  Step 'account'
  foreach ($x in $all) { foreach ($n in @('SeBatchLogonRight') + $Denied) { [T3Native]::Right($x, $n, $false) } }
  Remove-ItemProperty $SignInList -Name $AccountName -ErrorAction SilentlyContinue
  if ($s.madeList) { foreach ($k in $SignInList, (Split-Path $SignInList)) { $i = Get-Item $k -ErrorAction SilentlyContinue; if ($i -and -not $i.ValueCount -and -not $i.SubKeyCount) { Remove-Item $k } } }
  foreach ($x in $all) { Remove-AccountFolder $x }
  if ($user) { Remove-LocalUser -SID $user.SID }
  Step 'record'; Remove-Item -LiteralPath $Record -Force -ErrorAction SilentlyContinue
  $s.phase = 'undone'; Save-State; Clean-Up
  [ordered]@{ undone = $true; left = $left; atNextStart = [bool]$s.atNextStart }
}

# ---------------------------------------------------------------- start

$script:Program = if ($global:T3Program) { $global:T3Program } elseif ($PSCommandPath) { [IO.File]::ReadAllText($PSCommandPath) }
if ($Code -notmatch '^\d{1,9}$') { $Code = '0' }
if ($Action -eq 'task-test') {
  # Runs as Free time: every one of these must be refused. 0 refused, 1 too powerful, 2 could not tell, 3 and up the place that opened.
  $r = 2
  try {
    $list = [IO.File]::ReadAllText("$Dir\test.json") | ConvertFrom-Json; $r = 0; $i = 3
    $refused = { param($Work) try { & $Work | Out-Null; $false } catch { $e = $_.Exception; while ($e.InnerException) { $e = $e.InnerException }; if ($e -isnot [UnauthorizedAccessException]) { $script:Odd = $true }; $true } }
    foreach ($p in $list.closed) {
      if (-not (& $refused { [IO.Directory]::GetFileSystemEntries($p) }) -or -not (& $refused { $f = "$p\t3-try-$Code"; [IO.File]::WriteAllText($f, 'x'); [IO.File]::Delete($f) })) { $r = $i; break }; $i++
    }
    if ($r -eq 0) { foreach ($p in $list.above) { if (-not (& $refused { [IO.Directory]::GetFileSystemEntries($p) })) { $r = $i; break }; $i++ } }
    if ($r -eq 0 -and $script:Odd) { $r = 2 }
    $id = [Security.Principal.WindowsIdentity]::GetCurrent(); $own = $id.User.Value; $machine = $own.Substring(0, $own.LastIndexOf('-'))
    foreach ($g in $id.Groups) { if (($g.Value -like 'S-1-5-32-*' -and $g.Value -ne 'S-1-5-32-545') -or ($g.Value -like "$machine-*" -and $g.Value -ne "$machine-513")) { $r = 1 } }
    if (& "$env:SystemRoot\System32\whoami.exe" /priv | Select-String 'Se(Backup|Restore|TakeOwnership|Debug|Tcb|LoadDriver|ManageVolume|CreateToken|AssignPrimaryToken|Security|Impersonate|Relabel)Privilege') { $r = 1 }
  } catch { $r = 2 }
  [Environment]::Exit([int]$Code * 64 + [Math]::Min($r, 63))
}
if ($Action -in 'task-stop', 'task-allow') {
  # Runs as the system. It answers in T3's own folder, where nobody else writes.
  $script:State = Read-State; $sid = $script:State.account.sid
  if ($Action -eq 'task-stop') { $left = Silence $sid; WriteWhole "$Dir\stopped.json" (ToJson ([ordered]@{ code = $Code; left = $left })) }
  elseif ($script:State.phase -eq 'done') { $gone = @(Remove-OwnTasks $sid); Enable-LocalUser -SID $sid; WriteWhole "$Dir\allowed.json" (ToJson ([ordered]@{ code = $Code; removed = $gone })) }
  exit 0
}

$exit = 0
try {
  $wanted = if ($InputText) { $InputText | ConvertFrom-Json } elseif ($InputFile) { [IO.File]::ReadAllText($InputFile) | ConvertFrom-Json } else { [pscustomobject]@{} }
  if ($Action -in 'setup', 'undo' -and (IsAdministrator)) { Make-OwnFolder $(if ($wanted.person) { "$($wanted.person)" } else { MySid }) }
  Load-Native; if (IsAdministrator) { [T3Native]::Privileges() }
  $answer = switch ($Action) {
    'setup' { Setup $wanted }
    'check' { Check }
    'repair' {
      try { $script:State = Read-State } catch { Refuse 'record-unreadable' @{} "$_" }; if (-not $script:State -or $script:State.phase -ne 'done') { Refuse 'setup-not-finished' }
      $did = @(foreach ($f in $script:State.folders) {
        $now = [T3Native]::Facts($f.path); if (-not $now -or $now[0] -ne $f.volume -or $now[1] -ne $f.file) { Refuse 'folder-changed' @{ folder = $f.path } }
        [T3Native]::Close($f.path, $script:State.person, $script:State.account.sid, @(FreeSids)) | Where-Object { $_[1] -ne $f.path }
      })
      $c = Check; $c.repaired = $did.Count; $c
    }
    'stop' { $script:State = Read-State; if (-not $script:State) { Refuse 'setup-not-finished' }; Stop-Free }
    'allow' { Allow-Free }
    'undo' { Undo }
  }
} catch {
  $exit = 1
  $answer = if ($script:NotPossible) { [ordered]@{ closed = $false; notPossible = $script:NotPossible } }
  elseif ($script:Refusal) { [ordered]@{ closed = $false; reason = $script:Refusal; detail = $script:Detail } }
  else { $exit = 2; [ordered]@{ closed = $false; error = "$($_.Exception.Message) ($($_.InvocationInfo.ScriptLineNumber))" } }
  # Setup that did not get to its end leaves Free time switched off.
  if ($Action -eq 'setup' -and $script:Lock -and $script:State.account.sid) { Disable-LocalUser -SID $script:State.account.sid -ErrorAction SilentlyContinue }
} finally { if ($script:Lock) { $script:Lock.Dispose(); Remove-Item -LiteralPath "$Dir\lock" -Force -ErrorAction SilentlyContinue } }
# A clean undo leaves no folder to answer in: its exit code says it all. 0 all gone, 5 the account's folder goes at the next start.
if ($Action -eq 'undo' -and $exit -eq 0) { $exit = if (@($answer.left).Count) { 4 } elseif ($answer.atNextStart) { 5 } else { 0 } }
$text = ToJson $answer
if ($Reply -match '^[0-9a-f]{32}$' -and -not ($Action -eq 'undo' -and $exit -in 0, 5) -and (Test-Path -LiteralPath $Dir)) { WriteWhole "$Dir\reply-$Reply.json" $text }
[Console]::Out.WriteLine($text); exit $exit
