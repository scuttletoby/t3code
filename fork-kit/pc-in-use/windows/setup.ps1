# Installs the reporter of fork-kit/pc-in-use for the signed-in Windows user (README.md, "On the PC"). No administrator.
#   powershell -ExecutionPolicy Bypass -File setup.ps1               build it, start it, and at every sign-in
#   powershell -ExecutionPolicy Bypass -File setup.ps1 -Look         what it sees now, and which rule says so (sends nothing)
#   powershell -ExecutionPolicy Bypass -File setup.ps1 -Uninstall    stop it and take it away; config.txt stays
# Safe to run again, and after a stop at any step. Write config.txt first: without it nothing is installed.
param([switch]$Look, [switch]$Uninstall)
$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Home1 = Join-Path $env:LOCALAPPDATA 'pc-in-use'
$Exe = Join-Path $Home1 'pc-in-use.exe'
$LookExe = Join-Path $Home1 'pc-in-use-look.exe'
$Lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'pc-in-use.lnk'

function Stop-Reporter {
  # by its full path, so no other program of that name; it may be stopped at any moment (it holds no file open)
  foreach ($p in @(Get-Process pc-in-use -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Exe })) {
    $p.Kill()
    if (-not $p.WaitForExit(10000)) { throw 'the running reporter did not stop' }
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
Start-Process $Exe -WorkingDirectory $Home1
Start-Sleep -Seconds 3
if (-not (Get-Process pc-in-use -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Exe })) { throw 'the reporter did not stay up' }
'The reporter runs, and starts at every sign-in.'
