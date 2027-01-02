# Disposable hosted Windows runner only. One ordinary account for one project.
param([string]$Name, [string]$Project, [string]$Home_, [string]$Node, [string]$Here)
$ErrorActionPreference = "Stop"
if (-not $env:GITHUB_ACTIONS) { throw "hosted Windows runner only" }
Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices; using System.Security.Principal;
public static class Lab {
  [StructLayout(LayoutKind.Sequential)] struct LUS { public ushort Length, Max; public IntPtr Buffer; }
  [StructLayout(LayoutKind.Sequential)] struct LOA { public int Length; public IntPtr Root, Name; public int Attr; public IntPtr Sd, Qos; }
  [DllImport("advapi32")] static extern uint LsaOpenPolicy(IntPtr sys, ref LOA a, int access, out IntPtr h);
  [DllImport("advapi32")] static extern uint LsaAddAccountRights(IntPtr h, byte[] sid, LUS[] r, int n);
  public static uint Right(string sid, string right) {
    var s = new SecurityIdentifier(sid); var b = new byte[s.BinaryLength]; s.GetBinaryForm(b, 0);
    var a = new LOA(); a.Length = Marshal.SizeOf(a); IntPtr h; uint e = LsaOpenPolicy(IntPtr.Zero, ref a, 0xF0FFF, out h); if (e != 0) return e;
    var u = new LUS { Length = (ushort)(right.Length * 2), Max = (ushort)(right.Length * 2 + 2), Buffer = Marshal.StringToHGlobalUni(right) };
    return LsaAddAccountRights(h, b, new[] { u }, 1);
  }
}
"@
$bytes = New-Object byte[] 24; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
$plain = [Convert]::ToBase64String($bytes) + "aA1!"
New-LocalUser $Name -Password (ConvertTo-SecureString $plain -AsPlainText -Force) -PasswordNeverExpires -Description "lab" | Out-Null
Add-LocalGroupMember -SID "S-1-5-32-545" -Member $Name
$sid = (Get-LocalUser $Name).SID.Value
if ([Lab]::Right($sid, "SeBatchLogonRight")) { throw "right" }
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
New-Item -ItemType Directory -Force $Home_ | Out-Null
icacls $Home_ /inheritance:r /grant:r "*${me}:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "*${sid}:(OI)(CI)M" /Q | Out-Null
icacls $Project /grant "*${sid}:(OI)(CI)M" /T /Q | Out-Null
# Places every ordinary account may write: closed for this one. The drive itself without passing it on below (icacls would walk the whole drive).
Add-Type -Namespace Lab2 -Name Raw -MemberDefinition @"
[DllImport("advapi32", CharSet=CharSet.Unicode, SetLastError=true)] public static extern bool SetFileSecurityW(string p, int what, byte[] sd);
"@
foreach ($drive in "C:\", "D:\") {
  if (-not (Test-Path $drive)) { continue }
  $sddl = (Get-Acl $drive).GetSecurityDescriptorSddlForm("Access") -replace '^(D:[A-Z]*)', ('$1' + "(D;;0x116;;;$sid)")
  $sd = New-Object Security.AccessControl.RawSecurityDescriptor $sddl; $raw = New-Object byte[] $sd.BinaryLength; $sd.GetBinaryForm($raw, 0)
  if (-not [Lab2.Raw]::SetFileSecurityW($drive, 4, $raw)) { throw "drive $drive" }
}
# The folders on the way to the project: pass through and look at the folder itself, never list it.
for ($up = Split-Path $Project; $up -and $up.Length -gt 3; $up = Split-Path $up) {
  $sddl = (Get-Acl $up).GetSecurityDescriptorSddlForm("Access") -replace '^(D:[A-Z]*)((\(D;[^)]*\))*)', ('$1$2' + "(A;;0x1200A0;;;$sid)")
  $sd = New-Object Security.AccessControl.RawSecurityDescriptor $sddl; $raw = New-Object byte[] $sd.BinaryLength; $sd.GetBinaryForm($raw, 0)
  if (-not [Lab2.Raw]::SetFileSecurityW($up, 4, $raw)) { throw "folder $up" }
}
foreach ($place in "C:\ProgramData", "C:\Users\Public", "C:\Windows\Temp", "C:\Windows\Tasks") { icacls $place /deny "*${sid}:(OI)(CI)(WD,AD,WEA,WA)" /C /Q | Out-Null }
# A folder open to everyone on a drive: setup has to find each one and close it for this account. Here only the lab's own.
Get-ChildItem C:\ -Directory -Filter "lab-open-*" | ForEach-Object { icacls $_.FullName /deny "*${sid}:(OI)(CI)F" /T /C /Q | Out-Null }
$a = New-ScheduledTaskAction -Execute $Node -Argument "`"$Here\start.mjs`" `"$Home_`"" -WorkingDirectory $Home_
$s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 -MultipleInstances Queue -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask $Name -Action $a -Settings $s -User "$env:COMPUTERNAME\$Name" -Password $plain -RunLevel Limited -Force | Out-Null
