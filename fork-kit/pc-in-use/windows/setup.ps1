# Installs the reporter of fork-kit/pc-in-use for the signed-in Windows user (README.md, "On the PC"). No administrator.
#   powershell -ExecutionPolicy Bypass -File setup.ps1               build it, start it, and at every sign-in
#   powershell -ExecutionPolicy Bypass -File setup.ps1 -Look         what it sees now, and which rule says so (sends nothing)
#   powershell -ExecutionPolicy Bypass -File setup.ps1 -Uninstall    stop it and take it away; config.txt stays
# Safe to run again, and after a stop at any step. Write config.txt first: without it nothing is installed.
# Install from the signed-in desktop: a shell without one (ssh, a service) cannot start a program there, nor see its games.
param([switch]$Look, [switch]$Uninstall)
$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Home1 = Join-Path $env:LOCALAPPDATA 'pc-in-use'
$Exe = Join-Path $Home1 'pc-in-use.exe'
$LookExe = Join-Path $Home1 'pc-in-use-look.exe'
$Lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'pc-in-use.lnk'

function Get-Reporter {
  # by its full path, so no other program of that name
  Get-Process pc-in-use -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Exe }
}

function Stop-Reporter {
  # it may be stopped at any moment (it holds no file open)
  foreach ($p in @(Get-Reporter)) {
    $p.Kill()
    if (-not $p.WaitForExit(10000)) { throw 'the running reporter did not stop' }
  }
}

function Test-Desktop {
  $mine = (Get-Process -Id $PID).SessionId
  @(Get-Process explorer -ErrorAction SilentlyContinue | Where-Object { $_.SessionId -eq $mine }).Count -gt 0
}

function Start-Reporter {
  # The desktop opens the sign-in shortcut, as at sign-in. A child of this setup would end with the session that ran it.
  $opener = Start-Process explorer.exe -ArgumentList "`"$Lnk`"" -PassThru
  for ($i = 0; $i -lt 20 -and -not @(Get-Reporter); $i++) { Start-Sleep -Seconds 1 }
  Start-Sleep -Seconds 3
  $up = @(Get-Reporter)
  if ($up.Count -ne 1) { throw "$($up.Count) reporters run, not 1: run this again" }
  $parent = (Get-CimInstance Win32_Process -Filter "ProcessId=$($up[0].Id)").ParentProcessId
  if ($parent -eq $PID -or $parent -eq $opener.Id) {
    throw "the reporter runs, but may end with this session: end pc-in-use.exe in Task Manager and open $Lnk by hand"
  }
}

if ($Look) { & $LookExe; exit $LASTEXITCODE }
if ($Uninstall) {
  if (Test-Path $Lnk) { Remove-Item $Lnk }
  Stop-Reporter
  foreach ($f in @($Exe, $LookExe, "$Exe.new.exe", "$LookExe.new.exe")) { if (Test-Path $f) { Remove-Item $f } }
  'Taken away. Every reader now says unknown, so this PC takes no work: turn its config off there too.'
  exit 0
}
$Config = Join-Path $Home1 'config.txt'
if (-not (Test-Path $Config)) { throw "write $Config first (README.md, On the PC)" }
if (-not (Test-Desktop)) { throw 'run this from the signed-in desktop (not over ssh); nothing was changed' }
$Csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $Csc)) { throw "the C# compiler of Windows is not at $Csc" }
foreach ($b in @(@('exe', $LookExe), @('winexe', $Exe))) {
  & $Csc /nologo "/target:$($b[0])" /optimize+ "/out:$($b[1]).new.exe" (Join-Path $Here 'PcInUse.cs')
  if ($LASTEXITCODE -ne 0) { throw 'the build failed (its lines above); what was installed is untouched' }
}
Stop-Reporter
foreach ($f in @($LookExe, $Exe)) { Move-Item -Force "$f.new.exe" $f }
'What it sees now:'
& $LookExe
if ($LASTEXITCODE -ne 0) { throw "it cannot look (the line above; a wrong line in $Config?): not started" }
$S = (New-Object -ComObject WScript.Shell).CreateShortcut($Lnk)
$S.TargetPath = $Exe; $S.WorkingDirectory = $Home1; $S.Save()
Start-Reporter
'The reporter runs, and starts at every sign-in.'
