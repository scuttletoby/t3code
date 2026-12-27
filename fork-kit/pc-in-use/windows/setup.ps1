# Installs the reporter of fork-kit/pc-in-use for the signed-in Windows user (README.md, "On the PC"). No administrator.
#   powershell -ExecutionPolicy Bypass -File setup.ps1               build it, start it, and keep it running
#   powershell -ExecutionPolicy Bypass -File setup.ps1 -Look         what it sees now, and which rule says so (sends nothing)
#   powershell -ExecutionPolicy Bypass -File setup.ps1 -Uninstall    stop it and take it away; config.txt stays
# Safe to run again, and after a stop at any step. Write config.txt first: without it nothing is installed.
# Only the scheduled task starts the reporter: a child of this setup would end with the session that ran it.
param([switch]$Look, [switch]$Uninstall)
$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Home1 = Join-Path $env:LOCALAPPDATA 'pc-in-use'
$Exe = Join-Path $Home1 'pc-in-use.exe'
$LookExe = Join-Path $Home1 'pc-in-use-look.exe'
$Log = Join-Path $Home1 'pc-in-use.log'
$Running = Join-Path $Home1 'pc-in-use.running'
$VersionCs = Join-Path $Home1 'version.cs'
$Me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$Task = "pc-in-use $([Environment]::UserName)"        # one list of tasks for all users of a PC
$OldLnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'pc-in-use.lnk'       # how it started before the task

function Get-Reporter {
  # by its full path, so no other program of that name
  Get-Process pc-in-use -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Exe }
}

function Stop-Reporter {
  # also one started by hand or by the old shortcut; it may be stopped at any moment (it holds no file open)
  $up = @(Get-Reporter)
  foreach ($p in $up) {
    try { $p.Kill() } catch { }        # it may just have ended by itself
    if (-not $p.WaitForExit(10000)) { throw 'the running reporter did not stop' }
  }
  if ($up.Count) {
    if (Test-Path $Running) { Remove-Item $Running }
    Add-Content $Log ([DateTime]::UtcNow.ToString('s') + 'Z end: stopped by setup')
  }
}

function Register-Reporter {
  # The first trigger starts it at sign-in. The second brings it back within a minute, however it ended; while one runs
  # it does nothing (IgnoreNew). Windows' own restart-on-failure gives up after a number of tries.
  # As XML: the cmdlets' words for a repeat without an end differ between versions of Windows.
  $program, $folder = $Exe, $Home1 | ForEach-Object { [Security.SecurityElement]::Escape($_) }
  $xml = @"
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Says whether this PC is in use (fork-kit/pc-in-use)</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><UserId>$Me</UserId></LogonTrigger>
    <TimeTrigger>
      <Repetition><Interval>PT1M</Interval></Repetition>
      <StartBoundary>2020-01-01T00:00:00</StartBoundary><Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals><Principal id="Author">
    <UserId>$Me</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel>
  </Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
  </Settings>
  <Actions Context="Author"><Exec><Command>$program</Command><WorkingDirectory>$folder</WorkingDirectory></Exec></Actions>
</Task>
"@
  Register-ScheduledTask -TaskName $Task -Xml $xml -Force | Out-Null
}

function Start-Reporter {
  Start-ScheduledTask -TaskName $Task
  for ($i = 0; $i -lt 20 -and -not @(Get-Reporter); $i++) { Start-Sleep -Seconds 1 }
  Start-Sleep -Seconds 3
  $up, $state = @(Get-Reporter).Count, (Get-ScheduledTask -TaskName $Task).State
  if ($up -ne 1 -or $state -ne 'Running') {
    throw "installed, but $up reporters run and the task is $state, not 1 and Running. Is the user signed in? See $Log"
  }
}

if ($Look) { & $LookExe; exit $LASTEXITCODE }
if ($Uninstall) {
  if (Get-ScheduledTask -TaskName $Task -ErrorAction SilentlyContinue) { Unregister-ScheduledTask -TaskName $Task -Confirm:$false }
  if (Test-Path $OldLnk) { Remove-Item $OldLnk }
  Stop-Reporter
  foreach ($f in @($Exe, $LookExe, "$Exe.new.exe", "$LookExe.new.exe", $VersionCs, $Running, $Log, (Join-Path $Home1 'pc-in-use.old.log'))) {
    if (Test-Path $f) { Remove-Item $f }
  }
  'Taken away. Every reader now says unknown: turn its config off there too.'
  exit 0
}
$Config = Join-Path $Home1 'config.txt'
if (-not (Test-Path $Config)) { throw "write $Config first (README.md, On the PC)" }
$Csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $Csc)) { throw "the C# compiler of Windows is not at $Csc" }
$Source = Join-Path $Here 'PcInUse.cs'
$Version = (Get-FileHash $Source -Algorithm SHA256).Hash.Substring(0, 8).ToLowerInvariant()
Set-Content $VersionCs "[assembly: System.Reflection.AssemblyInformationalVersion(`"$Version`")]"
foreach ($b in @(@('exe', $LookExe), @('winexe', $Exe))) {
  & $Csc /nologo "/target:$($b[0])" /optimize+ "/out:$($b[1]).new.exe" $Source $VersionCs
  if ($LASTEXITCODE -ne 0) { throw 'the build failed (its lines above); what was installed is untouched' }
}
Register-Reporter                       # refused: what was installed still runs. From here on it comes back by itself
if (Test-Path $OldLnk) { Remove-Item $OldLnk }
for ($try = 1; ; $try++) {
  Stop-Reporter
  try {
    foreach ($f in @($LookExe, $Exe)) { if (Test-Path "$f.new.exe") { Move-Item -Force "$f.new.exe" $f } }
    break
  } catch { if ($try -eq 5) { throw } } # the task's minute came round in between and holds the file
}
'What it sees now (nothing, over ssh):'
& $LookExe
if ($LASTEXITCODE -ne 0) { throw "it cannot look (the line above; a wrong line in $Config?): it runs within a minute once that is right" }
Start-Reporter
"The reporter runs (version $Version). It starts at sign-in and comes back within a minute. Its log: $Log"
