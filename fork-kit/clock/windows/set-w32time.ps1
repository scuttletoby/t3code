<#
.SYNOPSIS
  clock kit, Windows host: keep this PC's clock synced by the Windows Time service (w32time) with real NTP peers
  (fork-kit/clock/README.md, Install: Windows). Run in an elevated PowerShell (5.1 or later); safe to run again.

.DESCRIPTION
  w32time starts automatically (no trigger start, which leaves it stopped on a PC outside a domain), polls the
  given peers every 1024 s (SpecialPollInterval; the 0x9 flag on each peer), and resyncs once now. It exits 1 if
  w32time does not still run 10 s later. A WSL2 or Hyper-V guest takes its clock from this host, so this host must
  be right.

.PARAMETER Peers
  NTP peers with their w32time flags. Default: time.cloudflare.com,0x9 time.windows.com,0x9.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File set-w32time.ps1
#>
[CmdletBinding()]
param(
  [string[]]$Peers = @('time.cloudflare.com,0x9', 'time.windows.com,0x9')
)
$ErrorActionPreference = 'Stop'

function Test-Elevated {
  try {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole(
      [Security.Principal.WindowsBuiltInRole]::Administrator)
  } catch {
    return $false     # not Windows, or no Windows identity: never elevated
  }
}

function Invoke-Checked([string]$Exe, [string[]]$Arguments) {
  # Windows PowerShell 5.1 turns each stderr line of a native command into an error record; with 'Stop' that throws
  # even at exit 0. Here the exit code alone decides.
  $ErrorActionPreference = 'Continue'
  $out = & $Exe @Arguments 2>&1 | ForEach-Object { "$_" } | Out-String
  if ($LASTEXITCODE -ne 0) {
    throw "$Exe $($Arguments -join ' ') failed (exit $LASTEXITCODE): $($out.Trim())"
  }
  return $out.Trim()
}

# The service's triggers as the service manager has them (sc.exe qtriggerinfo). Every trigger line names its subtype
# GUID, in any display language, so the GUIDs are the count. `sc.exe triggerinfo w32time delete` fails (exit 87) when
# there is none, so the script deletes only when there are some.
function Get-TriggerCount {
  $out = Invoke-Checked 'sc.exe' @('qtriggerinfo', 'w32time')
  return ([regex]::Matches($out, '[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}')).Count
}

# Wait until w32time is in one of the given states; a clear error after $Seconds s
function Wait-W32Time([string[]]$Want, [int]$Seconds) {
  $end = (Get-Date).AddSeconds($Seconds)
  while ($true) {
    $status = "$((Get-Service w32time).Status)"
    if ($Want -contains $status) { return $status }
    if ((Get-Date) -ge $end) {
      throw "w32time is $status, not $($Want -join ' or '), after $Seconds s"
    }
    Start-Sleep -Milliseconds 500
  }
}

if (-not (Test-Elevated)) {
  [Console]::Error.WriteLine('set-w32time: run this in an elevated PowerShell (Run as administrator); nothing changed')
  exit 1
}
foreach ($peer in $Peers) {
  if ($peer -notmatch '^[A-Za-z0-9.:-]+(,0x[0-9A-Fa-f]+)?$') {
    [Console]::Error.WriteLine("set-w32time: '$peer' is not a peer (host,0x9); nothing changed")
    exit 1
  }
}
$peerList = $Peers -join ' '

try {
  # Automatic start, and no trigger start: with a trigger w32time starts only on domain join or network events and
  # then stops again, so a home PC drifts. Each step reads first and changes only what differs, so a second run, or
  # one after a run that stopped half-way, does the same as the first.
  if ("$((Get-Service w32time).StartType)" -ne 'Automatic') {
    Invoke-Checked 'sc.exe' @('config', 'w32time', 'start=', 'auto') | Out-Null
  }
  if ((Get-TriggerCount) -gt 0) {
    Invoke-Checked 'sc.exe' @('triggerinfo', 'w32time', 'delete') | Out-Null
    if ((Get-TriggerCount) -gt 0) {
      throw 'w32time still has a trigger start after sc.exe triggerinfo w32time delete'
    }
  }
  Write-Output 'w32time: start Automatic, no trigger start'

  $client = 'HKLM:\SYSTEM\CurrentControlSet\Services\W32Time\TimeProviders\NtpClient'
  $config = 'HKLM:\SYSTEM\CurrentControlSet\Services\W32Time\Config'
  Set-ItemProperty -Path $client -Name 'SpecialPollInterval' -Value 1024 -Type DWord
  Set-ItemProperty -Path $config -Name 'MinPollInterval' -Value 6 -Type DWord
  Set-ItemProperty -Path $config -Name 'MaxPollInterval' -Value 10 -Type DWord
  Write-Output 'w32time: SpecialPollInterval 1024 s, MinPollInterval 6, MaxPollInterval 10'

  # Always restart: a running w32time may be the one-shot run of the SynchronizeTime task
  # (`sc start w32time task_started`), which stops by itself after its next sync. A plain start runs until stopped.
  # A service still starting or stopping cannot take a stop, so wait for it to settle first; stopping a stopped
  # service does nothing.
  Wait-W32Time @('Running', 'Stopped') 60 | Out-Null
  Stop-Service w32time -Force
  Wait-W32Time @('Stopped') 60 | Out-Null
  Start-Service w32time
  Wait-W32Time @('Running') 60 | Out-Null
  Write-Output 'w32time: restarted'
  # w32tm /config /update hands the settings to the running service; the same settings again change nothing
  Invoke-Checked 'w32tm' @('/config', "/manualpeerlist:$peerList", '/syncfromflags:manual', '/update') | Out-Null
  Write-Output "w32time: peers $peerList (manual)"
} catch {
  [Console]::Error.WriteLine("set-w32time: $($_.Exception.Message) (safe to run again: each step reads first)")
  exit 1
}

# The settings are in: a resync that fails now (no network yet, a peer not answering) is a report line, and
# w32time syncs by itself at its next poll
try {
  Invoke-Checked 'w32tm' @('/resync', '/force') | Out-Null
  Write-Output 'w32time: resynced'
} catch {
  Write-Output "w32time: no resync now ($($_.Exception.Message)); it syncs at its next poll"
}

# What it shows now: a report only, never a reason to fail after the settings are in
Write-Output ''
try {
  Invoke-Checked 'w32tm' @('/query', '/status') | Write-Output
} catch {
  Write-Output "w32time status: $($_.Exception.Message)"
}
$first = ($Peers[0] -split ',')[0]
Write-Output ''
Write-Output "Offset from ${first} (one sample; it should be well under 1 s):"
try {
  Invoke-Checked 'w32tm' @('/stripchart', "/computer:$first", '/dataonly', '/samples:1') | Write-Output
} catch {
  Write-Output "no sample: $($_.Exception.Message)"
}

# The end state that matters: w32time still runs a while after the last step
for ($i = 0; $i -lt 10; $i++) {
  Start-Sleep -Seconds 1
  $status = (Get-Service w32time).Status
  if ($status -ne 'Running') {
    [Console]::Error.WriteLine(
      "set-w32time: FAILED: w32time is $status, not Running, $($i + 1) s after the last step; the clock drifts")
    exit 1
  }
}
Write-Output ''
Write-Output 'w32time: still running 10 s after the last step'
exit 0
