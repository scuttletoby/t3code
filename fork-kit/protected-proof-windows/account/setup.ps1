# Research for #3229, disposable hosted Windows runner only. Adds a standard account that works without a desktop.
param([string]$Action, [string]$Folder)
$ErrorActionPreference = "Stop"
if (-not $env:GITHUB_ACTIONS) { throw "disposable Windows only" }
$Name = "t3-free"; $Task = "T3FreeTime"; $Base = "C:\T3FreeTime"; $Keep = "C:\ProgramData\T3Protect"
Add-Type -TypeDefinition @"
using System; using System.IO; using System.Collections.Generic; using System.Runtime.InteropServices; using System.Security.AccessControl; using System.Security.Principal;
public static class Lab {
  [StructLayout(LayoutKind.Sequential)] struct LUS { public ushort Length, Max; public IntPtr Buffer; }
  [StructLayout(LayoutKind.Sequential)] struct LOA { public int Length; public IntPtr Root, Name; public int Attr; public IntPtr Sd, Qos; }
  [DllImport("advapi32")] static extern uint LsaOpenPolicy(IntPtr sys, ref LOA a, int access, out IntPtr h);
  [DllImport("advapi32")] static extern uint LsaAddAccountRights(IntPtr h, byte[] sid, LUS[] r, int n);
  [DllImport("advapi32")] static extern uint LsaRemoveAccountRights(IntPtr h, byte[] sid, bool all, LUS[] r, int n);
  public static uint Right(string sid, string right, bool add) {
    var s = new SecurityIdentifier(sid); var b = new byte[s.BinaryLength]; s.GetBinaryForm(b, 0);
    var a = new LOA(); a.Length = Marshal.SizeOf(a); IntPtr h; uint e = LsaOpenPolicy(IntPtr.Zero, ref a, 0xF0FFF, out h); if (e != 0) return e;
    var u = new LUS { Length = (ushort)(right.Length * 2), Max = (ushort)(right.Length * 2 + 2), Buffer = Marshal.StringToHGlobalUni(right) };
    return add ? LsaAddAccountRights(h, b, new[] { u }, 1) : LsaRemoveAccountRights(h, b, false, new[] { u }, 1);
  }
  // Everything below the folder whose permissions let in an account that is not on the list. Links are reported, never followed.
  public static List<string> Scan(string root, string[] allowed) {
    var ok = new HashSet<string>(allowed); var bad = new List<string>(); var todo = new Stack<string>(); todo.Push(root);
    while (todo.Count > 0) {
      var dir = todo.Pop(); Check(dir, true, ok, bad);
      foreach (var e in new DirectoryInfo(dir).EnumerateFileSystemInfos()) {
        if ((e.Attributes & FileAttributes.ReparsePoint) != 0) { bad.Add("link " + e.FullName); continue; }
        if ((e.Attributes & FileAttributes.Directory) != 0) todo.Push(e.FullName); else Check(e.FullName, false, ok, bad);
      }
    }
    return bad;
  }
  [DllImport("advapi32", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool SetFileSecurityW(string f, int info, byte[] sd);
  // The rights of every file exactly as they are, flags included; written back without Windows passing anything on by itself.
  static IEnumerable<string> All(string root) {
    var todo = new Stack<string>(); todo.Push(root); yield return root;
    while (todo.Count > 0) foreach (var e in new DirectoryInfo(todo.Pop()).EnumerateFileSystemInfos()) {
      if ((e.Attributes & FileAttributes.ReparsePoint) != 0) continue;
      yield return e.FullName; if ((e.Attributes & FileAttributes.Directory) != 0) todo.Push(e.FullName);
    }
  }
  public static int Save(string root, string file) { int n = 0; using (var w = new StreamWriter(file)) foreach (var p in All(root)) {
      FileSystemSecurity s = Directory.Exists(p) ? (FileSystemSecurity)new DirectorySecurity(p, AccessControlSections.Access) : new FileSecurity(p, AccessControlSections.Access);
      w.WriteLine(p.Substring(root.Length) + "\t" + s.GetSecurityDescriptorSddlForm(AccessControlSections.Access)); n++; } return n; }
  // Windows drops the mark "inherited from above" unless it is asked for in the same call.
  public static ControlFlags Keep(ControlFlags f) { return (f & ControlFlags.DiscretionaryAclAutoInherited) != 0 ? f | ControlFlags.DiscretionaryAclAutoInheritRequired : f; }
  public static string Restore(string root, string file) { int ok = 0, gone = 0, bad = 0; foreach (var l in File.ReadLines(file)) {
      var i = l.LastIndexOf('\t'); var p = root + l.Substring(0, i); if (!File.Exists(p) && !Directory.Exists(p)) { gone++; continue; }
      var d = new RawSecurityDescriptor(l.Substring(i + 1)); d.SetFlags(Keep(d.ControlFlags)); var b = new byte[d.BinaryLength]; d.GetBinaryForm(b, 0);
      // Protected or not is said in the call itself: 0x20000000 takes rights from above, 0x80000000 does not.
      int info = 4 | ((d.ControlFlags & ControlFlags.DiscretionaryAclProtected) != 0 ? unchecked((int)0x80000000) : 0x20000000);
      if (SetFileSecurityW(p, info, b)) ok++; else bad++; } return "restored " + ok + " gone " + gone + " failed " + bad; }
  // Clears rights of their own below the folder. What may not be changed (made by the free-time account) is replaced by a copy.
  public static List<string> Fix(string root, string[] allowed) {
    var said = new List<string>(); int cleared = 0;
    for (int round = 0; round < 3; round++) { var bad = Scan(root, allowed); int n = 0;
      foreach (var x in bad) { if (!x.StartsWith("open ")) continue; var p = x.Substring(5); if (p == root) { said.Add("the folder itself is open"); continue; } n++;
        try { if (Directory.Exists(p)) { var d = new DirectorySecurity(); d.SetAccessRuleProtection(false, false); Directory.SetAccessControl(p, d); }
              else { var f = new FileSecurity(); f.SetAccessRuleProtection(false, false); File.SetAccessControl(p, f); } cleared++; }
        catch (UnauthorizedAccessException) { if (File.Exists(p)) { File.Copy(p, p + ".t3new"); File.Delete(p); File.Move(p + ".t3new", p); said.Add("replaced " + p); } else said.Add("cannot change " + p); } }
      if (n == 0) break; }
    said.Add("cleared " + cleared); return said; }
  static void Check(string p, bool dir, HashSet<string> ok, List<string> bad) {
    FileSystemSecurity s = dir ? (FileSystemSecurity)new DirectorySecurity(p, AccessControlSections.Access) : new FileSecurity(p, AccessControlSections.Access);
    foreach (FileSystemAccessRule r in s.GetAccessRules(true, true, typeof(SecurityIdentifier)))
      if (r.AccessControlType == AccessControlType.Allow && !ok.Contains(r.IdentityReference.Value)) { bad.Add("open " + p); return; }
  }
}
"@
$Me = if ($env:LAB_PERSON_SID) { $env:LAB_PERSON_SID } else { [Security.Principal.WindowsIdentity]::GetCurrent().User.Value }
$Sys = "C:\Program Files\T3Protect"
function FreeSid { (Get-LocalUser $Name -ErrorAction SilentlyContinue).SID.Value }
function Close-Folder {
    # The whole list is written, not changed: rights that carry no "inherited" mark would stay otherwise (seen on Windows 11).
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetSecurityDescriptorSddlForm("D:P(D;OICI;FA;;;$(FreeSid))(A;OICI;FA;;;$Me)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)", "Access")
    [IO.Directory]::SetAccessControl($Folder, $acl)
    [Lab]::Fix($Folder, @($Me, "S-1-5-18", "S-1-5-32-544"))
}
switch ($Action) {
  "install" {
    $bytes = New-Object byte[] 24; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $plain = if ($env:LAB_PW) { $env:LAB_PW } else { [Convert]::ToBase64String($bytes) + "aA1!" }; $pw = ConvertTo-SecureString $plain -AsPlainText -Force
    if (FreeSid) { Set-LocalUser $Name -Password $pw; Enable-LocalUser $Name } else { New-LocalUser $Name -Password $pw -PasswordNeverExpires -UserMayNotChangePassword -Description "T3 free-time agents" | Out-Null }
    $users = New-Object Security.Principal.SecurityIdentifier "S-1-5-32-545"
    try { Add-LocalGroupMember -SID $users -Member $Name } catch { if ($_.FullyQualifiedErrorId -notmatch "MemberExists") { throw } }
    $sid = FreeSid
    foreach ($r in "SeBatchLogonRight", "SeDenyInteractiveLogonRight", "SeDenyRemoteInteractiveLogonRight", "SeDenyNetworkLogonRight") { $e = [Lab]::Right($sid, $r, $true); if ($e) { throw "$r $e" } }
    New-Item -ItemType Directory -Force $Base, "$Base\out", "$Base\projects" | Out-Null
    icacls $Base /inheritance:r /grant:r "*${Me}:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "*${sid}:(OI)(CI)M" /Q | Out-Null
    $a = New-ScheduledTaskAction -Execute $env:LAB_NODE -Argument "C:\lab-tools\account\free.mjs" -WorkingDirectory $Base
    $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask $Task -Action $a -Settings $s -User "$env:COMPUTERNAME\$Name" -Password $plain -RunLevel Limited -Force | Out-Null
    # The person may start and stop it without being an administrator; the free-time account may not touch it.
    $svc = New-Object -ComObject Schedule.Service; $svc.Connect()
    $person = if ($env:LAB_PERSON_SID) { $env:LAB_PERSON_SID } else { $Me }
    $svc.GetFolder("\").GetTask($Task).SetSecurityDescriptor("D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;GRGX;;;$person)", 0)
  }
  "fixed" {
    # Two fixed tasks of the system: end everything of the free-time account, and let it start again. The person may only start them.
    New-Item -ItemType Directory -Force $Sys | Out-Null
    $sid = FreeSid
    @"
Disable-LocalUser -SID $sid
for (`$i = 0; `$i -lt 20; `$i++) {
  `$mine = @(Get-CimInstance Win32_Process | Where-Object { (Invoke-CimMethod -InputObject `$_ -MethodName GetOwnerSid -ErrorAction SilentlyContinue).Sid -eq '$sid' })
  if (`$mine.Count -eq 0) { if (`$quiet) { break }; `$quiet = `$true } else { `$quiet = `$false; `$mine | ForEach-Object { Stop-Process `$_.ProcessId -Force -ErrorAction SilentlyContinue } }
  Start-Sleep -Milliseconds 200
}
Set-Content 'C:\ProgramData\T3Protect\stopped.txt' "left=`$(`$mine.Count) rounds=`$i"
"@ | Set-Content "$Sys\stop.ps1"
    "Enable-LocalUser -SID $sid" | Set-Content "$Sys\allow.ps1"
    $svc = New-Object -ComObject Schedule.Service; $svc.Connect()
    foreach ($n in "stop", "allow") {
      $a = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$Sys\$n.ps1`""
      Register-ScheduledTask "T3Free-$n" -Action $a -User "SYSTEM" -RunLevel Highest -Force | Out-Null
      $svc.GetFolder("\").GetTask("T3Free-$n").SetSecurityDescriptor("D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;GRGX;;;$Me)", 0)
    }
  }
  "protect" {
    New-Item -ItemType Directory -Force $Keep | Out-Null
    $save = Join-Path $Keep "before.txt"
    if (-not (Test-Path $save)) { [void][Lab]::Save($Folder, "$save.part"); Move-Item "$save.part" $save }
    Close-Folder
  }
  "parents" {
    # The folders above: the free-time account may not rename or delete them, so nobody can put another folder in this place.
    $up = Split-Path $Folder
    while ($up -and $up -ne [IO.Path]::GetPathRoot($up)) { icacls $up /deny "*$(FreeSid):(DE,DC,WDAC,WO)" /Q; $up = Split-Path $up }
  }
  "quiet" {
    # The folders above the protected folder and above the person's profile: the free-time account may pass through, not list. Otherwise a watch on
    # C:\ tells it the names of changed files everywhere below. Written without walking the drive (SetFileSecurity does not pass rights on).
    Add-Type -Name Sd -Namespace Lab2 -MemberDefinition '[DllImport("advapi32",CharSet=CharSet.Unicode,SetLastError=true)]public static extern bool SetFileSecurityW(string f,int i,byte[] sd);'
    $sid = FreeSid; $all = @(); foreach ($p in $Folder -split ";") { $up = Split-Path $p; while ($up) { $all += $up; $up = Split-Path $up } }
    foreach ($d in $all | Select-Object -Unique) {
      $acl = Get-Acl $d; $raw = New-Object Security.AccessControl.RawSecurityDescriptor $acl.Sddl
      $raw.DiscretionaryAcl.InsertAce(0, (New-Object Security.AccessControl.CommonAce "None", "AccessDenied", 1, (New-Object Security.Principal.SecurityIdentifier $sid), $false, $null))
      $raw.SetFlags([Lab]::Keep($raw.ControlFlags)); $b = New-Object byte[] $raw.BinaryLength; $raw.GetBinaryForm($b, 0); "$d $([Lab2.Sd]::SetFileSecurityW($d, 4, $b))"
    }
  }
  "right" { [Lab]::Right($Folder, "SeBatchLogonRight", $true) }
  "scan" { @([Lab]::Scan($Folder, @($Me, "S-1-5-18", "S-1-5-32-544"))) | ForEach-Object { $_ } }
  "repair" { Close-Folder } # never "reset" the folder itself: that opens it
  "unprotect" {
    $save = Join-Path $Keep "before.txt"
    icacls $Folder /reset /T /C /L /Q | Out-Null
    [Lab]::Restore($Folder, $save); Remove-Item -Recurse $Keep
  }
  "remove" {
    Stop-ScheduledTask $Task -ErrorAction SilentlyContinue; Unregister-ScheduledTask $Task -Confirm:$false -ErrorAction SilentlyContinue
    $sid = FreeSid
    if ($sid) {
      Get-CimInstance Win32_Process | Where-Object { (Invoke-CimMethod -InputObject $_ -MethodName GetOwner -ErrorAction SilentlyContinue).User -eq $Name } | ForEach-Object { Stop-Process $_.ProcessId -Force -ErrorAction SilentlyContinue }
      foreach ($r in "SeBatchLogonRight", "SeDenyInteractiveLogonRight", "SeDenyRemoteInteractiveLogonRight", "SeDenyNetworkLogonRight") { [void][Lab]::Right($sid, $r, $false) }
      # Windows lets go of the account's settings a moment after its last program ended.
      for ($i = 0; $i -lt 15; $i++) {
        $profile_ = Get-CimInstance Win32_UserProfile | Where-Object SID -eq $sid
        if (-not $profile_) { break }
        try { $profile_ | Remove-CimInstance -ErrorAction Stop; "profile removed after $i waits"; break } catch { Start-Sleep 2 }
      }
      Remove-LocalUser $Name
    }
  }
}
